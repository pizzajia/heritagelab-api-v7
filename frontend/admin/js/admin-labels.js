/* ============================================================
   管理后台业务标签映射唯一来源（A-06 第一批）
   - 从 admin-common.js 抽出，保持 window.AdminCommon.* 兼容门面
   - 与 admin/css/admin.css 的 badge 语义 Token 对应（G-07）
   ============================================================ */
(function () {
  "use strict";

  var ACTION_LABELS = {
    "user.disable": "禁用用户",
    "user.enable": "恢复用户",
    "heritage.draft.save": "保存资料草稿",
    "heritage.draft.discard": "放弃资料草稿",
    "heritage.cover.set": "设置资料封面草稿",
    "heritage.source.create": "新增资料来源",
    "heritage.source.update": "修改资料来源",
    "heritage.source.delete": "删除资料来源",
    "heritage.license.update": "更新图片授权",
    "heritage.review.create": "提交资料审核",
    "heritage.backup.create": "创建资料备份",
    "heritage.publish": "发布非遗资料",
    "heritage.publish.sync": "同步资料 JSON",
    "artwork.reject": "驳回作品",
    "artwork.hide": "下架作品",
    "artwork.restore": "恢复作品",
    "file.cleanup": "清理过期临时文件",
    "system.backup.create": "创建系统备份",
    "submission.initial_review": "投稿初审通过",
    "submission.reject": "驳回投稿",
    "submission.needs_changes": "要求投稿补充",
    "submission.approve": "投稿复审通过并发布",
    "submission.approve.sync": "同步投稿发布 JSON"
  };
  var TARGET_LABELS = { "user": "用户", "heritage": "非遗资料", "submission": "非遗投稿", "artwork": "作品", "file": "文件", "system": "系统" };
  var SUBMISSION_STATUS_LABELS = {
    "pending": "待初审", "initial_passed": "待复审", "approved": "审核通过且已发布",
    "rejected": "已驳回", "needs_changes": "需要补充", "withdrawn": "已撤回"
  };
  var ARTWORK_STATUS_LABELS = {
    "published": "已公开",
    "pending_review": "待审核（预留）",
    "rejected": "已驳回",
    "hidden": "已下架"
  };
  var ARTWORK_SOURCE_LABELS = { "upload": "用户上传", "generated": "AI 生成" };
  var ARTWORK_ACTION_LABELS = {
    "approve": "通过", "reject": "驳回", "hide": "下架", "restore": "恢复"
  };
  var AI_FEATURE_LABELS = { "chat": "AI 问答", "image": "AI 图片生成" };
  var AI_STATUS_LABELS = {
    "pending": "处理中（占用额度）",
    "success": "成功（占用额度）",
    "failed": "失败（不占用）",
    "unknown": "结果未知（占用额度）",
    "timeout": "超时（不占用）",
    "rejected": "已拒绝（不占用）"
  };
  var CLEANUP_REASON_LABELS = {
    "referenced_by_artwork": "仍被作品引用，已跳过",
    "unsafe_path": "路径不在允许的临时目录，已跳过",
    "status_changed": "状态已变化，已跳过",
    "not_expired": "尚未过期，已跳过",
    "database_error": "数据库写入失败",
    "file_delete_failed": "磁盘文件删除失败，保留待重试"
  };
  var ROLE_LABELS = { "admin": "管理员", "user": "普通用户" };
  var STATUS_LABELS = { "active": "正常", "disabled": "已禁用" };
  var RESULT_LABELS = { "success": "成功", "failed": "失败" };
  var FAILURE_LABELS = {
    "self_disable": "不能禁用当前登录的管理员账号",
    "last_admin": "至少保留一名有效管理员",
    "state_conflict": "账号状态已发生变化",
    "user_not_found": "目标用户不存在",
    "draft_corrupt": "草稿文件异常",
    "draft_missing": "草稿不存在",
    "base_conflict": "正式内容已变化",
    "base_stale": "正式内容、来源或授权已变化",
    "revision_conflict": "草稿已被其他操作修改",
    "draft_digest_stale": "草稿指纹已变化",
    "digest_mismatch": "内容指纹不匹配",
    "protected_field": "包含受保护或不允许的字段",
    "invalid_input": "请求参数不合法",
    "empty_override": "不能使用空值覆盖已有内容",
    "cover_license_invalid": "封面图片尚未取得有效授权",
    "source_in_use": "来源记录被图片授权引用",
    "source_not_found": "来源记录不存在",
    "round1_not_passed": "初审尚未通过",
    "round_order_invalid": "审核先后顺序无效",
    "publish_paused": "存在待恢复的发布记录",
    "json_inconsistent": "数据库与 JSON 不一致",
    "publish_record_corrupt": "发布记录异常",
    "needs_attention": "发布记录需人工核对",
    "json_sync_failed": "JSON 同步失败",
    "schema_not_ready": "数据库尚未升级",
    "duplicate_name": "已存在同名正式项目或审核中投稿",
    "already_published": "投稿已发布",
    "invalid_evidence": "证据来源不合法",
    "untrusted_evidence": "复审发布缺少可考证的权威来源",
    "invalid_level_evidence": "认定级别缺少权威来源",
    "heritage_baseline_invalid": "既有 13 项非遗资料不完整",
    "payload_too_large": "请求内容过大",
    "rate_limited": "操作过于频繁，请稍后再试",
    "origin_failed": "来源校验失败",
    "consistency_failed": "数据库与 JSON 一致性校验失败"
  };
  var PERMISSION_REASONS = {
    "self_disable": "不能禁用当前登录的管理员账号",
    "last_admin": "至少保留一名有效管理员，不能禁用该账号",
    "not_allowed": "当前账号受保护，暂不可执行该操作"
  };
  var HERITAGE_DRAFT_LABELS = { "none": "无草稿", "draft": "有草稿", "corrupt": "草稿异常" };
  var HERITAGE_REVIEW_LABELS = {
    "no_draft": "无草稿",
    "pending": "待完成初审",
    "round1_passed": "初审已通过",
    "approved": "两轮审核通过",
    "changes_required": "需修改",
    "round_order_invalid": "审核先后异常"
  };
  var HERITAGE_LICENSE_LABELS = {
    "none": "无授权记录",
    "unverified": "待核实",
    "authorized": "已授权",
    "rejected": "不可使用"
  };
  var HERITAGE_COVER_LABELS = { "glyph": "汉字封面", "authorized_image": "已授权图片" };
  var HERITAGE_SOURCE_TYPE_LABELS = {
    "official_catalog": "官方名录",
    "government_document": "政府文件",
    "museum": "博物馆",
    "research_institution": "研究机构",
    "academic_paper": "学术论文",
    "other": "其他"
  };
  var HERITAGE_LICENSE_STATUS_LABELS = {
    "unverified": "待核实",
    "authorized": "已授权",
    "rejected": "不可使用"
  };
  var HERITAGE_REVIEW_RESULT_LABELS = {
    "passed": "通过",
    "changes_required": "需修改"
  };
  var HERITAGE_FIELD_LABELS = {
    "category": "分类",
    "level": "级别",
    "region": "地区",
    "description": "简介",
    "history": "历史渊源",
    "craft_process": "工艺流程",
    "pattern": "纹样特征",
    "color": "色彩特征",
    "source": "来源摘要",
    "cover_file_id": "封面文件 ID"
  };

  function actionLabel(value) {
    return ACTION_LABELS[value] || "未识别操作";
  }
  function targetLabel(value) {
    if (!value) return "—";
    return TARGET_LABELS[value] || String(value);
  }
  function artworkStatusLabel(value) {
    return ARTWORK_STATUS_LABELS[value] || String(value || "—");
  }
  function artworkSourceLabel(value) {
    return ARTWORK_SOURCE_LABELS[value] || String(value || "—");
  }
  function artworkActionLabel(value) {
    return ARTWORK_ACTION_LABELS[value] || String(value || "—");
  }
  function aiFeatureLabel(value) {
    return AI_FEATURE_LABELS[value] || String(value || "—");
  }
  function aiStatusLabel(value) {
    return AI_STATUS_LABELS[value] || String(value || "—");
  }
  function cleanupReasonLabel(value) {
    if (!value) return "—";
    return CLEANUP_REASON_LABELS[value] || String(value);
  }
  function roleLabel(value) {
    return ROLE_LABELS[value] || String(value || "—");
  }
  function statusLabel(value) {
    return STATUS_LABELS[value] || String(value || "—");
  }
  function resultLabel(value) {
    return RESULT_LABELS[value] || String(value || "—");
  }
  function failureLabel(value) {
    return FAILURE_LABELS[value] || "操作未完成";
  }
  function permissionReason(value) {
    return PERMISSION_REASONS[value] || "当前账号受保护，暂不可执行该操作";
  }
  function heritageDraftLabel(value) {
    return HERITAGE_DRAFT_LABELS[value] || String(value || "—");
  }
  function heritageReviewLabel(value) {
    return HERITAGE_REVIEW_LABELS[value] || String(value || "—");
  }
  function heritageLicenseLabel(value) {
    return HERITAGE_LICENSE_LABELS[value] || String(value || "—");
  }
  function heritageCoverLabel(value) {
    return HERITAGE_COVER_LABELS[value] || String(value || "—");
  }
  function heritageSourceTypeLabel(value) {
    return HERITAGE_SOURCE_TYPE_LABELS[value] || String(value || "—");
  }
  function heritageLicenseStatusLabel(value) {
    return HERITAGE_LICENSE_STATUS_LABELS[value] || String(value || "—");
  }
  function heritageReviewResultLabel(value) {
    return HERITAGE_REVIEW_RESULT_LABELS[value] || String(value || "—");
  }
  function heritageFieldLabel(value) {
    return HERITAGE_FIELD_LABELS[value] || String(value || "—");
  }
  function shortDigest(value) {
    if (!value) return "—";
    var text = String(value);
    return text.length > 16 ? text.slice(0, 12) + "…" + text.slice(-4) : text;
  }

  function badge(text, variant) {
    return window.UI.el("span", "badge badge-" + (variant || "neutral"), text);
  }


  window.AdminLabels = {
    actionLabel: actionLabel,
    targetLabel: targetLabel,
    artworkStatusLabel: artworkStatusLabel,
    artworkSourceLabel: artworkSourceLabel,
    artworkActionLabel: artworkActionLabel,
    aiFeatureLabel: aiFeatureLabel,
    aiStatusLabel: aiStatusLabel,
    cleanupReasonLabel: cleanupReasonLabel,
    roleLabel: roleLabel,
    statusLabel: statusLabel,
    resultLabel: resultLabel,
    failureLabel: failureLabel,
    permissionReason: permissionReason,
    heritageDraftLabel: heritageDraftLabel,
    heritageReviewLabel: heritageReviewLabel,
    heritageLicenseLabel: heritageLicenseLabel,
    heritageCoverLabel: heritageCoverLabel,
    heritageSourceTypeLabel: heritageSourceTypeLabel,
    heritageLicenseStatusLabel: heritageLicenseStatusLabel,
    heritageReviewResultLabel: heritageReviewResultLabel,
    heritageFieldLabel: heritageFieldLabel,
    shortDigest: shortDigest,
    badge: badge
  };
})();
