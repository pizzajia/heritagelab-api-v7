/* ============================================================
   作品审核列表页（S12.6-02）
   - 数据来源：GET /api/admin/artworks（标题搜索、状态/来源筛选、分页）
   - 仅展示后端返回字段；图片使用受控展示图接口 /api/admin/artworks/{id}/image
   - 所有字段使用安全文本渲染，不使用 innerHTML
   ============================================================ */
(function () {
  "use strict";

  var state = { q: "", status: "", source: "", page: 1, pageSize: 20 };
  var resultsEl = null;
  var metaEl = null;
  var paginationEl = null;
  var form = null;
  var qInput = null;
  var statusSelect = null;
  var sourceSelect = null;
  var listSeq = 0;
  var listController = null;

  function buildUrl() {
    var params = new URLSearchParams();
    if (state.q) params.set("q", state.q);
    if (state.status) params.set("status", state.status);
    if (state.source) params.set("source", state.source);
    if (state.page > 1) params.set("page", String(state.page));
    if (state.pageSize !== 20) params.set("page_size", String(state.pageSize));
    var qs = params.toString();
    return "/admin/artworks.html" + (qs ? "?" + qs : "");
  }

  function updateUrl(mode) {
    var url = buildUrl();
    if (location.pathname + location.search === url) return;
    if (mode === "push") history.pushState(null, "", url);
    else history.replaceState(null, "", url);
  }

  function populateForm() {
    if (qInput) qInput.value = state.q;
    if (statusSelect) statusSelect.value = state.status;
    if (sourceSelect) sourceSelect.value = state.source;
  }

  function readParams() {
    var params = new URLSearchParams(location.search);
    var rawQ = (params.get("q") || "").trim();
    var q = rawQ.length <= 80 ? rawQ : "";
    var status = params.get("status") || "";
    if (["published", "pending_review", "rejected", "hidden"].indexOf(status) < 0) status = "";
    var source = params.get("source") || "";
    if (source !== "upload" && source !== "generated") source = "";
    var rawPage = params.get("page") || "1";
    var page = /^[1-9]\d{0,17}$/.test(rawPage) ? Number(rawPage) : 1;
    if (!Number.isSafeInteger(page) || page < 1) page = 1;
    var pageSize = params.get("page_size") === "50" ? 50 : 20;
    state = { q: q, status: status, source: source, page: page, pageSize: pageSize };
    populateForm();
    updateUrl("replace");
  }

  function hasFilters() {
    return !!(state.q || state.status || state.source);
  }

  function validList(data) {
    if (!data || typeof data !== "object" || !Array.isArray(data.items)) return false;
    if (!Number.isInteger(data.total) || data.total < 0) return false;
    if (!Number.isInteger(data.page) || data.page < 1) return false;
    if (!Number.isInteger(data.page_size) || data.page_size < 1) return false;
    for (var i = 0; i < data.items.length; i++) {
      var item = data.items[i];
      if (!item || typeof item !== "object") return false;
      if (!Number.isInteger(item.id) || item.id < 1) return false;
      if (typeof item.title !== "string") return false;
      if (typeof item.status !== "string" || typeof item.source !== "string") return false;
      if (typeof item.created_at !== "string") return false;
    }
    return true;
  }

  function statusVariant(status) {
    if (status === "published") return "success";
    if (status === "rejected") return "danger";
    if (status === "hidden") return "warn";
    return "neutral";
  }

  function thumbNode(item) {
    var box = AdminCommon.el("span", "cover-cell");
    var img = document.createElement("img");
    img.className = "cover-thumb";
    img.alt = item.title + " 作品展示图";
    img.loading = "lazy";
    img.src = AdminApi.artworkImageUrl(item.id);
    img.addEventListener("error", function () {
      img.hidden = true;
      if (!box.querySelector(".cover-glyph")) {
        var glyph = AdminCommon.el("span", "cover-glyph", "图");
        glyph.setAttribute("aria-hidden", "true");
        box.insertBefore(glyph, img);
      }
    });
    box.appendChild(img);
    box.appendChild(AdminCommon.el("span", "", item.title || "作品"));
    return box;
  }

  function renderTable(items) {
    var wrap = AdminCommon.el("div", "table-wrap desktop-table");
    var table = AdminCommon.el("table", "data-table");
    table.appendChild(AdminCommon.tableHead(["ID", "作品", "来源", "状态", "作者 / 所有者", "发布时间", "操作"], [0, 5]));

    var tbody = document.createElement("tbody");
    items.forEach(function (item) {
      var tr = document.createElement("tr");
      tr.appendChild(AdminCommon.el("td", "cell-id", "#" + item.id));

      var titleTd = AdminCommon.el("td", "cell-heritage-name");
      titleTd.appendChild(AdminCommon.el("strong", "", item.title || "（无标题）"));
      titleTd.appendChild(AdminCommon.el("small", "", item.is_ai_generated ? "AI 生成作品" : "用户上传作品"));
      tr.appendChild(titleTd);

      tr.appendChild(AdminCommon.el("td", "", AdminCommon.artworkSourceLabel(item.source)));

      var statusTd = AdminCommon.el("td", "");
      var badges = AdminCommon.el("div", "badge-row");
      badges.appendChild(AdminCommon.badge(
        AdminCommon.artworkStatusLabel(item.status), statusVariant(item.status)));
      if (item.review_reason) {
        badges.appendChild(AdminCommon.el("small", "hint", "最近原因：" + item.review_reason));
      }
      statusTd.appendChild(badges);
      tr.appendChild(statusTd);

      var ownerTd = AdminCommon.el("td", "");
      ownerTd.appendChild(AdminCommon.el("div", "", item.author || "—"));
      ownerTd.appendChild(AdminCommon.el("small", "hint",
        "所有者 " + (item.owner_username || ("#" + (item.owner_user_id || "—")))));
      tr.appendChild(ownerTd);

      tr.appendChild(AdminCommon.el("td", "cell-time", AdminCommon.formatDateTime(item.created_at)));

      var actionTd = AdminCommon.el("td", "cell-action");
      var actions = AdminCommon.el("div", "record-actions");
      var detailLink = AdminCommon.el("a", "btn btn-secondary btn-sm", "查看详情");
      detailLink.href = "/admin/artwork-detail.html?id=" + item.id;
      actions.appendChild(detailLink);
      actionTd.appendChild(actions);
      tr.appendChild(actionTd);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  function renderCards(items) {
    var list = AdminCommon.el("div", "mobile-cards");
    items.forEach(function (item) {
      var card = AdminCommon.el("article", "data-card");
      var head = AdminCommon.el("div", "data-card-head");
      var title = AdminCommon.el("div", "data-card-title");
      title.appendChild(AdminCommon.el("strong", "", item.title || "（无标题）"));
      title.appendChild(AdminCommon.el("span", "data-card-id", "ID #" + item.id));
      head.appendChild(title);
      var badges = AdminCommon.el("div", "data-card-badges");
      badges.appendChild(AdminCommon.badge(
        AdminCommon.artworkStatusLabel(item.status), statusVariant(item.status)));
      head.appendChild(badges);
      card.appendChild(head);

      var rows = AdminCommon.el("div", "data-card-rows");
      [
        { label: "来源", value: AdminCommon.artworkSourceLabel(item.source) },
        { label: "作者 / 所有者", value: (item.author || "—") + " / " + (item.owner_username || "—") },
        { label: "发布时间", value: AdminCommon.formatDateTime(item.created_at) }
      ].forEach(function (row) {
        var line = AdminCommon.el("div", "data-card-row");
        line.appendChild(AdminCommon.el("span", "", row.label));
        line.appendChild(AdminCommon.el("strong", "", row.value));
        rows.appendChild(line);
      });
      card.appendChild(rows);

      if (item.review_reason) {
        card.appendChild(AdminCommon.el("p", "record-notes", "最近原因：" + item.review_reason));
      }
      var actions = AdminCommon.el("div", "record-actions");
      var detailLink = AdminCommon.el("a", "btn btn-secondary btn-sm btn-block", "查看详情");
      detailLink.href = "/admin/artwork-detail.html?id=" + item.id;
      actions.appendChild(detailLink);
      card.appendChild(actions);
      list.appendChild(card);
    });
    return list;
  }

  function renderList(data) {
    AdminCommon.clear(metaEl);
    AdminCommon.clear(paginationEl);
    var metaText = "共 " + AdminCommon.formatNumber(data.total) + " 件作品";
    if (hasFilters()) metaText += " · 当前为筛选结果";
    metaEl.appendChild(AdminCommon.el("span", "meta-item", metaText));

    if (data.items.length === 0) {
      if (hasFilters()) {
        AdminCommon.showEmpty(resultsEl, "没有符合条件的作品",
          "请调整关键词或筛选条件后重试。", "重置筛选", resetFilters);
      } else {
        AdminCommon.showEmpty(resultsEl, "暂无作品", "当前还没有用户发布的作品。", "刷新数据", loadList);
      }
      return;
    }

    AdminCommon.clear(resultsEl);
    resultsEl.appendChild(renderTable(data.items));
    resultsEl.appendChild(renderCards(data.items));
    AdminCommon.renderPagination(paginationEl, {
      page: data.page,
      pageSize: data.page_size,
      total: data.total,
      pageSizeOptions: [20, 50],
      onPage: function (page) {
        state.page = page;
        updateUrl("push");
        loadList();
      },
      onPageSize: function (size) {
        state.pageSize = size;
        state.page = 1;
        updateUrl("push");
        loadList();
      }
    });
  }

  async function loadList() {
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) return;
    var seq = ++listSeq;
    if (listController) listController.abort();
    listController = new AbortController();
    AdminCommon.clear(metaEl);
    AdminCommon.clear(paginationEl);
    AdminCommon.showLoading(resultsEl, { layout: "table", message: "正在加载作品列表…" });

    var res = await AdminApi.listArtworks({
      q: state.q,
      status: state.status,
      source: state.source,
      page: state.page,
      page_size: state.pageSize
    }, { signal: listController.signal });

    if (res.aborted) return;
    if (seq !== listSeq || !AdminAuth.isCurrent(context)) return;

    if (res.ok) {
      if (!validList(res.data)) {
        AdminCommon.showError(resultsEl, "作品列表响应格式异常，请稍后重试。", loadList);
        return;
      }
      var data = res.data;
      var totalPages = Math.max(1, Math.ceil(data.total / data.page_size));
      if (data.total > 0 && data.page > totalPages && state.page !== totalPages) {
        state.page = totalPages;
        updateUrl("replace");
        loadList();
        return;
      }
      if (data.total === 0 && state.page > 1) {
        state.page = 1;
        updateUrl("replace");
        loadList();
        return;
      }
      renderList(data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    AdminCommon.showError(resultsEl, res.message || "作品列表加载失败，请稍后重试。", loadList);
  }

  function applyFilters() {
    state.q = qInput ? qInput.value.trim() : "";
    state.status = statusSelect ? statusSelect.value : "";
    state.source = sourceSelect ? sourceSelect.value : "";
    state.page = 1;
    updateUrl("push");
    loadList();
  }

  function resetFilters() {
    state.q = "";
    state.status = "";
    state.source = "";
    state.page = 1;
    populateForm();
    updateUrl("push");
    loadList();
  }

  function resetForAuthChange() {
    listSeq++;
    if (listController) {
      listController.abort();
      listController = null;
    }
  }

  function init() {
    resultsEl = document.getElementById("artworkResults");
    metaEl = document.getElementById("artworkMeta");
    paginationEl = document.getElementById("artworkPagination");
    form = document.getElementById("artworkFilterForm");
    qInput = document.getElementById("filterQ");
    statusSelect = document.getElementById("filterStatus");
    sourceSelect = document.getElementById("filterSource");

    AdminCommon.initShell({
      navKey: "artworks",
      pageTitle: "作品审核",
      breadcrumb: [{ label: "管理后台", href: "/admin/" }, { label: "作品审核" }]
    });

    readParams();
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        applyFilters();
      });
    }
    if (statusSelect) statusSelect.addEventListener("change", applyFilters);
    if (sourceSelect) sourceSelect.addEventListener("change", applyFilters);
    var resetBtn = document.getElementById("resetFiltersBtn");
    if (resetBtn) resetBtn.addEventListener("click", resetFilters);
    var refreshBtn = document.getElementById("refreshListBtn");
    if (refreshBtn) refreshBtn.addEventListener("click", loadList);
    window.addEventListener("popstate", function () {
      readParams();
      loadList();
    });
    window.addEventListener("admin-auth-cleared", resetForAuthChange);

    if (window.AdminAuth) {
      AdminAuth.requireAuth({
        onReady: function () {
          resetForAuthChange();
          loadList();
        }
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
