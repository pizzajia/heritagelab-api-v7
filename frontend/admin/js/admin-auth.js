/* ============================================================
   管理员认证状态与隐私保护（S12.4 第五阶段）
   - 独立于普通用户 frontend/js/auth.js
   - 启动先请求 GET /api/admin/auth/me，确认后才加载页面数据
   - 管理员信息与 session_context 只保存在内存，不写入 localStorage/sessionStorage
   - 跨标签页只广播 {type:"admin-auth-changed"}，不携带账号、令牌或数据
   - 处理退出、会话失效、换号、bfcache、焦点复核与旧请求隔离
   ============================================================ */
(function () {
  "use strict";

  var CHANNEL_NAME = "heritage-admin-auth";
  var ALLOWED_PATHS = [
    "/admin/", "/admin/index.html", "/admin/users.html",
    "/admin/user-detail.html", "/admin/audit-logs.html", "/admin/audit-detail.html",
    "/admin/heritage.html", "/admin/heritage-detail.html", "/admin/heritage-edit.html",
    "/admin/submissions.html", "/admin/submission-detail.html",
    "/admin/artworks.html", "/admin/artwork-detail.html",
    "/admin/ai-usage.html", "/admin/system.html"
  ];

  var state = {
    status: "loading",      // loading | authed | anonymous | forbidden | unavailable | unknown
    admin: null,
    sessionContext: "",
    epoch: 0,
    seq: 0
  };

  var requireMode = false;
  var onReady = null;
  var onStateChange = null;
  var channel = null;
  var globalEventsBound = false;
  var revalidating = false;
  var lastFocusCheck = 0;
  var logoutBusy = false;

  function notify() {
    if (typeof onStateChange === "function") {
      try {
        onStateChange({ status: state.status, admin: state.admin });
      } catch (err) { /* 忽略单个监听器异常 */ }
    }
  }

  function isValidAdminData(data) {
    return !!data && typeof data === "object"
      && Number.isInteger(data.user_id) && data.user_id > 0
      && typeof data.username === "string" && data.username.length > 0
      && data.role === "admin"
      && typeof data.session_context === "string" && data.session_context.length > 0;
  }

  async function fetchMe() {
    var res = await AdminApi.me();
    if (res.ok) {
      if (!isValidAdminData(res.data)) {
        return { status: "unknown", message: "登录状态响应格式异常，请稍后重试。" };
      }
      return {
        status: "authed",
        admin: {
          user_id: res.data.user_id,
          username: res.data.username,
          nickname: res.data.nickname || res.data.username,
          role: res.data.role
        },
        sessionContext: res.data.session_context
      };
    }
    if (res.status === 401 || res.code === 40101 || res.code === 40102) {
      return { status: "anonymous" };
    }
    if (res.code === 40303) {
      return { status: "forbidden", message: res.message };
    }
    if (res.code === 50312) {
      return { status: "unavailable", message: res.message };
    }
    return {
      status: "unknown",
      message: res.message || "无法确认登录状态，请检查网络后重试。"
    };
  }

  /* ---------- 站内跳转白名单 ---------- */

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

  function sanitizeNext(raw) {
    if (!raw || typeof raw !== "string") return null;
    if (raw.length > 800) return null;
    if (raw.charAt(0) !== "/" || raw.indexOf("//") === 0 || raw.indexOf("\\") >= 0) return null;
    if (/^[a-z][a-z0-9+.-]*:/i.test(raw)) return null;
    var url;
    try {
      url = new URL(raw, location.origin);
    } catch (err) {
      return null;
    }
    if (url.origin !== location.origin || url.username || url.password) return null;
    if (ALLOWED_PATHS.indexOf(url.pathname) < 0) return null;
    if (url.pathname === "/admin/" || url.pathname === "/admin/index.html") {
      return url.pathname;
    }
    var input = url.searchParams;
    var out = new URLSearchParams();

    if (url.pathname === "/admin/user-detail.html"
        || url.pathname === "/admin/audit-detail.html"
        || url.pathname === "/admin/heritage-detail.html"
        || url.pathname === "/admin/heritage-edit.html"
        || url.pathname === "/admin/submission-detail.html"
        || url.pathname === "/admin/artwork-detail.html") {
      var id = input.get("id") || "";
      if (!/^[1-9]\d{0,11}$/.test(id)) return null;
      out.set("id", id);
      return url.pathname + "?" + out.toString();
    }

    if (url.pathname === "/admin/heritage.html") {
      var hq = (input.get("q") || "").trim();
      if (hq && hq.length <= 80) out.set("q", hq);
      var hCategory = (input.get("category") || "").trim();
      if (hCategory && hCategory.length <= 80) out.set("category", hCategory);
      var hLevel = (input.get("level") || "").trim();
      if (hLevel && hLevel.length <= 80) out.set("level", hLevel);
      var hPage = input.get("page") || "";
      if (/^[1-9]\d{0,17}$/.test(hPage)) out.set("page", hPage);
      var hPageSize = input.get("page_size") || "";
      if (hPageSize === "20" || hPageSize === "50") out.set("page_size", hPageSize);
      var hQs = out.toString();
      return url.pathname + (hQs ? "?" + hQs : "");
    }

    if (url.pathname === "/admin/submissions.html") {
      var sq = (input.get("q") || "").trim();
      if (sq && sq.length <= 80) out.set("q", sq);
      var sStatus = input.get("status") || "";
      if (["pending", "initial_passed", "approved", "rejected", "needs_changes", "withdrawn"].indexOf(sStatus) >= 0) {
        out.set("status", sStatus);
      }
      var sPage = input.get("page") || "";
      if (/^[1-9]\d{0,17}$/.test(sPage)) out.set("page", sPage);
      var sPageSize = input.get("page_size") || "";
      if (sPageSize === "20" || sPageSize === "50") out.set("page_size", sPageSize);
      var sQs = out.toString();
      return url.pathname + (sQs ? "?" + sQs : "");
    }

    if (url.pathname === "/admin/artworks.html") {
      var aq = (input.get("q") || "").trim();
      if (aq && aq.length <= 80) out.set("q", aq);
      var aStatus = input.get("status") || "";
      if (["published", "pending_review", "rejected", "hidden"].indexOf(aStatus) >= 0) {
        out.set("status", aStatus);
      }
      var aSource = input.get("source") || "";
      if (aSource === "upload" || aSource === "generated") out.set("source", aSource);
      var aPage = input.get("page") || "";
      if (/^[1-9]\d{0,17}$/.test(aPage)) out.set("page", aPage);
      var aPageSize = input.get("page_size") || "";
      if (aPageSize === "20" || aPageSize === "50") out.set("page_size", aPageSize);
      var aQs = out.toString();
      return url.pathname + (aQs ? "?" + aQs : "");
    }

    if (url.pathname === "/admin/ai-usage.html") {
      var startDate = input.get("start_date") || "";
      if (validDate(startDate)) out.set("start_date", startDate);
      var endDate = input.get("end_date") || "";
      if (validDate(endDate)) out.set("end_date", endDate);
      if (out.get("start_date") && out.get("end_date") && out.get("start_date") > out.get("end_date")) {
        out.delete("start_date");
        out.delete("end_date");
      }
      var feature = input.get("feature_type") || "";
      if (feature === "chat" || feature === "image") out.set("feature_type", feature);
      var aiStatus = input.get("status") || "";
      if (["pending", "success", "failed", "unknown", "timeout", "rejected"].indexOf(aiStatus) >= 0) {
        out.set("status", aiStatus);
      }
      var anomaly = input.get("anomaly_only") || "";
      if (anomaly === "1" || anomaly === "0") out.set("anomaly_only", anomaly);
      var aiPage = input.get("page") || "";
      if (/^[1-9]\d{0,17}$/.test(aiPage)) out.set("page", aiPage);
      var aiPageSize = input.get("page_size") || "";
      if (aiPageSize === "20" || aiPageSize === "50") out.set("page_size", aiPageSize);
      var aiQs = out.toString();
      return url.pathname + (aiQs ? "?" + aiQs : "");
    }

    if (url.pathname === "/admin/system.html") {
      return url.pathname;
    }

    if (url.pathname === "/admin/users.html") {
      var q = (input.get("q") || "").trim();
      if (q && q.length <= 80) out.set("q", q);
      var status = input.get("status") || "";
      if (status === "active" || status === "disabled") out.set("status", status);
      var role = input.get("role") || "";
      if (role === "user" || role === "admin") out.set("role", role);
      var page = input.get("page") || "";
      if (/^[1-9]\d{0,17}$/.test(page)) out.set("page", page);
      var pageSize = input.get("page_size") || "";
      if (pageSize === "20" || pageSize === "50") out.set("page_size", pageSize);
      var qs = out.toString();
      return url.pathname + (qs ? "?" + qs : "");
    }

    if (url.pathname === "/admin/audit-logs.html") {
      var actionType = (input.get("action_type") || "").trim();
      if (/^[A-Za-z0-9_.-]{1,40}$/.test(actionType)) out.set("action_type", actionType);
      var result = input.get("result") || "";
      if (result === "success" || result === "failed") out.set("result", result);
      var adminId = input.get("admin_user_id") || "";
      if (/^[1-9]\d{0,11}$/.test(adminId)) out.set("admin_user_id", adminId);
      var targetType = (input.get("target_type") || "").trim();
      if (targetType && targetType.length <= 30) out.set("target_type", targetType);
      var targetId = (input.get("target_id") || "").trim();
      if (targetId && targetId.length <= 64) out.set("target_id", targetId);
      var startDate = input.get("start_date") || "";
      if (validDate(startDate)) out.set("start_date", startDate);
      var endDate = input.get("end_date") || "";
      if (validDate(endDate)) out.set("end_date", endDate);
      if (out.get("start_date") && out.get("end_date") && out.get("start_date") > out.get("end_date")) {
        out.delete("start_date");
        out.delete("end_date");
      }
      var auditPage = input.get("page") || "";
      if (/^[1-9]\d{0,17}$/.test(auditPage)) out.set("page", auditPage);
      var auditPageSize = input.get("page_size") || "";
      if (auditPageSize === "20" || auditPageSize === "50") out.set("page_size", auditPageSize);
      var auditQs = out.toString();
      return url.pathname + (auditQs ? "?" + auditQs : "");
    }

    return null;
  }

  function currentTarget() {
    return sanitizeNext(location.pathname + location.search) || "/admin/";
  }

  function redirectToLogin(reason) {
    var next = currentTarget();
    var params = new URLSearchParams();
    if (next && next !== "/admin/") params.set("next", next);
    if (reason) params.set("reason", reason);
    var query = params.toString();
    location.replace("/admin/login.html" + (query ? "?" + query : ""));
  }

  /* ---------- 广播 ---------- */

  function broadcastChange() {
    try {
      if (typeof BroadcastChannel !== "function") return;
      var ch = channel || new BroadcastChannel(CHANNEL_NAME);
      ch.postMessage({ type: "admin-auth-changed" });
      if (!channel) ch.close();
    } catch (err) { /* 不支持时忽略，仍依靠焦点/可见性复核 */ }
  }

  function openChannel() {
    if (channel || typeof BroadcastChannel !== "function") return;
    try {
      channel = new BroadcastChannel(CHANNEL_NAME);
      channel.onmessage = function (event) {
        if (event.data && event.data.type === "admin-auth-changed") {
          revalidateNow("broadcast");
        }
      };
    } catch (err) {
      channel = null;
    }
  }

  /* ---------- 身份状态 ---------- */

  function showForbiddenGate() {
    AdminCommon.hideIdentity();
    AdminCommon.showGate({
      type: "forbidden",
      title: "当前账号无后台管理权限",
      message: "请确认使用的是有效管理员账号；如需切换账号，请重新登录。",
      actions: [
        { label: "重新登录", href: "/admin/login.html", variant: "btn-primary" },
        { label: "返回普通网站", href: "/", variant: "btn-secondary" }
      ]
    });
  }

  function showUnavailableGate(message) {
    AdminCommon.hideIdentity();
    AdminCommon.showGate({
      type: "unavailable",
      title: "后台功能尚未启用",
      message: message || "后台数据库尚未完成升级，请联系站点维护人员。",
      actions: [
        { label: "返回普通网站", href: "/", variant: "btn-secondary" }
      ]
    });
  }

  function showUnknownGate(message) {
    AdminCommon.hideIdentity();
    AdminCommon.showGate({
      type: "unknown",
      title: "无法确认登录状态",
      message: message || "网络或服务暂时不可用，请检查网络后重试。",
      actions: [
        { label: "重新确认", onClick: function () { bootstrap(); }, variant: "btn-primary" },
        { label: "返回普通网站", href: "/", variant: "btn-secondary" }
      ]
    });
  }

  function showLoadingGate() {
    AdminCommon.showGate({
      type: "loading",
      title: "正在确认登录状态",
      message: "请稍候，正在校验管理员会话。",
      loadingText: "正在校验…"
    });
  }

  function applyAuthed(result, isInitial) {
    state.epoch++;
    state.status = "authed";
    state.admin = result.admin;
    state.sessionContext = result.sessionContext;
    lastFocusCheck = Date.now();
    AdminCommon.renderIdentity(state.admin);
    AdminCommon.hideGate();
    notify();
    if (typeof onReady === "function") {
      onReady(state.admin);
    }
  }

  function applyNonAuthed(result, isInitial, anonymousReason) {
    if (result.status === "anonymous") {
      state.status = "anonymous";
      state.admin = null;
      state.sessionContext = "";
      state.epoch++;
      AdminCommon.clearSensitiveRegions();
      AdminCommon.hideIdentity();
      notify();
      redirectToLogin(anonymousReason || (isInitial ? "required" : "expired"));
      return;
    }
    if (result.status === "forbidden") {
      state.status = "forbidden";
      state.admin = null;
      state.sessionContext = "";
      state.epoch++;
      AdminCommon.clearSensitiveRegions();
      notify();
      showForbiddenGate();
      return;
    }
    if (result.status === "unavailable") {
      state.status = "unavailable";
      state.admin = null;
      state.sessionContext = "";
      state.epoch++;
      AdminCommon.clearSensitiveRegions();
      notify();
      showUnavailableGate(result.message);
      return;
    }
    state.status = "unknown";
    state.admin = null;
    state.sessionContext = "";
    state.epoch++;
    AdminCommon.clearSensitiveRegions();
    notify();
    showUnknownGate(result.message);
  }

  async function bootstrap(options) {
    var seq = ++state.seq;
    state.status = "loading";
    state.admin = null;
    state.sessionContext = "";
    AdminCommon.hideIdentity();
    showLoadingGate();
    var result = await fetchMe();
    if (seq !== state.seq) return;
    if (result.status === "authed") {
      applyAuthed(result, true);
    } else {
      applyNonAuthed(result, true, options && options.anonymousReason);
    }
  }

  /**
   * 重新向服务端确认会话；身份变化时清空页面并重新加载。
   * 返回 { status, changed }，页面在等待后可据此决定是否继续渲染。
   */
  async function revalidateNow(reason) {
    if (!requireMode || revalidating) return null;
    if (state.status === "anonymous" || state.status === "forbidden"
        || state.status === "unavailable") {
      return { status: state.status, changed: false };
    }
    revalidating = true;
    var before = state.status === "authed" && state.admin
      ? { userId: state.admin.user_id, sessionContext: state.sessionContext }
      : null;
    try {
      var result = await fetchMe();
      if (result.status === "authed") {
        var changed = !before
          || before.userId !== result.admin.user_id
          || before.sessionContext !== result.sessionContext;
        if (changed) {
          AdminCommon.clearSensitiveRegions();
          state.epoch++;
          state.status = "authed";
          state.admin = result.admin;
          state.sessionContext = result.sessionContext;
          lastFocusCheck = Date.now();
          AdminCommon.renderIdentity(state.admin);
          AdminCommon.hideGate();
          notify();
          // 身份切换：清空旧页面后重新加载，确保不残留旧账号数据
          location.reload();
          return { status: "authed", changed: true };
        }
        state.admin = result.admin;
        state.sessionContext = result.sessionContext;
        lastFocusCheck = Date.now();
        AdminCommon.renderIdentity(state.admin);
        return { status: "authed", changed: false };
      }
      applyNonAuthed(result, false);
      return { status: result.status, changed: true };
    } finally {
      revalidating = false;
    }
  }

  function scheduleFocusRevalidate() {
    if (!requireMode || state.status !== "authed") return;
    var now = Date.now();
    if (now - lastFocusCheck < 3000) return;
    lastFocusCheck = now;
    revalidateNow("focus");
  }

  function bindGlobalEvents() {
    if (globalEventsBound) return;
    globalEventsBound = true;

    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") scheduleFocusRevalidate();
    });
    window.addEventListener("focus", scheduleFocusRevalidate);

    window.addEventListener("pagehide", function (event) {
      if (!event.persisted) return;
      // 进入 bfcache 前清除页面中的管理员与业务数据
      state.seq++;
      state.epoch++;
      AdminCommon.clearSensitiveRegions();
      AdminCommon.hideIdentity();
      showLoadingGate();
    });

    window.addEventListener("pageshow", function (event) {
      if (!event.persisted) return;
      // 从 bfcache 恢复：先清除旧状态并重新校验会话；若会话已失效按过期处理
      state.seq++;
      state.epoch++;
      AdminCommon.clearSensitiveRegions();
      AdminCommon.hideIdentity();
      state.status = "loading";
      state.admin = null;
      state.sessionContext = "";
      bootstrap({ anonymousReason: "expired" });
    });
  }

  /* ---------- 页面认证入口 ---------- */

  function requireAuth(options) {
    options = options || {};
    requireMode = true;
    onReady = options.onReady || null;
    onStateChange = options.onStateChange || null;
    openChannel();
    bindGlobalEvents();
    return bootstrap();
  }

  function captureContext() {
    if (state.status !== "authed" || !state.admin) return null;
    return {
      userId: state.admin.user_id,
      sessionContext: state.sessionContext,
      epoch: state.epoch
    };
  }

  function isCurrent(context) {
    return !!context && state.status === "authed" && !!state.admin
      && context.epoch === state.epoch
      && context.sessionContext === state.sessionContext
      && context.userId === state.admin.user_id;
  }

  function handleApiFailure(resp) {
    if (!resp) return false;
    if (resp.status === 401 || resp.code === 40101 || resp.code === 40102) {
      state.seq++;
      state.epoch++;
      state.status = "anonymous";
      state.admin = null;
      state.sessionContext = "";
      AdminCommon.clearSensitiveRegions();
      AdminCommon.hideIdentity();
      notify();
      redirectToLogin("expired");
      return true;
    }
    if (resp.code === 40303) {
      state.seq++;
      state.epoch++;
      state.status = "forbidden";
      state.admin = null;
      state.sessionContext = "";
      AdminCommon.clearSensitiveRegions();
      notify();
      showForbiddenGate();
      return true;
    }
    if (resp.code === 50312) {
      state.seq++;
      state.epoch++;
      state.status = "unavailable";
      state.admin = null;
      state.sessionContext = "";
      AdminCommon.clearSensitiveRegions();
      notify();
      showUnavailableGate(resp.message);
      return true;
    }
    return false;
  }

  function finishLogout(reason) {
    state.seq++;
    state.epoch++;
    state.status = "anonymous";
    state.admin = null;
    state.sessionContext = "";
    AdminCommon.clearSensitiveRegions();
    AdminCommon.hideIdentity();
    notify();
    broadcastChange();
    redirectToLogin(reason);
  }

  async function logout() {
    if (logoutBusy) return;
    var context = captureContext();
    if (!context) {
      redirectToLogin("required");
      return;
    }
    logoutBusy = true;
    var btn = document.getElementById("logoutBtn");
    if (btn) btn.disabled = true;
    try {
      var res = await AdminApi.logout(context);
      if (!isCurrent(context) && !(res.code === 40101 || res.code === 40102 || res.status === 401)) {
        // 身份已变化：不继续使用旧账号结果
        return;
      }
      if (res.ok || res.code === 40101 || res.code === 40102 || res.status === 401) {
        finishLogout("loggedout");
        return;
      }
      if (res.code === 40004) {
        // 安全校验失败：清空旧数据与输入，重新核对身份，不自动重试
        state.seq++;
        state.epoch++;
        state.status = "unknown";
        state.admin = null;
        state.sessionContext = "";
        AdminCommon.clearSensitiveRegions();
        notify();
        showUnknownGate("安全校验失败，已清除页面数据。请重新确认登录状态后再操作。");
        return;
      }
      if (res.resultUnknown) {
        // 退出结果未知：清除页面数据，提供重新确认入口，不自动重试
        state.seq++;
        state.epoch++;
        state.status = "unknown";
        state.admin = null;
        state.sessionContext = "";
        AdminCommon.clearSensitiveRegions();
        notify();
        showUnknownGate("退出请求的结果暂未确认。请重新确认登录状态，避免残留旧数据。");
        return;
      }
      if (handleApiFailure(res)) return;
      AdminCommon.showToast(res.message || "退出失败，请稍后重试。", "error");
    } finally {
      logoutBusy = false;
      if (btn) btn.disabled = false;
    }
  }

  window.AdminAuth = {
    requireAuth: requireAuth,
    checkExisting: fetchMe,
    revalidateNow: revalidateNow,
    logout: logout,
    handleApiFailure: handleApiFailure,
    captureContext: captureContext,
    isCurrent: isCurrent,
    safeNext: sanitizeNext,
    currentTarget: currentTarget,
    redirectToLogin: redirectToLogin,
    broadcastChange: broadcastChange,
    getState: function () {
      return { status: state.status, admin: state.admin };
    }
  };
})();
