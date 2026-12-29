/* ============================================================
   我的作品页面（S12.3 / S12.3.1 / S12.3.2）
   - 仅登录后访问：登录状态由 auth.js 向服务端校验，页面不保存令牌
   - 只读取 GET /api/artworks/mine；归属完全由服务端会话决定
   - 支持查看状态、查看详情与删除本人作品（二次确认弹窗）
   - 退出登录 / 切换账号立即清空列表、弹窗和提示，丢弃旧账号迟到响应
   - 往返缓存（bfcache）：pagehide(persisted) 清理私人列表；pageshow(persisted)
     立即清空并隐藏列表，重新确认会话后再读取当前列表；复核未完成不显示旧数据
   ============================================================ */
(function () {
  "use strict";

  var PAGE_SIZE = 12;
  var DELETE_UNKNOWN_INCOMPLETE = "删除响应不完整，删除结果暂未确认；请刷新列表核对，系统不会自动重复删除。";
  var DELETE_UNKNOWN_NETWORK = "网络异常，删除结果暂未确认；请刷新页面核对，系统不会自动重复删除。";
  var state = {
    seq: 0,
    deleteSeq: 0,
    loading: false,
    loadedOnce: false,
    userKey: null,
    page: 1,
    initialPage: 1,
    total: 0,
    totalPages: 0,
    items: [],
    pendingDelete: null,
    deleting: false,
    lastDeleteFocus: null,
    restorePending: false
  };

  function $(selector) {
    return document.querySelector(selector);
  }

  function authState() {
    var auth = window.HeritageAuth;
    return auth && auth.getState ? auth.getState() : { status: "unknown", user: null };
  }

  function isAuthed() {
    return authState().status === "authed";
  }

  function currentUserKey() {
    var s = authState();
    if (!s || s.status !== "authed" || !s.user) return null;
    return String(s.user.user_id);
  }

  function parseUrlPage() {
    var params = window.UrlState.readParams();
    var raw = params.get("page") || "1";
    return /^[1-9]\d{0,5}$/.test(raw) ? parseInt(raw, 10) : 1;
  }

  // B-02：统一走 UrlState
  function syncUrl(mode) {
    window.UrlState.writeParams({ page: state.page > 1 ? String(state.page) : "" }, mode || "replace");
  }

  /* ---------- 登录守卫 ---------- */

  function hideGuard() {
    var guard = $("[data-myworks-guard]");
    if (guard) guard.hidden = true;
  }

  function showGuard(title, text, showLogin, showRefresh) {
    var guard = $("[data-myworks-guard]");
    if (!guard) return;
    $("[data-guard-title]").textContent = title;
    $("[data-guard-text]").textContent = text;
    var login = $("[data-guard-login]");
    var register = $("[data-guard-register]");
    var refresh = $("[data-guard-refresh]");
    if (login) {
      login.hidden = !showLogin;
      if (window.HeritageAuth) login.href = window.HeritageAuth.loginUrl();
    }
    if (register) {
      register.hidden = !showLogin;
      if (window.HeritageAuth) register.href = window.HeritageAuth.registerUrl();
    }
    if (refresh) refresh.hidden = !showRefresh;
    guard.hidden = false;
  }

  function showApp() {
    var app = $("[data-myworks-app]");
    if (app) app.hidden = false;
  }

  function hideApp() {
    var app = $("[data-myworks-app]");
    if (app) app.hidden = true;
  }

  /* ---------- 状态与渲染 ---------- */

  function setStatus(text, isError) {
    var node = $("[data-myworks-status]");
    if (!node) return;
    node.textContent = text || "";
    node.className = "myworks-status" + (isError ? " is-error" : "");
  }

  function setNotice(text, isError) {
    var node = $("[data-myworks-notice]");
    if (!node) return;
    node.textContent = text || "";
    node.className = "myworks-notice" + (isError ? " is-error" : "");
    node.hidden = !text;
  }

  function renderLoading() {
    var grid = $("[data-myworks-grid]");
    var pager = $("[data-myworks-pager]");
    if (window.HeritageStates) {
      window.HeritageStates.showLoading(grid, {
        layout: "cards",
        message: "正在加载我的作品…",
        count: 6
      });
    } else {
      grid.setAttribute("aria-busy", "true");
      grid.replaceChildren();
      window.HeritageStates.showState(grid, { type: "loading", title: "正在加载我的作品…" });
    }
    pager.replaceChildren();
    setStatus("正在加载我的作品…", false);
  }

  function renderError(message) {
    var grid = $("[data-myworks-grid]");
    window.HeritageStates.showError(grid, {
      title: "我的作品加载失败",
      description: message,
      illustration: "error",
      actions: [{ label: "重新加载", solid: true, onClick: loadMine }]
    });
    $("[data-myworks-pager]").replaceChildren();
    setStatus("加载失败，请稍后重试。", true);
  }

  function goPage(page) {
    if (state.loading) return;
    if (!page || page < 1) return;
    state.page = page;
    syncUrl();
    loadMine();
  }

  function renderPager(page, totalPages) {
    var pager = $("[data-myworks-pager]");
    pager.replaceChildren();
    if (totalPages <= 1) return;
    var common = window.WorksCommon;

    function step(label, target, disabled, attr) {
      var btn = common.el("button", "pager-step", label);
      btn.type = "button";
      btn.disabled = !!disabled;
      if (attr) btn.setAttribute(attr, "");
      btn.addEventListener("click", function () {
        if (!btn.disabled) goPage(target);
      });
      return btn;
    }

    pager.appendChild(step("上一页", page - 1, page <= 1, "data-my-page-prev"));
    var info = common.el("span", "pager-info", "第 " + page + " / " + totalPages + " 页");
    info.setAttribute("data-my-page-info", "");
    pager.appendChild(info);
    pager.appendChild(step("下一页", page + 1, page >= totalPages, "data-my-page-next"));
  }

  function renderMine(items, total, totalPages, page) {
    var grid = $("[data-myworks-grid]");
    var common = window.WorksCommon;
    grid.setAttribute("aria-busy", "false");
    grid.replaceChildren();
    if (!items.length) {
      if (total > 0 && totalPages > 0 && page > totalPages) {
        state.page = totalPages;
        syncUrl();
        loadMine();
        return;
      }
      window.HeritageStates.showEmpty(grid, {
        title: "你还没有发布作品",
        description: "可以上传自己的图片，或用 AI 创作后发布；发布后可在此查看状态与删除。",
        illustration: "artwork",
        actions: [
          { label: "上传作品", href: "upload.html", solid: true },
          { label: "AI 创作", href: "image-create.html" },
          { label: "去作品广场", href: "works.html" }
        ]
      });
      setStatus("共 0 件作品。", false);
      $("[data-myworks-pager]").replaceChildren();
      return;
    }
    items.forEach(function (item) {
      grid.appendChild(common.createWorkCard(item, {
        showStatus: true,
        showActions: true
      }));
    });
    var text = "共 " + total + " 件作品";
    if (totalPages > 1) text += " · 第 " + page + " / " + totalPages + " 页";
    setStatus(text, false);
    renderPager(page, totalPages);
  }

  function resetPrivateState() {
    state.seq += 1;
    state.deleteSeq += 1;   // 使退出/换号前发出的删除请求失效
    state.loading = false;
    state.items = [];
    state.total = 0;
    state.totalPages = 0;
    state.deleting = false;
    state.pendingDelete = null;
    var grid = $("[data-myworks-grid]");
    if (grid) {
      grid.setAttribute("aria-busy", "false");
      grid.replaceChildren();
    }
    var pager = $("[data-myworks-pager]");
    if (pager) pager.replaceChildren();
    setStatus("", false);
    setNotice("", false);
    closeDeleteDialog(true);
  }

  function showRestoringGuard() {
    hideApp();
    showGuard("正在确认登录状态…", "请稍候，正在检查当前登录会话。", false, false);
  }

  function clearForCacheRestore() {
    // 进入/离开往返缓存时先清空私人列表与弹窗，避免旧快照展示上一账号或旧列表
    state.restorePending = true;
    resetPrivateState();
    showRestoringGuard();
  }

  function beginCacheRestore() {
    clearForCacheRestore();
    if (!window.HeritageAuth || typeof window.HeritageAuth.refresh !== "function") {
      state.restorePending = false;
      showGuard("暂时无法确认登录状态", "请检查网络或点击下方按钮重试。", false, true);
      return;
    }
    try {
      window.HeritageAuth.refresh();
    } catch (err) {
      state.restorePending = false;
      state.userKey = null;
      hideApp();
      showGuard("暂时无法确认登录状态", "请检查网络或点击下方按钮重试。", false, true);
    }
  }

  function handlePageHide(event) {
    if (!event.persisted) return;
    clearForCacheRestore();
  }

  function loadMine() {
    var common = window.WorksCommon;
    if (!common) return;
    var key = currentUserKey();
    if (!key) return;
    var seq = ++state.seq;
    state.loading = true;
    renderLoading();
    var params = new URLSearchParams();
    params.set("page", String(state.page));
    params.set("page_size", String(PAGE_SIZE));
    apiRequest("/artworks/mine?" + params.toString()).then(function (resp) {
      if (seq !== state.seq || currentUserKey() !== key) return;
      state.loading = false;
      var body = (resp && resp.data) || {};
      if (resp && resp.status === 200 && body.code === 0 && body.data) {
        var data = body.data || {};
        var items = Array.isArray(data.items) ? data.items : [];
        var total = typeof data.total === "number" ? data.total : 0;
        var totalPages = typeof data.total_pages === "number" ? data.total_pages : 0;
        var page = typeof data.page === "number" && data.page > 0 ? data.page : state.page;
        state.total = total;
        state.totalPages = totalPages;
        state.items = items;
        if (total > 0 && totalPages > 0 && page > totalPages) {
          state.page = totalPages;
          syncUrl();
          loadMine();
          return;
        }
        state.page = page;
        renderMine(items, total, totalPages, page);
        return;
      }
      if (resp && (resp.status === 401 || body.code === 40101 || body.code === 40102)) {
        if (window.HeritageAuth) window.HeritageAuth.refresh();
        return;
      }
      renderError((body && body.message) || "暂时无法读取我的作品，请稍后重试。");
    }).catch(function () {
      if (seq !== state.seq || currentUserKey() !== key) return;
      state.loading = false;
      renderError("网络异常，我的作品暂时无法加载，请检查网络后重试。");
    });
  }

  /* ---------- 删除作品（二次确认） ---------- */

  function deleteError(message) {
    var node = $("[data-delete-error]");
    if (!node) return;
    node.textContent = message || "";
    node.hidden = !message;
  }

  function setDeleteRefreshVisible(visible) {
    var refresh = $("[data-delete-refresh]");
    if (refresh) refresh.hidden = !visible;
  }

  function syncDeleteButtons() {
    var confirm = $("[data-delete-confirm]");
    var cancel = $("[data-delete-cancel]");
    var refresh = $("[data-delete-refresh]");
    if (confirm) {
      confirm.disabled = state.deleting;
      confirm.textContent = state.deleting ? "正在删除…" : "确认删除";
    }
    if (cancel) cancel.disabled = state.deleting;
    if (refresh) refresh.disabled = state.deleting;
  }

  function resetDeleteDialogFields() {
    var titleNode = $("[data-delete-title]");
    if (titleNode) titleNode.textContent = "—";
    setDeleteRefreshVisible(false);
    deleteError("");
    syncDeleteButtons();
  }

  function isPlainObject(value) {
    return !!value && typeof value === "object" && !Array.isArray(value);
  }

  /**
   * 分类删除响应：success（明确成功）/ failure（明确失败）/ unknown（结果未知）。
   * - HTTP 200 但响应正文截断或不是合法 JSON → unknown（parseError）
   * - HTTP 200 且 code=0，但 deleted!==true、id 缺失或不匹配 → unknown
   * - 只有 code=0、deleted===true 且返回的作品 ID 与目标一致，才算明确成功
   * - 有明确业务错误码（40101/40301/40401 等）才算明确失败
   */
  function classifyDeleteResponse(resp, targetId) {
    if (!resp || resp.parseError) {
      return { kind: "unknown", message: DELETE_UNKNOWN_INCOMPLETE };
    }
    var body = resp.data;
    if (!isPlainObject(body)) {
      return { kind: "unknown", message: DELETE_UNKNOWN_INCOMPLETE };
    }
    var status = resp.status;
    var code = body.code;
    if (status === 200 && code === 0) {
      var data = body.data;
      var valid = isPlainObject(data) &&
        data.deleted === true &&
        Number.isInteger(data.id) &&
        data.id === Number(targetId);
      if (valid) return { kind: "success", id: data.id };
      return { kind: "unknown", message: DELETE_UNKNOWN_INCOMPLETE };
    }
    if (Number.isInteger(code) && code !== 0) {
      return {
        kind: "failure",
        status: status,
        code: code,
        message: typeof body.message === "string" ? body.message : ""
      };
    }
    // HTTP 200 缺少/异常 code，或非 200 且响应结构异常：不冒充成功也不误报明确失败
    return { kind: "unknown", message: DELETE_UNKNOWN_INCOMPLETE };
  }

  function openDeleteDialog(item) {
    var dialog = $("[data-delete-dialog]");
    if (!dialog || !item) return;
    state.pendingDelete = { id: item.id, title: item.title || "未命名作品" };
    state.lastDeleteFocus = document.activeElement;
    $("[data-delete-title]").textContent = state.pendingDelete.title;
    deleteError("");
    setDeleteRefreshVisible(false);
    state.deleting = false;
    syncDeleteButtons();
    if (typeof dialog.showModal === "function") {
      if (!dialog.open) dialog.showModal();
    } else {
      dialog.setAttribute("open", "");
    }
    var cancel = $("[data-delete-cancel]");
    if (cancel) cancel.focus();
  }

  function closeDeleteDialog(silent) {
    state.deleteSeq += 1;   // 关闭弹窗后，任何未返回的旧删除响应都不再影响页面
    var dialog = $("[data-delete-dialog]");
    if (dialog) {
      if (dialog.open && typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
    }
    state.pendingDelete = null;
    state.deleting = false;
    resetDeleteDialogFields();
    if (!silent && state.lastDeleteFocus && typeof state.lastDeleteFocus.focus === "function") {
      try {
        state.lastDeleteFocus.focus();
      } catch (err) {
        /* 元素已随列表刷新移除时忽略 */
      }
    }
    state.lastDeleteFocus = null;
  }

  function confirmDelete() {
    if (state.deleting || !state.pendingDelete) return;
    var target = state.pendingDelete;
    var key = currentUserKey();
    if (!key) return;
    var deleteSeq = ++state.deleteSeq;
    state.deleting = true;
    setDeleteRefreshVisible(false);
    syncDeleteButtons();
    deleteError("");
    apiRequest("/artworks/" + encodeURIComponent(String(target.id)), {
      method: "DELETE"
    }).then(function (resp) {
      // 旧请求隔离：弹窗关闭、退出/换号、或已发起新删除时，旧响应一律丢弃
      if (deleteSeq !== state.deleteSeq || currentUserKey() !== key ||
          !state.pendingDelete || String(state.pendingDelete.id) !== String(target.id)) return;
      var outcome = classifyDeleteResponse(resp, target.id);
      if (outcome.kind === "success") {
        state.deleting = false;
        closeDeleteDialog();
        setNotice("作品《" + target.title + "》已删除。", false);
        if (state.items.length <= 1 && state.page > 1) {
          state.page -= 1;
          syncUrl();
        }
        loadMine();
        return;
      }
      state.deleting = false;
      if (outcome.kind === "unknown") {
        // 结果未知：不按成功处理、不误报失败、不自动重试；保留弹窗并引导刷新核对
        deleteError(outcome.message);
        setDeleteRefreshVisible(true);
        syncDeleteButtons();
        return;
      }
      // 以下是服务端明确返回的业务失败
      if (outcome.status === 401 || outcome.code === 40101 || outcome.code === 40102) {
        closeDeleteDialog();
        if (window.HeritageAuth) window.HeritageAuth.refresh();
        return;
      }
      if (outcome.code === 40301 || outcome.code === 40401 ||
          outcome.status === 403 || outcome.status === 404) {
        closeDeleteDialog();
        setNotice(
          outcome.code === 40301 ? "无权删除该作品：该作品不属于当前账号。" : "作品不存在或已删除，列表已刷新。",
          outcome.code === 40301);
        loadMine();
        return;
      }
      deleteError(outcome.message || "作品删除失败，请稍后重试。");
      syncDeleteButtons();
    }).catch(function () {
      if (deleteSeq !== state.deleteSeq || currentUserKey() !== key ||
          !state.pendingDelete || String(state.pendingDelete.id) !== String(target.id)) return;
      state.deleting = false;
      deleteError(DELETE_UNKNOWN_NETWORK);
      setDeleteRefreshVisible(true);
      syncDeleteButtons();
    });
  }

  /* ---------- 登录状态同步 ---------- */

  function handleAuth(auth) {
    var status = auth && auth.status ? auth.status : "unknown";
    var key = currentUserKey();
    if (status === "authed" && key) {
      var restore = state.restorePending;
      if (state.userKey !== key) {
        resetPrivateState();
        state.restorePending = false;
        state.userKey = key;
        state.page = state.loadedOnce ? 1 : state.initialPage;
        state.loadedOnce = true;
        syncUrl();
        hideGuard();
        showApp();
        loadMine();
        return;
      }
      // 同一账号的普通通知/额度刷新不重复加载；缓存恢复时即使账号相同也刷新列表
      state.restorePending = false;
      hideGuard();
      showApp();
      if (restore) {
        var restoredPage = parseUrlPage();
        if (restoredPage !== state.page) {
          state.page = restoredPage;
          syncUrl();
        }
        loadMine();
      }
      return;
    }
    if (status === "loading") {
      if (state.restorePending) {
        showRestoringGuard();
        return;
      }
      if (state.userKey) return;
      resetPrivateState();
      state.userKey = null;
      hideApp();
      showGuard("正在确认登录状态…", "请稍候，正在检查当前登录会话。", false, false);
      return;
    }
    state.restorePending = false;
    if (status === "anonymous") {
      resetPrivateState();
      state.userKey = null;
      hideApp();
      showGuard("请先登录", "登录后可查看并管理自己发布的作品，并查看作品当前状态。", true, false);
      return;
    }
    resetPrivateState();
    state.userKey = null;
    hideApp();
    showGuard("暂时无法确认登录状态", "请检查网络或点击下方按钮重试。", false, true);
  }

  function boot() {
    if (!window.WorksCommon || !window.HeritageAuth) return;
    state.initialPage = parseUrlPage();
    state.page = state.initialPage;

    var grid = $("[data-myworks-grid]");
    if (grid) {
      grid.addEventListener("click", function (event) {
        var target = event.target;
        var btn = target && target.closest ? target.closest("[data-delete-id]") : null;
        if (!btn) return;
        var id = String(btn.getAttribute("data-delete-id"));
        var found = state.items.filter(function (it) { return String(it.id) === id; })[0];
        if (found) openDeleteDialog(found);
      });
    }

    var dialog = $("[data-delete-dialog]");
    if (dialog) {
      dialog.addEventListener("cancel", function (event) {
        if (state.deleting) {
          event.preventDefault();
          return;
        }
        state.pendingDelete = null;
      });
      dialog.addEventListener("close", function () {
        state.pendingDelete = null;
        state.deleting = false;
        resetDeleteDialogFields();
      });
      dialog.addEventListener("click", function (event) {
        if (event.target === dialog && !state.deleting) closeDeleteDialog();
      });
    }
    var cancel = $("[data-delete-cancel]");
    if (cancel) cancel.addEventListener("click", function () { if (!state.deleting) closeDeleteDialog(); });
    var confirm = $("[data-delete-confirm]");
    if (confirm) confirm.addEventListener("click", confirmDelete);
    var refreshList = $("[data-delete-refresh]");
    if (refreshList) {
      refreshList.addEventListener("click", function () {
        if (state.deleting) return;
        closeDeleteDialog();
        setNotice("", false);
        loadMine();
      });
    }

    var refresh = $("[data-guard-refresh]");
    if (refresh) {
      refresh.addEventListener("click", function () {
        if (window.HeritageAuth) window.HeritageAuth.refresh();
      });
    }

    window.HeritageAuth.onChange(handleAuth);
    window.addEventListener("pagehide", handlePageHide);
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) beginCacheRestore();
    });
    window.UrlState.onPopState(function () {
      if (state.restorePending || !isAuthed()) return;
      var targetPage = parseUrlPage();
      // 缓存恢复/后退已由 pageshow 负责重载；同一页地址不重复请求
      if (targetPage === state.page) return;
      state.page = targetPage;
      loadMine();
    });
    handleAuth(window.HeritageAuth.getState());
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
