/* 非遗展示的公共视觉工具（首页与图录页共用）。
 * 只负责“怎么画”：封面占位、色彩、地区简写、文本转义。
 * 不含任何文化资料，资料一律来自接口。
 * F-04：印章式汉字封面 / 分类主色已上提为全站 Placeholder 组件
 *       （js/placeholder.js 的 window.UIPlaceholder，色值在 css/tokens.css）。
 */
window.HeritageVisual = (function () {
  var placeholder = window.UIPlaceholder || {};

  function escapeHtml(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function glyphFor(item) {
    return placeholder.glyphFor ? placeholder.glyphFor(item) : "遗";
  }

  function accentFor(item) {
    return placeholder.accentFor ? placeholder.accentFor(item) : "var(--color-brand)";
  }

  /* 地区简写：卡片空间有限，只保留第一段，枚举时加“等” */
  function shortRegion(region) {
    const text = String(region || "").trim();
    if (!text) return "";
    const paren = text.indexOf("（");
    if (paren > 0) return text.slice(0, paren);
    const comma = text.indexOf("，");
    if (comma > 0) return text.slice(0, comma) + "等";
    return text;
  }

  /* 卡片上的“地区 · 级别年份”一行 */
  function cardMeta(item) {
    const parts = [];
    const region = item.display_region || shortRegion(item.region);
    if (region) parts.push(region);
    if (item.note) parts.push(item.note);
    else if (item.level) parts.push(item.level);
    return parts.join(" · ");
  }

  /* 详情页的“类别 · 级别 · 地区”一行 */
  function detailMeta(item) {
    return [item.category, item.level, item.region]
      .filter(function (value) { return value && String(value).trim(); })
      .join(" · ");
  }

  function truncate(text, max) {
    const value = String(text || "").trim();
    if (value.length <= max) return value;
    return value.slice(0, max).replace(/[，。、；：]$/, "") + "…";
  }

  /* 字符串版印章封面：保留给仍需 innerHTML 拼接的详情/同类项目区块 */
  function coverMarkup(item, extraClass, photo = "") {
    return (
      '<div class="cover ' + (extraClass || "") + ' cover--placeholder" style="--accent: ' + accentFor(item) + '">' +
        '<span class="cover-grid" aria-hidden="true"></span>' +
        '<span class="cover-glyph" aria-hidden="true">' + escapeHtml(glyphFor(item)) + '</span>' +
        '<span class="cover-seal" aria-hidden="true">非遗</span>' +
        '<span class="cover-frame" aria-hidden="true"></span>' +
        photo +
      '</div>'
    );
  }

  // S8.4 修复：把图片放进定位容器，加载成功前一直显示原有的汉字封面。
  function photoMarkup(item) {
    if (!item.image_url) return "";
    return (
      '<img class="cover-photo" src="' + escapeHtml(item.image_url) + '"' +
      ' alt="' + escapeHtml(item.name || "非遗项目") + '" loading="lazy" decoding="async">'
    );
  }

  function coverWithImage(item, extraClass) {
    return coverMarkup(item, extraClass, photoMarkup(item));
  }

  /* A-08 / F-04：<template> 渲染用的 DOM 版封面，唯一实现在全站 Placeholder */
  function coverNode(item, extraClass) {
    if (placeholder.coverNode) return placeholder.coverNode(item, extraClass);
    return null;
  }

  // F-03 / F-04：汉字封面破图兜底委托全站 Placeholder
  function bindCoverFallback(root) {
    if (placeholder.bindCoverFallback) return placeholder.bindCoverFallback(root);
  }

  return {
    escapeHtml: escapeHtml,
    glyphFor: glyphFor,
    accentFor: accentFor,
    shortRegion: shortRegion,
    cardMeta: cardMeta,
    detailMeta: detailMeta,
    truncate: truncate,
    coverMarkup: coverMarkup,
    photoMarkup: photoMarkup,
    coverWithImage: coverWithImage,
    coverNode: coverNode,
    bindCoverFallback: bindCoverFallback,
  };
})();
