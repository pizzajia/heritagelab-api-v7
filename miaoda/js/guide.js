/* ============================================================
   全站「非遗小向导」（G2 / G3 / G4）
   - 全站悬浮入口 + 本地快捷导航 + 本地关键词意图识别
   - 复用 js/chat-core.js 的请求、消息、来源与错误处理
   - 本地导航/使用帮助不调用 AI、不扣额度、不要求登录
   - 只有明确的非遗知识问题才请求 /api/chat，且沿用现有登录与额度限制
   - 不把私人对话写入浏览器本地存储；退出/切换账号立即清空并丢弃旧响应
   ============================================================ */
(function () {
  "use strict";

  if (window.HeritageGuide || document.querySelector("[data-guide-root]")) return;

  var Chat = window.HeritageChatCore;
  if (!Chat) return;

  // 可信站内路径（全部来自现有页面，不使用外站或未知路径）
  var PATHS = {
    heritage: "/pages/heritage.html",
    image: "/pages/image-create.html",
    papercut: "/pages/image-create.html?mode=papercut",
    works: "/pages/works.html",
    upload: "/pages/upload.html",
    myWorks: "/pages/my-works.html",
    login: "/pages/login.html",
    register: "/pages/register.html"
  };

  var SHORTCUTS = [
    { key: "heritage", label: "了解非遗", icon: "book" },
    { key: "image", label: "AI 创作", icon: "brush" },
    { key: "papercut", label: "体验剪纸", icon: "scissors" },
    { key: "works", label: "欣赏作品", icon: "frame" },
    { key: "upload", label: "上传作品", icon: "upload" },
    { key: "help", label: "使用帮助", icon: "help" }
  ];

  // 统一线条风格的内联 SVG 图标（不使用 emoji 或第三方素材）
  var ICONS = {
    book: ["M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5z",
      "M4 20.5A2.5 2.5 0 0 1 6.5 18H20v3H6.5A2.5 2.5 0 0 1 4 20.5z"],
    brush: ["M14.5 4.5l5 5L9 20H4v-5z", "M12 7l5 5"],
    scissors: ["M8 7.5L20 18", "M8 16.5L20 6"],
    frame: ["M4 5h16v14H4z", "M8 10.5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z",
      "M5 17l5-4 4 3 2-2 4 3"],
    upload: ["M12 16V5", "M7.5 9.5L12 5l4.5 4.5", "M4 19h16"],
    help: ["M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z",
      "M9.5 9.5a2.5 2.5 0 1 1 3.7 2.2c-.8.5-1.2 1-1.2 1.8",
      "M12 17h.01"]
  };

  // 静态骨架只含可信常量，不含任何用户输入或模型输出
  var TEMPLATE = [
    '<button type="button" class="guide-fab" data-guide-toggle aria-label="打开非遗小向导"',
    ' aria-expanded="false" aria-controls="guidePanel">',
    '  <svg class="guide-fab-icon" viewBox="0 0 48 48" aria-hidden="true" focusable="false">',
    '    <path class="guide-lantern-string" d="M24 3v5"/>',
    '    <rect class="guide-lantern-cap" x="17" y="7" width="14" height="4" rx="2"/>',
    '    <path class="guide-lantern-body" d="M24 11c-8 0-14 5-14 12s6 12 14 12 14-5 14-12-6-12-14-12z"/>',
    '    <path class="guide-lantern-glow" d="M24 14c-4 0-7 4-7 9s3 9 7 9 7-4 7-9-3-9-7-9z"/>',
    '    <path class="guide-lantern-cut" d="M24 16l3.2 5-3.2 5-3.2-5z"/>',
    '    <circle class="guide-lantern-cut" cx="16.5" cy="23" r="1.7"/>',
    '    <circle class="guide-lantern-cut" cx="31.5" cy="23" r="1.7"/>',
    '    <path class="guide-lantern-tassel" d="M24 35v9M20.5 39l3.5 4 3.5-4"/>',
    '  </svg>',
    '  <span class="guide-fab-text">非遗向导</span>',
    '</button>',
    '<section class="guide-panel" id="guidePanel" data-guide-panel role="dialog"',
    ' aria-modal="false" aria-labelledby="guideTitle" tabindex="-1" hidden>',
    '  <header class="guide-head">',
    '    <span class="guide-seal" aria-hidden="true">导</span>',
    '    <h2 class="guide-title" id="guideTitle">非遗小向导</h2>',
    '    <button type="button" class="guide-icon-btn" data-guide-close aria-label="关闭非遗小向导">×</button>',
    '  </header>',
    '  <div class="guide-body">',
    '    <div class="guide-menu" data-guide-menu>',
    '      <p class="guide-welcome">你好，我是你的非遗小向导！<br>今天想体验些什么呢？</p>',
    '      <div class="guide-shortcuts" data-guide-shortcuts role="group" aria-label="快捷入口"></div>',
    '    </div>',
    '    <div class="guide-chat" data-guide-chat hidden>',
    '      <div class="guide-log" data-guide-log role="log" aria-live="polite" aria-label="向导对话"></div>',
    '    </div>',
    '  </div>',
    '  <footer class="guide-foot">',
    '    <p class="guide-error" data-guide-error role="alert" hidden></p>',
    '    <form class="guide-form" data-guide-form novalidate>',
    '      <label class="sr-only" for="guideInput">输入你想了解的非遗问题</label>',
    '      <textarea id="guideInput" class="guide-input" data-guide-input rows="2" maxlength="1000"',
    '        placeholder="输入问题，例如：苏绣有哪些常见针法？"></textarea>',
    '      <div class="guide-form-row">',
    '        <button type="button" class="guide-action guide-back" data-guide-back hidden>返回快捷菜单</button>',
    '        <button type="submit" class="guide-action guide-send" data-guide-send>发送</button>',
    '      </div>',
    '    </form>',
    '  </footer>',
    '</section>'
  ].join("\n");

  var HELP_TEXT = "使用帮助：\n"
    + "本站提供非遗图录、AI 创作、AI 剪纸工坊、作品广场、上传作品和 AI 问答等功能。\n"
    + "1. 点击快捷入口可快速找到对应功能。\n"
    + "2. 在下方输入框输入非遗知识问题，回答会标明来源。\n"
    + "3. AI 问答需登录，每次提问消耗 1 次问答额度；本地导航与使用帮助不消耗额度。\n"
    + "4. 按 Esc 可关闭向导，收起后再次打开会保留本次对话。";

  // 本地导航/快捷入口文案与按钮（不调用 AI）
  var LOCAL_REPLIES = {
    heritage: {
      text: "非遗图录收录了传统技艺、传统美术、传统戏剧与民俗等项目，可按关键词和分类查找。",
      actions: [{ label: "前往非遗图录", href: PATHS.heritage }]
    },
    image: {
      text: "在 AI 非遗创作工坊里，可以选择非遗项目、填写创作描述并生成图片。",
      actions: [{ label: "开始 AI 创作", href: PATHS.image }]
    },
    papercut: {
      text: "你可以使用本站的 AI 剪纸工坊。上传图片，选择剪纸风格，生成并下载自己的剪纸作品。",
      actions: [{ label: "立即体验剪纸", href: PATHS.papercut }]
    },
    works: {
      text: "在作品广场可以浏览所有公开作品，并按关键词与来源筛选。",
      actions: [{ label: "前往作品广场", href: PATHS.works }]
    },
    upload: {
      text: "登录后可在上传页选择图片并发布为公开作品。图片支持 JPG、PNG、WebP 格式，单张不超过 5MB；作品标题必填（50 字以内），创作简介选填（300 字以内）。",
      actions: [{ label: "去上传作品", href: PATHS.upload }]
    },
    myWorks: {
      text: "登录后可以在「我的作品」查看和管理自己发布的作品。",
      actions: [{ label: "查看我的作品", href: PATHS.myWorks }]
    },
    login: {
      text: "点击下方按钮前往登录页；登录后即可使用 AI 问答和图片创作，并查看今日额度。",
      actions: [{ label: "去登录", href: PATHS.login }]
    },
    register: {
      text: "点击下方按钮前往注册页，注册后会自动登录。",
      actions: [{ label: "去注册", href: PATHS.register }]
    },
    help: {
      text: HELP_TEXT,
      actions: []
    }
  };

  var state = {
    mounted: false,
    open: false,
    view: "menu",       // menu | chat
    pending: false,
    seq: 0,             // 每次清空对话/换账号都 +1，用于丢弃迟到响应
    sessionId: "",
    composing: false,
    lastFocus: null,
    lastUser: "",
    hadAuth: false
  };

  var refs = {};

  function node(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = String(text);
    return el;
  }

  function iconSvg(name) {
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.6");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    (ICONS[name] || ICONS.help).forEach(function (d) {
      var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", d);
      svg.appendChild(path);
    });
    return svg;
  }

  /* ---------- 站内路径安全校验 ---------- */

  function isSafeHref(href) {
    if (typeof href !== "string") return false;
    if (href.indexOf("//") >= 0 || href.indexOf("\\") >= 0) return false;
    return /^\/(pages\/[a-z0-9-]+\.html(\?[^#]*)?|index\.html)$/.test(href);
  }

  function heritageSearchHref(term) {
    return PATHS.heritage + "?q=" + encodeURIComponent(term);
  }

  function currentTarget() {
    var path = location.pathname.replace(/^\/+/, "");
    if (!path) path = "index.html";
    return "/" + path + location.search;
  }

  function currentHeritageId() {
    if (!/\/pages\/heritage\.html$/.test(location.pathname)) return null;
    var raw = new URLSearchParams(location.search).get("id");
    if (!raw || !/^[1-9]\d{0,9}$/.test(raw)) return null;
    var id = Number(raw);
    return Number.isSafeInteger(id) ? id : null;
  }

  /* ---------- 本地意图识别（G3） ---------- */

  // 知识问答特征：只保留明确的“知识问题”信号；“请问/文化/知识”等宽泛词不能单独触发 AI
  var KNOWLEDGE_RE = /(历史|起源|由来|发展|演变|特点|特色|区别|差异|不同|寓意|象征|含义|文化内涵|文化价值|文化意义|工艺|技法|技艺|针法|纹样|纹饰|图案|色彩|颜色|流派|代表作品|传承|为什么|是什么|什么是|什么叫|概念|定义|解释|指的是|有哪些|有什么|怎么制作|如何制作|制作过程|制作方法|如何形成|怎么形成|介绍一下|介绍.{0,12}的|讲讲|说说|科普|典故|传说|民间故事|哪一年|哪个朝代)/;

  // 句首礼貌用语先剥离，避免“请问怎么登录/请问如何使用”被宽泛词误判
  var POLITE_PREFIX_RE = /^(请问|麻烦问一下|想问一下|想问下|请教一下|请告诉我)[，,：:\s]*/;

  var HELP_RE = /((怎么|如何|怎样)?(使用|用)(这个|本|本站)?网站|使用帮助|操作说明|使用说明|新手帮助|怎么玩|如何上手|使用指南|网站怎么用)/;
  // 网站/平台功能咨询属于操作类问题，优先本地回答
  var SITE_HELP_RE = /(((这个|本|该)?(网站|站点|平台)|本站).{0,10}(功能|能做什么|能干什么|可以做什么|可以干什么|有什么用|有哪些|有什么|怎么用|使用)|(功能|能做什么|能干什么|可以做什么|可以干什么).{0,8}(网站|站点|平台|本站))/;
  var LOGIN_RE = /((怎么|如何|怎样|在哪(里|儿)?|哪里).{0,6}(登录|登陆)|登录入口|我要登录|想登录)/;
  var REGISTER_RE = /((怎么|如何|怎样|在哪(里|儿)?|哪里).{0,6}注册|注册入口|我要注册|想注册|注册账号)/;
  // 只有“做/体验/进入/打开/去/用”等动作才进入剪纸工坊；“了解剪纸”走图录检索
  var PAPERCUT_RE = /((做|体验|玩|进入|打开|去|用|使用).{0,4}剪纸|剪纸工坊|^剪纸$)/;
  var IMAGE_RE = /((想|要|去|怎么|如何|怎样|在哪(里|儿)?|哪里).{0,6}(画画|画图|生成图片|生成一张|做图|创作图片|AI ?创作|AI ?图片|图片创作)|^我想画画$|^我要生成图片$|^想画画$|^画画$)/;
  var UPLOAD_RE = /((怎么|如何|怎样|在哪(里|儿)?|哪里|我要|我想|想|要).{0,6}上传(作品|图片)?|上传作品|上传页面)/;
  // 上传要求/格式/限制等操作咨询属于本地回答，不因“有什么”进入知识问答
  var UPLOAD_OPS_RE = /(上传.{0,14}(要求|规则|规范|条件|限制|格式|尺寸|大小|注意|怎么|如何|在哪|支持|允许|需要|可以|能)|(图片|作品).{0,6}上传.{0,10}(要求|规则|规范|条件|限制|格式|尺寸|大小|注意))/;
  var MYWORKS_RE = /((我的|自己的).{0,4}作品|我的作品)/;
  var WORKS_RE = /((别人的|他人|大家|公开|其他).{0,4}作品|作品广场|欣赏作品|(看|浏览|欣赏).{0,6}作品)/;
  // 只保留带浏览/查看动作的非遗导航；裸“非遗文化”不再拦截“什么是非遗文化”这类概念问题
  var HERITAGE_RE = /((了解|看看|浏览|逛逛|查看|看|查找|找|搜索|搜).{0,4}非遗|非遗图录|在哪里了解非遗|^非遗$)/;
  var LOOKUP_RE = /^(?:我)?(?:想|要)?(?:了解|查看|查一下|查查|找一下|找|搜索|搜一下|搜)(?:一下)?(.+)$/;

  function classifyIntent(raw) {
    var text = String(raw || "").trim().replace(/\s+/g, " ");
    if (!text) return { type: "fallback" };
    var body = text.replace(POLITE_PREFIX_RE, "").trim() || text;

    // 1) 明确的本地导航/帮助/操作咨询优先：避免“请问/文化/功能/要求”等被误判为知识问答
    if (HELP_RE.test(body) || SITE_HELP_RE.test(body)) return { type: "local", key: "help" };
    if (LOGIN_RE.test(body)) return { type: "local", key: "login" };
    if (REGISTER_RE.test(body)) return { type: "local", key: "register" };
    if (PAPERCUT_RE.test(body)) return { type: "local", key: "papercut" };
    if (IMAGE_RE.test(body)) return { type: "local", key: "image" };
    if (UPLOAD_RE.test(body) || UPLOAD_OPS_RE.test(body)) return { type: "local", key: "upload" };
    if (MYWORKS_RE.test(body)) return { type: "local", key: "myWorks" };
    if (WORKS_RE.test(body)) return { type: "local", key: "works" };
    if (HERITAGE_RE.test(body)) return { type: "local", key: "heritage" };

    // 2) 明确的知识问题/概念解释进入 AI 问答（如“剪纸有什么历史”“什么是非遗文化”）
    if (KNOWLEDGE_RE.test(body)) return { type: "knowledge" };

    // 3) “我想了解苏绣/我想了解剪纸”这类站内查找：只做本地图录检索，不调用 AI
    var match = LOOKUP_RE.exec(body);
    if (match) {
      var term = String(match[1] || "").trim()
        .replace(/(的资料|资料|的信息|信息|相关内容|内容)$/g, "").trim();
      if (term && term !== "非遗" && term !== "非遗图录") return { type: "lookup", term: term };
      if (term) return { type: "local", key: "heritage" };
    }

    // 4) 未明确识别：只给本地提示，不请求 AI
    return { type: "fallback" };
  }

  /* ---------- 面板与视图 ---------- */

  function showGuideError(message) {
    if (!refs.error) return;
    refs.error.textContent = message || "";
    refs.error.hidden = !message;
  }

  function clearGuideError() {
    showGuideError("");
  }

  function showMenuView() {
    state.view = "menu";
    if (refs.menu) refs.menu.hidden = false;
    if (refs.chat) refs.chat.hidden = true;
    if (refs.back) refs.back.hidden = true;
  }

  function showChatView() {
    state.view = "chat";
    if (refs.menu) refs.menu.hidden = true;
    if (refs.chat) refs.chat.hidden = false;
    if (refs.back) refs.back.hidden = false;
    if (refs.log) refs.log.scrollTop = refs.log.scrollHeight;
  }

  function focusFirstShortcut() {
    var first = refs.shortcuts ? refs.shortcuts.querySelector(".guide-shortcut") : null;
    if (first) first.focus();
  }

  function updateKeyboardOffset() {
    if (!refs.root) return;
    var offset = 0;
    if (window.visualViewport) {
      offset = Math.max(0, Math.round(window.innerHeight - window.visualViewport.height - window.visualViewport.offsetTop));
    }
    refs.root.style.setProperty("--guide-keyboard-offset", offset + "px");
  }

  function open() {
    if (!state.mounted || state.open) return;
    state.lastFocus = document.activeElement;
    state.open = true;
    refs.panel.hidden = false;
    refs.root.classList.add("is-open");
    refs.toggle.hidden = true;
    refs.toggle.setAttribute("aria-expanded", "true");
    updateKeyboardOffset();
    try { refs.panel.focus({ preventScroll: true }); } catch (err) { refs.panel.focus(); }
  }

  function close() {
    if (!state.mounted || !state.open) return;
    state.open = false;
    refs.panel.hidden = true;
    refs.root.classList.remove("is-open");
    refs.toggle.hidden = false;
    refs.toggle.setAttribute("aria-expanded", "false");
    var target = state.lastFocus && state.lastFocus !== document.body
      && document.contains(state.lastFocus) && typeof state.lastFocus.focus === "function"
      ? state.lastFocus : refs.toggle;
    try { target.focus({ preventScroll: true }); } catch (err) { target.focus(); }
  }

  function setPending(flag) {
    state.pending = flag;
    if (!refs.send) return;
    refs.send.disabled = flag;
    refs.send.textContent = flag ? "回答中…" : "发送";
  }

  function clearConversation() {
    state.sessionId = "";
    state.seq += 1;
    setPending(false);
    if (refs.log) refs.log.textContent = "";
    if (refs.input) refs.input.value = "";
    clearGuideError();
    showMenuView();
  }

  /* ---------- 消息与动作 ---------- */

  function addActions(wrap, actions) {
    if (!wrap || !actions || !actions.length) return;
    var box = node("div", "msg-actions");
    actions.forEach(function (action) {
      var el;
      if (action.href) {
        if (!isSafeHref(action.href)) return;
        el = node("a", "guide-action" + (action.ghost ? " guide-action--ghost" : ""), action.label);
        el.href = action.href;
      } else {
        el = node("button", "guide-action" + (action.ghost ? " guide-action--ghost" : ""), action.label);
        el.type = "button";
        el.addEventListener("click", function () {
          if (typeof action.onClick === "function") action.onClick();
        });
      }
      box.appendChild(el);
    });
    if (box.childNodes.length) wrap.appendChild(box);
  }

  function appendGuideMessage(text, actions, isError) {
    showChatView();
    var wrap = Chat.appendMessage(refs.log, "assistant", text, { assistantLabel: "向导" });
    if (isError) {
      wrap.classList.add("msg-notice");
      wrap.setAttribute("role", "alert");
    }
    addActions(wrap, actions);
    refs.log.scrollTop = refs.log.scrollHeight;
    return wrap;
  }

  function loginActions() {
    var loginHref = window.HeritageAuth
      ? window.HeritageAuth.loginUrl(currentTarget()) : PATHS.login;
    var registerHref = window.HeritageAuth
      ? window.HeritageAuth.registerUrl(currentTarget()) : PATHS.register;
    return [
      { label: "去登录", href: loginHref },
      { label: "注册账号", href: registerHref, ghost: true }
    ];
  }

  function retryAction(body) {
    return {
      label: "重新发送（不会重复扣额度）",
      ghost: true,
      onClick: function () {
        if (state.pending) return;
        clearGuideError();
        submitAI(body);
      }
    };
  }

  function handleLocalIntent(intent, userText) {
    showChatView();
    if (userText != null) {
      Chat.appendMessage(refs.log, "user", userText, { assistantLabel: "向导" });
    }
    var reply;
    if (intent.type === "lookup") {
      var term = intent.term;
      reply = {
        text: "可以先在非遗图录中查找" + term + "，也可以继续向我提问。",
        actions: [
          { label: "查看" + term + "资料", href: heritageSearchHref(term) },
          {
            label: "继续提问",
            ghost: true,
            onClick: function () {
              if (!refs.input.value.trim()) {
                refs.input.value = "请介绍" + term + "的历史、工艺特点与文化价值。";
              }
              refs.input.focus();
            }
          }
        ]
      };
    } else if (intent.type === "fallback") {
      reply = {
        text: "我可以帮你快速找到站内功能，也可以回答非遗知识问题。试试下面的快捷入口，或输入一个非遗知识问题（例如：苏绣有哪些常见针法？）。",
        actions: [{
          label: "查看快捷菜单",
          ghost: true,
          onClick: function () {
            showMenuView();
            focusFirstShortcut();
          }
        }]
      };
    } else {
      reply = LOCAL_REPLIES[intent.key] || LOCAL_REPLIES.help;
    }
    var wrap = appendGuideMessage(reply.text, reply.actions, false);
    var firstAction = wrap.querySelector(".guide-action");
    if (firstAction) {
      try { firstAction.focus({ preventScroll: true }); } catch (err) { firstAction.focus(); }
    } else {
      refs.input.focus();
    }
  }

  function handleShortcut(key) {
    if (state.pending) return;
    clearGuideError();
    showChatView();
    var reply = LOCAL_REPLIES[key] || LOCAL_REPLIES.help;
    var wrap = appendGuideMessage(reply.text, reply.actions, false);
    var firstAction = wrap.querySelector(".guide-action");
    if (firstAction) {
      try { firstAction.focus({ preventScroll: true }); } catch (err) { firstAction.focus(); }
    } else {
      refs.input.focus();
    }
  }

  /* ---------- 原有 AI 问答接入（G4） ---------- */

  function handleFailure(resp, body) {
    var actions = [];
    if (Chat.isAuthFailure(resp)) {
      if (window.HeritageAuth) window.HeritageAuth.refresh();
      actions = loginActions();
    } else if (Chat.isNetworkFailure(resp)) {
      actions = [retryAction(body)];
    }
    appendGuideMessage(Chat.failureMessage(resp), actions, true);
  }

  function submitAI(body) {
    if (state.pending) return;
    setPending(true);
    var pendingNode = Chat.appendPending(refs.log, { assistantLabel: "向导" });
    var seq = ++state.seq;
    Chat.requestChat(body).then(function (resp) {
      if (seq !== state.seq) return;          // 已退出/换账号：丢弃迟到响应
      setPending(false);
      if (pendingNode && pendingNode.parentNode) pendingNode.remove();
      if (!Chat.isOk(resp)) {
        handleFailure(resp, body);
        return;
      }
      var data = Chat.payload(resp) || {};
      state.sessionId = data.session_id || state.sessionId;
      var replyNode = Chat.appendMessage(refs.log, "assistant", data.reply || "", { assistantLabel: "向导" });
      Chat.fillMeta(replyNode, data);
      refs.log.scrollTop = refs.log.scrollHeight;
      if (data.persisted === false) {
        appendGuideMessage("回答已生成，但本次对话记录保存失败；额度已按规则结算。", [], true);
      }
      if (window.HeritageAuth) window.HeritageAuth.refresh();
    }).catch(function () {
      if (seq !== state.seq) return;
      setPending(false);
      if (pendingNode && pendingNode.parentNode) pendingNode.remove();
      appendGuideMessage("网络异常或请求超时，请检查网络后重试。", [retryAction(body)], true);
    });
  }

  function send() {
    if (state.pending) return;
    clearGuideError();
    var text = refs.input.value.trim();
    if (!text) {
      showGuideError("请先输入问题再发送。");
      refs.input.focus();
      return;
    }
    if (text.length > Chat.MAX_LEN) {
      showGuideError("问题过长，请控制在 1000 字以内。");
      return;
    }

    var intent = classifyIntent(text);
    if (intent.type !== "knowledge") {
      // 本地导航、使用帮助与未识别内容都不请求 AI、不扣额度、不要求登录
      refs.input.value = "";
      handleLocalIntent(intent, text);
      return;
    }

    var authState = window.HeritageAuth ? window.HeritageAuth.getState() : null;
    var authed = authState && authState.status === "authed" && authState.user;
    if (!authed) {
      // 访客明确发送知识问题时显示友好登录提示，不请求 AI
      refs.input.value = "";
      showChatView();
      Chat.appendMessage(refs.log, "user", text, { assistantLabel: "向导" });
      if (location.pathname.startsWith("/admin/")) {
        appendGuideMessage("知识问答使用前台账号，请到前台问答页提问。", [
          { label: "前往非遗问答", href: "/pages/chat.html" }
        ], false);
        return;
      }
      var promptText = authState && authState.status === "unknown"
        ? "暂时无法确认登录状态。请先登录后再向我提问非遗知识，每次提问消耗 1 次问答额度。"
        : "登录后即可向我提问非遗知识，每次提问消耗 1 次问答额度。登录后会自动回到当前页面。";
      appendGuideMessage(promptText, loginActions(), false);
      return;
    }

    var body = {
      message: text,
      session_id: state.sessionId || "",
      request_id: Chat.newRequestId()
    };
    var heritageId = currentHeritageId();
    if (heritageId != null) body.heritage_id = heritageId;
    refs.input.value = "";
    showChatView();
    Chat.appendMessage(refs.log, "user", text, { assistantLabel: "向导" });
    submitAI(body);
  }

  /* ---------- 渲染与事件绑定 ---------- */

  function setContext(welcome, actions, placeholder) {
    if (!state.mounted) return;
    refs.menu.querySelector(".guide-welcome").textContent = welcome;
    refs.input.placeholder = placeholder || "输入你想了解的非遗问题";
    refs.shortcuts.replaceChildren();
    actions.forEach(function (action) {
      var button = node("button", "guide-shortcut");
      button.type = "button";
      button.dataset.guideContext = action.label;
      button.appendChild(iconSvg(action.icon || "book"));
      button.appendChild(node("span", null, action.label));
      button.addEventListener("click", function () {
        close();
        action.run();
      });
      refs.shortcuts.appendChild(button);
    });
    renderShortcuts();
    refs.menu.scrollTop = 0;
  }

  function renderShortcuts() {
    if (!refs.shortcuts) return;
    SHORTCUTS.forEach(function (item) {
      var button = node("button", "guide-shortcut");
      button.type = "button";
      button.setAttribute("data-shortcut", item.key);
      button.appendChild(iconSvg(item.icon));
      button.appendChild(node("span", null, item.label));
      button.addEventListener("click", function () { handleShortcut(item.key); });
      refs.shortcuts.appendChild(button);
    });
  }

  function bind() {
    refs.toggle.addEventListener("click", open);
    refs.closeBtn.addEventListener("click", close);

    refs.back.addEventListener("click", function () {
      showMenuView();
      focusFirstShortcut();
    });

    refs.form.addEventListener("submit", function (event) {
      event.preventDefault();
      send();
    });

    refs.input.addEventListener("compositionstart", function () { state.composing = true; });
    refs.input.addEventListener("compositionend", function () { state.composing = false; });
    refs.input.addEventListener("input", function () {
      if (refs.error && !refs.error.hidden) clearGuideError();
    });
    refs.input.addEventListener("keydown", function (event) {
      if (event.key !== "Enter") return;
      if (event.isComposing || state.composing || event.keyCode === 229) return; // 中文输入法选字时不发送
      if (event.shiftKey) return;                                               // Shift + 回车换行
      event.preventDefault();
      send();
    });

    document.addEventListener("keydown", function (event) {
      if (!state.open || event.key !== "Escape") return;
      event.preventDefault();
      close();
    });

    window.addEventListener("resize", updateKeyboardOffset);
    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", updateKeyboardOffset);
      window.visualViewport.addEventListener("scroll", updateKeyboardOffset);
    }

    if (window.HeritageAuth) {
      window.HeritageAuth.onChange(function (authState) {
        var authed = authState && authState.status === "authed" && authState.user;
        var nowUser = authed ? String(authState.user.user_id || "") : "";
        var wasAuthed = state.hadAuth;
        state.hadAuth = !!authed;
        // 登录、退出或切换账号：清空当前对话并作废未完成请求，避免私人内容残留
        if (wasAuthed !== !!authed || nowUser !== state.lastUser) {
          clearConversation();
        }
        state.lastUser = nowUser;
      });
    }
  }

  function mount() {
    if (state.mounted) return;
    if (document.querySelector("[data-guide-root]")) return;
    if (!document.body) return;

    var root = document.createElement("div");
    root.className = "guide-root";
    root.setAttribute("data-guide-root", "");
    root.innerHTML = TEMPLATE;
    document.body.appendChild(root);

    refs = {
      root: root,
      toggle: root.querySelector("[data-guide-toggle]"),
      panel: root.querySelector("[data-guide-panel]"),
      closeBtn: root.querySelector("[data-guide-close]"),
      menu: root.querySelector("[data-guide-menu]"),
      chat: root.querySelector("[data-guide-chat]"),
      log: root.querySelector("[data-guide-log]"),
      form: root.querySelector("[data-guide-form]"),
      input: root.querySelector("[data-guide-input]"),
      send: root.querySelector("[data-guide-send]"),
      back: root.querySelector("[data-guide-back]"),
      shortcuts: root.querySelector("[data-guide-shortcuts]"),
      error: root.querySelector("[data-guide-error]")
    };

    renderShortcuts();
    bind();
    state.mounted = true;
  }

  window.HeritageGuide = {
    setContext: setContext,
    openMenu: function () { showMenuView(); open(); focusFirstShortcut(); },
    open: open,
    close: close,
    classifyIntent: classifyIntent,
    isSafeHref: isSafeHref
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount);
  } else {
    mount();
  }
})();
