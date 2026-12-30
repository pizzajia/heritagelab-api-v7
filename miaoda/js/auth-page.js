/* ============================================================
   登录 / 注册表单（S9）
   依赖：api.js（apiRequest）、auth.js（HeritageAuth.safeNext）
   规则与后端保持一致：
   - 注册：用户名 3–20 位字母/数字/下划线；密码 8–128 个字符且不能全为空白
   - 登录：不套用注册的最短密码规则，只做“非空 + 不超过 128”
   - 密码永不做 trim，确认密码只在前端比对，不提交
   ============================================================ */
(function () {
  "use strict";

  var USERNAME_RE = /^[A-Za-z0-9_]{3,20}$/;

  function $(selector) {
    return document.querySelector(selector);
  }

  function setError(field, message) {
    var box = $('[data-error-for="' + field + '"]');
    var input = $("#" + field);
    if (box) {
      box.textContent = message || "";
      box.hidden = !message;
    }
    if (input) {
      if (message) {
        input.setAttribute("aria-invalid", "true");
      } else {
        input.removeAttribute("aria-invalid");
      }
    }
  }

  function clearErrors(fields) {
    fields.forEach(function (field) {
      setError(field, "");
    });
    var form = $("[data-auth-form]");
    var summary = $("[data-form-error]");
    if (summary) {
      summary.textContent = "";
      summary.hidden = true;
    }
    if (form) form.removeAttribute("aria-busy");
  }

  function showSummary(message) {
    var summary = $("[data-form-error]");
    if (!summary) return;
    summary.textContent = message;
    summary.hidden = false;
  }

  function submitting(flag, label) {
    var button = $("[data-submit]");
    var form = $("[data-auth-form]");
    if (button) {
      button.disabled = flag;
      button.textContent = flag ? "处理中…" : label;
    }
    if (form) {
      if (flag) {
        form.setAttribute("aria-busy", "true");
      } else {
        form.removeAttribute("aria-busy");
      }
    }
  }

  function validateUsername(value) {
    if (!value) return "请输入用户名。";
    if (!USERNAME_RE.test(value)) {
      return "用户名为 3–20 位英文字母、数字或下划线。";
    }
    return "";
  }

  function validateRegisterPassword(value) {
    if (!value) return "请输入密码。";
    if (value.length < 8 || value.length > 128) return "密码长度需为 8–128 个字符。";
    if (!value.trim()) return "密码不能全部为空格。";
    return "";
  }

  function validateLoginPassword(value) {
    if (!value) return "请输入密码。";
    if (value.length > 128) return "密码长度不能超过 128 个字符。";
    return "";
  }

  function bindPasswordToggle() {
    document.querySelectorAll("[data-toggle-password]").forEach(function (button) {
      button.addEventListener("click", function () {
        var input = $("#" + button.getAttribute("data-toggle-password"));
        if (!input) return;
        var show = input.type === "password";
        input.type = show ? "text" : "password";
        button.textContent = show ? "隐藏" : "显示";
        button.setAttribute("aria-pressed", show ? "true" : "false");
        input.focus();
      });
    });
  }

  function nextTarget() {
    var raw = new URLSearchParams(location.search).get("next");
    return (window.HeritageAuth && HeritageAuth.safeNext(raw)) || "/index.html";
  }

  function crossLink() {
    var link = $("#auth-switch-link");
    if (!link) return;
    var raw = new URLSearchParams(location.search).get("next");
    var base = link.getAttribute("data-base-href") || "login.html";
    if (window.HeritageAuth) {
      var target = HeritageAuth.safeNext(raw);
      link.href = HeritageAuth.sitePage(base, target || null);
    }
  }

  function goAfterAuth() {
    location.assign(nextTarget());
  }

  function onSubmit(event) {
    event.preventDefault();
    var form = event.currentTarget;
    var mode = form.getAttribute("data-auth-form");   // login | register
    var button = $("[data-submit]");
    if (button && button.disabled) return;            // 防重复提交

    var usernameInput = $("#username");
    var passwordInput = $("#password");
    var confirmInput = $("#confirm");

    var username = usernameInput ? usernameInput.value : "";
    var password = passwordInput ? passwordInput.value : "";   // 密码不 trim
    var problems = 0;

    var usernameError = validateUsername(username);
    if (usernameError) {
      setError("username", usernameError);
      problems++;
    } else {
      setError("username", "");
    }

    var passwordError = mode === "register"
      ? validateRegisterPassword(password)
      : validateLoginPassword(password);
    if (passwordError) {
      setError("password", passwordError);
      problems++;
    } else {
      setError("password", "");
    }

    if (mode === "register") {
      var confirm = confirmInput ? confirmInput.value : "";
      if (!confirm) {
        setError("confirm", "请再次输入密码。");
        problems++;
      } else if (confirm !== password) {
        setError("confirm", "两次输入的密码不一致。");
        problems++;
      } else {
        setError("confirm", "");
      }
    }

    if (problems) {
      showSummary("请先修正上方标出的内容。");
      return;
    }

    var path = mode === "register" ? "/auth/register" : "/auth/login";
    var body = JSON.stringify({ username: username, password: password });

    submitting(true, mode === "register" ? "注册并登录" : "登录");
    apiRequest(path, { method: "POST", body: body }).then(function (resp) {
      if (resp && resp.status === 200 && resp.data && resp.data.code === 0) {
        // 通知其它标签页“登录状态已变化”（只发信号，不带任何账号信息）
        if (window.HeritageAuth && HeritageAuth.broadcast) HeritageAuth.broadcast();
        goAfterAuth();
        return;
      }
      submitting(false, mode === "register" ? "注册并登录" : "登录");
      var code = resp && resp.data ? resp.data.code : null;
      if (code === 40901) {
        setError("username", "该用户名已被占用，请换一个。");
        showSummary("注册失败：用户名已被占用。");
      } else if (code === 40104) {
        showSummary("注册信息不符合要求：用户名 3–20 位字母/数字/下划线，密码 8–128 个字符。");
      } else if (code === 40001) {
        showSummary("请填写用户名和密码。");
      } else if (code === 40103) {
        showSummary("用户名或密码错误。");
      } else if (code === 42901) {
        showSummary("尝试过于频繁，请稍后再试。");
      } else if (resp && resp.status === 422) {
        showSummary("填写内容不符合要求，请检查用户名与密码。");
      } else if (resp && resp.status >= 500) {
        showSummary("服务器暂时不可用，请稍后再试。");
      } else {
        showSummary("操作失败，请稍后再试。");
      }
    }).catch(function () {
      submitting(false, mode === "register" ? "注册并登录" : "登录");
      showSummary("网络异常或请求超时，请检查网络后重试。");
    });
  }

  function boot() {
    var form = $("[data-auth-form]");
    if (!form) return;
    form.addEventListener("submit", onSubmit);
    if (window.HLAccount) HLAccount.setup(form, goAfterAuth);
    bindPasswordToggle();
    crossLink();

    // 输入时清掉该字段的错误，减少“红色一直挂着”的困惑
    ["username", "password", "confirm"].forEach(function (id) {
      var input = $("#" + id);
      if (input) {
        input.addEventListener("input", function () {
          setError(id, "");
        });
      }
    });
    clearErrors(["username", "password", "confirm"]);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
