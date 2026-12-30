/* ============================================================
   前台骨架屏统一注入（C-04 / F-01 / F-02）
   - 页面只需在有异步数据的容器上声明 data-skeleton="cards|table|detail"
     与 data-skeleton-count / data-skeleton-message
   - 唯一骨架实现为 HeritageStates.showLoading 的 hs-skeleton-* 体系
   - 真实内容到达时由 showState / hideLoading / 各页面渲染函数替换
   ============================================================ */
(function () {
  "use strict";

  function render() {
    if (!window.HeritageStates) return;
    Array.prototype.forEach.call(document.querySelectorAll("[data-skeleton]"), function (host) {
      var layout = host.getAttribute("data-skeleton") || "cards";
      var count = Number(host.getAttribute("data-skeleton-count")) || 6;
      var message = host.getAttribute("data-skeleton-message") || "正在加载…";
      window.HeritageStates.showLoading(host, { layout: layout, count: count, message: message });
    });
  }

  if (document.body) render();
  else document.addEventListener("DOMContentLoaded", render);
})();
