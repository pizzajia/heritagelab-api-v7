/* ============================================================
   操作日志详情页（S12.4 第五阶段）
   - 数据来源：GET /api/admin/audit-logs/{id}（只读）
   - 不提供编辑、删除或重试日志的入口
   - 前端再次按 action_type + result 白名单展示摘要，未知字段一律不渲染
   - 所有内容使用安全文本渲染，禁止 innerHTML
   ============================================================ */
(function () {
  "use strict";

  var detailRoot = null;
  var auditId = null;
  var localSeq = 0;
  var controller = null;

  function validRecord(data) {
    if (!data || typeof data !== "object") return false;
    if (!Number.isInteger(data.id) || data.id < 1 || data.id !== auditId) return false;
    if (data.admin_user_id !== null && !Number.isInteger(data.admin_user_id)) return false;
    if (data.admin_username !== null && typeof data.admin_username !== "string") return false;
    if (typeof data.action_type !== "string" || typeof data.target_type !== "string") return false;
    if (typeof data.target_id !== "string" || typeof data.reason !== "string") return false;
    if (typeof data.result !== "string" || typeof data.request_id !== "string") return false;
    if (typeof data.created_at !== "string") return false;
    if (data.detail_json !== null && (typeof data.detail_json !== "object" || Array.isArray(data.detail_json))) {
      return false;
    }
    return true;
  }

  function isNonNegInt(value) {
    return Number.isInteger(value) && value >= 0;
  }

  /**
   * 前端白名单解析审计摘要；任何未约定字段、嵌套对象、非法类型都不展示。
   * 返回 { rows: [{label, value}], note: string|null } 或 null。
   */
  function whitelistSummary(record) {
    var detail = record.detail_json;
    if (!detail || typeof detail !== "object" || Array.isArray(detail)) return null;

    if (record.result === "failed") {
      var errorCode = detail.error_code;
      var failureCode = detail.failure_code;
      if (Number.isInteger(errorCode) && errorCode >= 40000 && errorCode <= 59999
          && typeof failureCode === "string" && /^[A-Za-z0-9_]{1,40}$/.test(failureCode)) {
        var failureText = AdminCommon.failureLabel(failureCode);
        if (failureText === "操作未完成") failureText = "操作未完成（" + failureCode + "）";
        return {
          rows: [
            { label: "错误码", value: String(errorCode) },
            { label: "失败原因", value: failureText }
          ],
          note: null
        };
      }
      return null;
    }

    function isPosInt(value) {
      return Number.isInteger(value) && value > 0;
    }
    function isHex64(value) {
      return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
    }
    function isSafeName(value) {
      return typeof value === "string" && value.length >= 1 && value.length <= 200
        && value !== "." && value !== ".."
        && !/[\/\\:]/.test(value);
    }

    if (record.result === "success"
        && (record.action_type === "artwork.reject"
          || record.action_type === "artwork.hide"
          || record.action_type === "artwork.restore")) {
      var artId = detail.artwork_id;
      var fromS = detail.from_status;
      var toS = detail.to_status;
      var logId = detail.review_log_id;
      var artStatuses = ["published", "pending_review", "rejected", "hidden"];
      var expected = record.action_type === "artwork.reject" ? ["published", "rejected"]
        : record.action_type === "artwork.hide" ? ["published", "hidden"]
          : ["rejected", "hidden"];
      var pairOk = record.action_type === "artwork.restore"
        ? (toS === "published" && (fromS === "rejected" || fromS === "hidden"))
        : (fromS === expected[0] && toS === expected[1]);
      if (isPosInt(artId) && isPosInt(logId)
          && artStatuses.indexOf(fromS) >= 0 && artStatuses.indexOf(toS) >= 0 && pairOk) {
        return {
          rows: [
            { label: "作品 ID", value: "#" + artId },
            { label: "原状态", value: AdminCommon.artworkStatusLabel(fromS) },
            { label: "新状态", value: AdminCommon.artworkStatusLabel(toS) },
            { label: "审核记录 ID", value: "#" + logId }
          ],
          note: null
        };
      }
      return null;
    }

    if (record.result === "success" && record.action_type === "file.cleanup") {
      if (isHex64(detail.preview_digest) && isNonNegInt(detail.candidates)
          && isNonNegInt(detail.cleaned) && isNonNegInt(detail.skipped)
          && isNonNegInt(detail.failed)) {
        return {
          rows: [
            { label: "候选文件数", value: AdminCommon.formatNumber(detail.candidates) },
            { label: "已清理", value: AdminCommon.formatNumber(detail.cleaned) },
            { label: "已跳过", value: AdminCommon.formatNumber(detail.skipped) },
            { label: "失败", value: AdminCommon.formatNumber(detail.failed) },
            { label: "预览摘要", value: detail.preview_digest.slice(0, 12) + "…" }
          ],
          note: "清理执行基于一次性预览凭证，执行时已重新复核作品引用与路径。"
        };
      }
      return null;
    }

    if (record.result === "success" && record.action_type === "system.backup.create") {
      if (isSafeName(detail.backup_name) && isHex64(detail.backup_sha256)
          && isNonNegInt(detail.backup_size)) {
        return {
          rows: [
            { label: "备份名称", value: detail.backup_name },
            { label: "备份大小", value: AdminCommon.formatBytes(detail.backup_size) },
            { label: "SHA-256", value: detail.backup_sha256 }
          ],
          note: "备份仅创建与校验，不提供在线恢复。"
        };
      }
      return null;
    }

    if (record.result === "success"
        && (record.action_type === "user.disable" || record.action_type === "user.enable")) {
      var fromStatus = detail.from_status;
      var toStatus = detail.to_status;
      var revoked = detail.sessions_revoked;
      var expectedFrom = record.action_type === "user.disable" ? "active" : "disabled";
      var expectedTo = record.action_type === "user.disable" ? "disabled" : "active";
      if (fromStatus === expectedFrom && toStatus === expectedTo && isNonNegInt(revoked)) {
        return {
          rows: [
            { label: "原状态", value: AdminCommon.statusLabel(fromStatus) },
            { label: "新状态", value: AdminCommon.statusLabel(toStatus) },
            { label: "撤销会话数", value: AdminCommon.formatNumber(revoked) }
          ],
          note: record.action_type === "user.enable"
            ? "恢复操作不会恢复旧会话，用户需要重新登录。"
            : null
        };
      }
    }
    return null;
  }

  function addRow(container, label, valueNode) {
    var row = AdminCommon.el("div", "detail-row");
    row.appendChild(AdminCommon.el("span", "detail-label", label));
    var valueWrap = AdminCommon.el("div", "detail-value");
    if (valueNode && valueNode.nodeType) valueWrap.appendChild(valueNode);
    else valueWrap.textContent = valueNode == null ? "—" : String(valueNode);
    row.appendChild(valueWrap);
    container.appendChild(row);
  }

  function renderDetail(record) {
    AdminCommon.clear(detailRoot);
    var wrap = AdminCommon.el("div", "audit-detail-wrap");

    var top = AdminCommon.el("section", "profile-card audit-detail-head");
    var topMain = AdminCommon.el("div", "profile-main");
    var iconWrap = AdminCommon.el("span", "profile-avatar audit-avatar");
    iconWrap.setAttribute("aria-hidden", "true");
    iconWrap.appendChild(AdminCommon.icon("audit", 24));
    topMain.appendChild(iconWrap);
    var textWrap = AdminCommon.el("div", "profile-text");
    var titleLine = AdminCommon.el("div", "profile-name-line");
    titleLine.appendChild(AdminCommon.el("h2", "profile-name",
      "日志 #" + record.id + " · " + AdminCommon.actionLabel(record.action_type)));
    titleLine.appendChild(AdminCommon.badge(
      AdminCommon.resultLabel(record.result), record.result === "success" ? "success" : "failed"));
    textWrap.appendChild(titleLine);
    textWrap.appendChild(AdminCommon.el("p", "profile-meta",
      "操作时间：" + AdminCommon.formatDateTime(record.created_at) + " · 只读记录"));
    topMain.appendChild(textWrap);
    top.appendChild(topMain);
    wrap.appendChild(top);

    var card = AdminCommon.el("section", "info-card audit-info-card");
    var head = AdminCommon.el("div", "info-card-head");
    head.appendChild(AdminCommon.el("h2", "info-card-title", "日志基本信息"));
    card.appendChild(head);
    var rows = AdminCommon.el("div", "detail-rows");
    addRow(rows, "日志 ID", "#" + record.id);
    addRow(rows, "操作时间", AdminCommon.formatDateTime(record.created_at));

    var adminText = "—";
    if (record.admin_username) {
      adminText = record.admin_username + "（ID #" + record.admin_user_id + "）";
    } else if (record.admin_user_id !== null) {
      adminText = "管理员 #" + record.admin_user_id;
    }
    addRow(rows, "操作者", adminText);
    addRow(rows, "操作类型", AdminCommon.actionLabel(record.action_type));

    var targetText = "—";
    if (record.target_type || record.target_id) {
      targetText = AdminCommon.targetLabel(record.target_type) + " #" + (record.target_id || "—");
    }
    addRow(rows, "操作目标", targetText);

    var resultBadge = AdminCommon.badge(
      AdminCommon.resultLabel(record.result), record.result === "success" ? "success" : "failed");
    addRow(rows, "操作结果", resultBadge);

    var reasonEl = AdminCommon.el("div", "detail-reason", record.reason || "—");
    addRow(rows, "操作原因", reasonEl);
    addRow(rows, "请求关联 ID", record.request_id || "—");
    card.appendChild(rows);
    wrap.appendChild(card);

    var summaryCard = AdminCommon.el("section", "info-card audit-info-card");
    var summaryHead = AdminCommon.el("div", "info-card-head");
    summaryHead.appendChild(AdminCommon.el("h2", "info-card-title", "操作摘要"));
    summaryCard.appendChild(summaryHead);
    var summaryBody = AdminCommon.el("div", "detail-rows");
    var summary = whitelistSummary(record);
    if (!summary) {
      summaryBody.appendChild(AdminCommon.el("p", "summary-empty", "无补充摘要"));
    } else {
      summary.rows.forEach(function (item) {
        addRow(summaryBody, item.label, item.value);
      });
      if (summary.note) {
        summaryBody.appendChild(AdminCommon.el("p", "panel-foot", summary.note));
      }
    }
    summaryCard.appendChild(summaryBody);
    wrap.appendChild(summaryCard);

    wrap.appendChild(AdminCommon.el("p", "privacy-note",
      "审计记录只读，不提供编辑、删除或重试入口；仅展示已约定的审计摘要字段，未知字段不会显示。"));

    detailRoot.appendChild(wrap);
  }

  async function loadDetail() {
    if (!detailRoot) return;
    if (!auditId) {
      AdminCommon.showError(detailRoot, "日志 ID 不合法或缺失，无法查看日志详情。", null, {
        title: "无法查看日志详情",
        backHref: "/admin/audit-logs.html",
        backLabel: "返回日志列表"
      });
      return;
    }
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) return;
    var seq = ++localSeq;
    if (controller) controller.abort();
    controller = new AbortController();
    AdminCommon.showLoading(detailRoot, { layout: "detail", message: "正在加载日志详情…" });

    var res = await AdminApi.getAuditLog(auditId, { signal: controller.signal });
    if (res.aborted) return;
    if (seq !== localSeq || !AdminAuth.isCurrent(context)) return;

    if (res.ok) {
      if (!validRecord(res.data)) {
        AdminCommon.showError(detailRoot, "日志详情响应格式异常，请稍后重试。", loadDetail, {
          backHref: "/admin/audit-logs.html",
          backLabel: "返回日志列表"
        });
        return;
      }
      renderDetail(res.data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    if (res.code === 40401) {
      AdminCommon.showError(detailRoot, "审计记录不存在或已被删除。", null, {
        title: "日志不存在",
        backHref: "/admin/audit-logs.html",
        backLabel: "返回日志列表"
      });
      return;
    }
    AdminCommon.showError(detailRoot, res.message || "日志详情加载失败，请稍后重试。", loadDetail, {
      backHref: "/admin/audit-logs.html",
      backLabel: "返回日志列表"
    });
  }

  function resetForAuthChange() {
    localSeq++;
    if (controller) {
      controller.abort();
      controller = null;
    }
  }

  function init() {
    detailRoot = document.getElementById("detailRoot");
    var rawId = new URLSearchParams(location.search).get("id") || "";
    auditId = AdminCommon.parsePositiveInt(rawId, 12);

    AdminCommon.initShell({
      navKey: "audit",
      pageTitle: "日志详情",
      breadcrumb: [
        { label: "管理后台", href: "/admin/" },
        { label: "操作日志", href: "/admin/audit-logs.html" },
        { label: "日志详情" }
      ]
    });

    window.addEventListener("admin-auth-cleared", resetForAuthChange);
    if (window.AdminAuth) {
      AdminAuth.requireAuth({
        onReady: function () {
          resetForAuthChange();
          loadDetail();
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
