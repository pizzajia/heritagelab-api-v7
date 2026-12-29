/* ============================================================
   管理后台 API 请求封装（S12.4 第五阶段）
   - 统一前缀 /api/admin，默认 credentials: "include"、禁缓存
   - 写操作自动附加 X-CSRF-Token（读取 admin_csrf Cookie）与
     X-Admin-Context（打开操作时捕获的 session_context）
   - 不保存密码、令牌或管理员信息到 localStorage/sessionStorage
   - 明确区分：成功、业务失败、网络/解析异常、写操作结果未知
   ============================================================ */
(function () {
  "use strict";

  var BASE = "/api/admin";

  // E-02：码表统一源自 js/http.js，仅保留后台语义的两个覆盖项
  var MESSAGES = Object.assign({}, window.Http.MESSAGES, {
    40101: "登录状态已失效，请重新登录。",
    40102: "登录状态已失效，请重新登录。"
  });

  function getCookie(name) {
    if (!name) return "";
    var parts = document.cookie ? document.cookie.split(";") : [];
    for (var i = 0; i < parts.length; i++) {
      var item = parts[i].trim();
      var eq = item.indexOf("=");
      if (eq > 0 && item.slice(0, eq) === name) {
        try {
          return decodeURIComponent(item.slice(eq + 1));
        } catch (err) {
          return item.slice(eq + 1);
        }
      }
    }
    return "";
  }

  function messageFor(resp, preferServerMessage) {
    if (!resp) return "操作失败，请稍后再试。";
    // 资料管理接口的业务错误（如 40902 内容已变化）提示更具体，允许优先使用后端 message
    if (preferServerMessage && resp.message) return resp.message;
    if (resp.code != null && MESSAGES[resp.code]) return MESSAGES[resp.code];
    if (resp.message) return resp.message;
    if (resp.status >= 500) return "服务器暂时不可用，请稍后再试。";
    return "操作失败，请稍后再试。";
  }

  function buildQuery(params) {
    var search = new URLSearchParams();
    if (!params) return "";
    Object.keys(params).forEach(function (key) {
      var value = params[key];
      if (value === undefined || value === null || value === "") return;
      search.set(key, String(value));
    });
    var text = search.toString();
    return text ? "?" + text : "";
  }

  /**
   * 发起后台 API 请求。
   * 返回对象字段：
   *   ok             业务成功（HTTP 成功且 code === 0）
   *   status         HTTP 状态码（网络异常为 0）
   *   code           后端业务码（无法解析时为 null）
   *   message        统一中文提示
   *   data           业务数据
   *   networkError   网络连接失败/中断
   *   parseError     响应正文无法解析或结构不符合统一格式
   *   resultUnknown  写操作结果未知（禁止自动重试）
   *   aborted        请求被主动取消
   */
  async function request(path, options) {
    options = options || {};
    var method = String(options.method || "GET").toUpperCase();
    var isWrite = method !== "GET" && method !== "HEAD";
    // 登录等认证请求失败时按普通失败提示，不标记为“写操作结果未知”
    var unknownOnError = isWrite && options.unknownOnError !== false;
    var headers = { "Accept": "application/json" };

    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    if (options.headers) {
      Object.keys(options.headers).forEach(function (key) {
        headers[key] = options.headers[key];
      });
    }

    // 写操作：CSRF 与身份上下文。登录接口不需要也不发送这些头。
    if (isWrite && !options.skipSecurityHeaders) {
      var csrf = getCookie("admin_csrf");
      if (csrf) headers["X-CSRF-Token"] = csrf;
      var context = options.context || null;
      if (context && context.sessionContext) {
        headers["X-Admin-Context"] = context.sessionContext;
      }
    }

    var fetchOptions = {
      method: method,
      credentials: "include",
      cache: "no-store",
      headers: headers
    };
    if (options.body !== undefined) {
      fetchOptions.body = JSON.stringify(options.body);
    }
    if (options.signal) {
      fetchOptions.signal = options.signal;
    }

    var response;
    try {
      response = await fetch(BASE + path, fetchOptions);
    } catch (err) {
      if (err && err.name === "AbortError") {
        return { aborted: true, ok: false, status: 0, code: null, message: "请求已取消" };
      }
      return {
        ok: false,
        status: 0,
        code: null,
        data: null,
        networkError: true,
        parseError: false,
        resultUnknown: unknownOnError,
        message: unknownOnError
          ? "网络连接中断，操作结果暂未确认。"
          : "网络连接异常，请检查网络后重试。"
      };
    }

    var text = "";
    try {
      text = await response.text();
    } catch (err) {
      if (err && err.name === "AbortError") {
        return { aborted: true, ok: false, status: 0, code: null, message: "请求已取消" };
      }
      return {
        ok: false,
        status: response.status,
        code: null,
        data: null,
        networkError: false,
        parseError: true,
        resultUnknown: unknownOnError,
        message: unknownOnError
          ? "响应读取中断，操作结果暂未确认。"
          : "响应读取中断，请稍后重试。"
      };
    }

    var body = null;
    try {
      body = text ? JSON.parse(text) : null;
    } catch (err) {
      body = null;
    }

    // 统一响应结构：{ code: number, message: string, data: any }
    if (!body || typeof body !== "object" || typeof body.code !== "number"
        || typeof body.message !== "string" || !("data" in body)) {
      return {
        ok: false,
        status: response.status,
        code: null,
        data: null,
        networkError: false,
        parseError: true,
        resultUnknown: unknownOnError,
        message: unknownOnError
          ? "服务器响应格式异常，操作结果暂未确认。"
          : "服务器响应格式异常，请稍后重试。"
      };
    }

    var result = {
      ok: response.ok && body.code === 0,
      status: response.status,
      code: body.code,
      data: body.data,
      networkError: false,
      parseError: false,
      resultUnknown: false,
      message: body.message || ""
    };
    if (!result.ok) {
      result.message = messageFor(result, options.preferServerMessage === true);
    }
    return result;
  }

  function login(username, password) {
    return request("/auth/login", {
      method: "POST",
      body: { username: username, password: password },
      skipSecurityHeaders: true,
      unknownOnError: false
    });
  }

  function me() {
    return request("/auth/me");
  }

  function logout(context) {
    return request("/auth/logout", {
      method: "POST",
      body: {},
      context: context
    });
  }

  function getOverview(options) {
    options = options || {};
    return request("/overview", { signal: options.signal });
  }

  function listUsers(params, options) {
    options = options || {};
    return request("/users" + buildQuery(params), { signal: options.signal });
  }

  function getUserDetail(id, options) {
    options = options || {};
    return request("/users/" + encodeURIComponent(String(id)), { signal: options.signal });
  }

  function updateUserStatus(id, payload, context, options) {
    options = options || {};
    return request("/users/" + encodeURIComponent(String(id)) + "/status", {
      method: "PATCH",
      body: payload,
      context: context,
      signal: options.signal
    });
  }

  function listAuditLogs(params, options) {
    options = options || {};
    return request("/audit-logs" + buildQuery(params), { signal: options.signal });
  }

  function getAuditLog(id, options) {
    options = options || {};
    return request("/audit-logs/" + encodeURIComponent(String(id)), { signal: options.signal });
  }

  /* ---------- S12.5 非遗资料管理（15 个接口） ---------- */

  function heritagePath(suffix) {
    return "/heritage" + suffix;
  }

  function heritageWriteOptions(method, payload, context, options) {
    options = options || {};
    return {
      method: method,
      body: payload,
      context: context,
      signal: options.signal,
      preferServerMessage: true
    };
  }

  function listHeritage(params, options) {
    options = options || {};
    return request(heritagePath(buildQuery(params)), {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function getHeritageConsistency(options) {
    options = options || {};
    return request(heritagePath("/consistency"), {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function getHeritageDetail(id, options) {
    options = options || {};
    return request(heritagePath("/" + encodeURIComponent(String(id))), {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function heritageImagePreviewUrl(id, fileId) {
    return "/api/admin/heritage/" + encodeURIComponent(String(id))
      + "/image-preview?file_id=" + encodeURIComponent(String(fileId));
  }

  function saveHeritageDraft(id, payload, context, options) {
    return request(heritagePath("/" + encodeURIComponent(String(id))),
      heritageWriteOptions("PATCH", payload, context, options));
  }

  function discardHeritageDraft(id, payload, context, options) {
    return request(heritagePath("/" + encodeURIComponent(String(id)) + "/draft"),
      heritageWriteOptions("DELETE", payload, context, options));
  }

  function setHeritageCover(id, payload, context, options) {
    return request(heritagePath("/" + encodeURIComponent(String(id)) + "/cover"),
      heritageWriteOptions("PUT", payload, context, options));
  }

  function createHeritageSource(id, payload, context, options) {
    return request(heritagePath("/" + encodeURIComponent(String(id)) + "/sources"),
      heritageWriteOptions("POST", payload, context, options));
  }

  function updateHeritageSource(id, sourceId, payload, context, options) {
    return request(heritagePath("/" + encodeURIComponent(String(id)) + "/sources/"
      + encodeURIComponent(String(sourceId))),
      heritageWriteOptions("PATCH", payload, context, options));
  }

  function deleteHeritageSource(id, sourceId, payload, context, options) {
    return request(heritagePath("/" + encodeURIComponent(String(id)) + "/sources/"
      + encodeURIComponent(String(sourceId))),
      heritageWriteOptions("DELETE", payload, context, options));
  }

  function updateHeritageLicense(id, payload, context, options) {
    return request(heritagePath("/" + encodeURIComponent(String(id)) + "/image-license"),
      heritageWriteOptions("PUT", payload, context, options));
  }

  function createHeritageReview(id, payload, context, options) {
    return request(heritagePath("/" + encodeURIComponent(String(id)) + "/reviews"),
      heritageWriteOptions("POST", payload, context, options));
  }

  function createHeritageBackup(id, payload, context, options) {
    return request(heritagePath("/" + encodeURIComponent(String(id)) + "/backup"),
      heritageWriteOptions("POST", payload, context, options));
  }

  function publishHeritage(id, payload, context, options) {
    return request(heritagePath("/" + encodeURIComponent(String(id)) + "/publish"),
      heritageWriteOptions("POST", payload, context, options));
  }

  function recoverHeritagePublish(payload, context, options) {
    return request(heritagePath("/publish/recover"),
      heritageWriteOptions("POST", payload, context, options));
  }

  /* ---------- S15 投稿审核与发布 ---------- */

  function listSubmissions(params, options) {
    options = options || {};
    return request("/submissions" + buildQuery(params), {
      signal: options.signal
    });
  }

  function getSubmissionDetail(id, options) {
    options = options || {};
    return request("/submissions/" + encodeURIComponent(String(id)), {
      signal: options.signal
    });
  }

  function submissionReviewAction(id, action, payload, options) {
    options = options || {};
    return request("/submissions/" + encodeURIComponent(String(id)) + "/" + action, {
      method: "POST",
      body: payload,
      context: options.context
    });
  }

  function initialReviewSubmission(id, payload, options) {
    return submissionReviewAction(id, "initial-review", payload, options);
  }

  function approveSubmission(id, payload, options) {
    return submissionReviewAction(id, "approve", payload, options);
  }

  function rejectSubmission(id, payload, options) {
    return submissionReviewAction(id, "reject", payload, options);
  }

  function needsChangesSubmission(id, payload, options) {
    return submissionReviewAction(id, "needs-changes", payload, options);
  }

  /* ---------- S12.6 作品审核与 AI 使用统计 ---------- */

  function listArtworks(params, options) {
    options = options || {};
    return request("/artworks" + buildQuery(params), {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function getArtworkDetail(id, options) {
    options = options || {};
    return request("/artworks/" + encodeURIComponent(String(id)), {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function artworkImageUrl(id) {
    return "/api/admin/artworks/" + encodeURIComponent(String(id)) + "/image";
  }

  function updateArtworkStatus(id, payload, context, options) {
    options = options || {};
    return request("/artworks/" + encodeURIComponent(String(id)) + "/status", {
      method: "PATCH",
      body: payload,
      context: context,
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function getAiUsageSummary(params, options) {
    options = options || {};
    return request("/ai-usage/summary" + buildQuery(params), {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function listAiUsageRecords(params, options) {
    options = options || {};
    return request("/ai-usage/records" + buildQuery(params), {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function getAiUsageConfig(options) {
    options = options || {};
    return request("/ai-usage/config", {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  /* ---------- S12.7 文件与系统管理 ---------- */

  function getCleanupPreview(options) {
    options = options || {};
    return request("/files/cleanup/preview", {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function executeCleanup(payload, context, options) {
    options = options || {};
    return request("/files/cleanup", {
      method: "POST",
      body: payload,
      context: context,
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function getOrphanFiles(options) {
    options = options || {};
    return request("/files/orphans", {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function listBackups(options) {
    options = options || {};
    return request("/system/backups", {
      signal: options.signal,
      preferServerMessage: true
    });
  }

  function createBackup(payload, context, options) {
    options = options || {};
    return request("/system/backups", {
      method: "POST",
      body: payload,
      context: context,
      signal: options.signal,
      preferServerMessage: true
    });
  }

  window.AdminApi = {
    MESSAGES: MESSAGES,
    messageFor: messageFor,
    getCookie: getCookie,
    buildQuery: buildQuery,
    request: request,
    login: login,
    me: me,
    logout: logout,
    getOverview: getOverview,
    listUsers: listUsers,
    getUserDetail: getUserDetail,
    updateUserStatus: updateUserStatus,
    listAuditLogs: listAuditLogs,
    getAuditLog: getAuditLog,
    listHeritage: listHeritage,
    getHeritageConsistency: getHeritageConsistency,
    getHeritageDetail: getHeritageDetail,
    heritageImagePreviewUrl: heritageImagePreviewUrl,
    saveHeritageDraft: saveHeritageDraft,
    discardHeritageDraft: discardHeritageDraft,
    setHeritageCover: setHeritageCover,
    createHeritageSource: createHeritageSource,
    updateHeritageSource: updateHeritageSource,
    deleteHeritageSource: deleteHeritageSource,
    updateHeritageLicense: updateHeritageLicense,
    createHeritageReview: createHeritageReview,
    createHeritageBackup: createHeritageBackup,
    publishHeritage: publishHeritage,
    recoverHeritagePublish: recoverHeritagePublish,
    listSubmissions: listSubmissions,
    getSubmissionDetail: getSubmissionDetail,
    initialReviewSubmission: initialReviewSubmission,
    approveSubmission: approveSubmission,
    rejectSubmission: rejectSubmission,
    needsChangesSubmission: needsChangesSubmission,
    listArtworks: listArtworks,
    getArtworkDetail: getArtworkDetail,
    artworkImageUrl: artworkImageUrl,
    updateArtworkStatus: updateArtworkStatus,
    getAiUsageSummary: getAiUsageSummary,
    listAiUsageRecords: listAiUsageRecords,
    getAiUsageConfig: getAiUsageConfig,
    getCleanupPreview: getCleanupPreview,
    executeCleanup: executeCleanup,
    getOrphanFiles: getOrphanFiles,
    listBackups: listBackups,
    createBackup: createBackup
  };
})();
