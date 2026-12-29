/* ============================================================
   后台数据概览页（S12.4 第五阶段）
   - 数据来源：GET /api/admin/overview（真实后端聚合）
   - 不展示虚构趋势、访问量、增长率或历史数据
   - 全零数据、加载失败、手动刷新与移动端布局均有明确状态
   ============================================================ */
(function () {
  "use strict";

  var pageBody = null;
  var refreshBtn = null;
  var localSeq = 0;
  var controller = null;
  var inFlight = false;

  function isNonNegInt(value) {
    return Number.isInteger(value) && value >= 0;
  }

  function validOverview(data) {
    if (!data || typeof data !== "object") return false;
    var u = data.users;
    var h = data.heritage;
    var a = data.artworks;
    var ai = data.ai;
    var f = data.files;
    if (!u || !h || !a || !ai || !f) return false;
    if (![u.total, u.active, u.disabled, u.admins, u.active_admins, h.total,
      a.total, ai.total_records, f.total_records, f.total_bytes].every(isNonNegInt)) {
      return false;
    }
    if (!a.by_status || !a.by_source || !ai.today || !ai.today.by_status) return false;
    if (![a.by_status.published, a.by_status.pending_review, a.by_status.rejected,
      a.by_status.hidden, a.by_source.upload, a.by_source.generated,
      ai.today.chat_count, ai.today.image_count,
      ai.today.by_status.pending, ai.today.by_status.success, ai.today.by_status.failed,
      ai.today.by_status.unknown, ai.today.by_status.timeout, ai.today.by_status.rejected]
      .every(isNonNegInt)) {
      return false;
    }
    if (typeof ai.today.date !== "string") return false;
    return true;
  }

  function setRefreshBusy(flag) {
    if (!refreshBtn) return;
    refreshBtn.disabled = !!flag;
    var label = refreshBtn.querySelector("span");
    if (label) label.textContent = flag ? "刷新中…" : "刷新数据";
  }

  function statCard(options) {
    var card = AdminCommon.el("article", "stat-card");
    var head = AdminCommon.el("div", "stat-head");
    head.appendChild(AdminCommon.el("span", "stat-label", options.label));
    var iconWrap = AdminCommon.el("span", "stat-icon");
    iconWrap.appendChild(AdminCommon.icon(options.icon, 20));
    head.appendChild(iconWrap);
    card.appendChild(head);
    card.appendChild(AdminCommon.el("strong", "stat-value", options.value));
    if (options.note) card.appendChild(AdminCommon.el("p", "stat-note", options.note));
    if (options.sub && options.sub.length) {
      var sub = AdminCommon.el("div", "stat-sub");
      options.sub.forEach(function (item) {
        var chip = AdminCommon.el("span", "stat-chip");
        chip.appendChild(AdminCommon.el("span", "", item.label));
        chip.appendChild(AdminCommon.el("strong", "", item.value));
        sub.appendChild(chip);
      });
      card.appendChild(sub);
    }
    return card;
  }

  function panel(title, subtitle) {
    var section = AdminCommon.el("section", "panel");
    var head = AdminCommon.el("div", "panel-head");
    head.appendChild(AdminCommon.el("h2", "panel-title", title));
    if (subtitle) head.appendChild(AdminCommon.el("p", "panel-sub", subtitle));
    section.appendChild(head);
    var body = AdminCommon.el("div", "panel-body");
    section.appendChild(body);
    return { section: section, body: body };
  }

  function barRow(label, value, total, variant) {
    var row = AdminCommon.el("div", "bar-row");
    row.appendChild(AdminCommon.el("span", "bar-label", label));
    var track = AdminCommon.el("div", "bar-track");
    var fill = AdminCommon.el("div", "bar-fill bar-" + (variant || "primary"));
    var pct = total > 0 ? Math.max(0, Math.min(100, (value / total) * 100)) : 0;
    fill.style.width = pct.toFixed(1) + "%";
    track.appendChild(fill);
    row.appendChild(track);
    var valueBox = AdminCommon.el("span", "bar-value");
    valueBox.appendChild(AdminCommon.el("strong", "", AdminCommon.formatNumber(value)));
    valueBox.appendChild(AdminCommon.el("small", "", total > 0 ? (pct.toFixed(1) + "%") : "0%"));
    row.appendChild(valueBox);
    return row;
  }

  function renderOverview(data) {
    AdminCommon.clear(pageBody);
    var wrap = AdminCommon.el("div", "overview-wrap");

    var meta = AdminCommon.el("div", "overview-meta");
    meta.appendChild(AdminCommon.el("span", "meta-item", "数据更新时间：" + AdminCommon.formatDateTime(data.generated_at)));
    meta.appendChild(AdminCommon.el("span", "meta-note", "统计口径：当前数据库记录实时汇总。"));
    wrap.appendChild(meta);

    var u = data.users;
    var h = data.heritage;
    var a = data.artworks;
    var ai = data.ai;
    var f = data.files;

    var grid = AdminCommon.el("div", "stat-grid");
    grid.appendChild(statCard({
      label: "用户总数", value: AdminCommon.formatNumber(u.total), icon: "users",
      note: "已注册的普通用户与管理员账号",
      sub: [
        { label: "正常", value: AdminCommon.formatNumber(u.active) },
        { label: "已禁用", value: AdminCommon.formatNumber(u.disabled) },
        { label: "管理员", value: AdminCommon.formatNumber(u.admins) },
        { label: "有效管理员", value: AdminCommon.formatNumber(u.active_admins) }
      ]
    }));
    grid.appendChild(statCard({
      label: "非遗资料总数", value: AdminCommon.formatNumber(h.total), icon: "file",
      note: "站点已收录的非遗项目资料条目"
    }));
    grid.appendChild(statCard({
      label: "作品总数", value: AdminCommon.formatNumber(a.total), icon: "image",
      note: "普通上传与 AI 生成作品合计",
      sub: [
        { label: "已发布", value: AdminCommon.formatNumber(a.by_status.published) },
        { label: "待审核", value: AdminCommon.formatNumber(a.by_status.pending_review) },
        { label: "已驳回", value: AdminCommon.formatNumber(a.by_status.rejected) },
        { label: "已隐藏", value: AdminCommon.formatNumber(a.by_status.hidden) }
      ]
    }));
    grid.appendChild(statCard({
      label: "文件存储总量", value: AdminCommon.formatBytes(f.total_bytes), icon: "file",
      note: "精确值：" + AdminCommon.formatNumber(f.total_bytes) + " 字节",
      sub: [{ label: "文件记录", value: AdminCommon.formatNumber(f.total_records) }]
    }));
    wrap.appendChild(grid);

    var panels = AdminCommon.el("div", "overview-grid");

    // 用户构成
    var userPanel = panel("用户构成", "按账号状态与角色统计");
    if (u.total === 0) {
      userPanel.body.appendChild(AdminCommon.panelEmpty("暂无用户数据。"));
    } else {
      userPanel.body.appendChild(barRow("正常用户", u.active, u.total, "green"));
      userPanel.body.appendChild(barRow("已禁用用户", u.disabled, u.total, "danger"));
      userPanel.body.appendChild(barRow("管理员", u.admins, u.total, "gold"));
      var normalUsers = Math.max(0, u.total - u.admins);
      userPanel.body.appendChild(barRow("普通用户", normalUsers, u.total, "primary"));
    }
    panels.appendChild(userPanel.section);

    // 作品状态分布
    var statusPanel = panel("作品状态分布", "作品总数 " + AdminCommon.formatNumber(a.total));
    if (a.total === 0) {
      statusPanel.body.appendChild(AdminCommon.panelEmpty("暂无作品数据。"));
    } else {
      statusPanel.body.appendChild(barRow("已发布", a.by_status.published, a.total, "green"));
      statusPanel.body.appendChild(barRow("待审核", a.by_status.pending_review, a.total, "gold"));
      statusPanel.body.appendChild(barRow("已驳回", a.by_status.rejected, a.total, "danger"));
      statusPanel.body.appendChild(barRow("已隐藏", a.by_status.hidden, a.total, "neutral"));
    }
    panels.appendChild(statusPanel.section);

    // 作品来源分布
    var sourcePanel = panel("作品来源分布", "普通上传与 AI 生成");
    if (a.total === 0) {
      sourcePanel.body.appendChild(AdminCommon.panelEmpty("暂无作品来源数据。"));
    } else {
      var stack = AdminCommon.el("div", "stack-bar");
      stack.setAttribute("role", "img");
      stack.setAttribute("aria-label", "普通上传 " + a.by_source.upload + " 件，AI 生成 " + a.by_source.generated + " 件");
      var uploadFill = AdminCommon.el("div", "stack-fill stack-upload");
      uploadFill.style.width = ((a.by_source.upload / a.total) * 100).toFixed(1) + "%";
      var genFill = AdminCommon.el("div", "stack-fill stack-generated");
      genFill.style.width = ((a.by_source.generated / a.total) * 100).toFixed(1) + "%";
      stack.appendChild(uploadFill);
      stack.appendChild(genFill);
      sourcePanel.body.appendChild(stack);
      var legend = AdminCommon.el("div", "stack-legend");
      [
        { cls: "stack-upload", label: "普通上传", value: a.by_source.upload },
        { cls: "stack-generated", label: "AI 生成", value: a.by_source.generated }
      ].forEach(function (item) {
        var line = AdminCommon.el("div", "legend-item");
        var dot = AdminCommon.el("span", "legend-dot " + item.cls);
        dot.setAttribute("aria-hidden", "true");
        line.appendChild(dot);
        line.appendChild(AdminCommon.el("span", "", item.label));
        var pct = a.total > 0 ? ((item.value / a.total) * 100).toFixed(1) + "%" : "0%";
        line.appendChild(AdminCommon.el("strong", "", AdminCommon.formatNumber(item.value) + " 件 · " + pct));
        legend.appendChild(line);
      });
      sourcePanel.body.appendChild(legend);
    }
    panels.appendChild(sourcePanel.section);

    // 今日 AI 使用
    var aiPanel = panel("今日 AI 使用", "日期（北京时间）：" + (ai.today.date || "—"));
    var aiTop = AdminCommon.el("div", "ai-today-grid");
    aiTop.appendChild(statMini("今日 AI 问答", AdminCommon.formatNumber(ai.today.chat_count), "chat"));
    aiTop.appendChild(statMini("今日 AI 生图", AdminCommon.formatNumber(ai.today.image_count), "image"));
    aiTop.appendChild(statMini("AI 历史记录总数", AdminCommon.formatNumber(ai.total_records), "file"));
    aiPanel.body.appendChild(aiTop);

    var statusGrid = AdminCommon.el("div", "ai-status-grid");
    [
      { key: "pending", label: "处理中" },
      { key: "success", label: "成功" },
      { key: "failed", label: "失败" },
      { key: "unknown", label: "结果未知" },
      { key: "timeout", label: "超时" },
      { key: "rejected", label: "已拒绝" }
    ].forEach(function (item) {
      var cell = AdminCommon.el("div", "ai-status-cell");
      cell.appendChild(AdminCommon.el("span", "ai-status-label", item.label));
      cell.appendChild(AdminCommon.el("strong", "ai-status-value",
        AdminCommon.formatNumber(ai.today.by_status[item.key])));
      statusGrid.appendChild(cell);
    });
    aiPanel.body.appendChild(statusGrid);
    aiPanel.body.appendChild(AdminCommon.el("p", "panel-foot",
      "今日问答与生图按北京时间自然日统计，每日 00:00 重置额度。"));
    panels.appendChild(aiPanel.section);

    // 文件存储
    var filePanel = panel("文件与存储", "数据库文件记录与总容量");
    var fileRows = AdminCommon.el("div", "detail-rows");
    fileRows.appendChild(detailRow("文件记录数", AdminCommon.formatNumber(f.total_records) + " 条"));
    fileRows.appendChild(detailRow("存储总容量", AdminCommon.formatBytes(f.total_bytes)));
    fileRows.appendChild(detailRow("精确字节数", AdminCommon.formatNumber(f.total_bytes) + " 字节"));
    filePanel.body.appendChild(fileRows);
    filePanel.body.appendChild(AdminCommon.el("p", "panel-foot",
      "容量按 1024 进制换算，精确值以字节数为准。"));
    panels.appendChild(filePanel.section);

    wrap.appendChild(panels);
    pageBody.appendChild(wrap);
  }

  function statMini(label, value, iconName) {
    var box = AdminCommon.el("div", "mini-stat");
    var iconWrap = AdminCommon.el("span", "mini-icon");
    iconWrap.appendChild(AdminCommon.icon(iconName, 18));
    box.appendChild(iconWrap);
    var text = AdminCommon.el("div", "mini-text");
    text.appendChild(AdminCommon.el("span", "mini-label", label));
    text.appendChild(AdminCommon.el("strong", "mini-value", value));
    box.appendChild(text);
    return box;
  }

  function detailRow(label, value) {
    var row = AdminCommon.el("div", "detail-row");
    row.appendChild(AdminCommon.el("span", "detail-label", label));
    row.appendChild(AdminCommon.el("strong", "detail-value", value));
    return row;
  }

  async function loadOverview() {
    if (!pageBody || inFlight) return;
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) return;
    inFlight = true;
    var seq = ++localSeq;
    if (controller) controller.abort();
    controller = new AbortController();
    setRefreshBusy(true);
    AdminCommon.showLoading(pageBody, { layout: "cards", message: "正在加载后台统计数据…" });

    var res = await AdminApi.getOverview({ signal: controller.signal });
    if (res.aborted) return;
    if (seq !== localSeq || !AdminAuth.isCurrent(context)) return;
    inFlight = false;
    setRefreshBusy(false);

    if (res.ok) {
      if (!validOverview(res.data)) {
        AdminCommon.showError(pageBody, "统计数据响应格式异常，请稍后重试。", loadOverview);
        return;
      }
      renderOverview(res.data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    AdminCommon.showError(pageBody, res.message || "统计数据加载失败，请稍后重试。", loadOverview);
  }

  function resetForAuthChange() {
    localSeq++;
    if (controller) {
      controller.abort();
      controller = null;
    }
    inFlight = false;
    setRefreshBusy(false);
  }

  function init() {
    pageBody = document.getElementById("pageBody");
    refreshBtn = document.getElementById("refreshBtn");
    AdminCommon.initShell({
      navKey: "overview",
      pageTitle: "数据概览",
      breadcrumb: [{ label: "管理后台", href: "/admin/" }, { label: "数据概览" }]
    });
    if (refreshBtn) {
      refreshBtn.addEventListener("click", function () { loadOverview(); });
    }
    window.addEventListener("admin-auth-cleared", resetForAuthChange);
    if (window.AdminAuth) {
      AdminAuth.requireAuth({
        onReady: function () {
          resetForAuthChange();
          loadOverview();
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
