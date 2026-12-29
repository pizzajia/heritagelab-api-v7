/* ============================================================
   管理后台公共 UI 组件（S12.4 第五阶段）
   - 统一侧边栏/顶部栏/面包屑/移动端抽屉
   - 加载、空状态、错误重试、分页、确认弹窗、Toast、身份栅栏
   - 所有服务端数据只用 textContent / DOM 节点安全渲染，禁止 innerHTML
   - 不保存任何管理员信息或业务数据到浏览器存储
   ============================================================ */
(function () {
  "use strict";

  /* O-04：图标表唯一来源为共享 js/icons.js（window.UIIcons）；
     icon() 只负责 <use> 包装与尺寸，统一 stroke-width=1.8 / viewBox=0 0 24 24。 */
  function icon(name, size) {
    if (window.UIIcons) return window.UIIcons.use(name, size);
    return document.createElement("span");
  }

  // A-04：委托 window.UI（dom-utils.js），保留 AdminCommon.el/clear 兼容门面
  function el(tag, className, text) {
    return window.UI.el(tag, className, text);
  }

  function clear(node) {
    return window.UI.clear(node);
  }

  function $(id) {
    return document.getElementById(id);
  }

  function formatDateTime(value) {
    return window.UI.formatDateTime(value);
  }

  function formatNumber(value) {
    var n = Number(value);
    if (!Number.isFinite(n)) return "—";
    return Math.trunc(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function formatBytes(bytes) {
    var n = Number(bytes);
    if (!Number.isFinite(n) || n < 0) return "—";
    if (n < 1024) return Math.trunc(n) + " B";
    var units = ["KB", "MB", "GB", "TB"];
    var value = n;
    var idx = -1;
    while (value >= 1024 && idx < units.length - 1) {
      value = value / 1024;
      idx++;
    }
    var digits = value >= 100 ? 0 : value >= 10 ? 1 : 2;
    return value.toFixed(digits) + " " + units[idx];
  }

  function parsePositiveInt(raw, maxDigits) {
    if (typeof raw !== "string") return null;
    var limit = maxDigits || 12;
    if (!/^[1-9]\d*$/.test(raw) || raw.length > limit) return null;
    var value = Number(raw);
    if (!Number.isSafeInteger(value) || value < 1) return null;
    return value;
  }

  /* A-06：标签映射已抽到 admin-labels.js，此处仅保留兼容门面 */
  var Labels = window.AdminLabels;
  function actionLabel(v) { return Labels.actionLabel(v); }
  function targetLabel(v) { return Labels.targetLabel(v); }
  function artworkStatusLabel(v) { return Labels.artworkStatusLabel(v); }
  function artworkSourceLabel(v) { return Labels.artworkSourceLabel(v); }
  function artworkActionLabel(v) { return Labels.artworkActionLabel(v); }
  function aiFeatureLabel(v) { return Labels.aiFeatureLabel(v); }
  function aiStatusLabel(v) { return Labels.aiStatusLabel(v); }
  function cleanupReasonLabel(v) { return Labels.cleanupReasonLabel(v); }
  function roleLabel(v) { return Labels.roleLabel(v); }
  function statusLabel(v) { return Labels.statusLabel(v); }
  function resultLabel(v) { return Labels.resultLabel(v); }
  function failureLabel(v) { return Labels.failureLabel(v); }
  function permissionReason(v) { return Labels.permissionReason(v); }
  function heritageDraftLabel(v) { return Labels.heritageDraftLabel(v); }
  function heritageReviewLabel(v) { return Labels.heritageReviewLabel(v); }
  function heritageLicenseLabel(v) { return Labels.heritageLicenseLabel(v); }
  function heritageCoverLabel(v) { return Labels.heritageCoverLabel(v); }
  function heritageSourceTypeLabel(v) { return Labels.heritageSourceTypeLabel(v); }
  function heritageLicenseStatusLabel(v) { return Labels.heritageLicenseStatusLabel(v); }
  function heritageReviewResultLabel(v) { return Labels.heritageReviewResultLabel(v); }
  function heritageFieldLabel(v) { return Labels.heritageFieldLabel(v); }
  function shortDigest(v) { return Labels.shortDigest(v); }
  function badge(text, variant) { return Labels.badge(text, variant); }

  /* ---------- 侧边栏 / 顶部栏 / 抽屉 ---------- */

  var drawerBound = false;

  function setDrawer(shell, open, focusBack) {
    var menuBtn = $("menuBtn");
    var overlay = $("sidebarOverlay");
    var sidebar = $("adminSidebar");
    if (!shell || !menuBtn || !sidebar) return;
    shell.classList.toggle("nav-open", !!open);
    document.body.classList.toggle("nav-drawer-open", !!open);
    menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
    menuBtn.setAttribute("aria-label", open ? "关闭后台导航" : "打开后台导航");
    if (overlay) overlay.hidden = !open;
    if (open) {
      var first = sidebar.querySelector(".nav-item");
      if (first) first.focus();
    } else if (focusBack) {
      menuBtn.focus();
    }
  }

  function bindDrawer() {
    if (drawerBound) return;
    var shell = $("adminShell");
    var menuBtn = $("menuBtn");
    var overlay = $("sidebarOverlay");
    var sidebar = $("adminSidebar");
    if (!shell || !menuBtn || !sidebar) return;
    drawerBound = true;

    menuBtn.addEventListener("click", function () {
      setDrawer(shell, !shell.classList.contains("nav-open"), false);
    });
    if (overlay) {
      overlay.addEventListener("click", function () {
        setDrawer(shell, false, true);
      });
    }
    sidebar.querySelectorAll(".nav-item").forEach(function (link) {
      link.addEventListener("click", function () {
        if (shell.classList.contains("nav-open")) setDrawer(shell, false, false);
      });
    });
    document.addEventListener("keydown", function (event) {
      if (!shell.classList.contains("nav-open")) return;
      if (event.key === "Escape") {
        event.preventDefault();
        setDrawer(shell, false, true);
        return;
      }
      if (event.key === "Tab") {
        // 抽屉打开时把焦点限制在侧边栏内
        var focusables = sidebar.querySelectorAll('a[href], button:not([disabled])');
        if (!focusables.length) return;
        var first = focusables[0];
        var last = focusables[focusables.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    });
    // I-01 / I-03：抽屉收起与「表格 ↔ 移动卡片」使用同一 md 断点
    var md = (window.HeritageRoutes && window.HeritageRoutes.breakpoints.md) || 1024;
    window.addEventListener("resize", function () {
      if (window.innerWidth > md && shell.classList.contains("nav-open")) {
        setDrawer(shell, false, false);
      }
    });
  }

  function initShell(config) {
    config = config || {};
    var shell = $("adminShell");
    if (!shell) return;

    var navKey = config.navKey || shell.getAttribute("data-page") || "";
    document.querySelectorAll("[data-nav]").forEach(function (link) {
      var active = link.getAttribute("data-nav") === navKey;
      link.classList.toggle("is-active", active);
      if (active) {
        link.setAttribute("aria-current", "page");
      } else {
        link.removeAttribute("aria-current");
      }
    });

    if (config.pageTitle) {
      var title = $("pageTitle");
      if (title) title.textContent = config.pageTitle;
      var topTitle = $("topbarTitle");
      if (topTitle) topTitle.textContent = config.pageTitle;
      document.title = config.pageTitle + " - AI非遗文化创作工坊 · 管理后台";
    }

    var crumb = $("breadcrumb");
    if (crumb) {
      clear(crumb);
      var items = config.breadcrumb || [];
      items.forEach(function (item, index) {
        if (index > 0) {
          var sep = el("span", "crumb-sep", "/");
          sep.setAttribute("aria-hidden", "true");
          crumb.appendChild(sep);
        }
        if (item.href) {
          var link = el("a", "", item.label);
          link.href = item.href;
          crumb.appendChild(link);
        } else {
          var span = el("span", "crumb-current", item.label);
          span.setAttribute("aria-current", "page");
          crumb.appendChild(span);
        }
      });
    }

    bindDrawer();
    initResponsiveTables();

    var logoutBtn = $("logoutBtn");
    if (logoutBtn && !logoutBtn.getAttribute("data-bound")) {
      logoutBtn.setAttribute("data-bound", "1");
      logoutBtn.addEventListener("click", function () {
        if (window.AdminAuth) window.AdminAuth.logout();
      });
    }
  }

  /* I-03：桌面表格与移动卡片使用唯一 sm 断点（768），两套 DOM 不能同时被读屏/聚焦。
     MutationObserver 兜住列表页异步渲染后新插入的表格与卡片。 */
  var TABLE_DESKTOP = ".desktop-table, #adminShell[data-page='submissions'] .table-wrap";
  var TABLE_MOBILE = ".mobile-cards, .sub-card-list";
  function syncResponsiveTables() {
    var sm = (window.HeritageRoutes && window.HeritageRoutes.breakpoints.sm) || 768;
    var narrow = window.matchMedia("(max-width: " + sm + "px)").matches;
    function mark(selector, hidden) {
      Array.prototype.forEach.call(document.querySelectorAll(selector), function (node) {
        if (hidden) {
          node.setAttribute("aria-hidden", "true");
          node.setAttribute("inert", "");
        } else {
          node.removeAttribute("aria-hidden");
          node.removeAttribute("inert");
        }
      });
    }
    mark(TABLE_DESKTOP, narrow);
    mark(TABLE_MOBILE, !narrow);
  }
  function initResponsiveTables() {
    var sm = (window.HeritageRoutes && window.HeritageRoutes.breakpoints.sm) || 768;
    var mq = window.matchMedia("(max-width: " + sm + "px)");
    var onMq = function () { syncResponsiveTables(); };
    if (mq.addEventListener) mq.addEventListener("change", onMq);
    else if (mq.addListener) mq.addListener(onMq);
    syncResponsiveTables();
    if (window.MutationObserver) {
      var observer = new MutationObserver(function () { syncResponsiveTables(); });
      observer.observe(document.documentElement, { subtree: true, childList: true });
    }
  }

  /* ---------- 管理员身份展示 ---------- */

  function renderIdentity(admin) {
    var box = $("adminIdentity");
    if (!box || !admin) return;
    var nickname = admin.nickname || admin.username || "管理员";
    var nickEl = $("adminNickname");
    var metaEl = $("adminMeta");
    var avatarEl = $("adminAvatar");
    if (nickEl) nickEl.textContent = nickname;
    if (metaEl) metaEl.textContent = "@" + (admin.username || "") + " · 管理员";
    if (avatarEl) {
      var chars = Array.from(nickname);
      avatarEl.textContent = chars.length ? chars[0] : "管";
    }
    box.hidden = false;
  }

  function hideIdentity() {
    var box = $("adminIdentity");
    var nickEl = $("adminNickname");
    var metaEl = $("adminMeta");
    var avatarEl = $("adminAvatar");
    if (nickEl) nickEl.textContent = "";
    if (metaEl) metaEl.textContent = "";
    if (avatarEl) avatarEl.textContent = "";
    if (box) box.hidden = true;
  }

  /* ---------- 身份栅栏（阻止展示残留私人数据） ---------- */

  function showGate(options) {
    options = options || {};
    var gate = $("authGate");
    var shell = $("adminShell");
    if (!gate) return;
    clear(gate);
    var panel = el("div", "gate-panel");
    panel.setAttribute("role", "document");
    panel.setAttribute("tabindex", "-1");

    var iconWrap = el("div", "gate-icon gate-icon-" + (options.type || "unknown"));
    iconWrap.appendChild(icon(
      options.type === "forbidden" ? "lock"
        : options.type === "unavailable" ? "alert"
          : options.type === "loading" ? "shield" : "alert", 28));
    panel.appendChild(iconWrap);

    var title = el("h2", "gate-title", options.title || "提示");
    title.id = "authGateTitle";
    panel.appendChild(title);

    if (options.message) {
      panel.appendChild(el("p", "gate-message", options.message));
    }

    if (options.type === "loading") {
      var loading = el("div", "gate-loading");
      loading.appendChild(el("span", "spinner"));
      loading.appendChild(el("span", "", options.loadingText || "正在确认登录状态…"));
      panel.appendChild(loading);
    }

    var actions = options.actions || [];
    if (actions.length) {
      var actionBox = el("div", "gate-actions");
      actions.forEach(function (item) {
        if (item.href) {
          var link = el("a", "btn " + (item.variant || "btn-secondary"), item.label);
          link.href = item.href;
          actionBox.appendChild(link);
        } else {
          var btn = el("button", "btn " + (item.variant || "btn-primary"), item.label);
          btn.type = "button";
          if (item.onClick) btn.addEventListener("click", item.onClick);
          actionBox.appendChild(btn);
        }
      });
      panel.appendChild(actionBox);
    }

    gate.appendChild(panel);
    // D-06 / J-08：原生 <dialog> 自带 top-layer、backdrop、Esc 与焦点约束，
    // 不再手搓 role="alertdialog" + inert
    if (typeof gate.showModal === "function") {
      if (!gate.open) gate.showModal();
    } else {
      gate.setAttribute("open", "");
      gate.setAttribute("aria-modal", "true");
      if (shell) shell.setAttribute("inert", "");
    }
    // 禁止 Esc / 点击遮罩关闭身份栅栏，避免未确认会话时露出私人数据
    gate.oncancel = function (event) { event.preventDefault(); };
    gate.onclick = function (event) { if (event.target === gate) event.preventDefault(); };
    if (options.type !== "loading") {
      window.setTimeout(function () { panel.focus(); }, 0);
    }
  }

  function hideGate() {
    var gate = $("authGate");
    var shell = $("adminShell");
    if (gate) {
      if (gate.open && typeof gate.close === "function") gate.close();
      gate.removeAttribute("open");
      clear(gate);
    }
    if (shell) shell.removeAttribute("inert");
  }

  /* A-06：反馈层与分页组件已抽到独立模块，此处仅保留兼容门面 */
  function showToast(message, type, duration) { return window.AdminFeedback.showToast(message, type, duration); }
  function clearToasts() { return window.AdminFeedback.clearToasts(); }
  function showLoading(container, options) { return window.AdminFeedback.showLoading(container, options); }
  function showError(container, message, onRetry, options) { return window.AdminFeedback.showError(container, message, onRetry, options); }
  function showEmpty(container, title, description, actionLabel, onAction) { return window.AdminFeedback.showEmpty(container, title, description, actionLabel, onAction); }

  /* H-01：表格列对齐声明。numericIdx 为数值/时间列下标，自动给 th 加 .num；
     numericCell() 生成右对齐等宽数字单元格，供各列表页复用。 */
  function tableHead(labels, numericIdx) {
    var thead = document.createElement("thead");
    var row = document.createElement("tr");
    var numeric = numericIdx || [];
    labels.forEach(function (label, index) {
      var th = el("th", numeric.indexOf(index) >= 0 ? "num" : "", label);
      th.scope = "col";
      row.appendChild(th);
    });
    thead.appendChild(row);
    return thead;
  }
  function numericCell(text, extraClass) {
    return el("td", "cell-num " + (extraClass || ""), text);
  }

  /* F-06：卡片/面板内局部空态统一组件（图标 + 说明 + 可选行动 + 最小高度居中）。
     返回可 appendChild / return 的宿主节点，保持既有调用点结构不变。 */
  function inlineEmpty(text, options) {
    var host = el("div", "hs-inline-empty-host");
    var config = Object.assign({ text: text || "暂无数据" }, options || {});
    if (window.HeritageStates && window.HeritageStates.renderInlineEmpty) {
      window.HeritageStates.renderInlineEmpty(host, config);
    } else {
      host.appendChild(el("p", "record-empty", config.text));
    }
    return host;
  }
  function recordEmpty(text, options) { return inlineEmpty(text, Object.assign({ illustration: "record" }, options || {})); }
  function panelEmpty(text, options) { return inlineEmpty(text, Object.assign({ illustration: "list" }, options || {})); }
  function renderPagination(container, options) { return window.AdminTable.renderPagination(container, options); }

  /* ---------- 确认弹窗（原生 dialog + 焦点管理） ---------- */

  var modalState = { busy: false, options: null, lastFocus: null, token: 0 };

  function ensureModal() {
    var modal = $("adminModal");
    if (!modal) {
      modal = document.createElement("dialog");
      modal.id = "adminModal";
      modal.className = "admin-modal";
      modal.setAttribute("aria-labelledby", "adminModalTitle");
      document.body.appendChild(modal);
    }
    return modal;
  }

  function closeModal(force, skipFocusRestore) {
    var modal = $("adminModal");
    if (!modal) return;
    if (modalState.busy && !force) return;
    var lastFocus = modalState.lastFocus;
    modalState.busy = false;
    modalState.options = null;
    modalState.lastFocus = null;
    modalState.token++;
    if (modal.open) {
      try { modal.close(); } catch (err) { /* 忽略 */ }
    }
    clear(modal);
    modal.removeAttribute("aria-busy");
    if (!skipFocusRestore && lastFocus && document.contains(lastFocus)
        && typeof lastFocus.focus === "function") {
      try { lastFocus.focus(); } catch (err) { /* 忽略 */ }
    }
  }

  /* J-06：含录入表单 / reasonRequired / 已有录入内容的 Dialog
     必须显式禁用点击遮罩关闭与 Esc 手滑退出，并拦截脏数据丢失。 */
  function bindCloseGuards(modal, blockBackdrop, dirtyGetter) {
    modal.oncancel = function (event) {
      event.preventDefault();
      if (modalState.busy || blockBackdrop) return;
      if (typeof dirtyGetter === "function" && dirtyGetter()) return;
      closeModal(false);
    };
    modal.onclick = function (event) {
      if (event.target !== modal || modalState.busy || blockBackdrop) return;
      if (typeof dirtyGetter === "function" && dirtyGetter()) return;
      closeModal(false);
    };
  }

  function openConfirmModal(options) {
    options = options || {};
    closeModal(true, true);
    var modal = ensureModal();
    modal.className = "admin-modal";
    var token = modalState.token;
    modalState.options = options;
    modalState.lastFocus = document.activeElement;

    var head = el("div", "modal-head");
    var title = el("h2", "modal-title", options.title || "请确认操作");
    title.id = "adminModalTitle";
    head.appendChild(title);
    var closeBtn = el("button", "modal-close");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "关闭弹窗");
    closeBtn.appendChild(icon("close", 20));
    closeBtn.addEventListener("click", function () { closeModal(false); });
    head.appendChild(closeBtn);
    modal.appendChild(head);

    var body = el("div", "modal-body");
    if (options.subtitle) {
      body.appendChild(el("p", "modal-subtitle", options.subtitle));
    }

    if (options.rows && options.rows.length) {
      var targetBox = el("div", "modal-target");
      options.rows.forEach(function (row) {
        var line = el("div", "modal-row");
        line.appendChild(el("span", "modal-row-label", row.label));
        line.appendChild(el("strong", "modal-row-value", row.value));
        targetBox.appendChild(line);
      });
      body.appendChild(targetBox);
    }

    if (options.impact) {
      var impact = el("div", "modal-impact");
      var impactIcon = el("span", "modal-impact-icon");
      impactIcon.appendChild(icon("alert", 18));
      impact.appendChild(impactIcon);
      var impactText = el("div", "modal-impact-text");
      var lines = Array.isArray(options.impact) ? options.impact : [options.impact];
      lines.forEach(function (lineText) {
        impactText.appendChild(el("p", "", lineText));
      });
      impact.appendChild(impactText);
      body.appendChild(impact);
    }

    var textarea = null;
    var counter = null;
    var reasonError = null;

    if (options.reasonRequired) {
      var field = el("div", "field modal-reason-field");
      var label = el("label", "", options.reasonLabel || "操作原因");
      label.setAttribute("for", "adminModalReason");
      field.appendChild(label);
      textarea = document.createElement("textarea");
      textarea.id = "adminModalReason";
      textarea.rows = 4;
      textarea.maxLength = 200;
      textarea.placeholder = options.reasonPlaceholder || "请填写 2–200 个字符的操作原因";
      textarea.setAttribute("aria-describedby", "adminModalReasonHint adminModalReasonError");
      field.appendChild(textarea);

      var meta = el("div", "field-meta");
      var hint = el("span", "hint", "原因长度 2–200 个字符，将写入操作审计日志。");
      hint.id = "adminModalReasonHint";
      meta.appendChild(hint);
      counter = el("span", "char-counter", "0 / 200");
      meta.appendChild(counter);
      field.appendChild(meta);

      reasonError = el("p", "field-error");
      reasonError.id = "adminModalReasonError";
      reasonError.setAttribute("role", "alert");
      reasonError.hidden = true;
      field.appendChild(reasonError);
      body.appendChild(field);
    }

    modal.appendChild(body);

    var foot = el("div", "modal-foot");
    var cancelBtn = el("button", "btn btn-secondary", options.cancelLabel || "取消");
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", function () { closeModal(false); });
    foot.appendChild(cancelBtn);

    var confirmBtn = el("button", "btn " + (options.confirmVariant === "danger" ? "btn-danger" : "btn-primary"),
      options.confirmLabel || "确认");
    confirmBtn.type = "button";
    confirmBtn.disabled = !!options.reasonRequired;
    foot.appendChild(confirmBtn);
    modal.appendChild(foot);

    function reasonLength() {
      if (!textarea) return 0;
      return Array.from(textarea.value.trim()).length;
    }

    function updateReasonState() {
      if (!textarea) return;
      var len = reasonLength();
      if (counter) counter.textContent = len + " / 200";
      confirmBtn.disabled = modalState.busy || len < 2 || len > 200;
      if (reasonError && !reasonError.hidden && len >= 2 && len <= 200) {
        reasonError.hidden = true;
        reasonError.textContent = "";
        textarea.removeAttribute("aria-invalid");
      }
    }

    function setBusy(flag) {
      if (token !== modalState.token) return;
      modalState.busy = !!flag;
      if (flag) {
        modal.setAttribute("aria-busy", "true");
      } else {
        modal.removeAttribute("aria-busy");
      }
      cancelBtn.disabled = !!flag;
      closeBtn.disabled = !!flag;
      confirmBtn.disabled = !!flag || (options.reasonRequired && (reasonLength() < 2 || reasonLength() > 200));
      confirmBtn.textContent = flag ? "提交中…" : (options.confirmLabel || "确认");
      if (flag) confirmBtn.setAttribute("aria-busy", "true");
      else confirmBtn.removeAttribute("aria-busy");
      if (textarea) textarea.disabled = !!flag;
      if (!flag) updateReasonState();
    }

    function setError(message) {
      if (token !== modalState.token) return;
      if (!reasonError) {
        // 没有原因输入框时也给出可见错误提示
        var errBox = modal.querySelector(".modal-submit-error");
        if (!errBox) {
          errBox = el("p", "field-error modal-submit-error");
          errBox.setAttribute("role", "alert");
          body.appendChild(errBox);
        }
        errBox.textContent = message || "";
        errBox.hidden = !message;
        return;
      }
      reasonError.textContent = message || "";
      reasonError.hidden = !message;
      if (message && textarea) textarea.setAttribute("aria-invalid", "true");
      else if (textarea) textarea.removeAttribute("aria-invalid");
    }

    var helpers = { setBusy: setBusy, setError: setError, close: function () { closeModal(true); } };

    confirmBtn.addEventListener("click", function () {
      if (modalState.busy || token !== modalState.token) return;
      var reason = "";
      if (textarea) {
        reason = textarea.value.trim();
        var len = Array.from(reason).length;
        if (len < 2 || len > 200) {
          setError("请填写 2–200 个字符的操作原因。");
          textarea.focus();
          return;
        }
      }
      if (typeof options.onConfirm === "function") {
        options.onConfirm(reason, helpers);
      }
    });

    if (textarea) {
      textarea.addEventListener("input", updateReasonState);
    }

    // J-06：reasonRequired 弹窗禁用遮罩关闭；已录入原因时 Esc 同样拦截
    bindCloseGuards(modal, !!options.reasonRequired, function () {
      return textarea ? !!textarea.value.trim() : false;
    });
    modal.onkeydown = function (event) {
      if (event.key !== "Tab") return;
      var focusables = modal.querySelectorAll(
        'button:not([disabled]), a[href], textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])');
      if (!focusables.length) return;
      var first = focusables[0];
      var last = focusables[focusables.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    modal.showModal();
    // 默认焦点放在“取消”，避免误触危险操作
    window.setTimeout(function () {
      if (token !== modalState.token) return;
      cancelBtn.focus();
    }, 0);
  }

  /* ---------- 通用表单弹窗（资料管理：来源/授权/审核/发布/备份等） ---------- */

  function openFormModal(options) {
    options = options || {};
    closeModal(true, true);
    var modal = ensureModal();
    modal.className = "admin-modal" + (options.wide ? " admin-modal-wide" : "");
    var token = modalState.token;
    modalState.options = options;
    modalState.lastFocus = document.activeElement;

    var head = el("div", "modal-head");
    var title = el("h2", "modal-title", options.title || "请填写");
    title.id = "adminModalTitle";
    head.appendChild(title);
    var closeBtn = el("button", "modal-close");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "关闭弹窗");
    closeBtn.appendChild(icon("close", 20));
    head.appendChild(closeBtn);
    modal.appendChild(head);

    var body = el("div", "modal-body");
    if (options.subtitle) body.appendChild(el("p", "modal-subtitle", options.subtitle));

    if (options.rows && options.rows.length) {
      var targetBox = el("div", "modal-target");
      options.rows.forEach(function (row) {
        var line = el("div", "modal-row");
        line.appendChild(el("span", "modal-row-label", row.label));
        line.appendChild(el("strong", "modal-row-value", row.value));
        targetBox.appendChild(line);
      });
      body.appendChild(targetBox);
    }

    if (options.impact) {
      var impact = el("div", "modal-impact");
      var impactIcon = el("span", "modal-impact-icon");
      impactIcon.appendChild(icon("alert", 18));
      impact.appendChild(impactIcon);
      var impactText = el("div", "modal-impact-text");
      var lines = Array.isArray(options.impact) ? options.impact : [options.impact];
      lines.forEach(function (lineText) { impactText.appendChild(el("p", "", lineText)); });
      impact.appendChild(impactText);
      body.appendChild(impact);
    }

    var inputs = {};
    var fieldsWrap = el("div", "modal-fields");
    (options.fields || []).forEach(function (field, index) {
      var wrap = el("div", "field modal-field" + (field.full ? " modal-field-full" : ""));
      var controlId = "adminModalField" + index;
      var label = el("label", "", field.label || "");
      label.setAttribute("for", controlId);
      wrap.appendChild(label);

      var control;
      if (field.type === "textarea") {
        control = document.createElement("textarea");
        control.rows = field.rows || 3;
        if (field.maxLength) control.maxLength = field.maxLength;
      } else if (field.type === "select") {
        control = document.createElement("select");
        (field.options || []).forEach(function (opt) {
          var option = document.createElement("option");
          option.value = String(opt.value);
          option.textContent = opt.label;
          control.appendChild(option);
        });
      } else if (field.type === "checkboxes") {
        control = el("div", "modal-checkbox-group");
        var selected = (field.value || []).map(String);
        (field.options || []).forEach(function (opt) {
          var checkLabel = el("label", "modal-check");
          var check = document.createElement("input");
          check.type = "checkbox";
          check.value = String(opt.value);
          if (selected.indexOf(String(opt.value)) >= 0) check.checked = true;
          checkLabel.appendChild(check);
          checkLabel.appendChild(el("span", "", opt.label));
          control.appendChild(checkLabel);
        });
        if (!(field.options || []).length) {
          control.appendChild(el("p", "hint", field.emptyText || "暂无可选项。"));
        }
      } else if (field.type === "checkbox") {
        control = document.createElement("label");
        control.className = "modal-check modal-check-single";
        var single = document.createElement("input");
        single.type = "checkbox";
        single.id = controlId;
        single.checked = !!field.value;
        control.appendChild(single);
        control.appendChild(el("span", "", field.checkboxLabel || field.label || ""));
        inputs[field.name] = { field: field, control: single, type: "checkbox", disabled: !!field.disabled };
        wrap.appendChild(control);
        if (field.hint) wrap.appendChild(el("p", "hint", field.hint));
        fieldsWrap.appendChild(wrap);
        return;
      } else {
        control = document.createElement("input");
        control.type = field.type || "text";
        if (field.type === "number" || field.type === "date") {
          // 保持原生输入类型
        } else if (field.inputMode) {
          control.setAttribute("inputmode", field.inputMode);
        }
        if (field.maxLength) control.maxLength = field.maxLength;
        if (field.min !== undefined) control.min = String(field.min);
        if (field.max !== undefined) control.max = String(field.max);
        if (field.step !== undefined) control.step = String(field.step);
        if (field.placeholder) control.placeholder = field.placeholder;
        if (field.autocomplete) control.autocomplete = field.autocomplete;
      }
      if (field.type !== "checkboxes" && field.type !== "checkbox") {
        control.id = controlId;
        control.name = field.name || "";
        if (field.value !== undefined && field.value !== null) {
          control.value = String(field.value);
        }
        if (field.placeholder && field.type === "textarea") control.placeholder = field.placeholder;
        if (field.disabled) control.disabled = true;
      }
      inputs[field.name] = {
        field: field,
        control: control,
        type: field.type || "text",
        disabled: !!field.disabled
      };
      wrap.appendChild(control);
      if (field.hint) wrap.appendChild(el("p", "hint", field.hint));
      fieldsWrap.appendChild(wrap);
    });
    if (fieldsWrap.childNodes.length) body.appendChild(fieldsWrap);

    var textarea = null;
    var counter = null;
    var reasonError = null;
    if (options.reasonRequired) {
      var fieldWrap = el("div", "field modal-reason-field");
      var reasonLabel = el("label", "", options.reasonLabel || "操作原因");
      reasonLabel.setAttribute("for", "adminModalReason");
      fieldWrap.appendChild(reasonLabel);
      textarea = document.createElement("textarea");
      textarea.id = "adminModalReason";
      textarea.rows = 3;
      textarea.maxLength = 200;
      textarea.placeholder = options.reasonPlaceholder || "请填写 2–200 个字符的操作原因";
      fieldWrap.appendChild(textarea);
      var meta = el("div", "field-meta");
      var hint = el("span", "hint", "原因长度 2–200 个字符，将写入操作审计日志。");
      meta.appendChild(hint);
      counter = el("span", "char-counter", "0 / 200");
      meta.appendChild(counter);
      fieldWrap.appendChild(meta);
      reasonError = el("p", "field-error");
      reasonError.setAttribute("role", "alert");
      reasonError.hidden = true;
      fieldWrap.appendChild(reasonError);
      body.appendChild(fieldWrap);
    }

    var submitError = el("p", "field-error modal-submit-error");
    submitError.setAttribute("role", "alert");
    submitError.hidden = true;
    body.appendChild(submitError);
    modal.appendChild(body);

    var foot = el("div", "modal-foot");
    var cancelBtn = el("button", "btn btn-secondary", options.cancelLabel || "取消");
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", function () { closeModal(false); });
    foot.appendChild(cancelBtn);
    var confirmBtn = el("button", "btn " + (options.confirmVariant === "danger" ? "btn-danger" : "btn-primary"),
      options.confirmLabel || "确认提交");
    confirmBtn.type = "button";
    foot.appendChild(confirmBtn);
    modal.appendChild(foot);

    function collectValues() {
      var values = {};
      Object.keys(inputs).forEach(function (name) {
        var item = inputs[name];
        if (item.type === "checkboxes") {
          values[name] = Array.from(item.control.querySelectorAll("input:checked")).map(function (c) {
            return c.value;
          });
        } else if (item.type === "checkbox") {
          values[name] = !!item.control.checked;
        } else {
          values[name] = String(item.control.value || "").trim();
        }
      });
      if (textarea) values.reason = textarea.value.trim();
      return values;
    }

    function validate(values) {
      if (options.reasonRequired) {
        var reasonLen = Array.from(values.reason || "").length;
        if (reasonLen < 2 || reasonLen > 200) return "请填写 2–200 个字符的操作原因。";
      }
      var keys = Object.keys(inputs);
      for (var i = 0; i < keys.length; i++) {
        var item = inputs[keys[i]];
        var field = item.field;
        if (!field.required) continue;
        if (item.type === "checkboxes") {
          if (!values[keys[i]] || !values[keys[i]].length) return "请选择" + (field.label || "必填项") + "。";
        } else if (item.type === "checkbox") {
          if (!values[keys[i]]) return "请勾选确认" + (field.label || "必填项") + "。";
        } else if (!values[keys[i]]) {
          return "请填写" + (field.label || "必填项") + "。";
        }
      }
      if (typeof options.validate === "function") {
        var message = options.validate(values);
        if (message) return message;
      }
      return "";
    }

    function setBusy(flag) {
      if (token !== modalState.token) return;
      modalState.busy = !!flag;
      if (flag) modal.setAttribute("aria-busy", "true");
      else modal.removeAttribute("aria-busy");
      cancelBtn.disabled = !!flag;
      closeBtn.disabled = !!flag;
      confirmBtn.disabled = !!flag;
      confirmBtn.textContent = flag ? (options.busyLabel || "提交中…") : (options.confirmLabel || "确认提交");
      if (flag) confirmBtn.setAttribute("aria-busy", "true");
      else confirmBtn.removeAttribute("aria-busy");
      Object.keys(inputs).forEach(function (name) {
        var item = inputs[name];
        if (item.type === "checkboxes") {
          item.control.querySelectorAll("input").forEach(function (c) { c.disabled = !!flag || item.disabled; });
        } else {
          item.control.disabled = !!flag || item.disabled;
        }
      });
      if (textarea) textarea.disabled = !!flag;
    }

    function setError(message) {
      if (token !== modalState.token) return;
      submitError.textContent = message || "";
      submitError.hidden = !message;
    }

    var helpers = {
      setBusy: setBusy,
      setError: setError,
      close: function () { closeModal(true); },
      getValues: collectValues
    };

    confirmBtn.addEventListener("click", function () {
      if (modalState.busy || token !== modalState.token) return;
      var values = collectValues();
      var message = validate(values);
      if (message) {
        setError(message);
        return;
      }
      setError("");
      if (typeof options.onConfirm === "function") options.onConfirm(values, helpers);
    });

    if (textarea) {
      textarea.addEventListener("input", function () {
        if (token !== modalState.token) return;
        var len = Array.from(textarea.value.trim()).length;
        if (counter) counter.textContent = len + " / 200";
        if (reasonError && !reasonError.hidden && len >= 2 && len <= 200) {
          reasonError.hidden = true;
          reasonError.textContent = "";
          textarea.removeAttribute("aria-invalid");
        }
      });
    }

    // J-06：含录入表单的 Dialog 必须显式关闭（取消/×），点击遮罩不生效
    bindCloseGuards(modal, true);
    modal.onkeydown = function (event) {
      if (event.key !== "Tab") return;
      var focusables = modal.querySelectorAll(
        'button:not([disabled]), a[href], textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])');
      if (!focusables.length) return;
      var first = focusables[0];
      var last = focusables[focusables.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    modal.showModal();
    window.setTimeout(function () {
      if (token !== modalState.token) return;
      var firstControl = null;
      var keys = Object.keys(inputs);
      for (var i = 0; i < keys.length; i++) {
        var item = inputs[keys[i]];
        if (item.disabled) continue;
        if (item.type === "checkboxes") {
          firstControl = item.control.querySelector("input");
        } else {
          firstControl = item.control;
        }
        if (firstControl) break;
      }
      if (firstControl) firstControl.focus();
      else if (textarea) textarea.focus();
      else cancelBtn.focus();
    }, 0);
  }

  /* ---------- 清理敏感区域（退出 / 换号 / bfcache） ---------- */

  function clearSensitiveRegions() {
    closeModal(true, true);
    clearToasts();
    document.querySelectorAll("[data-sensitive-region]").forEach(function (node) {
      if (node.id === "adminIdentity") {
        hideIdentity();
        return;
      }
      clear(node);
    });
    window.dispatchEvent(new CustomEvent("admin-auth-cleared"));
  }

  function setButtonBusy(button, busy, busyText, normalText) {
    if (!button) return;
    button.disabled = !!busy;
    // J-02：同步 aria-busy，复用 css/heritage-states.css 的 button[aria-busy] 转圈样式
    if (busy) button.setAttribute("aria-busy", "true");
    else button.removeAttribute("aria-busy");
    if (busyText && normalText) {
      button.textContent = busy ? busyText : normalText;
    }
  }

  window.AdminCommon = {
    icon: icon,
    el: el,
    clear: clear,
    $: $,
    formatDateTime: formatDateTime,
    formatNumber: formatNumber,
    formatBytes: formatBytes,
    parsePositiveInt: parsePositiveInt,
    actionLabel: actionLabel,
    targetLabel: targetLabel,
    artworkStatusLabel: artworkStatusLabel,
    artworkSourceLabel: artworkSourceLabel,
    artworkActionLabel: artworkActionLabel,
    aiFeatureLabel: aiFeatureLabel,
    aiStatusLabel: aiStatusLabel,
    cleanupReasonLabel: cleanupReasonLabel,
    roleLabel: roleLabel,
    statusLabel: statusLabel,
    resultLabel: resultLabel,
    failureLabel: failureLabel,
    permissionReason: permissionReason,
    heritageDraftLabel: heritageDraftLabel,
    heritageReviewLabel: heritageReviewLabel,
    heritageLicenseLabel: heritageLicenseLabel,
    heritageCoverLabel: heritageCoverLabel,
    heritageSourceTypeLabel: heritageSourceTypeLabel,
    heritageLicenseStatusLabel: heritageLicenseStatusLabel,
    heritageReviewResultLabel: heritageReviewResultLabel,
    heritageFieldLabel: heritageFieldLabel,
    shortDigest: shortDigest,
    badge: badge,
    initShell: initShell,
    renderIdentity: renderIdentity,
    hideIdentity: hideIdentity,
    showGate: showGate,
    hideGate: hideGate,
    showToast: showToast,
    clearToasts: clearToasts,
    showLoading: showLoading,
    showError: showError,
    showEmpty: showEmpty,
    inlineEmpty: inlineEmpty,
    recordEmpty: recordEmpty,
    panelEmpty: panelEmpty,
    tableHead: tableHead,
    numericCell: numericCell,
    renderPagination: renderPagination,
    openConfirmModal: openConfirmModal,
    openFormModal: openFormModal,
    closeModal: closeModal,
    clearSensitiveRegions: clearSensitiveRegions,
    setButtonBusy: setButtonBusy
  };
})();
