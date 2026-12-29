/* 首页滚动进场：带 data-reveal 的元素进入视口后渐显
 * 关闭动效或浏览器不支持 IntersectionObserver 时保持原样。
 *
 * S8.4 改动：图录条目改为动态生成，因此暴露 window.HomeMotion.init()，
 * 渲染完成后再次调用即可观察新插入的元素（已观察过的不会重复绑定）。
 */
window.HomeMotion = (function () {
  let observer = null;

  function init() {
    // 系统要求减少动效，或浏览器不支持：直接让内容可见
    if (!("IntersectionObserver" in window)
        || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      return;
    }

    document.documentElement.classList.add("js-reveal");

    if (!observer) {
      observer = new IntersectionObserver(
        function (entries) {
          entries.forEach(function (entry) {
            if (!entry.isIntersecting) return;
            entry.target.classList.add("is-visible");
            observer.unobserve(entry.target);
          });
        },
        { rootMargin: "0px 0px -10% 0px", threshold: 0.12 }
      );
    }

    // 只观察还没有被观察过的元素，避免重复注册
    const items = document.querySelectorAll("[data-reveal]:not(.is-observed)");
    Array.prototype.forEach.call(items, function (item) {
      item.classList.add("is-observed");
      observer.observe(item);
    });
  }

  return { init: init };
})();
