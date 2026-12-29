/* ============================================================
   全站 DOM / 格式化工具唯一来源（A-04）
   - window.UI 暴露 el / clear / escapeHtml / formatDateTime / formatNumber
   - 业务模块应改用 UI.*，逐步淘汰各自重复的私有实现
   - bootstrap 例外：js/heritage-states.js 作为首个加载的基础设施，
     保留内部极简 el/clear，避免产生前置依赖
   ============================================================ */
(function () {
  "use strict";

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
    node.removeAttribute("aria-busy");
  }

  function escapeHtml(value) {
    return String(value === undefined || value === null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatDateTime(value) {
    var text = String(value || "").trim();
    var match = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(text);
    if (match) return match[1] + "-" + match[2] + "-" + match[3] + " " + match[4] + ":" + match[5];
    if (!text) return "—";
    return text.replace(/\.\d+Z?$/, "").replace(/Z$/, "").replace("T", " ");
  }

  function formatNumber(value) {
    var n = Number(value);
    if (!Number.isFinite(n)) return "—";
    return Math.trunc(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  // A-08：以 <template> + textContent 取代 innerHTML 字符串拼接
  // fill(fragment) 回调内用 querySelector + textContent/setAttribute 填充数据
  function fromTemplate(id, fill) {
    var tpl = document.getElementById(id);
    if (!tpl || !tpl.content) return null;
    var fragment = tpl.content.cloneNode(true);
    if (typeof fill === "function") fill(fragment);
    return fragment;
  }

  window.UI = {
    el: el,
    clear: clear,
    escapeHtml: escapeHtml,
    formatDateTime: formatDateTime,
    formatNumber: formatNumber,
    fromTemplate: fromTemplate
  };

  // 后台兼容门面：AdminCommon 仍导出同名函数，内部委托本表
  window.UIDomUtils = window.UI;
})();
