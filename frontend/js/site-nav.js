/* ============================================================
   全站公共一级导航（唯一维护入口）
   - 导航顺序、文字、目标页面只在本文件的 NAV_ITEMS 里维护，
     13 个前台页面只保留占位容器，不再各写一套链接。
   - 页面里需要：<div class="nav-links" id="primaryNav" data-site-nav></div>
   - 本文件必须先于 js/auth.js 执行：它负责建好 [data-account] 容器，
     账号、额度与退出登录仍由 auth.js 渲染。
   - 后台 /admin/ 使用独立导航，不引入本文件。
   ============================================================ */
(function () {
  "use strict";

  // D-02：导航与高亮映射统一派生自 js/routes.js 唯一路由元数据
  var Routes = window.HeritageRoutes;
  var NAV_ITEMS = Routes.frontNav().map(function (route) {
    return {
      key: route.section,
      label: route.navLabel || route.title,
      page: route.path.split("/").pop()
    };
  });
  var PAGE_SECTION = Routes.pageSection();

  // 当前页面是否位于 /pages/ 目录（决定链接用 ../ 还是 pages/ 前缀）
  function inPagesDir() {
    return location.pathname.indexOf("/pages/") >= 0;
  }

  // 生成站内相对链接，保持与改造前各页面写死的地址一致
  function pageHref(page) {
    var pages = inPagesDir();
    if (page === "index.html") return pages ? "../index.html" : "index.html";
    return pages ? page : "pages/" + page;
  }

  // 当前页面文件名，站点根目录（/ 或 /index.html）视为 index.html
  function currentFile() {
    var name = location.pathname.split("/").pop();
    return name || "index.html";
  }

  // 当前页面应高亮的栏目；登录、注册页没有对应一级入口，返回空字符串
  function currentSection() {
    var section = PAGE_SECTION[currentFile()];
    return section || "";
  }

  // 渲染一级导航与账号容器
  function render() {
    var host = document.querySelector("[data-site-nav]");
    if (!host) return;

    // 页面样式表首次加载失败时仅重试一次，保留原来的相对路径和版本号。
    var stylesheet = document.querySelector("link[data-nav-style]");
    if (stylesheet && !stylesheet.dataset.retried &&
        !getComputedStyle(host).getPropertyValue("--nav-ready").trim()) {
      var retry = new URL(stylesheet.href);
      retry.searchParams.set("retry", "1");
      stylesheet.dataset.retried = "1";
      stylesheet.href = retry.href;
    }

    var section = currentSection();
    host.textContent = "";

    function addLink(parent, key, label) {
      const route = Routes.routes.find(r => !r.admin && r.key === key);
      const link = document.createElement("a");
      link.href = pageHref(route.path.split("/").pop());
      link.textContent = label || route.navLabel || route.title;
      link.dataset.nav = key;
      if (currentFile() === route.path.split("/").pop()) link.setAttribute("aria-current", "page");
      parent.appendChild(link);
      return route.section === section;
    }

    function group(label, keys) {
      const menu = document.createElement("details");
      menu.className = "loom-group";
      const summary = document.createElement("summary");
      summary.textContent = label;
      const panel = document.createElement("div");
      keys.forEach(key => {
        if (addLink(panel, key)) menu.classList.add("loom-current");
      });
      menu.append(summary, panel);
      host.appendChild(menu);
    }
    addLink(host, "home");
    group("探索非遗", ["heritage", "heritage-submit"]);
    // G7：AI 问答不再作为顶部独立入口，原 chat.html 与站内链接继续保留
    group("AI 工坊", ["image"]);
    group("作品社区", ["works", "upload", "my-works"]);
    addLink(host, "shop");
    addLink(host, "about", "关于");

    // 账号区：登录、注册、昵称、额度与退出登录由 auth.js 继续渲染
    var slot = document.createElement("div");
    slot.className = "nav-account";
    slot.setAttribute("data-account", "");
    host.appendChild(slot);
  }

  function closeMenus(event) {
    document.querySelectorAll("[data-site-nav] details[open]").forEach(menu => {
      if (!menu.contains(event.target)) menu.open = false;
    });
  }
  document.addEventListener("click", closeMenus);
  document.addEventListener("focusin", closeMenus);
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    // 真实键盘事件目标为聚焦元素；防御程序化派发到 document 等非 Element 目标时缺少 closest
    const target = event.target;
    const menu = target && typeof target.closest === "function"
      ? target.closest("[data-site-nav] details[open]") : null;
    if (menu) {
      event.stopImmediatePropagation();
      menu.open = false;
      menu.querySelector("summary").focus();
    }
  }, true);

  window.HeritageNav = {
    items: NAV_ITEMS,
    pageHref: pageHref,
    currentFile: currentFile,
    currentSection: currentSection,
    render: render
  };

  // 立即渲染：本文件总是放在页面 body 或 defer 脚本中，此时导航容器已经存在
  if (document.body) {
    render();
  } else {
    document.addEventListener("DOMContentLoaded", render);
  }
})();
