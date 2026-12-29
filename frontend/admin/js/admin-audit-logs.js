/* ============================================================
   操作日志列表页（S12.4 第五阶段）
   - 数据来源：GET /api/admin/audit-logs（只读，无修改/删除）
   - 支持操作类型、结果、管理员、目标、日期范围筛选与分页
   - 所有字段使用安全文本渲染；不展示 detail_json 全文
   ============================================================ */
(function () {
  "use strict";

  var state = {
    actionType: "", result: "", adminUserId: "", targetType: "",
    targetId: "", startDate: "", endDate: "", page: 1, pageSize: 20
  };
  var resultsEl = null;
  var metaEl = null;
  var paginationEl = null;
  var form = null;
  var filterError = null;
  var fields = {};
  var localSeq = 0;
  var controller = null;

  var KNOWN_ACTIONS = [
    "", "user.disable", "user.enable",
    "heritage.draft.save", "heritage.draft.discard", "heritage.cover.set",
    "heritage.source.create", "heritage.source.update", "heritage.source.delete",
    "heritage.license.update", "heritage.review.create", "heritage.backup.create",
    "heritage.publish", "heritage.publish.sync",
    "artwork.reject", "artwork.hide", "artwork.restore",
    "file.cleanup", "system.backup.create"
  ];

  function validDate(value) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
    var parts = value.split("-");
    var year = Number(parts[0]);
    var month = Number(parts[1]);
    var day = Number(parts[2]);
    if (year < 2000 || year > 2100 || month < 1 || month > 12 || day < 1 || day > 31) return false;
    var date = new Date(Date.UTC(year, month - 1, day));
    return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1
      && date.getUTCDate() === day;
  }

  function buildUrl() {
    var params = new URLSearchParams();
    if (state.actionType) params.set("action_type", state.actionType);
    if (state.result) params.set("result", state.result);
    if (state.adminUserId) params.set("admin_user_id", state.adminUserId);
    if (state.targetType) params.set("target_type", state.targetType);
    if (state.targetId) params.set("target_id", state.targetId);
    if (state.startDate) params.set("start_date", state.startDate);
    if (state.endDate) params.set("end_date", state.endDate);
    if (state.page > 1) params.set("page", String(state.page));
    if (state.pageSize !== 20) params.set("page_size", String(state.pageSize));
    var qs = params.toString();
    return "/admin/audit-logs.html" + (qs ? "?" + qs : "");
  }

  function updateUrl(mode) {
    var url = buildUrl();
    if (location.pathname + location.search === url) return;
    if (mode === "push") history.pushState(null, "", url);
    else history.replaceState(null, "", url);
  }

  function populateForm() {
    if (fields.actionType) fields.actionType.value = state.actionType;
    if (fields.result) fields.result.value = state.result;
    if (fields.adminUserId) fields.adminUserId.value = state.adminUserId;
    if (fields.targetType) fields.targetType.value = state.targetType;
    if (fields.targetId) fields.targetId.value = state.targetId;
    if (fields.startDate) fields.startDate.value = state.startDate;
    if (fields.endDate) fields.endDate.value = state.endDate;
  }

  function readParams() {
    var params = new URLSearchParams(location.search);
    var actionType = (params.get("action_type") || "").trim();
    if (KNOWN_ACTIONS.indexOf(actionType) < 0) actionType = "";
    var result = params.get("result") || "";
    if (result !== "success" && result !== "failed") result = "";
    var adminId = (params.get("admin_user_id") || "").trim();
    if (!/^[1-9]\d{0,11}$/.test(adminId)) adminId = "";
    var targetType = (params.get("target_type") || "").trim();
    if (targetType.length > 30) targetType = "";
    var targetId = (params.get("target_id") || "").trim();
    if (targetId.length > 64) targetId = "";
    var startDate = params.get("start_date") || "";
    if (!validDate(startDate)) startDate = "";
    var endDate = params.get("end_date") || "";
    if (!validDate(endDate)) endDate = "";
    if (startDate && endDate && startDate > endDate) {
      startDate = "";
      endDate = "";
    }
    var rawPage = params.get("page") || "1";
    var page = /^[1-9]\d{0,17}$/.test(rawPage) ? Number(rawPage) : 1;
    if (!Number.isSafeInteger(page) || page < 1) page = 1;
    var pageSize = params.get("page_size") === "50" ? 50 : 20;
    state = {
      actionType: actionType, result: result, adminUserId: adminId,
      targetType: targetType, targetId: targetId, startDate: startDate,
      endDate: endDate, page: page, pageSize: pageSize
    };
    populateForm();
    updateUrl("replace");
  }

  function hasFilters() {
    return !!(state.actionType || state.result || state.adminUserId || state.targetType
      || state.targetId || state.startDate || state.endDate);
  }

  function showFilterError(message) {
    if (!filterError) return;
    filterError.textContent = message || "";
    filterError.hidden = !message;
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
      if (typeof item.action_type !== "string" || typeof item.result !== "string") return false;
      if (typeof item.target_type !== "string" || typeof item.target_id !== "string") return false;
      if (typeof item.reason !== "string" || typeof item.request_id !== "string") return false;
      if (typeof item.created_at !== "string") return false;
      if (item.admin_user_id !== null && !Number.isInteger(item.admin_user_id)) return false;
      if (item.admin_username !== null && typeof item.admin_username !== "string") return false;
    }
    return true;
  }

  function truncateText(text, max) {
    var chars = Array.from(String(text || ""));
    if (chars.length <= max) return chars.join("");
    return chars.slice(0, max).join("") + "…";
  }

  function adminText(item) {
    if (item.admin_username) return item.admin_username + "（ID #" + item.admin_user_id + "）";
    if (item.admin_user_id !== null) return "管理员 #" + item.admin_user_id;
    return "—";
  }

  function targetText(item) {
    if (!item.target_type && !item.target_id) return "—";
    return AdminCommon.targetLabel(item.target_type) + " #" + (item.target_id || "—");
  }

  function renderTable(items) {
    var wrap = AdminCommon.el("div", "table-wrap desktop-table");
    var table = AdminCommon.el("table", "data-table audit-table");
    table.appendChild(AdminCommon.tableHead(["操作时间", "操作者", "操作类型", "操作目标", "结果", "操作原因", "操作"], [0]));
    var tbody = document.createElement("tbody");
    items.forEach(function (item) {
      var tr = document.createElement("tr");
      tr.appendChild(AdminCommon.el("td", "cell-time", AdminCommon.formatDateTime(item.created_at)));
      tr.appendChild(AdminCommon.el("td", "cell-admin", adminText(item)));
      tr.appendChild(AdminCommon.el("td", "cell-action-type", AdminCommon.actionLabel(item.action_type)));
      tr.appendChild(AdminCommon.el("td", "cell-target", targetText(item)));
      var resultTd = AdminCommon.el("td", "cell-result");
      resultTd.appendChild(AdminCommon.badge(
        AdminCommon.resultLabel(item.result), item.result === "success" ? "success" : "failed"));
      tr.appendChild(resultTd);
      tr.appendChild(AdminCommon.el("td", "cell-reason", truncateText(item.reason, 46)));
      var actionTd = AdminCommon.el("td", "cell-action");
      var link = AdminCommon.el("a", "btn btn-secondary btn-sm", "查看详情");
      link.href = "/admin/audit-detail.html?id=" + item.id;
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
    items.forEach(function (item) {
      var card = AdminCommon.el("article", "data-card");
      var head = AdminCommon.el("div", "data-card-head");
      var title = AdminCommon.el("div", "data-card-title");
      title.appendChild(AdminCommon.el("strong", "", AdminCommon.actionLabel(item.action_type)));
      title.appendChild(AdminCommon.el("span", "data-card-id", "日志 #" + item.id));
      head.appendChild(title);
      var badges = AdminCommon.el("div", "data-card-badges");
      badges.appendChild(AdminCommon.badge(
        AdminCommon.resultLabel(item.result), item.result === "success" ? "success" : "failed"));
      head.appendChild(badges);
      card.appendChild(head);

      var rows = AdminCommon.el("div", "data-card-rows");
      [
        { label: "操作时间", value: AdminCommon.formatDateTime(item.created_at) },
        { label: "操作者", value: adminText(item) },
        { label: "操作目标", value: targetText(item) },
        { label: "操作原因", value: truncateText(item.reason, 60) }
      ].forEach(function (row) {
        var line = AdminCommon.el("div", "data-card-row");
        line.appendChild(AdminCommon.el("span", "", row.label));
        line.appendChild(AdminCommon.el("strong", "", row.value));
        rows.appendChild(line);
      });
      card.appendChild(rows);

      var link = AdminCommon.el("a", "btn btn-secondary btn-sm btn-block", "查看详情");
      link.href = "/admin/audit-detail.html?id=" + item.id;
      card.appendChild(link);
      list.appendChild(card);
    });
    return list;
  }

  function renderList(data) {
    AdminCommon.clear(metaEl);
    AdminCommon.clear(paginationEl);
    var metaText = "共 " + AdminCommon.formatNumber(data.total) + " 条操作日志";
    if (hasFilters()) metaText += " · 当前为筛选结果";
    metaEl.appendChild(AdminCommon.el("span", "meta-item", metaText));

    if (data.items.length === 0) {
      if (hasFilters()) {
        AdminCommon.showEmpty(resultsEl, "没有符合条件的操作日志",
          "请调整筛选条件或日期范围后重试。", "重置筛选", resetFilters);
      } else {
        AdminCommon.showEmpty(resultsEl, "暂无操作日志", "当前还没有后台关键操作记录。", "刷新数据", loadLogs);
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
        loadLogs();
      },
      onPageSize: function (size) {
        state.pageSize = size;
        state.page = 1;
        updateUrl("push");
        loadLogs();
      }
    });
  }

  async function loadLogs() {
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) return;
    var seq = ++localSeq;
    if (controller) controller.abort();
    controller = new AbortController();
    AdminCommon.clear(metaEl);
    AdminCommon.clear(paginationEl);
    AdminCommon.showLoading(resultsEl, { layout: "table", message: "正在加载操作日志…" });

    var res = await AdminApi.listAuditLogs({
      action_type: state.actionType,
      result: state.result,
      admin_user_id: state.adminUserId,
      target_type: state.targetType,
      target_id: state.targetId,
      start_date: state.startDate,
      end_date: state.endDate,
      page: state.page,
      page_size: state.pageSize
    }, { signal: controller.signal });

    if (res.aborted) return;
    if (seq !== localSeq || !AdminAuth.isCurrent(context)) return;

    if (res.ok) {
      if (!validList(res.data)) {
        AdminCommon.showError(resultsEl, "操作日志响应格式异常，请稍后重试。", loadLogs);
        return;
      }
      var data = res.data;
      var totalPages = Math.max(1, Math.ceil(data.total / data.page_size));
      if (data.total > 0 && data.page > totalPages && state.page !== totalPages) {
        state.page = totalPages;
        updateUrl("replace");
        loadLogs();
        return;
      }
      if (data.total === 0 && state.page > 1) {
        state.page = 1;
        updateUrl("replace");
        loadLogs();
        return;
      }
      renderList(data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    AdminCommon.showError(resultsEl, res.message || "操作日志加载失败，请稍后重试。", loadLogs);
  }

  function applyFilters() {
    showFilterError("");
    var adminId = fields.adminUserId ? fields.adminUserId.value.trim() : "";
    if (adminId && !/^[1-9]\d{0,11}$/.test(adminId)) {
      showFilterError("管理员 ID 应为 1–12 位正整数。");
      fields.adminUserId.focus();
      return;
    }
    var startDate = fields.startDate ? fields.startDate.value : "";
    var endDate = fields.endDate ? fields.endDate.value : "";
    if (startDate && endDate && startDate > endDate) {
      showFilterError("开始日期不能晚于结束日期。");
      fields.endDate.focus();
      return;
    }
    state.actionType = fields.actionType ? fields.actionType.value : "";
    state.result = fields.result ? fields.result.value : "";
    state.adminUserId = adminId;
    state.targetType = fields.targetType ? fields.targetType.value.trim() : "";
    state.targetId = fields.targetId ? fields.targetId.value.trim() : "";
    state.startDate = startDate;
    state.endDate = endDate;
    state.page = 1;
    updateUrl("push");
    loadLogs();
  }

  function resetFilters() {
    state = {
      actionType: "", result: "", adminUserId: "", targetType: "",
      targetId: "", startDate: "", endDate: "", page: 1, pageSize: state.pageSize
    };
    populateForm();
    showFilterError("");
    updateUrl("push");
    loadLogs();
  }

  function resetForAuthChange() {
    localSeq++;
    if (controller) {
      controller.abort();
      controller = null;
    }
  }

  function init() {
    resultsEl = document.getElementById("auditResults");
    metaEl = document.getElementById("auditMeta");
    paginationEl = document.getElementById("auditPagination");
    form = document.getElementById("auditFilterForm");
    filterError = document.getElementById("auditFilterError");
    fields = {
      actionType: document.getElementById("filterActionType"),
      result: document.getElementById("filterResult"),
      adminUserId: document.getElementById("filterAdminId"),
      targetType: document.getElementById("filterTargetType"),
      targetId: document.getElementById("filterTargetId"),
      startDate: document.getElementById("filterStartDate"),
      endDate: document.getElementById("filterEndDate")
    };

    AdminCommon.initShell({
      navKey: "audit",
      pageTitle: "操作日志",
      breadcrumb: [{ label: "管理后台", href: "/admin/" }, { label: "操作日志" }]
    });

    readParams();
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        applyFilters();
      });
    }
    if (fields.actionType) fields.actionType.addEventListener("change", applyFilters);
    if (fields.result) fields.result.addEventListener("change", applyFilters);
    var resetBtn = document.getElementById("resetAuditFiltersBtn");
    if (resetBtn) resetBtn.addEventListener("click", resetFilters);
    window.addEventListener("popstate", function () {
      readParams();
      showFilterError("");
      loadLogs();
    });
    window.addEventListener("admin-auth-cleared", resetForAuthChange);

    if (window.AdminAuth) {
      AdminAuth.requireAuth({
        onReady: function () {
          resetForAuthChange();
          loadLogs();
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
