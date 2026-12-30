/* ============================================================
   列表页 URL 状态唯一入口（B-02）
   - readParams() / writeParams(mode:'replace'|'push') / onPopState()
   - 约定：所有列表页筛选必须写回 URL，并监听 popstate 保持前进/后退一致
   - 不读写业务数据，只负责地址栏与 history
   ============================================================ */
(function () {
  "use strict";

  function readParams() {
    return new URLSearchParams(location.search);
  }

  function normalize(params) {
    var out = new URLSearchParams();
    if (params instanceof URLSearchParams) {
      params.forEach(function (value, key) {
        if (value !== "" && value !== null && value !== undefined) out.set(key, String(value));
      });
    } else {
      Object.keys(params || {}).forEach(function (key) {
        var value = params[key];
        if (value !== "" && value !== null && value !== undefined) out.set(key, String(value));
      });
    }
    return out;
  }

  function buildUrl(params) {
    var query = normalize(params).toString();
    return location.pathname + (query ? "?" + query : "");
  }

  // mode: 'replace'（默认，筛选微调）/ 'push'（可回退的视图切换）
  function writeParams(params, mode) {
    try {
      var url = buildUrl(params);
      if (url === location.pathname + location.search) return;
      if (mode === "push") history.pushState(null, "", url);
      else history.replaceState(null, "", url);
    } catch (err) {
      /* 个别受限环境不支持 history API 时忽略，不影响当前页面 */
    }
  }

  function onPopState(handler) {
    if (typeof handler !== "function") return;
    window.addEventListener("popstate", function () {
      handler(readParams());
    });
  }

  window.UrlState = {
    readParams: readParams,
    writeParams: writeParams,
    onPopState: onPopState,
    buildUrl: buildUrl
  };
})();
