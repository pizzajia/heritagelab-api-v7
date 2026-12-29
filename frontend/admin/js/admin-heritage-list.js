/* ============================================================
   非遗资料列表页（S12.5-03）
   - 数据来源：GET /api/admin/heritage、GET /api/admin/heritage/consistency
   - 只展示后端返回的封面/草稿/审核状态，不在浏览器自行推算审核结论
   - 关键词/分类/级别筛选、分页、每页数量、URL 状态保留
   - 一致性检查只读展示，不提供自动修复
   ============================================================ */
(function () {
  "use strict";

  var state = { q: "", category: "", level: "", page: 1, pageSize: 20 };
  var resultsEl = null;
  var metaEl = null;
  var paginationEl = null;
  var form = null;
  var qInput = null;
  var categorySelect = null;
  var levelSelect = null;
  var consistencyBody = null;
  var consistencyStatus = null;
  var consistencyBtn = null;
  var listSeq = 0;
  var consistencySeq = 0;
  var listController = null;
  var consistencyController = null;

  function buildUrl() {
    var params = new URLSearchParams();
    if (state.q) params.set("q", state.q);
    if (state.category) params.set("category", state.category);
    if (state.level) params.set("level", state.level);
    if (state.page > 1) params.set("page", String(state.page));
    if (state.pageSize !== 20) params.set("page_size", String(state.pageSize));
    var qs = params.toString();
    return "/admin/heritage.html" + (qs ? "?" + qs : "");
  }

  function updateUrl(mode) {
    var url = buildUrl();
    if (location.pathname + location.search === url) return;
    if (mode === "push") history.pushState(null, "", url);
    else history.replaceState(null, "", url);
  }

  function ensureSelectOption(select, value) {
    if (!select || !value) return;
    var exists = Array.from(select.options).some(function (opt) { return opt.value === value; });
    if (!exists) {
      var option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      select.appendChild(option);
    }
  }

  function populateForm() {
    if (qInput) qInput.value = state.q;
    ensureSelectOption(categorySelect, state.category);
    ensureSelectOption(levelSelect, state.level);
    if (categorySelect) categorySelect.value = state.category;
    if (levelSelect) levelSelect.value = state.level;
  }

  function readParams() {
    var params = new URLSearchParams(location.search);
    var rawQ = (params.get("q") || "").trim();
    var q = rawQ.length <= 80 ? rawQ : "";
    var rawCategory = (params.get("category") || "").trim();
    var category = rawCategory.length <= 80 ? rawCategory : "";
    var rawLevel = (params.get("level") || "").trim();
    var level = rawLevel.length <= 80 ? rawLevel : "";
    var rawPage = params.get("page") || "1";
    var page = /^[1-9]\d{0,17}$/.test(rawPage) ? Number(rawPage) : 1;
    if (!Number.isSafeInteger(page) || page < 1) page = 1;
    var pageSize = params.get("page_size") === "50" ? 50 : 20;
    state = { q: q, category: category, level: level, page: page, pageSize: pageSize };
    populateForm();
    updateUrl("replace");
  }

  function hasFilters() {
    return !!(state.q || state.category || state.level);
  }

  function validList(data) {
    if (!data || typeof data !== "object") return false;
    if (!Array.isArray(data.items) || !Array.isArray(data.categories)) return false;
    if (!Number.isInteger(data.total) || data.total < 0) return false;
    if (!Number.isInteger(data.page) || data.page < 1) return false;
    if (!Number.isInteger(data.page_size) || data.page_size < 1) return false;
    for (var i = 0; i < data.items.length; i++) {
      var item = data.items[i];
      if (!item || typeof item !== "object") return false;
      if (!Number.isInteger(item.id) || item.id < 1) return false;
      if (typeof item.name !== "string" || !item.name) return false;
      if (typeof item.category !== "string") return false;
      if (typeof item.cover_state !== "string" || typeof item.license_state !== "string") return false;
      if (typeof item.draft_state !== "string" || typeof item.review_state !== "string") return false;
    }
    return true;
  }

  function reviewBadgeVariant(value) {
    if (value === "approved") return "success";
    if (value === "changes_required" || value === "round_order_invalid") return "danger";
    if (value === "round1_passed") return "info";
    if (value === "pending") return "warn";
    return "neutral";
  }

  function draftBadgeVariant(value) {
    if (value === "draft") return "warn";
    if (value === "corrupt") return "danger";
    return "neutral";
  }

  function coverNode(item) {
    var box = AdminCommon.el("span", "cover-cell");
    if (item.cover_state === "authorized_image") {
      var img = document.createElement("img");
      img.className = "cover-thumb";
      img.alt = item.name + " 已授权封面";
      img.src = "/api/heritage/" + item.id + "/image";
      img.addEventListener("error", function () {
        img.hidden = true;
        box.insertBefore(glyphNode(item.name), img);
      });
      box.appendChild(img);
      box.appendChild(AdminCommon.el("span", "", "已授权图片"));
    } else {
      box.appendChild(glyphNode(item.name));
      box.appendChild(AdminCommon.el("span", "", "汉字封面"));
    }
    return box;
  }

  function glyphNode(name) {
    var chars = Array.from(name || "遗");
    var glyph = AdminCommon.el("span", "cover-glyph", chars[0] || "遗");
    glyph.setAttribute("aria-hidden", "true");
    return glyph;
  }

  function renderTable(items) {
    var wrap = AdminCommon.el("div", "table-wrap desktop-table");
    var table = AdminCommon.el("table", "data-table");
    table.appendChild(AdminCommon.tableHead(["ID", "项目名称", "分类 / 级别", "地区", "封面状态", "草稿与审核", "更新时间", "操作"], [0, 6]));

    var tbody = document.createElement("tbody");
    items.forEach(function (item) {
      var tr = document.createElement("tr");
      tr.appendChild(AdminCommon.el("td", "cell-id", "#" + item.id));

      var nameTd = AdminCommon.el("td", "cell-heritage-name");
      nameTd.appendChild(AdminCommon.el("strong", "", item.name));
      nameTd.appendChild(AdminCommon.el("small", "", "正式 ID 与名称受保护，不可编辑"));
      tr.appendChild(nameTd);

      var categoryTd = AdminCommon.el("td", "");
      categoryTd.appendChild(AdminCommon.el("div", "", item.category || "—"));
      categoryTd.appendChild(AdminCommon.el("small", "hint", item.level || "级别未填写"));
      tr.appendChild(categoryTd);

      tr.appendChild(AdminCommon.el("td", "", item.region || "—"));

      var coverTd = AdminCommon.el("td", "");
      coverTd.appendChild(coverNode(item));
      tr.appendChild(coverTd);

      var statusTd = AdminCommon.el("td", "");
      var badges = AdminCommon.el("div", "badge-row");
      badges.appendChild(AdminCommon.badge(
        AdminCommon.heritageDraftLabel(item.draft_state), draftBadgeVariant(item.draft_state)));
      badges.appendChild(AdminCommon.badge(
        AdminCommon.heritageReviewLabel(item.review_state), reviewBadgeVariant(item.review_state)));
      statusTd.appendChild(badges);
      tr.appendChild(statusTd);

      tr.appendChild(AdminCommon.el("td", "cell-time", AdminCommon.formatDateTime(item.updated_at)));

      var actionTd = AdminCommon.el("td", "cell-action");
      var actions = AdminCommon.el("div", "record-actions");
      var detailLink = AdminCommon.el("a", "btn btn-secondary btn-sm", "查看详情");
      detailLink.href = "/admin/heritage-detail.html?id=" + item.id;
      actions.appendChild(detailLink);
      var editLink = AdminCommon.el("a", "btn btn-ghost btn-sm", "编辑草稿");
      editLink.href = "/admin/heritage-edit.html?id=" + item.id;
      actions.appendChild(editLink);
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
      title.appendChild(AdminCommon.el("strong", "", item.name));
      title.appendChild(AdminCommon.el("span", "data-card-id", "ID #" + item.id));
      head.appendChild(title);
      var badges = AdminCommon.el("div", "data-card-badges");
      badges.appendChild(AdminCommon.badge(
        AdminCommon.heritageDraftLabel(item.draft_state), draftBadgeVariant(item.draft_state)));
      badges.appendChild(AdminCommon.badge(
        AdminCommon.heritageReviewLabel(item.review_state), reviewBadgeVariant(item.review_state)));
      head.appendChild(badges);
      card.appendChild(head);

      var rows = AdminCommon.el("div", "data-card-rows");
      [
        { label: "分类 / 级别", value: (item.category || "—") + " / " + (item.level || "未填写") },
        { label: "地区", value: item.region || "—" },
        { label: "封面状态", value: AdminCommon.heritageCoverLabel(item.cover_state) },
        { label: "更新时间", value: AdminCommon.formatDateTime(item.updated_at) }
      ].forEach(function (row) {
        var line = AdminCommon.el("div", "data-card-row");
        line.appendChild(AdminCommon.el("span", "", row.label));
        line.appendChild(AdminCommon.el("strong", "", row.value));
        rows.appendChild(line);
      });
      card.appendChild(rows);

      var actions = AdminCommon.el("div", "record-actions");
      var detailLink = AdminCommon.el("a", "btn btn-secondary btn-sm btn-block", "查看详情");
      detailLink.href = "/admin/heritage-detail.html?id=" + item.id;
      actions.appendChild(detailLink);
      var editLink = AdminCommon.el("a", "btn btn-ghost btn-sm btn-block", "编辑草稿");
      editLink.href = "/admin/heritage-edit.html?id=" + item.id;
      actions.appendChild(editLink);
      card.appendChild(actions);
      list.appendChild(card);
    });
    return list;
  }

  function syncCategoryOptions(categories) {
    if (!categorySelect) return;
    var current = state.category;
    AdminCommon.clear(categorySelect);
    var all = document.createElement("option");
    all.value = "";
    all.textContent = "全部分类";
    categorySelect.appendChild(all);
    (categories || []).forEach(function (name) {
      var option = document.createElement("option");
      option.value = name;
      option.textContent = name;
      categorySelect.appendChild(option);
    });
    ensureSelectOption(categorySelect, current);
    categorySelect.value = current;
  }

  function renderList(data) {
    syncCategoryOptions(data.categories);
    AdminCommon.clear(metaEl);
    AdminCommon.clear(paginationEl);
    var metaText = "共 " + AdminCommon.formatNumber(data.total) + " 项非遗资料";
    if (hasFilters()) metaText += " · 当前为筛选结果";
    metaEl.appendChild(AdminCommon.el("span", "meta-item", metaText));

    if (data.items.length === 0) {
      if (hasFilters()) {
        AdminCommon.showEmpty(resultsEl, "没有符合条件的非遗资料",
          "请调整关键词或筛选条件后重试。", "重置筛选", resetFilters);
      } else {
        AdminCommon.showEmpty(resultsEl, "暂无非遗资料", "当前数据库还没有正式非遗资料。", "刷新数据", loadList);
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
    AdminCommon.showLoading(resultsEl, { layout: "table", message: "正在加载非遗资料…" });

    var res = await AdminApi.listHeritage({
      q: state.q,
      category: state.category,
      level: state.level,
      page: state.page,
      page_size: state.pageSize
    }, { signal: listController.signal });

    if (res.aborted) return;
    if (seq !== listSeq || !AdminAuth.isCurrent(context)) return;

    if (res.ok) {
      if (!validList(res.data)) {
        AdminCommon.showError(resultsEl, "非遗资料列表响应格式异常，请稍后重试。", loadList);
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
    AdminCommon.showError(resultsEl, res.message || "非遗资料列表加载失败，请稍后重试。", loadList);
  }

  /* ---------- 一致性检查（只读） ---------- */

  function diffKindLabel(kind) {
    if (kind === "missing_in_db") return "JSON 有但数据库缺失";
    if (kind === "missing_in_json") return "数据库有但 JSON 缺失";
    return "字段值不一致";
  }

  function renderConsistency(data) {
    AdminCommon.clear(consistencyBody);
    if (consistencyStatus) {
      consistencyStatus.hidden = false;
      consistencyStatus.className = "consistency-status "
        + (data.consistent ? "consistency-status-ok" : "consistency-status-warn");
      consistencyStatus.textContent = data.consistent ? "一致" : "存在差异";
    }
    var meta = AdminCommon.el("div", "consistency-meta");
    [
      { label: "数据库", value: data.db_total + " 条" },
      { label: "JSON", value: data.json_total + " 条" },
      { label: "差异", value: data.diff_count + " 项" },
      { label: "重复 ID", value: data.duplicate_ids.length ? data.duplicate_ids.join("、") : "无" },
      { label: "检查时间", value: AdminCommon.formatDateTime(data.checked_at) }
    ].forEach(function (item) {
      var span = AdminCommon.el("span", "");
      span.appendChild(document.createTextNode(item.label + "："));
      span.appendChild(AdminCommon.el("strong", "", item.value));
      meta.appendChild(span);
    });
    consistencyBody.appendChild(meta);

    if (!data.consistent) {
      var diffBox = AdminCommon.el("div", "consistency-diffs");
      if (data.diffs.length) {
        data.diffs.forEach(function (diff) {
          var line = AdminCommon.el("div", "consistency-diff-item");
          line.appendChild(AdminCommon.el("strong", "", "ID #" + (diff.id == null ? "—" : diff.id)));
          line.appendChild(AdminCommon.el("span", "", "字段：" + (diff.field || "—")));
          line.appendChild(AdminCommon.el("span", "", "差异类型：" + diffKindLabel(diff.kind)));
          diffBox.appendChild(line);
        });
      }
      if (data.missing_in_db.length) {
        diffBox.appendChild(AdminCommon.el("div", "consistency-diff-item",
          "数据库缺失 ID：" + data.missing_in_db.join("、")));
      }
      if (data.missing_in_json.length) {
        diffBox.appendChild(AdminCommon.el("div", "consistency-diff-item",
          "JSON 缺失 ID：" + data.missing_in_json.join("、")));
      }
      consistencyBody.appendChild(diffBox);
      var warn = AdminCommon.el("div", "notice-box notice-warn");
      warn.appendChild(AdminCommon.el("p", "", "发现差异时后台不会自动修复或覆盖数据，请按运维流程核对处理后再发布。"));
      consistencyBody.appendChild(warn);
    } else {
      consistencyBody.appendChild(AdminCommon.recordEmpty(
        "数据库与 JSON 当前一致，共 13 项正式资料。"));
    }
  }

  function renderConsistencyError(message) {
    AdminCommon.clear(consistencyBody);
    if (consistencyStatus) consistencyStatus.hidden = true;
    var box = AdminCommon.el("div", "notice-box notice-danger");
    var iconWrap = AdminCommon.el("span", "notice-icon");
    iconWrap.appendChild(AdminCommon.icon("alert", 18));
    box.appendChild(iconWrap);
    box.appendChild(AdminCommon.el("p", "", message || "一致性检查失败，请稍后点击“重新检查”。"));
    consistencyBody.appendChild(box);
  }

  async function loadConsistency() {
    if (!consistencyBody) return;
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) return;
    var seq = ++consistencySeq;
    if (consistencyController) consistencyController.abort();
    consistencyController = new AbortController();
    if (consistencyBtn) AdminCommon.setButtonBusy(consistencyBtn, true, "检查中…", "重新检查");
    AdminCommon.showLoading(consistencyBody, { layout: "table", message: "正在核对数据库与 JSON 一致性…" });
    if (consistencyStatus) consistencyStatus.hidden = true;

    var res = await AdminApi.getHeritageConsistency({ signal: consistencyController.signal });
    if (res.aborted) return;
    if (seq !== consistencySeq || !AdminAuth.isCurrent(context)) return;
    if (consistencyBtn) AdminCommon.setButtonBusy(consistencyBtn, false, "检查中…", "重新检查");

    if (res.ok) {
      var data = res.data;
      if (!data || typeof data !== "object" || typeof data.consistent !== "boolean"
          || !Array.isArray(data.diffs) || !Array.isArray(data.duplicate_ids)
          || !Array.isArray(data.missing_in_db) || !Array.isArray(data.missing_in_json)
          || !Number.isInteger(data.diff_count) || !Number.isInteger(data.db_total)
          || !Number.isInteger(data.json_total) || typeof data.checked_at !== "string") {
        renderConsistencyError("一致性检查响应格式异常，请稍后重新检查。");
        return;
      }
      renderConsistency(data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    renderConsistencyError(res.message || "一致性检查失败，请稍后重新检查。");
  }

  /* ---------- 筛选与事件 ---------- */

  function applyFilters() {
    state.q = qInput ? qInput.value.trim() : "";
    state.category = categorySelect ? categorySelect.value : "";
    state.level = levelSelect ? levelSelect.value : "";
    state.page = 1;
    updateUrl("push");
    loadList();
  }

  function resetFilters() {
    state.q = "";
    state.category = "";
    state.level = "";
    state.page = 1;
    populateForm();
    updateUrl("push");
    loadList();
  }

  function resetForAuthChange() {
    listSeq++;
    consistencySeq++;
    if (listController) {
      listController.abort();
      listController = null;
    }
    if (consistencyController) {
      consistencyController.abort();
      consistencyController = null;
    }
    if (consistencyStatus) consistencyStatus.hidden = true;
  }

  function init() {
    resultsEl = document.getElementById("heritageResults");
    metaEl = document.getElementById("heritageMeta");
    paginationEl = document.getElementById("heritagePagination");
    form = document.getElementById("heritageFilterForm");
    qInput = document.getElementById("filterQ");
    categorySelect = document.getElementById("filterCategory");
    levelSelect = document.getElementById("filterLevel");
    consistencyBody = document.getElementById("consistencyBody");
    consistencyStatus = document.getElementById("consistencyStatus");
    consistencyBtn = document.getElementById("consistencyRefreshBtn");
    var consistencyIcon = document.getElementById("consistencyIcon");
    if (consistencyIcon) consistencyIcon.appendChild(AdminCommon.icon("shield", 20));

    AdminCommon.initShell({
      navKey: "heritage",
      pageTitle: "资料管理",
      breadcrumb: [{ label: "管理后台", href: "/admin/" }, { label: "资料管理" }]
    });

    readParams();
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        applyFilters();
      });
    }
    if (categorySelect) categorySelect.addEventListener("change", applyFilters);
    if (levelSelect) levelSelect.addEventListener("change", applyFilters);
    var resetBtn = document.getElementById("resetFiltersBtn");
    if (resetBtn) resetBtn.addEventListener("click", resetFilters);
    var refreshBtn = document.getElementById("refreshListBtn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", function () {
        loadList();
        loadConsistency();
      });
    }
    if (consistencyBtn) consistencyBtn.addEventListener("click", loadConsistency);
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
          loadConsistency();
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
