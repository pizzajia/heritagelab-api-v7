/* ============================================================
   登录状态与额度（S9）
   - 全站共用：首页、pages/*.html 都引入本文件
   - 每次加载用 GET /api/auth/me 恢复会话；已登录才查额度
   - 站内页面地址统一由 sitePage() 生成（全部位于 /pages/ 下）
   - 跨标签页只用 BroadcastChannel 发送“状态已变化”的信号，
     不发送也不存储昵称、额度、令牌、密码、Cookie
   ============================================================ */
(function () {
  "use strict";

  // D-02：站内页面白名单由唯一路由元数据生成，新增页面不再需要改这里
  var AUTH_PAGES = (function () {
    var paths = window.HeritageRoutes.authPaths();
    return new RegExp("^(" + paths.map(function (path) {
      return path.replace(/\./g, "\\.");
    }).join("|") + ")$");
  })();

  var state = {
    status: "loading",   // loading | anonymous | authed | unknown
    user: null,
    quota: null,
    quotaError: "",
    logoutError: "",
    logoutBusy: false,
    seq: 0,              // 请求序号：旧请求回来时不能覆盖新状态
    lastChecked: 0,
    // S18-R：每次向服务端复核会话完成（含同账号）都递增，
    // 让私有剪纸列表等模块知道“会话已重新确认”，从而重新获取数据。
    authRevision: 0,
  };

  var listeners = [];
  var channel = null;
  var refreshing = false;

  /* ---------- 站内地址 ---------- */

  function sitePage(name, next) {
    var url = "/pages/" + name;
    var target = next ? safeNext(next) : null;
    return target ? url + "?next=" + encodeURIComponent(target) : url;
  }

  function homeUrl() {
    return "/index.html";
  }

  function currentTarget() {
    var path = location.pathname.replace(/^\/+/, "");
    if (!path) path = "index.html";
    return "/" + path + location.search;
  }

  function safeNext(raw) {
    if (!raw) return null;
    var value = String(raw).trim();
    if (!value) return null;
    if (/^[a-z][a-z0-9+.-]*:/i.test(value)) return null;   // http:、javascript: 等
    if (value.indexOf("//") === 0) return null;            // 协议相对
    if (value.indexOf("\\") >= 0) return null;
    var url;
    try {
      url = new URL(value, location.origin);
    } catch (err) {
      return null;
    }
    if (url.origin !== location.origin) return null;       // 外站
    var path = url.pathname.replace(/^\/+/, "");
    if (!path) path = "index.html";
    if (!AUTH_PAGES.test(path)) return null;                // 只允许本站现有页面
    if (/(^|\/)(login|register)\.html$/.test(path)) return null;   // 防登录循环
    return "/" + path + url.search;
  }

  function loginUrl(next) {
    return sitePage("login.html", next || currentTarget());
  }

  function registerUrl(next) {
    return sitePage("register.html", next || currentTarget());
  }

  /* ---------- 工具 ---------- */

  function el(tag, className, value) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (value != null) node.textContent = String(value);
    return node;
  }

  function isOk(resp) {
    return !!resp && resp.status === 200 && resp.data && resp.data.code === 0;
  }

  function payload(resp) {
    return resp && resp.data && resp.data.data !== undefined ? resp.data.data : null;
  }

  function isAuthError(resp) {
    if (!resp) return false;
    var code = resp.data ? resp.data.code : null;
    return resp.status === 401 || code === 40101 || code === 40102;
  }

  // E-02：业务码文案统一由 js/http.js 提供，页面只消费 message/code
  var MESSAGES = window.Http.MESSAGES;

  function messageFor(resp) {
    var body = (resp && resp.data) || {};
    if (window.Http.MESSAGES[body.code]) return window.Http.MESSAGES[body.code];
    if (resp && resp.status === 422) return "填写内容不符合要求，请检查后重试。";
    if (resp && resp.status >= 500) return "服务器暂时不可用，请稍后再试。";
    return body.message ? "操作失败：" + body.message : "操作失败，请稍后再试。";
  }

  /* ---------- 跨标签页信号 ---------- */

  function openChannel() {
    if (channel || typeof window.BroadcastChannel !== "function") return;
    try {
      channel = new BroadcastChannel("heritage-auth");
      channel.onmessage = function (event) {
        // 只接收“状态已变化”的信号，不携带任何账号信息
        if (event.data && event.data.type === "auth-changed") refresh();
      };
    } catch (err) {
      channel = null;
    }
  }

  function broadcast() {
    try {
      if (channel) channel.postMessage({ type: "auth-changed" });
    } catch (err) {
      /* 个别浏览器不支持时忽略，仍可依靠聚焦/可见性检查 */
    }
  }

  /* ---------- 状态更新 ---------- */

  function notify() {
    listeners.forEach(function (fn) {
      try {
        fn(state);
      } catch (err) {
        /* 单个监听器出错不影响其它逻辑 */
      }
    });
  }

  function setAnonymous() {
    state.status = "anonymous";
    state.user = null;
    state.quota = null;
    state.quotaError = "";
    state.lastChecked = Date.now();
    state.authRevision += 1;
    render();
    notify();
  }

  function loadQuota(seq) {
    return apiRequest("/ai/quota").then(function (resp) {
      if (seq !== state.seq) return;
      if (isOk(resp)) {
        state.quota = payload(resp);
        state.quotaError = "";
        render();
        notify();
        return;
      }
      if (isAuthError(resp)) {
        // 会话在查额度时失效：同步清理身份，而不是显示“额度为 0”
        setAnonymous();
        broadcast();
        return;
      }
      state.quota = null;
      state.quotaError = messageFor(resp);
      render();
      notify();
    }).catch(function () {
      if (seq !== state.seq) return;
      state.quota = null;
      state.quotaError = "网络异常，额度暂不可用。";
      render();
      notify();
    });
  }

  function refresh() {
    if (refreshing) return Promise.resolve();
    refreshing = true;
    var seq = ++state.seq;
    return apiRequest("/auth/me").then(function (resp) {
      if (seq !== state.seq) return;
      if (isOk(resp) && payload(resp)) {
        state.status = "authed";
        state.user = payload(resp);
        state.lastChecked = Date.now();
        state.authRevision += 1;
        // 切换账号时先清掉上一个账号的额度，避免旧数字残留
        state.quota = null;
        render();
        notify();
        return loadQuota(seq);
      }
      if (isAuthError(resp)) {
        setAnonymous();
        return;
      }
      // 服务端异常/非 JSON：不冒充已登录，也不冒充已退出
      state.status = "unknown";
      state.user = null;
      state.quota = null;
      state.quotaError = messageFor(resp);
      state.authRevision += 1;
      render();
      notify();
    }).catch(function () {
      if (seq !== state.seq) return;
      state.status = "unknown";
      state.user = null;
      state.quota = null;
      state.quotaError = "网络异常，暂时无法确认登录状态。";
      state.authRevision += 1;
      render();
      notify();
    }).then(function () {
      refreshing = false;
    });
  }

  function logout() {
    if (state.logoutBusy) return Promise.resolve(false);
    var seq = ++state.seq;
    state.logoutBusy = true;
    state.logoutError = "";
    render();

    return apiRequest("/auth/logout", { method: "POST" }).then(function (resp) {
      if (seq !== state.seq) return false;
      state.logoutBusy = false;
      if (isOk(resp) || isAuthError(resp)) {
        // 服务端已确认失效（或本来就失效）：清理前端状态
        state.logoutError = "";
        setAnonymous();
        clearToast();
        broadcast();
        return true;
      }
      state.logoutError = "退出未完成，请检查网络后重试。";
      render();
      showLogoutToast();
      return false;
    }).catch(function () {
      if (seq !== state.seq) return false;
      state.logoutBusy = false;
      state.logoutError = "退出未完成，请检查网络后重试。";
      render();
      showLogoutToast();
      return false;
    });
  }

  /* ---------- 可见提示（独立于额度错误） ---------- */

  function clearToast() {
    var node = document.querySelector("[data-auth-toast]");
    if (node && node.parentNode) node.parentNode.removeChild(node);
  }

  function showLogoutToast() {
    clearToast();
    var box = el("div", "auth-toast");
    box.setAttribute("data-auth-toast", "");
    box.setAttribute("role", "alert");
    box.setAttribute("aria-live", "assertive");
    box.appendChild(el("span", "auth-toast-text", "退出未完成，请检查网络后重试。"));
    var retry = el("button", "auth-toast-action", "重试退出");
    retry.type = "button";
    retry.addEventListener("click", function () {
      retry.disabled = true;
      retry.textContent = "重试中…";
      logout();
    });
    box.appendChild(retry);
    var close = el("button", "auth-toast-close", "关闭");
    close.type = "button";
    close.setAttribute("aria-label", "关闭提示");
    close.addEventListener("click", function () {
      clearToast();
    });
    box.appendChild(close);
    document.body.appendChild(box);
  }

  /* ---------- 导航渲染 ---------- */

  // 今日个人余额 = limit - used（旧接口缺 used 时退回 remaining）
  function quotaBalance(item) {
    if (!item) return null;
    if (typeof item.limit === "number" && typeof item.used === "number") {
      return item.limit - item.used;
    }
    if (typeof item.remaining === "number") return item.remaining;
    return null;
  }

  // 额度闸门：区分「今日个人用完」与「全站暂停/预算」两种不可调用情形
  // feature: "chat" | "image"；返回 { blocked, message, exhausted, suspended, balance }
  function quotaGate(feature) {
    var item = state.quota ? state.quota[feature] : null;
    if (!item) return { blocked: false, message: "", exhausted: false, suspended: false, balance: null };
    if (item.personal) return {blocked:false, message:"", exhausted:false, suspended:false, balance:null};
    var limit = typeof item.limit === "number" ? item.limit : null;
    var used = typeof item.used === "number" ? item.used : null;
    var remaining = typeof item.remaining === "number" ? item.remaining : null;
    var balance = quotaBalance(item);
    var serviceMsg = item.service_message ? String(item.service_message) : "";
    var suspended = !!serviceMsg;
    // 只有个人 used 达到 limit 才算「今日用完」
    var exhausted = (limit != null && used != null) ? (used >= limit)
      : (remaining != null && remaining <= 0);
    // 可调用：优先用 available，缺则用 remaining，再退回 balance
    var callable;
    if (typeof item.available === "number") callable = item.available > 0;
    else if (remaining != null) callable = remaining > 0;
    else if (balance != null) callable = balance > 0;
    else callable = true;
    var blocked = suspended || !callable;
    var label = feature === "chat" ? "问答" : (feature === "image" ? "生图" : "");
    var message = suspended ? serviceMsg
      : (exhausted ? "今日" + label + "额度已用完" : "");
    return { blocked: blocked, message: message, exhausted: exhausted, suspended: suspended, balance: balance };
  }

  function quotaLine(label, item) {
    if (item && item.personal) return label + " · 个人密钥";
    if (!item) return label + "暂不可用";
    var balance = quotaBalance(item);
    if (balance == null || typeof item.limit !== "number") return label + "暂不可用";
    var text = label + "今日剩余 " + balance + "/" + item.limit + " 次";
    if (item.service_message) text += "（" + item.service_message + "）";
    return text;
  }

  function buildAccount(container) {
    container.innerHTML = "";

    if (state.status === "loading") {
      container.appendChild(el("span", "nav-hint", "…"));
      return;
    }

    if (state.status === "authed" && state.user) {
      var details = document.createElement("details");
      details.className = "nav-menu";
      var summary = document.createElement("summary");
      summary.className = "nav-user";
      var accountName = state.user.nickname || state.user.username || "已登录";
      summary.textContent = Array.from(accountName)[0];
      summary.title = accountName;
      summary.setAttribute("aria-label", "账号与额度");
      details.appendChild(summary);

      var body = el("div", "nav-menu-body");
      body.appendChild(el("strong", "loom-name", accountName));

      if (state.logoutError) {
        body.appendChild(el("p", "logout-error", state.logoutError));
      }

      var quotaBox = el("div", "nav-quota");
      if (state.quota) {
        quotaBox.appendChild(el("p", "quota-line", quotaLine("问答", state.quota.chat)));
        quotaBox.appendChild(el("p", "quota-line", quotaLine("生图", state.quota.image)));
        quotaBox.appendChild(el("p", "quota-note", "免费额度按北京时间每日重置"));
      } else {
        quotaBox.appendChild(el("p", "quota-line quota-error",
          state.quotaError || "额度暂不可用。"));
        var retry = el("button", "link-btn", "重试");
        retry.type = "button";
        retry.addEventListener("click", function () {
          state.quotaError = "";
          render();
          loadQuota(state.seq);
        });
        quotaBox.appendChild(retry);
      }
      body.appendChild(quotaBox);

      var actions = el("div", "nav-menu-actions");
      var myWorks = document.createElement("a");
      myWorks.href = sitePage("my-works.html");
      myWorks.className = "nav-link";
      myWorks.textContent = "我的作品";
      var settings = el("button", "link-btn", "账号与 API Key");
      settings.type = "button";
      settings.addEventListener("click", function () {
        details.open = false;
        window.HLAccount.open();
      });
      actions.appendChild(settings);
      actions.appendChild(myWorks);
      var upload = document.createElement("a");
      upload.href = sitePage("upload.html");
      upload.className = "nav-link";
      upload.textContent = "上传作品";
      actions.appendChild(upload);

      var out = el("button", "link-btn", "退出登录");
      out.type = "button";
      out.disabled = state.logoutBusy;
      out.addEventListener("click", function () {
        if (out.disabled) return;
        out.disabled = true;
        out.textContent = "正在退出…";
        logout().then(function (okFlag) {
          if (!okFlag) {
            out.disabled = false;
            out.textContent = "退出登录";
          }
        });
      });
      actions.appendChild(out);
      body.appendChild(actions);
      details.appendChild(body);
      container.appendChild(details);
      return;
    }

    if (state.status === "unknown") {
      var retryWrap = el("span", "nav-actions");
      var retryBtn = el("button", "link-btn", "登录状态查询失败，重试");
      retryBtn.type = "button";
      retryBtn.addEventListener("click", function () {
        state.status = "loading";
        render();
        refresh();
      });
      retryWrap.appendChild(retryBtn);
      container.appendChild(retryWrap);
      return;
    }

    // 匿名：保留登录与注册入口（导航里的静态链接会被隐藏，避免重复）
    var wrap = el("span", "nav-actions");
    var login = document.createElement("a");
    login.href = loginUrl();
    login.className = "nav-link";
    login.textContent = "登录";
    var register = document.createElement("a");
    register.href = registerUrl();
    register.className = "nav-link";
    register.textContent = "注册";
    wrap.appendChild(login);
    wrap.appendChild(register);
    container.appendChild(wrap);
  }

  function render() {
    var openBefore = false;
    var oldMenu = document.querySelector(".nav-account details.nav-menu");
    if (oldMenu) openBefore = oldMenu.open;

    var slot = document.querySelector("[data-account]");
    if (slot) buildAccount(slot);

    // 重新渲染后保持菜单展开状态（退出失败时不能把提示折叠起来）
    var newMenu = document.querySelector(".nav-account details.nav-menu");
    if (newMenu && openBefore) newMenu.open = true;

    document.querySelectorAll(".nav-links > a").forEach(function (link) {
      var href = link.getAttribute("href") || "";
      if (/(^|\/)(login|register)\.html$/.test(href)) {
        link.hidden = true;
      }
    });

    document.documentElement.setAttribute("data-auth-state", state.status);
    renderGuard();
  }

  /* ---------- 受保护页面的登录引导 ---------- */

  /* 未登录时页面的主功能区会被 CSS 隐藏（见 image.css / chat.css / papercut.css），
     如果这里只放一张「请先登录」小卡片，页面会剩下大片空白。
     所以引导区要同时交代「登录后能做什么」——步骤全部照抄各页面自身的真实流程，
     不写标语，也不做营销式承诺。 */
  var GUIDE_STEPS = {
    chat: {
      title: "登录后使用 AI 非遗问答",
      steps: [
        "选择或输入要询问的非遗项目",
        "用自然语言提出问题",
        "回答会标明来源：站内资料、模型知识或不确定"
      ]
    },
    image: {
      title: "登录后使用 AI 非遗图片创作",
      steps: [
        "选择一项非遗作为参考，或自由创作",
        "填写创作描述、创作类型与视觉风格",
        "生成图片后可直接发布为作品"
      ]
    },
    upload: {
      title: "登录后上传作品",
      steps: [
        "选择图片，先保存为仅自己可见的临时文件",
        "确认无误后填写作品名称与简介",
        "发布为公开作品，或直接移除"
      ]
    },
    submission: {
      title: "登录后投稿非遗项目",
      steps: [
        "填写非遗项目的文字资料",
        "附上至少一条可考证来源",
        "提交后由管理员初审与复审两轮审核"
      ]
    }
  };

  function renderGuard() {
    var body = document.body;
    var need = body && body.getAttribute("data-require-login");
    if (!need) return;
    var host = document.querySelector("[data-auth-guard]");
    if (!host) return;

    if (state.status === "loading") {
      host.innerHTML = "";
      host.hidden = false;
      return;
    }
    if (state.status === "authed") {
      host.innerHTML = "";
      // S11.2：AI 问答/图片创作页保留右上角用户菜单额度详情与页面内简洁额度条，
      // 不再重复渲染大面积“今日额度”卡片，把首屏留给核心功能区域。
      // S12.1：上传页已是正式功能，也不再显示额度面板。
      if (need === "chat" || need === "image" || need === "upload" || need === "submission") {
        host.hidden = true;
        return;
      }
      host.hidden = false;
      renderQuotaPanel(host);
      return;
    }

    host.hidden = false;
    host.innerHTML = "";
    var guide = GUIDE_STEPS[need] || null;

    // 结构按「卡片」规范：<article> 为根，标题、内容区、行动区都是直接子元素，
    // 行动区用 <footer> 承载互相独立的原生链接。
    var panel = el("article", "auth-guide");
    panel.appendChild(el("h2", null, guide ? guide.title : "请先登录"));

    var content = el("div", "auth-guide-body");
    content.appendChild(el("p", "auth-guide-text",
      state.status === "unknown"
        ? "暂时无法确认登录状态，请稍后重试或重新登录。"
        : "该功能仅对登录用户开放。登录后会回到本页，今日额度可在右上角查看。"));
    if (guide) {
      var steps = el("ol", "auth-guide-steps");
      guide.steps.forEach(function (text) {
        steps.appendChild(el("li", null, text));
      });
      content.appendChild(steps);
    }
    content.appendChild(el("p", "auth-guide-note",
      need === "chat"
        ? "登录后即可提问，每次提问消耗 1 次问答额度。"
        : (need === "image"
          ? (new URLSearchParams(location.search).get("mode") === "papercut"
            ? "登录后可使用本地 AI 剪纸工坊，无需消耗云端 AI 额度。可选云端视觉识别按问答额度计费。"
            : "登录后即可创作，每次生成消耗 1 次图片创作额度，与问答额度独立。")
          : (need === "submission"
            ? "登录后即可提交非遗项目资料与可考证来源；投稿不消耗 AI 问答或图片创作额度。"
            : "登录后即可上传自己的图片；上传不消耗 AI 问答或图片创作额度，未发布的图片仅自己可见。"))));
    panel.appendChild(content);

    var actions = el("footer", "auth-guide-actions");
    var login = document.createElement("a");
    login.className = "btn btn-solid";
    login.href = loginUrl();
    login.textContent = "去登录";
    var register = document.createElement("a");
    register.className = "btn";
    register.href = registerUrl();
    register.textContent = "注册账号";
    var back = document.createElement("a");
    back.className = "btn btn-ghost";
    back.href = sitePage("heritage.html");
    back.textContent = "先看看非遗图录";
    actions.appendChild(login);
    actions.appendChild(register);
    actions.appendChild(back);
    panel.appendChild(actions);
    host.appendChild(panel);
  }

  function renderQuotaPanel(host) {
    var panel = el("section", "auth-guide quota-panel");
    panel.appendChild(el("h2", null, "今日额度"));
    var wrap = el("div", "quota-cards");
    [["chat", "AI 问答"], ["image", "AI 图片生成"]].forEach(function (pair) {
      var card = el("div", "quota-card");
      card.setAttribute("data-feature", pair[0]);
      card.appendChild(el("p", "quota-card-title", pair[1]));
      var item = state.quota ? state.quota[pair[0]] : null;
      if (item && item.personal) {
        card.appendChild(el("p", "quota-card-value", "个人 API Key"));
        card.appendChild(el("p", "quota-card-note", "由服务商计费，免费额度保留"));
      } else if (item) {
        var balance = quotaBalance(item);
        var limitText = typeof item.limit === "number" ? " / " + item.limit : "";
        card.appendChild(el("p", "quota-card-value",
          "今日剩余 " + (balance == null ? "—" : balance) + limitText + " 次"));
        if (typeof item.used === "number") {
          card.appendChild(el("p", "quota-card-note", "今日已用 " + item.used + " 次"));
        }
        if (item.service_message) {
          card.appendChild(el("p", "quota-card-note quota-error", item.service_message));
        }
      } else {
        card.appendChild(el("p", "quota-card-value quota-error",
          state.quotaError || "额度暂不可用"));
        var retry = el("button", "link-btn", "重试");
        retry.type = "button";
        retry.addEventListener("click", function () {
          state.quotaError = "";
          loadQuota(state.seq);
        });
        card.appendChild(retry);
      }
      wrap.appendChild(card);
    });
    panel.appendChild(wrap);
    panel.appendChild(el("p", "quota-note", "免费额度按北京时间每日重置。"));
    // 问答、图片创作、上传页已有真实功能，不再显示额外提示
    var page = document.body.getAttribute("data-require-login") || "";
    if (page !== "chat" && page !== "image" && page !== "upload" && page !== "submission") {
      panel.appendChild(el("p", "auth-guide-note", "作品发布功能即将开放，敬请期待。"));
    }
    host.appendChild(panel);
  }

  /* ---------- 今日额度上限（读取后端配置，避免前后端数字不一致） ---------- */

  function loadQuotaLimits() {
    return apiRequest("/ai/quota/limits").then(function (resp) {
      var data = payload(resp);
      if (!isOk(resp) || !data) return;
      document.querySelectorAll("[data-quota-limit]").forEach(function (item) {
        var key = item.getAttribute("data-quota-limit");
        if (key && typeof data[key] === "number") {
          item.textContent = String(data[key]);
        }
      });
    }).catch(function () {
      /* 读取失败时保留页面上的默认数字，不影响登录流程 */
    });
  }

  /* ---------- 移动端折叠导航 ---------- */

  function initMobileNav() {
    var navbar = document.querySelector(".navbar");
    if (!navbar) return;
    var toggle = navbar.querySelector(".nav-toggle");
    var links = navbar.querySelector(".nav-links");
    if (!toggle || !links) return;

    if (!links.id) links.id = "primaryNav";
    toggle.setAttribute("aria-controls", links.id);

    function isOpen() {
      return navbar.classList.contains("is-open");
    }

    function setOpen(open) {
      navbar.classList.toggle("is-open", open);
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
      toggle.setAttribute("aria-label", open ? "关闭导航菜单" : "打开导航菜单");
      toggle.textContent = open ? "关闭" : "菜单";
    }

    toggle.addEventListener("click", function (event) {
      event.stopPropagation();
      setOpen(!isOpen());
    });

    // 点击菜单外部区域关闭
    document.addEventListener("click", function (event) {
      if (isOpen() && !navbar.contains(event.target)) setOpen(false);
    });

    // 按 Esc 关闭并把焦点还给菜单按钮，便于键盘操作
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && isOpen()) {
        setOpen(false);
        toggle.focus();
      }
    });

    // 点击任一导航链接后自动收起
    links.addEventListener("click", function (event) {
      var link = event.target && event.target.closest ? event.target.closest("a") : null;
      if (link) setOpen(false);
    });

    // I-01：断点与 css/tokens.css 注释、HeritageRoutes.breakpoints 保持一致（md=1024）
    var md = (window.HeritageRoutes && window.HeritageRoutes.breakpoints.md) || 1024;
    var mq = window.matchMedia("(max-width: " + md + "px)");
    function onMediaChange() {
      if (!mq.matches) setOpen(false);
    }
    if (mq.addEventListener) mq.addEventListener("change", onMediaChange);
    else if (mq.addListener) mq.addListener(onMediaChange);
  }

  /* ---------- 生命周期 ---------- */

  function boot() {
    openChannel();
    initMobileNav();
    loadQuotaLimits();
    var nav = document.querySelector(".navbar .nav-links");
    if (nav && !nav.querySelector("[data-account]")) {
      var slot = document.createElement("div");
      slot.className = "nav-account";
      slot.setAttribute("data-account", "");
      nav.appendChild(slot);
    }
    render();
    refresh();

    // 从往返缓存返回 / 重新获得焦点 / 切回标签页：都重新确认一次
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) refresh();
    });
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") refresh();
    });
    window.addEventListener("focus", function () {
      if (Date.now() - state.lastChecked > 3000) refresh();
    });
    window.addEventListener("popstate", function () {
      refresh();
    });
  }

  window.HeritageAuth = {
    init: boot,
    refresh: refresh,
    logout: logout,
    broadcast: broadcast,
    safeNext: safeNext,
    loginUrl: loginUrl,
    registerUrl: registerUrl,
    sitePage: sitePage,
    homeUrl: homeUrl,
    getState: function () {
      return state;
    },
    onChange: function (fn) {
      if (typeof fn === "function") listeners.push(fn);
    },
    quotaGate: quotaGate,
    quotaBalance: quotaBalance,
    messages: MESSAGES,
  };
  document.addEventListener("creation-mode-changed", renderGuard);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
