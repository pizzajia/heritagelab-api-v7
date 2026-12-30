/* ============================================================
   S10 AI 非遗问答前端
   - 复用 apiRequest（前缀已含 /api）与 HeritageAuth（登录态/额度）
   - 共享请求、消息、来源与错误文案复用 js/chat-core.js（G1）
   - 消息全部用 textContent 渲染，避免把模型输出当 HTML
   - 退出登录/切换账号时立即清空对话，并丢弃旧请求的迟到响应
   ============================================================ */
(function () {
  "use strict";

  var Chat = window.HeritageChatCore;
  var MAX_LEN = Chat.MAX_LEN;
  var MAX_ERROR_LEN = Chat.MAX_ERROR_LEN;

  var state = {
    sessionId: "",
    pending: false,
    seq: 0,           // 每次重置/退出/换账号都 +1，旧响应据此丢弃
    bound: false,
    project: null,    // 由非遗详情进入时加载的站内项目
    heritageId: null, // 随每次提问发送给后端的项目编号（切换项目后同步更新）
    draftApplied: false,
  };

  function $(selector) {
    return document.querySelector(selector);
  }

  function node(tag, className, value) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (value != null) el.textContent = String(value);
    return el;
  }

  function newRequestId() {
    if (Chat && Chat.newRequestId) return Chat.newRequestId();
    if (window.crypto && typeof crypto.randomUUID === "function") return crypto.randomUUID();
    return "req-" + Date.now() + "-" + Math.random().toString(16).slice(2, 10);
  }

  function isOk(resp) {
    return Chat.isOk(resp);
  }

  function payload(resp) {
    return Chat.payload(resp);
  }

  // A-05：统一走 HeritageStates.inlineError
  function showError(message) {
    window.HeritageStates.inlineError($("[data-chat-error]"), message, { maxLength: MAX_ERROR_LEN });
  }

  function resetLog(showEmpty) {
    var log = $("[data-chat-log]");
    if (!log) return;
    log.innerHTML = "";
    if (showEmpty) {
      log.appendChild(node("p", "chat-empty",
        "可以问非遗的历史、工艺与纹样，也可以问如何改编成文创。回答会标注来源。"));
    }
  }

  function appendMessage(role, text) {
    return Chat.appendMessage($("[data-chat-log]"), role, text);
  }

  function appendPending() {
    return Chat.appendPending($("[data-chat-log]"));
  }

  function updateQuotaLine(data) {
    var line = $("[data-chat-quota]");
    if (line && window.HeritageAuth?.getState().quota?.chat?.personal) {
      line.hidden = false;
      line.textContent = "个人 DeepSeek 密钥 · 由服务商计费";
      return;
    }
    // 同步发送按钮可用态：全站暂停或今日额度用完时禁用（pending 时由 setPending 管理）
    var sendBtn = $("[data-chat-send]");
    if (sendBtn && !state.pending) {
      var gate = (window.HeritageAuth && HeritageAuth.quotaGate) ? HeritageAuth.quotaGate("chat") : null;
      sendBtn.disabled = !!(gate && gate.blocked);
    }
    if (!line) return;
    if (data && data.quota) {
      line.hidden = false;
      line.textContent = "今日剩余问答 " + data.quota.remaining_chat + " 次 · 生图 "
        + data.quota.remaining_image + " 次";
      return;
    }
    var authState = window.HeritageAuth ? HeritageAuth.getState() : null;
    var quota = authState ? authState.quota : null;
    if (quota && quota.chat && quota.image) {
      line.hidden = false;
      var gChat = (window.HeritageAuth && HeritageAuth.quotaGate) ? HeritageAuth.quotaGate("chat") : null;
      var gImg = (window.HeritageAuth && HeritageAuth.quotaGate) ? HeritageAuth.quotaGate("image") : null;
      var chatBal = gChat && gChat.balance != null ? gChat.balance : quota.chat.remaining;
      var imgBal = gImg && gImg.balance != null ? gImg.balance : quota.image.remaining;
      var text = "今日剩余问答 " + chatBal + " 次 · 生图 " + imgBal + " 次";
      var svc = (gChat && gChat.suspended && gChat.message) ? gChat.message
        : (gImg && gImg.suspended && gImg.message ? gImg.message : "");
      if (svc) text += " · " + svc;
      line.textContent = text;
    } else if (authState && authState.status === "anonymous") {
      // 未登录时整行隐藏：登录引导卡里已经说明额度位置，这里再写一遍是重复文案。
      line.hidden = true;
      line.textContent = "";
    } else if (authState && authState.quotaError) {
      line.hidden = false;
      line.textContent = "额度暂不可用：" + authState.quotaError;
    } else {
      line.hidden = false;
      line.textContent = "额度加载中…";
    }
  }

  function updateCount() {
    var input = $("[data-chat-input]");
    var count = $("[data-chat-count]");
    if (!input || !count) return;
    count.textContent = input.value.length + "/" + MAX_LEN;
  }

  function setPending(flag) {
    state.pending = flag;
    var send = $("[data-chat-send]");
    if (send) {
      send.disabled = flag;
      send.textContent = flag ? "回答中…" : "发送";
    }
  }

  /* ---------- 非遗详情进入时的项目上下文（S11.1） ---------- */

  function requestedHeritageId() {
    var raw = new URLSearchParams(location.search).get("heritage_id");
    if (!raw || !/^[1-9]\d{0,9}$/.test(raw)) return null;
    var id = Number(raw);
    return Number.isSafeInteger(id) ? id : null;
  }

  function projectDraft(item) {
    return "请为我介绍" + item.name + "的历史沿革、工艺特点与传统文化价值。";
  }

  function fillDraft() {
    var input = $("[data-chat-input]");
    if (!input || !state.project) return;
    if (!input.value.trim()) {
      input.value = projectDraft(state.project);
      updateCount();
    }
  }

  function setContextNotice(text) {
    var box = $("[data-chat-context-notice]");
    if (!box) return;
    box.textContent = text || "";
    box.hidden = !text;
  }

  function renderProjectContext(item) {
    state.project = item;
    if (item && Number.isSafeInteger(Number(item.id)) && Number(item.id) > 0) {
      state.heritageId = Number(item.id);
    }
    var box = $("[data-chat-context]");
    if (!box) return;
    box.hidden = false;
    $("[data-chat-context-name]").textContent = item.name || "";
    var meta = [item.category, item.level, item.region].filter(function (value) {
      return value && String(value).trim();
    }).join(" · ");
    var metaNode = $("[data-chat-context-meta]");
    metaNode.textContent = meta;
    metaNode.hidden = !meta;
    var descNode = $("[data-chat-context-desc]");
    descNode.textContent = item.description || "";
    descNode.hidden = !item.description;

    var questions = [
      item.name + "有哪些具有代表性的技艺或艺术特点？",
      item.name + "的传统纹样与色彩有什么特色？",
      item.name + "可以如何应用到现代文创设计中？",
      item.name + "的历史沿革是怎样的？",
    ];
    var host = $("[data-chat-context-questions]");
    host.innerHTML = "";
    var input = $("[data-chat-input]");
    questions.forEach(function (text) {
      var button = node("button", "chip", text);
      button.type = "button";
      button.addEventListener("click", function () {
        if (!input) return;
        input.value = text;
        updateCount();
        input.focus();       // 只填入，等待用户确认发送
      });
      host.appendChild(button);
    });
  }

  function loadProjectContext() {
    var id = requestedHeritageId();
    if (!id) return;
    return apiRequest("/heritage/" + encodeURIComponent(id)).then(function (resp) {
      if (!isOk(resp)) {
        setContextNotice("未找到指定的非遗项目，可继续自由提问，或返回非遗图录重新选择。");
        return;
      }
      var item = payload(resp);
      if (!item || !item.name) return;
      setContextNotice("");
      renderProjectContext(item);
      fillDraft();               // 只填草稿，不发送、不消耗额度
    }).catch(function () {
      setContextNotice("暂时无法加载所选非遗项目，可继续自由提问。");
    });
  }

  /* 后端判断用户已明确切换到另一个非遗项目：同步页面上的项目上下文 */
  function syncProjectContext(info) {
    if (!info || info.id == null) return;
    var newId = Number(info.id);
    if (!Number.isSafeInteger(newId) || newId <= 0) return;
    if (state.project && Number(state.project.id) === newId) return;
    state.heritageId = newId;
    apiRequest("/heritage/" + encodeURIComponent(newId)).then(function (resp) {
      if (!isOk(resp)) return;
      var item = payload(resp);
      if (!item || !item.name) return;
      renderProjectContext(item);
      state.draftApplied = true;    // 切换项目后不再自动覆盖输入框
      try {
        var url = new URL(location.href);
        url.searchParams.set("heritage_id", String(newId));
        history.replaceState(null, "", url.pathname + url.search + url.hash);
      } catch (e) { /* 地址栏同步失败不影响问答 */ }
      setContextNotice("已切换到「" + item.name + "」，后续提问将默认围绕该项目展开。");
    }).catch(function () {});
  }

  function resetConversation() {
    state.sessionId = "";
    state.seq += 1;
    resetLog(true);
    showError("");
    setPending(false);
    var input = $("[data-chat-input]");
    if (input) input.value = "";
    updateCount();
  }

  function handleFailure(resp, body) {
    var special = (window.Http && Http.aiErrorText)
      ? Http.aiErrorText(resp, body && body.request_id) : null;
    showError(special || Chat.failureMessage(resp));
    if (Chat.isAuthFailure(resp)) {
      if (window.HeritageAuth) HeritageAuth.refresh();
    }
  }

  function offerRetry(body) {
    var box = $("[data-chat-error]");
    if (!box) return;
    var button = node("button", "link-btn", "重新发送（不会重复扣额度）");
    button.type = "button";
    button.setAttribute("data-chat-retry", "");
    button.addEventListener("click", function () {
      showError("");
      submit(body);              // 沿用同一个 request_id：后端只会处理一次
    });
    box.appendChild(document.createTextNode(" "));
    box.appendChild(button);
  }

  function send() {
    if (state.pending) return;
    var input = $("[data-chat-input]");
    if (!input) return;
    var text = input.value.trim();
    if (!text) {
      showError("请先输入问题再发送。");
      input.focus();
      return;
    }
    if (text.length > MAX_LEN) {
      showError("问题过长，请控制在 1000 字以内。");
      return;
    }
    // 全站暂停/预算或今日额度用完：阻止发送，避免误报或空耗
    if (window.HeritageAuth && HeritageAuth.quotaGate) {
      var gate = HeritageAuth.quotaGate("chat");
      if (gate.blocked) {
        showError(gate.message || "当前无法使用 AI 问答，请稍后再试。");
        return;
      }
    }

    var body = {
      message: text,
      session_id: state.sessionId || "",
      request_id: newRequestId(),      // 用户主动提问：每次都用新编号
    };
    if (state.heritageId != null) body.heritage_id = state.heritageId;
    input.value = "";
    updateCount();
    submit(body, text);
  }

  function submit(body, shownText) {
    if (state.pending) return;
    showError("");
    if (shownText != null) appendMessage("user", shownText);
    var pendingNode = appendPending();
    setPending(true);

    var seq = ++state.seq;
    Chat.requestChat(body).then(function (resp) {
      if (seq !== state.seq) return;          // 已退出/换账号/新建对话：丢弃迟到响应
      setPending(false);
      if (pendingNode && pendingNode.parentNode) pendingNode.remove();
      if (!isOk(resp)) {
        if (resp.data?.data?.ai_issue) {
          const draft = $("[data-chat-input]");
          if (draft && !draft.value) { draft.value = body.message; updateCount(); }
        }
        handleFailure(resp, body);
        if (Chat.isNetworkFailure(resp)) offerRetry(body);   // 网络/超时重发沿用同一 request_id
        return;
      }
      var data = payload(resp) || {};
      state.sessionId = data.session_id || state.sessionId;
      var replyNode = appendMessage("assistant", data.reply || "");
      Chat.fillMeta(replyNode, data);
      updateQuotaLine(data);
      if (data.heritage_context) syncProjectContext(data.heritage_context);
      if (data.persisted === false) {
        showError("回答已生成，但本次对话记录保存失败；额度已按规则结算。");
      }
      if (window.HeritageAuth) HeritageAuth.refresh();
    }).catch(function () {
      if (seq !== state.seq) return;
      setPending(false);
      if (pendingNode && pendingNode.parentNode) pendingNode.remove();
      showError("网络异常或请求超时，请检查网络后重试。");
      offerRetry(body);                       // 重发沿用同一 request_id
    });
  }

  function bindOnce() {
    if (state.bound) return;
    var form = $("[data-chat-form]");
    if (!form) return;
    state.bound = true;

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      send();
    });

    var input = $("[data-chat-input]");
    var composing = false;
    input.addEventListener("compositionstart", function () { composing = true; });
    input.addEventListener("compositionend", function () {
      composing = false;
      updateCount();
    });
    input.addEventListener("input", function () {
      updateCount();
      if (!$("[data-chat-error]").hidden) showError("");
    });
    input.addEventListener("keydown", function (event) {
      if (event.key !== "Enter") return;
      if (event.isComposing || composing) return;    // 中文输入法选字时不发送
      if (event.shiftKey) return;                     // Shift + 回车换行
      event.preventDefault();
      send();
    });

    document.querySelectorAll("[data-example]").forEach(function (button) {
      button.addEventListener("click", function () {
        if (!input) return;
        input.value = button.getAttribute("data-example") || "";
        updateCount();
        input.focus();                                // 只填入，等用户主动发送
      });
    });

    var reset = $("[data-chat-new]");
    if (reset) {
      reset.addEventListener("click", function () {
        resetConversation();
        showError("已开始新对话（历史记录仍保存在服务器）。");
      });
    }

    if (window.HeritageAuth) {
      // 记录上一次看到的用户：直接换账号（A → B，中间没有“未登录”状态）时也要清空
      var lastUser = "";
      HeritageAuth.onChange(function (authState) {
        updateQuotaLine(null);
        var authed = authState.status === "authed" && authState.user;
        var nowUser = authed ? String(authState.user.user_id || "") : "";
        var switched = lastUser !== "" && nowUser !== lastUser;
        lastUser = nowUser;
        if (!authed || switched) {
          // 退出或切换账号：清空对话、输入框与“重新发送”按钮，并让未完成的请求作废
          state.sessionId = "";
          state.seq += 1;
          state.draftApplied = false;
          setPending(false);
          resetLog(false);
          showError("");
          var input = $("[data-chat-input]");
          if (input) input.value = "";
          updateCount();
        } else if (state.project && !state.draftApplied) {
          // 登录完成后回到带 heritage_id 的页面：保留项目上下文并补填草稿（不自动发送）
          fillDraft();
          state.draftApplied = true;
        }
      });
    }

    resetLog(true);
    updateCount();
    updateQuotaLine(null);
  }

  function boot() {
    bindOnce();
    loadProjectContext();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
