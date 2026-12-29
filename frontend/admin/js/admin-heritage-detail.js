/* ============================================================
   非遗资料详情页（S12.5-03）
   - 数据来源：GET /api/admin/heritage/{id}
   - 审核状态、阻断项、权限均直接展示后端返回结果，不在浏览器自行推算
   - 来源/授权/封面/审核/备份/发布/恢复/放弃草稿均走真实接口
   - 写操作绑定当前管理员会话上下文；40004/40902 清空弹窗并复核；
     结果未知不自动重试，提供重新读取入口
   ============================================================ */
(function () {
  "use strict";

  var detailRoot = null;
  var targetId = null;
  var localSeq = 0;
  var controller = null;
  var lastBackup = null;
  var lastRecovery = null;
  var recoveryNotice = null;

  function isNonNegInt(value) {
    return Number.isInteger(value) && value >= 0;
  }

  function isDigest(value) {
    return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
  }

  function validDetail(data) {
    if (!data || typeof data !== "object") return false;
    var h = data.heritage;
    var p = data.permissions;
    var rs = data.review_status;
    var pv = data.preview;
    if (!h || !p || !rs || !pv) return false;
    if (!Number.isInteger(h.id) || h.id !== targetId) return false;
    if (typeof h.name !== "string" || !h.name) return false;
    if (typeof h.category !== "string") return false;
    if (!isDigest(data.published_digest)) return false;
    if (!Array.isArray(data.sources) || !Array.isArray(data.licenses)
        || !Array.isArray(data.reviews) || !Array.isArray(pv.diffs)
        || !Array.isArray(pv.blockers)) {
      return false;
    }
    if (data.draft !== null) {
      var d = data.draft;
      if (!d || typeof d !== "object" || !d.fields || typeof d.fields !== "object") return false;
      if (!Number.isInteger(d.revision) || d.revision < 0) return false;
      if (!isDigest(d.content_digest)) return false;
    }
    if (typeof rs.state !== "string" || typeof rs.approved !== "boolean") return false;
    if (!(rs.draft_digest === null || isDigest(rs.draft_digest))) return false;
    if (!isDigest(rs.current_digest)) return false;
    if (typeof data.cover_state !== "string" || typeof data.license_state !== "string") return false;
    if (typeof p.can_edit !== "boolean" || typeof p.can_review !== "boolean"
        || typeof p.can_publish !== "boolean" || typeof p.can_backup !== "boolean") {
      return false;
    }
    return true;
  }

  function todayLocal() {
    var now = new Date();
    var month = String(now.getMonth() + 1).padStart(2, "0");
    var day = String(now.getDate()).padStart(2, "0");
    return now.getFullYear() + "-" + month + "-" + day;
  }

  function glyphNode(name, className) {
    var chars = Array.from(name || "遗");
    var glyph = AdminCommon.el("span", className || "cover-preview-glyph", chars[0] || "遗");
    glyph.setAttribute("aria-hidden", "true");
    return glyph;
  }

  function sectionEl(title, iconName, subtitle) {
    var section = AdminCommon.el("section", "heritage-section");
    var head = AdminCommon.el("div", "section-head");
    var main = AdminCommon.el("div", "section-head-main");
    var iconWrap = AdminCommon.el("span", "section-icon");
    iconWrap.appendChild(AdminCommon.icon(iconName || "file", 18));
    main.appendChild(iconWrap);
    var textWrap = AdminCommon.el("div", "");
    textWrap.appendChild(AdminCommon.el("h2", "section-title", title));
    if (subtitle) textWrap.appendChild(AdminCommon.el("p", "section-sub", subtitle));
    main.appendChild(textWrap);
    head.appendChild(main);
    var actions = AdminCommon.el("div", "section-actions");
    head.appendChild(actions);
    section.appendChild(head);
    var body = AdminCommon.el("div", "section-body");
    section.appendChild(body);
    return { section: section, actions: actions, body: body };
  }

  function noticeBox(variant, iconName, lines) {
    var box = AdminCommon.el("div", "notice-box" + (variant ? " notice-" + variant : ""));
    var iconWrap = AdminCommon.el("span", "notice-icon");
    iconWrap.appendChild(AdminCommon.icon(iconName || "alert", 18));
    box.appendChild(iconWrap);
    var text = AdminCommon.el("div", "");
    var list = Array.isArray(lines) ? lines : [lines];
    list.forEach(function (line) { text.appendChild(AdminCommon.el("p", "", line)); });
    box.appendChild(text);
    return box;
  }

  function fieldReadonly(label, value, wide) {
    var box = AdminCommon.el("div", "field-readonly" + (wide ? " field-readonly-wide" : ""));
    box.appendChild(AdminCommon.el("span", "field-readonly-label", label));
    box.appendChild(AdminCommon.el("span", "field-readonly-value", value == null || value === "" ? "—" : String(value)));
    return box;
  }

  function digestItem(label, value) {
    var box = AdminCommon.el("div", "digest-item");
    box.appendChild(AdminCommon.el("span", "digest-item-label", label));
    box.appendChild(AdminCommon.el("strong", "digest-item-value", value || "—"));
    return box;
  }

  function previewImage(data, fileId, alt) {
    var wrap = AdminCommon.el("span", "");
    var img = document.createElement("img");
    img.className = "cover-preview-img";
    img.alt = alt || "图片预览";
    img.src = AdminApi.heritageImagePreviewUrl(data.heritage.id, fileId);
    img.addEventListener("error", function () {
      if (img.parentNode) {
        var fallback = AdminCommon.el("span", "cover-preview-glyph", "预览不可用");
        fallback.style.fontSize = "0.72rem";
        fallback.style.lineHeight = "1.3";
        fallback.style.textAlign = "center";
        img.parentNode.replaceChild(fallback, img);
      }
    });
    wrap.appendChild(img);
    return wrap;
  }

  /* ---------- 写操作失败统一处理 ---------- */

  async function recoverAfterConflict(message) {
    AdminCommon.closeModal(true, true);
    AdminCommon.showToast(message, "error");
    var result = await AdminAuth.revalidateNow("write-conflict");
    if (!result) {
      loadDetail();
      return;
    }
    if (result.status === "authed" && !result.changed) {
      loadDetail();
    }
  }

  async function handleWriteFailure(res, context, helpers) {
    if (!AdminAuth.isCurrent(context)) {
      AdminCommon.closeModal(true, true);
      AdminAuth.revalidateNow("write-identity");
      return;
    }
    if (res.resultUnknown) {
      showResultUnknown(res.message || "网络或响应异常，操作结果暂未确认。");
      return;
    }
    if (res.code === 40004) {
      await recoverAfterConflict("安全校验失败，已清除本次填写内容，请重新核对身份与资料状态后再操作。");
      return;
    }
    if (res.code === 40902) {
      await recoverAfterConflict(res.message || "资料状态或内容已发生变化，请重新核对后再操作。");
      return;
    }
    if (res.code === 40101 || res.code === 40102 || res.code === 40303
        || res.code === 50312 || res.status === 401) {
      AdminCommon.closeModal(true, true);
      AdminAuth.handleApiFailure(res);
      return;
    }
    if (res.code === 40401) {
      AdminCommon.closeModal(true, true);
      AdminCommon.showToast(res.message || "目标记录不存在。", "error");
      loadDetail();
      return;
    }
    if (helpers) {
      helpers.setBusy(false);
      helpers.setError(res.message || "操作失败，请稍后重试。");
    } else {
      AdminCommon.showToast(res.message || "操作失败，请稍后重试。", "error");
    }
  }

  function captureContextOrToast() {
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context || !AdminAuth.isCurrent(context)) {
      AdminCommon.showToast("登录状态已变化，请刷新页面后重新核对。", "error");
      return null;
    }
    return context;
  }

  /* ---------- 各区块渲染 ---------- */

  function renderProfile(data) {
    var h = data.heritage;
    var p = data.permissions;
    var profile = AdminCommon.el("section", "profile-card");
    var main = AdminCommon.el("div", "profile-main");
    var avatar = glyphNode(h.name, "profile-avatar");
    main.appendChild(avatar);
    var text = AdminCommon.el("div", "profile-text");
    var nameLine = AdminCommon.el("div", "profile-name-line");
    nameLine.appendChild(AdminCommon.el("h2", "profile-name", h.name));
    nameLine.appendChild(AdminCommon.badge(
      "ID #" + h.id, "neutral"));
    nameLine.appendChild(AdminCommon.badge(
      AdminCommon.heritageCoverLabel(data.cover_state),
      data.cover_state === "authorized_image" ? "success" : "neutral"));
    nameLine.appendChild(AdminCommon.badge(
      AdminCommon.heritageLicenseLabel(data.license_state),
      data.license_state === "authorized" ? "success"
        : data.license_state === "rejected" ? "danger" : "warn"));
    nameLine.appendChild(AdminCommon.badge(
      AdminCommon.heritageReviewLabel(data.review_status.state),
      data.review_status.approved ? "success" : "warn"));
    text.appendChild(nameLine);
    text.appendChild(AdminCommon.el("p", "profile-meta",
      "分类：" + (h.category || "—") + " · 级别：" + (h.level || "未填写")
      + " · 地区：" + (h.region || "—")
      + " · 创建时间：" + AdminCommon.formatDateTime(h.created_at)));
    main.appendChild(text);
    profile.appendChild(main);

    var actions = AdminCommon.el("div", "profile-actions");
    var refreshBtn = AdminCommon.el("button", "btn btn-secondary", "刷新详情");
    refreshBtn.type = "button";
    refreshBtn.addEventListener("click", function () { loadDetail(); });
    actions.appendChild(refreshBtn);
    if (p.can_edit) {
      var editLink = AdminCommon.el("a", "btn btn-primary", "编辑草稿");
      editLink.href = "/admin/heritage-edit.html?id=" + h.id;
      actions.appendChild(editLink);
    } else {
      var reason = p.blocked_reason
        ? AdminCommon.failureLabel(p.blocked_reason) + "（" + p.blocked_reason + "）"
        : "当前不可编辑";
      actions.appendChild(AdminCommon.el("span", "hint", "后端权限：" + reason));
    }
    profile.appendChild(actions);
    return profile;
  }

  function renderDigest(data) {
    var block = sectionEl("内容指纹与审核结论", "shield", "指纹由后端计算，审核结论只对当前草稿指纹有效。");
    var grid = AdminCommon.el("div", "digest-grid");
    grid.appendChild(digestItem("正式内容指纹（published_digest）", AdminCommon.shortDigest(data.published_digest)));
    grid.appendChild(digestItem("当前草稿指纹（draft_digest）",
      data.review_status.draft_digest ? AdminCommon.shortDigest(data.review_status.draft_digest) : "暂无草稿"));
    grid.appendChild(digestItem("后端审核状态（state）", data.review_status.state + " · "
      + AdminCommon.heritageReviewLabel(data.review_status.state)));
    grid.appendChild(digestItem("后端判定是否通过（approved）",
      data.review_status.approved ? "已通过" : "未通过"));
    block.body.appendChild(grid);
    if (data.draft && data.draft.base_stale) {
      block.body.appendChild(noticeBox("warn", "alert", [
        "后端提示：草稿基于旧正式指纹（base_stale=true）。正式内容、来源或授权已变化，保存草稿或发布前请重新核对。"
      ]));
    }
    return block.section;
  }

  function renderFormal(data) {
    var h = data.heritage;
    var block = sectionEl("正式资料字段（只读）", "file",
      "公开页面当前展示的正式内容；编辑只能通过草稿与发布流程修改。");
    var grid = AdminCommon.el("div", "field-readonly-grid");
    grid.appendChild(fieldReadonly("项目名称（受保护）", h.name));
    grid.appendChild(fieldReadonly("资料 ID / 创建时间（受保护）",
      "#" + h.id + " · " + AdminCommon.formatDateTime(h.created_at)));
    grid.appendChild(fieldReadonly("分类", h.category));
    grid.appendChild(fieldReadonly("级别", h.level));
    grid.appendChild(fieldReadonly("地区", h.region, true));
    block.body.appendChild(grid);
    [
      ["简介", h.description],
      ["历史渊源", h.history],
      ["工艺流程", h.craft_process],
      ["纹样特征", h.pattern],
      ["色彩特征", h.color],
      ["来源摘要（source 兼容字段）", h.source]
    ].forEach(function (pair) {
      var wrap = AdminCommon.el("div", "text-block");
      wrap.appendChild(AdminCommon.el("span", "text-block-label", pair[0]));
      wrap.appendChild(AdminCommon.el("span", "", pair[1] == null || pair[1] === "" ? "—" : String(pair[1])));
      block.body.appendChild(wrap);
    });
    block.body.appendChild(noticeBox("info", "shield", [
      "名称、ID、创建时间与精选顺序（代码常量）不在编辑范围；封面只能通过授权与草稿封面流程修改。"
    ]));
    return block.section;
  }

  function renderDiffList(diffs) {
    if (!diffs.length) {
      return AdminCommon.recordEmpty("当前没有字段或封面差异。");
    }
    var list = AdminCommon.el("div", "diff-list");
    diffs.forEach(function (diff) {
      var item = AdminCommon.el("div", "diff-item");
      item.appendChild(AdminCommon.el("span", "diff-field",
        AdminCommon.heritageFieldLabel(diff.field) + "（" + diff.field + "）"));
      var values = AdminCommon.el("div", "diff-values");
      var formal = AdminCommon.el("div", "diff-side diff-formal");
      formal.appendChild(AdminCommon.el("span", "diff-side-label", "正式值"));
      formal.appendChild(document.createTextNode(diff.formal == null || diff.formal === "" ? "（空）" : String(diff.formal)));
      var draft = AdminCommon.el("div", "diff-side diff-draft");
      draft.appendChild(AdminCommon.el("span", "diff-side-label", "草稿值"));
      draft.appendChild(document.createTextNode(diff.draft == null || diff.draft === "" ? "（空）" : String(diff.draft)));
      values.appendChild(formal);
      values.appendChild(draft);
      item.appendChild(values);
      list.appendChild(item);
    });
    return list;
  }

  function renderDraft(data) {
    var draft = data.draft;
    var rs = data.review_status;
    var block = sectionEl("草稿、差异与审核状态", "edit",
      "草稿不会影响公开页面；发布前由后端校验两轮审核、来源、授权与一致性。");

    if (data.permissions.can_edit) {
      var editLink = AdminCommon.el("a", "btn btn-secondary btn-sm", "前往编辑页");
      editLink.href = "/admin/heritage-edit.html?id=" + data.heritage.id;
      block.actions.appendChild(editLink);
    }
    if (draft && data.permissions.can_edit) {
      var discardBtn = AdminCommon.el("button", "btn btn-danger btn-sm", "放弃草稿");
      discardBtn.type = "button";
      discardBtn.addEventListener("click", function () { openDiscardModal(data); });
      block.actions.appendChild(discardBtn);
    }

    if (!draft) {
      block.body.appendChild(AdminCommon.recordEmpty(
        "暂无草稿。点击“编辑草稿”修改白名单字段并保存后，才会生成草稿内容指纹。"));
    } else {
      var grid = AdminCommon.el("div", "digest-grid");
      grid.appendChild(digestItem("草稿修订号（revision）", "#" + draft.revision));
      grid.appendChild(digestItem("最近保存时间", AdminCommon.formatDateTime(draft.updated_at)));
      grid.appendChild(digestItem("草稿封面文件 ID",
        draft.cover_file_id == null ? "汉字封面（null）" : "#" + draft.cover_file_id));
      grid.appendChild(digestItem("草稿内容指纹", AdminCommon.shortDigest(draft.content_digest)));
      block.body.appendChild(grid);
      block.body.appendChild(AdminCommon.el("h3", "section-sub", "已保存草稿与正式内容的差异（后端返回）"));
      block.body.appendChild(renderDiffList(data.preview.diffs));
    }

    // 发布前阻断项：完全展示后端结果
    block.body.appendChild(AdminCommon.el("h3", "section-sub", "发布前校验阻断项（后端返回）"));
    if (data.preview.blockers.length) {
      var list = AdminCommon.el("ul", "blocker-list");
      data.preview.blockers.forEach(function (blocker) {
        var li = AdminCommon.el("li", "blocker-item");
        li.appendChild(AdminCommon.el("span", "blocker-code", blocker.code));
        li.appendChild(AdminCommon.el("span", "", blocker.message || AdminCommon.failureLabel(blocker.code)));
        list.appendChild(li);
      });
      block.body.appendChild(list);
    } else {
      block.body.appendChild(AdminCommon.el("div", "blocker-ok", "后端校验未发现发布阻断项。"));
    }

    // 两轮审核摘要：直接展示后端 review_status
    block.body.appendChild(AdminCommon.el("h3", "section-sub", "两轮审核状态（后端返回）"));
    var roundGrid = AdminCommon.el("div", "field-readonly-grid");
    [
      { label: "初审（第 1 轮）", item: rs.round1 },
      { label: "复审（第 2 轮）", item: rs.round2 }
    ].forEach(function (round) {
      var item = round.item;
      var text;
      if (!item) {
        text = "暂无记录";
      } else {
        text = "#" + item.id + " · " + AdminCommon.heritageReviewResultLabel(item.result)
          + " · " + AdminCommon.formatDateTime(item.created_at)
          + " · " + (item.matches_current ? "与当前草稿指纹一致" : "对应旧指纹（已失效）");
      }
      roundGrid.appendChild(fieldReadonly(round.label, text));
    });
    block.body.appendChild(roundGrid);
    block.body.appendChild(AdminCommon.el("p", "hint",
      "审核状态、是否通过及阻断原因均由后端计算，页面不自行推算；任何字段、封面、来源或授权变化都会使旧审核失效。"));
    return block.section;
  }

  function renderSources(data) {
    var block = sectionEl("来源记录", "link",
      "每条来源须来自权威原文；来源变化会改变内容指纹，使已有两轮审核失效。");
    if (data.permissions.can_edit) {
      var addBtn = AdminCommon.el("button", "btn btn-primary btn-sm", "新增来源");
      addBtn.type = "button";
      addBtn.addEventListener("click", function () { openSourceModal(data, null); });
      block.actions.appendChild(addBtn);
    }
    if (!data.sources.length) {
      block.body.appendChild(AdminCommon.recordEmpty(
        "暂无来源记录。发布前至少需要一条已核实来源记录。"));
      return block.section;
    }
    var list = AdminCommon.el("div", "record-list");
    data.sources.forEach(function (source) {
      var item = AdminCommon.el("article", "record-item");
      var head = AdminCommon.el("div", "record-head");
      var titleWrap = AdminCommon.el("div", "");
      titleWrap.appendChild(AdminCommon.el("h3", "record-title", "#" + source.id + " " + source.title));
      var meta = AdminCommon.el("div", "record-meta");
      meta.appendChild(AdminCommon.el("span", "", "发布机构：" + (source.publisher || "—")));
      meta.appendChild(AdminCommon.el("span", "", "类型：" + AdminCommon.heritageSourceTypeLabel(source.source_type)));
      meta.appendChild(AdminCommon.el("span", "", "核对日期：" + (source.accessed_at || "—")));
      meta.appendChild(AdminCommon.el("span", "", "录入时间：" + AdminCommon.formatDateTime(source.created_at)));
      titleWrap.appendChild(meta);
      head.appendChild(titleWrap);
      head.appendChild(AdminCommon.badge(
        AdminCommon.heritageSourceTypeLabel(source.source_type), "info"));
      item.appendChild(head);

      if (source.url) {
        var link = AdminCommon.el("a", "record-link", source.url);
        link.href = source.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        item.appendChild(link);
      } else {
        item.appendChild(AdminCommon.el("p", "record-notes", "无原文链接（纸质资料须在备注注明出处）。"));
      }
      if (source.notes) {
        item.appendChild(AdminCommon.el("p", "record-notes", "备注：" + source.notes));
      }
      if (data.permissions.can_edit) {
        var actions = AdminCommon.el("div", "record-actions");
        var editBtn = AdminCommon.el("button", "btn btn-secondary btn-sm", "修改来源");
        editBtn.type = "button";
        editBtn.addEventListener("click", function () { openSourceModal(data, source); });
        actions.appendChild(editBtn);
        var delBtn = AdminCommon.el("button", "btn btn-danger btn-sm", "删除来源");
        delBtn.type = "button";
        delBtn.addEventListener("click", function () { openDeleteSourceModal(data, source); });
        actions.appendChild(delBtn);
        item.appendChild(actions);
      }
      list.appendChild(item);
    });
    block.body.appendChild(list);
    return block.section;
  }

  function renderCoverLicenses(data) {
    var block = sectionEl("封面与图片授权", "image",
      "仅 authorized 授权可设为封面；撤权后公开受控图片接口立即失效，发布前须满足授权与来源匹配。");
    if (data.permissions.can_edit) {
      var licenseBtn = AdminCommon.el("button", "btn btn-secondary btn-sm", "登记 / 更新授权");
      licenseBtn.type = "button";
      licenseBtn.addEventListener("click", function () { openLicenseModal(data, null); });
      block.actions.appendChild(licenseBtn);
      var coverBtn = AdminCommon.el("button", "btn btn-primary btn-sm", "设置草稿封面");
      coverBtn.type = "button";
      coverBtn.addEventListener("click", function () { openCoverModal(data); });
      block.actions.appendChild(coverBtn);
    }

    // 封面预览（草稿封面优先，否则正式封面）
    var formalCover = data.heritage.cover_file_id;
    var draftCover = data.draft ? data.draft.cover_file_id : formalCover;
    var preview = AdminCommon.el("div", "cover-preview");
    if (draftCover == null) {
      preview.appendChild(glyphNode(data.heritage.name, "cover-preview-glyph"));
    } else {
      preview.appendChild(previewImage(data, draftCover, "草稿封面预览"));
    }
    var info = AdminCommon.el("div", "cover-preview-info");
    info.appendChild(AdminCommon.el("strong", "",
      "正式封面：" + (formalCover == null ? "汉字封面" : "文件 #" + formalCover)
      + " · 草稿封面：" + (draftCover == null ? "汉字封面" : "文件 #" + draftCover)));
    info.appendChild(document.createTextNode(
      "后端封面状态：" + data.cover_state + "（" + AdminCommon.heritageCoverLabel(data.cover_state)
      + "）· 授权状态：" + data.license_state + "（" + AdminCommon.heritageLicenseLabel(data.license_state) + "）"));
    preview.appendChild(info);
    block.body.appendChild(preview);

    if (formalCover != null && data.cover_state === "glyph") {
      block.body.appendChild(noticeBox("warn", "alert", [
        "后端显示正式封面当前没有有效授权：公开接口不会返回该图片。可重新授权，或在草稿中选择汉字封面后重新完成两轮审核并发布。"
      ]));
    }

    if (!data.licenses.length) {
      block.body.appendChild(AdminCommon.recordEmpty(
        "暂无图片授权记录。未取得授权前继续使用汉字封面。"));
      return block.section;
    }
    var list = AdminCommon.el("div", "record-list");
    data.licenses.forEach(function (license) {
      var item = AdminCommon.el("article", "record-item");
      var head = AdminCommon.el("div", "record-head");
      var titleWrap = AdminCommon.el("div", "");
      titleWrap.appendChild(AdminCommon.el("h3", "record-title",
        "#" + license.id + " 文件 " + (license.file_id == null ? "（空）" : "#" + license.file_id)
        + " · 来源 " + (license.source_record_id == null ? "（空）" : "#" + license.source_record_id)));
      var meta = AdminCommon.el("div", "record-meta");
      meta.appendChild(AdminCommon.el("span", "", "许可名称：" + (license.license_name || "—")));
      meta.appendChild(AdminCommon.el("span", "", "核验时间：" + AdminCommon.formatDateTime(license.reviewed_at)));
      meta.appendChild(AdminCommon.el("span", "", "核验管理员：#" + (license.reviewed_by == null ? "—" : license.reviewed_by)));
      titleWrap.appendChild(meta);
      head.appendChild(titleWrap);
      var variant = license.license_status === "authorized" ? "success"
        : license.license_status === "rejected" ? "danger" : "warn";
      head.appendChild(AdminCommon.badge(
        AdminCommon.heritageLicenseStatusLabel(license.license_status), variant));
      item.appendChild(head);

      if (license.file_id != null) {
        var thumbRow = AdminCommon.el("div", "cover-preview");
        thumbRow.appendChild(previewImage(data, license.file_id, "授权图片预览"));
        var thumbInfo = AdminCommon.el("div", "cover-preview-info");
        thumbInfo.appendChild(AdminCommon.el("strong", "", "管理员受控预览（需管理员会话，不写审计）"));
        thumbInfo.appendChild(document.createTextNode("文件 ID #" + license.file_id + "，仅用于核对图片内容与授权。"));
        thumbRow.appendChild(thumbInfo);
        item.appendChild(thumbRow);
      }
      item.appendChild(AdminCommon.el("p", "record-notes",
        "授权证据：" + (license.evidence_note || "—")));
      if (license.attribution) {
        item.appendChild(AdminCommon.el("p", "record-notes", "署名要求：" + license.attribution));
      }
      if (data.permissions.can_edit) {
        var actions = AdminCommon.el("div", "record-actions");
        var editBtn = AdminCommon.el("button", "btn btn-secondary btn-sm", "更新授权");
        editBtn.type = "button";
        editBtn.addEventListener("click", function () { openLicenseModal(data, license); });
        actions.appendChild(editBtn);
        item.appendChild(actions);
      }
      list.appendChild(item);
    });
    block.body.appendChild(list);
    return block.section;
  }

  function renderReviews(data) {
    var block = sectionEl("两轮审核记录", "history",
      "审核记录只追加、不修改、不删除；结论只对提交时的内容指纹有效。");
    if (data.draft && data.permissions.can_review) {
      var reviewBtn = AdminCommon.el("button", "btn btn-primary btn-sm", "提交审核");
      reviewBtn.type = "button";
      reviewBtn.addEventListener("click", function () { openReviewModal(data); });
      block.actions.appendChild(reviewBtn);
    } else if (!data.draft) {
      block.actions.appendChild(AdminCommon.el("span", "hint", "请先保存草稿后再提交审核"));
    } else if (!data.permissions.can_review) {
      block.actions.appendChild(AdminCommon.el("span", "hint",
        "后端权限：" + (data.permissions.blocked_reason
          ? AdminCommon.failureLabel(data.permissions.blocked_reason)
          : "当前不可提交审核")));
    }

    if (!data.reviews.length) {
      block.body.appendChild(AdminCommon.recordEmpty("暂无审核记录。"));
      return block.section;
    }
    var list = AdminCommon.el("div", "record-list");
    data.reviews.forEach(function (review) {
      var item = AdminCommon.el("article", "record-item");
      var head = AdminCommon.el("div", "record-head");
      var titleWrap = AdminCommon.el("div", "");
      titleWrap.appendChild(AdminCommon.el("h3", "record-title",
        "#" + review.id + " · " + (review.review_round === 1 ? "初审（第 1 轮）" : "复审（第 2 轮）")));
      var meta = AdminCommon.el("div", "record-meta");
      meta.appendChild(AdminCommon.el("span", "", "提交时间：" + AdminCommon.formatDateTime(review.created_at)));
      meta.appendChild(AdminCommon.el("span", "", "审核管理员：#" + review.reviewer_admin_id));
      meta.appendChild(AdminCommon.el("span", "", "内容指纹：" + AdminCommon.shortDigest(review.content_digest)));
      meta.appendChild(AdminCommon.el("span", "", "证据来源：" + (
        review.evidence_source_ids && review.evidence_source_ids.length
          ? review.evidence_source_ids.map(function (id) { return "#" + id; }).join("、")
          : "无")));
      titleWrap.appendChild(meta);
      head.appendChild(titleWrap);
      head.appendChild(AdminCommon.badge(
        AdminCommon.heritageReviewResultLabel(review.result),
        review.result === "passed" ? "success" : "danger"));
      item.appendChild(head);
      item.appendChild(AdminCommon.el("p", "record-notes", "核对说明：" + review.notes));
      list.appendChild(item);
    });
    block.body.appendChild(list);
    return block.section;
  }

  function renderBackup(data) {
    var block = sectionEl("修改前专属备份", "save",
      "备份包含数据库、heritage_data.json 与草稿（如存在）；仅创建与校验，不提供在线恢复整库。");
    if (data.permissions.can_backup) {
      var backupBtn = AdminCommon.el("button", "btn btn-secondary btn-sm", "创建备份");
      backupBtn.type = "button";
      backupBtn.addEventListener("click", function () { openBackupModal(data); });
      block.actions.appendChild(backupBtn);
    }
    var resultBox = AdminCommon.el("div", "");
    if (lastBackup) {
      resultBox.appendChild(noticeBox("info", "save", [
        "最近一次备份：" + lastBackup.name,
        "大小：" + AdminCommon.formatBytes(lastBackup.size) + "（" + AdminCommon.formatNumber(lastBackup.size) + " 字节）"
        + " · 创建时间：" + AdminCommon.formatDateTime(lastBackup.created_at),
        "SHA-256：" + lastBackup.sha256
      ]));
    } else {
      block.body.appendChild(AdminCommon.recordEmpty(
        "发布前会自动创建并校验专属备份；也可在此手动创建。"));
    }
    block.body.appendChild(resultBox);
    return block.section;
  }

  function renderPublish(data) {
    var h = data.heritage;
    var draft = data.draft;
    var p = data.permissions;
    var block = sectionEl("发布到公开页面", "shield",
      "发布由后端复核草稿指纹、两轮审核、来源、授权与 JSON 一致性，并自动备份后更新数据库与 JSON。");

    if (recoveryNotice) {
      var noticeLines = [
        "发布已提交，但 JSON 同步待恢复（publish_id：" + (recoveryNotice.publish_id || "—") + "）。",
        "数据库已提交为事实来源，系统未自动恢复整库；请勿重复发布，请在下方“发布恢复”中执行恢复流程并核对结果。"
      ];
      block.body.appendChild(noticeBox("danger", "alert", noticeLines));
    }

    var summary = AdminCommon.el("div", "field-readonly-grid");
    summary.appendChild(fieldReadonly("目标项目", h.name + "（ID #" + h.id + "）"));
    summary.appendChild(fieldReadonly("当前草稿",
      draft ? "修订 #" + draft.revision + " · " + AdminCommon.formatDateTime(draft.updated_at) : "暂无草稿"));
    summary.appendChild(fieldReadonly("草稿指纹", draft ? AdminCommon.shortDigest(draft.content_digest) : "—"));
    summary.appendChild(fieldReadonly("正式指纹", AdminCommon.shortDigest(data.published_digest)));
    summary.appendChild(fieldReadonly("后端审核状态",
      AdminCommon.heritageReviewLabel(data.review_status.state)
      + (data.review_status.approved ? "（已通过）" : "（未通过）")));
    summary.appendChild(fieldReadonly("阻断项数量", String(data.preview.blockers.length) + " 项"));
    block.body.appendChild(summary);

    if (p.can_publish && draft && !recoveryNotice) {
      var publishBtn = AdminCommon.el("button", "btn btn-primary", "发布草稿");
      publishBtn.type = "button";
      publishBtn.id = "publishBtn";
      publishBtn.addEventListener("click", function () { openPublishModal(data); });
      block.actions.appendChild(publishBtn);
    } else {
      var disabledBtn = AdminCommon.el("button", "btn btn-primary", "发布草稿");
      disabledBtn.type = "button";
      disabledBtn.id = "publishBtn";
      disabledBtn.disabled = true;
      block.actions.appendChild(disabledBtn);
      var reasonText;
      if (recoveryNotice) {
        reasonText = "存在待恢复的发布记录提示，请先执行发布恢复并重新读取详情后再发布，避免重复提交。";
      } else if (data.preview.blockers.length) {
        reasonText = "后端阻断：" + data.preview.blockers.map(function (b) { return b.message; }).join("；");
      } else {
        reasonText = p.blocked_reason ? AdminCommon.failureLabel(p.blocked_reason) : "当前不满足发布条件";
      }
      block.body.appendChild(noticeBox("warn", "lock", [reasonText]));
    }
    return block.section;
  }

  function renderRecovery(data) {
    var block = sectionEl("发布恢复", "history",
      "检查并恢复未完成的发布记录；按数据库指纹与持久化记录幂等推进，needs_attention 只读阻断，不提供在线整库恢复。");
    var btn = AdminCommon.el("button", "btn btn-secondary btn-sm", "检查并恢复未完成发布");
    btn.type = "button";
    btn.id = "recoverPublishBtn";
    btn.addEventListener("click", function () { openRecoverModal(data); });
    block.actions.appendChild(btn);

    if (data.permissions.blocked_reason === "publish_paused") {
      block.body.appendChild(noticeBox("warn", "alert", [
        "后端提示：存在待恢复的发布记录，已暂停该资料的写入与发布；请先执行恢复或人工核对。"
      ]));
    }

    if (lastRecovery) {
      var r = lastRecovery;
      if (r.blocked) {
        var lines = [
          "恢复被阻断：phase=" + (r.phase || "—") + " · action=" + (r.action || "—")
          + " · publish_id=" + (r.publish_id || "—"),
          "阻断原因：" + ((r.blockers || []).join("、") || "需人工核对")
          + (r.backup_name ? " · 备份文件名：" + r.backup_name : ""),
          "该状态需人工核对数据库与 JSON 后按运维流程处理；后台不提供在线整库恢复。"
        ];
        block.body.appendChild(noticeBox("danger", "alert", lines));
      } else if (r.action === "none") {
        block.body.appendChild(noticeBox("info", "check", [
          "恢复检查完成：当前没有未完成的发布记录（action=none）。"
        ]));
      } else {
        block.body.appendChild(noticeBox("info", "check", [
          "恢复结果：action=" + r.action + " · phase=" + (r.phase || "—")
          + " · recovered=" + (r.recovered ? "true" : "false")
          + " · json_synced=" + (r.json_synced ? "true" : "false")
        ]));
      }
    }
    return block.section;
  }

  function renderDetail(data) {
    AdminCommon.clear(detailRoot);
    var wrap = AdminCommon.el("div", "detail-wrap");
    wrap.appendChild(renderProfile(data));
    var stack = AdminCommon.el("div", "section-stack");
    stack.appendChild(renderDigest(data));
    stack.appendChild(renderDraft(data));
    stack.appendChild(renderPublish(data));
    stack.appendChild(renderSources(data));
    stack.appendChild(renderCoverLicenses(data));
    stack.appendChild(renderReviews(data));
    stack.appendChild(renderBackup(data));
    stack.appendChild(renderRecovery(data));
    stack.appendChild(renderFormal(data));
    wrap.appendChild(stack);
    detailRoot.appendChild(wrap);
  }

  /* ---------- 各写操作弹窗 ---------- */

  function openSourceModal(data, source) {
    var context = captureContextOrToast();
    if (!context) return;
    var isEdit = !!source;
    var sourceOptions = [
      { value: "official_catalog", label: "官方名录" },
      { value: "government_document", label: "政府文件" },
      { value: "museum", label: "博物馆" },
      { value: "research_institution", label: "研究机构" },
      { value: "academic_paper", label: "学术论文" },
      { value: "other", label: "其他（须在备注说明理由）" }
    ];
    AdminCommon.openFormModal({
      title: AdminHeritageForms.title("source", { edit: isEdit, name: data.heritage.name }),
      subtitle: AdminHeritageForms.get("source").subtitle,
      wide: true,
      rows: [
        { label: "目标资料", value: data.heritage.name + "（ID #" + data.heritage.id + "）" },
        { label: "操作类型", value: isEdit ? "修改来源记录 #" + source.id : "新增来源记录" }
      ],
      fields: [
        { name: "title", label: "来源题名", type: "text", required: true, maxLength: 200,
          value: isEdit ? source.title : "", placeholder: "例如：国家级非物质文化遗产代表性项目名录", full: true },
        { name: "publisher", label: "发布机构", type: "text", required: true, maxLength: 120,
          value: isEdit ? source.publisher : "", placeholder: "官方机构、政府、博物馆或研究单位" },
        { name: "source_type", label: "来源类型", type: "select", required: true,
          value: isEdit ? source.source_type : "official_catalog", options: sourceOptions },
        { name: "url", label: "原文链接（可空）", type: "text", maxLength: 500,
          value: isEdit ? (source.url || "") : "", placeholder: "仅支持 http:// 或 https://",
          hint: "纸质资料可留空，但须在备注注明出处。" },
        { name: "accessed_at", label: "核对日期", type: "date", required: true,
          value: isEdit ? source.accessed_at : todayLocal(), hint: "不得晚于当前北京时间日期。" },
        { name: "notes", label: "适用范围 / 核对事实摘要 / 纸质出处", type: "textarea", maxLength: 1000,
          rows: 4, value: isEdit ? (source.notes || "") : "", full: true,
          hint: "无链接的纸质资料或来源类型为“其他”时必须填写。" }
      ],
      reasonRequired: true,
      reasonLabel: "操作原因（必填）",
      reasonPlaceholder: isEdit ? "请填写修改原因，例如：更正发布机构名称" : "请填写新增原因，例如：补充官方名录核对记录",
      confirmLabel: isEdit ? "保存来源修改" : "添加来源记录",
      onConfirm: async function (values, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        var payload = {
          title: values.title,
          publisher: values.publisher,
          url: values.url || null,
          source_type: values.source_type,
          accessed_at: values.accessed_at,
          notes: values.notes || null,
          reason: values.reason
        };
        var res = isEdit
          ? await AdminApi.updateHeritageSource(data.heritage.id, source.id, payload, context)
          : await AdminApi.createHeritageSource(data.heritage.id, payload, context);
        if (res.aborted) { helpers.setBusy(false); return; }
        if (res.ok) {
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast(isEdit ? "来源记录已更新。" : "来源记录已添加。", "success");
          loadDetail();
          return;
        }
        await handleWriteFailure(res, context, helpers);
      }
    });
  }

  function openDeleteSourceModal(data, source) {
    var context = captureContextOrToast();
    if (!context) return;
    AdminCommon.openConfirmModal({
      title: "删除来源记录 #" + source.id + "：" + source.title,
      subtitle: "删除仅移除来源记录本身，不会删除项目或级联删除授权。",
      rows: [
        { label: "目标资料", value: data.heritage.name + "（ID #" + data.heritage.id + "）" },
        { label: "来源记录", value: "#" + source.id + " " + source.title },
        { label: "发布机构", value: source.publisher || "—" }
      ],
      impact: [
        "被图片授权记录引用时，后端会拒绝删除（40902）。",
        "来源变化会改变内容指纹，使已有两轮审核失效，需要重新完成审核。"
      ],
      reasonRequired: true,
      reasonLabel: "删除原因（必填）",
      reasonPlaceholder: "请填写删除原因，例如：来源链接失效且已由新来源替代",
      confirmLabel: "确认删除来源",
      confirmVariant: "danger",
      onConfirm: async function (reason, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        var res = await AdminApi.deleteHeritageSource(
          data.heritage.id, source.id, { reason: reason }, context);
        if (res.aborted) { helpers.setBusy(false); return; }
        if (res.ok) {
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast("来源记录已删除。", "success");
          loadDetail();
          return;
        }
        await handleWriteFailure(res, context, helpers);
      }
    });
  }

  function openLicenseModal(data, license) {
    var context = captureContextOrToast();
    if (!context) return;
    var isEdit = !!license;
    var sourceOptions = [{ value: "", label: "不关联来源（仅汉字封面）" }].concat(
      data.sources.map(function (source) {
        return { value: String(source.id), label: "#" + source.id + " " + source.title };
      }));
    AdminCommon.openFormModal({
      title: AdminHeritageForms.title("license", { edit: isEdit, id: isEdit ? license.id : null, name: data.heritage.name }),
      subtitle: AdminHeritageForms.get("license").subtitle,
      wide: true,
      rows: [
        { label: "目标资料", value: data.heritage.name + "（ID #" + data.heritage.id + "）" },
        { label: "授权状态", value: isEdit ? AdminCommon.heritageLicenseStatusLabel(license.license_status) : "新登记" }
      ],
      fields: [
        { name: "file_id", label: "图片文件 ID（可空）", type: "text", inputMode: "numeric",
          value: isEdit && license.file_id != null ? String(license.file_id) : "",
          placeholder: "例如 1；留空表示仅登记汉字封面授权",
          hint: "文件须已登记在 file_record，MIME 与 heritage/ 路径符合封面规范。" },
        { name: "source_record_id", label: "关联来源记录", type: "select",
          value: isEdit && license.source_record_id != null ? String(license.source_record_id) : "",
          options: sourceOptions, hint: "授权图片必须关联同一项目的来源记录。" },
        { name: "license_status", label: "授权状态", type: "select", required: true,
          value: isEdit ? license.license_status : "unverified",
          options: [
            { value: "unverified", label: "待核实" },
            { value: "authorized", label: "已授权" },
            { value: "rejected", label: "不可使用" }
          ] },
        { name: "license_name", label: "许可名称 / 授权方式", type: "text", maxLength: 200,
          value: isEdit ? (license.license_name || "") : "", placeholder: "例如：CC BY 4.0 / 书面授权",
          hint: "授权通过时必填。" },
        { name: "evidence_note", label: "授权证据摘要或公开许可链接", type: "textarea", maxLength: 1000,
          rows: 3, value: isEdit ? (license.evidence_note || "") : "", full: true,
          hint: "授权通过时必填；请勿填写服务器绝对路径。" },
        { name: "attribution", label: "署名要求（可空）", type: "text", maxLength: 500,
          value: isEdit ? (license.attribution || "") : "", full: true }
      ],
      reasonRequired: true,
      reasonLabel: "操作原因（必填）",
      reasonPlaceholder: isEdit ? "请填写授权变更原因，例如：补充授权证据" : "请填写登记原因，例如：核对公开许可条款",
      confirmLabel: isEdit ? "保存授权修改" : "保存授权记录",
      validate: function (values) {
        if (values.file_id && !/^[1-9]\d{0,11}$/.test(values.file_id)) return "图片文件 ID 必须是正整数或留空。";
        return "";
      },
      onConfirm: async function (values, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        var payload = {
          file_id: values.file_id ? Number(values.file_id) : null,
          source_record_id: values.source_record_id ? Number(values.source_record_id) : null,
          license_status: values.license_status,
          license_name: values.license_name || null,
          evidence_note: values.evidence_note || null,
          attribution: values.attribution || null,
          reason: values.reason
        };
        var res = await AdminApi.updateHeritageLicense(data.heritage.id, payload, context);
        if (res.aborted) { helpers.setBusy(false); return; }
        if (res.ok) {
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast("图片授权记录已保存。", "success");
          loadDetail();
          return;
        }
        await handleWriteFailure(res, context, helpers);
      }
    });
  }

  function openCoverModal(data) {
    var context = captureContextOrToast();
    if (!context) return;
    var authorized = data.licenses.filter(function (item) {
      return item.license_status === "authorized" && item.file_id != null;
    });
    var current = data.draft ? data.draft.cover_file_id : data.heritage.cover_file_id;
    var options = [{ value: "", label: "使用汉字封面（file_id = null）" }].concat(
      authorized.map(function (item) {
        return {
          value: String(item.file_id),
          label: "文件 #" + item.file_id + " · " + (item.license_name || "已授权")
        };
      }));
    var currentValue = current != null && authorized.some(function (item) {
      return item.file_id === current;
    }) ? String(current) : "";
    AdminCommon.openFormModal({
      title: AdminHeritageForms.title("cover", { name: data.heritage.name }),
      subtitle: AdminHeritageForms.get("cover").subtitle,
      rows: [
        { label: "正式封面", value: data.heritage.cover_file_id == null ? "汉字封面" : "文件 #" + data.heritage.cover_file_id },
        { label: "当前草稿封面", value: current == null ? "汉字封面" : "文件 #" + current },
        { label: "可用授权图片", value: authorized.length ? authorized.length + " 张" : "暂无（仅可使用汉字封面）" }
      ],
      impact: ["修改封面会改变草稿内容指纹，已有两轮审核将失效，需要重新审核后再发布。"],
      fields: [
        { name: "file_id", label: "草稿封面", type: "select", required: true,
          value: currentValue, options: options, full: true }
      ],
      reasonRequired: true,
      reasonLabel: "操作原因（必填）",
      reasonPlaceholder: "请填写封面调整原因，例如：更换为已授权图片",
      confirmLabel: "保存封面草稿",
      onConfirm: async function (values, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        var payload = {
          file_id: values.file_id ? Number(values.file_id) : null,
          base_digest: data.published_digest,
          reason: values.reason
        };
        var res = await AdminApi.setHeritageCover(data.heritage.id, payload, context);
        if (res.aborted) { helpers.setBusy(false); return; }
        if (res.ok) {
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast("封面草稿已更新。", "success");
          loadDetail();
          return;
        }
        await handleWriteFailure(res, context, helpers);
      }
    });
  }

  function openReviewModal(data) {
    var context = captureContextOrToast();
    if (!context) return;
    if (!data.draft || !data.review_status.current_digest) {
      AdminCommon.showToast("请先保存草稿后再提交审核。", "error");
      return;
    }
    var evidenceOptions = data.sources.map(function (source) {
      return { value: String(source.id), label: "#" + source.id + " " + source.title + "（" + source.publisher + "）" };
    });
    AdminCommon.openFormModal({
      title: AdminHeritageForms.title("review", { name: data.heritage.name }),
      subtitle: AdminHeritageForms.get("review").subtitle,
      wide: true,
      rows: [
        { label: "目标资料", value: data.heritage.name + "（ID #" + data.heritage.id + "）" },
        { label: "当前草稿指纹", value: AdminCommon.shortDigest(data.review_status.current_digest) },
        { label: "后端审核状态", value: AdminCommon.heritageReviewLabel(data.review_status.state)
          + (data.review_status.approved ? "（已通过）" : "（未通过）") }
      ],
      fields: [
        { name: "review_round", label: "审核轮次", type: "select", required: true, value: "1",
          options: [
            { value: "1", label: "初审（第 1 轮）" },
            { value: "2", label: "复审（第 2 轮）" }
          ] },
        { name: "result", label: "本轮结论", type: "select", required: true, value: "passed",
          options: [
            { value: "passed", label: "通过" },
            { value: "changes_required", label: "需修改" }
          ] },
        { name: "evidence_source_ids", label: "证据来源（可多选；通过时至少 1 条）", type: "checkboxes",
          options: evidenceOptions, value: [], full: true,
          emptyText: "当前没有来源记录，请先在“来源记录”中添加。" },
        { name: "notes", label: "核对说明（必填，2–1000 字）", type: "textarea", required: true,
          maxLength: 1000, rows: 4, value: "", full: true,
          placeholder: "记录逐项核对原文的依据、交叉核验来源或需修改原因。" }
      ],
      reasonLabel: "核对说明",
      confirmLabel: "提交审核记录",
      validate: function (values) {
        var len = Array.from(values.notes || "").length;
        if (len < 2 || len > 1000) return "请填写 2–1000 个字符的核对说明。";
        if (values.result === "passed" && (!values.evidence_source_ids || !values.evidence_source_ids.length)) {
          return "审核通过至少需要一条证据来源。";
        }
        return "";
      },
      onConfirm: async function (values, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        var payload = {
          review_round: Number(values.review_round),
          result: values.result,
          content_digest: data.review_status.current_digest,
          evidence_source_ids: (values.evidence_source_ids || []).map(function (id) { return Number(id); }),
          notes: values.notes
        };
        var res = await AdminApi.createHeritageReview(data.heritage.id, payload, context);
        if (res.aborted) { helpers.setBusy(false); return; }
        if (res.ok) {
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast("审核记录已提交。", "success");
          loadDetail();
          return;
        }
        await handleWriteFailure(res, context, helpers);
      }
    });
  }

  function openBackupModal(data) {
    var context = captureContextOrToast();
    if (!context) return;
    AdminCommon.openFormModal({
      title: AdminHeritageForms.title("backup", { name: data.heritage.name }),
      subtitle: AdminHeritageForms.get("backup").subtitle,
      rows: [
        { label: "目标资料", value: data.heritage.name + "（ID #" + data.heritage.id + "）" },
        { label: "备份范围", value: "数据库 + JSON" + (data.draft ? " + 当前草稿" : "") }
      ],
      impact: ["后台仅创建与校验备份，不提供在线恢复整库；备份文件名与校验值会写入审计。"],
      reasonRequired: true,
      reasonLabel: "备份原因（必填）",
      reasonPlaceholder: "请填写备份原因，例如：发布前手动留存",
      confirmLabel: "创建并校验备份",
      onConfirm: async function (values, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        var res = await AdminApi.createHeritageBackup(
          data.heritage.id, { reason: values.reason }, context);
        if (res.aborted) { helpers.setBusy(false); return; }
        if (res.ok) {
          var backup = res.data && res.data.backup;
          if (!backup || typeof backup.name !== "string" || typeof backup.sha256 !== "string"
              || !Number.isInteger(backup.size)) {
            showResultUnknown("服务器返回的备份响应不完整，操作结果暂未确认。");
            return;
          }
          lastBackup = backup;
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast("备份已创建并校验：" + backup.name, "success");
          loadDetail();
          return;
        }
        await handleWriteFailure(res, context, helpers);
      }
    });
  }

  function openDiscardModal(data) {
    var context = captureContextOrToast();
    if (!context || !data.draft) return;
    AdminCommon.openConfirmModal({
      title: "放弃草稿：" + data.heritage.name,
      subtitle: "放弃后草稿文件将被删除，公开内容不受影响。",
      rows: [
        { label: "目标资料", value: data.heritage.name + "（ID #" + data.heritage.id + "）" },
        { label: "草稿修订号", value: "#" + data.draft.revision },
        { label: "草稿指纹", value: AdminCommon.shortDigest(data.draft.content_digest) }
      ],
      impact: [
        "草稿中的字段与封面修改将被丢弃；来源、授权与审核历史不会被删除。",
        "该操作会写入审计日志。"
      ],
      reasonRequired: true,
      reasonLabel: "放弃原因（必填）",
      reasonPlaceholder: "请填写放弃原因，例如：重新整理编辑方案",
      confirmLabel: "确认放弃草稿",
      confirmVariant: "danger",
      onConfirm: async function (reason, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        var res = await AdminApi.discardHeritageDraft(
          data.heritage.id,
          { expected_revision: data.draft.revision, reason: reason },
          context);
        if (res.aborted) { helpers.setBusy(false); return; }
        if (res.ok) {
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast("草稿已放弃。", "success");
          loadDetail();
          return;
        }
        await handleWriteFailure(res, context, helpers);
      }
    });
  }

  function openPublishModal(data) {
    var context = captureContextOrToast();
    if (!context || !data.draft) return;
    AdminCommon.openFormModal({
      title: AdminHeritageForms.title("publish", { name: data.heritage.name }),
      subtitle: AdminHeritageForms.get("publish").subtitle,
      wide: true,
      rows: [
        { label: "目标项目", value: data.heritage.name + "（ID #" + data.heritage.id + "）" },
        { label: "草稿修订号", value: "#" + data.draft.revision },
        { label: "草稿指纹", value: AdminCommon.shortDigest(data.draft.content_digest) },
        { label: "正式指纹", value: AdminCommon.shortDigest(data.published_digest) },
        { label: "后端审核状态", value: AdminCommon.heritageReviewLabel(data.review_status.state)
          + (data.review_status.approved ? "（已通过）" : "（未通过）") },
        { label: "草稿差异字段", value: data.preview.diffs.length
          ? data.preview.diffs.map(function (d) { return AdminCommon.heritageFieldLabel(d.field); }).join("、")
          : "无字段差异（可能仅草稿元数据）" },
        { label: "来源 / 授权", value: data.sources.length + " 条来源 · " + data.licenses.length + " 条授权" },
        { label: "发布前备份", value: "自动创建并校验数据库 + JSON + 草稿专属备份" }
      ],
      impact: [
        "发布成功后会更新 heritage 表与 data/heritage_data.json，并清除草稿；审核与来源/授权历史保留。",
        "若数据库提交后 JSON 同步失败，系统不会恢复整库，会保留发布记录并提示执行恢复流程。"
      ],
      fields: [
        { name: "confirm", label: "二次确认", type: "checkbox", required: true, value: false, full: true,
          checkboxLabel: "我已核对发布目标、草稿差异、两轮审核结论与备份说明，确认发布",
          hint: "未勾选时无法提交发布请求。" }
      ],
      reasonRequired: true,
      reasonLabel: "发布原因（必填）",
      reasonPlaceholder: "请填写发布原因，例如：完成两轮审核并更正地区表述",
      confirmLabel: "确认发布资料",
      onConfirm: async function (values, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        var res = await AdminApi.publishHeritage(data.heritage.id, {
          draft_digest: data.draft.content_digest,
          base_digest: data.published_digest,
          reason: values.reason,
          confirm: true
        }, context);
        if (res.aborted) { helpers.setBusy(false); return; }
        if (res.ok) {
          var result = res.data;
          if (!result || result.id !== data.heritage.id || typeof result.publish_id !== "string"
              || !isDigest(result.published_digest) || result.json_synced !== true) {
            showResultUnknown("服务器返回的发布成功响应不完整，发布结果暂未确认。");
            return;
          }
          recoveryNotice = null;
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast("资料已发布并同步 JSON。", "success");
          loadDetail();
          return;
        }
        if (res.status === 500 && res.code === 50001 && res.data
            && res.data.needs_recovery === true) {
          AdminCommon.closeModal(true, true);
          recoveryNotice = {
            publish_id: res.data.publish_id || "",
            heritage_id: res.data.heritage_id,
            message: res.message || ""
          };
          AdminCommon.showToast("发布已提交，但 JSON 同步待恢复，请执行发布恢复流程。", "error");
          loadDetail();
          return;
        }
        await handleWriteFailure(res, context, helpers);
      }
    });
  }

  function openRecoverModal(data) {
    var context = captureContextOrToast();
    if (!context) return;
    AdminCommon.openFormModal({
      title: AdminHeritageForms.title("recover"),
      subtitle: AdminHeritageForms.get("recover").subtitle,
      rows: [
        { label: "当前资料", value: data.heritage.name + "（ID #" + data.heritage.id + "）" },
        { label: "后端暂停状态", value: data.permissions.blocked_reason === "publish_paused" ? "已暂停写入与发布" : "未暂停" }
      ],
      impact: [
        "恢复只补齐未完成的 JSON 同步或清理已完成记录，不会用备份覆盖整库。",
        "若记录为 needs_attention，后台会显示阻断原因与备份文件名，需人工核对处理。"
      ],
      reasonRequired: true,
      reasonLabel: "恢复检查原因（必填）",
      reasonPlaceholder: "请填写恢复原因，例如：核对并恢复未完成发布",
      confirmLabel: "执行恢复检查",
      onConfirm: async function (values, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        var res = await AdminApi.recoverHeritagePublish({ reason: values.reason }, context);
        if (res.aborted) { helpers.setBusy(false); return; }
        if (res.ok) {
          var result = res.data;
          if (!result || typeof result.action !== "string" || typeof result.recovered !== "boolean"
              || typeof result.json_synced !== "boolean") {
            showResultUnknown("服务器返回的恢复响应不完整，恢复结果暂未确认。");
            return;
          }
          lastRecovery = result;
          if (!result.blocked) recoveryNotice = null;
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast(result.blocked
            ? "恢复检查完成：存在需人工核对的发布记录。"
            : (result.action === "none" ? "恢复检查完成：没有未完成发布记录。" : "恢复检查已完成。"),
            result.blocked ? "error" : "success");
          loadDetail();
          return;
        }
        await handleWriteFailure(res, context, helpers);
      }
    });
  }

  /* ---------- 结果未知与加载 ---------- */

  function showResultUnknown(message) {
    AdminCommon.closeModal(true, true);
    AdminCommon.clear(detailRoot);
    var box = AdminCommon.el("div", "result-unknown");
    box.setAttribute("role", "alert");
    var iconWrap = AdminCommon.el("div", "state-icon");
    iconWrap.appendChild(AdminCommon.icon("alert", 28));
    box.appendChild(iconWrap);
    box.appendChild(AdminCommon.el("h2", "state-title", "操作结果暂未确认"));
    box.appendChild(AdminCommon.el("p", "state-text", message || "网络或响应异常，操作结果暂未确认。"));
    box.appendChild(AdminCommon.el("p", "state-text",
      "为避免重复操作，系统不会自动重试。请重新读取资料详情核对后再决定下一步。"));
    var actions = AdminCommon.el("div", "state-actions");
    var reread = AdminCommon.el("button", "btn btn-primary", "重新读取资料详情");
    reread.type = "button";
    reread.addEventListener("click", function () { loadDetail(); });
    actions.appendChild(reread);
    var back = AdminCommon.el("a", "btn btn-secondary", "返回资料列表");
    back.href = "/admin/heritage.html";
    actions.appendChild(back);
    box.appendChild(actions);
    detailRoot.appendChild(box);
  }

  async function loadDetail() {
    if (!detailRoot) return;
    if (!targetId) {
      AdminCommon.showError(detailRoot, "资料 ID 不合法或缺失，无法查看详情。", null, {
        title: "无法查看资料详情",
        backHref: "/admin/heritage.html",
        backLabel: "返回资料列表"
      });
      return;
    }
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) return;
    var seq = ++localSeq;
    if (controller) controller.abort();
    controller = new AbortController();
    AdminCommon.showLoading(detailRoot, { layout: "detail", message: "正在加载资料详情…" });

    var res = await AdminApi.getHeritageDetail(targetId, { signal: controller.signal });
    if (res.aborted) return;
    if (seq !== localSeq || !AdminAuth.isCurrent(context)) return;

    if (res.ok) {
      if (!validDetail(res.data)) {
        AdminCommon.showError(detailRoot, "资料详情响应格式异常，请稍后重试。", loadDetail, {
          backHref: "/admin/heritage.html",
          backLabel: "返回资料列表"
        });
        return;
      }
      renderDetail(res.data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    if (res.code === 40401) {
      AdminCommon.showError(detailRoot, "非遗资料不存在。", null, {
        title: "资料不存在",
        backHref: "/admin/heritage.html",
        backLabel: "返回资料列表"
      });
      return;
    }
    AdminCommon.showError(detailRoot, res.message || "资料详情加载失败，请稍后重试。", loadDetail, {
      backHref: "/admin/heritage.html",
      backLabel: "返回资料列表"
    });
  }

  function resetForAuthChange() {
    localSeq++;
    if (controller) {
      controller.abort();
      controller = null;
    }
    lastBackup = null;
    lastRecovery = null;
    recoveryNotice = null;
  }

  function init() {
    detailRoot = document.getElementById("detailRoot");
    var rawId = new URLSearchParams(location.search).get("id") || "";
    targetId = AdminCommon.parsePositiveInt(rawId, 12);

    AdminCommon.initShell({
      navKey: "heritage",
      pageTitle: "资料详情",
      breadcrumb: [
        { label: "管理后台", href: "/admin/" },
        { label: "资料管理", href: "/admin/heritage.html" },
        { label: "资料详情" }
      ]
    });

    window.addEventListener("admin-auth-cleared", resetForAuthChange);
    if (window.AdminAuth) {
      AdminAuth.requireAuth({
        onReady: function () {
          resetForAuthChange();
          loadDetail();
        }
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
