/* ============================================================
   业务语义空态插画（F-05 / O-02）
   - 状态工厂 HeritageStates.showState / renderInlineEmpty 通过
     window.UIIllustrations.get(name) 取插画节点。
   - 6 张语义插画：list / artwork / user / record / search / network
   - 统一 viewBox 0 0 64 64、fill=none、stroke=currentColor，
     由 .hs-state-illustration / .hs-inline-empty__art 着色
     （--hs-muted / --hs-border-strong），不引入深色刺眼底色。
   - 同步内联到页内 sprite：避免跨文件 <use href="*.svg#id"> 的
     CORS / 相对路径 / 缓存差异；设计规范源文件为
     assets/ui/empty-states.svg（同一组 symbol，仅作资产清单与设计参考）。
   - loading / success 等状态返回 null，由状态工厂退回现有线性图标。
   ============================================================ */
(function () {
  "use strict";

  var SVG_NS = "http://www.w3.org/2000/svg";
  var SPRITE_ID = "hsIllustrationSprite";

  // 每条记录为一组 <path d>；少量装饰线用 [d, extraAttrs] 形式
  var ART = {
    // 清单 / 空盒子：托盘 + 三条未填写的横线
    list: [
      "M8 20h48v28a4 4 0 0 1-4 4H12a4 4 0 0 1-4-4V20z",
      "M6 14h52v6H6z",
      "M20 32h24", "M20 40h18", "M20 48h12"
    ],
    // 作品 / 画卷：画框 + 山形 + 朱印
    artwork: [
      "M10 8h44v48H10z",
      "M14 12h36v40H14z",
      "M14 42l11-13 8 9 6-7 11 11",
      "M42 20a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
      "M46 46h6v6h-6z"
    ],
    // 用户：头像 + 肩线 + 虚线占位
    user: [
      "M32 30a9 9 0 1 0 0-18 9 9 0 0 0 0 18z",
      "M14 54c0-9 8-15 18-15s18 6 18 15",
      "M8 54h48",
      "M46 14h10", "M46 22h7"
    ],
    // 记录 / 日志：文档 + 行 + 时钟
    record: [
      "M14 6h26l10 10v42H14z",
      "M40 6v10h10",
      "M22 26h14", "M22 34h20", "M22 42h12",
      "M46 42a8 8 0 1 0-8 8"
    ],
    // 搜索无结果：放大镜 + 斜杠 + 问号点
    search: [
      "M28 44a16 16 0 1 0 0-32 16 16 0 0 0 0 32z",
      "M40 40l14 14",
      "M22 24a6 6 0 0 1 11 3c0 4-5 4-5 8",
      "M28 39h.01"
    ],
    // 网络错误：云 + 断开的连线
    network: [
      "M18 36a9 9 0 0 1 1-18 13 13 0 0 1 25 4 8 8 0 0 1 2 14H22",
      "M12 48h12", "M40 48h12",
      "M28 42l8 12", "M36 42l-8 12"
    ]
  };

  var ALIASES = {
    empty: "list", inbox: "list", box: "list", submissions: "list",
    backup: "record", review: "record", audit: "record", log: "record",
    history: "record", users: "user", works: "artwork", image: "artwork",
    "no-result": "search", "no-results": "search",
    error: "network", offline: "network", warning: "network"
  };

  function ensureSprite() {
    if (document.getElementById(SPRITE_ID)) return;
    var sprite = document.createElementNS(SVG_NS, "svg");
    sprite.setAttribute("id", SPRITE_ID);
    sprite.setAttribute("class", "ui-icon-sprite");
    sprite.setAttribute("aria-hidden", "true");
    sprite.setAttribute("focusable", "false");
    var defs = document.createElementNS(SVG_NS, "defs");
    Object.keys(ART).forEach(function (name) {
      var symbol = document.createElementNS(SVG_NS, "symbol");
      symbol.setAttribute("id", "illus-" + name);
      symbol.setAttribute("viewBox", "0 0 64 64");
      ART[name].forEach(function (line) {
        var d = typeof line === "string" ? line : line[0];
        var path = document.createElementNS(SVG_NS, "path");
        path.setAttribute("d", d);
        if (typeof line !== "string" && line[1]) {
          Object.keys(line[1]).forEach(function (key) { path.setAttribute(key, line[1][key]); });
        }
        symbol.appendChild(path);
      });
      defs.appendChild(symbol);
    });
    sprite.appendChild(defs);
    document.body.appendChild(sprite);
  }

  function resolve(name) {
    var key = String(name || "").toLowerCase();
    if (ART[key]) return key;
    return ALIASES[key] || null;
  }

  /** 返回一枚可直接插入状态面板的 <svg>；无对应插画时返回 null */
  function get(name) {
    var key = resolve(name);
    if (!key) return null;
    ensureSprite();
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 64 64");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    var ref = document.createElementNS(SVG_NS, "use");
    ref.setAttribute("href", "#illus-" + key);
    svg.appendChild(ref);
    return svg;
  }

  window.UIIllustrations = {
    names: Object.keys(ART),
    aliases: ALIASES,
    resolve: resolve,
    ensureSprite: ensureSprite,
    get: get
  };
})();
