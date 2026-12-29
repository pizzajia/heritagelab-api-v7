/* 首页非遗环形画廊
 * 卡片绕圆环排布，支持拖拽、按钮和方向键切换；鼠标悬停时暂停自动旋转。
 *
 * S8.4 改动：卡片改为由接口动态生成，因此本文件不再在加载时直接初始化，
 * 而是暴露 window.HomeGallery.init()，等卡片渲染完成后再调用。
 * init() 可以重复调用，内部会先清理上一次的监听与动画，避免重复绑定。
 */
window.HomeGallery = (function () {
  let current = null; // 保存当前实例，便于重新初始化时销毁

  function init() {
    const stage = document.getElementById("galleryStage");
    const ring = document.getElementById("galleryRing");
    if (!stage || !ring) return;

    const cards = Array.prototype.slice.call(ring.querySelectorAll(".ring-card"));
    if (!cards.length) return;

    // 如果已经初始化过，先销毁旧实例（不重复绑定事件、不叠加动画循环）
    if (current) {
      current.destroy();
      current = null;
    }

    const step = 360 / cards.length;
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const canHover = window.matchMedia("(hover: hover)");
    const IDLE_SPEED = 4; // 自动旋转速度：度/秒
    const DRAG_RATE = 0.35; // 每像素拖拽对应的旋转角度
    const controller = new AbortController();
    const signal = controller.signal;

    ring.style.setProperty("--step", step + "deg");
    cards.forEach(function (card) {
      card.draggable = false;
    });

    let angle = 0;
    let target = 0;
    let lastX = 0;
    let dragging = false;
    let moved = 0;
    // S8.4 修复：指针和键盘各自控制暂停，移开指针时仍尊重键盘焦点。
    let hovered = stage.matches(":hover");
    let focused = stage.matches(":focus-within");
    let lastTime = performance.now();
    let running = true;

    function normalize(deg) {
      return ((((deg + 180) % 360) + 360) % 360) - 180;
    }

    /* 根据角度更新圆环与每张卡片的透明度、缩放和可达性状态 */
    function render() {
      // S8.4 修复：只传角度给卡片，避免父层转到 ±90° 时挡住正面卡片的点击。
      ring.style.setProperty("--angle", angle.toFixed(3) + "deg");

      cards.forEach(function (card, i) {
        const rel = normalize(i * step + angle);
        const front = Math.cos((rel * Math.PI) / 180); // 1 为正面，0 为侧面
        const visible = Math.max(0, front);

        card.style.opacity = Math.min(1, Math.pow(visible, 0.85) * 1.15).toFixed(3);
        card.style.setProperty("--s", (0.86 + 0.14 * visible).toFixed(3));
        card.style.pointerEvents = visible > 0.2 ? "auto" : "none";
        card.tabIndex = visible > 0.6 ? 0 : -1;
        card.setAttribute("aria-hidden", visible > 0.6 ? "false" : "true");
      });
    }

    function frame(now) {
      if (!running) return;
      const dt = Math.min((now - lastTime) / 1000, 0.05);
      lastTime = now;

      const idle = !dragging && !hovered && !focused && canHover.matches && !reduceMotion.matches;
      if (idle) target += IDLE_SPEED * dt;

      if (reduceMotion.matches || Math.abs(target - angle) < 0.001) {
        angle = target;
      } else {
        angle += (target - angle) * Math.min(1, dt * 9);
      }
      render();
      requestAnimationFrame(frame);
    }

    function nearestStep(value) {
      return Math.round(value / step) * step;
    }

    stage.addEventListener("pointerdown", function (e) {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      dragging = true;
      moved = 0;
      lastX = e.clientX;
      target = angle;
      stage.classList.add("is-dragging");
    }, { signal: signal });

    window.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      const dx = e.clientX - lastX;
      lastX = e.clientX;
      moved += Math.abs(dx);
      angle += dx * DRAG_RATE;
      target = angle;
    }, { signal: signal });

    function endDrag() {
      if (!dragging) return;
      dragging = false;
      stage.classList.remove("is-dragging");
      target = nearestStep(angle); // 松手后对齐到最近的卡片
    }

    window.addEventListener("pointerup", endDrag, { signal: signal });
    window.addEventListener("pointercancel", endDrag, { signal: signal });

    stage.addEventListener("click", function (e) {
      const card = e.target.closest(".ring-card");
      if (!card) return;

      if (e.detail > 0 && moved > 8) {
        e.preventDefault(); // 刚拖拽过，不触发跳转
        moved = 0;
        return;
      }

      const index = cards.indexOf(card);
      const rel = normalize(index * step + angle);

      // 侧面的卡片先转到正面，正中的卡片才进入项目详情
      if (Math.abs(rel) > 6) {
        e.preventDefault();
        const desired = -index * step;
        target = desired + 360 * Math.round((angle - desired) / 360);
      }
    }, { signal: signal });

    Array.prototype.forEach.call(document.querySelectorAll(".gallery-btn"), function (btn) {
      btn.addEventListener("click", function () {
        // 角度减小为“下一件”，角度增大为“上一件”
        target = nearestStep(target) - Number(btn.dataset.dir) * step;
      }, { signal: signal });
    });

    stage.addEventListener("keydown", function (e) {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      if (e.target !== stage) stage.focus({ preventScroll: true });
      target = nearestStep(target) + (e.key === "ArrowRight" ? -1 : 1) * step;
    }, { signal: signal });

    stage.addEventListener("pointerenter", function () {
      hovered = true;
    }, { signal: signal });
    stage.addEventListener("pointerleave", function () {
      hovered = false;
    }, { signal: signal });
    stage.addEventListener("focusin", function () {
      focused = true;
    }, { signal: signal });
    stage.addEventListener("focusout", function (e) {
      focused = stage.contains(e.relatedTarget);
    }, { signal: signal });

    render();
    requestAnimationFrame(frame);

    current = {
      destroy: function () {
        running = false;
        controller.abort();
        stage.classList.remove("is-dragging");
      },
    };
  }

  return { init: init };
})();
