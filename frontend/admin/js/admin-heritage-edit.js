/* ============================================================
   非遗资料编辑页（S12.5-03）
   - 数据来源：GET /api/admin/heritage/{id}
   - 仅允许 9 个白名单字段编辑；名称/ID/创建时间/精选/封面不出现输入项
   - 保存草稿：PATCH /api/admin/heritage/{id}（base_digest + expected_revision 乐观锁）
   - 放弃草稿：DELETE /api/admin/heritage/{id}/draft
   - 差异预览为本地输入对比；审核状态与阻断项全部展示后端返回结果
   ============================================================ */
(function () {
  "use strict";

  var FIELDS = [
    { name: "category", label: "分类", type: "input", max: 40, hint: "例如：传统技艺、传统美术、传统戏剧、民俗" },
    { name: "level", label: "级别", type: "input", max: 80, hint: "例如：国家级、省级" },
    { name: "region", label: "地区", type: "input", max: 80, hint: "申报地区或流布范围" },
    { name: "description", label: "简介", type: "textarea", max: 1000, wide: true, rows: 4 },
    { name: "history", label: "历史渊源", type: "textarea", max: 2000, wide: true, rows: 5 },
    { name: "craft_process", label: "工艺流程", type: "textarea", max: 2000, wide: true, rows: 5 },
    { name: "pattern", label: "纹样特征", type: "textarea", max: 2000, wide: true, rows: 4 },
    { name: "color", label: "色彩特征", type: "textarea", max: 2000, wide: true, rows: 4 },
    { name: "source", label: "来源摘要（兼容字段）", type: "textarea", max: 2000, wide: true, rows: 4 }
  ];

  var editRoot = null;
  var targetId = null;
  var localSeq = 0;
  var controller = null;
  var currentDetail = null;
  var fieldInputs = {};
  var fieldErrors = {};
  var diffPreviewEl = null;
  var saveBtn = null;
  var discardBtn = null;

  function isDigest(value) {
    return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
  }

  function validDetail(data) {
    if (!data || typeof data !== "object") return false;
    var h = data.heritage;
    var p = data.permissions;
    var pv = data.preview;
    var rs = data.review_status;
    if (!h || !p || !pv || !rs) return false;
    if (!Number.isInteger(h.id) || h.id !== targetId) return false;
    if (typeof h.name !== "string" || !h.name) return false;
    if (!isDigest(data.published_digest)) return false;
    if (!Array.isArray(pv.diffs) || !Array.isArray(pv.blockers)) return false;
    if (typeof rs.state !== "string" || typeof rs.approved !== "boolean") return false;
    if (typeof p.can_edit !== "boolean") return false;
    if (data.draft !== null) {
      var d = data.draft;
      if (!d || typeof d !== "object" || !d.fields || typeof d.fields !== "object") return false;
      if (!Number.isInteger(d.revision) || d.revision < 0) return false;
      if (!isDigest(d.content_digest)) return false;
    }
    return true;
  }

  function sectionEl(title, iconName, subtitle) {
    var section = AdminCommon.el("section", "heritage-section");
    var head = AdminCommon.el("div", "section-head");
    var main = AdminCommon.el("div", "section-head-main");
    var iconWrap = AdminCommon.el("span", "section-icon");
    iconWrap.appendChild(AdminCommon.icon(iconName || "edit", 18));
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

  function formalValue(field) {
    var raw = currentDetail ? currentDetail.heritage[field] : "";
    return raw == null ? "" : String(raw);
  }

  function currentValues() {
    var values = {};
    FIELDS.forEach(function (field) {
      var input = fieldInputs[field.name];
      values[field.name] = input ? input.value.trim() : "";
    });
    return values;
  }

  function localDiff() {
    var values = currentValues();
    var diffs = [];
    FIELDS.forEach(function (field) {
      var formal = formalValue(field.name);
      if (values[field.name] !== formal) {
        diffs.push({ field: field.name, formal: formal, draft: values[field.name] });
      }
    });
    return diffs;
  }

  function renderDiffPreview() {
    if (!diffPreviewEl) return;
    AdminCommon.clear(diffPreviewEl);
    var diffs = localDiff();
    if (!diffs.length) {
      diffPreviewEl.appendChild(AdminCommon.recordEmpty(
        "当前输入与正式内容一致。"));
      return;
    }
    diffPreviewEl.appendChild(AdminCommon.el("p", "hint",
      "共 " + diffs.length + " 个字段与正式内容不同（本地输入预览，保存后由后端生成草稿指纹）。"));
    var list = AdminCommon.el("div", "diff-list");
    diffs.forEach(function (diff) {
      var item = AdminCommon.el("div", "diff-item");
      item.appendChild(AdminCommon.el("span", "diff-field",
        AdminCommon.heritageFieldLabel(diff.field) + "（" + diff.field + "）"));
      var values = AdminCommon.el("div", "diff-values");
      var formal = AdminCommon.el("div", "diff-side diff-formal");
      formal.appendChild(AdminCommon.el("span", "diff-side-label", "正式值"));
      formal.appendChild(document.createTextNode(diff.formal || "（空）"));
      var draft = AdminCommon.el("div", "diff-side diff-draft");
      draft.appendChild(AdminCommon.el("span", "diff-side-label", "当前输入"));
      draft.appendChild(document.createTextNode(diff.draft || "（空）"));
      values.appendChild(formal);
      values.appendChild(draft);
      item.appendChild(values);
      list.appendChild(item);
    });
    diffPreviewEl.appendChild(list);
  }

  function validateForm() {
    var values = currentValues();
    var valid = true;
    FIELDS.forEach(function (field) {
      var errEl = fieldErrors[field.name];
      var input = fieldInputs[field.name];
      var text = values[field.name];
      var length = Array.from(text).length;
      var message = "";
      if (length < 1) message = field.label + "不能为空。";
      else if (length > field.max) message = field.label + "不能超过 " + field.max + " 个字符。";
      if (errEl) {
        errEl.textContent = message;
        errEl.hidden = !message;
      }
      if (input) {
        if (message) input.setAttribute("aria-invalid", "true");
        else input.removeAttribute("aria-invalid");
      }
      if (message) valid = false;
    });
    return valid ? values : null;
  }

  function clearFieldError(name) {
    var errEl = fieldErrors[name];
    var input = fieldInputs[name];
    if (errEl) {
      errEl.hidden = true;
      errEl.textContent = "";
    }
    if (input) input.removeAttribute("aria-invalid");
  }

  function handleWriteFailure(res, context, helpers) {
    return (async function () {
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
        await recoverAfterConflict(res.message || "草稿或正式内容已发生变化，请重新核对后再操作。");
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
    })();
  }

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

  function captureContextOrToast() {
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context || !AdminAuth.isCurrent(context)) {
      AdminCommon.showToast("登录状态已变化，请刷新页面后重新核对。", "error");
      return null;
    }
    return context;
  }

  function renderEdit(data) {
    AdminCommon.clear(editRoot);
    currentDetail = data;
    fieldInputs = {};
    fieldErrors = {};
    var h = data.heritage;
    var draft = data.draft;
    var p = data.permissions;

    var backLink = document.getElementById("backToDetailLink");
    if (backLink) backLink.href = "/admin/heritage-detail.html?id=" + h.id;

    var wrap = AdminCommon.el("div", "detail-wrap");
    var stack = AdminCommon.el("div", "section-stack");

    // 顶部信息
    var profile = AdminCommon.el("section", "profile-card");
    var main = AdminCommon.el("div", "profile-main");
    var avatar = AdminCommon.el("span", "profile-avatar");
    avatar.setAttribute("aria-hidden", "true");
    var chars = Array.from(h.name);
    avatar.textContent = chars.length ? chars[0] : "遗";
    main.appendChild(avatar);
    var text = AdminCommon.el("div", "profile-text");
    var nameLine = AdminCommon.el("div", "profile-name-line");
    nameLine.appendChild(AdminCommon.el("h2", "profile-name", h.name));
    nameLine.appendChild(AdminCommon.badge("ID #" + h.id, "neutral"));
    nameLine.appendChild(AdminCommon.badge(
      draft ? "有草稿 · 修订 #" + draft.revision : "无草稿", draft ? "warn" : "neutral"));
    nameLine.appendChild(AdminCommon.badge(
      AdminCommon.heritageReviewLabel(data.review_status.state),
      data.review_status.approved ? "success" : "warn"));
    text.appendChild(nameLine);
    text.appendChild(AdminCommon.el("p", "profile-meta",
      "正式指纹：" + AdminCommon.shortDigest(data.published_digest)
      + " · 草稿指纹：" + (draft ? AdminCommon.shortDigest(draft.content_digest) : "暂无草稿")));
    main.appendChild(text);
    profile.appendChild(main);
    var profileActions = AdminCommon.el("div", "profile-actions");
    var detailLink = AdminCommon.el("a", "btn btn-secondary", "查看资料详情");
    detailLink.href = "/admin/heritage-detail.html?id=" + h.id;
    profileActions.appendChild(detailLink);
    profile.appendChild(profileActions);
    wrap.appendChild(profile);
    stack.appendChild(profile);
    wrap.appendChild(stack);
    editRoot.appendChild(wrap);

    if (!p.can_edit) {
      stack.appendChild(noticeBox("warn", "lock", [
        "后端权限提示：当前不可编辑（"
        + (p.blocked_reason ? AdminCommon.failureLabel(p.blocked_reason) + "，" + p.blocked_reason : "受保护状态")
        + "）。请先在详情页处理发布恢复或核对状态。"
      ]));
    }
    if (draft && draft.base_stale) {
      stack.appendChild(noticeBox("warn", "alert", [
        "后端提示：草稿基于旧正式指纹（base_stale=true）。正式内容、来源或授权已变化，保存时将基于最新正式内容并需要重新审核。"
      ]));
    }

    // 编辑表单
    var formBlock = sectionEl("白名单字段编辑", "edit",
      "仅以下 9 个字段可编辑；名称、ID、创建时间、精选顺序与封面不在本页编辑范围。");
    var form = document.createElement("form");
    form.id = "heritageEditForm";
    form.className = "edit-form";
    form.noValidate = true;
    var grid = AdminCommon.el("div", "edit-grid");

    FIELDS.forEach(function (field) {
      var wrapField = AdminCommon.el("div", "field" + (field.wide ? " edit-field-wide" : ""));
      var label = AdminCommon.el("label", "", field.label + "（" + field.name + "）");
      var inputId = "editField_" + field.name;
      label.setAttribute("for", inputId);
      wrapField.appendChild(label);

      var control;
      if (field.type === "textarea") {
        control = document.createElement("textarea");
        control.rows = field.rows || 4;
        if (field.name === "description") control.className = "textarea-tall";
        control.placeholder = "请输入" + field.label;
      } else {
        control = document.createElement("input");
        control.type = "text";
        control.autocomplete = "off";
        control.placeholder = "请输入" + field.label;
      }
      control.id = inputId;
      control.name = field.name;
      control.maxLength = field.max;
      var initial = draft && Object.prototype.hasOwnProperty.call(draft.fields, field.name)
        ? draft.fields[field.name] : formalValue(field.name);
      control.value = initial == null ? "" : String(initial);
      if (!p.can_edit) control.disabled = true;
      wrapField.appendChild(control);

      var meta = AdminCommon.el("div", "field-meta");
      if (field.hint) meta.appendChild(AdminCommon.el("span", "hint", field.hint));
      var counter = AdminCommon.el("span", "char-counter",
        Array.from(control.value).length + " / " + field.max);
      meta.appendChild(counter);
      wrapField.appendChild(meta);

      var errorEl = AdminCommon.el("p", "field-error");
      errorEl.setAttribute("role", "alert");
      errorEl.hidden = true;
      wrapField.appendChild(errorEl);

      fieldInputs[field.name] = control;
      fieldErrors[field.name] = errorEl;

      control.addEventListener("input", function () {
        counter.textContent = Array.from(control.value).length + " / " + field.max;
        clearFieldError(field.name);
        renderDiffPreview();
      });
      grid.appendChild(wrapField);
    });
    form.appendChild(grid);

    var actions = AdminCommon.el("div", "edit-actions");
    saveBtn = AdminCommon.el("button", "btn btn-primary", "保存草稿");
    saveBtn.type = "button";
    saveBtn.id = "saveDraftBtn";
    saveBtn.disabled = !p.can_edit;
    saveBtn.addEventListener("click", function () { openSaveModal(data); });
    actions.appendChild(saveBtn);

    discardBtn = AdminCommon.el("button", "btn btn-danger", "放弃草稿");
    discardBtn.type = "button";
    discardBtn.id = "discardDraftBtn";
    discardBtn.disabled = !draft || !p.can_edit;
    discardBtn.addEventListener("click", function () { openDiscardModal(data); });
    actions.appendChild(discardBtn);

    var reloadBtn = AdminCommon.el("button", "btn btn-secondary", "重新加载");
    reloadBtn.type = "button";
    reloadBtn.addEventListener("click", function () { loadDetail(); });
    actions.appendChild(reloadBtn);

    form.appendChild(actions);
    formBlock.body.appendChild(form);
    if (!draft) {
      formBlock.body.appendChild(noticeBox("info", "edit", [
        "当前没有已保存草稿。填写修改后点击“保存草稿”，只写入后台草稿文件，不会改变公开页面。"
      ]));
    }
    stack.appendChild(formBlock.section);

    // 本地差异预览
    var previewBlock = sectionEl("差异预览", "file",
      "本地输入与正式内容对比；保存后以后端返回的草稿指纹与差异为准。");
    diffPreviewEl = AdminCommon.el("div", "");
    previewBlock.body.appendChild(diffPreviewEl);
    stack.appendChild(previewBlock.section);
    renderDiffPreview();

    // 已保存草稿（后端）
    var savedBlock = sectionEl("已保存草稿与发布前校验（后端返回）", "shield",
      "审核状态与阻断项均由后端计算，页面仅展示；提交审核与发布请在详情页完成。");
    var detailLink2 = AdminCommon.el("a", "btn btn-secondary btn-sm", "前往详情页审核 / 发布");
    detailLink2.href = "/admin/heritage-detail.html?id=" + h.id;
    savedBlock.actions.appendChild(detailLink2);

    if (draft) {
      var draftGrid = AdminCommon.el("div", "digest-grid");
      var items = [
        { label: "草稿修订号", value: "#" + draft.revision },
        { label: "最近保存时间", value: AdminCommon.formatDateTime(draft.updated_at) },
        { label: "草稿指纹", value: AdminCommon.shortDigest(draft.content_digest) },
        { label: "草稿封面", value: draft.cover_file_id == null ? "汉字封面" : "文件 #" + draft.cover_file_id }
      ];
      items.forEach(function (item) {
        var box = AdminCommon.el("div", "digest-item");
        box.appendChild(AdminCommon.el("span", "digest-item-label", item.label));
        box.appendChild(AdminCommon.el("strong", "digest-item-value", item.value));
        draftGrid.appendChild(box);
      });
      savedBlock.body.appendChild(draftGrid);
      if (data.preview.diffs.length) {
        savedBlock.body.appendChild(AdminCommon.el("h3", "section-sub", "已保存草稿差异（后端返回）"));
        var list = AdminCommon.el("div", "diff-list");
        data.preview.diffs.forEach(function (diff) {
          var item = AdminCommon.el("div", "diff-item");
          item.appendChild(AdminCommon.el("span", "diff-field",
            AdminCommon.heritageFieldLabel(diff.field) + "（" + diff.field + "）"));
          var values = AdminCommon.el("div", "diff-values");
          var formal = AdminCommon.el("div", "diff-side diff-formal");
          formal.appendChild(AdminCommon.el("span", "diff-side-label", "正式值"));
          formal.appendChild(document.createTextNode(diff.formal == null || diff.formal === "" ? "（空）" : String(diff.formal)));
          var draftSide = AdminCommon.el("div", "diff-side diff-draft");
          draftSide.appendChild(AdminCommon.el("span", "diff-side-label", "草稿值"));
          draftSide.appendChild(document.createTextNode(diff.draft == null || diff.draft === "" ? "（空）" : String(diff.draft)));
          values.appendChild(formal);
          values.appendChild(draftSide);
          item.appendChild(values);
          list.appendChild(item);
        });
        savedBlock.body.appendChild(list);
      } else {
        savedBlock.body.appendChild(AdminCommon.recordEmpty(
          "已保存草稿与正式内容没有字段或封面差异。"));
      }
    } else {
      savedBlock.body.appendChild(AdminCommon.recordEmpty("暂无已保存草稿。"));
    }

    savedBlock.body.appendChild(AdminCommon.el("h3", "section-sub", "发布前阻断项（后端返回）"));
    if (data.preview.blockers.length) {
      var blockerList = AdminCommon.el("ul", "blocker-list");
      data.preview.blockers.forEach(function (blocker) {
        var li = AdminCommon.el("li", "blocker-item");
        li.appendChild(AdminCommon.el("span", "blocker-code", blocker.code));
        li.appendChild(AdminCommon.el("span", "", blocker.message || AdminCommon.failureLabel(blocker.code)));
        blockerList.appendChild(li);
      });
      savedBlock.body.appendChild(blockerList);
    } else {
      savedBlock.body.appendChild(AdminCommon.el("div", "blocker-ok", "后端校验未发现发布阻断项。"));
    }
    var statusText = "后端审核状态：" + AdminCommon.heritageReviewLabel(data.review_status.state)
      + "（" + data.review_status.state + "）· "
      + (data.review_status.approved ? "已通过" : "未通过");
    savedBlock.body.appendChild(AdminCommon.el("p", "hint", statusText));
    stack.appendChild(savedBlock.section);
  }

  function openSaveModal(data) {
    var context = captureContextOrToast();
    if (!context) return;
    if (!data.permissions.can_edit) {
      AdminCommon.showToast("后端权限提示：当前不可保存草稿。", "error");
      return;
    }
    if (!validateForm()) {
      AdminCommon.showToast("请先修正表单中的字段错误。", "error");
      var firstInvalid = Object.keys(fieldErrors).find(function (name) {
        return fieldErrors[name] && !fieldErrors[name].hidden;
      });
      if (firstInvalid && fieldInputs[firstInvalid]) fieldInputs[firstInvalid].focus();
      return;
    }
    var values = currentValues();
    var diffs = localDiff();
    var draft = data.draft;
    var expectedRevision = draft ? draft.revision : 0;
    AdminCommon.openFormModal({
      title: "保存草稿：" + data.heritage.name,
      subtitle: "保存只写入后台草稿文件，不修改正式 heritage 表、公开接口或 data/heritage_data.json。",
      wide: true,
      rows: [
        { label: "目标资料", value: data.heritage.name + "（ID #" + data.heritage.id + "）" },
        { label: "期望修订号（expected_revision）", value: String(expectedRevision) },
        { label: "正式指纹（base_digest）", value: AdminCommon.shortDigest(data.published_digest) },
        { label: "字段变更数", value: diffs.length + " 个" },
        { label: "变更字段", value: diffs.length
          ? diffs.map(function (d) { return AdminCommon.heritageFieldLabel(d.field); }).join("、")
          : "无（仍会保存草稿记录）" }
      ],
      impact: [
        "保存草稿会改变草稿指纹，已有审核结论若对应旧指纹将自动失效。",
        "并发保存使用乐观锁；如草稿已被其他操作修改，后端返回 40902，页面会提示并重新读取。"
      ],
      reasonRequired: true,
      reasonLabel: "保存原因（必填）",
      reasonPlaceholder: "请填写保存原因，例如：更正苏绣历史渊源表述",
      confirmLabel: "确认保存草稿",
      onConfirm: async function (modalValues, helpers) {
        if (!AdminAuth.isCurrent(context)) {
          AdminCommon.closeModal(true, true);
          await recoverAfterConflict("登录身份或会话已变化，已取消本次操作，请重新核对后再试。");
          return;
        }
        helpers.setBusy(true);
        // 只提交白名单字段：与正式值不同，或草稿中已存在的字段（用于把字段恢复为正式值）
        var fieldsPayload = {};
        FIELDS.forEach(function (field) {
          var value = values[field.name];
          var formal = formalValue(field.name);
          var inDraft = data.draft && data.draft.fields
            && Object.prototype.hasOwnProperty.call(data.draft.fields, field.name);
          if (value !== formal || inDraft) fieldsPayload[field.name] = value;
        });
        var res = await AdminApi.saveHeritageDraft(data.heritage.id, {
          base_digest: data.published_digest,
          expected_revision: expectedRevision,
          fields: fieldsPayload,
          reason: modalValues.reason
        }, context);
        if (res.aborted) { helpers.setBusy(false); return; }
        if (res.ok) {
          var result = res.data;
          if (!result || !result.draft || !isDigest(result.draft.content_digest)
              || !Number.isInteger(result.draft.revision)) {
            showResultUnknown("服务器返回的草稿响应不完整，保存结果暂未确认。");
            return;
          }
          AdminCommon.closeModal(true, true);
          AdminCommon.showToast("草稿已保存（修订 #" + result.draft.revision + "）。", "success");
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
      subtitle: "放弃后草稿文件将被删除，表单恢复为正式内容；公开内容不受影响。",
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

  function showResultUnknown(message) {
    AdminCommon.closeModal(true, true);
    AdminCommon.clear(editRoot);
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
    var back = AdminCommon.el("a", "btn btn-secondary", "返回资料详情");
    back.href = targetId ? "/admin/heritage-detail.html?id=" + targetId : "/admin/heritage.html";
    actions.appendChild(back);
    box.appendChild(actions);
    editRoot.appendChild(box);
  }

  async function loadDetail() {
    if (!editRoot) return;
    if (!targetId) {
      AdminCommon.showError(editRoot, "资料 ID 不合法或缺失，无法编辑。", null, {
        title: "无法编辑资料",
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
    AdminCommon.showLoading(editRoot, { layout: "detail", message: "正在加载资料与草稿…" });

    var res = await AdminApi.getHeritageDetail(targetId, { signal: controller.signal });
    if (res.aborted) return;
    if (seq !== localSeq || !AdminAuth.isCurrent(context)) return;

    if (res.ok) {
      if (!validDetail(res.data)) {
        AdminCommon.showError(editRoot, "资料详情响应格式异常，请稍后重试。", loadDetail, {
          backHref: "/admin/heritage.html",
          backLabel: "返回资料列表"
        });
        return;
      }
      renderEdit(res.data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    if (res.code === 40401) {
      AdminCommon.showError(editRoot, "非遗资料不存在。", null, {
        title: "资料不存在",
        backHref: "/admin/heritage.html",
        backLabel: "返回资料列表"
      });
      return;
    }
    AdminCommon.showError(editRoot, res.message || "资料详情加载失败，请稍后重试。", loadDetail, {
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
    currentDetail = null;
    fieldInputs = {};
    fieldErrors = {};
    diffPreviewEl = null;
    saveBtn = null;
    discardBtn = null;
  }

  function init() {
    editRoot = document.getElementById("editRoot");
    var rawId = new URLSearchParams(location.search).get("id") || "";
    targetId = AdminCommon.parsePositiveInt(rawId, 12);

    AdminCommon.initShell({
      navKey: "heritage",
      pageTitle: "编辑资料草稿",
      breadcrumb: [
        { label: "管理后台", href: "/admin/" },
        { label: "资料管理", href: "/admin/heritage.html" },
        { label: "编辑资料草稿" }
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
