/* ============================================================
   用户详情与禁用/恢复（S12.4 第五阶段）
   - 数据来源：GET /api/admin/users/{id}
   - 写操作：PATCH /api/admin/users/{id}/status
   - 严格按后端 permissions 控制操作入口，禁止管理员禁用自身
   - 二次确认弹窗绑定操作时的管理员身份/会话上下文/目标快照
   - 40004/40902 清空弹窗并重新核对；网络/解析异常显示“结果未知”，
     不自动重试，提供重新读取用户状态入口
   ============================================================ */
(function () {
  "use strict";

  var detailRoot = null;
  var targetId = null;
  var localSeq = 0;
  var controller = null;

  function isNonNegInt(value) {
    return Number.isInteger(value) && value >= 0;
  }

  function validDetail(data) {
    if (!data || typeof data !== "object") return false;
    var u = data.user;
    var s = data.stats;
    var p = data.permissions;
    if (!u || !s || !p) return false;
    if (!Number.isInteger(u.id) || u.id < 1 || typeof u.username !== "string"
        || typeof u.role !== "string" || typeof u.status !== "string"
        || typeof u.created_at !== "string") {
      return false;
    }
    if (u.id !== targetId) return false;
    if (!s.artworks || !s.uploads || !s.ai_usage || !s.sessions) return false;
    var art = s.artworks;
    var up = s.uploads;
    var ai = s.ai_usage;
    if (![art.total, art.published, art.pending_review, art.rejected, art.hidden,
      up.total, up.temporary, up.published, up.deleted, up.expired,
      ai.total_records, ai.today_chat_used, ai.today_image_used,
      s.sessions.active_count].every(isNonNegInt)) {
      return false;
    }
    if (typeof p.can_disable !== "boolean" || typeof p.can_restore !== "boolean"
        || typeof p.is_self !== "boolean") {
      return false;
    }
    return true;
  }

  function detailRow(label, valueNode) {
    var row = AdminCommon.el("div", "detail-row");
    row.appendChild(AdminCommon.el("span", "detail-label", label));
    if (valueNode && valueNode.nodeType) {
      var wrap = AdminCommon.el("strong", "detail-value");
      wrap.appendChild(valueNode);
      row.appendChild(wrap);
    } else {
      row.appendChild(AdminCommon.el("strong", "detail-value", valueNode == null ? "—" : String(valueNode)));
    }
    return row;
  }

  function infoCard(title, iconName, rows) {
    var card = AdminCommon.el("section", "info-card");
    var head = AdminCommon.el("div", "info-card-head");
    var iconWrap = AdminCommon.el("span", "info-icon");
    iconWrap.appendChild(AdminCommon.icon(iconName, 18));
    head.appendChild(iconWrap);
    head.appendChild(AdminCommon.el("h2", "info-card-title", title));
    card.appendChild(head);
    var body = AdminCommon.el("div", "detail-rows");
    rows.forEach(function (row) {
      body.appendChild(detailRow(row.label, row.value));
    });
    card.appendChild(body);
    return card;
  }

  function statPair(label, value) {
    var box = AdminCommon.el("div", "stat-pair");
    box.appendChild(AdminCommon.el("span", "stat-pair-label", label));
    box.appendChild(AdminCommon.el("strong", "stat-pair-value", AdminCommon.formatNumber(value)));
    return box;
  }

  function statCard(title, iconName, totalLabel, totalValue, pairs, footNote) {
    var card = AdminCommon.el("section", "info-card");
    var head = AdminCommon.el("div", "info-card-head");
    var iconWrap = AdminCommon.el("span", "info-icon");
    iconWrap.appendChild(AdminCommon.icon(iconName, 18));
    head.appendChild(iconWrap);
    head.appendChild(AdminCommon.el("h2", "info-card-title", title));
    card.appendChild(head);
    var body = AdminCommon.el("div", "info-card-body");
    var total = AdminCommon.el("div", "stat-total");
    total.appendChild(AdminCommon.el("span", "stat-total-label", totalLabel));
    total.appendChild(AdminCommon.el("strong", "stat-total-value", AdminCommon.formatNumber(totalValue)));
    body.appendChild(total);
    if (pairs && pairs.length) {
      var grid = AdminCommon.el("div", "stat-pair-grid");
      pairs.forEach(function (item) {
        grid.appendChild(statPair(item.label, item.value));
      });
      body.appendChild(grid);
    }
    if (footNote) body.appendChild(AdminCommon.el("p", "panel-foot", footNote));
    card.appendChild(body);
    return card;
  }

  function permissionNotice(text) {
    var box = AdminCommon.el("div", "permission-notice");
    var iconWrap = AdminCommon.el("span", "permission-icon");
    iconWrap.appendChild(AdminCommon.icon("lock", 18));
    box.appendChild(iconWrap);
    var textWrap = AdminCommon.el("div", "permission-text");
    textWrap.appendChild(AdminCommon.el("strong", "", "当前账号受保护"));
    textWrap.appendChild(AdminCommon.el("p", "", text));
    box.appendChild(textWrap);
    return box;
  }

  function renderDetail(data) {
    AdminCommon.clear(detailRoot);
    var u = data.user;
    var s = data.stats;
    var p = data.permissions;
    var wrap = AdminCommon.el("div", "detail-wrap");

    // 顶部身份卡与操作区
    var profile = AdminCommon.el("section", "profile-card");
    var profileMain = AdminCommon.el("div", "profile-main");
    var avatar = AdminCommon.el("span", "profile-avatar");
    avatar.setAttribute("aria-hidden", "true");
    var chars = Array.from(u.nickname || u.username || "用");
    avatar.textContent = chars.length ? chars[0] : "用";
    profileMain.appendChild(avatar);
    var profileText = AdminCommon.el("div", "profile-text");
    var nameLine = AdminCommon.el("div", "profile-name-line");
    nameLine.appendChild(AdminCommon.el("h2", "profile-name", u.nickname || u.username));
    nameLine.appendChild(AdminCommon.badge(
      AdminCommon.roleLabel(u.role), u.role === "admin" ? "admin" : "user"));
    nameLine.appendChild(AdminCommon.badge(
      AdminCommon.statusLabel(u.status), u.status === "active" ? "active" : "disabled"));
    profileText.appendChild(nameLine);
    profileText.appendChild(AdminCommon.el("p", "profile-meta",
      "用户名：" + u.username + " · 用户 ID：#" + u.id + " · 注册时间：" + AdminCommon.formatDateTime(u.created_at)));
    profileMain.appendChild(profileText);
    profile.appendChild(profileMain);

    var actionArea = AdminCommon.el("div", "profile-actions");
    if (u.status === "active") {
      if (p.can_disable === true) {
        var disableBtn = AdminCommon.el("button", "btn btn-danger", "禁用用户");
        disableBtn.type = "button";
        disableBtn.id = "userStatusActionBtn";
        disableBtn.addEventListener("click", function () { openStatusModal("disable", data); });
        actionArea.appendChild(disableBtn);
      } else {
        var reason = p.is_self
          ? "不能禁用当前登录的管理员账号。"
          : AdminCommon.permissionReason(p.reason_code);
        actionArea.appendChild(permissionNotice(reason));
      }
    } else if (u.status === "disabled") {
      if (p.can_restore === true) {
        var restoreBtn = AdminCommon.el("button", "btn btn-primary", "恢复用户");
        restoreBtn.type = "button";
        restoreBtn.id = "userStatusActionBtn";
        restoreBtn.addEventListener("click", function () { openStatusModal("restore", data); });
        actionArea.appendChild(restoreBtn);
      } else {
        var restoreReason = p.reason_code
          ? AdminCommon.permissionReason(p.reason_code)
          : "当前账号受保护，暂不可恢复。";
        actionArea.appendChild(permissionNotice(restoreReason));
      }
    } else {
      actionArea.appendChild(permissionNotice("当前账号状态未知，暂不可执行状态变更。"));
    }
    profile.appendChild(actionArea);
    wrap.appendChild(profile);

    var privacy = AdminCommon.el("p", "privacy-note");
    var privacyIcon = AdminCommon.el("span", "privacy-icon");
    privacyIcon.appendChild(AdminCommon.icon("shield", 16));
    privacy.appendChild(privacyIcon);
    privacy.appendChild(AdminCommon.el("span", "",
      "为保护用户隐私，本页仅显示统计数量，不展示密码、会话令牌、问答正文、AI 提示词或原图等私人内容。"));
    wrap.appendChild(privacy);

    var infoGrid = AdminCommon.el("div", "detail-grid");
    infoGrid.appendChild(infoCard("基础信息", "users", [
      { label: "用户 ID", value: "#" + u.id },
      { label: "用户名", value: u.username },
      { label: "昵称", value: u.nickname || "—" },
      { label: "用户角色", value: AdminCommon.roleLabel(u.role) },
      { label: "账号状态", value: AdminCommon.statusLabel(u.status) },
      { label: "注册时间", value: AdminCommon.formatDateTime(u.created_at) }
    ]));

    infoGrid.appendChild(statCard("作品统计", "image", "作品总数", s.artworks.total, [
      { label: "已发布", value: s.artworks.published },
      { label: "待审核", value: s.artworks.pending_review },
      { label: "已驳回", value: s.artworks.rejected },
      { label: "已隐藏", value: s.artworks.hidden }
    ]));

    infoGrid.appendChild(statCard("上传统计", "file", "上传记录总数", s.uploads.total, [
      { label: "临时文件", value: s.uploads.temporary },
      { label: "已发布", value: s.uploads.published },
      { label: "已删除", value: s.uploads.deleted },
      { label: "已过期", value: s.uploads.expired }
    ]));

    infoGrid.appendChild(statCard("AI 使用统计", "chat", "AI 历史记录总数", s.ai_usage.total_records, [
      { label: "今日问答", value: s.ai_usage.today_chat_used },
      { label: "今日生图", value: s.ai_usage.today_image_used }
    ], "今日问答与生图按北京时间自然日统计。"));

    infoGrid.appendChild(statCard("活跃会话", "lock", "活跃会话数量", s.sessions.active_count, [],
      "仅显示当前有效会话数量，不展示任何登录凭据。"));
    wrap.appendChild(infoGrid);

    detailRoot.appendChild(wrap);
  }

  function showResultUnknown(message) {
    AdminCommon.closeModal(true, true);
    AdminCommon.clear(detailRoot);
    var box = AdminCommon.el("div", "result-unknown");
    box.setAttribute("role", "alert");
    var iconWrap = AdminCommon.el("div", "state-icon");
    iconWrap.appendChild(AdminCommon.icon("alert", 28));
    box.appendChild(iconWrap);
    box.appendChild(AdminCommon.el("h2", "state-title", "操作结果暂未确认"));
    box.appendChild(AdminCommon.el("p", "state-text", message || "网络或响应异常，操作结果暂未确认。"));
    box.appendChild(AdminCommon.el("p", "state-text",
      "为避免重复操作，系统不会自动重试。请重新读取用户状态核对后再决定下一步。"));
    var actions = AdminCommon.el("div", "state-actions");
    var reread = AdminCommon.el("button", "btn btn-primary", "重新读取用户状态");
    reread.type = "button";
    reread.addEventListener("click", function () { loadDetail(); });
    actions.appendChild(reread);
    var back = AdminCommon.el("a", "btn btn-secondary", "返回用户列表");
    back.href = "/admin/users.html";
    actions.appendChild(back);
    box.appendChild(actions);
    detailRoot.appendChild(box);
  }

  async function recoverAfterConflict(message) {
    AdminCommon.closeModal(true, true);
    AdminCommon.showToast(message, "error");
    var result = await AdminAuth.revalidateNow("write-conflict");
    if (!result) {
      loadDetail();
      return;
    }
    if (result.status === "authed" && !result.changed) {
      loadDetail();
    }
  }

  function validStatusResult(data, expectedId, expectedStatus) {
    return !!data && typeof data === "object"
      && data.id === expectedId
      && data.status === expectedStatus
      && isNonNegInt(data.sessions_revoked)
      && Number.isInteger(data.audit_id) && data.audit_id > 0;
  }

  function openStatusModal(action, data) {
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context || !AdminAuth.isCurrent(context)) {
      AdminCommon.showToast("登录状态已变化，请刷新页面后重新核对。", "error");
      return;
    }
    var target = {
      id: data.user.id,
      username: data.user.username,
      nickname: data.user.nickname || "",
      currentStatus: data.user.status,
      action: action
    };
    var isDisable = action === "disable";
    var expectedStatus = isDisable ? "disabled" : "active";
    var actionName = isDisable ? "禁用" : "恢复";
    var impact = isDisable
      ? ["禁用后，该用户所有登录会话立即失效，需要重新登录。",
        "不会删除、隐藏或修改该用户的作品、文件与历史记录。"]
      : ["恢复后，该账号可重新登录。",
        "旧会话不会自动恢复，用户需要重新登录。",
        "不会修改其作品、文件与历史记录。"];

    AdminCommon.openConfirmModal({
      title: actionName + "用户：" + target.username + "（ID: " + target.id + "）",
      subtitle: "请核对目标账号与操作影响，填写原因后再次确认。",
      rows: [
        { label: "目标账号", value: target.username + (target.nickname ? "（" + target.nickname + "）" : "") },
        { label: "用户 ID", value: "#" + target.id },
        { label: "当前状态", value: AdminCommon.statusLabel(target.currentStatus) },
        { label: "操作名称", value: actionName + "账号" }
      ],
      impact: impact,
      reasonRequired: true,
      reasonLabel: "操作原因（必填）",
      reasonPlaceholder: isDisable
        ? "请填写禁用原因，例如：多次发布违规内容"
        : "请填写恢复原因，例如：已完成申诉核实",
      confirmLabel: isDisable ? "确认禁用" : "确认恢复",
      confirmVariant: isDisable ? "danger" : "primary",
      onConfirm: async function (reason, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        var res = await AdminApi.updateUserStatus(
          target.id,
          { status: expectedStatus, reason: reason, confirm: true },
          context
        );

        if (res.aborted) {
          helpers.setBusy(false);
          return;
        }
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          AdminAuth.revalidateNow("write-identity");
          return;
        }
        if (res.ok) {
          if (!validStatusResult(res.data, target.id, expectedStatus)) {
            showResultUnknown("服务器返回的成功响应不完整，操作结果暂未确认。");
            return;
          }
          AdminCommon.closeModal(true, true);
          if (isDisable) {
            AdminCommon.showToast(
              "已禁用用户 " + target.username + "，已撤销 " + res.data.sessions_revoked + " 个会话。",
              "success");
          } else {
            AdminCommon.showToast(
              "已恢复用户 " + target.username + "。旧会话不会自动恢复，用户需重新登录。",
              "success");
          }
          loadDetail();
          return;
        }
        if (res.resultUnknown) {
          showResultUnknown(res.message || "网络或响应异常，操作结果暂未确认。");
          return;
        }
        if (res.code === 40004) {
          await recoverAfterConflict("安全校验失败，已清除本次填写内容，请重新核对身份与用户状态后再操作。");
          return;
        }
        if (res.code === 40902) {
          await recoverAfterConflict(res.message || "账号状态或登录身份已发生变化，请重新核对后再操作。");
          return;
        }
        if (res.code === 40101 || res.code === 40102 || res.code === 40303
            || res.code === 50312 || res.status === 401) {
          AdminCommon.closeModal(true, true);
          AdminAuth.handleApiFailure(res);
          return;
        }
        if (res.code === 40401) {
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast("用户不存在或已被删除。", "error");
          loadDetail();
          return;
        }
        helpers.setBusy(false);
        helpers.setError(res.message || "操作失败，请稍后重试。");
      }
    });
  }

  async function loadDetail() {
    if (!detailRoot) return;
    if (!targetId) {
      AdminCommon.showError(detailRoot, "用户 ID 不合法或缺失，无法查看用户详情。", null, {
        title: "无法查看用户详情",
        backHref: "/admin/users.html",
        backLabel: "返回用户列表"
      });
      return;
    }
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) return;
    var seq = ++localSeq;
    if (controller) controller.abort();
    controller = new AbortController();
    AdminCommon.showLoading(detailRoot, { layout: "detail", message: "正在加载用户详情…" });

    var res = await AdminApi.getUserDetail(targetId, { signal: controller.signal });
    if (res.aborted) return;
    if (seq !== localSeq || !AdminAuth.isCurrent(context)) return;

    if (res.ok) {
      if (!validDetail(res.data)) {
        AdminCommon.showError(detailRoot, "用户详情响应格式异常，请稍后重试。", loadDetail, {
          backHref: "/admin/users.html",
          backLabel: "返回用户列表"
        });
        return;
      }
      renderDetail(res.data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    if (res.code === 40401) {
      AdminCommon.showError(detailRoot, "用户不存在或已被删除。", null, {
        title: "用户不存在",
        backHref: "/admin/users.html",
        backLabel: "返回用户列表"
      });
      return;
    }
    AdminCommon.showError(detailRoot, res.message || "用户详情加载失败，请稍后重试。", loadDetail, {
      backHref: "/admin/users.html",
      backLabel: "返回用户列表"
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
    targetId = AdminCommon.parsePositiveInt(rawId, 12);

    AdminCommon.initShell({
      navKey: "users",
      pageTitle: "用户详情",
      breadcrumb: [
        { label: "管理后台", href: "/admin/" },
        { label: "用户管理", href: "/admin/users.html" },
        { label: "用户详情" }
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
