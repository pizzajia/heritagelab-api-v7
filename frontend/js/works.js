/* ============================================================
   作品广场页面（S12.3）
   - 从 GET /api/artworks 读取公开作品（仅 published）
   - 支持标题搜索、来源筛选、分页与重置，状态保存在地址栏参数中
   - 加载中 / 加载失败 / 空列表 / 搜索无结果 / 图片失败 都有明确状态
   - 不使用任何虚假作品数据；所有后端文本用 textContent 渲染
   ============================================================ */
(function () {
  "use strict";

  var PAGE_SIZE = 12;
  var state = {
    seq: 0,
    loading: false,
    q: "",
    source: "",
    page: 1,
    total: 0,
    totalPages: 0
  };

  function $(selector) {
    return document.querySelector(selector);
  }

  function fromUrl() {
    var params = window.UrlState.readParams();
    var rawQ = params.get("q") || "";
    var rawSource = params.get("source") || "";
    var rawPage = params.get("page") || "1";
    var q = rawQ.trim().slice(0, 80);
    var source = (rawSource === "upload" || rawSource === "generated") ? rawSource : "";
    var page = /^[1-9]\d{0,5}$/.test(rawPage) ? parseInt(rawPage, 10) : 1;
    if (!page || page < 1) page = 1;
    state.q = q;
    state.source = source;
    state.page = page;
  }

  // B-02：统一走 UrlState，筛选状态始终写回 URL
  function syncUrl(mode) {
    window.UrlState.writeParams({
      q: state.q,
      source: state.source,
      page: state.page > 1 ? String(state.page) : ""
    }, mode || "replace");
  }

  function syncControls() {
    var input = $("#searchInput");
    if (input) input.value = state.q;
    document.querySelectorAll("[data-source-filter]").forEach(function (btn) {
      var active = btn.getAttribute("data-source-filter") === state.source;
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
    var reset = $("#resetLink");
    if (reset) reset.hidden = !state.q && !state.source;
  }

  function setStatus(text) {
    var node = $("#status");
    if (node) node.textContent = text || "";
  }

  function showLoading() {
    var results = $("#results");
    var pages = $("#pages");
    if (window.HeritageStates) {
      window.HeritageStates.showLoading(results, {
        layout: "cards",
        message: "正在加载作品…",
        count: 6
      });
    } else {
      window.HeritageStates.showState(results, { type: "loading", title: "正在加载作品…" });
    }
    pages.replaceChildren();
    setStatus("正在加载作品…");
  }

  function renderError(message) {
    var results = $("#results");
    window.HeritageStates.showError(results, {
      title: "作品加载失败",
      description: message,
      illustration: "error",
      actions: [{ label: "重新加载", solid: true, onClick: loadWorks }]
    });
    $("#pages").replaceChildren();
    setStatus("加载失败，请稍后重试。");
  }

  function goPage(page) {
    if (state.loading) return;
    if (!page || page < 1) return;
    state.page = page;
    syncUrl();
    loadWorks();
  }

  function renderPager(page, totalPages) {
    var pages = $("#pages");
    pages.replaceChildren();
    if (totalPages <= 1) return;
    var common = window.WorksCommon;

    function step(label, target, disabled, attr) {
      var btn = common.el("button", "pager-step", label);
      btn.type = "button";
      btn.disabled = !!disabled;
      if (attr) btn.setAttribute(attr, "");
      btn.addEventListener("click", function () {
        if (!btn.disabled) goPage(target);
      });
      return btn;
    }

    pages.appendChild(step("上一页", page - 1, page <= 1, "data-page-prev"));

    var numbers = [];
    var start = Math.max(1, page - 2);
    var end = Math.min(totalPages, page + 2);
    if (start > 1) {
      numbers.push(1);
      if (start > 2) numbers.push("…");
    }
    for (var i = start; i <= end; i += 1) numbers.push(i);
    if (end < totalPages) {
      if (end < totalPages - 1) numbers.push("…");
      numbers.push(totalPages);
    }
    numbers.forEach(function (item) {
      if (item === "…") {
        pages.appendChild(common.el("span", "pager-ellipsis", "…"));
        return;
      }
      var btn = common.el("button", "pager-num", String(item));
      btn.type = "button";
      btn.setAttribute("data-page-num", String(item));
      if (item === page) {
        btn.setAttribute("aria-current", "page");
      }
      btn.addEventListener("click", function () {
        if (item !== state.page) goPage(item);
      });
      pages.appendChild(btn);
    });

    pages.appendChild(step("下一页", page + 1, page >= totalPages, "data-page-next"));
  }

  function renderWorks(items, total, totalPages, page) {
    var results = $("#results");
    var common = window.WorksCommon;
    results.setAttribute("aria-busy", "false");
    results.replaceChildren();

    if (!items.length) {
      if (total > 0 && totalPages > 0 && page > totalPages) {
        state.page = totalPages;
        syncUrl();
        loadWorks();
        return;
      }
      if (state.q || state.source) {
        window.HeritageStates.showEmpty(results, {
          title: "没有找到符合条件的作品",
          description: "可以换个关键词或切换来源筛选，也可以清除筛选查看全部公开作品。",
          illustration: "search",
          actions: [{ label: "清除筛选", solid: true, onClick: resetFilters }]
        });
        setStatus("没有找到符合条件的作品。");
      } else {
        window.HeritageStates.showEmpty(results, {
          title: "还没有公开作品",
          description: "可以上传自己的图片，或用 AI 创作后发布。",
          illustration: "artwork",
          actions: [
            { label: "上传作品", href: "upload.html", solid: true },
            { label: "AI 创作", href: "image-create.html" }
          ]
        });
        setStatus("共 0 件公开作品。");
      }
      $("#pages").replaceChildren();
      return;
    }

    items.forEach(function (item) {
      results.appendChild(common.createWorkCard(item, {
        showStatus: false,
        showActions: false
      }));
    });
    var meta = (state.q || state.source ? "找到 " : "共 ") + total + " 件公开作品";
    if (totalPages > 1) meta += " · 第 " + page + " / " + totalPages + " 页";
    setStatus(meta);
    renderPager(page, totalPages);
  }

  function loadWorks() {
    if (!window.WorksCommon) return;
    var seq = ++state.seq;
    state.loading = true;
    showLoading();
    var params = new URLSearchParams();
    if (state.q) params.set("q", state.q);
    if (state.source) params.set("source", state.source);
    params.set("page", String(state.page));
    params.set("page_size", String(PAGE_SIZE));

    apiRequest("/artworks?" + params.toString()).then(function (resp) {
      if (seq !== state.seq) return;
      state.loading = false;
      var body = (resp && resp.data) || {};
      if (!(resp && resp.status === 200 && body.code === 0 && body.data)) {
        var msg = (body && body.message) || (resp && resp.status >= 500
          ? "服务器暂时不可用，请稍后再试。"
          : "作品列表加载失败，请稍后重试。");
        renderError(msg);
        return;
      }
      var data = body.data || {};
      var items = Array.isArray(data.items) ? data.items : [];
      var total = typeof data.total === "number" ? data.total : 0;
      var totalPages = typeof data.total_pages === "number" ? data.total_pages : 0;
      var page = typeof data.page === "number" && data.page > 0 ? data.page : state.page;
      state.total = total;
      state.totalPages = totalPages;
      if (total > 0 && totalPages > 0 && page > totalPages) {
        state.page = totalPages;
        syncUrl();
        loadWorks();
        return;
      }
      state.page = page;
      renderWorks(items, total, totalPages, page);
    }).catch(function () {
      if (seq !== state.seq) return;
      state.loading = false;
      renderError("网络异常，作品暂时无法加载，请检查网络后重试。");
    });
  }

  function applySearch() {
    var input = $("#searchInput");
    var q = input ? input.value.trim().slice(0, 80) : "";
    state.q = q;
    state.page = 1;
    syncUrl();
    syncControls();
    loadWorks();
  }

  function setSource(source) {
    state.source = (source === "upload" || source === "generated") ? source : "";
    state.page = 1;
    syncUrl();
    syncControls();
    loadWorks();
  }

  function resetFilters() {
    state.q = "";
    state.source = "";
    state.page = 1;
    syncUrl();
    syncControls();
    loadWorks();
  }

  function boot() {
    if (!window.WorksCommon || typeof apiRequest !== "function") return;
    var form = $("#searchForm");
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        applySearch();
      });
    }
    document.querySelectorAll("[data-source-filter]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        setSource(btn.getAttribute("data-source-filter") || "");
      });
    });
    var reset = $("#resetLink");
    if (reset) {
      reset.addEventListener("click", function (event) {
        event.preventDefault();
        resetFilters();
      });
    }
    window.UrlState.onPopState(function () {
      fromUrl();
      syncControls();
      loadWorks();
    });
    fromUrl();
    syncControls();
    syncUrl();   // 规范化地址栏：去掉非法 source/page，并截断超长搜索词
    loadWorks();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
