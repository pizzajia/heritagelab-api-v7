/* ============================================================
   作品广场 / 详情 / 我的作品共用的小工具（S12.3）
   - 所有后端文本一律用 textContent 写入，禁止拼接 innerHTML，防止 XSS
   - 卡片图片加载失败时显示占位说明，不保留破图
   ============================================================ */
(function () {
  "use strict";

  var SOURCE_LABELS = {
    upload: "普通上传",
    generated: "AI 生成"
  };

  var STATUS_LABELS = {
    published: "已发布",
    pending_review: "待审核",
    rejected: "已驳回",
    hidden: "已下架"
  };

  // A-04：统一走 window.UI，避免每个模块各写一份 el()
  function el(tag, className, text) {
    return window.UI.el(tag, className, text);
  }

  function sourceLabel(source) {
    return SOURCE_LABELS[source] || "普通上传";
  }

  function statusLabel(status) {
    return STATUS_LABELS[status] || "状态未知";
  }

  // A-04：统一走 window.UI.formatDateTime
  function formatDateTime(value) {
    return window.UI.formatDateTime(value);
  }

  function detailUrl(id) {
    return "artwork-detail.html?id=" + encodeURIComponent(String(id));
  }

  function isValidImageUrl(url) {
    return /^\/api\/artworks\/\d+\/image$/.test(String(url || ""));
  }

  /**
   * 给图片绑定加载失败回退：失败后隐藏破图，显示占位说明。
   * onError 可选，用于加载失败时额外提示。
   */
  function bindImageFallback(img, fallback, onError) {
    if (!img || !fallback) return;
    // F-03：状态属性与全站 imageFallback 对齐，容器自带占位时不重复插入节点
    function showFallback() {
      img.hidden = true;
      img.classList.add("hs-image-error");
      img.setAttribute("data-hs-image-state", "error");
      // F-03：复用全站图片失败占位的视觉语义（印章汉字 + 虚线边框 + 居中）
      fallback.classList.add("hs-image-fallback");
      fallback.setAttribute("data-hs-state", "error");
      if (!fallback.querySelector(".hs-image-fallback__seal")) {
        var seal = window.UI.el("span", "hs-image-fallback__seal", "遗");
        fallback.insertBefore(seal, fallback.firstChild);
      }
      fallback.hidden = false;
    }
    function clearFallback() {
      img.hidden = false;
      img.classList.remove("hs-image-error");
      img.setAttribute("data-hs-image-state", "loaded");
      fallback.hidden = true;
      fallback.classList.remove("hs-image-fallback");
      fallback.removeAttribute("data-hs-state");
    }
    img.addEventListener("error", function () {
      showFallback();
      if (typeof onError === "function") onError();
    });
    img.addEventListener("load", function () {
      if (img.naturalWidth > 0) clearFallback();
      else showFallback();
    });
  }

  /**
   * 创建作品卡片：只使用后端返回的脱敏字段，标题/作者/日期都是纯文本。
   * options: { showStatus: boolean, showActions: boolean }
   */
  function createWorkCard(item, options) {
    var opts = options || {};
    var card = el("article", "work-card");
    card.setAttribute("data-work-id", String(item.id));
    card.setAttribute("data-source", item.source === "generated" ? "generated" : "upload");

    var href = detailUrl(item.id);
    var coverLink = el("a", "work-cover-link");
    coverLink.href = href;
    coverLink.setAttribute("aria-label", "查看作品：" + (item.title || "未命名作品"));
    var cover = el("div", "work-cover");
    var img = document.createElement("img");
    img.className = "work-cover-img";
    img.alt = (item.title || "作品") + " 的作品图片";
    img.loading = "lazy";
    img.decoding = "async";
    var fallback = el("div", "work-cover-fallback");
    fallback.hidden = true;
    fallback.appendChild(el("span", null, "作品图片暂时无法显示"));
    bindImageFallback(img, fallback);
    if (isValidImageUrl(item.image_url)) {
      img.src = item.image_url;
    } else {
      img.hidden = true;
      fallback.hidden = false;
    }
    cover.appendChild(img);
    cover.appendChild(fallback);
    coverLink.appendChild(cover);
    card.appendChild(coverLink);

    var body = el("div", "work-card-body");
    var badges = el("div", "work-badges");
    var sourceChip = el("span", "work-chip" + (item.is_ai_generated ? " is-ai" : ""), sourceLabel(item.source));
    sourceChip.setAttribute("data-source-chip", "");
    badges.appendChild(sourceChip);
    if (opts.showStatus) {
      var statusKey = STATUS_LABELS[item.status] ? item.status : "unknown";
      var statusChip = el("span", "work-chip is-status-" + statusKey, statusLabel(item.status));
      statusChip.setAttribute("data-status-chip", "");
      badges.appendChild(statusChip);
    }
    body.appendChild(badges);

    var title = el("h2", "work-title");
    var titleLink = el("a", null, item.title || "未命名作品");
    titleLink.href = href;
    title.appendChild(titleLink);
    body.appendChild(title);

    body.appendChild(el("p", "work-author", "作者：" + (item.author || "非遗创作者")));
    body.appendChild(el("p", "work-date", "发布时间：" + formatDateTime(item.created_at)));

    var foot = el("div", "work-card-foot");
    var link = el("a", "work-link", "查看详情 →");
    link.href = href;
    foot.appendChild(link);
    if (opts.showActions) {
      var del = el("button", "work-delete-btn", "删除");
      del.type = "button";
      del.setAttribute("data-delete-id", String(item.id));
      del.setAttribute("aria-label", "删除作品：" + (item.title || "未命名作品"));
      foot.appendChild(del);
    }
    body.appendChild(foot);
    card.appendChild(body);
    return card;
  }

  window.WorksCommon = {
    el: el,
    sourceLabel: sourceLabel,
    statusLabel: statusLabel,
    formatDateTime: formatDateTime,
    detailUrl: detailUrl,
    isValidImageUrl: isValidImageUrl,
    bindImageFallback: bindImageFallback,
    createWorkCard: createWorkCard
  };
})();
