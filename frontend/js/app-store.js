/* ============================================================
   轻量全局 store（B-01 / B-03）
   - 以 HeritageAuth 的 state/listeners/onChange/seq/authRevision 为内核，
     扩展 get / subscribe / set / patch 与 status 四态
   - createAsyncSlice() 把「seq 防竞态 + authRevision 重新取数」下沉为
     可复用辅助函数，供 10 个各自维护 state+seq 的模块逐步迁移
   - 不持久化任何业务数据或身份信息到浏览器存储
   ============================================================ */
(function () {
  "use strict";

  var state = {
    status: "loading",   // loading | authed | anonymous | unknown（B-03 统一四态）
    authRevision: 0,
    slices: {}
  };
  var listeners = [];

  function notify(change) {
    listeners.forEach(function (fn) {
      try { fn(state, change); } catch (err) { /* 单个订阅者异常不影响其他订阅者 */ }
    });
  }

  function get(key) {
    if (key === undefined) return state;
    return state[key];
  }

  function subscribe(fn) {
    if (typeof fn !== "function") return function () {};
    listeners.push(fn);
    return function unsubscribe() {
      var idx = listeners.indexOf(fn);
      if (idx >= 0) listeners.splice(idx, 1);
    };
  }

  function set(key, value) {
    if (state[key] === value) return;
    state[key] = value;
    notify({ type: "set", key: key });
  }

  function patch(partial) {
    var changed = [];
    Object.keys(partial || {}).forEach(function (key) {
      if (state[key] !== partial[key]) {
        state[key] = partial[key];
        changed.push(key);
      }
    });
    if (changed.length) notify({ type: "patch", keys: changed });
  }

  // 与 HeritageAuth 桥接：避免另起一套登录态
  function bridgeAuth() {
    var auth = window.HeritageAuth;
    if (!auth || !auth.getState || !auth.onChange) {
      // app-store.js 在 auth.js 之前加载，defer 脚本按顺序执行，
      // 这里首次执行时 window.HeritageAuth 还没挂载。直接 return 会让桥接永久失败，
      // AppStore.status 永远停在初始的 "loading"，依赖它的页面（例如作品详情页的
      // identityOf）就再也等不到身份确认，一直卡在加载态。
      // 改为短轮询等 auth.js 挂载，最多 5 秒；超时仍保持 loading，由页面自行兜底。
      var tries = 0;
      var timer = setInterval(function () {
        tries += 1;
        var late = window.HeritageAuth;
        if (late && late.getState && late.onChange) {
          clearInterval(timer);
          attach(late);
        } else if (tries >= 100) {
          clearInterval(timer);
        }
      }, 50);
      return;
    }
    attach(auth);
  }

  function attach(auth) {
    function sync() {
      var s = auth.getState();
      patch({
        status: s.status || "unknown",
        authRevision: s.authRevision || 0
      });
    }
    auth.onChange(sync);
    sync();
  }

  /**
   * createAsyncSlice({name, fetcher, onData, onError, onStatus})
   * - 每次 load() 递增 seq，旧请求回来时丢弃，避免竞态
   * - authRevision 变化时标记 stale，由订阅方决定是否重新 load
   * 返回 { load, cancel, revision, name }
   */
  function createAsyncSlice(options) {
    var config = options || {};
    var slice = {
      name: config.name || "slice",
      seq: 0,
      busy: false,
      revision: 0,
      authRevision: state.authRevision,
      lastError: null
    };
    state.slices[slice.name] = slice;

    function cancel() {
      slice.seq += 1;
      slice.busy = false;
    }

    function load() {
      var seq = ++slice.seq;
      slice.busy = true;
      slice.authRevision = state.authRevision;
      if (typeof config.onStatus === "function") config.onStatus("loading");
      var result;
      try {
        result = config.fetcher ? config.fetcher({ seq: seq, revision: slice.revision }) : Promise.resolve(null);
      } catch (err) {
        return Promise.reject(err);
      }
      return Promise.resolve(result).then(function (data) {
        if (seq !== slice.seq) return null;   // 旧请求 / 已取消
        slice.busy = false;
        slice.revision += 1;
        slice.lastError = null;
        if (typeof config.onData === "function") config.onData(data);
        if (typeof config.onStatus === "function") config.onStatus("ready");
        return data;
      }).catch(function (error) {
        if (seq !== slice.seq) return null;
        slice.busy = false;
        slice.lastError = error;
        if (typeof config.onError === "function") config.onError(error);
        if (typeof config.onStatus === "function") config.onStatus("error");
        return null;
      });
    }

    // 登录态复核后自动重新取数，替换各模块自己的 authRevision 监听
    var unsubscribe = subscribe(function (current, change) {
      if (change.type === "patch" && change.keys.indexOf("authRevision") >= 0 &&
          current.authRevision !== slice.authRevision && slice.busy === false) {
        load();
      }
    });

    return {
      name: slice.name,
      load: load,
      cancel: cancel,
      unsubscribe: unsubscribe,
      get revision() { return slice.revision; },
      get busy() { return slice.busy; }
    };
  }

  window.AppStore = {
    get: get,
    subscribe: subscribe,
    set: set,
    patch: patch,
    createAsyncSlice: createAsyncSlice,
    state: state
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bridgeAuth);
  } else {
    bridgeAuth();
  }
})();
