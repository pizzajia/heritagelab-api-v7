/* ============================================================
   页面元信息由唯一路由元数据派生（O-01）
   - js/routes.js 的 description / title 是唯一来源；
   - 生成 <meta name="description"> 与 Open Graph 基础标签；
   - 静态 <title> 保留作为无 JS 兜底，仅在缺失时补写。
   ============================================================ */
(function () {
  "use strict";

  function meta(name, content, property) {
    var selector = property ? 'meta[property="' + property + '"]' : 'meta[name="' + name + '"]';
    var node = document.head.querySelector(selector);
    if (!node) {
      node = document.createElement("meta");
      if (property) node.setAttribute("property", property);
      else node.setAttribute("name", name);
      document.head.appendChild(node);
    }
    node.setAttribute("content", content);
  }

  function currentRoute() {
    var routes = window.HeritageRoutes;
    if (!routes) return null;
    var path = location.pathname.replace(/^\/+/, "");
    if (!path || path.slice(-1) === "/") path += "index.html";
    var hit = routes.byPath(path);
    if (hit) return hit;
    // /admin/ 目录路径或带查询参数的其它写法兜底
    var base = path.split("/").pop();
    for (var i = 0; i < routes.routes.length; i++) {
      var r = routes.routes[i];
      if (r.path.split("/").pop() === base) return r;
    }
    return null;
  }

  function render() {
    var routes = window.HeritageRoutes;
    var route = currentRoute();
    var site = (routes && routes.siteTitle) || "AI非遗文化创作工坊";
    var tagline = (routes && routes.tagline) || "";
    var title = route ? route.title + " - " + site : site;
    var description = (route && route.description) || tagline;

    if (!document.title) document.title = title;
    meta("description", description);
    meta("", title, "og:title");
    meta("", description, "og:description");
    meta("", "website", "og:type");
    meta("", site, "og:site_name");
    meta("", location.href.split("?")[0], "og:url");
  }

  render();
})();
