// 首页轮播与图录共用站内项目 ID。接口不可用时仍可通过图录入口浏览。
(function () {
  const stage = document.querySelector(".ex-stage");
  if (!stage) return;
  const find = selector => stage.querySelector(selector);
  const number = n => String(n).padStart(2, "0");
  const art = find("img");
  const original = art.src;
  function show(items) {
    let index = Math.max(0, items.findIndex(item => item.name === "苏绣"));
    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.hidden = items.length < 2;
    toggle.style.fontSize = "15px";
    let paused = motion.matches;
    const duration = 6500;
    const bar = find(".ex-track i");
    const photo = find(".ex-photo");
    let timer, progress, zoom;
    let visible = true;
    let hovering = false;
    let start;
    function schedule() {
      const running = items.length > 1 && visible && !document.hidden && !paused &&
        !hovering && !stage.querySelector("[data-detail]:focus") && !start;
      find("[aria-live]").setAttribute("aria-live", running ? "off" : "polite");
      clearTimeout(timer);
      if (!running) {
        progress?.pause();
        zoom?.pause();
        return;
      }
      if (!progress) {
        progress = bar.animate([{transform:"scaleX(0)"},{transform:"scaleX(1)"}],
          {duration,fill:"forwards"});
        if (!motion.matches) zoom = art.animate([{transform:"scale(1)"},{transform:"scale(1.035)"}],
          {duration,fill:"forwards"});
      }
      progress.play();
      zoom?.play();
      timer = setTimeout(() => move(1), Math.max(0,duration - (progress.currentTime || 0)));
    }
    function setPaused(value) {
      paused = value;
      toggle.textContent = paused ? "▶" : "Ⅱ";
      toggle.setAttribute("aria-label", paused ? "开启自动轮播" : "暂停自动轮播");
      schedule();
    }
    function move(delta) {
      index = (index + delta + items.length) % items.length;
      const item = items[index];
      const name = item.display_name || item.name;
      const embroidery = item.name === "苏绣";
      find("h1").textContent = name;
      find(".ex-meta").textContent = embroidery ? "江苏 · 苏州　|　传统美术" :
        [item.display_region || item.region, item.category].filter(Boolean).join("　");
      find(".ex-caption").textContent = embroidery ? "一针一线，绣出江南的四季。" :
        window.HeritageVisual.truncate(item.description || name, 32);
      find(".ex-link").textContent = "走近" + name + " →";
      stage.querySelectorAll("[data-detail]").forEach(a => {
        a.href = "pages/heritage.html?id=" + encodeURIComponent(item.id);
      });
      progress?.cancel();
      zoom?.cancel();
      progress = zoom = null;
      photo.querySelector(".ex-previous")?.remove();
      if (delta && !motion.matches && art.complete) {
        const old = art.cloneNode();
        old.alt = "";
        old.className = "ex-previous";
        photo.append(old);
        old.animate([{opacity:1},{opacity:0}], {duration:800,fill:"forwards"}).onfinish = () => old.remove();
        find("[aria-live]").animate([{opacity:.3,transform:"translateY(10px)"},{opacity:1,transform:"none"}],{duration:520});
      }
      art.alt = name;
      art.src = embroidery ? original : item.image_url || "/assets/ui/loom.svg";
      find("small").hidden = !embroidery;
      find("h1").dataset.seal = name.slice(0,2);
      find(".ex-number").textContent = number(index + 1);
      find(".ex-count").firstElementChild.textContent = number(index + 1);
      find(".ex-count").lastElementChild.textContent = number(items.length);
      schedule();
    }
    move(0);
    stage.querySelectorAll("button").forEach(button => {
      button.disabled = items.length < 2;
      button.addEventListener("click", () => move(Number(button.value)));
    });
    stage.addEventListener("keydown", e => {
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        move(e.key === "ArrowLeft" ? -1 : 1);
      }
    });
    find(".ex-controls").append(toggle);
    photo.addEventListener("pointerenter", e => {
      if (e.pointerType === "mouse") { hovering = true; schedule(); }
    });
    photo.addEventListener("pointerleave", () => { hovering = false; schedule(); });
    setPaused(paused);
    toggle.addEventListener("click", () => setPaused(!paused));
    motion.addEventListener("change", () => setPaused(motion.matches));
    document.addEventListener("visibilitychange", schedule);
    stage.addEventListener("focusin", schedule);
    stage.addEventListener("focusout", schedule);
    new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      schedule();
    }).observe(stage);
    art.addEventListener("touchcancel", () => { start = null; schedule(); });
    art.addEventListener("touchstart", e => { start = e.touches[0]; schedule(); }, {passive:true});
    art.addEventListener("touchend", e => {
      if (!start) return;
      const dx = e.changedTouches[0].clientX - start.clientX;
      if (Math.abs(dx) > Math.max(45, Math.abs(e.changedTouches[0].clientY - start.clientY))) {
        move(dx < 0 ? 1 : -1);
      }
      start = null;
      schedule();
    });
  }
  document.querySelectorAll(".exhibit img").forEach(img => {
    img.addEventListener("error", () => {
      if (!img.src.endsWith("/loom.svg")) img.src = "/assets/ui/loom.svg";
    });
  });
  async function load() {
    try {
      const response = await apiRequest("/heritage/featured");
      const items = response.data?.data?.items;
      if (!Array.isArray(items) || !items.length) throw new Error("empty");
      show(items.slice().sort((a,b) => Number(b.name === "苏绣") - Number(a.name === "苏绣")));
    } catch {
      find(".ex-count").textContent = "精选加载失败";
      const retry = find("button");
      retry.textContent = "重试";
      retry.disabled = false;
      retry.setAttribute("aria-label","重试加载");
      retry.addEventListener("click", () => location.reload(), {once:true});
    }
  }
  load();
})();
