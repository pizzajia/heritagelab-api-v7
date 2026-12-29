/* ============================================================
   管理员独立登录页（S12.4 第五阶段）
   - 调用 POST /api/admin/auth/login 与 GET /api/admin/auth/me
   - 不保存密码/令牌到 localStorage 或 sessionStorage
   - 不提供注册入口；跳转目标仅允许后台内部已批准页面
   ============================================================ */
(function () {
  "use strict";

  var form = document.getElementById("loginForm");
  var usernameInput = document.getElementById("loginUsername");
  var passwordInput = document.getElementById("loginPassword");
  var submitBtn = document.getElementById("loginSubmit");
  var errorBox = document.querySelector("[data-login-error]");
  var noticeBox = document.querySelector("[data-login-notice]");
  var toggleBtn = document.getElementById("togglePassword");
  var busy = false;
  var userInteracted = false;

  function nextTarget() {
    var raw = new URLSearchParams(location.search).get("next");
    return (window.AdminAuth && AdminAuth.safeNext(raw)) || "/admin/";
  }

  // A-05：统一走 HeritageStates.inlineError
  function showError(message) {
    window.HeritageStates.inlineError(errorBox, message);
  }

  function showNotice(message) {
    if (!noticeBox) return;
    noticeBox.textContent = message || "";
    noticeBox.hidden = !message;
  }

  function fieldError(name, message) {
    var box = document.querySelector('[data-error-for="' + name + '"]');
    var input = name === "username" ? usernameInput : passwordInput;
    if (box) {
      box.textContent = message || "";
      box.hidden = !message;
    }
    if (input) {
      if (message) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    }
  }

  function clearErrors() {
    fieldError("username", "");
    fieldError("password", "");
    showError("");
  }

  function setBusy(flag) {
    busy = !!flag;
    if (submitBtn) {
      submitBtn.disabled = !!flag;
      submitBtn.textContent = flag ? "登录中…" : "登录后台";
    }
    if (form) {
      if (flag) form.setAttribute("aria-busy", "true");
      else form.removeAttribute("aria-busy");
    }
    if (usernameInput) usernameInput.readOnly = !!flag;
    if (passwordInput) passwordInput.readOnly = !!flag;
  }

  function bindToggle() {
    if (!toggleBtn || !passwordInput) return;
    toggleBtn.addEventListener("click", function () {
      var show = passwordInput.type === "password";
      passwordInput.type = show ? "text" : "password";
      toggleBtn.textContent = show ? "隐藏" : "显示";
      toggleBtn.setAttribute("aria-pressed", show ? "true" : "false");
      toggleBtn.setAttribute("aria-label", show ? "隐藏密码" : "显示密码");
      passwordInput.focus();
    });
  }

  function redirectAfterLogin() {
    location.replace(nextTarget());
  }

  function readReasonNotice() {
    var reason = new URLSearchParams(location.search).get("reason");
    if (reason === "expired") showNotice("登录状态已失效，请重新登录。");
    else if (reason === "loggedout") showNotice("已退出登录。");
    else if (reason === "required") showNotice("请先登录管理员账号。");
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (busy) return;
    clearErrors();
    var username = usernameInput ? usernameInput.value.trim() : "";
    var password = passwordInput ? passwordInput.value : "";
    var hasError = false;
    if (!username) {
      fieldError("username", "请输入管理员用户名。");
      hasError = true;
    }
    if (!password) {
      fieldError("password", "请输入密码。");
      hasError = true;
    }
    if (hasError) {
      if (!username && usernameInput) usernameInput.focus();
      else if (passwordInput) passwordInput.focus();
      return;
    }
    if (password.length > 128) {
      fieldError("password", "密码长度不能超过 128 个字符。");
      passwordInput.focus();
      return;
    }

    setBusy(true);
    var res = await AdminApi.login(username, password);
    if (res.ok) {
      var data = res.data;
      if (!data || typeof data !== "object" || !Number.isInteger(data.user_id)
          || data.user_id < 1 || typeof data.session_context !== "string"
          || !data.session_context || data.role !== "admin") {
        setBusy(false);
        showError("登录响应格式异常，请刷新页面后重试。");
        return;
      }
      // 登录成功：不保存任何令牌/密码到浏览器存储
      if (passwordInput) passwordInput.value = "";
      if (window.AdminAuth) AdminAuth.broadcastChange();
      redirectAfterLogin();
      return;
    }

    setBusy(false);
    if (passwordInput) passwordInput.focus();
    if (res.networkError || res.parseError) {
      showError(res.message || "网络连接异常，请检查网络后重试。");
      return;
    }
    if (res.code === 40103 || res.status === 401) {
      showError("用户名或密码错误。");
      return;
    }
    if (res.code === 42901) {
      showError("尝试过于频繁，请稍后再试。");
      return;
    }
    if (res.code === 50312) {
      showError("后台功能尚未启用，请先完成数据库升级。");
      return;
    }
    if (res.code === 40004) {
      showError("安全校验失败，请刷新页面后重试。");
      return;
    }
    if (res.code === 40001) {
      showError("请输入正确的用户名和密码。");
      return;
    }
    showError(res.message || "登录失败，请稍后重试。");
  }

  async function checkExistingSession() {
    if (!window.AdminAuth) return;
    var result = await AdminAuth.checkExisting();
    if (busy || userInteracted) return;
    if (result.status === "authed") {
      redirectAfterLogin();
      return;
    }
    if (result.status === "unavailable") {
      showError("后台功能尚未启用，请先完成数据库升级。");
      return;
    }
    if (result.status === "forbidden") {
      showNotice("当前账号无后台管理权限，请使用管理员账号登录。");
      return;
    }
    if (result.status === "unknown") {
      showNotice("暂时无法确认当前登录状态，可直接尝试登录。");
    }
  }

  function init() {
    bindToggle();
    readReasonNotice();
    if (usernameInput) {
      usernameInput.addEventListener("input", function () {
        userInteracted = true;
        fieldError("username", "");
        showError("");
      });
    }
    if (passwordInput) {
      passwordInput.addEventListener("input", function () {
        userInteracted = true;
        fieldError("password", "");
        showError("");
      });
    }
    if (form) form.addEventListener("submit", handleSubmit);
    checkExistingSession();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
