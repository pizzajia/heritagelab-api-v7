/* ============================================================
   管理后台 shell 唯一生成入口（A-01 / D-02）
   - 14 个 admin/*.html 只保留 <aside id="adminSidebar"> 占位，
     brand / nav / foot 全部由本文件按 NAV_ITEMS 生成
   - 图标统一走 icons.js 的页内 sprite（<use href="#icon-*">），
     不再在 HTML 里复制 ~10 个内联 SVG
   - 激活态不在 HTML 中硬编码：由 admin-common.js initShell(data-page)
     统一设置 is-active / aria-current
   - 无 <noscript> 时后台不可用，仍保留侧栏占位供读屏器识别
   ============================================================ */
(function () {
  "use strict";

  // D-02：后台导航由 js/routes.js 唯一元数据派生
  var NAV_ITEMS = window.HeritageRoutes.adminNav().map(function (route) {
    return { key: route.section, label: route.title, href: route.href, icon: route.icon };
  });

  function node(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }

  function makeIcon(name, size, className) {
    if (window.AdminIcons) return window.AdminIcons.use(name, size, className);
    // icons.js 未加载时不渲染图标，也不复制一套内联 SVG
    return null;
  }

  function appendIcon(parent, name, size, className) {
    var svg = makeIcon(name, size, className);
    if (svg) parent.appendChild(svg);
  }

  function buildBrand() {
    var brand = node("div", "sidebar-brand");
    var link = document.createElement("a");
    link.className = "sidebar-brand-link";
    link.href = "/admin/";
    link.setAttribute("aria-label", "管理后台首页");
    var seal = node("span", "brand-seal", "遗");
    seal.setAttribute("aria-hidden", "true");
    link.appendChild(seal);
    var text = node("span", "sidebar-brand-text");
    text.appendChild(node("strong", "", "非遗文化创作工坊"));
    text.appendChild(node("small", "", "管理后台"));
    link.appendChild(text);
    brand.appendChild(link);
    return brand;
  }

  function buildNav() {
    var nav = document.createElement("nav");
    nav.className = "sidebar-nav";
    nav.setAttribute("aria-label", "管理后台导航");
    NAV_ITEMS.forEach(function (item) {
      var link = document.createElement("a");
      link.className = "nav-item";
      link.href = item.href;
      link.setAttribute("data-nav", item.key);
      appendIcon(link, item.icon, 20, "nav-icon");
      link.appendChild(node("span", "", item.label));
      nav.appendChild(link);
    });
    return nav;
  }

  function buildFoot() {
    var foot = node("div", "sidebar-foot");
    var link = document.createElement("a");
    link.className = "sidebar-public-link";
    link.href = "/";
    appendIcon(link, "external", 18, "nav-icon");
    link.appendChild(node("span", "", "返回普通网站"));
    foot.appendChild(link);
    foot.appendChild(node("p", "sidebar-note", "仅管理员可见 · 关键操作全程审计"));
    return foot;
  }

  function currentPageKey() {
    var shell = document.getElementById("adminShell");
    return shell ? (shell.getAttribute("data-page") || "") : "";
  }

  function render() {
    var aside = document.getElementById("adminSidebar");
    if (!aside || aside.getAttribute("data-shell-rendered") === "1") return;
    if (window.AdminIcons) window.AdminIcons.ensureSprite();
    var key = currentPageKey();
    while (aside.firstChild) aside.removeChild(aside.firstChild);
    aside.appendChild(buildBrand());
    var nav = buildNav();
    aside.appendChild(nav);
    aside.appendChild(buildFoot());
    aside.setAttribute("data-shell-rendered", "1");
    // 若 admin-common.js 尚未执行（initShell 尚未调用），先按 data-page 打好激活态；
    // initShell 稍后会再统一设置一次，二者结果一致。
    Array.prototype.forEach.call(nav.querySelectorAll("[data-nav]"), function (link) {
      var active = link.getAttribute("data-nav") === key;
      link.classList.toggle("is-active", active);
      if (active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    // 顶栏菜单按钮的图标也统一到 sprite
    var menuBtn = document.getElementById("menuBtn");
    if (menuBtn && window.AdminIcons) {
      while (menuBtn.firstChild) menuBtn.removeChild(menuBtn.firstChild);
      appendIcon(menuBtn, "menu", 22, "nav-icon");
    }
  }

  window.AdminShell = {
    items: NAV_ITEMS,
    render: render,
    navKey: currentPageKey
  };

  if (document.body) render();
  else document.addEventListener("DOMContentLoaded", render);
})();
