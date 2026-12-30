window.__API_BASE__ = "https://heritagelab-api-v7-production.up.railway.app/api";
(function () {
"use strict";
var RAW = (window.__API_BASE__ || "/api").replace(/\/+$/, "");
if (!RAW || RAW === "/api") return;
if (!/^https:\/\/[^/?#]+\/api$/i.test(RAW)) return;
var API_ABS = RAW;
var API_ORIGIN;
try { API_ORIGIN = new URL(API_ABS, location.href).origin; } catch (e) { return; }
var STORE_KEY = "hl_token";
var PRIVATE_RE = /\/api\/(uploads|images|papercut\/drafts)\//;
var PRIVATE_ART = /\/api\/artworks\/\d+\/image/;
function getToken() { try { return sessionStorage.getItem(STORE_KEY) || ""; } catch (e) { return ""; } }
function setToken(t) {
try { t ? sessionStorage.setItem(STORE_KEY, t) : sessionStorage.removeItem(STORE_KEY); } catch (e) {}
}
function trusted(u) {
try { return new URL(u, location.href).origin === API_ORIGIN; } catch (e) { return false; }
}
function isPrivate(u) { return PRIVATE_RE.test(u) || PRIVATE_ART.test(u); }
function absUrl(u) {
if (typeof u !== "string" || u.indexOf("/api/") !== 0) return u;
return API_ABS + u.slice(4);
}
// 平台（秒哒）自身请求前缀：原样透传，不做任何改写
function isMiaoda(u) {
if (typeof u !== "string") return false;
try { return new URL(u, location.href).pathname.indexOf("/api/miaoda/") === 0; }
catch (e) { return u.indexOf("/api/miaoda/") === 0; }
}
function toApiOrigin(u) {
if (typeof u !== "string" || u.indexOf("/api/") < 0) return u;
try {
var abs = new URL(u, location.href);
if (abs.origin === API_ORIGIN) return abs.href;
if (abs.pathname.indexOf("/api/") === 0) return API_ABS.replace(/\/api$/, "") + abs.pathname + abs.search;
} catch (e) {}
return u;
}
function rewriteDeep(node, depth) {
if (depth > 6 || node === null || node === undefined) return node;
if (typeof node === "string") return absUrl(node);
if (Array.isArray(node)) {
for (var i = 0; i < node.length; i++) node[i] = rewriteDeep(node[i], depth + 1);
return node;
}
if (typeof node === "object") {
for (var k in node) if (Object.prototype.hasOwnProperty.call(node, k)) node[k] = rewriteDeep(node[k], depth + 1);
}
return node;
}
var live = new Set();
function makeObjUrl(blob) { var u = URL.createObjectURL(blob); live.add(u); return u; }
function dropObjUrl(u) { if (u && live.has(u)) { try { URL.revokeObjectURL(u); } catch (e) {} live.delete(u); } }
window.addEventListener("pagehide", function () { live.forEach(function (u) { try { URL.revokeObjectURL(u); } catch (e) {} }); live.clear(); });
var pending = new WeakMap();
var PIXEL = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
function loadPrivate(img, url) {
var tk = getToken();
if (!tk) {
NATIVE_SRC.set.call(img, PIXEL);
var tries = 0;
var timer = setInterval(function () {
if (getToken()) { clearInterval(timer); loadPrivate(img, url); return; }
if (++tries > 20) clearInterval(timer);
}, 250);
return;
}
if (!img.__hlObjUrl) NATIVE_SRC.set.call(img, PIXEL);
var seq = (pending.get(img) || 0) + 1;
pending.set(img, seq);
fetch(url, { headers: { Authorization: "Bearer " + tk }, credentials: "omit", cache: "no-store" })
.then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.blob(); })
.then(function (blob) {
if (pending.get(img) !== seq) return;
var obj = makeObjUrl(blob);
var old = img.__hlObjUrl;
if (old) dropObjUrl(old);
img.__hlObjUrl = obj;
NATIVE_SRC.set.call(img, obj);
})
.catch(function () { if (pending.get(img) === seq) img.setAttribute("src", url); });
}
var desc = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, "src");
var NATIVE_SRC = { set: desc.set };
Object.defineProperty(HTMLImageElement.prototype, "src", {
configurable: true,
enumerable: desc.enumerable,
get: desc.get,
set: function (v) {
var abs = toApiOrigin(absUrl(v));
if (typeof abs === "string" && abs.indexOf(API_ABS) === 0 && isPrivate(abs) && trusted(abs)) {
this.__hlPrivateSrc = abs;   // 记录原始私有图地址，供下载兼容按对应关系复用 blob
loadPrivate(this, abs);
return;
}
var old = this.__hlObjUrl;
if (old) { dropObjUrl(old); this.__hlObjUrl = null; }
NATIVE_SRC.set.call(this, abs);
}
});
function fixImg(img) {
var s = img.getAttribute && img.getAttribute("src");
if (!s || s.indexOf("/api/") !== 0) return;
var abs = toApiOrigin(absUrl(s));
if (isPrivate(abs) && trusted(abs)) loadPrivate(img, abs);
else img.setAttribute("src", abs);
}
var mo = new MutationObserver(function (recs) {
recs.forEach(function (r) {
if (r.type === "attributes" && r.target && r.target.tagName === "IMG") fixImg(r.target);
if (r.type === "childList") {
Array.prototype.forEach.call(r.addedNodes, function (n) { if (n.tagName === "IMG") fixImg(n); });
Array.prototype.forEach.call(r.removedNodes, function (n) {
if (n.tagName === "IMG" && n.__hlObjUrl) { dropObjUrl(n.__hlObjUrl); n.__hlObjUrl = null; }
});
}
});
});
mo.observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter: ["src"] });
document.addEventListener("DOMContentLoaded", function () {
Array.prototype.forEach.call(document.querySelectorAll('img[src^="/api/"]'), fixImg);
});
var _fetch = window.fetch;
window.fetch = function (input, init) {
// 平台自身请求（/api/miaoda/ 前缀）原封不动透传：不改目标、不加令牌、不改 credentials
if (isMiaoda(typeof input === "string" ? input : (input && input.url) || "")) return _fetch.call(this, input, init);
var opts = init ? Object.assign({}, init) : {};
var url = input;
if (typeof input === "string") url = absUrl(input);
else if (input && input.url) url = new Request(absUrl(input.url), input);
var target = typeof url === "string" ? url : (url && url.url) || "";
var headers = new Headers(opts.headers || (input && input.headers) || {});
var tk = getToken();
if (tk && trusted(target) && !headers.has("Authorization")) headers.set("Authorization", "Bearer " + tk);
else if (!trusted(target)) headers.delete("Authorization");   // 明确不准外发
opts.headers = headers;
opts.credentials = "omit";
return _fetch.call(this, url, opts).then(function (res) {
var ctype = res.headers.get("content-type") || "";
if (ctype.indexOf("application/json") < 0) return res;
return res.clone().text().then(function (text) {
var data;
try { data = JSON.parse(text); } catch (e) { return res; }
if (trusted(target) && typeof target === "string" && /\/api\/auth\/(login|register|phone)/.test(target)
&& data && data.data && data.data.token) setToken(data.data.token);
if (trusted(target) && typeof target === "string" && /\/api\/auth\/logout/.test(target)) setToken("");
var out = JSON.stringify(data);
try { return new Response(out, { status: res.status, statusText: res.statusText, headers: res.headers }); }
catch (e) { return res; }
});
});
};
var _open = XMLHttpRequest.prototype.open;
XMLHttpRequest.prototype.open = function (m, u) {
// 平台自身请求（/api/miaoda/ 前缀）原样透传，不改目标；send 因非 API_ORIGIN 不会加令牌
if (isMiaoda(u)) {
Object.defineProperty(this, "_hlUrl", { value: u, configurable: true });
return _open.apply(this, arguments);
}
var abs = absUrl(u);
Object.defineProperty(this, "_hlUrl", { value: abs, configurable: true });
var args = Array.prototype.slice.call(arguments);
args[1] = abs;
return _open.apply(this, args);
};
var _send = XMLHttpRequest.prototype.send;
XMLHttpRequest.prototype.send = function () {
try {
var tk = getToken();
if (tk && trusted(this._hlUrl || "")) this.setRequestHeader("Authorization", "Bearer " + tk);
} catch (e) {}
return _send.apply(this, arguments);
};

// ── 下载兼容：a[download] 指向 /api/papercut/drafts/ 的私有剪纸图无法带鉴权直接下载 ──
// 捕获点击：仅处理「本站或可信 API 源、且路径以 /api/papercut/drafts/ 开头」的下载链接；
// 阻止默认导航，优先复用同卡片已加载的对应私有图 blob URL，否则经受信 fetch 取 Blob 后触发下载。
// 凭据只经 Authorization 头传递，绝不写入 URL / 日志 / DOM；临时 URL 用后释放。
var DRAFT_PREFIX = "/api/papercut/drafts/";
function draftPathname(u) { try { return new URL(u, location.href).pathname; } catch (e) { return ""; } }
function isDraftDownload(u) {
if (typeof u !== "string" || !u) return false;
try {
var abs = new URL(u, location.href);
if (abs.origin !== location.origin && abs.origin !== API_ORIGIN) return false;
return abs.pathname.indexOf(DRAFT_PREFIX) === 0;
} catch (e) { return false; }
}
function draftFilename(a) {
var name = a.getAttribute("download") || "";
if (!name) name = draftPathname(a.href).split("/").pop() || "papercut.png";
return name;
}
function draftToast(msg) {
try {
var el = document.createElement("div");
el.textContent = msg;
el.setAttribute("role", "status");
el.style.cssText = "position:fixed;left:50%;bottom:32px;transform:translateX(-50%);z-index:99999;" +
"background:rgba(20,18,15,.92);color:#fff;padding:10px 18px;border-radius:8px;" +
"font:14px/1.5 sans-serif;box-shadow:0 6px 20px rgba(0,0,0,.3);max-width:90vw;";
document.body.appendChild(el);
setTimeout(function () { try { el.remove(); } catch (e) {} }, 3200);
} catch (e) {}
}
function draftTrigger(blobUrl, filename) {
var tmp = document.createElement("a");
tmp.href = blobUrl;
tmp.download = filename;
tmp.rel = "noopener";
tmp.style.display = "none";
document.body.appendChild(tmp);
tmp.click();
setTimeout(function () { try { tmp.remove(); } catch (e) {} }, 0);
}
// 在同卡片中查找「对应」的私有图（原始地址与下载链接一致且已加载出 blob URL）
function draftCardImage(a, wantAbs) {
var card = a.closest && (a.closest("article.card") || a.closest(".card") || a.closest("article,figure,li"));
if (!card || !card.querySelectorAll) return null;
var imgs = card.querySelectorAll("img");
for (var i = 0; i < imgs.length; i++) {
if (imgs[i].__hlPrivateSrc === wantAbs && imgs[i].__hlObjUrl) return imgs[i];
}
return null;
}
document.addEventListener("click", function (ev) {
var t = ev.target;
var a = t && t.closest ? t.closest("a[download]") : null;
if (!a) return;
var href = a.getAttribute("href");
if (!isDraftDownload(href)) return;
ev.preventDefault();
ev.stopPropagation();
if (a.__hlDownloading) return;
a.__hlDownloading = true;
var filename = draftFilename(a);
var wantAbs = toApiOrigin(absUrl(href));
// 1. 优先复用同卡片已加载的对应私有图 blob URL（不释放，仍归图片所有）
var img = draftCardImage(a, wantAbs);
if (img && img.__hlObjUrl) {
draftTrigger(img.__hlObjUrl, filename);
a.__hlDownloading = false;
return;
}
// 2. 否则经受信 fetch 获取 Blob（令牌经 Authorization 头，由 fetch 覆写自动附加）
if (!getToken() || !trusted(wantAbs)) {
draftToast("下载失败：登录状态已失效，请重新登录后重试");
a.__hlDownloading = false;
return;
}
fetch(wantAbs, { credentials: "omit", cache: "no-store" })
.then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.blob(); })
.then(function (blob) {
var obj = makeObjUrl(blob);
draftTrigger(obj, filename);
setTimeout(function () { dropObjUrl(obj); }, 4000);   // 临时 URL 用后释放
})
.catch(function () { draftToast("下载失败，请重试"); })
.then(function () { a.__hlDownloading = false; });
}, true);
})(); /* END-V7-8080 */
