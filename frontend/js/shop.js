(() => {
  "use strict";
  const {groups, ids, orders} = shopData;
  const ShopState = window.ShopState;
  const labels = ["非遗", "纹样", "载体"];
  const get = id => document.getElementById(id);
  const dialog = document.querySelector("dialog");
  // 窄屏为向导留出独立一行，避免悬浮按钮挡住载体选项。
  const guide = document.querySelector("[data-guide-root]");
  if (guide) document.querySelector("main").after(guide);
  const records = ShopState.readRecords(groups, orders, message => { get("save").textContent = message; });
  let index = Math.min(records.length, orders.length - 1);
  let picks = [];
  let coins = 0;

  // 逐单引导玩家重读委托。提示与评分分离，不读取正确选项或判断玩家的搭配。
  const clues = [
    ["把底色和装饰色放在一起看，它们出现在什么材质上？", "回到池塘那句话，客人用的动词是“开”还是“游”？", "想象爷爷喝茶时，手里会拿着什么？"],
    ["留意地名和手上的工具，哪种工艺需要两者配合？", "“翩翩”描述的动作，在图标里能看出怎样的轮廓？", "借完好几本书，还要腾出双手，哪种物件方便？"],
    ["窗花透光的地方，是添上去的，还是去掉了一部分？", "把“有余”念出声，再找找委托里描写动作的词。", "送出的点心既要装好又要体面，留意装饰贴在哪里。"],
    ["注意细条之间的上下关系，纹理是怎样形成的？", "想象抬头看见的景象，哪种线条能表现轻飘飘的感觉？", "夹进书页后还要合上书，厚度重要吗？"],
    ["想象用一根根长条做隔热套，怎样让它们连成一片？", "留意量词“两尾”，再观察图案的外形。", "选项里没有隔热套，想想套子要套在哪件东西上。"],
    ["先看前半句的配色和材质，暂时别管成品怎么背。", "花间停着的是花本身，还是来访的小客人？", "用肩膀承重，物件需要什么结构？"],
    ["留意工具和材料，怎样才能让光穿过图案的空隙？", "同一种水生植物可能有不同的名字，看看花瓣的形状。", "合上诗集再打开，怎样快速找到原来那一页？"],
    ["缎面上的装饰要用什么材料一针针做出来？", "先找出图案出现的地方，再看哪张图有卷曲的轮廓。", "首饰是里面的礼物，顾客需要你设计的是哪一层？"],
    ["只看底色和花色，哪一种传统器物常用这组配色？", "留意“绕着游”，想象图案在水中的姿态。", "茶叶还没泡，客人这次需要的是包装还是饮用器具？"],
    ["成品可以印花，先想想印上去的原图是用什么工具做的。", "关键词是“飘”，哪种形状让你想到高处的风？", "买完菜要一路提回家，找找能承重又便携的设计。"],
    ["把地名与丝线联系起来，想想图案怎样留在布面上。", "水里有很多东西，留意量词“朵”。", "睡前合上书，第二天要解决的麻烦是什么？"],
    ["观察材料的形态，细长的篾条怎样变成一个平面？", "看图案左右两侧，有没有成对展开的部分？", "区分要送的糕点和承装糕点的物件。"],
    ["先想窗花的轮廓怎么做出来，再想它印在什么地方。", "想象一对小生灵飞舞时，身体两旁怎样展开。", "把图案暂时遮住，想想日常喝茶的动作。"],
    ["阅读记号可以借用别的器物的风格，注意白底上的绘画颜色。", "想象从书页间探出来的那片天空，留意弯曲的边缘。", "既要薄，又能留在书里，实际用途是什么？"],
    ["先分清成品的布料和表面模仿的纹理，哪种材料能交织成底？", "写生地点是背景，客人让你画的是其中哪种正在开放的景物？", "带画具出门还要空出双手，看看哪种物件能背在身上。"]
  ];

  const hintButtons = document.querySelectorAll(".hint-options button");
  function showHint(topic) {
    const tips = clues[index] || ["找出材料和工具。", "留意形状和动作。", "想想成品怎么用。"];
    const review = index < records.length ? "本单已交付，点「查看结算」回顾客人的反馈。" :
      "再读一遍委托，核对制作方法、装饰图案和实际用途。每一项都能找到依据吗？";
    hintButtons.forEach((button, i) => button.setAttribute("aria-pressed", String(i === topic)));
    get("orderHint").textContent = topic === 3 ? review : tips[topic];
  }
  hintButtons.forEach((button, i) => button.addEventListener("click", () => showHint(i)));

  // B-04：存档读写统一封装到 ShopState，并声明纯前端生命周期
  function save() {
    ShopState.save(records, message => { get("save").textContent = message; });
  }

  function score(row, n) {
    return orders[n].choices.reduce((sum, choice, i) =>
      sum + (choice.correct === row[i] ? choice.points : 0), 0);
  }

  function update() {
    coins = records.reduce((total, row, n) => total + score(row, n), 0);
    get("coins").textContent = coins;
    const done = index < records.length;
    get("counter").querySelectorAll(".shop-card").forEach(button => {
      button.disabled = done;
      button.setAttribute("aria-pressed", picks[button.dataset.group] === Number(button.value));
    });
    get("send").textContent = done ? "查看结算" : "交付订单";
    const count = picks.filter(Number.isInteger).length;
    const selected = picks.flatMap((id, i) => Number.isInteger(id) ? [groups[i][id]] : []);
    get("tip").textContent = count === 0 ? "每行选一张，满分赚 100 铜钱（0/3）" :
      (done ? "本单已交付 · " : "已选（" + count + "/3）") + selected.join(" · ");
    showHint(count === 3 ? 3 : picks.indexOf(null));
  }

  function render() {
    const order = orders[index];
    picks = records[index]?.slice() || [null, null, null];
    get("progress").textContent = "第 " + (index + 1) + " / " + orders.length + " 单";
    get("customer").textContent = order.customer + " 的委托";
    get("request").textContent = order.request;
    document.querySelector("#ticket svg").style.color =
      ["#d64e33", "#268276", "#825283", "#395784"][index % 4];
    const counter = get("counter");
    counter.replaceChildren();
    order.choices.forEach((choice, i) => {
      const row = document.createElement("div");
      row.className = "row";
      row.setAttribute("role", "group");
      row.setAttribute("aria-label", labels[i]);
      const title = document.createElement("b");
      title.dataset.num = ["壹", "贰", "叁"][i];
      title.textContent = labels[i];
      row.append(title);
      for (const id of choice.options) {
        const card = document.createElement("button");
        card.className = "shop-card";
        card.dataset.group = i;
        card.value = id;
        card.innerHTML = '<svg viewBox="0 0 100 100" aria-hidden="true"><use href="#a' +
          (4 * i + id) + '"/></svg>';
        card.append(groups[i][id]);
        card.onclick = () => {
          picks[i] = id;
          update();
        };
        row.append(card);
      }
      counter.append(row);
    });
    update();
  }

  get("send").onclick = () => {
    const missing = picks.indexOf(null);
    if (missing !== -1) {
      get("tip").textContent = "请先选择" + labels[missing];
      document.querySelector('[data-group="' + missing + '"]').focus();
      return;
    }
    if (index === records.length) {
      records.push(picks.slice());
      save();
      update();
    }
    const earned = score(picks, index);
    const correct = orders[index].choices.map(choice => choice.correct);
    const missed = correct.flatMap((id, i) =>
      id === picks[i] ? [] : [labels[i] + "想要" + groups[i][id]]);
    const final = index === orders.length - 1;
    const stars = [5, 3, 2, 0][missed.length];
    get("stars").textContent = "★".repeat(stars) + "☆".repeat(5 - stars);
    // K-05：字符星级补文本替代，供读屏用户理解评分
    get("stars").setAttribute("aria-label", "评分 " + stars + " 星，共 5 星");
    get("headline").textContent = missed.length ? "客人的回信" : "正合我意！";
    get("receipt").textContent = "满意度 " + earned + "% · +" + earned + " 铜钱";
    get("review").textContent = missed.length ? "我更希望这样搭配，" + missed.join("，") + "。" :
      "这就是我想要的礼物，谢谢掌柜！";
    if (final) get("review").append(" 全部交付，共赚 " + coins + " / 1500 铜钱。");
    const base = "image-create.html";
    const params = new URLSearchParams({
      heritage_id: ids[picks[0]], shop_motif: groups[1][picks[1]], shop_item: groups[2][picks[2]]
    });
    get("create").href = base + "?" + params;
    get("next").textContent = final ? "新一轮 · 从零开始" : "下一笔订单";
    dialog.showModal();
  };

  // K-05：原生 dialog 关闭后把焦点还给触发控件，避免落到 body
  dialog.addEventListener("close", function () {
    var trigger = get("send");
    if (trigger && typeof trigger.focus === "function") trigger.focus();
  });

  get("next").onclick = () => {
    dialog.close();
    index++;
    if (index === orders.length) {
      records.length = 0;
      index = 0;
      save();
    }
    render();
    get("counter").querySelector(".shop-card").focus({preventScroll:true});
    window.scrollTo(0, 0);
  };
  render();
})();
