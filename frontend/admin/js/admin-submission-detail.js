/* S15 后台投稿详情与两轮审核发布 */
(function () {
  "use strict";

  var STATUS_LABELS = {
    pending: "待初审", initial_passed: "待复审", approved: "审核通过且已发布",
    rejected: "已驳回", needs_changes: "需要补充", withdrawn: "已撤回",
  };
  var SOURCE_TYPE_LABELS = {
    official_catalog: "官方名录", government_document: "政府文件",
    museum: "博物馆", research_institution: "研究机构",
    academic_paper: "学术论文", other: "普通网页 / 自媒体 / 百科 / 其他",
  };
  var detailEl, container;
  var currentId = null;
  var loadSeq = 0;
  var loading = false;

  function el(tag, cls, text) { return AdminCommon.el(tag, cls, text); }
  function badge(status) {
    var cls = "badge badge-neutral";
    if (status === "approved") cls = "badge badge-success";
    else if (status === "pending") cls = "badge badge-warn";
    else if (status === "initial_passed") cls = "badge badge-info";
    else if (status === "rejected") cls = "badge badge-danger";
    else if (status === "needs_changes") cls = "badge badge-warn";
    return el("span", cls, STATUS_LABELS[status] || status || "—");
  }
  function safeHttpUrl(raw) {
    if (!raw || typeof raw !== "string") return null;
    try {
      var u = new URL(raw);
      if (u.protocol === "http:" || u.protocol === "https:") return u.href;
    } catch (err) { /* ignore */ }
    return null;
  }
  function addKv(dl, label, value) {
    dl.appendChild(el("dt", "", label));
    var dd = el("dd", "", value === null || value === undefined || value === "" ? "—" : String(value));
    dl.appendChild(dd);
  }
  function parseIdFromUrl() {
    var raw = new URLSearchParams(location.search).get("id") || "";
    return /^[1-9]\d{0,11}$/.test(raw) ? raw : null;
  }

  function buildEvidenceList(sources, prefix) {
    var box = el("div", "sub-evidence-list");
    box.setAttribute("data-evidence-list", prefix);
    (sources || []).forEach(function (s) {
      var label = el("label", "sub-evidence-item");
      var input = document.createElement("input");
      input.type = "checkbox";
      input.value = String(s.id);
      input.setAttribute("data-evidence-id", String(s.id));
      input.setAttribute("data-source-type", s.source_type || "");
      label.appendChild(input);
      var span = el("span", "", "来源 #" + s.id + "｜" + (s.title || "") + "｜" + (s.publisher || "") + "｜" + (SOURCE_TYPE_LABELS[s.source_type] || s.source_type || ""));
      label.appendChild(span);
      box.appendChild(label);
    });
    return box;
  }
  function selectedEvidence(prefix) {
    var box = container.querySelector('[data-evidence-list="' + prefix + '"]');
    if (!box) return [];
    return Array.prototype.slice.call(box.querySelectorAll('input[type="checkbox"]:checked'))
      .map(function (input) { return Number(input.value); })
      .filter(function (value) { return Number.isInteger(value) && value > 0; });
  }

  function showResultNotice(text, kind) {
    var region = document.getElementById("submissionActionNotice");
    if (!region) return;
    AdminCommon.clear(region);
    region.hidden = !text;
    region.className = "sub-publish-result" + (kind === "error" ? " is-error" : "");
    if (text) region.textContent = text;
  }

  function showLoginFailureAndReload() {
    AdminCommon.clear(container);
    AdminCommon.showError(container, "无法加载投稿详情，请确认已登录有效管理员账号后重试。", loadDetail);
  }

  function renderDetail(data) {
    AdminCommon.clear(container);
    var headCard = el("div", "sub-detail-card");
    var titleRow = el("div", "filter-row");
    titleRow.style.justifyContent = "space-between";
    titleRow.style.alignItems = "center";
    var title = el("h2", "", "投稿 #" + data.id + " · " + (data.name || "（无名称）"));
    title.style.margin = "0";
    titleRow.appendChild(title);
    titleRow.appendChild(badge(data.status));
    headCard.appendChild(titleRow);
    headCard.appendChild(el("p", "sub-hint", "提交人：" + ((data.submitter && (data.submitter.nickname || data.submitter.username)) || "—") + "（@" + ((data.submitter && data.submitter.username) || "—") + "） · 提交时间 " + AdminCommon.formatDateTime(data.created_at) + " · 最后更新 " + AdminCommon.formatDateTime(data.updated_at)));
    if (data.withdrawn_at) headCard.appendChild(el("p", "sub-hint", "撤回时间：" + AdminCommon.formatDateTime(data.withdrawn_at)));
    container.appendChild(headCard);

    var notice = el("p", "sub-publish-result is-error");
    notice.id = "submissionActionNotice";
    notice.hidden = true;
    notice.setAttribute("role", "alert");
    container.appendChild(notice);

    var grid = el("div", "sub-detail-grid");
    var left = el("div", "");
    var right = el("div", "");

    var infoCard = el("section", "sub-detail-card");
    infoCard.appendChild(el("h2", "", "项目资料"));
    var dl = el("dl", "sub-kv");
    addKv(dl, "项目名称", data.name);
    addKv(dl, "分类", data.category);
    addKv(dl, "地区", data.region);
    addKv(dl, "认定级别", data.level);
    addKv(dl, "项目简介", data.description);
    addKv(dl, "历史沿革", data.history);
    addKv(dl, "工艺流程", data.craft_process);
    addKv(dl, "代表纹样", data.pattern);
    addKv(dl, "色彩特点", data.color);
    infoCard.appendChild(dl);
    left.appendChild(infoCard);

    var srcCard = el("section", "sub-detail-card");
    srcCard.appendChild(el("h2", "", "参考来源（" + ((data.sources || []).length) + " 条）"));
    (data.sources || []).forEach(function (s) {
      var box = el("article", "sub-source-card");
      box.appendChild(el("p", "", "#" + s.id + " · " + (s.title || "")));
      box.appendChild(el("p", "", "发布机构或作者：" + (s.publisher || "—") + " · 类型：" + (SOURCE_TYPE_LABELS[s.source_type] || s.source_type || "—") + " · 访问日期：" + (s.accessed_at || "—")));
      var pLink = el("p", "");
      pLink.appendChild(document.createTextNode("原始 URL："));
      var safe = safeHttpUrl(s.url);
      if (safe) {
        var a = el("a", "", s.url);
        a.href = safe;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        pLink.appendChild(a);
      } else {
        pLink.appendChild(document.createTextNode(s.url || "—"));
      }
      box.appendChild(pLink);
      box.appendChild(el("p", "", "考证依据或支持事实：" + (s.notes || "—")));
      srcCard.appendChild(box);
    });
    left.appendChild(srcCard);

    var reviewCard = el("section", "sub-detail-card");
    reviewCard.appendChild(el("h2", "", "审核记录"));
    function addReview(roundTitle, review) {
      if (!review) return;
      var box = el("div", "sub-review-box");
      box.appendChild(el("h3", "", roundTitle + "：" + ({ passed: "通过", rejected: "驳回", needs_changes: "要求补充" }[review.result] || review.result || "—")));
      box.appendChild(el("p", "", "审核人：" + (review.reviewed_by_username || ("管理员 #" + (review.reviewed_by || "—"))) + " · 时间：" + AdminCommon.formatDateTime(review.reviewed_at)));
      box.appendChild(el("p", "", "审核依据：" + (review.notes || "—")));
      if (review.evidence_source_ids && review.evidence_source_ids.length) {
        box.appendChild(el("p", "", "核对来源编号：" + review.evidence_source_ids.join("、")));
      }
      reviewCard.appendChild(box);
    }
    addReview("初审", data.initial_review);
    addReview("复审", data.second_review);
    if (!data.initial_review && !data.second_review) reviewCard.appendChild(el("p", "sub-hint", "暂无审核记录。"));
    left.appendChild(reviewCard);

    // 右侧操作区：仅按当前状态展示允许操作，权限最终由后端校验
    var actions = data.actions || {};
    if (data.status === "approved" && data.published_heritage_id) {
      var doneCard = el("section", "sub-detail-card");
      doneCard.appendChild(el("h2", "", "已发布"));
      var done = el("div", "sub-publish-result", "投稿已通过两轮审核并发布为正式非遗项目 #" + data.published_heritage_id + "，JSON 已同步。");
      doneCard.appendChild(done);
      var viewLink = el("a", "btn btn-secondary", "查看正式项目");
      viewLink.href = "/admin/heritage-detail.html?id=" + encodeURIComponent(String(data.published_heritage_id));
      doneCard.appendChild(viewLink);
      right.appendChild(doneCard);
    }

    if (actions.can_initial_review) {
      var initCard = el("section", "sub-detail-card");
      initCard.appendChild(el("h2", "", "初审（第一轮）"));
      initCard.appendChild(el("p", "sub-hint", "请逐项核实名称、分类、地区、认定级别及描述，并勾选本次实际核对的来源记录。初审通过后不会发布，仍需单独复审。"));
      initCard.appendChild(buildEvidenceList(data.sources, "initial"));
      var initField = el("div", "field");
      var initLabel = el("label", "", "初审依据（必填，4—1000 字）");
      initLabel.htmlFor = "initialNotes";
      var initNotes = document.createElement("textarea");
      initNotes.id = "initialNotes";
      initNotes.rows = 4;
      initNotes.maxLength = 1000;
      initNotes.placeholder = "记录逐项核对结果及来源对应事实";
      initField.appendChild(initLabel);
      initField.appendChild(initNotes);
      initCard.appendChild(initField);
      var initActions = el("div", "sub-form-actions");
      var initBtn = el("button", "btn btn-primary", "初审通过，进入待复审");
      initBtn.type = "button";
      initBtn.addEventListener("click", function () {
        var notes = initNotes.value.trim();
        var ids = selectedEvidence("initial");
        if (Array.from(notes).length < 4) { showResultNotice("请填写至少 4 个字符的初审依据。", "error"); initNotes.focus(); return; }
        if (!ids.length) { showResultNotice("请至少勾选一条初审核对的来源记录。", "error"); return; }
        openActionConfirm({
          title: "确认初审通过？",
          body: "将把投稿 #" + data.id + " 推进为“待复审”，仍不会公开发布，也不能再次执行初审。",
          confirmLabel: "确认初审通过",
          onExecute: function (ctx) {
            return AdminApi.initialReviewSubmission(data.id, { notes: notes, evidence_source_ids: ids }, { context: ctx });
          }
        });
      });
      initActions.appendChild(initBtn);
      initCard.appendChild(initActions);
      right.appendChild(initCard);
    }

    if (actions.can_approve) {
      var finalCard = el("section", "sub-detail-card");
      finalCard.appendChild(el("h2", "", "复审通过并发布（第二轮）"));
      finalCard.appendChild(el("p", "sub-hint", "请回查原始资料，尽可能再交叉核对另一权威来源。复审发布必须至少勾选一条官方名录、政府文件、博物馆、研究机构或学术论文来源；只有普通网页或自媒体来源不能发布。本操作会创建正式非遗项目、来源记录、两条正式审核记录，并同步 JSON；发布后不可撤销。"));
      finalCard.appendChild(buildEvidenceList(data.sources, "approve"));
      var finalField = el("div", "field");
      var finalLabel = el("label", "", "复审依据（必填，4—1000 字）");
      finalLabel.htmlFor = "approveNotes";
      var finalNotes = document.createElement("textarea");
      finalNotes.id = "approveNotes";
      finalNotes.rows = 4;
      finalNotes.maxLength = 1000;
      finalNotes.placeholder = "记录回查原文、交叉核对结果与最终文案确认";
      finalField.appendChild(finalLabel);
      finalField.appendChild(finalNotes);
      finalCard.appendChild(finalField);
      var finalActions = el("div", "sub-form-actions");
      var finalBtn = el("button", "btn btn-primary", "复审通过并发布");
      finalBtn.type = "button";
      finalBtn.addEventListener("click", function () {
        var notes = finalNotes.value.trim();
        var ids = selectedEvidence("approve");
        if (Array.from(notes).length < 4) { showResultNotice("请填写至少 4 个字符的复审依据。", "error"); finalNotes.focus(); return; }
        if (!ids.length) { showResultNotice("请至少勾选一条复审核对的来源记录。", "error"); return; }
        var trustedSelected = Array.prototype.slice.call(
          container.querySelectorAll('[data-evidence-list="approve"] input[type="checkbox"]:checked')
        ).some(function (input) {
          return ["official_catalog", "government_document", "museum",
            "research_institution", "academic_paper"].indexOf(input.getAttribute("data-source-type")) !== -1;
        });
        if (!trustedSelected) {
          showResultNotice("复审发布至少需要选择一条官方名录、政府文件、博物馆、研究机构或学术论文来源；普通网页或自媒体来源不能单独作为发布依据。", "error");
          return;
        }
        openActionConfirm({
          title: "确认复审通过并正式发布？",
          body: "将创建正式非遗项目、来源与两条审核记录并同步 JSON。请确认已完成原文回查与交叉核对。",
          confirmLabel: "确认复审通过并发布",
          onExecute: function (ctx) {
            return AdminApi.approveSubmission(data.id, { notes: notes, evidence_source_ids: ids }, { context: ctx });
          },
          onUnknownRecovery: true
        });
      });
      finalActions.appendChild(finalBtn);
      finalCard.appendChild(finalActions);
      right.appendChild(finalCard);
    }

    if (actions.can_reject || actions.can_needs_changes) {
      var negCard = el("section", "sub-detail-card");
      negCard.appendChild(el("h2", "", "驳回或要求补充"));
      negCard.appendChild(el("p", "sub-hint", "驳回或要求补充后，该投稿不可继续直接发布；投稿人可修改后新建投稿，原记录与审核意见会保留。"));
      var negField = el("div", "field");
      var negLabel = el("label", "", "审核原因（必填，2—500 字）");
      negLabel.htmlFor = "negativeReason";
      var negNotes = document.createElement("textarea");
      negNotes.id = "negativeReason";
      negNotes.rows = 3;
      negNotes.maxLength = 500;
      negNotes.placeholder = "说明需要补充或驳回的具体原因";
      negField.appendChild(negLabel);
      negField.appendChild(negNotes);
      negCard.appendChild(negField);
      var negActions = el("div", "sub-form-actions");
      var needBtn = el("button", "btn btn-secondary", "要求补充");
      needBtn.type = "button";
      needBtn.addEventListener("click", function () {
        submitNegative("needs_changes", "要求补充", needBtn);
      });
      var rejectBtn = el("button", "btn btn-danger", "驳回投稿");
      rejectBtn.type = "button";
      rejectBtn.addEventListener("click", function () {
        submitNegative("rejected", "驳回投稿", rejectBtn);
      });
      negActions.appendChild(needBtn);
      negActions.appendChild(rejectBtn);
      negCard.appendChild(negActions);
      right.appendChild(negCard);
    }

    function submitNegative(kind, label, button) {
      var reason = negNotes.value.trim();
      if (Array.from(reason).length < 2) { showResultNotice("请填写至少 2 个字符的审核原因。", "error"); negNotes.focus(); return; }
      openActionConfirm({
        title: "确认" + label + "？",
        body: "将记录本次审核人、时间与原因；" + label + "后投稿不可继续直接发布。",
        confirmLabel: "确认" + label,
        onExecute: function (ctx) {
          if (kind === "rejected") {
            return AdminApi.rejectSubmission(data.id, { reason: reason }, { context: ctx });
          }
          return AdminApi.needsChangesSubmission(data.id, { reason: reason }, { context: ctx });
        }
      });
    }

    if (!right.children.length) {
      var emptyCard = el("section", "sub-detail-card");
      emptyCard.appendChild(el("h2", "", "当前状态"));
      emptyCard.appendChild(el("p", "sub-hint", "当前投稿没有可执行的管理员审核操作。"));
      right.appendChild(emptyCard);
    }

    grid.appendChild(left);
    grid.appendChild(right);
    container.appendChild(grid);
  }

  function openActionConfirm(options) {
    AdminCommon.openConfirmModal({
      title: options.title,
      subtitle: options.body,
      confirmLabel: options.confirmLabel,
      confirmVariant: "primary",
      reasonRequired: false,
      onConfirm: function (_reason, helpers) {
        executeWrite(options.onExecute, helpers, options.onUnknownRecovery);
      }
    });
  }

  async function executeWrite(call, helpers, onUnknownRecovery) {
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) { AdminCommon.closeModal(true, true); return; }
    helpers.setBusy(true);
    helpers.setError("");
    var res;
    try {
      res = await call(context);
    } catch (err) {
      helpers.setBusy(false);
      helpers.setError("请求异常，操作结果暂未确认，请刷新详情核对。");
      return;
    }
    if (res.aborted) { helpers.setBusy(false); return; }
    if (!AdminAuth.isCurrent(context)) {
      AdminCommon.closeModal(true, true);
      AdminAuth.revalidateNow("submission-write");
      return;
    }
    if (res.resultUnknown) {
      AdminCommon.closeModal(true, true);
      showResultNotice("操作结果暂未确认（网络或响应异常），请刷新详情核对状态；不要重复提交。", "error");
      loadDetail();
      return;
    }
    if (res.ok) {
      AdminCommon.closeModal(true, true);
      AdminCommon.showToast("操作成功，已刷新投稿状态。", "success");
      loadDetail();
      return;
    }
    if (res.code === 40004) {
      AdminCommon.closeModal(true, true);
      showResultNotice("安全校验失败，请刷新页面并重新核对身份后再操作。", "error");
      loadDetail();
      return;
    }
    if (res.code === 40101 || res.code === 40102 || res.code === 40303 || res.code === 50312 || res.status === 401) {
      AdminCommon.closeModal(true, true);
      AdminAuth.handleApiFailure(res);
      return;
    }
    if (res.code === 40902) {
      AdminCommon.closeModal(true, true);
      showResultNotice(res.message || "投稿状态已变化或存在冲突，请刷新后重试。", "error");
      loadDetail();
      return;
    }
    if (res.code === 40401) {
      AdminCommon.closeModal(true, true);
      AdminCommon.showToast(res.message || "投稿不存在。", "error");
      loadDetail();
      return;
    }
    if (res.code === 50001 && res.data && res.data.needs_recovery) {
      AdminCommon.closeModal(true, true);
      AdminCommon.clear(container);
      var notice = document.createElement("div");
      notice.className = "sub-publish-result is-error";
      notice.style.marginTop = "0";
      notice.appendChild(document.createTextNode("发布已写入数据库，但 JSON 同步尚未完成。系统已保留恢复记录并暂停后续发布；请点击下方按钮执行恢复，不要重复发布。"));
      var recoveryActions = document.createElement("div");
      recoveryActions.className = "sub-form-actions";
      var recoverBtn = document.createElement("button");
      recoverBtn.type = "button";
      recoverBtn.className = "btn btn-primary";
      recoverBtn.textContent = "恢复未完成发布";
      recoverBtn.addEventListener("click", async function () {
        recoverBtn.disabled = true;
        var ctx = AdminAuth.captureContext();
        if (!ctx) return;
        var r = await AdminApi.recoverHeritagePublish({ reason: "恢复未完成投稿发布" }, ctx);
        if (r.resultUnknown) {
          AdminCommon.showToast("恢复结果暂未确认，请稍后刷新详情核对。", "error");
          recoveryBtn.disabled = false;
          return;
        }
        if (r.ok) {
          AdminCommon.showToast("发布恢复完成，JSON 已同步。", "success");
          loadDetail();
          return;
        }
        if (r.code === 40101 || r.code === 40102 || r.code === 40303 || r.code === 50312 || r.status === 401) {
          AdminAuth.handleApiFailure(r);
          return;
        }
        AdminCommon.showToast(r.message || "恢复未完成，请稍后重试或联系管理员核对发布记录。", "error");
        recoveryBtn.disabled = false;
      });
      recoveryActions.appendChild(recoverBtn);
      var back = document.createElement("a");
      back.className = "btn btn-secondary";
      back.href = "/admin/submissions.html";
      back.textContent = "返回投稿列表";
      recoveryActions.appendChild(back);
      notice.appendChild(recoveryActions);
      container.appendChild(notice);
      var draft = document.createElement("p");
      draft.className = "sub-hint";
      draft.textContent = "恢复标识仅用于本次排查，不包含凭据或正文。刷新详情也会在下次操作前触发自动恢复检查。";
      container.appendChild(draft);
      return;
    }
    helpers.setBusy(false);
    helpers.setError(res.message || "操作失败，请稍后重试。");
  }

  async function loadDetail() {
    if (!currentId) return;
    if (loading) return;
    loading = true;
    var seq = ++loadSeq;
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) { loading = false; return; }
    AdminCommon.showLoading(container, { layout: "detail", message: "正在加载投稿详情…" });
    var res;
    try {
      res = await AdminApi.getSubmissionDetail(currentId, {});
    } catch (err) {
      loading = false;
      if (seq === loadSeq) showLoginFailureAndReload();
      return;
    }
    loading = false;
    if (seq !== loadSeq || !AdminAuth.isCurrent(context)) return;
    if (res.ok && res.data && Number.isInteger(res.data.id)) {
      renderDetail(res.data);
      return;
    }
    if (res.code === 40101 || res.code === 40102 || res.code === 40303 || res.code === 50312 || res.status === 401) {
      AdminAuth.handleApiFailure(res);
      return;
    }
    if (res.code === 40401 || res.status === 404) {
      AdminCommon.showError(
        container,
        "未找到对应的投稿记录，可能已被删除或编号有误，请返回投稿列表核对。",
        null,
        {
          title: "投稿不存在",
          backHref: "/admin/submissions.html",
          backLabel: "返回投稿列表"
        }
      );
      return;
    }
    showLoginFailureAndReload();
  }

  function showInvalidIdError() {
    AdminCommon.showError(
      container,
      "缺少有效的投稿编号，请从投稿列表进入。",
      null,
      {
        title: "投稿编号无效",
        backHref: "/admin/submissions.html",
        backLabel: "返回投稿列表"
      }
    );
  }

  function init() {
    detailEl = document.getElementById("submissionDetail");
    container = detailEl;
    AdminCommon.initShell({
      navKey: "submissions",
      pageTitle: "投稿详情与审核",
      breadcrumb: [
        { label: "管理后台", href: "/admin/" },
        { label: "投稿审核", href: "/admin/submissions.html" },
        { label: "投稿详情与审核" }
      ]
    });
    currentId = parseIdFromUrl();
    var refresh = document.getElementById("refreshDetailBtn");
    if (refresh) {
      refresh.addEventListener("click", function () {
        if (!currentId) {
          showInvalidIdError();
          return;
        }
        loadDetail();
      });
    }
    window.addEventListener("admin-auth-cleared", function () {
      loadSeq += 1;
      loading = false;
      AdminCommon.clear(container);
    });
    // 先完成管理员身份认证，再校验投稿编号；游客无论编号是否合法都统一进入后台登录引导
    if (window.AdminAuth) {
      AdminAuth.requireAuth({
        onReady: function () {
          if (!currentId) {
            showInvalidIdError();
            return;
          }
          loadDetail();
        }
      });
    } else if (!currentId) {
      showInvalidIdError();
    }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
