/*
 * Heritage States v2.0
 * 全站唯一显示状态反馈层（A-03 / A-05 / C-01 / C-02 / C-06）
 *
 * - showState(container, {type,title,description,actions,illustration}) 是唯一的
 *   状态面板工厂，前台与后台共用；showEmpty / showError 是它的语义快捷方式。
 * - 状态类型使用显式 data-hs-state="loading|empty|error|offline|success"
 *   与 hs-state--* 类，不再用中文文案正则猜测（C-02）。
 * - showLoading(container, {layout,message,count}) 显式声明骨架布局，
 *   返回带 hide() 的句柄；showState 统一复位 aria-busy（C-01 / K-03）。
 * - 反馈层级约定（J-07）：轻量成功/信息 → toast()；需要用户决策或长文案
 *   → showState() / showEmpty() / showError() 页面内状态面板。
 *
 * 只做视觉与交互反馈，不发起请求，不读写业务数据或浏览器存储。
 */
(function () {
  "use strict";

  var SVG_NS = "http://www.w3.org/2000/svg";
  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  var toastHost = null;
  var offlineBanner = null;
  var routeProgress = null;
  var TYPES = ["loading", "empty", "error", "offline", "success"];

  var ICONS = {
    empty: ["M4 5h16l2 9v5a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1v-5l2-9z", "M3 14h5l2 3h4l2-3h5"],
    error: ["M12 3 2.8 20h18.4L12 3z", "M12 9v5", "M12 17.5h.01"],
    success: ["M20 6 9 17l-5-5"],
    offline: ["M3 3 21 21", "M8.5 8.5A6 6 0 0 0 5 12", "M12 18h.01", "M16.7 11.1A6 6 0 0 0 13.8 9"],
    info: ["M12 16v-4", "M12 8h.01", "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0z"]
  };

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function icon(name, className) {
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    if (className) svg.setAttribute("class", className);
    (ICONS[name] || ICONS.info).forEach(function (pathData) {
      var path = document.createElementNS(SVG_NS, "path");
      path.setAttribute("d", pathData);
      svg.appendChild(path);
    });
    return svg;
  }

  function clear(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
    // 清空容器即结束该容器的等待态，避免真实内容出现后仍被读屏器标记为加载中
    node.removeAttribute("aria-busy");
  }

  function restartAnimation(node, className) {
    if (!node) return;
    node.classList.remove(className);
    void node.offsetWidth;
    node.classList.add(className);
  }

  function shimmerLine(extraClass) {
    return el("span", "hs-skeleton-line hs-shimmer" + (extraClass ? " " + extraClass : ""));
  }

  function skeletonCards(count) {
    var grid = el("div", "hs-skeleton-grid");
    grid.setAttribute("aria-hidden", "true");
    for (var i = 0; i < count; i += 1) {
      var card = el("article", "hs-skeleton-card");
      card.appendChild(el("div", "hs-skeleton-card__media hs-shimmer"));
      var body = el("div", "hs-skeleton-card__body");
      body.appendChild(shimmerLine("hs-skeleton-line--title"));
      body.appendChild(shimmerLine("hs-skeleton-line--medium"));
      body.appendChild(shimmerLine("hs-skeleton-line--short"));
      card.appendChild(body);
      grid.appendChild(card);
    }
    return grid;
  }

  function skeletonTable(count) {
    var table = el("div", "hs-skeleton-table");
    table.setAttribute("aria-hidden", "true");
    for (var i = 0; i < count; i += 1) {
      var row = el("div", "hs-skeleton-table__row");
      row.appendChild(shimmerLine("hs-skeleton-line--short"));
      row.appendChild(shimmerLine("hs-skeleton-line--title"));
      row.appendChild(shimmerLine());
      row.appendChild(shimmerLine("hs-skeleton-line--short"));
      row.appendChild(shimmerLine("hs-skeleton-line--medium"));
      table.appendChild(row);
    }
    return table;
  }

  function skeletonDetail() {
    var detail = el("div", "hs-skeleton-detail");
    detail.setAttribute("aria-hidden", "true");
    detail.appendChild(el("div", "hs-skeleton-detail__media hs-shimmer"));
    detail.appendChild(shimmerLine("hs-skeleton-line--title"));
    detail.appendChild(shimmerLine("hs-skeleton-line--medium"));
    detail.appendChild(shimmerLine("hs-skeleton-line--short"));
    return detail;
  }

  /**
   * 用与真实内容接近的骨架替换容器内容（C-01）。
   * options.layout: cards | table | detail —— 由调用点显式声明，禁止按文案猜测。
   * 返回带 hide() 的句柄；showState / showEmpty / showError 会统一清 aria-busy。
   */
  function showLoading(container, options) {
    if (!container) return null;
    var config = Object.assign({ layout: "cards", message: "正在加载…", count: 6 }, options || {});
    if (["cards", "table", "detail"].indexOf(config.layout) < 0) config.layout = "cards";
    clear(container);
    container.setAttribute("aria-busy", "true");

    var root = el("div", "hs-loading hs-loading--" + config.layout);
    root.setAttribute("data-hs-state", "loading");
    var head = el("div", "hs-loading__head");
    head.setAttribute("role", "status");
    head.setAttribute("aria-live", "polite");
    head.appendChild(el("span", "hs-ink-loader"));
    head.appendChild(el("span", "", config.message));
    root.appendChild(head);

    if (config.layout === "table") root.appendChild(skeletonTable(config.count));
    else if (config.layout === "detail") root.appendChild(skeletonDetail());
    else root.appendChild(skeletonCards(config.count));

    container.appendChild(root);
    root.hide = function () {
      container.removeAttribute("aria-busy");
      if (root.parentNode === container) container.removeChild(root);
    };
    return root;
  }

  /* K-03：aria-busy 唯一由本层管理。
     状态摘要行（role="status" / aria-live="polite"）负责播报；
     数据容器只用 aria-busy，不叠加 aria-live，避免大列表替换连续播报。
     showLoading 置位，hideLoading / showState（成功/空/错误）一律复位。 */
  function hideLoading(container) {
    if (!container) return;
    var root = container.querySelector(".hs-loading");
    if (root && typeof root.hide === "function") root.hide();
    container.removeAttribute("aria-busy");
  }

  /* ---------- 唯一状态面板工厂（A-03） ---------- */

  function normalizeType(value) {
    return TYPES.indexOf(value) >= 0 ? value : "empty";
  }

  // 旧 HTML / 后台 state-box 的类名 → 显式状态类型（不再用中文文案正则）
  function typeFromClass(node) {
    var explicit = node.getAttribute && node.getAttribute("data-hs-state");
    if (explicit) return normalizeType(explicit);
    var cls = typeof node.className === "string" ? node.className : "";
    var match = cls.match(/hs-state--(loading|empty|error|offline|success)/);
    if (match) return match[1];
    if (/state-loading|state-box--loading/.test(cls)) return "loading";
    if (/state-error/.test(cls)) return "error";
    if (/state-empty/.test(cls)) return "empty";
    return "empty";
  }

  // F-05：按业务语义选插画；UIIllustrations 提供 6 张语义 SVG，缺省退回线性图标
  function stateIllustration(type, name) {
    if (window.UIIllustrations) {
      var svg = window.UIIllustrations.get(name || type);
      if (svg) return svg;
    }
    var mark = el("span", "hs-state-icon" + (type === "loading" ? " hs-state-icon--loading" : ""));
    if (type === "loading") mark.appendChild(el("span", "hs-ink-loader"));
    else mark.appendChild(icon(type === "error" ? "error" : type === "success" ? "success" : "empty"));
    return mark;
  }

  /**
   * showState(container, options) —— 唯一状态面板工厂
   * options: { type, title, description, actions:[{label,href,onClick,solid,variant}],
   *            illustration, headingTag, role }
   */
  function showState(container, options) {
    if (!container) return null;
    var config = options || {};
    var type = normalizeType(config.type);
    hideLoading(container);
    clear(container);
    container.removeAttribute("aria-busy");

    var box = el("div", "state-box hs-state hs-state--" + type);
    box.setAttribute("data-hs-state", type);
    if (config.role) box.setAttribute("role", config.role);
    else if (type === "error" || type === "offline") box.setAttribute("role", "alert");

    var mark = stateIllustration(type, config.illustration);
    if (mark.classList) mark.classList.add("hs-state-illustration");
    box.appendChild(mark);

    var heading = el(config.headingTag || "h3", "state-title", config.title || "");
    box.appendChild(heading);
    if (config.description) box.appendChild(el("p", "state-text", config.description));

    var actions = config.actions || [];
    if (actions.length) {
      var wrap = el("div", "state-box-actions");
      actions.forEach(function (action) {
        if (!action || !action.label) return;
        var node;
        var variant = action.variant || (action.solid ? "btn-solid" : "btn");
        if (action.href) {
          node = el("a", "btn " + variant, action.label);
          node.href = action.href;
        } else {
          node = el("button", "btn " + variant, action.label);
          node.type = "button";
          if (typeof action.onClick === "function") node.addEventListener("click", action.onClick);
        }
        if (action.ariaLabel) node.setAttribute("aria-label", action.ariaLabel);
        wrap.appendChild(node);
      });
      if (wrap.childNodes.length) box.appendChild(wrap);
    }
    container.appendChild(box);
    return box;
  }

  function showEmpty(container, options) {
    var config = typeof options === "string" ? { title: options } : (options || {});
    return showState(container, Object.assign({ type: "empty", title: "暂无数据" }, config));
  }

  function showError(container, options) {
    var config = typeof options === "string" ? { description: options } : (options || {});
    return showState(container, Object.assign({ type: "error", title: "加载失败" }, config));
  }

  // F-06：卡片内的局部空态（图标 + 说明 + 可选行动 + 最小高度居中）
  function renderInlineEmpty(container, options) {
    if (!container) return null;
    var config = options || {};
    clear(container);
    var box = el("div", "hs-inline-empty");
    box.setAttribute("data-hs-state", "empty");
    var svg = window.UIIllustrations ? window.UIIllustrations.get(config.illustration || "empty") : null;
    if (svg) {
      svg.setAttribute("class", "hs-inline-empty__art");
      box.appendChild(svg);
    } else {
      box.appendChild(icon("empty", "hs-inline-empty__art"));
    }
    box.appendChild(el("p", "hs-inline-empty__text", config.text || "暂无数据"));
    if (config.actionLabel && typeof config.onAction === "function") {
      var btn = el("button", "btn btn-secondary hs-inline-empty__action", config.actionLabel);
      btn.type = "button";
      btn.addEventListener("click", config.onAction);
      box.appendChild(btn);
    }
    container.appendChild(box);
    return box;
  }

  /* ---------- 状态增强（C-02：仅补显式属性与入场，不再猜文案） ---------- */

  function enhanceStateBox(node) {
    if (!node || !node.classList) return;
    var type = typeFromClass(node);
    if (!node.getAttribute("data-hs-state")) node.setAttribute("data-hs-state", type);
    node.classList.add("hs-state", "hs-state--" + type);
    if ((type === "error" || type === "offline") && !node.getAttribute("role")) {
      node.setAttribute("role", "alert");
    }
    if (!node.querySelector(":scope > .state-icon, :scope > .hs-state-icon, :scope > .hs-state-illustration")) {
      var mark = stateIllustration(type, node.getAttribute("data-illustration"));
      if (mark.classList) mark.classList.add("hs-state-illustration");
      node.insertBefore(mark, node.firstChild);
    }
  }

  function enhanceGalleryStatus(node) {
    if (!node) return;
    var type = typeFromClass(node);
    if (!node.getAttribute("data-hs-state")) node.setAttribute("data-hs-state", type);
    if (type === "loading" && !node.querySelector(".hs-ink-loader")) {
      node.insertBefore(el("span", "hs-ink-loader"), node.firstChild);
    }
  }

  function enhanceGuard(node) {
    if (!node || node.hidden || node.classList.contains("hs-state-panel")) return;
    var type = typeFromClass(node);
    node.classList.add("hs-state-panel", "hs-state--" + type);
    if (!node.getAttribute("data-hs-state")) node.setAttribute("data-hs-state", type);
  }

  function enhanceListItems(root) {
    var selector = [
      ".works-grid > .work-card",
      ".mobile-cards > .data-card",
      ".data-table tbody > tr",
      ".catalog > li",
      ".entry-grid > .entry"
    ].join(",");
    var items = (root || document).querySelectorAll(selector);
    if (root && root.matches && root.matches(selector)) {
      items = Array.prototype.slice.call(items);
      items.unshift(root);
    }
    Array.prototype.forEach.call(items, function (item) {
      if (item.classList.contains("hs-item-enter")) return;
      var siblings = item.parentNode ? item.parentNode.children : [];
      var position = Array.prototype.indexOf.call(siblings, item);
      item.style.setProperty("--hs-index", String(Math.min(Math.max(position, 0), 8)));
      item.classList.add("hs-item-enter");
    });
  }

  /* ---------- 图片占位与失败兜底（F-03 / F-04） ---------- */

  // 全站默认图：印章式汉字封面 / 通用「图片暂不可用」插画 + 重试按钮
  function imageFallback(image, options) {
    if (!image || !image.parentNode) return;
    var config = options || {};
    image.classList.add("hs-image-error");
    image.setAttribute("data-hs-image-state", "error");
    // 与 prepareImage 的失败分支可能同时触发：已有占位则不再重复插入
    var existing = image.nextSibling;
    if (existing && existing.classList && existing.classList.contains("hs-image-fallback")) {
      image.hidden = true;
      return;
    }
    // 汉字封面类容器已自带占位：只移除破图，不追加第二个占位节点
    if (config.mode === "cover") {
      image.remove();
      return;
    }
    var frame = el("span", "hs-image-fallback");
    frame.setAttribute("data-hs-state", "error");
    var text = config.label || "图片暂不可用";
    // F-04：印章印记复用全站 Placeholder 组件（与非遗汉字封面同源）
    var seal = window.UIPlaceholder && window.UIPlaceholder.seal
      ? window.UIPlaceholder.seal(config.mark || "遗")
      : el("span", "hs-image-fallback__seal", config.mark || "遗");
    frame.appendChild(seal);
    frame.appendChild(el("span", "hs-image-fallback__text", text));
    if (typeof config.onRetry === "function") {
      var retry = el("button", "btn btn-secondary hs-image-fallback__retry", "重新加载");
      retry.type = "button";
      retry.addEventListener("click", config.onRetry);
      frame.appendChild(retry);
    }
    // 保留 img 节点以维持布局与 alt 语义，但隐藏破图；占位由相邻节点呈现
    image.hidden = true;
    image.parentNode.insertBefore(frame, image.nextSibling);
  }

  function prepareImage(image) {
    if (!image || image.tagName !== "IMG" || !image.getAttribute("src")) return;
    if (image.classList.contains("hs-image-loading") || image.classList.contains("hs-image-loaded")) return;
    if (image.getAttribute("data-hs-image-state") === "error") return;

    if (image.complete && image.naturalWidth > 0) {
      image.classList.add("hs-image-loaded");
      return;
    }

    image.classList.add("hs-image-loading");
    image.setAttribute("data-hs-image-state", "loading");
    var finish = function (ok) {
      image.classList.remove("hs-image-loading");
      if (ok) {
        image.classList.add("hs-image-loaded");
        image.setAttribute("data-hs-image-state", "loaded");
        return;
      }
      var old = image.nextSibling;
      if (old && old.classList && old.classList.contains("hs-image-fallback")) return;
      var config = {
        mode: image.getAttribute("data-fallback-mode") || "",
        mark: image.getAttribute("data-fallback-mark") || "遗",
        label: image.getAttribute("data-fallback-label") || "图片暂不可用",
        onRetry: function () { retryImage(image); }
      };
      imageFallback(image, config);
    };
    image.addEventListener("load", function () { finish(true); }, { once: true });
    image.addEventListener("error", function () { finish(false); }, { once: true });
  }

  /** F-03：全站图片失败重试入口；供各业务模块直接调用，重置状态并重新取图 */
  function retryImage(image, src) {
    if (!image) return;
    var fallback = image.nextSibling;
    if (fallback && fallback.classList && fallback.classList.contains("hs-image-fallback")) {
      fallback.parentNode.removeChild(fallback);
    }
    image.hidden = false;
    image.removeAttribute("data-hs-image-state");
    image.classList.remove("hs-image-error", "hs-image-loaded", "hs-image-loading");
    var target = src || image.getAttribute("data-fallback-src") || image.getAttribute("src");
    if (!target) return;
    image.src = target + (target.indexOf("?") >= 0 ? "&" : "?") + "hs-retry=" + Date.now();
  }

  function enhance(root) {
    var scope = root && root.querySelectorAll ? root : document;

    if (scope !== document && scope.matches) {
      if (scope.matches(".state-box")) enhanceStateBox(scope);
      if (scope.matches(".gallery-status")) enhanceGalleryStatus(scope);
      if (scope.matches("[data-myworks-guard]")) enhanceGuard(scope);
      if (scope.matches("img[src]")) prepareImage(scope);
    }

    var stateBoxes = scope.querySelectorAll(".state-box");
    Array.prototype.forEach.call(stateBoxes, enhanceStateBox);

    var galleryStatus = scope.querySelectorAll(".gallery-status");
    Array.prototype.forEach.call(galleryStatus, enhanceGalleryStatus);

    var guards = scope.querySelectorAll("[data-myworks-guard]");
    Array.prototype.forEach.call(guards, enhanceGuard);

    enhanceListItems(scope);

    var images = scope.querySelectorAll("img[src]");
    Array.prototype.forEach.call(images, function (image) {
      var frame = image.parentElement;
      if (frame && /(^|\s)(work-cover|result-frame|upload-preview-frame|cover)(\s|$)/.test(frame.className)) {
        frame.classList.add("hs-image-frame");
      }
      prepareImage(image);
    });
  }

  /* ---------- 统一 Toast（C-06 / J-07） ----------
     反馈层级约定（全站对齐）：
       · 轻量成功 / 信息 / 网络恢复 → toast(message, {type:"success|info"})
       · 警告、错误、需用户决策或长文案 → showState / showError / showEmpty
         （页面内状态面板，可带行动按钮与语义插画）
       · 表单字段级校验 → inlineError(selector, message)
     禁止用 Toast 承载需要用户确认或可能丢失数据的后果说明。
     -------------------------------------------------- */

  function getToastHost() {
    if (toastHost && document.body.contains(toastHost)) return toastHost;
    toastHost = el("div", "hs-toast-host");
    toastHost.setAttribute("aria-live", "polite");
    toastHost.setAttribute("aria-atomic", "false");
    document.body.appendChild(toastHost);
    return toastHost;
  }

  function dismissToast(item) {
    if (!item || item.classList.contains("is-leaving")) return;
    item.classList.add("is-leaving");
    window.setTimeout(function () {
      if (item.parentNode) item.parentNode.removeChild(item);
    }, reduceMotion.matches ? 0 : 160);
  }

  function toast(message, options) {
    var config = Object.assign({ type: "info", duration: 3600 }, options || {});
    var type = ["success", "error", "warning", "info"].indexOf(config.type) >= 0 ? config.type : "info";
    var item = el("div", "hs-toast hs-toast--" + type);
    var close = el("button", "hs-toast__close", "关闭");
    var timer = null;

    item.setAttribute("role", type === "error" ? "alert" : "status");
    item.appendChild(icon(type === "success" ? "success" : type === "error" ? "error" : "info", "hs-toast__icon"));
    item.appendChild(el("span", "", message || ""));
    close.type = "button";
    close.setAttribute("aria-label", "关闭提示");
    close.addEventListener("click", function () {
      window.clearTimeout(timer);
      dismissToast(item);
    });
    item.appendChild(close);

    function startTimer() {
      window.clearTimeout(timer);
      if (config.duration > 0) timer = window.setTimeout(function () { dismissToast(item); }, config.duration);
    }

    item.addEventListener("mouseenter", function () { window.clearTimeout(timer); });
    item.addEventListener("mouseleave", startTimer);
    item.addEventListener("focusin", function () { window.clearTimeout(timer); });
    item.addEventListener("focusout", startTimer);
    getToastHost().appendChild(item);
    startTimer();
    return item;
  }

  // A-05：页面内行级错误/提示文字的唯一写入口，各页面只提供容器与业务文案
  function inlineError(box, message, options) {
    if (!box) return;
    var config = options || {};
    var text = String(message || "").slice(0, config.maxLength || 400);
    box.textContent = text;
    box.hidden = !text;
    if (text) box.setAttribute("data-hs-state", config.type || "error");
    else box.removeAttribute("data-hs-state");
  }

  function setBusy(button, busy) {
    if (!button) return;
    if (busy) {
      button.setAttribute("aria-busy", "true");
      button.classList.add("hs-is-busy");
    } else {
      button.removeAttribute("aria-busy");
      button.classList.remove("hs-is-busy");
    }
  }

  function ensureOfflineBanner() {
    if (offlineBanner && document.body.contains(offlineBanner)) return offlineBanner;
    offlineBanner = el("div", "hs-offline");
    offlineBanner.hidden = true;
    offlineBanner.setAttribute("role", "status");
    offlineBanner.setAttribute("aria-live", "polite");
    offlineBanner.appendChild(icon("offline", "hs-offline__icon"));
    offlineBanner.appendChild(el("span", "", "网络已断开。已显示的内容仍可查看，恢复连接后可继续操作。"));
    document.body.appendChild(offlineBanner);
    return offlineBanner;
  }

  function syncNetwork() {
    var banner = ensureOfflineBanner();
    banner.hidden = navigator.onLine !== false;
  }

  function ensureRouteProgress() {
    if (routeProgress && document.body.contains(routeProgress)) return routeProgress;
    routeProgress = el("div", "hs-route-progress");
    routeProgress.setAttribute("aria-hidden", "true");
    document.body.appendChild(routeProgress);
    return routeProgress;
  }

  function setupRouteProgress() {
    document.addEventListener("click", function (event) {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      var link = event.target.closest && event.target.closest("a[href]");
      if (!link || link.hasAttribute("download") || link.target === "_blank" || link.hasAttribute("data-hs-no-progress")) return;
      var href = link.getAttribute("href");
      if (!href || href.charAt(0) === "#" || href.indexOf("mailto:") === 0 || href.indexOf("tel:") === 0 || href.indexOf("javascript:") === 0) return;
      if (link.origin && link.origin !== location.origin) return;
      ensureRouteProgress().classList.add("is-active");
    });

    window.addEventListener("pageshow", function () {
      if (routeProgress) routeProgress.classList.remove("is-active");
    });
  }

  function setupObserver() {
    if (!("MutationObserver" in window)) return;
    var pending = [];
    var scheduled = false;
    function flush() {
      scheduled = false;
      var batch = pending;
      pending = [];
      batch.forEach(function (node) { if (node.isConnected) enhance(node); });
    }
    function schedule(node) {
      if (pending.indexOf(node) >= 0) return;
      pending.push(node);
      if (!scheduled) {
        scheduled = true;
        (window.requestAnimationFrame || window.setTimeout)(flush, 16);
      }
    }
    var observer = new MutationObserver(function (mutations) {
      mutations.forEach(function (mutation) {
        if (mutation.type === "childList") {
          Array.prototype.forEach.call(mutation.addedNodes, function (node) {
            if (node.nodeType === 1) schedule(node);
          });
          return;
        }
        if (mutation.type === "attributes" && mutation.attributeName === "src") {
          var image = mutation.target;
          image.classList.remove("hs-image-loading", "hs-image-loaded");
          image.removeAttribute("data-hs-image-state");
          prepareImage(image);
          return;
        }
        if (mutation.type === "attributes" && mutation.attributeName === "hidden") {
          var target = mutation.target;
          if (target.matches(".myworks-notice, .image-publish-success, .preview-error, .image-error, .works-dialog-error, .publish-dialog-error")) {
            restartAnimation(target, "hs-enter");
          }
          if (target.matches("[data-myworks-guard]")) enhanceGuard(target);
        }
        if (mutation.type === "attributes" && mutation.attributeName === "data-hs-state") {
          // 状态类型由工厂显式声明，Observer 只同步类名与入场动画
          schedule(mutation.target.parentNode || mutation.target);
        }
      });
    });

    observer.observe(document.documentElement, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["src", "hidden", "data-hs-state", "class"]
    });
  }

  function init() {
    document.documentElement.classList.add("hs-ready");
    enhance(document);
    setupObserver();
    setupRouteProgress();
    syncNetwork();
    window.addEventListener("online", function () {
      syncNetwork();
      toast("网络已恢复，可以继续操作。", { type: "success" });
    });
    window.addEventListener("offline", syncNetwork);
  }

  window.HeritageStates = {
    version: "2.0.0",
    init: init,
    enhance: enhance,
    showLoading: showLoading,
    hideLoading: hideLoading,
    showState: showState,
    showEmpty: showEmpty,
    showError: showError,
    renderInlineEmpty: renderInlineEmpty,
    inlineError: inlineError,
    imageFallback: imageFallback,
    retryImage: retryImage,
    prepareImage: prepareImage,
    toast: toast,
    setBusy: setBusy
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
