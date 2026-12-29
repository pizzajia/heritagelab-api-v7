/* ============================================================
   AI 非遗问答共享核心（G1）
   - 供原有 chat.js 与全站「非遗小向导」guide.js 共同复用
   - 统一请求、消息 DOM、来源标记、错误文案与请求编号
   - 所有用户输入与模型输出只用 textContent 渲染，不写入 HTML 字符串
   - 不把任何对话写入浏览器本地存储，不改变后端接口与额度规则
   ============================================================ */
(function () {
  "use strict";

  if (window.HeritageChatCore) return;

  var MAX_LEN = 1000;
  var MAX_ERROR_LEN = 300;

  // 来源标记展示文案（与原有问答页一致）
  var SOURCE_LABEL = {
    heritage_data: { text: "站内资料", cls: "tag tag-heritage" },
    model_knowledge: { text: "模型知识", cls: "tag tag-model" },
    uncertain: { text: "不确定", cls: "tag tag-uncertain" }
  };

  // 以 js/http.js 的 MESSAGES 为唯一基础，仅保留问答业务域语义覆盖项
  var CODE_MESSAGES = Object.assign({}, window.Http.MESSAGES, {
    40001: "问题内容不合适，请检查后重试。",
    40002: "问题过长，请控制在 1000 字以内。",
    40101: "请先登录后再提问。",
    40102: "登录状态已过期，请重新登录。",
    40302: "AI 问答服务尚未开放，请稍后再试（本次未消耗额度）。",
    42901: "提问过于频繁，请稍后再试。",
    42902: "今日问答额度已用完，明天（北京时间 0 点后）再来。",
    50201: "AI 调用失败，请稍后重试。",
    50401: "AI 回答超时，请稍后重试。",
    50001: "服务器处理失败，请稍后再试。"
  });

  function node(tag, className, value) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (value != null) el.textContent = String(value);
    return el;
  }

  function isOk(resp) {
    return !!resp && resp.status === 200 && resp.data && resp.data.code === 0;
  }

  function payload(resp) {
    return resp && resp.data && resp.data.data !== undefined ? resp.data.data : null;
  }

  // 模型常用 **加粗** 标记；按纯文本展示，只去掉标记符号
  function plain(text) {
    return String(text || "").replace(/\*\*([^*]+)\*\*/g, "$1").replace(/__([^_]+)__/g, "$1");
  }

  // 来源链接只接受正整数编号，生成站内固定路径，避免异常数据注入外链
  function sourceHref(item) {
    var raw = item && item.id;
    var text = typeof raw === "number" ? String(raw) : String(raw == null ? "" : raw);
    if (!/^[1-9]\d{0,9}$/.test(text)) return null;
    return "/pages/heritage.html?id=" + encodeURIComponent(text);
  }

  function appendMessage(log, role, text, options) {
    if (!log) return null;
    var config = options || {};
    var empty = log.querySelector(".chat-empty");
    if (empty) empty.remove();

    var wrap = node("div", "msg msg-" + role);
    wrap.setAttribute("data-role", role);
    var roleLabel = role === "user" ? "我" : (config.assistantLabel || "工坊");
    wrap.appendChild(node("span", "msg-role", roleLabel));
    var body = node("div", "msg-body", role === "assistant" ? plain(text) : text);
    wrap.appendChild(body);
    log.appendChild(wrap);
    log.scrollTop = log.scrollHeight;
    return wrap;
  }

  function appendPending(log, options) {
    if (!log) return null;
    var config = options || {};
    var wrap = node("div", "msg msg-assistant");
    wrap.setAttribute("data-pending", "1");
    wrap.appendChild(node("span", "msg-role", config.assistantLabel || "工坊"));
    var body = node("div", "msg-body msg-pending");
    body.appendChild(node("span", "hs-skeleton-line hs-shimmer hs-skeleton-line--title"));
    body.appendChild(node("span", "hs-skeleton-line hs-shimmer hs-skeleton-line--medium"));
    wrap.appendChild(body);
    log.appendChild(wrap);
    log.scrollTop = log.scrollHeight;
    return wrap;
  }

  function fillMeta(wrap, data) {
    if (!wrap || !data) return;
    var flag = SOURCE_LABEL[data.source_flag] || SOURCE_LABEL.uncertain;
    var meta = node("div", "msg-meta");
    var tag = node("span", flag.cls, flag.text);
    tag.setAttribute("data-source-flag", data.source_flag || "uncertain");
    meta.appendChild(tag);

    if (data.uncertain) {
      var pending = node("span", "tag tag-uncertain", "含待核实内容");
      pending.setAttribute("data-uncertain", "1");
      meta.appendChild(pending);
    }

    if (data.sources && data.sources.length) {
      var list = node("ul", "msg-sources");
      data.sources.forEach(function (item) {
        var li = document.createElement("li");
        var href = sourceHref(item);
        var label = "《" + ((item && item.name) || "站内资料") + "》";
        if (href) {
          var link = document.createElement("a");
          link.href = href;
          link.textContent = label;
          li.appendChild(link);
        } else {
          li.textContent = label;
        }
        list.appendChild(li);
      });
      meta.appendChild(list);
    } else if (data.source_flag === "uncertain") {
      meta.appendChild(node("span", null, "（该问题站内资料未覆盖，回答仅供参考）"));
    } else if (data.uncertain) {
      meta.appendChild(node("span", null, "（站内资料含待核实内容，请以官方名录为准）"));
    }
    wrap.appendChild(meta);
  }

  function newRequestId() {
    if (window.crypto && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
    return "req-" + Date.now() + "-" + Math.random().toString(16).slice(2, 10);
  }

  function requestChat(body) {
    return apiRequest("/chat", {
      method: "POST",
      body: JSON.stringify(body)
    });
  }

  function isNetworkFailure(resp) {
    return !!resp && (resp.networkError === true || resp.aborted === true ||
      (resp.status === 0 && resp.data && resp.data.code === -1));
  }

  function failureMessage(resp) {
    if (isNetworkFailure(resp)) return "网络异常或请求超时，请检查网络后重试。";
    var code = resp && resp.data ? resp.data.code : null;
    var message = CODE_MESSAGES[code];
    if (!message) {
      if (resp && resp.status === 401) message = CODE_MESSAGES[40102];
      else if (resp && resp.status === 422) message = "问题内容不合适，请检查后重试。";
      else if (resp && resp.status >= 500) message = CODE_MESSAGES[50001];
      else message = "请求失败，请稍后再试。";
    }
    return message;
  }

  function isAuthFailure(resp) {
    if (!resp) return false;
    var code = resp.data ? resp.data.code : null;
    return code === 40101 || code === 40102 || resp.status === 401;
  }

  window.HeritageChatCore = {
    MAX_LEN: MAX_LEN,
    MAX_ERROR_LEN: MAX_ERROR_LEN,
    SOURCE_LABEL: SOURCE_LABEL,
    CODE_MESSAGES: CODE_MESSAGES,
    isOk: isOk,
    payload: payload,
    plain: plain,
    sourceHref: sourceHref,
    appendMessage: appendMessage,
    appendPending: appendPending,
    fillMeta: fillMeta,
    newRequestId: newRequestId,
    requestChat: requestChat,
    failureMessage: failureMessage,
    isNetworkFailure: isNetworkFailure,
    isAuthFailure: isAuthFailure
  };
})();
