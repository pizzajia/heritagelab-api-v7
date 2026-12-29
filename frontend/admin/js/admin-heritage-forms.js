/* ============================================================
   资料详情弹窗配置驱动注册表（A-06 第二批起步）
   - 把 admin-heritage-detail.js 中 7 类表单弹窗的静态文案抽成配置，
     向 sources.js / licenses.js / review.js / publish.js 按领域拆分过渡
   - 动态内容（项目名、ID、指纹、字段选项）仍由详情页按运行时数据构造
   ============================================================ */
(function () {
  "use strict";

  var FORM_CONFIGS = {
    source: {
      label: "来源记录",
      titleCreate: "新增来源记录",
      titleEdit: "修改来源记录",
      subtitle: "请逐项对照权威原文填写，不得编造来源、日期或链接；来源变化会使已有两轮审核失效。"
    },
    license: {
      label: "图片授权",
      titleCreate: "登记图片授权",
      titleEditPrefix: "更新图片授权 #",
      subtitle: "仅 authorized 授权可作为封面；授权通过时必须填写许可名称、授权证据并关联同一项目的来源记录。"
    },
    cover: {
      label: "草稿封面",
      title: "设置草稿封面",
      subtitle: "封面选择属于草稿内容，需随发布生效；只有已授权（authorized）的图片可选。"
    },
    review: {
      label: "审核",
      title: "提交审核",
      subtitle: "审核只针对当前草稿内容指纹；请按实际核对结果填写，不得编造审核结论。"
    },
    backup: {
      label: "资料备份",
      title: "创建资料专属备份",
      subtitle: "备份包含数据库、heritage_data.json 与草稿（如存在），逐项校验哈希与完整性。",
      reasonRequired: true
    },
    publish: {
      label: "发布",
      title: "发布非遗资料",
      subtitle: "请再次核对发布目标、内容指纹、两轮审核结论与备份说明；发布后立即更新公开页面与 JSON。"
    },
    recover: {
      label: "恢复发布",
      title: "检查并恢复未完成发布",
      subtitle: "按持久化发布记录与数据库当前指纹幂等推进；needs_attention 仅只读阻断，不提供在线整库恢复。"
    }
  };

  function get(key) {
    return FORM_CONFIGS[key] || null;
  }

  function title(key, options) {
    var config = get(key);
    if (!config) return "";
    var opts = options || {};
    var base = config.title || (opts.edit ? (config.titleEdit || config.titleCreate) : config.titleCreate);
    if (key === "license" && opts.edit && opts.id != null) {
      base = config.titleEditPrefix + opts.id;
    }
    return base + (opts.name ? "：" + opts.name : "");
  }

  window.AdminHeritageForms = { configs: FORM_CONFIGS, get: get, title: title };
})();
