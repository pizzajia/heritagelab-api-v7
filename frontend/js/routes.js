/* ============================================================
   全站路由元数据唯一来源（D-02 / O-01）
   - 前台高亮映射、登录跳转白名单、后台 data-page 键、description/OG
     全部由此派生，新增页面只需改这一处
   - 字段：{ key, path, section, requiresLogin, title, description, icon, admin, nav }
   ============================================================ */
(function () {
  "use strict";

  var SITE_TITLE = "AI非遗文化创作工坊";
  var TAGLINE = "宣纸、墨色、朱砂与鎏金之间的非遗数字工坊";

  var ROUTES = [
    { key: "home", path: "index.html", section: "home", navLabel: "首页", title: "非遗画廊",
      description: "精选剪纸、苏绣、青花瓷、皮影戏等非遗主题，走进 AI 非遗文化创作工坊。", nav: true },
    { key: "heritage", path: "pages/heritage.html", section: "heritage", navLabel: "非遗图录", title: "非遗文化图录",
      description: "按分类、关键词检索非遗项目图录与详情资料。", nav: true, icon: "heritage" },
    { key: "heritage-submit", path: "pages/heritage-submit.html", section: "heritage", title: "投稿非遗项目",
      description: "提交非遗项目资料与权威来源，查看投稿审核意见。", requiresLogin: true },
    // G7：保留原有问答页面、路由与登录白名单，但不再作为顶部独立导航入口
    { key: "chat", path: "pages/chat.html", section: "chat", navLabel: "AI 问答", title: "AI 非遗问答",
      description: "围绕非遗项目资料进行有出处的 AI 问答。", icon: "chat" },
    { key: "image", path: "pages/image-create.html", section: "image", navLabel: "AI 创作", title: "AI 非遗创作工坊",
      description: "以非遗项目为灵感生成图片、剪纸作品并发布。", nav: true, icon: "image" },
    { key: "shop", path: "pages/shop.html", section: "shop", navLabel: "小掌柜", title: "非遗小掌柜",
      description: "在非遗纹样搭配小游戏里认识传统工艺与器物。", nav: true, icon: "shop" },
    { key: "works", path: "pages/works.html", section: "works", navLabel: "作品集", title: "作品广场",
      description: "浏览全部公开作品，按关键词与来源筛选。", nav: true, icon: "artworks" },
    { key: "artwork-detail", path: "pages/artwork-detail.html", section: "works", title: "作品详情",
      description: "查看作品图片、标题、简介与发布信息。" },
    { key: "my-works", path: "pages/my-works.html", section: "works", title: "我的作品",
      description: "查看与管理自己发布或保存的作品。", requiresLogin: true },
    { key: "upload", path: "pages/upload.html", section: "upload", navLabel: "上传作品", title: "上传作品",
      description: "上传图片并发布为公开作品。", nav: true, icon: "upload" },
    { key: "about", path: "pages/about.html", section: "about", navLabel: "关于我们", title: "关于我们",
      description: "了解 AI 非遗文化创作工坊的项目背景与使用说明。", nav: true, icon: "about" },
    { key: "login", path: "pages/login.html", section: "", title: "登录",
      description: "登录 AI 非遗文化创作工坊账号。" },
    { key: "register", path: "pages/register.html", section: "", title: "注册",
      description: "注册 AI 非遗文化创作工坊账号。" },

    // 管理后台：与 admin-shell.js 的 NAV_ITEMS 一一对应
    { key: "overview", path: "admin/", section: "overview", title: "数据概览", admin: true, nav: true,
      href: "/admin/", icon: "overview", description: "查看用户、非遗资料、作品与 AI 使用概况。" },
    { key: "users", path: "admin/users.html", section: "users", title: "用户管理", admin: true, nav: true,
      href: "/admin/users.html", icon: "users", description: "查询与管理注册用户。" },
    { key: "heritage-admin", path: "admin/heritage.html", section: "heritage", title: "资料管理", admin: true, nav: true,
      href: "/admin/heritage.html", icon: "heritage", description: "维护非遗资料草稿、来源、授权与发布。" },
    { key: "submissions", path: "admin/submissions.html", section: "submissions", title: "投稿审核", admin: true, nav: true,
      href: "/admin/submissions.html", icon: "submissions", description: "初审、复审与发布用户投稿。" },
    { key: "artworks-admin", path: "admin/artworks.html", section: "artworks", title: "作品审核", admin: true, nav: true,
      href: "/admin/artworks.html", icon: "artworks", description: "审核、下架与恢复公开作品。" },
    { key: "ai-usage", path: "admin/ai-usage.html", section: "ai-usage", title: "AI 使用统计", admin: true, nav: true,
      href: "/admin/ai-usage.html", icon: "chart", description: "查看 AI 问答与图片生成的调用记录。" },
    { key: "system", path: "admin/system.html", section: "system", title: "文件与系统", admin: true, nav: true,
      href: "/admin/system.html", icon: "system", description: "检查临时文件、孤儿文件与系统备份。" },
    { key: "audit", path: "admin/audit-logs.html", section: "audit", title: "操作日志", admin: true, nav: true,
      href: "/admin/audit-logs.html", icon: "audit", description: "检索后台关键操作审计日志。" }
  ];

  function byKey(key) {
    for (var i = 0; i < ROUTES.length; i += 1) if (ROUTES[i].key === key) return ROUTES[i];
    return null;
  }

  function byPath(path) {
    var normalized = String(path || "").replace(/^\/+/, "");
    for (var i = 0; i < ROUTES.length; i += 1) if (ROUTES[i].path === normalized) return ROUTES[i];
    return null;
  }

  function frontNav() {
    return ROUTES.filter(function (r) { return !r.admin && r.nav; });
  }

  function adminNav() {
    return ROUTES.filter(function (r) { return r.admin && r.nav; });
  }

  // 前台高亮映射：文件名 → section
  function pageSection() {
    var map = {};
    ROUTES.forEach(function (r) {
      if (r.admin) return;
      map[r.path.split("/").pop()] = r.section;
    });
    return map;
  }

  // auth.js 的 next= 白名单：只允许本站已登记的前台页面
  function authPaths() {
    return ROUTES.filter(function (r) { return !r.admin; }).map(function (r) { return r.path; });
  }

  // 4 档响应式断点唯一常量（I-01）
  var BREAKPOINTS = { xs: 480, sm: 768, md: 1024, lg: 1280 };

  window.HeritageRoutes = {
    routes: ROUTES,
    siteTitle: SITE_TITLE,
    tagline: TAGLINE,
    breakpoints: BREAKPOINTS,
    byKey: byKey,
    byPath: byPath,
    frontNav: frontNav,
    adminNav: adminNav,
    pageSection: pageSection,
    authPaths: authPaths
  };
})();
