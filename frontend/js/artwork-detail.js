/* ============================================================
   作品详情页面（S12.3 / S12.3.1 / S12.3.2）
   - 读取 GET /api/artworks/{id}：公开作品所有人可看，非公开仅本人登录后可看
   - 监听登录状态（HeritageAuth.onChange）：退出、换号、会话失效时立即清除
     旧身份渲染的标题、简介、作者、图片地址、状态、时间、面包屑和页面标题
   - 身份变化时递增请求序号与 epoch，丢弃迟到的旧响应，避免 A→B→A 快速切换污染
   - 同身份普通通知（如额度刷新）不重复请求详情
   - 往返缓存（bfcache）：pagehide(persisted) 先清理私人内容；pageshow(persisted)
     立即清空并重新确认会话与作品状态（即使账号未变化也重新读取详情），
     会话复核未完成或网络异常期间不展示旧私人内容
   - 所有字段用 textContent 渲染，防止 XSS
   - 展示完整作品图片、标题、作者公开昵称、简介、时间、来源、AI 标识与返回入口
   ============================================================ */
(function () {
  "use strict";

  var DEFAULT_TITLE = "作品详情";
  var SITE_SUFFIX = " - AI非遗文化创作工坊";

  var state = {
    seq: 0,             // 请求序号：每次重新加载或身份变化递增，用来丢弃旧响应
    epoch: 0,           // 身份代次：每次身份变化递增，防止 A→B→A 后旧响应被误收
    id: null,
    loading: false,
    authResolved: false, // 是否已经拿到一次明确的登录/游客身份
    identity: null,      // 当前身份：authed:<id> / anonymous / unknown
    restorePending: false, // 是否正在等待缓存恢复后的会话复核结果
    rendered: null       // 当前页面是否正在展示某件作品（清除后为 null）
  };

  function $(selector) {
    return document.querySelector(selector);
  }

  function setText(selector, value) {
    var node = $(selector);
    if (node) node.textContent = value;
  }

  function parseId() {
    var params = new URLSearchParams(location.search);
    var raw = (params.get("id") || "").trim();
    return /^[1-9]\d{0,11}$/.test(raw) ? raw : null;
  }

  /* ---------- 登录身份 ---------- */

  // B-03：四态由 AppStore 统一暴露，页面只做订阅渲染
  function identityOf(auth) {
    var s = auth || {};
    var status = window.AppStore ? window.AppStore.get("status") : s.status;
    // AppStore 仍停在 loading 但 HeritageAuth 已经给出确定身份时，用后者兜底：
    // app-store.js 排在 auth.js 之前加载，靠轮询完成桥接，比 auth 自身的通知晚一步。
    // 不兜底的话，页面会在身份确认的那一刻读到 loading、之后再也等不到唤醒。
    if (status === "loading" && s.status && s.status !== "loading") status = s.status;
    if (s.status === "authed" && s.user && s.user.user_id !== undefined && s.user.user_id !== null) {
      return "authed:" + String(s.user.user_id);
    }
    if (status === "anonymous") return "anonymous";
    if (status === "unknown") return "unknown";
    return null; // loading：尚未确认身份，暂不发起详情请求
  }

  /* ---------- 页面状态切换与清理 ---------- */

  /**
   * 清除页面上所有作品字段，确保退出登录/换号/加载失败后不残留旧作品信息。
   * 返回页面初始的占位状态，不会留下旧标题、简介、作者或旧图片地址。
   */
  function clearFields() {
    state.rendered = null;
    setText("#detailTitle", DEFAULT_TITLE);
    setText("#detailAuthor", "—");
    setText("#detailDate", "—");
    setText("#detailSourceText", "—");
    var desc = $("#detailDescription");
    if (desc) {
      desc.textContent = "—";
      desc.classList.remove("is-empty");
    }
    var source = $("#detailSource");
    if (source) {
      source.textContent = "";
      source.className = "work-chip";
    }
    var status = $("#detailStatus");
    if (status) {
      status.textContent = "";
      status.className = "work-chip";
      status.hidden = true;
    }
    setText("[data-crumb]", DEFAULT_TITLE);
    // 移除图片地址并恢复 alt，避免继续请求或展示旧身份的作品图片
    var img = $("#detailImage");
    if (img) {
      img.removeAttribute("src");
      img.hidden = true;
      img.alt = "作品图片";
    }
    var fallback = $("#detailImageFallback");
    if (fallback) fallback.hidden = true;
    document.title = DEFAULT_TITLE + SITE_SUFFIX;
    // 同时清理错误区文本与重试按钮，防止旧错误信息残留
    setText("[data-error-title]", "作品无法查看");
    setText("[data-error-text]", "作品不存在或未公开。");
    var retry = $("#detailRetry");
    if (retry) retry.hidden = true;
  }

  // C-05：三态 DOM 保留，但加载态改用全站统一 detail 骨架
  function showLoading() {
    var loading = $("#detailLoading");
    var error = $("#detailError");
    var content = $("#detailContent");
    if (loading) {
      loading.hidden = false;
      window.HeritageStates.showLoading(loading, { layout: "detail", message: "正在加载作品…" });
    }
    if (error) error.hidden = true;
    if (content) content.hidden = true;
  }

  function showError(title, text, allowRetry) {
    // 先清空旧作品字段，保证任何错误状态都不残留私人内容
    clearFields();
    var loading = $("#detailLoading");
    var error = $("#detailError");
    var content = $("#detailContent");
    if (loading) loading.hidden = true;
    if (content) content.hidden = true;
    if (error) error.hidden = false;
    setText("[data-error-title]", title);
    setText("[data-error-text]", text);
    var retry = $("#detailRetry");
    if (retry) retry.hidden = !allowRetry;
    document.title = DEFAULT_TITLE + SITE_SUFFIX;
  }

  function showBlankLoading() {
    // 身份变化或缓存恢复时先清空旧内容并显示加载中，避免旧私人信息闪现
    state.seq += 1;
    state.loading = false;
    clearFields();
    showLoading();
  }

  function showAuthUnverified() {
    // 会话复核失败/未完成：宁可显示安全错误态，也不展示未经确认的私人详情
    showError("作品加载失败", "网络异常，暂时无法确认登录状态，请检查网络后重试。", true);
  }

  function refreshAuthForRestore() {
    // auth.js 的 refresh 自带并发保护，重复调用不会产生重复的 /api/auth/me 请求
    if (!window.HeritageAuth || typeof window.HeritageAuth.refresh !== "function") {
      state.restorePending = false;
      loadDetail();
      return;
    }
    try {
      window.HeritageAuth.refresh();
    } catch (err) {
      if (state.restorePending) {
        state.restorePending = false;
        state.identity = "unknown";
        state.epoch += 1;
        showAuthUnverified();
      }
    }
  }

  function beginCacheRestore() {
    // pageshow(persisted) 或人工恢复事件：立即清空缓存旧内容，再复核会话与作品状态
    state.restorePending = true;
    state.epoch += 1;
    showBlankLoading();
    refreshAuthForRestore();
  }

  function handlePageHide(event) {
    // 浏览器即将把页面放入往返缓存：先清理私人详情，避免旧快照被直接展示
    if (!event.persisted) return;
    state.restorePending = true;
    state.epoch += 1;
    state.seq += 1;
    state.loading = false;
    clearFields();
    showLoading();
  }

  /* ---------- 渲染作品 ---------- */

  function renderDetail(item) {
    var common = window.WorksCommon;
    if (!common) return;
    state.rendered = item;
    var isAi = !!item.is_ai_generated;
    var sourceChip = $("#detailSource");
    if (sourceChip) {
      sourceChip.textContent = common.sourceLabel(item.source);
      sourceChip.className = "work-chip" + (isAi ? " is-ai" : "");
    }

    var statusChip = $("#detailStatus");
    if (statusChip) {
      if (item.status && item.status !== "published") {
        statusChip.textContent = common.statusLabel(item.status);
        statusChip.className = "work-chip is-status-" + (/^[a-z_]+$/.test(item.status) ? item.status : "unknown");
        statusChip.hidden = false;
      } else {
        statusChip.textContent = "";
        statusChip.className = "work-chip";
        statusChip.hidden = true;
      }
    }

    var title = item.title || "未命名作品";
    setText("#detailTitle", title);
    setText("#detailAuthor", item.author || "非遗创作者");
    setText("#detailDate", common.formatDateTime(item.created_at));
    setText("#detailSourceText", common.sourceLabel(item.source) + (
      isAi ? "（由 AI 模型生成后发布）" : "（用户自行上传的图片）"));
    var desc = item.description || "";
    var descNode = $("#detailDescription");
    if (descNode) {
      if (desc) {
        descNode.textContent = desc;
        descNode.classList.remove("is-empty");
      } else {
        descNode.textContent = "作者暂未填写创作简介。";
        descNode.classList.add("is-empty");
      }
    }

    var img = $("#detailImage");
    var fallback = $("#detailImageFallback");
    if (img && fallback) {
      img.hidden = false;
      fallback.hidden = true;
      img.alt = title + " 的作品图片";
      if (common.isValidImageUrl(item.image_url)) {
        img.src = item.image_url;
        if (img.complete && img.naturalWidth === 0) {
          img.hidden = true;
          fallback.hidden = false;
        }
      } else {
        img.removeAttribute("src");
        img.hidden = true;
        fallback.hidden = false;
      }
    }
    document.title = title + " - 作品详情 - AI非遗文化创作工坊";
    setText("[data-crumb]", title);

    var loading = $("#detailLoading");
    var error = $("#detailError");
    var content = $("#detailContent");
    if (loading) loading.hidden = true;
    if (error) error.hidden = true;
    if (content) content.hidden = false;
  }

  /* ---------- 读取详情 ---------- */

  function loadDetail() {
    var common = window.WorksCommon;
    if (!common) return;
    state.id = parseId();
    if (!state.id) {
      state.seq += 1;
      showError("作品无法查看", "作品不存在或未公开。", false);
      return;
    }
    var requestIdentity = state.identity;
    var requestEpoch = state.epoch;
    var seq = ++state.seq;
    state.loading = true;
    state.rendered = null;
    clearFields();
    showLoading();
    apiRequest("/artworks/" + encodeURIComponent(state.id)).then(function (resp) {
      // 身份变化、重新加载或 A→B→A 切换后，迟到的旧响应一律丢弃
      if (seq !== state.seq || requestEpoch !== state.epoch ||
          requestIdentity !== state.identity) return;
      state.loading = false;
      var body = (resp && resp.data) || {};
      if (resp && resp.status === 200 && body.code === 0 && body.data) {
        renderDetail(body.data);
        return;
      }
      if (body.code === 40401 || (resp && resp.status === 404)) {
        showError("作品不存在或未公开", "该作品可能已被作者删除，或尚未公开。", false);
        return;
      }
      showError("作品加载失败", (body && body.message) || "暂时无法读取作品详情，请稍后重试。", true);
    }).catch(function () {
      if (seq !== state.seq || requestEpoch !== state.epoch ||
          requestIdentity !== state.identity) return;
      state.loading = false;
      showError("作品加载失败", "网络异常，暂时无法读取作品详情，请检查网络后重试。", true);
    });
  }

  /* ---------- 登录状态变化 ---------- */

  function handleAuth(auth) {
    var identity = identityOf(auth);

    // 首次确认登录/游客身份前，不发起详情请求（避免先以旧状态渲染私人内容）
    if (!state.authResolved) {
      if (identity === null) return;
      state.authResolved = true;
      state.identity = identity;
      state.epoch += 1;
      state.restorePending = false;
      if (identity === "unknown") {
        showAuthUnverified();
        return;
      }
      loadDetail();
      return;
    }

    // 刷新期间短暂回到 loading：不算身份变化
    if (identity === null) return;

    if (identity === state.identity) {
      // 普通身份通知/额度刷新：不重复请求详情
      if (!state.restorePending) return;
      // 缓存恢复：即使账号相同也必须重新核实作品状态并重新读取详情
      state.restorePending = false;
      state.epoch += 1;
      if (identity === "unknown") {
        showAuthUnverified();
        return;
      }
      showBlankLoading();
      loadDetail();
      return;
    }

    // 身份发生变化：递增代次、清空旧内容并使旧请求失效，再按新身份重新读取
    state.identity = identity;
    state.epoch += 1;
    state.restorePending = false;
    if (identity === "unknown") {
      showAuthUnverified();
      return;
    }
    showBlankLoading();
    loadDetail();
  }

  /* ---------- 启动 ---------- */

  function bindImageEvents() {
    var img = $("#detailImage");
    var fallback = $("#detailImageFallback");
    if (!img || !fallback) return;
    // 清理旧内容后若迟到事件仍到达，不能重新显示旧图片
    img.addEventListener("load", function () {
      if (!state.rendered) return;
      if (img.naturalWidth > 0) {
        img.hidden = false;
        fallback.hidden = true;
      } else {
        img.hidden = true;
        fallback.hidden = false;
      }
    });
    img.addEventListener("error", function () {
      if (!state.rendered) return;
      // F-03：详情图失败沿用全站语义占位（印章汉字 + 虚线边框）
      img.classList.add("hs-image-error");
      img.setAttribute("data-hs-image-state", "error");
      fallback.classList.add("hs-image-fallback");
      fallback.setAttribute("data-hs-state", "error");
      if (!fallback.querySelector(".hs-image-fallback__seal")) {
        var seal = document.createElement("span");
        seal.className = "hs-image-fallback__seal";
        seal.textContent = "遗";
        fallback.insertBefore(seal, fallback.firstChild);
      }
      img.hidden = true;
      fallback.hidden = false;
    });
  }

  function boot() {
    if (!window.WorksCommon) return;
    state.id = parseId();
    bindImageEvents();
    var retry = $("#detailRetry");
    if (retry) {
      retry.addEventListener("click", function () {
        // 会话复核失败时先重新确认身份；普通网络错误直接重试详情
        if (state.identity === "unknown" || state.restorePending) {
          state.restorePending = true;
          state.epoch += 1;
          showBlankLoading();
          refreshAuthForRestore();
          return;
        }
        loadDetail();
      });
    }
    if (window.HeritageAuth && typeof window.HeritageAuth.onChange === "function") {
      window.HeritageAuth.onChange(handleAuth);
      // AppStore 的 status 由 app-store.js 轮询桥接而来，比 HeritageAuth 自身的通知晚一步。
      // 只订阅 HeritageAuth 的话，身份确认那一刻读到的 AppStore 可能还是 loading，
      // identityOf 返回 null 后就再也没人唤醒页面，作品详情会永远停在「正在加载作品…」。
      // handleAuth 内部有 authResolved / identity 幂等保护，重复调用不会重复发请求。
      if (window.AppStore && typeof window.AppStore.subscribe === "function") {
        window.AppStore.subscribe(function () {
          handleAuth(window.HeritageAuth.getState());
        });
      }
      // 往返缓存：进入前清理，恢复时立即清理并复议会话、重新读取详情
      window.addEventListener("pagehide", handlePageHide);
      window.addEventListener("pageshow", function (event) {
        if (event.persisted) beginCacheRestore();
      });
      handleAuth(window.HeritageAuth.getState());
      return;
    }
    // 极端情况下缺少 auth.js 时仍允许读取公开详情
    loadDetail();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
