/* ============================================================
   前后台共用 HTTP 基础层（E-01 / E-02 / E-03）
   - 统一超时/取消（AbortSignal.timeout，旧浏览器用 AbortController 轻量回退）
   - 统一响应结构 {ok,status,code,message,data,networkError,parseError,resultUnknown,aborted}
   - 统一 MESSAGES 业务码文案表（唯一来源）
   - 统一凭证 credentials:"include"；写操作可由调用方注入安全头
   前台 js/api.js 与后台 admin/js/admin-api.js 均基于本层派生，
   前台 apiRequest 保留旧返回结构，避免一次性改动引入回归。
   ============================================================ */
(function () {
  "use strict";

  var DEFAULT_TIMEOUT = 8000;

  // 唯一业务码文案表：合并原 auth.js MESSAGES 与 admin-api.js MESSAGES
  var MESSAGES = {
    40001: "请填写用户名和密码。",
    40002: "填写内容超过长度限制，请修改后重试。",
    40004: "安全校验失败，请刷新页面后重试。",
    40101: "请先登录后继续操作。",
    40102: "登录状态已过期，请重新登录。",
    40103: "用户名或密码错误。",
    40104: "注册信息不符合要求，请检查用户名与密码。",
    40303: "当前账号无后台管理权限。",
    40401: "请求的记录不存在或已被删除。",
    40901: "该用户名已被占用，请换一个。",
    40902: "操作未完成：账号状态或登录身份已发生变化，请重新核对后再试。",
    42901: "尝试过于频繁，请稍后再试。",
    42902: "今日额度已用完。",
    50001: "服务器处理失败，请稍后重试。",
    50312: "后台功能尚未启用，请先完成数据库升级。"
  };

  function messageFor(resp, preferServerMessage) {
    if (!resp) return "操作失败，请稍后重试。";
    if (preferServerMessage && resp.message) return resp.message;
    if (resp.code != null && MESSAGES[resp.code]) return MESSAGES[resp.code];
    if (resp.message) return resp.message;
    if (resp.status === 422) return "填写内容不符合要求，请检查后重试。";
    if (resp.status >= 500) return "服务器暂时不可用，请稍后重试。";
    if (resp.networkError || resp.parseError) return "网络异常，未能确认本次结果，请稍后核对。";
    return "操作失败，请稍后重试。";
  }

  // 原生 AbortSignal.timeout 优先；不支持时用 AbortController + setTimeout
  function timeoutSignal(ms, externalSignal) {
    if (externalSignal) return externalSignal;
    var timeout = typeof ms === "number" ? ms : DEFAULT_TIMEOUT;
    if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
      return AbortSignal.timeout(timeout);
    }
    var controller = new AbortController();
    setTimeout(function () { controller.abort(); }, timeout);
    return controller.signal;
  }

  function parseBody(text) {
    try { return text ? JSON.parse(text) : {}; }
    catch (err) { return null; }
  }

  /**
   * 统一请求。options: { method, body, headers, signal, timeout, base, unknownOnError }
   */
  async function request(path, options) {
    var config = options || {};
    var method = String(config.method || "GET").toUpperCase();
    var isWrite = method !== "GET" && method !== "HEAD";
    var signal = timeoutSignal(config.timeout, config.signal);
    var headers = Object.assign({ "Accept": "application/json" }, config.headers || {});
    if (config.body !== undefined) headers["Content-Type"] = "application/json";

    var fetchOptions = {
      method: method,
      credentials: "include",
      cache: "no-store",
      headers: headers,
      signal: signal
    };
    if (config.body !== undefined) fetchOptions.body =
      typeof config.body === "string" ? config.body : JSON.stringify(config.body);

    var response;
    try {
      response = await fetch((config.base || "") + path, fetchOptions);
    } catch (err) {
      if (err && err.name === "AbortError") {
        return { ok: false, status: 0, code: null, message: "请求超时或已取消", aborted: true, data: null };
      }
      return { ok: false, status: 0, code: null, message: "网络连接失败，请检查网络后重试。",
        networkError: true, parseError: false, resultUnknown: isWrite && config.unknownOnError !== false, data: null };
    }

    var text;
    try {
      text = await response.text();
    } catch (err) {
      return { ok: false, status: response.status, code: null, message: "响应读取中断，结果未知。",
        networkError: false, parseError: true, resultUnknown: isWrite && config.unknownOnError !== false, data: null };
    }
    var body = parseBody(text);
    if (body === null) {
      return { ok: false, status: response.status, code: null, message: "响应格式异常，结果未知。",
        networkError: false, parseError: true, resultUnknown: isWrite && config.unknownOnError !== false, data: null };
    }
    if (body.code && body.data?.ai_issue) window.HLAccount?.billing(body);
    var code = Number.isInteger(body.code) ? body.code : null;
    return {
      ok: response.status >= 200 && response.status < 300 && code === 0,
      status: response.status,
      code: code,
      message: messageFor({ code: code, message: body.message, status: response.status }),
      data: body.data !== undefined ? body.data : null,
      networkError: false,
      parseError: false,
      resultUnknown: false,
      aborted: false,
      raw: body
    };
  }

  /**
   * E-03：非 JSON 通道（FormData 上传 / data: URL / 二进制）也走统一层，
   * 复用超时与凭证配置，不裸用 fetch。
   */
  async function raw(url, options) {
    var config = options || {};
    return fetch(url, Object.assign({
      credentials: "include",
      signal: timeoutSignal(config.timeout, config.signal)
    }, config.fetch || {}));
  }

  // 40303/42902：显示后端安全 message；50201：显示后端安全提示 + 本次 request_id
  function aiErrorText(resp, requestId) {
    if (!resp) return null;
    var body = resp.data || {};
    var code = (body.code != null) ? body.code : resp.code;
    var serverMsg = body.message ? String(body.message) : "";
    if (code === 40303 || code === 42902) {
      return serverMsg || MESSAGES[code] || "操作失败，请稍后重试。";
    }
    if (code === 50201) {
      var base = serverMsg || "AI 服务本次调用失败，本次未扣额度，请稍后重试。";
      if (requestId) base += "（请求编号：" + requestId + "）";
      return base;
    }
    return null;
  }

  window.Http = {
    DEFAULT_TIMEOUT: DEFAULT_TIMEOUT,
    raw: raw,
    MESSAGES: MESSAGES,
    messageFor: messageFor,
    aiErrorText: aiErrorText,
    timeoutSignal: timeoutSignal,
    request: request
  };
})();
