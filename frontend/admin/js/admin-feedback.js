/* ============================================================
   管理后台反馈层（A-06 第一批 / C-06 统一 Toast / C-01 显式骨架布局 / C-03 空态行动出口）
   - 从 admin-common.js 抽出，window.AdminCommon.* 保持兼容门面
   - 所有 DOM 构造委托 AdminCommon.el/clear/icon，避免再复制一套工具函数
   ============================================================ */
(function () {
  "use strict";

  /* ---------- Toast ---------- */

  // C-06：后台 Toast 委托 HeritageStates.toast，统一 4 种 type、图标、暂停与离场动画
  function showToast(message, type, duration) {
    var map = { error: "error", success: "success", warning: "warning", info: "info" };
    return window.HeritageStates.toast(message, {
      type: map[type] || "info",
      duration: duration || 3600
    });
  }

  function clearToasts() {
    ["toastHost", ".hs-toast-host"].forEach(function (selector) {
      var host = selector.charAt(0) === "." ? document.querySelector(selector) : document.getElementById(selector);
      if (host) window.AdminCommon.clear(host);
    });
  }

  /* ---------- 加载 / 空状态 / 错误状态 ---------- */

  /**
   * C-01：显式声明骨架布局，不再用文案正则猜测。
   * 支持 showLoading(container, {layout,message,count})；
   * 兼容旧签名 showLoading(container, "文案")（默认 table）。
   */
  function showLoading(container, options) {
    if (!container) return;
    var config = typeof options === "string" ? { message: options, layout: "table" } : (options || {});
    if (window.HeritageStates) {
      return window.HeritageStates.showLoading(container, {
        layout: config.layout || "table",
        message: config.message || "正在加载…",
        count: config.count || 6
      });
    }
    window.AdminCommon.clear(container);
    container.setAttribute("aria-busy", "true");
    var box = window.AdminCommon.el("div", "state-box state-loading");
    box.setAttribute("data-hs-state", "loading");
    var spinner = window.AdminCommon.el("span", "spinner");
    spinner.setAttribute("aria-hidden", "true");
    box.appendChild(spinner);
    box.appendChild(window.AdminCommon.el("p", "state-text", config.message || "正在加载…"));
    container.appendChild(box);
    return box;
  }

  // C-03 / C-07：后台错误态与空态统一委托 HeritageStates.showState 唯一状态工厂
  function showError(container, message, onRetry, options) {
    options = options || {};
    var actions = [];
    if (typeof onRetry === "function") actions.push({ label: options.retryLabel || "重新加载", variant: "btn-primary", onClick: onRetry });
    if (options.backHref) actions.push({ label: options.backLabel || "返回列表", variant: "btn-secondary", href: options.backHref });
    return window.HeritageStates.showState(container, {
      type: "error",
      title: options.title || "加载失败",
      description: message || "请稍后重试。",
      illustration: "error",
      actions: actions
    });
  }

  /**
   * C-03 硬门禁 14：空状态必须带行动出口。
   * 未显式给出 actionLabel/onAction 时，默认提供「刷新数据」。
   */
  function showEmpty(container, title, description, actionLabel, onAction) {
    var actions;
    if (actionLabel && typeof onAction === "function") {
      actions = [{ label: actionLabel, variant: "btn-secondary", onClick: onAction }];
    } else {
      actions = [{ label: "刷新数据", variant: "btn-secondary", onClick: function () { location.reload(); } }];
    }
    return window.HeritageStates.showState(container, {
      type: "empty",
      title: title || "暂无数据",
      description: description || "",
      illustration: "list",
      actions: actions
    });
  }


  window.AdminFeedback = {
    showToast: showToast,
    clearToasts: clearToasts,
    showLoading: showLoading,
    showError: showError,
    showEmpty: showEmpty
  };
})();
