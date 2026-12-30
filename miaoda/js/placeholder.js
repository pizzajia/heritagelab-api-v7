/* ============================================================
   全站 Placeholder 组件（F-04）
   - 把原本只服务于非遗封面的「印章式汉字封面」提升为全站默认图组件。
   - 分类主色只输出 CSS Token 变量名（--cat-* / --color-brand），
     色值唯一来源为 css/tokens.css；JS 不硬编码 hex。
   - HeritageStates.imageFallback 复用 seal() 作为图片失败占位的印记，
     HeritageVisual 复用 coverNode()/accentFor()/glyphFor() 绘制非遗封面。
   ============================================================ */
(function () {
  "use strict";

  var GLYPHS = {
    1: "景", 2: "绣", 3: "曲", 4: "剪", 5: "青", 6: "京", 7: "锦",
    8: "节", 9: "瓷", 10: "影", 11: "卯", 12: "竹", 13: "画"
  };

  var CATEGORY_ACCENT = {
    "传统技艺": "var(--cat-craft)",
    "传统美术": "var(--cat-art)",
    "传统戏剧": "var(--cat-drama)",
    "民俗": "var(--cat-folk)",
    "传统音乐": "var(--cat-music)",
    "传统舞蹈": "var(--cat-dance)",
    "传统医药": "var(--cat-medicine)"
  };

  // S10.4：竹编分类修正为「传统美术」后，详情页封面仍保留原来的竹绿色
  var ID_ACCENT = { 12: "var(--cat-craft)" };

  function glyphFor(item) {
    if (item && item.glyph) return item.glyph;
    if (item && GLYPHS[item.id]) return GLYPHS[item.id];
    return (item && item.name ? item.name.charAt(0) : "遗");
  }

  function accentFor(item) {
    if (item && item.accent) return item.accent;
    if (item && ID_ACCENT[item.id]) return ID_ACCENT[item.id];
    if (item && CATEGORY_ACCENT[item.category]) return CATEGORY_ACCENT[item.category];
    return "var(--color-brand)";
  }

  /** 印章式印记：图片失败占位与非遗封面共用 */
  function seal(glyph, className) {
    var node = window.UI ? window.UI.el("span", "hs-image-fallback__seal " + (className || ""), glyph || "遗")
      : document.createElement("span");
    if (!window.UI) {
      node.className = "hs-image-fallback__seal " + (className || "");
      node.textContent = glyph || "遗";
    }
    return node;
  }

  /** DOM 版印章式汉字封面（代表汉字 + 朱印 + 细线网格，纯 CSS 绘制） */
  function coverNode(item, extraClass) {
    var box = document.createElement("div");
    box.className = "cover " + (extraClass || "") + " cover--placeholder";
    box.style.setProperty("--accent", accentFor(item));
    ["cover-grid", "cover-glyph", "cover-seal", "cover-frame"].forEach(function (name) {
      var span = document.createElement("span");
      span.className = name;
      span.setAttribute("aria-hidden", "true");
      if (name === "cover-glyph") span.textContent = glyphFor(item);
      if (name === "cover-seal") span.textContent = "非遗";
      box.appendChild(span);
    });
    if (item && item.image_url) {
      var img = document.createElement("img");
      img.className = "cover-photo";
      img.src = item.image_url;
      img.alt = item.name || "非遗项目";
      img.loading = "lazy";
      img.decoding = "async";
      box.appendChild(img);
    }
    return box;
  }

  /** 汉字封面里破图时只移除图片、保留已绘制的占位（F-03 mode:"cover"） */
  function bindCoverFallback(root) {
    if (!root || !root.querySelectorAll) return;
    Array.prototype.forEach.call(root.querySelectorAll("img.cover-photo"), function (img) {
      function settle() {
        if (img.naturalWidth > 0) img.classList.add("is-loaded");
        else if (window.HeritageStates) window.HeritageStates.imageFallback(img, { mode: "cover" });
        else img.remove();
      }
      img.addEventListener("load", settle, { once: true });
      img.addEventListener("error", settle, { once: true });
      if (img.complete) settle();
    });
  }

  window.UIPlaceholder = {
    glyphs: GLYPHS,
    categoryAccent: CATEGORY_ACCENT,
    glyphFor: glyphFor,
    accentFor: accentFor,
    seal: seal,
    coverNode: coverNode,
    bindCoverFallback: bindCoverFallback
  };
})();
