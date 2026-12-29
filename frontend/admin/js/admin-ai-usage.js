/* ============================================================
   AI 使用统计页（S12.6-02）
   - 只读接口：/api/admin/ai-usage/summary、/records、/config
   - 按日期/功能/状态筛选、异常筛选、脱敏请求元数据分页
   - 不展示问答正文、提示词、私人图片、密钥；不提供调额或自动重试
   ============================================================ */
(function () {
  "use strict";

  var state = {
    startDate: "", endDate: "", featureType: "", status: "",
    anomalyOnly: false, page: 1, pageSize: 20
  };
  var summaryRoot = null;
  var configRoot = null;
  var recordsRoot = null;
  var recordsMeta = null;
  var paginationEl = null;
  var form = null;
  var fields = {};
  var loadSeq = 0;
  var controllers = [];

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
    if (state.startDate) params.set("start_date", state.startDate);
    if (state.endDate) params.set("end_date", state.endDate);
    if (state.featureType) params.set("feature_type", state.featureType);
    if (state.status) params.set("status", state.status);
    if (state.anomalyOnly) params.set("anomaly_only", "1");
    if (state.page > 1) params.set("page", String(state.page));
    if (state.pageSize !== 20) params.set("page_size", String(state.pageSize));
    var qs = params.toString();
    return "/admin/ai-usage.html" + (qs ? "?" + qs : "");
  }

  function updateUrl(mode) {
    var url = buildUrl();
    if (location.pathname + location.search === url) return;
    if (mode === "push") history.pushState(null, "", url);
    else history.replaceState(null, "", url);
  }

  function populateForm() {
    if (fields.startDate) fields.startDate.value = state.startDate;
    if (fields.endDate) fields.endDate.value = state.endDate;
    if (fields.feature) fields.feature.value = state.featureType;
    if (fields.status) fields.status.value = state.status;
    if (fields.anomaly) fields.anomaly.checked = state.anomalyOnly;
  }

  function readParams() {
    var params = new URLSearchParams(location.search);
    var startDate = params.get("start_date") || "";
    if (!validDate(startDate)) startDate = "";
    var endDate = params.get("end_date") || "";
    if (!validDate(endDate)) endDate = "";
    if (startDate && endDate && startDate > endDate) {
      startDate = "";
      endDate = "";
    }
    var feature = params.get("feature_type") || "";
    if (feature !== "chat" && feature !== "image") feature = "";
    var status = params.get("status") || "";
    if (["pending", "success", "failed", "unknown", "timeout", "rejected"].indexOf(status) < 0) {
      status = "";
    }
    var anomalyOnly = params.get("anomaly_only") === "1";
    var rawPage = params.get("page") || "1";
    var page = /^[1-9]\d{0,17}$/.test(rawPage) ? Number(rawPage) : 1;
    if (!Number.isSafeInteger(page) || page < 1) page = 1;
    var pageSize = params.get("page_size") === "50" ? 50 : 20;
    state = {
      startDate: startDate, endDate: endDate, featureType: feature,
      status: status, anomalyOnly: anomalyOnly, page: page, pageSize: pageSize
    };
    populateForm();
    updateUrl("replace");
  }

  function hasFilters() {
    return !!(state.startDate || state.endDate || state.featureType
      || state.status || state.anomalyOnly);
  }

  function statusVariant(status) {
    if (status === "success") return "success";
    if (status === "unknown" || status === "timeout") return "warn";
    if (status === "failed" || status === "rejected") return "danger";
    return "info";
  }

  function statCard(label, value, note) {
    var card = AdminCommon.el("div", "stat-card");
    var head = AdminCommon.el("div", "stat-head");
    head.appendChild(AdminCommon.el("span", "stat-label", label));
    card.appendChild(head);
    card.appendChild(AdminCommon.el("strong", "stat-value", AdminCommon.formatNumber(value)));
    if (note) card.appendChild(AdminCommon.el("p", "stat-note", note));
    return card;
  }

  function renderSummary(data) {
    AdminCommon.clear(summaryRoot);
    var wrap = AdminCommon.el("section", "overview-wrap");
    var range = data.date_range || {};
    var meta = AdminCommon.el("div", "overview-meta");
    meta.appendChild(AdminCommon.el("span", "",
      "统计区间：" + (range.start_date || "—") + " 至 " + (range.end_date || "—")
      + "（" + (data.timezone || "Asia/Shanghai") + "，每日 " + (data.reset_time || "00:00") + " 重置）"));
    meta.appendChild(AdminCommon.el("span", "", "生成时间：" + AdminCommon.formatDateTime(data.generated_at)));
    wrap.appendChild(meta);

    var totals = data.totals || {};
    var anomalies = data.anomalies || {};
    var grid = AdminCommon.el("div", "stat-grid");
    grid.appendChild(statCard("区间总请求", totals.total || 0, "仅聚合计数，不含正文"));
    grid.appendChild(statCard("占用额度", totals.counted || 0, "success / pending / unknown"));
    grid.appendChild(statCard("不占用额度", totals.not_counted || 0, "failed / timeout / rejected"));
    grid.appendChild(statCard("异常合计", anomalies.total || 0,
      "unknown " + (anomalies.unknown || 0) + " · timeout " + (anomalies.timeout || 0)
      + " · failed " + (anomalies.failed || 0) + " · pending " + (anomalies.pending || 0)));
    wrap.appendChild(grid);

    var notice = AdminCommon.el("div", "notice-box notice-warn");
    notice.appendChild(AdminCommon.el("p", "",
      "图片结果未知（unknown）共 " + (anomalies.unknown_image || 0)
      + " 条：占用额度且不会自动重试，请按原任务人工对账。"));
    wrap.appendChild(notice);

    var byFeature = data.by_feature || {};
    var featureGrid = AdminCommon.el("div", "detail-grid");
    ["chat", "image"].forEach(function (key) {
      var info = byFeature[key] || { total: 0, by_status: {} };
      var card = AdminCommon.el("section", "info-card");
      var head = AdminCommon.el("div", "info-card-head");
      head.appendChild(AdminCommon.el("h3", "info-card-title",
        AdminCommon.aiFeatureLabel(key) + "（共 " + AdminCommon.formatNumber(info.total || 0) + " 次）"));
      card.appendChild(head);
      var body = AdminCommon.el("div", "info-card-body");
      var rows = AdminCommon.el("div", "detail-rows");
      Object.keys(info.by_status || {}).forEach(function (st) {
        var line = AdminCommon.el("div", "detail-row");
        line.appendChild(AdminCommon.el("span", "detail-label", AdminCommon.aiStatusLabel(st)));
        line.appendChild(AdminCommon.el("span", "detail-value",
          AdminCommon.formatNumber((info.by_status || {})[st])));
        rows.appendChild(line);
      });
      body.appendChild(rows);
      card.appendChild(body);
      featureGrid.appendChild(card);
    });
    wrap.appendChild(featureGrid);

    var byDate = Array.isArray(data.by_date) ? data.by_date : [];
    var datePanel = AdminCommon.el("section", "panel");
    var dateHead = AdminCommon.el("div", "panel-head");
    dateHead.appendChild(AdminCommon.el("h2", "panel-title", "按日期统计"));
    datePanel.appendChild(dateHead);
    var dateBody = AdminCommon.el("div", "panel-body");
    if (!byDate.length) {
      dateBody.appendChild(AdminCommon.recordEmpty("所选日期区间暂无调用记录。"));
    } else {
      var tableWrap = AdminCommon.el("div", "table-wrap desktop-table");
      var table = AdminCommon.el("table", "data-table");
      table.appendChild(AdminCommon.tableHead(["日期", "总数", "问答", "生图", "成功", "失败", "未知", "超时", "处理中", "已拒绝"], [1, 2, 3, 4, 5, 6, 7, 8, 9]));
      var tbody = document.createElement("tbody");
      byDate.forEach(function (row) {
        var tr = document.createElement("tr");
        tr.appendChild(AdminCommon.el("td", "cell-time", row.date || "—"));
        tr.appendChild(AdminCommon.el("td", "", AdminCommon.formatNumber(row.total || 0)));
        tr.appendChild(AdminCommon.el("td", "", AdminCommon.formatNumber(row.chat || 0)));
        tr.appendChild(AdminCommon.el("td", "", AdminCommon.formatNumber(row.image || 0)));
        var st = row.by_status || {};
        ["success", "failed", "unknown", "timeout", "pending", "rejected"].forEach(function (key) {
          tr.appendChild(AdminCommon.el("td", "", AdminCommon.formatNumber(st[key] || 0)));
        });
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      tableWrap.appendChild(table);
      dateBody.appendChild(tableWrap);
    }
    datePanel.appendChild(dateBody);
    wrap.appendChild(datePanel);

    summaryRoot.appendChild(wrap);
  }

  function renderConfig(data) {
    AdminCommon.clear(configRoot);
    var panel = AdminCommon.el("section", "panel");
    var head = AdminCommon.el("div", "panel-head");
    head.appendChild(AdminCommon.el("h2", "panel-title", "每日额度配置（只读）"));
    panel.appendChild(head);
    var body = AdminCommon.el("div", "panel-body");
    var rows = AdminCommon.el("div", "detail-rows");
    var limits = data.daily_limits || {};
    var line1 = AdminCommon.el("div", "detail-row");
    line1.appendChild(AdminCommon.el("span", "detail-label", "AI 问答每日额度"));
    line1.appendChild(AdminCommon.el("span", "detail-value",
      AdminCommon.formatNumber(limits.chat || 0) + " 次 / 人 / 天"));
    rows.appendChild(line1);
    var line2 = AdminCommon.el("div", "detail-row");
    line2.appendChild(AdminCommon.el("span", "detail-label", "AI 图片生成每日额度"));
    line2.appendChild(AdminCommon.el("span", "detail-value",
      AdminCommon.formatNumber(limits.image || 0) + " 次 / 人 / 天"));
    rows.appendChild(line2);
    var line3 = AdminCommon.el("div", "detail-row");
    line3.appendChild(AdminCommon.el("span", "detail-label", "重置规则"));
    line3.appendChild(AdminCommon.el("span", "detail-value",
      (data.timezone || "Asia/Shanghai") + " 每日 " + (data.reset_time || "00:00") + "，两项额度独立计算"));
    rows.appendChild(line3);
    var line4 = AdminCommon.el("div", "detail-row");
    line4.appendChild(AdminCommon.el("span", "detail-label", "占用额度状态"));
    line4.appendChild(AdminCommon.el("span", "detail-value",
      (data.counted_statuses || []).map(AdminCommon.aiStatusLabel).join("、") || "—"));
    rows.appendChild(line4);
    var line5 = AdminCommon.el("div", "detail-row");
    line5.appendChild(AdminCommon.el("span", "detail-label", "不占用额度状态"));
    line5.appendChild(AdminCommon.el("span", "detail-value",
      (data.not_counted_statuses || []).map(AdminCommon.aiStatusLabel).join("、") || "—"));
    rows.appendChild(line5);
    body.appendChild(rows);
    body.appendChild(AdminCommon.el("p", "hint",
      "本页仅只读展示当前配置，不提供按用户调额、unknown 自动重试或修改请求状态。"));
    panel.appendChild(body);
    configRoot.appendChild(panel);
  }

  function renderRecords(data) {
    AdminCommon.clear(recordsMeta);
    AdminCommon.clear(paginationEl);
    AdminCommon.clear(recordsRoot);
    var metaText = "共 " + AdminCommon.formatNumber(data.total) + " 条脱敏调用记录";
    if (hasFilters()) metaText += " · 当前为筛选结果";
    recordsMeta.appendChild(AdminCommon.el("span", "meta-item", metaText));

    if (!data.items.length) {
      if (hasFilters()) {
        AdminCommon.showEmpty(recordsRoot, "没有符合条件的调用记录",
          "请调整日期、功能、状态或异常筛选后重试。", "重置筛选", resetFilters);
      } else {
        AdminCommon.showEmpty(recordsRoot, "暂无调用记录", "当前还没有 AI 使用记录。", "刷新数据", loadRecords);
      }
      return;
    }

    var wrap = AdminCommon.el("div", "table-wrap desktop-table");
    var table = AdminCommon.el("table", "data-table");
    table.appendChild(AdminCommon.tableHead(["ID", "时间", "功能", "状态", "供应商 / 模型", "错误摘要", "用量 / 估算费用", "完成时间"], [0, 1, 6, 7]));
    var tbody = document.createElement("tbody");
    data.items.forEach(function (item) {
      var tr = document.createElement("tr");
      tr.appendChild(AdminCommon.el("td", "cell-id", "#" + item.id));
      tr.appendChild(AdminCommon.el("td", "cell-time", AdminCommon.formatDateTime(item.created_at)));
      tr.appendChild(AdminCommon.el("td", "", AdminCommon.aiFeatureLabel(item.feature_type)));
      var statusTd = AdminCommon.el("td", "");
      statusTd.appendChild(AdminCommon.badge(
        AdminCommon.aiStatusLabel(item.status), statusVariant(item.status)));
      if (item.is_anomaly) statusTd.appendChild(AdminCommon.el("small", "hint", "异常"));
      tr.appendChild(statusTd);
      tr.appendChild(AdminCommon.el("td", "",
        (item.provider || "—") + " / " + (item.model || "—")));
      tr.appendChild(AdminCommon.el("td", "cell-reason", item.error_code || "—"));
      var usage = [];
      if (item.feature_type === "chat") {
        usage.push("输入 " + AdminCommon.formatNumber(item.tokens_in || 0)
          + " / 输出 " + AdminCommon.formatNumber(item.tokens_out || 0));
      } else {
        usage.push("图片 " + AdminCommon.formatNumber(item.images || 0) + " 张");
      }
      if (item.estimated_cost !== null && item.estimated_cost !== undefined) {
        usage.push("估算 " + item.estimated_cost);
      }
      tr.appendChild(AdminCommon.el("td", "", usage.join(" · ")));
      tr.appendChild(AdminCommon.el("td", "cell-time", AdminCommon.formatDateTime(item.finished_at)));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    recordsRoot.appendChild(wrap);

    // 移动端卡片
    var cards = AdminCommon.el("div", "mobile-cards");
    data.items.forEach(function (item) {
      var card = AdminCommon.el("article", "data-card");
      var head = AdminCommon.el("div", "data-card-head");
      var title = AdminCommon.el("div", "data-card-title");
      title.appendChild(AdminCommon.el("strong", "",
        AdminCommon.aiFeatureLabel(item.feature_type)));
      title.appendChild(AdminCommon.el("span", "data-card-id", "记录 #" + item.id));
      head.appendChild(title);
      var badges = AdminCommon.el("div", "data-card-badges");
      badges.appendChild(AdminCommon.badge(
        AdminCommon.aiStatusLabel(item.status), statusVariant(item.status)));
      head.appendChild(badges);
      card.appendChild(head);
      var rows = AdminCommon.el("div", "data-card-rows");
      [
        { label: "时间", value: AdminCommon.formatDateTime(item.created_at) },
        { label: "供应商 / 模型", value: (item.provider || "—") + " / " + (item.model || "—") },
        { label: "错误摘要", value: item.error_code || "—" },
        { label: "完成时间", value: AdminCommon.formatDateTime(item.finished_at) }
      ].forEach(function (row) {
        var line = AdminCommon.el("div", "data-card-row");
        line.appendChild(AdminCommon.el("span", "", row.label));
        line.appendChild(AdminCommon.el("strong", "", row.value));
        rows.appendChild(line);
      });
      card.appendChild(rows);
      cards.appendChild(card);
    });
    recordsRoot.appendChild(cards);

    AdminCommon.renderPagination(paginationEl, {
      page: data.page,
      pageSize: data.page_size,
      total: data.total,
      pageSizeOptions: [20, 50],
      onPage: function (page) {
        state.page = page;
        updateUrl("push");
        loadRecords();
      },
      onPageSize: function (size) {
        state.pageSize = size;
        state.page = 1;
        updateUrl("push");
        loadRecords();
      }
    });
  }

  function abortAll() {
    controllers.forEach(function (c) { c.abort(); });
    controllers = [];
  }

  async function loadSummaryAndConfig() {
    var context = AdminAuth.captureContext();
    if (!context) return;
    var seq = loadSeq;
    var summaryController = new AbortController();
    controllers.push(summaryController);
    var configController = new AbortController();
    controllers.push(configController);
    AdminCommon.showLoading(summaryRoot, { layout: "cards", message: "正在加载 AI 使用汇总…" });

    var params = { start_date: state.startDate, end_date: state.endDate };
    var results = await Promise.all([
      AdminApi.getAiUsageSummary(params, { signal: summaryController.signal }),
      AdminApi.getAiUsageConfig({ signal: configController.signal })
    ]);
    var summaryRes = results[0];
    var configRes = results[1];
    if (summaryRes.aborted || configRes.aborted) return;
    if (seq !== loadSeq || !AdminAuth.isCurrent(context)) return;

    if (summaryRes.ok) {
      var data = summaryRes.data;
      if (!data || typeof data !== "object" || !data.totals
          || !Array.isArray(data.by_date) || !data.by_feature) {
        AdminCommon.showError(summaryRoot, "AI 使用汇总响应格式异常，请稍后重试。", loadAll);
      } else {
        renderSummary(data);
      }
    } else if (!AdminAuth.handleApiFailure(summaryRes)) {
      AdminCommon.showError(summaryRoot, summaryRes.message || "AI 使用汇总加载失败，请稍后重试。", loadAll);
    }

    if (configRes.ok && configRes.data && typeof configRes.data === "object") {
      renderConfig(configRes.data);
    } else if (!configRes.ok) {
      AdminAuth.handleApiFailure(configRes);
      AdminCommon.clear(configRoot);
    }
  }

  async function loadRecords() {
    var context = AdminAuth.captureContext();
    if (!context) return;
    var seq = loadSeq;
    var controller = new AbortController();
    controllers.push(controller);
    AdminCommon.clear(recordsMeta);
    AdminCommon.clear(paginationEl);
    AdminCommon.showLoading(recordsRoot, { layout: "table", message: "正在加载调用记录…" });

    var params = {
      start_date: state.startDate,
      end_date: state.endDate,
      feature_type: state.featureType,
      status: state.status,
      anomaly_only: state.anomalyOnly ? "1" : "",
      page: state.page,
      page_size: state.pageSize
    };
    var res = await AdminApi.listAiUsageRecords(params, { signal: controller.signal });
    if (res.aborted) return;
    if (seq !== loadSeq || !AdminAuth.isCurrent(context)) return;

    if (res.ok) {
      var data = res.data;
      if (!data || typeof data !== "object" || !Array.isArray(data.items)
          || !Number.isInteger(data.total) || !Number.isInteger(data.page)
          || !Number.isInteger(data.page_size)) {
        AdminCommon.showError(recordsRoot, "调用记录响应格式异常，请稍后重试。", loadRecords);
        return;
      }
      var totalPages = Math.max(1, Math.ceil(data.total / data.page_size));
      if (data.total > 0 && data.page > totalPages && state.page !== totalPages) {
        state.page = totalPages;
        updateUrl("replace");
        loadRecords();
        return;
      }
      if (data.total === 0 && state.page > 1) {
        state.page = 1;
        updateUrl("replace");
        loadRecords();
        return;
      }
      renderRecords(data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    AdminCommon.showError(recordsRoot, res.message || "调用记录加载失败，请稍后重试。", loadRecords);
  }

  function loadAll() {
    abortAll();
    loadSeq++;
    loadSummaryAndConfig();
    loadRecords();
  }

  function applyFilters() {
    var startDate = fields.startDate ? fields.startDate.value : "";
    var endDate = fields.endDate ? fields.endDate.value : "";
    if (startDate && !validDate(startDate)) startDate = "";
    if (endDate && !validDate(endDate)) endDate = "";
    if (startDate && endDate && startDate > endDate) {
      AdminCommon.showToast("开始日期不能晚于结束日期", "error");
      return;
    }
    state.startDate = startDate;
    state.endDate = endDate;
    state.featureType = fields.feature ? fields.feature.value : "";
    state.status = fields.status ? fields.status.value : "";
    state.anomalyOnly = fields.anomaly ? !!fields.anomaly.checked : false;
    state.page = 1;
    updateUrl("push");
    loadAll();
  }

  function resetFilters() {
    state = {
      startDate: "", endDate: "", featureType: "", status: "",
      anomalyOnly: false, page: 1, pageSize: state.pageSize
    };
    populateForm();
    updateUrl("push");
    loadAll();
  }

  function resetForAuthChange() {
    loadSeq++;
    abortAll();
  }

  function init() {
    summaryRoot = document.getElementById("aiSummaryRoot");
    configRoot = document.getElementById("aiConfigRoot");
    recordsRoot = document.getElementById("aiRecordsRoot");
    recordsMeta = document.getElementById("aiRecordsMeta");
    paginationEl = document.getElementById("aiRecordsPagination");
    form = document.getElementById("aiFilterForm");
    fields = {
      startDate: document.getElementById("filterStartDate"),
      endDate: document.getElementById("filterEndDate"),
      feature: document.getElementById("filterFeature"),
      status: document.getElementById("filterAiStatus"),
      anomaly: document.getElementById("filterAnomaly")
    };

    AdminCommon.initShell({
      navKey: "ai-usage",
      pageTitle: "AI 使用统计",
      breadcrumb: [{ label: "管理后台", href: "/admin/" }, { label: "AI 使用统计" }]
    });

    readParams();
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        applyFilters();
      });
    }
    if (fields.feature) fields.feature.addEventListener("change", applyFilters);
    if (fields.status) fields.status.addEventListener("change", applyFilters);
    if (fields.anomaly) fields.anomaly.addEventListener("change", applyFilters);
    var resetBtn = document.getElementById("resetAiFiltersBtn");
    if (resetBtn) resetBtn.addEventListener("click", resetFilters);
    var refreshBtn = document.getElementById("refreshUsageBtn");
    if (refreshBtn) refreshBtn.addEventListener("click", loadAll);
    window.addEventListener("popstate", function () {
      readParams();
      loadAll();
    });
    window.addEventListener("admin-auth-cleared", resetForAuthChange);

    if (window.AdminAuth) {
      AdminAuth.requireAuth({
        onReady: function () {
          resetForAuthChange();
          loadAll();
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
