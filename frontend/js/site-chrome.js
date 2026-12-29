/* ============================================================
   前台公共外框唯一注入入口（A-02 / K-02）
   - 13 个前台页面只保留 <div data-site-header></div> 与
     <div data-site-footer></div> 占位，navbar / footer / skip-link
     由本文件在 DOMContentLoaded 前用 DOM API 生成（不用 document.write）
   - 生成顺序早于 site-nav.js：后者需要 [data-site-nav] 容器
   - <noscript> 提供纯 HTML 兜底导航
   - 路由元数据迁移到 js/routes.js 后，本文件改从 HeritageRoutes 派生（D-02）
   ============================================================ */
(function () {
  "use strict";

  function inPagesDir() {
    return location.pathname.indexOf("/pages/") >= 0;
  }

  function rootHref() {
    return inPagesDir() ? "../index.html" : "index.html";
  }

  function pageHref(page) {
    return inPagesDir() ? page : "pages/" + page;
  }

  // D-02：兜底导航与正常导航同源（js/routes.js）
  var FALLBACK_NAV = window.HeritageRoutes.frontNav().map(function (route) {
    return { label: route.navLabel || route.title, page: route.path.split("/").pop() };
  });

  function node(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }

  function buildHeader() {
    var header = document.createElement("header");
    var nav = node("nav", "navbar");
    var brand = document.createElement("a");
    brand.className = "brand";
    brand.href = rootHref();
    brand.textContent = "非遗工坊";
    nav.appendChild(brand);

    var toggle = node("button", "nav-toggle", "菜单");
    toggle.type = "button";
    toggle.setAttribute("aria-controls", "primaryNav");
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-label", "打开导航菜单");
    nav.appendChild(toggle);

    var links = node("div", "nav-links");
    links.id = "primaryNav";
    links.setAttribute("data-site-nav", "");
    nav.appendChild(links);
    header.appendChild(nav);

    // 无 JS 时的兜底导航
    var noscript = document.createElement("noscript");
    var fallback = node("nav", "navbar navbar--noscript");
    fallback.setAttribute("aria-label", "站点导航（无脚本）");
    FALLBACK_NAV.forEach(function (item) {
      var a = document.createElement("a");
      a.href = item.page === "index.html" ? rootHref() : pageHref(item.page);
      a.textContent = item.label;
      fallback.appendChild(a);
    });
    noscript.appendChild(fallback);
    header.appendChild(noscript);
    return header;
  }

  function buildFooter() {
    var footer = node("footer", "footer");
    footer.appendChild(node("p", "", "AI 非遗文化创作工坊 · 版权所有"));
    var links = node("nav");
    links.setAttribute("aria-label", "页脚导航");
    [["首页", ""], ["非遗图录", "heritage.html"], ["项目投稿", "heritage-submit.html"],
     ["我的作品", "my-works.html"], ["关于我们", "about.html"]].forEach(function (pair) {
      var a = node("a", "", pair[0]);
      a.href = pair[1] ? pageHref(pair[1]) : rootHref();
      links.appendChild(a);
    });
    footer.appendChild(links);
    return footer;
  }

  function buildSkipLink() {
    var link = node("a", "skip-link", "跳到主要内容");
    link.href = "#mainContent";
    return link;
  }

  // D-01：MPA 感知性能——原生 Speculation Rules 预取站内链接，
  // 不支持该 API 的浏览器会忽略未知 type 的 script，属轻量回退
  function injectPrefetch() {
    if (document.querySelector('script[type="speculationrules"]')) return;
    var rules = document.createElement("script");
    rules.type = "speculationrules";
    rules.textContent = JSON.stringify({
      prefetch: [{
        source: "document",
        where: { and: [{ href_matches: "/*" }, { not: { href_matches: "/api/*" } }, { not: { href_matches: "/admin/*" } }] },
        eagerness: "moderate"
      }]
    });
    document.head.appendChild(rules);
  }

  function render() {
    injectPrefetch();
    var headerHost = document.querySelector("[data-site-header]");
    var footerHost = document.querySelector("[data-site-footer]");
    if (!headerHost && !footerHost) return;

    // skip-link 必须是 body 的第一个可聚焦元素
    if (!document.querySelector("a.skip-link[href='#mainContent']")) {
      document.body.insertBefore(buildSkipLink(), document.body.firstChild);
    }

    if (headerHost && !headerHost.hasChildNodes()) {
      headerHost.replaceWith(buildHeader());
    }
    if (footerHost && !footerHost.hasChildNodes()) {
      footerHost.replaceWith(buildFooter());
    }

    // 主内容区可接收 skip-link 焦点（K-02）
    var main = document.querySelector("main");
    if (main && !main.id) {
      main.id = "mainContent";
      main.setAttribute("tabindex", "-1");
    }
  }

  window.HeritageChrome = { render: render, fallbackNav: FALLBACK_NAV, rootHref: rootHref };

  if (document.body) render();
  else document.addEventListener("DOMContentLoaded", render);
})();
