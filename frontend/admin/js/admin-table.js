/* ============================================================
   管理后台表格/分页组件（A-06 第一批 / K-04 分页省略号可读）
   - 从 admin-common.js 抽出，window.AdminCommon.renderPagination 保持兼容门面
   ============================================================ */
(function () {
  "use strict";

  /* ---------- 分页组件 ---------- */

  function pageNumberList(current, totalPages) {
    if (totalPages <= 5) {
      var all = [];
      for (var i = 1; i <= totalPages; i++) all.push(i);
      return all;
    }
    var set = {};
    [1, totalPages, current - 1, current, current + 1].forEach(function (n) {
      if (n >= 1 && n <= totalPages) set[n] = true;
    });
    var nums = Object.keys(set).map(Number).sort(function (a, b) { return a - b; });
    var out = [];
    nums.forEach(function (n, idx) {
      if (idx > 0 && n - nums[idx - 1] > 1) out.push("…");
      out.push(n);
    });
    return out;
  }

  function renderPagination(container, options) {
    if (!container) return;
    options = options || {};
    window.AdminCommon.clear(container);
    var total = Number(options.total) || 0;
    var page = Number(options.page) || 1;
    var pageSize = Number(options.pageSize) || 20;
    var totalPages = Math.max(1, Math.ceil(total / pageSize));
    container.className = "pagination";

    var info = window.AdminCommon.el("p", "pagination-info",
      "共 " + window.AdminCommon.formatNumber(total) + " 条 · 第 " + page + " / " + totalPages + " 页");
    container.appendChild(info);

    var controls = window.AdminCommon.el("div", "pagination-controls");

    var prev = window.AdminCommon.el("button", "page-btn page-prev");
    prev.type = "button";
    prev.setAttribute("aria-label", "上一页");
    prev.appendChild(window.AdminCommon.icon("chevronLeft", 16));
    prev.appendChild(window.AdminCommon.el("span", "", "上一页"));
    prev.disabled = page <= 1;
    prev.addEventListener("click", function () {
      if (page > 1 && options.onPage) options.onPage(page - 1);
    });
    controls.appendChild(prev);

    pageNumberList(page, totalPages).forEach(function (item) {
      if (item === "…") {
        var gap = window.AdminCommon.el("span", "page-gap", "…");
        // K-04：让读屏用户感知页码跳跃，而不是静默忽略
        gap.removeAttribute("aria-hidden");
        gap.setAttribute("role", "img");
        gap.setAttribute("aria-label", "已省略页码");
        controls.appendChild(gap);
        return;
      }
      var btn = window.AdminCommon.el("button", "page-btn page-num" + (item === page ? " is-current" : ""), String(item));
      btn.type = "button";
      btn.setAttribute("aria-label", "第 " + item + " 页");
      if (item === page) btn.setAttribute("aria-current", "page");
      btn.addEventListener("click", function () {
        if (item !== page && options.onPage) options.onPage(item);
      });
      controls.appendChild(btn);
    });

    var next = window.AdminCommon.el("button", "page-btn page-next");
    next.type = "button";
    next.setAttribute("aria-label", "下一页");
    next.appendChild(window.AdminCommon.el("span", "", "下一页"));
    next.appendChild(window.AdminCommon.icon("chevronRight", 16));
    next.disabled = page >= totalPages;
    next.addEventListener("click", function () {
      if (page < totalPages && options.onPage) options.onPage(page + 1);
    });
    controls.appendChild(next);

    if (options.onPageSize) {
      var sizeLabel = window.AdminCommon.el("label", "page-size");
      sizeLabel.appendChild(window.AdminCommon.el("span", "", "每页"));
      var select = document.createElement("select");
      select.setAttribute("aria-label", "每页显示条数");
      (options.pageSizeOptions || [20, 50]).forEach(function (size) {
        var opt = document.createElement("option");
        opt.value = String(size);
        opt.textContent = String(size) + " 条";
        if (size === pageSize) opt.selected = true;
        select.appendChild(opt);
      });
      select.addEventListener("change", function () {
        options.onPageSize(Number(select.value));
      });
      sizeLabel.appendChild(select);
      controls.appendChild(sizeLabel);
    }

    container.appendChild(controls);
  }


  window.AdminTable = { renderPagination: renderPagination, pageNumberList: pageNumberList };
})();
