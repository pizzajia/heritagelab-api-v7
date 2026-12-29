/* ============================================================
   用户管理列表页（S12.4 第五阶段）
   - 数据来源：GET /api/admin/users
   - 搜索、状态/角色筛选、分页、每页数量、URL 状态保留
   - 桌面端表格 + 移动端卡片；所有服务端字段使用安全文本渲染
   ============================================================ */
(function () {
  "use strict";

  var state = { q: "", status: "", role: "", page: 1, pageSize: 20 };
  var resultsEl = null;
  var metaEl = null;
  var paginationEl = null;
  var form = null;
  var qInput = null;
  var statusSelect = null;
  var roleSelect = null;
  var resetBtn = null;
  var localSeq = 0;
  var controller = null;

  function buildUrl() {
    var params = new URLSearchParams();
    if (state.q) params.set("q", state.q);
    if (state.status) params.set("status", state.status);
    if (state.role) params.set("role", state.role);
    if (state.page > 1) params.set("page", String(state.page));
    if (state.pageSize !== 20) params.set("page_size", String(state.pageSize));
    var qs = params.toString();
    return "/admin/users.html" + (qs ? "?" + qs : "");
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
    if (roleSelect) roleSelect.value = state.role;
  }

  function readParams() {
    var params = new URLSearchParams(location.search);
    var rawQ = (params.get("q") || "").trim();
    var q = rawQ.length <= 80 ? rawQ : "";
    var status = params.get("status") || "";
    if (status !== "active" && status !== "disabled") status = "";
    var role = params.get("role") || "";
    if (role !== "user" && role !== "admin") role = "";
    var rawPage = params.get("page") || "1";
    var page = /^[1-9]\d{0,17}$/.test(rawPage) ? Number(rawPage) : 1;
    if (!Number.isSafeInteger(page) || page < 1) page = 1;
    var pageSize = params.get("page_size") === "50" ? 50 : 20;
    state = { q: q, status: status, role: role, page: page, pageSize: pageSize };
    populateForm();
    updateUrl("replace");
  }

  function hasFilters() {
    return !!(state.q || state.status || state.role);
  }

  function validList(data) {
    if (!data || typeof data !== "object") return false;
    if (!Array.isArray(data.items)) return false;
    if (!Number.isInteger(data.total) || data.total < 0) return false;
    if (!Number.isInteger(data.page) || data.page < 1) return false;
    if (!Number.isInteger(data.page_size) || data.page_size < 1) return false;
    for (var i = 0; i < data.items.length; i++) {
      var item = data.items[i];
      if (!item || typeof item !== "object") return false;
      if (!Number.isInteger(item.id) || item.id < 1) return false;
      if (typeof item.username !== "string" || !item.username) return false;
      if (typeof item.role !== "string" || typeof item.status !== "string") return false;
      if (typeof item.created_at !== "string") return false;
    }
    return true;
  }

  function renderTable(items) {
    var wrap = AdminCommon.el("div", "table-wrap desktop-table");
    var table = AdminCommon.el("table", "data-table");
    table.appendChild(AdminCommon.tableHead(["用户 ID", "用户名", "昵称", "角色", "账号状态", "注册时间", "操作"], [0, 5]));

    var tbody = document.createElement("tbody");
    items.forEach(function (user) {
      var tr = document.createElement("tr");
      tr.appendChild(AdminCommon.el("td", "cell-id", "#" + user.id));
      var userTd = AdminCommon.el("td", "cell-username");
      userTd.appendChild(AdminCommon.el("strong", "", user.username));
      tr.appendChild(userTd);
      tr.appendChild(AdminCommon.el("td", "cell-nickname", user.nickname || "—"));
      var roleTd = AdminCommon.el("td", "cell-role");
      roleTd.appendChild(AdminCommon.badge(
        AdminCommon.roleLabel(user.role), user.role === "admin" ? "admin" : "user"));
      tr.appendChild(roleTd);
      var statusTd = AdminCommon.el("td", "cell-status");
      statusTd.appendChild(AdminCommon.badge(
        AdminCommon.statusLabel(user.status), user.status === "active" ? "active" : "disabled"));
      tr.appendChild(statusTd);
      tr.appendChild(AdminCommon.el("td", "cell-time", AdminCommon.formatDateTime(user.created_at)));
      var actionTd = AdminCommon.el("td", "cell-action");
      var link = AdminCommon.el("a", "btn btn-secondary btn-sm", "查看详情");
      link.href = "/admin/user-detail.html?id=" + user.id;
      actionTd.appendChild(link);
      tr.appendChild(actionTd);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  function renderCards(items) {
    var list = AdminCommon.el("div", "mobile-cards");
    items.forEach(function (user) {
      var card = AdminCommon.el("article", "data-card");
      var head = AdminCommon.el("div", "data-card-head");
      var title = AdminCommon.el("div", "data-card-title");
      title.appendChild(AdminCommon.el("strong", "", user.username));
      title.appendChild(AdminCommon.el("span", "data-card-id", "ID #" + user.id));
      head.appendChild(title);
      var badges = AdminCommon.el("div", "data-card-badges");
      badges.appendChild(AdminCommon.badge(
        AdminCommon.roleLabel(user.role), user.role === "admin" ? "admin" : "user"));
      badges.appendChild(AdminCommon.badge(
        AdminCommon.statusLabel(user.status), user.status === "active" ? "active" : "disabled"));
      head.appendChild(badges);
      card.appendChild(head);

      var rows = AdminCommon.el("div", "data-card-rows");
      [
        { label: "昵称", value: user.nickname || "—" },
        { label: "注册时间", value: AdminCommon.formatDateTime(user.created_at) }
      ].forEach(function (row) {
        var line = AdminCommon.el("div", "data-card-row");
        line.appendChild(AdminCommon.el("span", "", row.label));
        line.appendChild(AdminCommon.el("strong", "", row.value));
        rows.appendChild(line);
      });
      card.appendChild(rows);

      var link = AdminCommon.el("a", "btn btn-secondary btn-sm btn-block", "查看详情");
      link.href = "/admin/user-detail.html?id=" + user.id;
      card.appendChild(link);
      list.appendChild(card);
    });
    return list;
  }

  function renderList(data) {
    AdminCommon.clear(metaEl);
    AdminCommon.clear(paginationEl);
    var metaText = "共 " + AdminCommon.formatNumber(data.total) + " 位用户";
    if (hasFilters()) metaText += " · 当前为筛选结果";
    metaEl.appendChild(AdminCommon.el("span", "meta-item", metaText));

    if (data.items.length === 0) {
      if (hasFilters()) {
        AdminCommon.showEmpty(resultsEl, "没有符合条件的用户",
          "请调整搜索关键词或筛选条件后重试。", "重置筛选", resetFilters);
      } else {
        AdminCommon.showEmpty(resultsEl, "暂无用户数据", "当前还没有注册用户。", "刷新数据", loadUsers);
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
        loadUsers();
      },
      onPageSize: function (size) {
        state.pageSize = size;
        state.page = 1;
        updateUrl("push");
        loadUsers();
      }
    });
  }

  async function loadUsers() {
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) return;
    var seq = ++localSeq;
    if (controller) controller.abort();
    controller = new AbortController();
    AdminCommon.clear(metaEl);
    AdminCommon.clear(paginationEl);
    AdminCommon.showLoading(resultsEl, { layout: "table", message: "正在加载用户列表…" });

    var res = await AdminApi.listUsers({
      q: state.q,
      status: state.status,
      role: state.role,
      page: state.page,
      page_size: state.pageSize
    }, { signal: controller.signal });

    if (res.aborted) return;
    if (seq !== localSeq || !AdminAuth.isCurrent(context)) return;

    if (res.ok) {
      if (!validList(res.data)) {
        AdminCommon.showError(resultsEl, "用户列表响应格式异常，请稍后重试。", loadUsers);
        return;
      }
      var data = res.data;
      var totalPages = Math.max(1, Math.ceil(data.total / data.page_size));
      if (data.total > 0 && data.page > totalPages && state.page !== totalPages) {
        state.page = totalPages;
        updateUrl("replace");
        loadUsers();
        return;
      }
      if (data.total === 0 && state.page > 1) {
        state.page = 1;
        updateUrl("replace");
        loadUsers();
        return;
      }
      renderList(data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    AdminCommon.showError(resultsEl, res.message || "用户列表加载失败，请稍后重试。", loadUsers);
  }

  function applyFilters() {
    state.q = qInput ? qInput.value.trim() : "";
    state.status = statusSelect ? statusSelect.value : "";
    state.role = roleSelect ? roleSelect.value : "";
    state.page = 1;
    updateUrl("push");
    loadUsers();
  }

  function resetFilters() {
    state.q = "";
    state.status = "";
    state.role = "";
    state.page = 1;
    populateForm();
    updateUrl("push");
    loadUsers();
  }

  function resetForAuthChange() {
    localSeq++;
    if (controller) {
      controller.abort();
      controller = null;
    }
  }

  function init() {
    resultsEl = document.getElementById("usersResults");
    metaEl = document.getElementById("usersMeta");
    paginationEl = document.getElementById("usersPagination");
    form = document.getElementById("userFilterForm");
    qInput = document.getElementById("filterQ");
    statusSelect = document.getElementById("filterStatus");
    roleSelect = document.getElementById("filterRole");
    resetBtn = document.getElementById("resetFiltersBtn");

    AdminCommon.initShell({
      navKey: "users",
      pageTitle: "用户管理",
      breadcrumb: [{ label: "管理后台", href: "/admin/" }, { label: "用户管理" }]
    });

    readParams();
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        applyFilters();
      });
    }
    if (statusSelect) statusSelect.addEventListener("change", applyFilters);
    if (roleSelect) roleSelect.addEventListener("change", applyFilters);
    if (resetBtn) resetBtn.addEventListener("click", resetFilters);
    window.addEventListener("popstate", function () {
      readParams();
      loadUsers();
    });
    window.addEventListener("admin-auth-cleared", resetForAuthChange);

    if (window.AdminAuth) {
      AdminAuth.requireAuth({
        onReady: function () {
          resetForAuthChange();
          loadUsers();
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
