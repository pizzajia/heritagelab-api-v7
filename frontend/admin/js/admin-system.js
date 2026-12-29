/* ============================================================
   文件与系统页（S12.7）
   - 临时文件清理：只读预览签发一次性凭证 → 二次确认 → 执行后凭证失效
   - 孤立文件：只读预览，不提供删除
   - 数据库备份：列表校验 + 手动创建并校验，不提供在线恢复
   - 所有字段安全文本渲染；不展示绝对路径、密钥或令牌
   ============================================================ */
(function () {
  "use strict";

  var previewRoot = null;
  var executeBtn = null;
  var tokenHint = null;
  var orphansRoot = null;
  var backupRoot = null;
  var previewToken = null;
  var previewExpiresAt = 0;
  var previewController = null;
  var orphansController = null;
  var backupController = null;
  var actionSeq = 0;
  var busy = false;

  function clearPreviewState() {
    previewToken = null;
    previewExpiresAt = 0;
    if (executeBtn) executeBtn.disabled = true;
    if (tokenHint) tokenHint.textContent = "需要最新预览凭证，执行后凭证立即失效。";
  }

  function renderCleanupPreview(data) {
    AdminCommon.clear(previewRoot);
    var summary = data.summary || {};
    var meta = AdminCommon.el("div", "overview-meta");
    meta.appendChild(AdminCommon.el("span", "",
      "预览生成：" + AdminCommon.formatDateTime(data.generated_at)));
    meta.appendChild(AdminCommon.el("span", "",
      "可清理 " + (summary.candidates || 0) + " 个 · 跳过 " + (summary.skipped || 0) + " 个"));
    meta.appendChild(AdminCommon.el("span", "",
      "只读预览，未修改数据库或删除任何文件"));
    previewRoot.appendChild(meta);

    if (!data.candidates.length && !data.skipped.length) {
      previewRoot.appendChild(AdminCommon.recordEmpty(
        "当前没有需要清理的过期临时文件或残留文件。"));
    }

    if (data.candidates.length) {
      var list = AdminCommon.el("div", "record-list");
      data.candidates.forEach(function (item) {
        var row = AdminCommon.el("article", "record-item");
        var head = AdminCommon.el("div", "record-head");
        head.appendChild(AdminCommon.el("strong", "record-title",
          "临时文件 #" + item.file_id));
        head.appendChild(AdminCommon.el("span", "record-meta",
          AdminCommon.badge(item.status === "temporary" ? "已过期临时文件" : "残留文件",
            item.status === "temporary" ? "warn" : "neutral")));
        row.appendChild(head);
        row.appendChild(AdminCommon.el("p", "record-notes",
          "相对路径：" + (item.path || "—")
          + " · 大小：" + AdminCommon.formatBytes(item.size)
          + " · 过期时间：" + AdminCommon.formatDateTime(item.expires_at)));
        list.appendChild(row);
      });
      previewRoot.appendChild(AdminCommon.el("h3", "panel-title", "可清理候选"));
      previewRoot.appendChild(list);
    }

    if (data.skipped.length) {
      var skipList = AdminCommon.el("div", "record-list");
      data.skipped.forEach(function (item) {
        var row = AdminCommon.el("article", "record-item");
        var head = AdminCommon.el("div", "record-head");
        head.appendChild(AdminCommon.el("strong", "record-title",
          "已跳过文件 #" + item.file_id));
        head.appendChild(AdminCommon.el("span", "record-meta",
          AdminCommon.cleanupReasonLabel(item.reason)));
        row.appendChild(head);
        row.appendChild(AdminCommon.el("p", "record-notes",
          "相对路径：" + (item.path || "—") + " · 状态：" + (item.status || "—")));
        skipList.appendChild(row);
      });
      previewRoot.appendChild(AdminCommon.el("h3", "panel-title", "已跳过（不会删除）"));
      previewRoot.appendChild(skipList);
    }

    previewToken = data.preview_token;
    previewExpiresAt = Date.now() + (Number(data.preview_expires_in) || 0) * 1000;
    if (executeBtn) executeBtn.disabled = !(data.candidates.length > 0);
    if (tokenHint) {
      tokenHint.textContent = data.candidates.length > 0
        ? "预览凭证 " + Math.round((Number(data.preview_expires_in) || 300) / 60)
          + " 分钟内有效且仅可使用一次；执行时后端会重新复核引用与路径。"
        : "当前没有可清理候选，无需执行清理。";
    }
  }

  async function loadCleanupPreview() {
    var context = AdminAuth.captureContext();
    if (!context) return;
    var seq = actionSeq;
    if (previewController) previewController.abort();
    previewController = new AbortController();
    clearPreviewState();
    AdminCommon.showLoading(previewRoot, { layout: "table", message: "正在生成只读清理预览…" });
    var res = await AdminApi.getCleanupPreview({ signal: previewController.signal });
    if (res.aborted) return;
    if (seq !== actionSeq || !AdminAuth.isCurrent(context)) return;
    if (res.ok) {
      var data = res.data;
      if (!data || typeof data !== "object" || !Array.isArray(data.candidates)
          || !Array.isArray(data.skipped) || typeof data.preview_token !== "string") {
        AdminCommon.showError(previewRoot, "清理预览响应格式异常，请稍后重试。", loadCleanupPreview);
        return;
      }
      renderCleanupPreview(data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    AdminCommon.showError(previewRoot, res.message || "清理预览加载失败，请稍后重试。", loadCleanupPreview);
  }

  function openCleanupConfirm() {
    if (!previewToken || busy) return;
    if (previewExpiresAt && Date.now() > previewExpiresAt) {
      AdminCommon.showToast("预览凭证已过期，请重新加载预览。", "error");
      clearPreviewState();
      return;
    }
    var context = AdminAuth.captureContext();
    if (!context) return;
    var token = previewToken;
    AdminCommon.openConfirmModal({
      title: "确认执行过期临时文件清理",
      subtitle: "将依据最新预览结果删除 uploads/temporary 下的过期临时文件与残留文件。",
      rows: [
        { label: "操作类型", value: "清理过期临时文件" },
        { label: "预览凭证", value: "一次性凭证（提交后立即失效）" }
      ],
      impact: [
        "仅清理预览中列出的候选文件；被任何作品引用的文件始终跳过。",
        "正式非遗资料图片、AI 生成原图与作品展示副本不会被触碰。",
        "执行时后端会重新生成预览比对摘要并再次复核引用，状态变化会要求重新预览。"
      ],
      confirmLabel: "确认执行清理",
      confirmVariant: "danger",
      onConfirm: function (reason, helpers) {
        helpers.setBusy(true);
        helpers.setError("");
        busy = true;
        AdminApi.executeCleanup({
          preview_token: token,
          confirm: true
        }, context).then(function (res) {
          busy = false;
          if (res.ok) {
            helpers.close();
            var summary = (res.data && res.data.summary) || {};
            AdminCommon.showToast(
              "清理完成：候选 " + (summary.candidates || 0)
              + "，已清理 " + (summary.cleaned || 0)
              + "，跳过 " + (summary.skipped || 0)
              + "，失败 " + (summary.failed || 0), "success");
            clearPreviewState();
            renderCleanupResult(res.data);
            return;
          }
          if (AdminAuth.handleApiFailure(res)) return;
          if (res.code === 40902) {
            helpers.close();
            AdminCommon.showToast(res.message || "预览已失效，请重新加载预览。", "error");
            loadCleanupPreview();
            return;
          }
          helpers.setBusy(false);
          helpers.setError(res.resultUnknown
            ? "网络异常，清理结果暂未确认，请重新加载预览核对。"
            : (res.message || "清理未执行，请稍后重试。"));
        });
      }
    });
  }

  function renderCleanupResult(data) {
    AdminCommon.clear(previewRoot);
    var summary = (data && data.summary) || {};
    var box = AdminCommon.el("div", "notice-box notice-info");
    box.appendChild(AdminCommon.el("p", "",
      "本次清理已执行：候选 " + (summary.candidates || 0)
      + "，已清理 " + (summary.cleaned || 0)
      + "，跳过 " + (summary.skipped || 0)
      + "，失败 " + (summary.failed || 0)
      + "（审计记录 #" + (data.audit_id || "—") + "）。"));
    previewRoot.appendChild(box);
    previewRoot.appendChild(AdminCommon.el("p", "hint",
      "如需再次清理，请重新点击“加载只读预览”获取最新结果与新的预览凭证。"));
  }

  function renderOrphans(data) {
    AdminCommon.clear(orphansRoot);
    var meta = AdminCommon.el("div", "overview-meta");
    meta.appendChild(AdminCommon.el("span", "",
      "生成时间：" + AdminCommon.formatDateTime(data.generated_at)));
    meta.appendChild(AdminCommon.el("span", "",
      "孤立展示副本 " + ((data.work_files && data.work_files.total) || 0)
      + " 个 · 已发布残留临时文件 "
      + ((data.published_upload_residuals && data.published_upload_residuals.total) || 0)
      + " 个"));
    meta.appendChild(AdminCommon.el("span", "", "只读预览，不提供直接删除"));
    orphansRoot.appendChild(meta);

    var notice = AdminCommon.el("div", "notice-box notice-info");
    notice.appendChild(AdminCommon.el("p", "",
      "孤立文件仅用于人工复核，后台不提供删除入口；如需处置请按运维流程核对后再处理。"));
    orphansRoot.appendChild(notice);

    var works = (data.work_files && data.work_files.items) || [];
    orphansRoot.appendChild(AdminCommon.el("h3", "panel-title",
      "未登记的展示副本（" + works.length + "）"));
    if (!works.length) {
      orphansRoot.appendChild(AdminCommon.recordEmpty("未发现孤立展示副本。"));
    } else {
      var workList = AdminCommon.el("div", "record-list");
      works.forEach(function (item) {
        var row = AdminCommon.el("article", "record-item");
        row.appendChild(AdminCommon.el("p", "record-notes",
          "相对路径：" + (item.path || "—")
          + " · 大小：" + AdminCommon.formatBytes(item.size)
          + " · 修改时间：" + AdminCommon.formatDateTime(item.modified_at)));
        workList.appendChild(row);
      });
      orphansRoot.appendChild(workList);
    }

    var residuals = (data.published_upload_residuals
      && data.published_upload_residuals.items) || [];
    orphansRoot.appendChild(AdminCommon.el("h3", "panel-title",
      "已发布但临时文件仍残留（" + residuals.length + "）"));
    if (!residuals.length) {
      orphansRoot.appendChild(AdminCommon.recordEmpty("未发现已发布临时文件残留。"));
    } else {
      var residualList = AdminCommon.el("div", "record-list");
      residuals.forEach(function (item) {
        var row = AdminCommon.el("article", "record-item");
        row.appendChild(AdminCommon.el("p", "record-notes",
          "文件 #" + item.file_id + " · 状态：" + (item.status || "—")
          + " · 相对路径：" + (item.path || "—")));
        residualList.appendChild(row);
      });
      orphansRoot.appendChild(residualList);
    }
  }

  async function loadOrphans() {
    var context = AdminAuth.captureContext();
    if (!context) return;
    var seq = actionSeq;
    if (orphansController) orphansController.abort();
    orphansController = new AbortController();
    AdminCommon.showLoading(orphansRoot, { layout: "table", message: "正在只读检查孤立文件…" });
    var res = await AdminApi.getOrphanFiles({ signal: orphansController.signal });
    if (res.aborted) return;
    if (seq !== actionSeq || !AdminAuth.isCurrent(context)) return;
    if (res.ok) {
      var data = res.data;
      if (!data || typeof data !== "object" || !data.work_files
          || !data.published_upload_residuals) {
        AdminCommon.showError(orphansRoot, "孤立文件预览响应格式异常，请稍后重试。", loadOrphans);
        return;
      }
      renderOrphans(data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    AdminCommon.showError(orphansRoot, res.message || "孤立文件预览加载失败，请稍后重试。", loadOrphans);
  }

  function renderBackups(data) {
    AdminCommon.clear(backupRoot);
    var meta = AdminCommon.el("div", "overview-meta");
    meta.appendChild(AdminCommon.el("span", "",
      "备份目录：" + (data.backup_dir || "data/backups")));
    meta.appendChild(AdminCommon.el("span", "", "共 " + (data.total || 0) + " 个备份"));
    meta.appendChild(AdminCommon.el("span", "",
      "生成时间：" + AdminCommon.formatDateTime(data.generated_at)));
    backupRoot.appendChild(meta);

    if (!data.items || !data.items.length) {
      backupRoot.appendChild(AdminCommon.recordEmpty(
        "备份目录中暂无可列出的数据库备份。"));
      return;
    }

    var list = AdminCommon.el("div", "record-list");
    data.items.forEach(function (item) {
      var row = AdminCommon.el("article", "record-item");
      var head = AdminCommon.el("div", "record-head");
      head.appendChild(AdminCommon.el("strong", "record-title", item.name));
      head.appendChild(AdminCommon.el("span", "record-meta",
        AdminCommon.badge(item.valid ? "校验通过" : "校验未通过",
          item.valid ? "success" : "danger")));
      row.appendChild(head);
      var details = AdminCommon.el("p", "record-notes",
        "大小：" + AdminCommon.formatBytes(item.size)
        + " · 时间：" + AdminCommon.formatDateTime(item.modified_at)
        + " · 完整性：" + (item.integrity_ok ? "通过" : "未通过")
        + " · 外键：" + (item.foreign_key_ok ? "通过" : "未通过")
        + " · 结构版本：" + (item.schema_version === null || item.schema_version === undefined
          ? "未知" : ("v" + item.schema_version)));
      row.appendChild(details);
      row.appendChild(AdminCommon.el("p", "record-notes",
        "校验说明：" + (item.verify_message || "—")
        + " · SHA-256：" + (item.sha256 || "—")));
      list.appendChild(row);
    });
    backupRoot.appendChild(list);
  }

  async function loadBackups() {
    var context = AdminAuth.captureContext();
    if (!context) return;
    var seq = actionSeq;
    if (backupController) backupController.abort();
    backupController = new AbortController();
    AdminCommon.showLoading(backupRoot, { layout: "table", message: "正在加载备份列表并校验…" });
    var res = await AdminApi.listBackups({ signal: backupController.signal });
    if (res.aborted) return;
    if (seq !== actionSeq || !AdminAuth.isCurrent(context)) return;
    if (res.ok) {
      var data = res.data;
      if (!data || typeof data !== "object" || !Array.isArray(data.items)) {
        AdminCommon.showError(backupRoot, "备份列表响应格式异常，请稍后重试。", loadBackups);
        return;
      }
      renderBackups(data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    AdminCommon.showError(backupRoot, res.message || "备份列表加载失败，请稍后重试。", loadBackups);
  }

  function openBackupConfirm() {
    if (busy) return;
    var context = AdminAuth.captureContext();
    if (!context) return;
    AdminCommon.openConfirmModal({
      title: "确认创建数据库备份",
      subtitle: "将在受控备份目录 data/backups 中创建新的数据库备份并执行只读校验。",
      rows: [
        { label: "操作类型", value: "手动创建并校验备份" },
        { label: "是否在线恢复", value: "不提供在线恢复" }
      ],
      impact: [
        "仅创建并校验备份副本，不修改当前数据库结构与数据，也不覆盖已有备份。",
        "备份完成后会写入管理员操作日志，记录备份名称、大小与校验摘要。"
      ],
      confirmLabel: "确认创建备份",
      confirmVariant: "primary",
      onConfirm: function (reason, helpers) {
        helpers.setBusy(true);
        helpers.setError("");
        busy = true;
        AdminApi.createBackup({ confirm: true }, context).then(function (res) {
          busy = false;
          if (res.ok) {
            helpers.close();
            AdminCommon.showToast("数据库备份已创建并通过校验", "success");
            loadBackups();
            return;
          }
          if (AdminAuth.handleApiFailure(res)) return;
          helpers.setBusy(false);
          helpers.setError(res.resultUnknown
            ? "网络异常，备份结果暂未确认，请刷新列表核对。"
            : (res.message || "创建备份失败，请稍后重试。"));
        });
      }
    });
  }

  function resetForAuthChange() {
    actionSeq++;
    clearPreviewState();
    if (previewController) { previewController.abort(); previewController = null; }
    if (orphansController) { orphansController.abort(); orphansController = null; }
    if (backupController) { backupController.abort(); backupController = null; }
    AdminCommon.clear(previewRoot);
    AdminCommon.clear(orphansRoot);
    AdminCommon.clear(backupRoot);
  }

  function init() {
    previewRoot = document.getElementById("cleanupPreviewRoot");
    executeBtn = document.getElementById("cleanupExecuteBtn");
    tokenHint = document.getElementById("cleanupTokenHint");
    orphansRoot = document.getElementById("orphansRoot");
    backupRoot = document.getElementById("backupRoot");

    AdminCommon.initShell({
      navKey: "system",
      pageTitle: "文件与系统",
      breadcrumb: [{ label: "管理后台", href: "/admin/" }, { label: "文件与系统" }]
    });

    var previewBtn = document.getElementById("cleanupPreviewBtn");
    if (previewBtn) previewBtn.addEventListener("click", loadCleanupPreview);
    if (executeBtn) executeBtn.addEventListener("click", openCleanupConfirm);
    var orphansBtn = document.getElementById("orphansRefreshBtn");
    if (orphansBtn) orphansBtn.addEventListener("click", loadOrphans);
    var backupRefreshBtn = document.getElementById("backupRefreshBtn");
    if (backupRefreshBtn) backupRefreshBtn.addEventListener("click", loadBackups);
    var backupCreateBtn = document.getElementById("backupCreateBtn");
    if (backupCreateBtn) backupCreateBtn.addEventListener("click", openBackupConfirm);

    window.addEventListener("admin-auth-cleared", resetForAuthChange);

    if (window.AdminAuth) {
      AdminAuth.requireAuth({
        onReady: function () {
          resetForAuthChange();
          loadBackups();
          loadOrphans();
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
