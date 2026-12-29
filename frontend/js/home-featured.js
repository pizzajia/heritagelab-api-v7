/* 首页精选项目：从 /api/heritage/featured 一次取回 8 条，渲染
 * 1) 3D 环形画廊卡片；2) 下方项目图录；3) 跑马灯项目名。
 * 渲染完成后再初始化画廊动画与滚动渐显，避免"卡片为空、旋转失效"。
 */
(function () {
  const ring = document.getElementById("galleryRing");
  const catalog = document.getElementById("catalogList");
  const ticker = document.getElementById("tickerTrack");
  const status = document.getElementById("galleryStatus");
  if (!ring || !catalog) return;

  const visual = window.HeritageVisual;
  const inPages = location.pathname.indexOf("/pages/") !== -1;
  const detailBase = inPages ? "heritage.html" : "pages/heritage.html";

  function detailHref(id) {
    return detailBase + "?id=" + encodeURIComponent(id);
  }

  function ringCard(item, index) {
    const accent = visual.accentFor(item);
    const href = detailHref(item.id);
    return (
      '<a class="ring-card" href="' + href + '" style="--i: ' + index +
        '; --accent: ' + accent + '" data-id="' + item.id + '">' +
        '<div class="card-art">' +
          '<span class="card-glyph" aria-hidden="true">' + visual.escapeHtml(visual.glyphFor(item)) + '</span>' +
          visual.photoMarkup(item) +
        '</div>' +
        '<div class="card-text">' +
          '<h3>' + visual.escapeHtml(item.display_name) + '</h3>' +
          '<p class="card-meta">' + visual.escapeHtml(visual.cardMeta(item)) + '</p>' +
          '<p class="card-desc">' + visual.escapeHtml(visual.truncate(item.description, 42)) + '</p>' +
        '</div>' +
      '</a>'
    );
  }

  function catalogItem(item) {
    return (
      '<li data-reveal>' +
        '<a class="catalog-item" href="' + detailHref(item.id) + '" data-id="' + item.id + '">' +
          '<span class="catalog-body">' +
            '<span class="catalog-name">' + visual.escapeHtml(item.display_name) + '</span>' +
            '<span class="catalog-meta">' + visual.escapeHtml(visual.cardMeta(item)) + '</span>' +
            '<span class="catalog-desc">' + visual.escapeHtml(visual.truncate(item.description, 60)) + '</span>' +
          '</span>' +
          '<span class="catalog-arrow" aria-hidden="true">→</span>' +
        '</a>' +
      '</li>'
    );
  }

  function renderTicker(items) {
    if (!ticker) return;
    // A-08：DOM 构造，不再拼 innerHTML
    const groups = [];
    for (let g = 0; g < 2; g += 1) {
      const group = window.UI.el("div", "ticker-group");
      items.forEach(function (item) {
        group.appendChild(window.UI.el("span", "", item.display_name));
        group.appendChild(window.UI.el("i", "", "◆"));
      });
      groups.push(group);
    }
    ticker.replaceChildren.apply(ticker, groups);
  }

  function showError(message, type) {
    if (window.HeritageStates) {
      window.HeritageStates.hideLoading(ring);
      window.HeritageStates.hideLoading(catalog);
    }
    ring.innerHTML = "";
    catalog.innerHTML = "";
    if (status) {
      status.hidden = false;
      status.setAttribute("data-hs-state", type || "error");
      // A-08：DOM 构造，避免把用户可控文案拼进 innerHTML
      status.replaceChildren(window.UI.el("span", "", message), document.createTextNode(" "));
      const link = window.UI.el("a", "", "前往非遗图录");
      link.href = detailBase;
      status.appendChild(link);
      const retry = window.UI.el("button", "btn", "重新加载");
      retry.type = "button";
      retry.id = "galleryRetry";
      retry.addEventListener("click", function () { load(); });
      status.appendChild(document.createTextNode(" "));
      status.appendChild(retry);
      if (window.HeritageStates) window.HeritageStates.enhance(status);
    }
  }

  function render(items) {
    // C-04：真实内容到达，统一复位骨架与 aria-busy
    if (window.HeritageStates) {
      window.HeritageStates.hideLoading(ring);
      window.HeritageStates.hideLoading(catalog);
    }
    ring.innerHTML = items.map(ringCard).join("");
    visual.bindCoverFallback(ring);
    catalog.innerHTML = items.map(catalogItem).join("");
    renderTicker(items);
    if (status) status.hidden = true;

    // 卡片已经在 DOM 里，现在才启动画廊与渐显
    if (window.HomeGallery) window.HomeGallery.init();
    if (window.HomeMotion) window.HomeMotion.init();
  }

  async function load() {
    if (status) {
      status.hidden = false;
      status.setAttribute("data-hs-state", "loading");
      status.textContent = "正在加载精选项目…";
      if (window.HeritageStates) window.HeritageStates.enhance(status);
    }
    try {
      const res = await apiRequest("/heritage/featured");
      if (res.status !== 200 || !res.data || res.data.code !== 0) {
        throw new Error("接口返回异常");
      }
      const items = (res.data.data && res.data.data.items) || [];
      if (!items.length) {
        showError("暂无可展示的精选项目。", "empty");
        return;
      }
      render(items);
    } catch (error) {
      showError("精选项目加载失败，请确认网站服务已启动。", "error");
    }
  }

  load();
})();
