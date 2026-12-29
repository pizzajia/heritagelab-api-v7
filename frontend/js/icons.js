/* ============================================================
   全站图标单一来源（A-01 / A-04 / O-04）
   - 统一 viewBox=0 0 24 24 / fill=none / stroke=currentColor / stroke-width=1.8
   - 由本文件在页面内注入 <svg><defs><symbol id="icon-*"></symbol></defs></svg>
     sprite，避免外链 <use href="*.svg#id"> 的 CORS 与缓存差异（A-07）
   - 业务代码只用 AdminIcons.use(name) 生成 <svg><use href="#icon-name"></use></svg>
   - admin-common.js 的 icon() 保留为兼容包装，内部委托本表
   ============================================================ */
(function () {
  "use strict";

  var SVG_NS = "http://www.w3.org/2000/svg";

  // 唯一图标路径表：与 heritage-states.js 的 5 个状态图标合并而来
  var PATHS = {
    menu: ["M4 7h16", "M4 12h16", "M4 17h16"],
    overview: ["M4 13h6V4H4v9z", "M14 20h6v-9h-6v9z", "M4 20h6v-4H4v4z", "M14 8h6V4h-6v4z"],
    users: ["M16 20v-1a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v1", "M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z", "M22 20v-1a4 4 0 0 0-3-3.87", "M16 3.13a4 4 0 0 1 0 7.75"],
    audit: ["M9 4h10a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h4", "M8 2h8v4H8z", "M7 12h8", "M7 16h6"],
    logout: ["M10 17l5-5-5-5", "M15 12H3", "M15 4h4a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-4"],
    external: ["M14 4h6v6", "M20 4l-9 9", "M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"],
    refresh: ["M20 11a8 8 0 0 0-14.9-3", "M4 4v4h4", "M4 13a8 8 0 0 0 14.9 3", "M20 20v-4h-4"],
    back: ["M19 12H5", "M12 19l-7-7 7-7"],
    shield: ["M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z", "M9 12l2 2 4-4"],
    lock: ["M6 11h12a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1z", "M8 11V7a4 4 0 0 1 8 0v4"],
    alert: ["M12 3l10 18H2L12 3z", "M12 9v5", "M12 17.5h.01"],
    error: ["M12 3 2.8 20h18.4L12 3z", "M12 9v5", "M12 17.5h.01"],
    inbox: ["M4 5h16l2 9v5a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1v-5l2-9z", "M3 14h5l2 3h4l2-3h5"],
    empty: ["M4 5h16l2 9v5a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1v-5l2-9z", "M3 14h5l2 3h4l2-3h5"],
    success: ["M20 6 9 17l-5-5"],
    offline: ["M3 3 21 21", "M8.5 8.5A6 6 0 0 0 5 12", "M12 18h.01", "M16.7 11.1A6 6 0 0 0 13.8 9"],
    info: ["M12 16v-4", "M12 8h.01", "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0z"],
    close: ["M6 6l12 12", "M18 6L6 18"],
    chevronLeft: ["M15 18l-6-6 6-6"],
    chevronRight: ["M9 18l6-6-6-6"],
    check: ["M20 6L9 17l-5-5"],
    file: ["M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z", "M14 2v6h6"],
    image: ["M3 5h18v14H3z", "M8.5 10a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z", "M21 15l-5-5L5 19"],
    chat: ["M21 15a2 2 0 0 1-2 2H8l-5 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"],
    eye: ["M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z", "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z"],
    eyeOff: ["M3 3l18 18", "M10.6 5.2A10.9 10.9 0 0 1 12 5c6 0 10 7 10 7a17.7 17.7 0 0 1-3.1 4.1", "M6.5 6.9A17.4 17.4 0 0 0 2 12s4 7 10 7a9.8 9.8 0 0 0 4.1-.9", "M9.9 9.9a3 3 0 0 0 4.2 4.2"],
    search: ["M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16z", "M21 21l-4.3-4.3"],
    heritage: ["M4 5a2 2 0 0 1 2-2h12v18H6a2 2 0 0 1-2-2z", "M8 7h8", "M8 11h8", "M8 15h5"],
    submissions: ["M4 5a2 2 0 0 1 2-2h9l5 5v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z", "M14 3v6h6", "M8 13h8", "M8 17h6"],
    artworks: ["M3 5h18v14H3z", "M8.5 10a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z", "M21 15l-5-5L5 19"],
    chart: ["M4 20V10", "M10 20V4", "M16 20v-7", "M22 20H2"],
    system: ["M4 4h16v6H4z", "M4 14h16v6H4z", "M8 7h.01", "M8 17h.01"],
    edit: ["M12 20h9", "M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"],
    plus: ["M12 5v14", "M5 12h14"],
    trash: ["M3 6h18", "M8 6V4h8v2", "M19 6l-1 14H6L5 6", "M10 11v6", "M14 11v6"],
    save: ["M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z", "M17 21v-8H7v8", "M7 3v5h8"],
    history: ["M3 12a9 9 0 1 0 3-6.7", "M3 4v5h5", "M12 7v5l3 2"],
    link: ["M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.5 1.5", "M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.5-1.5"],
    backup: ["M4 7c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3z", "M4 7v10c0 1.7 3.6 3 8 3s8-1.3 8-3V7", "M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"]
  };

  var sprite = null;

  function ensureSprite() {
    if (sprite && document.body.contains(sprite)) return sprite;
    sprite = document.getElementById("adminIconSprite");
    if (sprite) return sprite;
    sprite = document.createElementNS(SVG_NS, "svg");
    sprite.id = "adminIconSprite";
    sprite.setAttribute("class", "admin-icon-sprite");
    sprite.setAttribute("aria-hidden", "true");
    sprite.setAttribute("focusable", "false");
    var defs = document.createElementNS(SVG_NS, "defs");
    Object.keys(PATHS).forEach(function (name) {
      var symbol = document.createElementNS(SVG_NS, "symbol");
      symbol.setAttribute("id", "icon-" + name);
      symbol.setAttribute("viewBox", "0 0 24 24");
      PATHS[name].forEach(function (d) {
        var path = document.createElementNS(SVG_NS, "path");
        path.setAttribute("d", d);
        symbol.appendChild(path);
      });
      defs.appendChild(symbol);
    });
    sprite.appendChild(defs);
    document.body.appendChild(sprite);
    return sprite;
  }

  // 生成 <svg><use href="#icon-name"></use></svg>
  function use(name, size, className) {
    ensureSprite();
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", String(size || 20));
    svg.setAttribute("height", String(size || 20));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    if (className) svg.setAttribute("class", className);
    var ref = document.createElementNS(SVG_NS, "use");
    ref.setAttribute("href", "#icon-" + (PATHS[name] ? name : "alert"));
    svg.appendChild(ref);
    return svg;
  }

  // 兼容旧调用：返回独立的 path 型 svg（不依赖 sprite），用于第三方/导出场景
  function legacy(name, size) {
    var paths = PATHS[name] || PATHS.alert;
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", String(size || 20));
    svg.setAttribute("height", String(size || 20));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    paths.forEach(function (d) {
      var p = document.createElementNS(SVG_NS, "path");
      p.setAttribute("d", d);
      svg.appendChild(p);
    });
    return svg;
  }

  // 前台用 UIIcons，后台沿用 AdminIcons 别名，指向同一个表
  window.UIIcons = {
    paths: PATHS,
    ensureSprite: ensureSprite,
    use: use,
    legacy: legacy
  };
  window.AdminIcons = window.UIIcons;
})();
