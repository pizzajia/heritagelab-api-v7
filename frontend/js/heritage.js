/* 非遗文化图录：列表（搜索 / 分类 / 分页）与详情共用本文件。
 *
 * 数据全部来自后端接口，不在前端硬编码任何文化资料：
 *   GET /api/heritage?q=&category=&page=&page_size=9
 *   GET /api/heritage/{id}
 *   GET /api/heritage?category=…&page_size=20   （详情页"同类项目"）
 *
 * URL 参数 q / category / page / id 与页面状态保持同步，
 * 从列表进入详情再返回时可以恢复原来的筛选与页码。
 */
(function () {
  const visual = window.HeritageVisual;
  const params = new URLSearchParams(location.search);
  const pageParam = params.get("page") ?? "1";

  const state = {
    q: params.get("q") || "",
    category: params.get("category") || "",
    page: /^\d+$/.test(pageParam) ? Number(pageParam) : 0,
    id: params.get("id") || "",
  };

  const el = {
    results: document.getElementById("results"),
    status: document.getElementById("status"),
    filters: document.getElementById("filters"),
    pages: document.getElementById("pages"),
    form: document.getElementById("searchForm"),
    input: document.getElementById("searchInput"),
    reset: document.getElementById("resetLink"),
    title: document.getElementById("pageTitle"),
    lead: document.getElementById("pageLead"),
    crumb: document.getElementById("crumbCurrent"),
    filterRow: document.querySelector(".filter-row"),
  };

  if (el.input) el.input.value = state.q;

  const guide = window.HeritageGuide;
  const entry = document.getElementById("archiveGuide");
  if (entry && guide && guide.openMenu) {
    entry.hidden = false;
    entry.addEventListener("click", guide.openMenu);
  }

  function jump(label, target) {
    return { label, run() {
      target.tabIndex = -1;
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: "center" });
    } };
  }

  function visit(label, changes) {
    return { label, run() { location.href = urlFor(changes); } };
  }

  function guideList(data) {
    if (!entry || !guide || !guide.setContext) return;
    const filter = [state.category, state.q].filter(Boolean).join(" · ");
    entry.textContent = "非遗向导 · " + (filter ? "探索" + filter : "带我逛图录");
    const actions = [
      { label: "搜索项目", run() { el.input.focus(); el.input.select(); } },
      jump("按分类浏览", el.filters)
    ];
    if (filter) actions.push(visit("清除筛选", { category: null, q: null, page: null, id: null }));
    data.items.slice(0, 3).forEach(item => actions.push(visit(item.name, { id: item.id })));
    const title = filter ? "「" + filter + "」" : "非遗图录";
    guide.setContext(title + (data.total
      ? "共 " + data.total + " 项。可以按分类浏览，或直接打开本页的项目。"
      : "暂无匹配项目。试试更短的关键词，或清除筛选。"), actions);
  }

  function guideDetail(item) {
    if (!entry || !guide || !guide.setContext) return;
    entry.textContent = "非遗向导 · 了解" + item.name;
    const actions = Array.from(el.results.querySelectorAll(".detail-section h2"),
      heading => jump(heading.textContent, heading));
    if (item.category) actions.push(visit("同类项目", { category: item.category, q: null, page: null, id: null }));
    actions.push({ label: "以此创作", icon: "brush", run() {
      location.href = "image-create.html?heritage_id=" + encodeURIComponent(item.id);
    } }, visit("返回图录", { id: null }));
    guide.setContext("正在浏览「" + item.name + "」。选择下方条目查看资料，也可以在输入框提问。",
      actions, "例如：" + item.name + "有哪些特点？");
  }

  /* 生成链接：把当前状态与本次修改合并，值为空则删除该参数 */
  function urlFor(changes) {
    const url = new URL("heritage.html", location.href);
    const next = Object.assign({}, state, changes || {});
    ["q", "category", "page", "id"].forEach(function (key) {
      if (next[key]) url.searchParams.set(key, next[key]);
    });
    return url.href;
  }

  function setStatus(text, extraLink) {
    if (!el.status) return;
    el.status.hidden = false;
    el.status.textContent = text || "";
    if (extraLink) {
      const a = document.createElement("a");
      a.className = "text-link";
      a.href = extraLink.href;
      a.textContent = extraLink.label;
      el.status.append(" ", a);
    }
  }

  // A-08：<template> + textContent，消除 innerHTML 字符串拼接
  function cardMarkup(item) {
    const href = urlFor({ id: item.id });
    const node = window.UI.fromTemplate("heritageCardTpl", function (fragment) {
      const article = fragment.querySelector(".heritage-card");
      article.dataset.category = item.category || "";
      const coverLink = fragment.querySelector("[data-field='coverHref']");
      coverLink.href = href;
      coverLink.appendChild(visual.coverNode(item, "cover--card"));
      fragment.querySelector("[data-field='category']").textContent = item.category || "";
      const titleLink = fragment.querySelector("[data-text='name']");
      titleLink.href = href;
      titleLink.textContent = item.name || "";
      fragment.querySelector("[data-field='region']").textContent = item.region || "";
      fragment.querySelector("[data-field='desc']").textContent = visual.truncate(item.description, 72);
      const level = fragment.querySelector("[data-field='level']");
      if (item.level) level.textContent = item.level;
      else level.remove();
      fragment.querySelector("[data-field='linkHref']").href = href;
    });
    // 模板缺失时 fromTemplate 返回 null；直接交给 replaceChildren 会渲染成一串 "null" 文本。
    // 这里抛错走统一的失败提示，而不是把 null 写进页面。
    if (!node) throw new Error("缺少 #heritageCardTpl 卡片模板");
    return node;
  }

  function miniCardMarkup(item) {
    const href = urlFor({ id: item.id });
    return (
      '<a class="mini-card" href="' + href + '">' +
        visual.coverWithImage(item, "cover--mini") +
        '<span class="mini-body">' +
          '<span class="mini-name">' + visual.escapeHtml(item.name) + "</span>" +
          '<span class="mini-meta">' + visual.escapeHtml(visual.cardMeta(item)) + "</span>" +
        "</span>" +
      "</a>"
    );
  }

  function renderFilters(categories, current) {
    if (!el.filters) return;
    const all = [""].concat(categories);
    el.filters.replaceChildren.apply(el.filters, all.map(function (name) {
      const link = window.UI.el("a", "filter-chip", name || "全部");
      link.href = urlFor({ category: name, page: null });
      if (name === current) link.setAttribute("aria-current", "true");
      return link;
    }));
  }

  // F-02：唯一骨架实现为 HeritageStates.showLoading 的 hs-skeleton-* 体系
  function renderSkeleton(count) {
    el.results.className = "heritage-grid is-loading";
    window.HeritageStates.showLoading(el.results, {
      layout: "cards", count: count || 6, message: "正在加载非遗项目…"
    });
  }

  // S8.4 修复：所有异常路径都要撤下骨架屏，并提供可点击的恢复入口。
  function showListNotice(message, href, label) {
    el.results.className = "heritage-grid";
    el.results.replaceChildren();
    if (el.pages) el.pages.replaceChildren();
    setStatus(message, { href: href, label: label });
  }

  function showInvalidPage() {
    showListNotice("该页不存在，请返回第一页。", urlFor({ page: null }), "返回第一页");
  }

  function renderList(data) {
    renderFilters(data.categories || [], state.category);

    const total = data.total || 0;
    if (total > 0 && !data.items.length) {
      showInvalidPage();
      return;
    }
    const parts = ["共 " + total + " 项"];
    if (state.category) parts.push("分类：" + state.category);
    if (state.q) parts.push("关键词：" + state.q);
    setStatus(parts.join(" · "));
    if (el.reset) el.reset.hidden = !(state.category || state.q);

    el.results.className = "heritage-grid";
    guideList(data);
    if (!total) {
      window.HeritageStates.showEmpty(el.results, {
        title: "没有找到符合条件的项目",
        description: "可以换一个关键词，或清除分类筛选后重试。",
        illustration: "search",
        actions: [{ label: "清除筛选", solid: true, href: urlFor({ q: null, category: null, page: null }) }]
      });
      if (el.pages) el.pages.innerHTML = "";
      return;
    }

    el.results.replaceChildren.apply(el.results, data.items.map(cardMarkup));
    visual.bindCoverFallback(el.results);
    renderPager(data);
  }

  function renderPager(data) {
    if (!el.pages) return;
    const count = Math.max(1, Math.ceil((data.total || 0) / (data.page_size || 9)));
    if (count <= 1) {
      el.pages.innerHTML = "";
      return;
    }
    let html = "";
    if (data.page > 1) {
      html += '<a class="pager-step" href="' + urlFor({ page: data.page - 1 }) + '" rel="prev">← 上一页</a>';
    }
    for (let i = 1; i <= count; i++) {
      html += '<a class="pager-num" href="' + urlFor({ page: i }) + '"' +
        (i === data.page ? ' aria-current="page"' : "") + ">" + i + "</a>";
    }
    if (data.page < count) {
      html += '<a class="pager-step" href="' + urlFor({ page: data.page + 1 }) + '" rel="next">下一页 →</a>';
    }
    el.pages.innerHTML = html;
  }

  /* S8.4 修复：只提取末尾的环节总数说明，保留同一段中的最后一道工序。 */
  function renderSteps(text) {
    const value = String(text || "").trim();
    const summary = value.match(/[。；→]\s*(共\s*[\d一二三四五六七八九十]+\s*个\s*(?:主要)?环节[^→]*)$/);
    const note = summary ? summary[1] : "";
    const steps = summary ? value.slice(0, summary.index) : value;
    const parts = steps.split("→").map(function (s) { return s.trim(); }).filter(Boolean);
    if (parts.length < 3) {
      return '<p class="detail-text">' + visual.escapeHtml(text) + "</p>";
    }
    return '<ol class="craft-steps">' + parts.map(function (step) {
      return "<li>" + visual.escapeHtml(step) + "</li>";
    }).join("") + "</ol>" +
      (note ? '<p class="steps-note">' + visual.escapeHtml(note) + "</p>" : "");
  }

  function section(title, inner, extraClass) {
    return '<section class="detail-section ' + (extraClass || "") + '">' +
      "<h2>" + visual.escapeHtml(title) + "</h2>" + inner + "</section>";
  }

  function renderDetail(item) {
    document.body.dataset.view = "detail";
    document.title = item.name + " · 非遗图录";
    if (el.title) el.title.textContent = item.name;
    if (el.lead) el.lead.textContent = "";
    if (el.form) el.form.hidden = true;
    if (el.filterRow) el.filterRow.hidden = true;
    if (el.status) el.status.hidden = true;
    if (el.reset) el.reset.hidden = true;
    if (el.pages) el.pages.innerHTML = "";

    const backHref = urlFor({ id: null });
    // 页面顶部的面包屑同时承担“返回图录”的入口
    if (el.crumb) {
      el.crumb.innerHTML = '<a href="' + backHref + '">非遗图录</a>' +
        "<span>/</span><span>" + visual.escapeHtml(item.name) + "</span>";
    }
    const sections = [];
    if (item.history) {
      sections.push(section("历史沿革", '<p class="detail-text">' + visual.escapeHtml(item.history) + "</p>"));
    }
    if (item.craft_process) {
      sections.push(section("制作工艺与表演实践", renderSteps(item.craft_process)));
    }
    if (item.pattern) {
      sections.push(section("传统纹样与艺术意象", '<p class="detail-text">' + visual.escapeHtml(item.pattern) + "</p>"));
    }
    if (item.color) {
      sections.push(section("色彩美学", '<p class="detail-text">' + visual.escapeHtml(item.color) + "</p>"));
    }
    if (item.source) {
      sections.push(section("资料来源", '<p class="detail-text detail-source">' + visual.escapeHtml(item.source) + "</p>"));
    }
    const body = sections.length
      ? '<div class="detail-sections">' + sections.join("") + "</div>"
      : '<div class="state-box" data-hs-state="empty"><h2>扩展资料整理中</h2><p>该项目的详情资料尚未录入，后续会补充历史、工艺与纹样内容。</p></div>';

    el.results.className = "detail-wrap";
    el.results.innerHTML =
      '<article class="heritage-detail">' +
        '<header class="detail-head">' +
          '<div class="detail-cover-wrap">' + visual.coverWithImage(item, "cover--detail") + "</div>" +
          '<div class="detail-intro">' +
            '<p class="detail-kicker">' + visual.escapeHtml(visual.detailMeta(item)) + "</p>" +
            "<h1>" + visual.escapeHtml(item.name) + "</h1>" +
            '<p class="detail-desc">' + visual.escapeHtml(item.description || "") + "</p>" +
            '<div class="detail-actions">' +
              '<a class="btn btn-solid" href="chat.html?heritage_id=' + encodeURIComponent(item.id) + '">向 AI 了解' + visual.escapeHtml(item.name) + "</a>" +
              '<a class="btn" href="image-create.html?heritage_id=' + encodeURIComponent(item.id) + '">以' + visual.escapeHtml(item.name) + "为灵感创作</a>" +
              '<a class="btn" href="' + backHref + '">← 返回图录</a>' +
            "</div>" +
          "</div>" +
        "</header>" +
        body +
      "</article>";

    visual.bindCoverFallback(el.results);
  }

  async function loadList() {
    if (!Number.isSafeInteger(state.page) || state.page < 1) {
      showInvalidPage();
      return;
    }
    renderSkeleton(6);
    setStatus("正在加载图录…");
    if (el.reset) el.reset.hidden = true;

    const query = new URLSearchParams({ page: state.page, page_size: 9 });
    if (state.q) query.set("q", state.q);
    if (state.category) query.set("category", state.category);

    const res = await apiRequest("/heritage?" + query.toString());
    if (res.status === 422) {
      showListNotice("搜索词或分类参数有误，请清除筛选后重试。", "heritage.html", "清除筛选");
      return;
    }
    if (res.status !== 200 || !res.data || res.data.code !== 0) {
      throw new Error("图录接口异常");
    }
    renderList(res.data.data);
  }

  async function loadDetail(id) {
    renderSkeleton(2);
    setStatus("正在加载项目详情…");

    const res = await apiRequest("/heritage/" + encodeURIComponent(id));
    if (res.status === 404 || res.status === 422) {
      document.body.dataset.view = "detail";
      el.results.className = "detail-wrap";
      window.HeritageStates.showEmpty(el.results, {
        title: res.status === 404 ? "未找到该非遗项目" : "链接参数有误",
        description: "该项目可能已调整，或链接中的编号不正确。",
        illustration: "search",
        actions: [{ label: "返回图录", solid: true, href: urlFor({ id: null }) }]
      });
      setStatus("");
      return;
    }
    if (res.status !== 200 || !res.data || res.data.code !== 0) {
      throw new Error("详情接口异常");
    }

    // S8.4 修复：先显示正文。慢请求或推荐服务故障都不能挡住详情。
    const item = res.data.data;
    renderDetail(item);
    guideDetail(item);
    if (item.category) await loadRelated(item);
  }

  async function loadRelated(item) {
    let res;
    try {
      res = await apiRequest(
        "/heritage?" + new URLSearchParams({ category: item.category, page_size: 20 }).toString()
      );
    } catch {
      return; // 网络不可用时略过可选的推荐区。
    }
    if (res.status !== 200 || res.data?.code !== 0 || !Array.isArray(res.data.data?.items)) return;
    const related = res.data.data.items.filter(function (row) {
      return row && row.id !== item.id;
    }).slice(0, 3);
    if (!related.length) return;

    const block = document.createElement("section");
    block.className = "related";
    block.innerHTML =
      '<header class="related-head"><h2>同类项目</h2><p>同为「' + visual.escapeHtml(item.category) + "」门类</p></header>" +
      '<div class="related-grid">' + related.map(miniCardMarkup).join("") + "</div>";
    el.results.querySelector(".heritage-detail").append(block);
    visual.bindCoverFallback(block);
  }

  async function boot() {
    if (entry && guide && guide.setContext) {
      entry.textContent = "非遗向导 · 浏览图录";
      guide.setContext("可以返回图录首页，重新选择分类或搜索项目。",
        [visit("打开图录首页", { id: null, q: null, category: null, page: null })]);
    }
    try {
      if (state.id) {
        await loadDetail(state.id);
      } else {
        await loadList();
      }
    } catch (error) {
      showListNotice("内容加载失败，请稍后重试。", urlFor({}), "重新加载");
    }
  }

  if (el.form) {
    el.form.addEventListener("submit", function (event) {
      event.preventDefault();
      const keyword = (el.input ? el.input.value : "").trim();
      location.href = urlFor({ q: keyword || null, page: null, id: null });
    });
  }

  // B-02：图录页筛选走真实链接（天然写回 URL），补 popstate 保持前进/后退一致
  if (window.UrlState) {
    window.UrlState.onPopState(function (params) {
      state.q = params.get("q") || "";
      state.category = params.get("category") || "";
      var rawPage = params.get("page") || "1";
      state.page = /^\d+$/.test(rawPage) ? Number(rawPage) : 0;
      state.id = params.get("id") || "";
      if (el.input) el.input.value = state.q;
      boot();
    });
  }

  boot();
})();
