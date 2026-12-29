/* S15 后台投稿审核列表：筛选、状态页签、分页、五档宽度表格/卡片 */
(function () {
  "use strict";

  var STATUS_LABELS = {
    pending: "待初审",
    initial_passed: "待复审",
    approved: "审核通过且已发布",
    rejected: "已驳回",
    needs_changes: "需要补充",
    withdrawn: "已撤回",
  };
  var STATUS_ORDER = ["pending", "initial_passed", "approved", "rejected", "needs_changes", "withdrawn"];
  var state = { q: "", status: "", page: 1, pageSize: 20 };
  var resultsEl, metaEl, paginationEl, form, qInput, statusSelect, tabsEl;
  var listSeq = 0;
  var controller = null;

  function buildUrl() {
    var params = new URLSearchParams();
    if (state.q) params.set("q", state.q);
    if (state.status) params.set("status", state.status);
    if (state.page > 1) params.set("page", String(state.page));
    if (state.pageSize !== 20) params.set("page_size", String(state.pageSize));
    var qs = params.toString();
    return "/admin/submissions.html" + (qs ? "?" + qs : "");
  }
  function updateUrl(mode) {
    var url = buildUrl();
    if (location.pathname + location.search === url) return;
    if (mode === "push") history.pushState(null, "", url);
    else history.replaceState(null, "", url);
  }
  function readParams() {
    var p = new URLSearchParams(location.search);
    var q = (p.get("q") || "").trim();
    if (q.length > 80) q = "";
    var status = p.get("status") || "";
    if (STATUS_ORDER.indexOf(status) < 0) status = "";
    var pageRaw = p.get("page") || "1";
    var page = /^[1-9]\d{0,17}$/.test(pageRaw) ? Number(pageRaw) : 1;
    if (!Number.isSafeInteger(page) || page < 1) page = 1;
    var pageSize = p.get("page_size") === "50" ? 50 : 20;
    state = { q: q, status: status, page: page, pageSize: pageSize };
    if (qInput) qInput.value = q;
    if (statusSelect) statusSelect.value = status;
    updateUrl("replace");
  }
  function hasFilters() { return !!(state.q || state.status); }
  function badge(status) {
    var cls = "badge badge-neutral";
    if (status === "approved") cls = "badge badge-success";
    else if (status === "pending") cls = "badge badge-warn";
    else if (status === "initial_passed") cls = "badge badge-info";
    else if (status === "rejected") cls = "badge badge-danger";
    else if (status === "needs_changes") cls = "badge badge-warn";
    return AdminCommon.el("span", cls, STATUS_LABELS[status] || status || "—");
  }
  function detailLink(id, text) {
    var a = AdminCommon.el("a", "btn btn-secondary btn-sm", text || "查看详情");
    a.href = "/admin/submission-detail.html?id=" + encodeURIComponent(String(id));
    return a;
  }
  function renderTable(items) {
    var wrap = AdminCommon.el("div", "table-wrap");
    var table = AdminCommon.el("table", "data-table");
    table.appendChild(AdminCommon.tableHead(
      ["投稿编号", "项目名称", "投稿人", "状态", "来源数", "提交时间", "发布项目", "操作"],
      [0, 4, 5]));
    var tbody = document.createElement("tbody");
    items.forEach(function (item) {
      var tr = document.createElement("tr");
      tr.appendChild(AdminCommon.el("td", "", "#" + item.id));
      tr.appendChild(AdminCommon.el("td", "", item.name || "—"));
      tr.appendChild(AdminCommon.el("td", "", item.submitter_username || item.submitter_nickname || "—"));
      var statusCell = document.createElement("td");
      statusCell.appendChild(badge(item.status));
      tr.appendChild(statusCell);
      tr.appendChild(AdminCommon.el("td", "", String(item.source_count)));
      tr.appendChild(AdminCommon.el("td", "", AdminCommon.formatDateTime(item.created_at)));
      tr.appendChild(AdminCommon.el("td", "", item.published_heritage_id ? ("#" + item.published_heritage_id) : "—"));
      var opCell = document.createElement("td");
      opCell.appendChild(detailLink(item.id));
      tr.appendChild(opCell);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }
  function renderCards(items) {
    var list = AdminCommon.el("div", "sub-card-list");
    items.forEach(function (item) {
      var card = AdminCommon.el("article", "sub-admin-card");
      card.appendChild(AdminCommon.el("h3", "", "#" + item.id + " · " + (item.name || "—")));
      var line = AdminCommon.el("p", "");
      line.appendChild(document.createTextNode("状态："));
      line.appendChild(badge(item.status));
      card.appendChild(line);
      card.appendChild(AdminCommon.el("p", "", "投稿人：" + (item.submitter_username || "—") + " · 来源 " + item.source_count + " 条 · " + AdminCommon.formatDateTime(item.created_at)));
      var actions = AdminCommon.el("div", "sub-form-actions");
      actions.appendChild(detailLink(item.id));
      card.appendChild(actions);
      list.appendChild(card);
    });
    return list;
  }
  function renderTabs(counts) {
    if (!tabsEl) return;
    AdminCommon.clear(tabsEl);
    var total = 0;
    Object.keys(counts || {}).forEach(function (k) { total += Number(counts[k]) || 0; });
    var defs = [{ key: "", label: "全部 " + total }].concat(STATUS_ORDER.map(function (key) {
      return { key: key, label: STATUS_LABELS[key] + " " + (Number(counts && counts[key]) || 0) };
    }));
    defs.forEach(function (def) {
      var btn = AdminCommon.el("button", "sub-status-tab" + (state.status === def.key ? " is-active" : ""), def.label);
      btn.type = "button";
      btn.setAttribute("aria-pressed", state.status === def.key ? "true" : "false");
      btn.addEventListener("click", function () {
        state.status = def.key;
        state.page = 1;
        if (statusSelect) statusSelect.value = def.key;
        updateUrl("push");
        loadList();
      });
      tabsEl.appendChild(btn);
    });
  }
  function resetFilters() {
    state.q = "";
    state.status = "";
    state.page = 1;
    if (qInput) qInput.value = "";
    if (statusSelect) statusSelect.value = "";
    updateUrl("push");
    loadList();
  }
  function renderList(data) {
    renderTabs(data.status_counts || {});
    AdminCommon.clear(metaEl);
    metaEl.appendChild(AdminCommon.el("span", "meta-item", "共 " + AdminCommon.formatNumber(data.total) + " 条投稿" + (hasFilters() ? " · 当前为筛选结果" : "")));
    AdminCommon.clear(paginationEl);
    if (!data.items.length) {
      if (hasFilters()) AdminCommon.showEmpty(resultsEl, "没有符合条件的投稿", "请调整关键词或状态筛选后重试。", "重置筛选", resetFilters);
      else AdminCommon.showEmpty(resultsEl, "暂无投稿", "当前还没有用户提交非遗项目投稿。", "刷新数据", loadList);
      return;
    }
    AdminCommon.clear(resultsEl);
    resultsEl.appendChild(renderTable(data.items));
    resultsEl.appendChild(renderCards(data.items));
    AdminCommon.renderPagination(paginationEl, {
      page: data.page, pageSize: data.page_size, total: data.total,
      pageSizeOptions: [20, 50],
      onPage: function (page) { state.page = page; updateUrl("push"); loadList(); },
      onPageSize: function (size) { state.pageSize = size; state.page = 1; updateUrl("push"); loadList(); }
    });
  }
  async function loadList() {
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) return;
    var seq = ++listSeq;
    if (controller) controller.abort();
    controller = new AbortController();
    AdminCommon.clear(metaEl);
    AdminCommon.clear(paginationEl);
    AdminCommon.showLoading(resultsEl, { layout: "table", message: "正在加载投稿列表…" });
    var res = await AdminApi.listSubmissions({
      q: state.q, status: state.status, page: state.page, page_size: state.pageSize
    }, { signal: controller.signal });
    if (res.aborted) return;
    if (seq !== listSeq || !AdminAuth.isCurrent(context)) return;
    if (res.ok && res.data && Array.isArray(res.data.items) && Number.isInteger(res.data.total)) {
      var totalPages = Math.max(1, Math.ceil(res.data.total / res.data.page_size));
      if (res.data.total > 0 && state.page > totalPages && state.page !== totalPages) {
        state.page = totalPages; updateUrl("replace"); loadList(); return;
      }
      renderList(res.data);
      return;
    }
    if (res.disabled || res.code === 50312) {
      AdminCommon.showError(resultsEl, res.message || "投稿审核功能尚未启用，请先完成 v16 数据库升级。", loadList);
      return;
    }
    AdminCommon.showError(resultsEl, res.message || "加载投稿列表失败，请稍后重试。", loadList);
  }
  function resetForAuthChange() {
    listSeq += 1;
    if (controller) { controller.abort(); controller = null; }
    AdminCommon.clear(resultsEl || document.getElementById("submissionResults"));
    AdminCommon.clear(metaEl || document.getElementById("submissionMeta"));
    AdminCommon.clear(paginationEl || document.getElementById("submissionPagination"));
    AdminCommon.clear(tabsEl || document.getElementById("statusTabs"));
  }
  function init() {
    resultsEl = document.getElementById("submissionResults");
    metaEl = document.getElementById("submissionMeta");
    paginationEl = document.getElementById("submissionPagination");
    tabsEl = document.getElementById("statusTabs");
    form = document.getElementById("submissionFilterForm");
    qInput = document.getElementById("filterQ");
    statusSelect = document.getElementById("filterStatus");
    AdminCommon.initShell({
      navKey: "submissions",
      pageTitle: "投稿审核",
      breadcrumb: [{ label: "管理后台", href: "/admin/" }, { label: "投稿审核" }]
    });
    readParams();
    if (form) form.addEventListener("submit", function (e) {
      e.preventDefault();
      state.q = (qInput.value || "").trim();
      state.status = statusSelect.value || "";
      state.page = 1;
      updateUrl("push");
      loadList();
    });
    if (statusSelect) statusSelect.addEventListener("change", function () {
      state.status = statusSelect.value || "";
      state.page = 1;
      updateUrl("push");
      loadList();
    });
    var reset = document.getElementById("resetFiltersBtn");
    if (reset) reset.addEventListener("click", resetFilters);
    var refresh = document.getElementById("refreshListBtn");
    if (refresh) refresh.addEventListener("click", loadList);
    window.addEventListener("popstate", function () { readParams(); loadList(); });
    window.addEventListener("admin-auth-cleared", resetForAuthChange);
    if (window.AdminAuth) {
      AdminAuth.requireAuth({
        onReady: function () { resetForAuthChange(); loadList(); }
      });
    }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
