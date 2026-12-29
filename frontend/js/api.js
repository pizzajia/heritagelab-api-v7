/* ============================================================
   前台接口封装（E-01 / E-02）
   - 统一前缀 /api，默认携带登录 Cookie
   - 委托 js/http.js 的统一超时/取消/错误码层，避免请求挂起时
     页面长期停在「正在加载…」
   - 为兼容现有 20+ 调用点，apiRequest 仍返回 { status, data, parseError }；
     新增 apiMessage() 供页面消费单一来源的中文业务文案
   ============================================================ */
const API_BASE = "/api";

async function apiRequest(path, options = {}) {
  const { timeout, signal, headers, body, method } = options;
  const result = await window.Http.request(path, {
    base: API_BASE,
    method: method || "GET",
    body: body,
    headers: headers,
    signal: signal,
    timeout: timeout,
    unknownOnError: false
  });

  // 网络异常/超时/取消：构造一个明确的失败响应，让加载态能落到错误态
  if (result.networkError || result.aborted || (result.parseError && !result.status)) {
    return {
      status: 0,
      data: { code: -1, message: result.message },
      parseError: !result.aborted,
      aborted: !!result.aborted,
      networkError: !!result.networkError,
      message: result.message
    };
  }
  if (result.parseError) {
    return { status: result.status, data: {}, parseError: true, message: result.message };
  }
  return {
    status: result.status,
    data: Object.assign({}, result.raw || {}, { code: result.code, data: result.data }),
    parseError: false,
    message: result.message
  };
}

// 统一业务文案入口：页面不再各写一份中文码表
function apiMessage(resp, preferServerMessage = false) {
  if (!resp) return "操作失败，请稍后重试。";
  var body = resp.data || {};
  if (preferServerMessage && body.message) return body.message;
  if (resp.code != null && window.Http.MESSAGES[resp.code]) return window.Http.MESSAGES[resp.code];
  if (body.code != null && window.Http.MESSAGES[body.code]) return window.Http.MESSAGES[body.code];
  if (resp.message) return resp.message;
  if (body.message) return body.message;
  if (resp.status >= 500) return "服务器暂时不可用，请稍后重试。";
  return "操作失败，请稍后重试。";
}

// 收到响应头后仍可能断网。发布结果不完整时交给页面的「暂未确认」分支，
// 由用户决定是否重试，避免把已经提交的作品误报为失败。
async function postArtwork(payload) {
  const response = await apiRequest("/artworks", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  const body = response.data;
  if (!Number.isInteger(body?.code) || (body.code === 0 &&
      (response.status !== 200 || !Number.isInteger(body.data?.id) ||
       body.data.id < 1 || body.data.image_url !== "/api/artworks/" + body.data.id + "/image"))) {
    throw new Error("作品发布响应不完整");
  }
  return response;
}
