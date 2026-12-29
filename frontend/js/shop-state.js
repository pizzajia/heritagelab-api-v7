/* ============================================================
   小掌柜游戏态（B-04）
   - 归属声明：纯前端 / localStorage，与全站登录鉴权态无关；
     不读取也不写入用户身份、昵称、额度等任何账号信息
   - 生命周期：页面加载时 readRecords() 读一次；每次交付订单后 save()；
     页面关闭/换设备不迁移；pagehide / pageshow 不额外读写
   - 数据文件 js/shop-orders.js 是 tools/build_shop.py 生成的订单数据，
     shopData 常量为本模块唯一消费者，非空壳脚本
   ============================================================ */
(function () {
  "use strict";

  var KEY = "heritage-shop-v1";

  function readRecords(groups, orders, onError) {
    try {
      var saved = JSON.parse(localStorage.getItem(KEY));
      if (Array.isArray(saved) && saved.length <= orders.length &&
          saved.every(function (row) {
            return Array.isArray(row) && row.length === groups.length &&
              row.every(function (id, i) { return Number.isInteger(id) && groups[i][id]; });
          })) return saved;
    } catch (err) {
      if (typeof onError === "function") onError("当前浏览器无法读取存档。");
    }
    return [];
  }

  function save(records, onError) {
    try {
      localStorage.setItem(KEY, JSON.stringify(records));
      return true;
    } catch (err) {
      if (typeof onError === "function") onError("浏览器无法保存进度，本次可继续游玩。");
      return false;
    }
  }

  window.ShopState = {
    key: KEY,
    readRecords: readRecords,
    save: save,
    scope: "local-only"
  };
})();
