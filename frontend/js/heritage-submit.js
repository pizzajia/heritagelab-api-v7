/* S15 用户投稿非遗项目页面：项目表单、来源表单、我的投稿与审核意见、撤回 */
(function () {
  "use strict";

  var statusLabels = {
    pending: "待初审",
    initial_passed: "待复审",
    approved: "审核通过且已发布",
    rejected: "已驳回",
    needs_changes: "需要补充",
    withdrawn: "已撤回",
  };
  var sourceTypeLabels = {
    official_catalog: "官方名录",
    government_document: "政府文件",
    museum: "博物馆",
    research_institution: "研究机构",
    academic_paper: "学术论文",
    other: "普通网页 / 自媒体 / 百科 / 其他",
  };
  var MAX_SOURCES = 5;
  var PAGE_SIZE = 5;
  var state = {
    authed: false,
    page: 1,
    total: 0,
    items: [],
    loading: false,
    submitting: false,
    withdrawId: null,
  };

  function $(selector, root) { return (root || document).querySelector(selector); }
  function $all(selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); }
  function make(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  // A-05：统一走 HeritageStates.inlineError，类名由页面语义决定
  function setNotice(el, text, kind) {
    if (!el) return;
    el.className = "submit-status" + (kind === "error" ? " is-error" : (kind === "success" ? " is-success" : ""));
    window.HeritageStates.inlineError(el, text, {
      type: kind === "success" ? "success" : kind === "error" ? "error" : "loading"
    });
  }
  function todayString() {
    var d = new Date();
    var m = String(d.getMonth() + 1).padStart(2, "0");
    var day = String(d.getDate()).padStart(2, "0");
    return d.getFullYear() + "-" + m + "-" + day;
  }
  function formatTime(value) { return value ? String(value).replace("T", " ").slice(0, 19) : "—"; }
  function safeHttpUrl(raw) {
    if (!raw || typeof raw !== "string") return null;
    try {
      var u = new URL(raw);
      if (u.protocol === "http:" || u.protocol === "https:") return u.href;
    } catch (err) { /* 非法链接不渲染为可点击 */ }
    return null;
  }

  function buildStatusBadge(status) {
    return make("span", "submit-badge " + (status || ""), statusLabels[status] || status || "未知状态");
  }

  function addSource(initial) {
    var list = $("[data-source-list]");
    if (!list) return null;
    var count = $all("[data-source-item]", list).length;
    if (count >= MAX_SOURCES) {
      setNotice($("#sourcesHint"), "每次投稿最多添加 " + MAX_SOURCES + " 条来源。", "error");
      return null;
    }
    var tpl = $("#sourceTemplate");
    var fragment = tpl.content.cloneNode(true);
    var item = $("[data-source-item]", fragment);
    // 日期默认今天（用户可修改）；字段名仅用于本页采集，不依赖表单 name 提交
    $('[data-source-field="accessed_at"]', item).value = todayString();
    if (initial) {
      $('[data-source-field="title"]', item).value = initial.title || "";
      $('[data-source-field="publisher"]', item).value = initial.publisher || "";
      $('[data-source-field="url"]', item).value = initial.url || "";
      $('[data-source-field="source_type"]', item).value = initial.source_type || "";
      $('[data-source-field="accessed_at"]', item).value = initial.accessed_at || todayString();
      $('[data-source-field="notes"]', item).value = initial.notes || "";
    }
    list.appendChild(fragment);
    renumberSources();
    return item;
  }

  function renumberSources() {
    var list = $("[data-source-list]");
    var items = $all("[data-source-item]", list);
    items.forEach(function (item, idx) {
      var title = $("[data-source-title]", item);
      if (title) title.textContent = "来源 " + (idx + 1);
      var remove = $("[data-remove-source]", item);
      if (remove) remove.disabled = items.length <= 1;
    });
    var addBtn = $("#addSourceBtn");
    if (addBtn) addBtn.disabled = items.length >= MAX_SOURCES;
    var hint = $("#sourcesHint");
    if (hint && items.length < MAX_SOURCES) hint.hidden = true;
  }

  function resetForm() {
    var form = $("#submissionForm");
    if (form) form.reset();
    var list = $("[data-source-list]");
    if (list) clear(list);
    addSource();
    setNotice($("#submitFormStatus"), "", "");
  }

  function collectSources() {
    var items = $all("[data-source-item]", $("[data-source-list]"));
    return items.map(function (item) {
      return {
        title: ($('[data-source-field="title"]', item).value || "").trim(),
        publisher: ($('[data-source-field="publisher"]', item).value || "").trim(),
        url: ($('[data-source-field="url"]', item).value || "").trim(),
        source_type: ($('[data-source-field="source_type"]', item).value || "").trim(),
        accessed_at: ($('[data-source-field="accessed_at"]', item).value || "").trim(),
        notes: ($('[data-source-field="notes"]', item).value || "").trim(),
      };
    });
  }

  function collectPayload() {
    var val = function (id) { return ($("#" + id).value || "").trim(); };
    return {
      name: val("subName"),
      category: val("subCategory"),
      region: val("subRegion"),
      level: val("subLevel"),
      description: val("subDescription"),
      history: val("subHistory"),
      craft_process: val("subCraft"),
      pattern: val("subPattern"),
      color: val("subColor"),
      sources: collectSources(),
    };
  }

  function validateClient(payload) {
    if (!payload.name) return "请填写非遗项目名称。";
    if (!payload.category) return "请填写分类。";
    if (!payload.description) return "请填写项目简介。";
    if (!payload.sources.length) return "至少需要提交一条可考证来源。";
    if (payload.level) {
      var authoritative = ["official_catalog", "government_document", "museum", "research_institution", "academic_paper"];
      var hasAuthority = payload.sources.some(function (s) { return authoritative.indexOf(s.source_type) >= 0; });
      if (!hasAuthority) return "填写认定级别时，至少需要一条官方名录、政府文件、博物馆、研究机构或学术论文来源。";
    }
    for (var i = 0; i < payload.sources.length; i++) {
      var s = payload.sources[i];
      if (!s.title || !s.publisher || !s.url || !s.source_type || !s.accessed_at || s.notes.length < 2) {
        return "请完整填写第 " + (i + 1) + " 条来源的资料标题、发布机构、原始 URL、来源类型、访问日期与考证依据。";
      }
      if (!/^https?:\/\//i.test(s.url)) return "第 " + (i + 1) + " 条来源的原始 URL 仅允许 http/https 地址。";
    }
    return "";
  }

  async function submitForm(event) {
    event.preventDefault();
    if (state.submitting) return;
    var payload = collectPayload();
    var problem = validateClient(payload);
    if (problem) { setNotice($("#submitFormStatus"), problem, "error"); return; }
    var btn = $("#submitBtn");
    state.submitting = true;
    if (btn) { btn.disabled = true; btn.textContent = "提交中…"; }
    setNotice($("#submitFormStatus"), "正在提交，请稍候…", "");
    try {
      var resp = await apiRequest("/heritage-submissions", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      var body = resp.data || {};
      if (Number.isInteger(body.code) && body.code === 0) {
        setNotice($("#submitFormStatus"), "投稿已提交，等待初审。审核进度与意见可在下方“我的投稿”查看。", "success");
        resetForm();
        setNotice($("#submitFormStatus"), "投稿已提交，等待初审。审核进度与意见可在下方“我的投稿”查看。", "success");
        state.page = 1;
        await loadMine();
        return;
      }
      if (body.code === 40101 || body.code === 40102 || resp.status === 401) {
        setNotice($("#submitFormStatus"), "登录会话已失效，请重新登录后再提交。", "error");
        if (window.HeritageAuth) window.HeritageAuth.refresh();
        return;
      }
      setNotice($("#submitFormStatus"), body.message || "提交失败，请检查填写内容。", "error");
    } catch (err) {
      // 网络中断时结果可能未知：不自动重试，提示用户刷新我的投稿核对
      setNotice($("#submitFormStatus"), "提交结果暂未确认，请先点击“刷新列表”核对是否已生成投稿，再决定是否重新填写。", "error");
      await loadMine();
    } finally {
      state.submitting = false;
      if (btn) { btn.disabled = false; btn.textContent = "提交投稿"; }
    }
  }

  function appendReviewInfo(container, label, review) {
    if (!review) return;
    var resultText = review.result === "passed" ? "通过" : (review.result === "rejected" ? "驳回" : (review.result === "needs_changes" ? "要求补充" : "—"));
    var p = make("p", "", label + "：" + resultText + "（" + formatTime(review.reviewed_at) + "）");
    container.appendChild(p);
    if (review.notes) container.appendChild(make("p", "", "审核意见：" + review.notes));
  }

  function buildDetail(item, detail) {
    var box = make("div", "submit-mine-detail");
    var data = detail || item;
    box.appendChild(make("p", "", "项目简介：" + (data.description || "—")));
    if (data.region) box.appendChild(make("p", "", "地区：" + data.region));
    if (data.level) box.appendChild(make("p", "", "认定级别：" + data.level));
    if (data.published_heritage_id) {
      var pub = make("p", "", "已发布至非遗图录，项目编号：" + data.published_heritage_id);
      box.appendChild(pub);
      var link = make("a", "", "查看正式项目");
      link.href = "heritage.html?id=" + encodeURIComponent(data.published_heritage_id);
      box.appendChild(link);
    }
    var reviewTitle = make("p", "", "审核意见：");
    box.appendChild(reviewTitle);
    var hasReview = false;
    if (data.initial_review) { hasReview = true; appendReviewInfo(box, "初审", data.initial_review); }
    if (data.second_review) { hasReview = true; appendReviewInfo(box, "复审", data.second_review); }
    if (!hasReview) {
      box.appendChild(make("p", "", data.status === "withdrawn" ? "投稿已撤回。" : "暂无审核意见，请耐心等待管理员审核。"));
    }
    if (data.withdrawn_at) box.appendChild(make("p", "", "撤回时间：" + formatTime(data.withdrawn_at)));
    var srcTitle = make("p", "", "参考来源：");
    box.appendChild(srcTitle);
    var ul = make("ul", "");
    (data.sources || []).forEach(function (s, idx) {
      var li = make("li", "");
      li.appendChild(make("strong", "", "来源 " + (idx + 1) + "：" + (s.title || "")));
      li.appendChild(document.createTextNode("｜" + (s.publisher || "") + "｜" + (sourceTypeLabels[s.source_type] || s.source_type || "") + "｜访问日期 " + (s.accessed_at || "")));
      var safeUrl = safeHttpUrl(s.url);
      if (safeUrl) {
        var a = make("a", "", "查看原始来源");
        a.href = safeUrl;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        li.appendChild(document.createTextNode("｜"));
        li.appendChild(a);
      }
      if (s.notes) li.appendChild(make("div", "", "考证依据：" + s.notes));
      ul.appendChild(li);
    });
    box.appendChild(ul);
    return box;
  }

  async function toggleDetail(item, container, btn) {
    var existing = $(".submit-mine-detail", container);
    if (existing) {
      container.removeChild(existing);
      btn.textContent = "查看详情";
      return;
    }
    btn.disabled = true;
    btn.textContent = "加载中…";
    try {
      var resp = await apiRequest("/heritage-submissions/mine/" + encodeURIComponent(item.id));
      var body = resp.data || {};
      if (Number.isInteger(body.code) && body.code === 0) {
        container.appendChild(buildDetail(item, body.data));
        btn.textContent = "收起详情";
      } else if (body.code === 40101 || body.code === 40102 || resp.status === 401) {
        if (window.HeritageAuth) window.HeritageAuth.refresh();
      } else {
        setNotice($("#mineStatus"), body.message || "加载投稿详情失败。", "error");
        btn.textContent = "查看详情";
      }
    } catch (err) {
      setNotice($("#mineStatus"), "网络异常，未能加载投稿详情，请稍后重试。", "error");
      btn.textContent = "查看详情";
    } finally {
      btn.disabled = false;
    }
  }

  function openWithdrawDialog(id) {
    state.withdrawId = id;
    var dialog = $("#withdrawDialog");
    if (dialog && typeof dialog.showModal === "function") {
      if (!dialog.open) dialog.showModal();
      var cancel = $("#withdrawCancelBtn");
      if (cancel) setTimeout(function () { cancel.focus(); }, 0);
    }
  }

  async function doWithdraw() {
    var id = state.withdrawId;
    var dialog = $("#withdrawDialog");
    if (!id) return;
    var confirmBtn = $("#withdrawConfirmBtn");
    if (confirmBtn) confirmBtn.disabled = true;
    try {
      var resp = await apiRequest("/heritage-submissions/" + encodeURIComponent(id) + "/withdraw", {
        method: "POST",
        body: JSON.stringify({}),
      });
      var body = resp.data || {};
      if (Number.isInteger(body.code) && body.code === 0) {
        if (dialog) dialog.close();
        setNotice($("#mineStatus"), "投稿已撤回。", "success");
        await loadMine();
      } else if (body.code === 40101 || body.code === 40102 || resp.status === 401) {
        if (dialog) dialog.close();
        if (window.HeritageAuth) window.HeritageAuth.refresh();
      } else {
        if (dialog) dialog.close();
        setNotice($("#mineStatus"), body.message || "撤回失败，请刷新后重试。", "error");
      }
    } catch (err) {
      if (dialog) dialog.close();
      setNotice($("#mineStatus"), "撤回结果暂未确认，请刷新列表核对投稿状态。", "error");
      await loadMine();
    } finally {
      state.withdrawId = null;
      if (confirmBtn) confirmBtn.disabled = false;
    }
  }

  function renderMine() {
    var list = $("[data-mine-list]");
    if (!list) return;
    // C-04：真实内容渲染前复位骨架与 aria-busy
    window.HeritageStates.hideLoading(list);
    clear(list);
    if (!state.items.length) {
      // F-06：局部空态统一组件（插画 + 说明 + 行动出口 + 最小高度居中）
      window.HeritageStates.renderInlineEmpty(list, {
        text: "你还没有提交过非遗项目投稿。",
        illustration: "list",
        actionLabel: "去投稿",
        onAction: function () {
          var form = document.getElementById("submissionForm");
          if (form && typeof form.scrollIntoView === "function") form.scrollIntoView({ behavior: "smooth", block: "start" });
          var name = document.getElementById("subName");
          if (name && typeof name.focus === "function") name.focus({ preventScroll: true });
        }
      });
      return;
    }
    state.items.forEach(function (item) {
      var card = make("article", "submit-mine-item");
      card.setAttribute("data-submission-id", String(item.id));
      var top = make("div", "submit-mine-top");
      top.appendChild(make("h3", "submit-mine-title", item.name || ("投稿 #" + item.id)));
      top.appendChild(buildStatusBadge(item.status));
      card.appendChild(top);
      var meta = make("p", "submit-mine-meta", "投稿编号 #" + item.id + " · 提交时间 " + formatTime(item.created_at) + " · 来源 " + ((item.sources || []).length) + " 条");
      card.appendChild(meta);
      var actions = make("div", "submit-mine-actions");
      var detailBtn = make("button", "btn", "查看详情");
      detailBtn.type = "button";
      detailBtn.addEventListener("click", function () { toggleDetail(item, card, detailBtn); });
      actions.appendChild(detailBtn);
      if (item.status === "pending" || item.status === "needs_changes") {
        var withdrawBtn = make("button", "btn btn-ghost", "撤回投稿");
        withdrawBtn.type = "button";
        withdrawBtn.addEventListener("click", function () { openWithdrawDialog(item.id); });
        actions.appendChild(withdrawBtn);
      }
      if (item.status === "rejected" || item.status === "needs_changes") {
        var tip = make("span", "submit-mine-meta", "可修改后重新提交新投稿，原记录与审核意见会保留。");
        actions.appendChild(tip);
      }
      card.appendChild(actions);
      list.appendChild(card);
    });
    var pager = $("[data-mine-pagination]");
    var totalPages = Math.max(1, Math.ceil(state.total / PAGE_SIZE));
    if (pager) pager.hidden = state.total <= 0;
    var info = $("#minePageInfo");
    if (info) info.textContent = "第 " + state.page + " / " + totalPages + " 页（共 " + state.total + " 条）";
    var prev = $("#minePrevBtn");
    var next = $("#mineNextBtn");
    if (prev) prev.disabled = state.loading || state.page <= 1;
    if (next) next.disabled = state.loading || state.page >= totalPages;
  }

  async function loadMine() {
    if (!state.authed) return;
    if (state.loading) {
      // 提交成功时若旧列表请求仍在加载，标记待刷新，避免我的投稿停留在旧数据
      state.pendingReload = true;
      return;
    }
    state.loading = true;
    // C-04：我的投稿列表加载期统一显示 table 骨架
    window.HeritageStates.showLoading($("[data-mine-list]"), {
      layout: "table", count: 3, message: "正在加载我的投稿…"
    });
    var needReload = false;
    try {
      var resp = await apiRequest("/heritage-submissions/mine?page=" + state.page + "&page_size=" + PAGE_SIZE);
      var body = resp.data || {};
      if (Number.isInteger(body.code) && body.code === 0) {
        var data = body.data || {};
        state.items = data.items || [];
        state.total = data.total || 0;
        var totalPages = Math.max(1, Math.ceil(state.total / PAGE_SIZE));
        if (state.page > totalPages) { state.page = totalPages; needReload = true; }
        else setNotice($("#mineStatus"), "", "");
      } else if (body.code === 40101 || body.code === 40102 || resp.status === 401) {
        if (window.HeritageAuth) window.HeritageAuth.refresh();
      } else {
        setNotice($("#mineStatus"), body.message || "加载我的投稿失败，请稍后重试。", "error");
      }
    } catch (err) {
      setNotice($("#mineStatus"), "网络异常，未能加载我的投稿，请稍后重试。", "error");
    } finally {
      state.loading = false;
    }
    if (needReload) return loadMine();
    if (state.pendingReload) {
      state.pendingReload = false;
      return loadMine();
    }
    renderMine();
  }

  function handleAuthState(authState) {
    var authed = !!authState && authState.status === "authed";
    var wasAuthed = state.authed;
    state.authed = authed;
    var app = $("[data-submit-app]");
    if (app) app.hidden = !authed;
    if (!authed) {
      state.items = [];
      state.total = 0;
      state.page = 1;
      if (wasAuthed) { clear($("[data-mine-list]")); }
      return;
    }
    if (!wasAuthed) {
      state.page = 1;
      loadMine();
    }
  }

  function bind() {
    var form = $("#submissionForm");
    if (form) form.addEventListener("submit", submitForm);
    var reset = $("#resetFormBtn");
    if (reset) reset.addEventListener("click", resetForm);
    var add = $("#addSourceBtn");
    if (add) add.addEventListener("click", function () { addSource(); });
    var list = $("[data-source-list]");
    if (list) {
      list.addEventListener("click", function (event) {
        var target = event.target.closest("[data-remove-source]");
        if (!target) return;
        var item = target.closest("[data-source-item]");
        if (item && $all("[data-source-item]", list).length > 1) {
          list.removeChild(item);
          renumberSources();
        }
      });
    }
    var refresh = $("#refreshMineBtn");
    if (refresh) refresh.addEventListener("click", function () { loadMine(); });
    var prev = $("#minePrevBtn");
    if (prev) prev.addEventListener("click", function () { if (state.page > 1) { state.page -= 1; loadMine(); } });
    var next = $("#mineNextBtn");
    if (next) next.addEventListener("click", function () {
      var totalPages = Math.max(1, Math.ceil(state.total / PAGE_SIZE));
      if (state.page < totalPages) { state.page += 1; loadMine(); }
    });
    var cancel = $("#withdrawCancelBtn");
    if (cancel) cancel.addEventListener("click", function () {
      var dialog = $("#withdrawDialog"); if (dialog) dialog.close(); state.withdrawId = null;
    });
    var confirm = $("#withdrawConfirmBtn");
    if (confirm) confirm.addEventListener("click", doWithdraw);
    addSource();
    renumberSources();
  }

  function init() {
    bind();
    if (window.HeritageAuth) {
      window.HeritageAuth.onChange(handleAuthState);
      handleAuthState(window.HeritageAuth.getState());
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
