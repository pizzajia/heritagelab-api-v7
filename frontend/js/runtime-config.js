window.__API_BASE__ = "/api";
/* 秒哒前端最小兼容补丁（Bearer 桥 · B3-10-R1 安全修正版）
 *
 * 安全约束（本版重点）：
 * 1. 令牌**绝不**进入 URL（无 ?token=）；私有图片一律 fetch + Authorization → Blob → objectURL 加载；
 * 2. Authorization 只发往与 API_BASE **完全同源**（scheme+host+port 全等）的目标，其它目标一律不带；
 * 3. objectURL 统一登记并在替换/移除/页面卸载时 revoke，避免内存泄漏与残留；
 * 4. token 只存 sessionStorage（关闭标签页即失效），不写 localStorage / cookie / DOM。
 *
 * 同源部署时（__API_BASE__ 为 "/api"）本补丁整体不生效，行为与原站完全一致。
 */
(function () {
  "use strict";
  var RAW = (window.__API_BASE__ || "/api").replace(/\/+$/, "");
  if (!RAW || RAW === "/api") return;

  if (!/^https:\/\/[^/?#]+\/api$/i.test(RAW)) return;
  var API_ABS = RAW;
  var API_ORIGIN;
  try { API_ORIGIN = new URL(API_ABS, location.href).origin; } catch (e) { return; }

  var STORE_KEY = "hl_token";
  var PRIVATE_RE = /\/api\/(uploads|images|papercut\/drafts)\//;
  var PRIVATE_ART = /\/api\/artworks\/\d+\/image/;

  function getToken() { try { return sessionStorage.getItem(STORE_KEY) || ""; } catch (e) { return ""; } }
  function setToken(t) {
    try { t ? sessionStorage.setItem(STORE_KEY, t) : sessionStorage.removeItem(STORE_KEY); } catch (e) {}
  }

  function trusted(u) {
    try { return new URL(u, location.href).origin === API_ORIGIN; } catch (e) { return false; }
  }
  function isPrivate(u) { return PRIVATE_RE.test(u) || PRIVATE_ART.test(u); }

  function absUrl(u) {
    if (typeof u !== "string" || u.indexOf("/api/") !== 0) return u;
    return API_ABS + u.slice(4);
  }


  // 跨站补丁：页面写死/解析出的相对 "/api/..." 必须映射到 API 源，否则被判不可信 → 直连 app 源 404
  function toApiOrigin(u) {
    if (typeof u !== "string" || u.indexOf("/api/") < 0) return u;
    try {
      var abs = new URL(u, location.href);
      if (abs.origin === API_ORIGIN) return abs.href;
      if (abs.pathname.indexOf("/api/") === 0) return API_ABS.replace(/\/api$/, "") + abs.pathname + abs.search;
    } catch (e) {}
    return u;
  }

  function rewriteDeep(node, depth) {
    if (depth > 6 || node === null || node === undefined) return node;
    if (typeof node === "string") return absUrl(node);
    if (Array.isArray(node)) {
      for (var i = 0; i < node.length; i++) node[i] = rewriteDeep(node[i], depth + 1);
      return node;
    }
    if (typeof node === "object") {
      for (var k in node) if (Object.prototype.hasOwnProperty.call(node, k)) node[k] = rewriteDeep(node[k], depth + 1);
    }
    return node;
  }

  // ---- objectURL 生命周期管理 ----
  var live = new Set();
  function makeObjUrl(blob) { var u = URL.createObjectURL(blob); live.add(u); return u; }
  function dropObjUrl(u) { if (u && live.has(u)) { try { URL.revokeObjectURL(u); } catch (e) {} live.delete(u); } }
  window.addEventListener("pagehide", function () { live.forEach(function (u) { try { URL.revokeObjectURL(u); } catch (e) {} }); live.clear(); });

  // ---- 私有图片：fetch + Bearer -> Blob -> objectURL ----
  var pending = new WeakMap();
  // 占位：拦截后必须让 img 立刻“完成且自然宽>0”，否则调用方同步判定会误判失败
  var PIXEL = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
  function loadPrivate(img, url) {
    var tk = getToken();
    if (!tk) {
      // 令牌尚未就绪（页面先渲染、认证态后水合）：不留裸 URL（会打到 app 源 404），
      // 先占位并在 5s 内轮询令牌，就绪后按 Bearer 流程加载。
      NATIVE_SRC.set.call(img, PIXEL);
      var tries = 0;
      var timer = setInterval(function () {
        if (getToken()) { clearInterval(timer); loadPrivate(img, url); return; }
        if (++tries > 20) clearInterval(timer);
      }, 250);
      return;
    }
    if (!img.__hlObjUrl) NATIVE_SRC.set.call(img, PIXEL);
    var seq = (pending.get(img) || 0) + 1;
    pending.set(img, seq);
    fetch(url, { headers: { Authorization: "Bearer " + tk }, credentials: "omit", cache: "no-store" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.blob(); })
      .then(function (blob) {
        if (pending.get(img) !== seq) return;
        var obj = makeObjUrl(blob);
        var old = img.__hlObjUrl;
        if (old) dropObjUrl(old);
        img.__hlObjUrl = obj;
        NATIVE_SRC.set.call(img, obj);
      })
      .catch(function () { if (pending.get(img) === seq) img.setAttribute("src", url); });
  }

  // 拦截所有 `img.src = "..."` 赋值
  var desc = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, "src");
  var NATIVE_SRC = { set: desc.set };
  Object.defineProperty(HTMLImageElement.prototype, "src", {
    configurable: true,
    enumerable: desc.enumerable,
    get: desc.get,
    set: function (v) {
      var abs = toApiOrigin(absUrl(v));
      if (typeof abs === "string" && abs.indexOf(API_ABS) === 0 && isPrivate(abs) && trusted(abs)) {
        loadPrivate(this, abs);
        return;
      }
      var old = this.__hlObjUrl;
      if (old) { dropObjUrl(old); this.__hlObjUrl = null; }
      NATIVE_SRC.set.call(this, abs);
    }
  });

  // HTML 里写死的 <img src="/api/...">（公开封面）直接改绝对地址；私有图走 Blob 流程
  function fixImg(img) {
    var s = img.getAttribute && img.getAttribute("src");
    if (!s || s.indexOf("/api/") !== 0) return;
    var abs = toApiOrigin(absUrl(s));
    if (isPrivate(abs) && trusted(abs)) loadPrivate(img, abs);
    else img.setAttribute("src", abs);
  }
  var mo = new MutationObserver(function (recs) {
    recs.forEach(function (r) {
      if (r.type === "attributes" && r.target && r.target.tagName === "IMG") fixImg(r.target);
      if (r.type === "childList") {
        Array.prototype.forEach.call(r.addedNodes, function (n) { if (n.tagName === "IMG") fixImg(n); });
        Array.prototype.forEach.call(r.removedNodes, function (n) {
          if (n.tagName === "IMG" && n.__hlObjUrl) { dropObjUrl(n.__hlObjUrl); n.__hlObjUrl = null; }
        });
      }
    });
  });
  mo.observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter: ["src"] });
  document.addEventListener("DOMContentLoaded", function () {
    Array.prototype.forEach.call(document.querySelectorAll('img[src^="/api/"]'), fixImg);
  });

  // ---- fetch：只对可信同源附带 Bearer ----
  var _fetch = window.fetch;
  window.fetch = function (input, init) {
    var opts = init ? Object.assign({}, init) : {};
    var url = input;
    if (typeof input === "string") url = absUrl(input);
    else if (input && input.url) url = new Request(absUrl(input.url), input);

    var target = typeof url === "string" ? url : (url && url.url) || "";
    var headers = new Headers(opts.headers || (input && input.headers) || {});
    var tk = getToken();
    if (tk && trusted(target) && !headers.has("Authorization")) headers.set("Authorization", "Bearer " + tk);
    else if (!trusted(target)) headers.delete("Authorization");   // 明确不准外发
    opts.headers = headers;
    opts.credentials = "omit";

    return _fetch.call(this, url, opts).then(function (res) {
      var ctype = res.headers.get("content-type") || "";
      if (ctype.indexOf("application/json") < 0) return res;
      return res.clone().text().then(function (text) {
        var data;
        try { data = JSON.parse(text); } catch (e) { return res; }
        if (trusted(target) && typeof target === "string" && /\/api\/auth\/(login|register)/.test(target)
            && data && data.data && data.data.token) setToken(data.data.token);
        if (trusted(target) && typeof target === "string" && /\/api\/auth\/logout/.test(target)) setToken("");
        // 不再深改响应体里的 "/api/..." 字符串：前端校验器（works-common.isValidImageUrl）
        // 只认相对形式 /api/artworks/{id}/image，改成绝对地址会让页面判为非法 URL 并显示占位。
        // 图片地址在渲染时由 src 拦截器 / fixImg 统一映射到 API 源。
        var out = JSON.stringify(data);
        try { return new Response(out, { status: res.status, statusText: res.statusText, headers: res.headers }); }
        catch (e) { return res; }
      });
    });
  };

  // ---- XHR：同样只对可信同源附带 Bearer ----
  var _open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (m, u) {
    var abs = absUrl(u);
    Object.defineProperty(this, "_hlUrl", { value: abs, configurable: true });
    var args = Array.prototype.slice.call(arguments);
    args[1] = abs;
    return _open.apply(this, args);
  };
  var _send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function () {
    try {
      var tk = getToken();
      if (tk && trusted(this._hlUrl || "")) this.setRequestHeader("Authorization", "Bearer " + tk);
    } catch (e) {}
    return _send.apply(this, arguments);
  };

})();
