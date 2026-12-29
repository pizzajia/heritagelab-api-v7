/* ============================================================
   作品审核详情页（S12.6-02）
   - 数据来源：GET /api/admin/artworks/{id}、GET /api/admin/artworks/{id}/image
   - 单件驳回 / 下架 / 恢复：必须填写 2–200 字原因，二次确认后 PATCH
   - 不提供批量审核、不新增 pending_review 入口、不展示私人提示词或 AI 原图
   ============================================================ */
(function () {
  "use strict";

  var rootEl = null;
  var artworkId = null;
  var detailSeq = 0;
  var detailController = null;
  var currentData = null;

  function parseId() {
    var raw = new URLSearchParams(location.search).get("id") || "";
    if (!/^[1-9]\d{0,11}$/.test(raw)) return null;
    return raw;
  }

  function statusVariant(status) {
    if (status === "published") return "success";
    if (status === "rejected") return "danger";
    if (status === "hidden") return "warn";
    return "neutral";
  }

  function targetLabel(target) {
    if (target === "rejected") return "驳回作品";
    if (target === "hidden") return "下架作品";
    return "恢复公开";
  }

  function targetVariant(target) {
    return target === "published" ? "primary" : "danger";
  }

  function targetImpact(target) {
    if (target === "rejected") {
      return [
        "驳回后游客与无关用户不可再查看该作品及展示图，仅所有者与管理员可见。",
        "驳回原因将写入审核记录与管理员操作日志，且与状态变更在同一事务提交。"
      ];
    }
    if (target === "hidden") {
      return [
        "下架后游客与无关用户不可再查看该作品及展示图，仅所有者与管理员可见。",
        "下架原因将写入审核记录与管理员操作日志，且与状态变更在同一事务提交。"
      ];
    }
    return [
      "恢复后作品重新进入公开作品广场，游客可读取详情与展示图。",
      "恢复原因将写入审核记录与管理员操作日志，不改变最近一次驳回/下架原因。"
    ];
  }

  function renderDetail(data) {
    currentData = data;
    AdminCommon.clear(rootEl);
    var art = data.artwork;
    var wrap = AdminCommon.el("div", "detail-wrap");
    wrap.appendChild(AdminCommon.el("h1", "sr-only", art.title || "作品审核详情"));

    // 顶部信息卡
    var card = AdminCommon.el("section", "profile-card");
    var imgBox = AdminCommon.el("div", "artwork-preview-box");
    var img = document.createElement("img");
    img.className = "artwork-preview-img";
    img.alt = (art.title || "作品") + " 展示图";
    img.src = AdminApi.artworkImageUrl(art.id);
    img.addEventListener("error", function () {
      img.hidden = true;
      var fallback = AdminCommon.el("div", "cover-preview-glyph", "图");
      fallback.setAttribute("aria-hidden", "true");
      imgBox.appendChild(fallback);
    });
    imgBox.appendChild(img);
    card.appendChild(imgBox);

    var main = AdminCommon.el("div", "profile-main");
    var text = AdminCommon.el("div", "profile-text");
    var nameLine = AdminCommon.el("div", "profile-name-line");
    nameLine.appendChild(AdminCommon.el("h2", "profile-name", art.title || "（无标题）"));
    var badges = AdminCommon.el("div", "badge-row");
    badges.appendChild(AdminCommon.badge(
      AdminCommon.artworkStatusLabel(art.status), statusVariant(art.status)));
    badges.appendChild(AdminCommon.badge(
      AdminCommon.artworkSourceLabel(art.source), "neutral"));
    if (art.is_ai_generated) badges.appendChild(AdminCommon.badge("AI 生成", "info"));
    nameLine.appendChild(badges);
    text.appendChild(nameLine);
    text.appendChild(AdminCommon.el("p", "profile-meta",
      "作品 ID #" + art.id + " · 作者 " + (art.author || "—")
      + " · 所有者 " + (art.owner_username || ("#" + (art.owner_user_id || "—")))));
    main.appendChild(text);
    card.appendChild(main);
    wrap.appendChild(card);

    // 详情网格
    var grid = AdminCommon.el("div", "detail-grid");
    var infoCard = AdminCommon.el("section", "info-card");
    var head = AdminCommon.el("div", "info-card-head");
    head.appendChild(AdminCommon.el("h3", "info-card-title", "作品信息与审核状态"));
    infoCard.appendChild(head);
    var body = AdminCommon.el("div", "info-card-body");
    var rows = AdminCommon.el("div", "detail-rows");
    [
      { label: "作品简介", value: art.description || "—" },
      { label: "发布时间", value: AdminCommon.formatDateTime(art.created_at) },
      { label: "状态变更时间", value: AdminCommon.formatDateTime(art.status_changed_at) },
      { label: "最近审核管理员", value: art.reviewed_by_username || (art.reviewed_by ? ("#" + art.reviewed_by) : "—") },
      { label: "最近审核时间", value: AdminCommon.formatDateTime(art.reviewed_at) },
      { label: "最近驳回/下架原因", value: art.review_reason || "—" }
    ].forEach(function (row) {
      var line = AdminCommon.el("div", "detail-row");
      line.appendChild(AdminCommon.el("span", "detail-label", row.label));
      line.appendChild(AdminCommon.el("span", "detail-value", row.value));
      rows.appendChild(line);
    });
    body.appendChild(rows);
    infoCard.appendChild(body);
    grid.appendChild(infoCard);

    // 操作卡
    var actionCard = AdminCommon.el("section", "info-card");
    var actionHead = AdminCommon.el("div", "info-card-head");
    actionHead.appendChild(AdminCommon.el("h3", "info-card-title", "审核操作"));
    actionCard.appendChild(actionHead);
    var actionBody = AdminCommon.el("div", "info-card-body");
    var transitions = Array.isArray(data.available_transitions) ? data.available_transitions : [];
    if (art.status === "pending_review") {
      var pendingNotice = AdminCommon.el("div", "notice-box notice-info");
      pendingNotice.appendChild(AdminCommon.el("p", "",
        "该作品处于预留的“待审核”状态，第一期不提供进入入口或审核操作。"));
      actionBody.appendChild(pendingNotice);
    } else if (!transitions.length) {
      actionBody.appendChild(AdminCommon.recordEmpty("当前状态没有可执行的审核操作。"));
    } else {
      actionBody.appendChild(AdminCommon.el("p", "hint",
        "仅支持单件操作；每次操作必须填写 2–200 字原因，并写入审核记录与操作日志。"));
      var actionRow = AdminCommon.el("div", "record-actions");
      transitions.forEach(function (tr) {
        var btn = AdminCommon.el("button",
          "btn " + (tr.target_status === "published" ? "btn-primary" : "btn-danger"),
          targetLabel(tr.target_status));
        btn.type = "button";
        btn.setAttribute("data-target", tr.target_status);
        btn.addEventListener("click", function () {
          openActionModal(art, tr);
        });
        actionRow.appendChild(btn);
      });
      actionBody.appendChild(actionRow);
    }
    actionCard.appendChild(actionBody);
    grid.appendChild(actionCard);
    wrap.appendChild(grid);

    // 审核历史
    var historySection = AdminCommon.el("section", "panel");
    var historyHead = AdminCommon.el("div", "panel-head");
    historyHead.appendChild(AdminCommon.el("h2", "panel-title", "审核记录"));
    historySection.appendChild(historyHead);
    var historyBody = AdminCommon.el("div", "panel-body");
    var logs = Array.isArray(data.review_logs) ? data.review_logs : [];
    if (!logs.length) {
      historyBody.appendChild(AdminCommon.recordEmpty("该作品暂无审核记录。"));
    } else {
      var list = AdminCommon.el("div", "record-list");
      logs.forEach(function (log) {
        var item = AdminCommon.el("article", "record-item");
        var rHead = AdminCommon.el("div", "record-head");
        rHead.appendChild(AdminCommon.el("strong", "record-title",
          AdminCommon.artworkActionLabel(log.action) + " · "
          + AdminCommon.artworkStatusLabel(log.from_status) + " → "
          + AdminCommon.artworkStatusLabel(log.to_status)));
        rHead.appendChild(AdminCommon.el("span", "record-meta",
          AdminCommon.formatDateTime(log.created_at)));
        item.appendChild(rHead);
        item.appendChild(AdminCommon.el("p", "record-notes",
          "管理员：" + (log.admin_username || ("#" + log.admin_user_id))
          + " · 原因：" + (log.reason || "—")));
        if (log.detail && typeof log.detail === "object") {
          item.appendChild(AdminCommon.el("p", "record-notes",
            "快照标题：" + (log.detail.title || "—") + " · 来源："
            + AdminCommon.artworkSourceLabel(log.detail.source)));
        }
        list.appendChild(item);
      });
      historyBody.appendChild(list);
    }
    historySection.appendChild(historyBody);
    wrap.appendChild(historySection);

    rootEl.appendChild(wrap);
  }

  function openActionModal(art, transition) {
    var context = AdminAuth.captureContext();
    if (!context) return;
    var target = transition.target_status;
    AdminCommon.openConfirmModal({
      title: targetLabel(target),
      subtitle: "目标作品：" + (art.title || "（无标题）") + "（ID #" + art.id + "）",
      rows: [
        { label: "当前状态", value: AdminCommon.artworkStatusLabel(art.status) },
        { label: "目标状态", value: AdminCommon.artworkStatusLabel(target) }
      ],
      impact: targetImpact(target),
      reasonRequired: true,
      reasonLabel: "操作原因（必填）",
      reasonPlaceholder: "请填写 2–200 个字符的原因，将写入审核记录与操作日志",
      confirmLabel: targetLabel(target),
      confirmVariant: targetVariant(target),
      onConfirm: function (reason, helpers) {
        helpers.setBusy(true);
        helpers.setError("");
        AdminApi.updateArtworkStatus(art.id, {
          target_status: target,
          reason: reason
        }, context).then(function (res) {
          if (res.ok) {
            helpers.close();
            AdminCommon.showToast("作品状态已更新", "success");
            loadDetail();
            return;
          }
          if (AdminAuth.handleApiFailure(res)) return;
          if (res.code === 40902) {
            helpers.close();
            AdminCommon.showToast(res.message || "作品状态已变化，请刷新后重试。", "error");
            loadDetail();
            return;
          }
          if (res.code === 40401) {
            helpers.close();
            AdminCommon.showToast(res.message || "作品不存在或已删除。", "error");
            loadDetail();
            return;
          }
          helpers.setBusy(false);
          helpers.setError(res.resultUnknown
            ? "网络异常，操作结果暂未确认，请刷新详情核对。"
            : (res.message || "操作失败，请稍后重试。"));
        });
      }
    });
  }

  async function loadDetail() {
    var context = window.AdminAuth ? AdminAuth.captureContext() : null;
    if (!context) return;
    if (artworkId === null) {
      AdminCommon.showError(rootEl, "作品 ID 不合法，请返回列表重新选择。", null, {
        title: "无法打开作品详情",
        backHref: "/admin/artworks.html",
        backLabel: "返回作品列表"
      });
      return;
    }
    var seq = ++detailSeq;
    if (detailController) detailController.abort();
    detailController = new AbortController();
    AdminCommon.showLoading(rootEl, { layout: "detail", message: "正在加载作品详情…" });

    var res = await AdminApi.getArtworkDetail(artworkId, {
      signal: detailController.signal
    });
    if (res.aborted) return;
    if (seq !== detailSeq || !AdminAuth.isCurrent(context)) return;

    if (res.ok) {
      var data = res.data;
      if (!data || typeof data !== "object" || !data.artwork
          || typeof data.artwork.id !== "number"
          || !Array.isArray(data.review_logs)
          || !Array.isArray(data.available_transitions)) {
        AdminCommon.showError(rootEl, "作品详情响应格式异常，请稍后重试。", loadDetail, {
          backHref: "/admin/artworks.html", backLabel: "返回作品列表"
        });
        return;
      }
      renderDetail(data);
      return;
    }
    if (AdminAuth.handleApiFailure(res)) return;
    if (res.code === 40401) {
      AdminCommon.showError(rootEl, res.message || "作品不存在或已删除。", loadDetail, {
        title: "作品不存在或已删除",
        backHref: "/admin/artworks.html",
        backLabel: "返回作品列表"
      });
      return;
    }
    AdminCommon.showError(rootEl, res.message || "作品详情加载失败，请稍后重试。", loadDetail, {
      backHref: "/admin/artworks.html", backLabel: "返回作品列表"
    });
  }

  function resetForAuthChange() {
    detailSeq++;
    currentData = null;
    if (detailController) {
      detailController.abort();
      detailController = null;
    }
    AdminCommon.clear(rootEl);
  }

  function init() {
    rootEl = document.getElementById("detailRoot");
    artworkId = parseId();
    AdminCommon.initShell({
      navKey: "artworks",
      pageTitle: "作品审核详情",
      breadcrumb: [
        { label: "管理后台", href: "/admin/" },
        { label: "作品审核", href: "/admin/artworks.html" },
        { label: "审核详情" }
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
