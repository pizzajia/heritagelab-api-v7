/* ============================================================
   S11 · AI 非遗创作工坊
   - 复用 apiRequest 与 HeritageAuth（登录态 / 额度）
   - 13 个非遗项目来自 /api/heritage，不在前端写死文化资料
   - 提示词由本地规则组合，不调用 DeepSeek
   - 退出或切换账号时立即清空私人图片与未完成请求
   ============================================================ */
(function () {
  "use strict";

  var PROMPT_LIMIT = 500;
  var FINAL_LIMIT = 700;
  var MAX_ERROR = 300;

  var EXAMPLES = [
    "为苏绣设计一张春日主题的文化海报，画面有猫、海棠与窗棂，色调清雅。",
    "把青花瓷的缠枝莲纹做成一套现代书签，保留蓝白配色，构图简洁。",
    "以皮影戏人物为灵感，设计一款帆布包图案，红黑对比、线条利落。",
    "用竹编的编织肌理做手机壳背板，颜色克制，突出手工质感。",
  ];

  var state = {
    options: null,
    projects: {},
    category: "illustration",
    style: "traditional",
    aspect: "1:1",
    edited: false,
    busy: false,
    seq: 0,
    result: null,
    retro: null,
    publishing: false,   // 是否正在发布作品（S12.2）
    published: false,    // 当前结果是否已发布成功
    publishLocked: false, // 40902：当前结果已发布/已被引用，禁止继续重复提交
    resultTitle: "",
    lastUser: null,
    bound: false,
    linked: false,       // 是否已处理 URL 中的 heritage_id
    projectsPromise: null, // 项目列表共享加载 Promise（防止重复请求/提前判断）
  };

  function $(selector) {
    return document.querySelector(selector);
  }

  function node(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = String(text);
    return el;
  }

  function isOk(resp) {
    return !!resp && resp.status === 200 && resp.data && resp.data.code === 0;
  }

  function payload(resp) {
    return resp && resp.data && resp.data.data !== undefined ? resp.data.data : null;
  }

  // E-02：以 js/http.js 的 MESSAGES 为唯一基础，仅保留本业务域的语义覆盖项
  var CODE_MESSAGES = Object.assign({}, window.Http.MESSAGES, {
    40001: "提交内容不符合要求，请检查后重试。",
    40002: "创作描述或提示词过长，请精简后重试。",
    40003: "创作描述或生成结果未通过内容审核，本次未消耗额度。",
    40101: "请先登录后再使用 AI 图片创作。",
    40102: "登录状态已过期，请重新登录。",
    40302: "AI 图片创作服务尚未开放，请稍后再试（本次未消耗额度）。",
    40401: "所选非遗项目不存在，请重新选择。",
    42901: "请求过于频繁，请稍后再试。",
    42902: "今日图片创作额度已用完。",
    50001: "服务器处理失败，请稍后再试。",
    50002: "图片已生成，但本地保存失败；本次额度已计入，请稍后重试或联系维护者。",
    50201: "图片生成失败，请稍后重试。",
    50402: "暂未收到生成结果，本次已占用额度，请勿重复提交。",
  });

  // A-05：统一走 HeritageStates.inlineError
  function showError(selector, message) {
    window.HeritageStates.inlineError($(selector), message, { maxLength: MAX_ERROR });
  }

  function setProjectStatus(mode, message, canRetry) {
    var box = $("[data-project-status]");
    if (!box) return;
    // C-04：真实状态到达，复位项目选择器骨架
    window.HeritageStates.hideLoading(box);
    box.textContent = message || "";
    box.setAttribute("data-state", mode || "loading");
    if (canRetry) {
      var retry = node("button", "link-btn", "重新加载项目");
      retry.type = "button";
      retry.addEventListener("click", function () {
        retry.disabled = true;
        state.projectsPromise = null;
        loadProjects().then(function () {
          applyRequestedHeritage();
          renderProjectRef(selectedProject());
          renderExamples(selectedProject());
          compose();
        });
      });
      box.appendChild(document.createTextNode(" "));
      box.appendChild(retry);
    }
  }

  function setBusy(flag) {
    state.busy = flag;
    var button = $("[data-generate]");
    if (button) {
      button.disabled = flag;
      button.textContent = flag ? "创作中…" : "开始创作";
      if (window.HeritageStates) window.HeritageStates.setBusy(button, flag);
      else if (flag) button.setAttribute("aria-busy", "true");
      else button.removeAttribute("aria-busy");
    }
    syncPublishButtons();
  }

  /* ---------- 选项与项目 ---------- */

  function renderChips(host, items, current, onPick) {
    if (!host) return;
    host.innerHTML = "";
    items.forEach(function (item) {
      var button = node("button", "chip-option", item.label);
      button.type = "button";
      button.setAttribute("data-value", item.value);
      button.setAttribute("aria-pressed", item.value === current ? "true" : "false");
      if (item.value === current) button.classList.add("is-active");
      button.addEventListener("click", function () {
        onPick(item.value);
      });
      host.appendChild(button);
    });
  }

  function markChips(host, value) {
    if (!host) return;
    host.querySelectorAll(".chip-option").forEach(function (button) {
      var active = button.getAttribute("data-value") === value;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }

  function loadOptions() {
    return apiRequest("/image/options").then(function (resp) {
      if (!isOk(resp)) return;
      state.options = payload(resp) || {};
      if (state.options.prompt_limit) PROMPT_LIMIT = state.options.prompt_limit;
      renderChips($("[data-category-group]"), state.options.categories || [],
        state.category, function (value) {
          state.category = value;
          markChips($("[data-category-group]"), value);
          compose();
        });
      renderChips($("[data-style-group]"), state.options.styles || [],
        state.style, function (value) {
          state.style = value;
          markChips($("[data-style-group]"), value);
          compose();
        });
      renderChips($("[data-aspect-group]"), state.options.aspects || [],
        state.aspect, function (value) {
          state.aspect = value;
          markChips($("[data-aspect-group]"), value);
          compose();
        });
      if (state.options.configured === false && !window.HeritageAuth?.getState().quota?.image?.personal) {
        showError("[data-image-error]",
          "AI 图片创作服务尚未开放，请稍后再试；当前不会消耗额度。");
      }
    }).catch(function () {
      // 选项加载失败时仍可输入，提交会由后端统一校验
    });
  }

  function loadProjects() {
    // 共享同一个加载中的 Promise：认证状态回调与 boot 同时调用时，
    // 都必须等项目列表真正填好后再处理 heritage_id，避免“提前判定项目不存在”。
    if (state.projectsPromise) return state.projectsPromise;
    // C-04：项目选择器加载期统一 table 骨架
    window.HeritageStates.showLoading($("[data-project-status]"), {
      layout: "table", count: 3, message: "正在加载非遗项目…"
    });
    // S15：不再固定读取 13 项；按后端分页上限循环读取全部正式非遗项目，
    // 确保投稿审核发布后的第 14、15 项及超过单页上限的项目也能被选择。
    state.projectsPromise = (async function () {
      try {
        var page = 1;
        var pageSize = 100;
        var totalPages = 1;
        var select = $("[data-project-select]");
        do {
          var resp = await apiRequest("/heritage?page=" + page + "&page_size=" + pageSize);
          if (!isOk(resp)) {
            state.projectsPromise = null;
            setProjectStatus("error", "非遗项目暂时无法加载，仍可使用“自由创作”继续。", true);
            return;
          }
          var data = payload(resp) || {};
          if (page === 1) {
            var total = Number(data.total) || 0;
            totalPages = Math.max(1, Math.ceil(total / pageSize));
          }
          if (select) {
            (data.items || []).forEach(function (item) {
              if (!item || !item.id || state.projects[item.id]) return;
              state.projects[item.id] = item;
              var option = document.createElement("option");
              option.value = String(item.id);
              option.textContent = item.name || ("项目 " + item.id);
              select.appendChild(option);
            });
          }
          page += 1;
        } while (page <= totalPages && page <= 100);
        var projectCount = Object.keys(state.projects).length;
        if (projectCount > 0) {
          setProjectStatus("success", "已加载 " + projectCount + " 项非遗项目，可按需选择。");
        } else {
          setProjectStatus("empty", "暂无可选非遗项目，可使用“自由创作”继续。");
        }
      } catch (err) {
        state.projectsPromise = null;
        setProjectStatus("error", "网络异常，非遗项目暂时无法加载；仍可使用“自由创作”继续。", true);
      }
    })();
    return state.projectsPromise;
  }

  function selectedProject() {
    var select = $("[data-project-select]");
    if (!select || !select.value || select.value === "0") return null;
    return state.projects[parseInt(select.value, 10)] || null;
  }

  function renderProjectRef(project) {
    var box = $("[data-project-ref]");
    if (!box) return;
    if (!project) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    $("[data-ref-name]").textContent = project.name || "";
    var meta = [];
    if (project.category) meta.push(project.category);
    if (project.level) meta.push(project.level);
    if (project.region) meta.push(project.region);
    $("[data-ref-meta]").textContent = meta.join(" · ");
    $("[data-ref-desc]").textContent = project.description || "";

    var patternWrap = $("[data-ref-pattern-wrap]");
    var pattern = (project.pattern || "").trim();
    patternWrap.hidden = !pattern;
    $("[data-ref-pattern]").textContent = pattern;

    var colorWrap = $("[data-ref-color-wrap]");
    var color = (project.color || "").trim();
    colorWrap.hidden = !color;
    $("[data-ref-color]").textContent = color;
  }

  function onProjectChange() {
    var project = selectedProject();
    renderProjectRef(project);
    renderExamples(project);
    if (!project) {
      compose();
      return;
    }
    // 列表接口不含纹样/色彩，选中后按 id 读取详情
    apiRequest("/heritage/" + encodeURIComponent(project.id)).then(function (resp) {
      if (!isOk(resp)) return;
      var data = payload(resp);
      if (!data) return;
      state.projects[data.id] = data;
      if (selectedProject() && selectedProject().id === data.id) {
        renderProjectRef(data);
        renderExamples(data);
        compose();
      }
    }).catch(function () {});
    compose();
  }

  /* ---------- 从非遗详情进入：自动选中项目（S11.1） ---------- */

  function requestedHeritageId() {
    var raw = new URLSearchParams(location.search).get("heritage_id");
    if (!raw || !/^[1-9]\d{0,9}$/.test(raw)) return null;
    var id = Number(raw);
    return Number.isSafeInteger(id) ? id : null;
  }

  function applyRequestedHeritage() {
    if (state.linked) return;
    var id = requestedHeritageId();
    if (!id) {
      state.linked = true;
      return;
    }
    var select = $("[data-project-select]");
    // 项目列表尚未加载完成：先不标记已处理，等列表就绪后再选中
    if (!select || Object.keys(state.projects).length === 0) return;
    state.linked = true;
    // 项目不存在或已调整：安全忽略，保留自由创作，避免脚本注入
    if (!state.projects[id]) return;
    select.value = String(id);
    var params = new URLSearchParams(location.search);
    var motif = params.get("shop_motif");
    var item = params.get("shop_item");
    var categories = {"茶杯": "free", "书签": "bookmark", "帆布包": "tote", "礼盒": "packaging"};
    var prompt = $("[data-prompt]");
    if (["莲花", "锦鲤", "蝴蝶", "祥云"].includes(motif) &&
        Object.prototype.hasOwnProperty.call(categories, item) && prompt && !prompt.value) {
      prompt.value = "以" + state.projects[id].name + "为灵感，用" + motif + "纹样设计一款" + item + "，展示完整产品效果。";
      state.category = categories[item];
      markChips($("[data-category-group]"), state.category);
      updateCounts();
    }
    onProjectChange();   // 只加载资料与建议，不自动提交、不扣额度
  }

  /* 创作描述建议：跟随当前项目动态生成，点击只填入描述 */
  function renderExamples(project) {
    var host = $("[data-examples]");
    if (!host) return;
    host.innerHTML = "";
    var suggestions = [];
    if (project && project.name) {
      suggestions = [
        "为" + project.name + "设计一张文化海报，保留传统纹样与色彩特点，构图现代简洁。",
        "把" + project.name + "的经典元素做成一套书签，适合日常使用，色调清雅。",
        "以" + project.name + "为灵感的帆布包图案，突出手工质感与留白。",
      ];
    }
    suggestions = suggestions.concat(EXAMPLES.slice(0, 2));
    var prompt = $("[data-prompt]");
    suggestions.forEach(function (text) {
      var button = node("button", "example-chip", text);
      button.type = "button";
      button.addEventListener("click", function () {
        if (!prompt) return;
        prompt.value = text;
        state.edited = false;
        updateCounts();
        compose();
        prompt.focus();
      });
      host.appendChild(button);
    });
  }

  /* ---------- 提示词 ---------- */

  function labelOf(list, value, fallback) {
    var items = list || [];
    for (var i = 0; i < items.length; i++) {
      if (items[i].value === value) return items[i].label;
    }
    return fallback;
  }

  function aspectLabel() {
    return labelOf(state.options && state.options.aspects, state.aspect, "方形");
  }

  function compose() {
    var input = $("[data-prompt]");
    var preview = $("[data-final-prompt]");
    if (!input || !preview) return;
    if (state.edited) return;

    var text = input.value.trim();
    var optimize = $("[data-optimize]") ? $("[data-optimize]").checked : true;
    var lines = [];
    if (text) lines.push("创作主题：" + text);

    var project = selectedProject();
    if (project) {
      var title = "非遗参考项目：" + (project.name || "");
      if (project.category) title += "（" + project.category + "）";
      lines.push(title);
      if ((project.pattern || "").trim()) {
        lines.push("传统纹样参考：" + project.pattern.trim().slice(0, 120));
      }
      if ((project.color || "").trim()) {
        lines.push("传统色彩参考：" + project.color.trim().slice(0, 120));
      }
    }

    if (optimize) {
      lines.push("创作类型：" + labelOf(state.options && state.options.categories,
        state.category, "自由创作"));
      lines.push("视觉风格：" + labelOf(state.options && state.options.styles,
        state.style, "传统国风"));
      lines.push("画面要求：构图完整、层次清晰、留白得当，适合现代设计使用；"
        + "传统元素作为设计参考，不追求文物复刻。");
    }
    if (text) lines.push("画面比例：" + state.aspect + "（" + aspectLabel() + "）");
    preview.value = lines.join("\n").slice(0, FINAL_LIMIT);
    updateCounts();
  }

  function updateCounts() {
    var prompt = $("[data-prompt]");
    var final = $("[data-final-prompt]");
    var pc = $("[data-prompt-count]");
    var fc = $("[data-final-count]");
    if (prompt && pc) pc.textContent = prompt.value.length + "/" + PROMPT_LIMIT;
    if (final && fc) fc.textContent = final.value.length + "/" + FINAL_LIMIT;
  }

  /* ---------- 预览状态 ---------- */

  function setStage(mode) {
    var sub = $("[data-preview-sub]");
    var stage = $(".preview-stage");
    if (stage) stage.setAttribute("data-hs-stage", mode);
    // 空态与错误态的说明已由预览区内的状态面板呈现，副标题不再重复
    if (sub) {
      if (mode === "empty") sub.textContent = "";
      if (mode === "loading") sub.textContent = "正在生成，请稍候。";
      if (mode === "error") sub.textContent = "已保留本次创作内容。";
    }
    var empty = $("[data-preview-empty]");
    var loading = $("[data-preview-loading]");
    var result = $("[data-preview-result]");
    if (empty) empty.hidden = mode !== "empty";
    if (loading) {
      loading.hidden = mode !== "loading";
      // C-04：生成结果区使用全站统一 shimmer 骨架，不再只有文字
      if (mode === "loading") {
        window.HeritageStates.showLoading(loading, { layout: "detail", count: 1, message: "正在生成图片…" });
      } else {
        window.HeritageStates.hideLoading(loading);
        if (mode === "empty") loading.replaceChildren();
      }
    }
    if (result) result.hidden = mode !== "result";
    var actions = $("[data-result-actions]");
    if (actions) actions.hidden = mode !== "result";
    if (mode === "empty" || mode === "error") {
      // 没有可回退的历史结果时清空图片地址，避免失败态残留损坏的预览图
      var img = $("[data-result-img]");
      if (img) {
        img.onerror = null;
        img.removeAttribute("src");
      }
    }
  }

  function clearResult(keepForm) {
    state.result = null;
    state.retro = null;
    state.seq += 1;
    state.publishing = false;
    resetPublishUi();
    setBusy(false);
    setStage("empty");
    showError("[data-preview-error]", "");
    var img = $("[data-result-img]");
    if (img) img.removeAttribute("src");
    if (!keepForm) {
      var prompt = $("[data-prompt]");
      var final = $("[data-final-prompt]");
      if (prompt) prompt.value = "";
      if (final) final.value = "";
      state.edited = false;
      updateCounts();
    }
  }

  function renderResult(data) {
    state.result = data;
    resetPublishUi();
    setStage("result");
    var img = $("[data-result-img]");
    if (img) {
      img.hidden = false;
      img.onerror = function () {
        // F-03：统一语义占位 + 重试按钮，不再只是隐藏破图
        if (window.HeritageStates) {
          window.HeritageStates.imageFallback(img, {
            mark: "创", label: "图片预览暂时不可用",
            onRetry: function () { window.HeritageStates.retryImage(img, data.image_url + "?t=" + Date.now()); }
          });
        } else {
          img.hidden = true;
        }
        showError("[data-preview-error]",
          "图片已生成，但预览加载失败；可尝试“重新加载”或“下载图片”查看。");
      };
      img.src = data.image_url + "?t=" + Date.now();
    }

    var project = selectedProject();
    var title = (project && project.name ? project.name : "自由创作")
      + " · " + labelOf(state.options && state.options.categories, state.category, "创作");
    state.resultTitle = title;
    $("[data-result-title]").textContent = title;
    $("[data-result-line]").textContent = "风格："
      + labelOf(state.options && state.options.styles, state.style, "传统国风")
      + " · 比例：" + state.aspect + " · 尺寸：" + (data.size || "—")
      + " · 模型：" + (data.model || "—");
    $("[data-result-prompt]").textContent = data.optimized_prompt || data.prompt || "";

    var download = $("[data-download]");
    if (download) download.href = data.image_url + "?download=1";
    var lightboxDownload = $("[data-lightbox-download]");
    if (lightboxDownload) lightboxDownload.href = data.image_url + "?download=1";

    var sub = $("[data-preview-sub]");
    if (sub) sub.textContent = "作品已生成，可查看大图或下载保存。";
    if (window.HeritageStates) {
      window.HeritageStates.toast("作品已生成，可以查看大图、下载或发布。", { type: "success" });
    }
  }

  /* ---------- 发布为作品（S12.2） ---------- */

  function currentUserKey() {
    var auth = window.HeritageAuth;
    var s = auth && auth.getState ? auth.getState() : null;
    if (!s || s.status !== "authed" || !s.user) return null;
    return String(s.user.user_id);
  }

  function isAuthed() {
    var auth = window.HeritageAuth;
    return !!(auth && auth.getState && auth.getState().status === "authed");
  }

  function updatePublishCounts() {
    var title = $("[data-publish-title]");
    var desc = $("[data-publish-desc]");
    var tc = $("[data-publish-title-count]");
    var dc = $("[data-publish-desc-count]");
    if (tc) tc.textContent = String(title ? title.value.length : 0) + "/50";
    if (dc) dc.textContent = String(desc ? desc.value.length : 0) + "/300";
  }

  function showPublishError(message) {
    var box = $("[data-publish-error]");
    if (!box) return;
    box.textContent = (message || "").slice(0, MAX_ERROR);
    box.hidden = !message;
  }

  function syncPublishButtons() {
    var open = $("[data-open-publish]");
    if (open) {
      open.disabled = state.busy || state.publishing || !state.result
        || state.published || state.publishLocked;
      open.textContent = (state.published || state.publishLocked) ? "已发布" : "发布为作品";
    }
    var submit = $("[data-publish-submit]");
    if (submit) {
      submit.disabled = state.publishing || state.published || state.publishLocked;
      submit.textContent = state.publishing ? "发布中…" : "确认发布";
      if (window.HeritageStates) window.HeritageStates.setBusy(submit, state.publishing);
      else if (state.publishing) submit.setAttribute("aria-busy", "true");
      else submit.removeAttribute("aria-busy");
    }
    // 发布中禁止取消；失败或 40902 锁定后仍允许取消/关闭，避免弹窗卡死
    var cancel = $("[data-publish-cancel]");
    if (cancel) cancel.disabled = state.publishing;
    var title = $("[data-publish-title]");
    if (title) title.disabled = state.publishing || state.publishLocked;
    var desc = $("[data-publish-desc]");
    if (desc) desc.disabled = state.publishing || state.publishLocked;
  }

  function closePublishDialog() {
    var dialog = $("[data-publish-dialog]");
    if (dialog && dialog.open) {
      try { dialog.close(); } catch (err) { dialog.removeAttribute("open"); }
    }
  }

  function resetPublishUi() {
    state.publishing = false;
    state.published = false;
    state.publishLocked = false;
    closePublishDialog();
    var preview = $("[data-publish-preview-img]");
    if (preview) preview.removeAttribute("src");
    var title = $("[data-publish-title]");
    if (title) title.value = "";
    var desc = $("[data-publish-desc]");
    if (desc) desc.value = "";
    showPublishError("");
    updatePublishCounts();
    var success = $("[data-publish-success]");
    if (success) success.hidden = true;
    var successImg = $("[data-publish-success-img]");
    if (successImg) successImg.removeAttribute("src");
    var successText = $("[data-publish-success-text]");
    if (successText) successText.textContent = "";
    var successView = $("[data-publish-success-view]");
    if (successView) successView.href = "artwork-detail.html";
    syncPublishButtons();
  }

  function openPublishDialog() {
    if (state.busy || state.publishing || !state.result || state.published || state.publishLocked) return;
    if (!isAuthed()) {
      showError("[data-preview-error]", "登录状态已过期，请重新登录后再发布。");
      if (window.HeritageAuth) HeritageAuth.refresh();
      return;
    }
    var dialog = $("[data-publish-dialog]");
    if (!dialog) return;
    var preview = $("[data-publish-preview-img]");
    if (preview) preview.src = state.result.image_url + "?t=" + Date.now();
    var title = $("[data-publish-title]");
    if (title) title.value = String(state.resultTitle || "AI 非遗创意作品").slice(0, 50);
    var desc = $("[data-publish-desc]");
    if (desc) desc.value = "";
    showPublishError("");
    updatePublishCounts();
    syncPublishButtons();
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    if (title) title.focus();
  }

  function publishFailureMessage(resp, body) {
    var code = body && body.code;
    var status = resp && resp.status;
    if (status === 401 || code === 40101 || code === 40102) {
      return "登录状态已过期，请重新登录后再发布。";
    }
    if (code === 40902) {
      var base = (body && body.message) || "该作品已发布或已被作品引用，请勿重复提交";
      if (!/[。！!]$/.test(base)) base += "。";
      return base + "可关闭弹窗后继续创作新的作品。";
    }
    if (code === 40401) return (body && body.message) || "图片不存在或不可用于发布。";
    if (code === 40001 || code === 40002) return (body && body.message) || "作品信息填写有误，请检查后重试。";
    if (code === 50310) return "图片上传服务尚未开放，请稍后重试。";
    if (code === 50311) return "作品发布失败，请稍后重试。";
    if (code === 42901) return "操作过于频繁，请稍后再试。";
    if (body && body.message) return String(body.message).slice(0, MAX_ERROR);
    return "发布失败，请稍后重试。";
  }

  function publishArtwork(event) {
    if (event) event.preventDefault();
    if (state.publishing || state.busy || state.published || state.publishLocked) return;
    if (!state.result) {
      showPublishError("当前没有可发布的生成图片。");
      return;
    }
    if (!isAuthed()) {
      showPublishError("登录状态已过期，请重新登录后再发布。");
      if (window.HeritageAuth) HeritageAuth.refresh();
      return;
    }
    var titleInput = $("[data-publish-title]");
    var descInput = $("[data-publish-desc]");
    var title = titleInput ? String(titleInput.value || "").trim() : "";
    var description = descInput ? String(descInput.value || "").trim() : "";
    if (!title) {
      showPublishError("请填写作品名称。");
      if (titleInput) titleInput.focus();
      return;
    }
    if (title.length > 50) {
      showPublishError("作品名称不能超过 50 个字符。");
      if (titleInput) titleInput.focus();
      return;
    }
    if (description.length > 300) {
      showPublishError("创作简介不能超过 300 个字符。");
      if (descInput) descInput.focus();
      return;
    }
    var targetImageId = state.result.image_id;
    var userKey = currentUserKey();
    var seq = state.seq;
    showPublishError("");
    state.publishing = true;
    syncPublishButtons();

    postArtwork({
      title: title,
      description: description,
      generated_image_id: targetImageId,
    }).then(function (resp) {
      // 异步结果切换 / 退出 / 换号：丢弃旧响应，不影响当前页面与其它结果
      if (seq !== state.seq || currentUserKey() !== userKey || !isAuthed()
          || !state.result || String(state.result.image_id) !== String(targetImageId)) {
        return;
      }
      state.publishing = false;
      var body = resp && resp.data ? resp.data : {};
      if (resp && resp.status === 200 && body.code === 0 && body.data) {
        onPublished(body.data);
        return;
      }
      if (body.code === 40902) {
        // 40902：当前生成图片已发布或被作品引用，锁定发布入口，禁止继续重复提交
        state.publishLocked = true;
      }
      syncPublishButtons();
      showPublishError(publishFailureMessage(resp, body));
      if (resp && resp.status === 401 || body.code === 40101 || body.code === 40102) {
        if (window.HeritageAuth) HeritageAuth.refresh();
      }
    }).catch(function () {
      if (seq !== state.seq || currentUserKey() !== userKey || !isAuthed()
          || !state.result || String(state.result.image_id) !== String(targetImageId)) {
        return;
      }
      state.publishing = false;
      // 网络中断无法确认服务端是否已提交：不自动重试，仅恢复按钮并提示手动重试
      syncPublishButtons();
      showPublishError("网络异常，暂未确认作品是否发布成功；请检查网络后手动重试，系统不会重复创建作品。");
    });
  }

  function onPublished(data) {
    state.publishing = false;
    state.published = true;
    state.publishLocked = false;
    closePublishDialog();
    showPublishError("");
    var success = $("[data-publish-success]");
    if (success) success.hidden = false;
    var img = $("[data-publish-success-img]");
    if (img && data.image_url) img.src = data.image_url;
    var text = $("[data-publish-success-text]");
    if (text) {
      text.textContent = "作品《" + (data.title || "未命名作品") + "》已发布成功（作品 ID："
        + data.id + "），已公开展示并标注“AI 生成”。";
    }
    var successView = $("[data-publish-success-view]");
    if (successView) successView.href = "artwork-detail.html?id=" + encodeURIComponent(String(data.id));
    syncPublishButtons();
    if (window.HeritageStates) {
      window.HeritageStates.toast("作品已发布成功。", { type: "success" });
    }
  }

  /* ---------- 提交 ---------- */

  function newRequestId() {
    if (window.crypto && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
    return "img-" + Date.now() + "-" + Math.random().toString(16).slice(2, 10);
  }

  function collectBody() {
    var prompt = $("[data-prompt]").value.trim();
    var finalPrompt = $("[data-final-prompt]").value.trim();
    var select = $("[data-project-select]");
    return {
      prompt: prompt,
      heritage_id: select && select.value && select.value !== "0"
        ? parseInt(select.value, 10) : null,
      category: state.category,
      style: state.style,
      aspect: state.aspect,
      optimize: $("[data-optimize]") ? $("[data-optimize]").checked : true,
      final_prompt: finalPrompt,
      request_id: newRequestId(),
    };
  }

  function validate(body) {
    if (!body.prompt) return "请先填写创作描述。";
    if (body.prompt.length > PROMPT_LIMIT) {
      return "创作描述过长，请控制在 " + PROMPT_LIMIT + " 字以内。";
    }
    if (body.final_prompt.length > FINAL_LIMIT) {
      return "最终提示词过长，请控制在 " + FINAL_LIMIT + " 字以内。";
    }
    return "";
  }

  function handleFailure(resp, body) {
    var code = resp && resp.data ? resp.data.code : null;
    var details = resp && resp.data && resp.data.data;
    var reqId = body && body.request_id;
    // 50201 生图服务账号欠费：后端安全提示 + 本次 request_id，不加「重新尝试」按钮
    if (code === 50201 && details && details.reason === "account_overdue") {
      var overdueMsg = "图片生成失败，生图服务账号欠费，请联系站点管理员处理，本次未扣站内额度。";
      if (reqId) overdueMsg += "（请求编号：" + reqId + "）";
      showError("[data-preview-error]", overdueMsg);
      return;
    }
    // 40303/42902 显示后端安全 message；50201 显示后端安全提示 + 本次 request_id（均不加「重新尝试」按钮）
    if (window.Http && Http.aiErrorText) {
      var special = Http.aiErrorText(resp, reqId);
      if (special) {
        showError("[data-preview-error]", special);
        if (code === 40101 || code === 40102 || (resp && resp.status === 401)) {
          if (window.HeritageAuth) HeritageAuth.refresh();
        }
        return;
      }
    }
    var message = CODE_MESSAGES[code];
    if (!message) {
      if (resp && resp.status === 422) message = "提交内容不符合要求，请检查后重试。";
      else if (resp && resp.status >= 500) message = CODE_MESSAGES[50001];
      else message = "请求失败，请稍后再试。";
    }
    showError("[data-preview-error]", message);
    if (code === 40101 || code === 40102 || (resp && resp.status === 401)) {
      if (window.HeritageAuth) HeritageAuth.refresh();
      return;
    }
    // 明确失败且额度已释放时，允许用新编号重试；unknown 不允许自动重提（50201 不重试）
    if (code === 42901 || (resp && resp.status >= 500 && code !== 50402)) {
      var errorBox = $("[data-preview-error]");
      if (errorBox) {
        var retry = node("button", "link-btn", "重新尝试（会生成新的请求编号）");
        retry.type = "button";
        retry.addEventListener("click", function () {
          retry.disabled = true;
          // 明确失败已释放额度，重新尝试必须使用新的请求编号
          body.request_id = newRequestId();
          submit(body);
        });
        errorBox.appendChild(document.createTextNode(" "));
        errorBox.appendChild(retry);
      }
    }
  }

  function restoreAfterFailure() {
    if (state.retro) {
      renderResult(state.retro);
      $("[data-preview-sub]").textContent = "本次生成失败，仍显示上一张作品。";
    } else {
      setStage("error");
    }
  }

  // 可轮询失败：网络中断/超时/取消、网关 502/503/504、上游超时业务码 50402
  function isPollableFailure(resp) {
    if (!resp) return false;
    if (resp.networkError || resp.aborted) return true;
    if (resp.status === 0 && resp.data && resp.data.code === -1) return true;
    if (resp.status === 502 || resp.status === 503 || resp.status === 504) return true;
    var code = resp.data ? resp.data.code : null;
    return code === 50402;
  }

  // 原请求已提交但响应异常时，按 request_id 轮询后端结果，禁止再次 POST 生图
  function pollResult(body, seq) {
    var POLL_INTERVAL = 5000;
    var POLL_MAX_MS = 300000; // 最多持续 300 秒
    var startedAt = Date.now();
    // 保持加载态并禁止重复提交
    setStage("loading");
    setBusy(true);
    showError("[data-preview-error]", "");
    var sub = $("[data-preview-sub]");
    if (sub) sub.textContent = "生图请求已提交，正在查询生成结果，请勿重复生成…";

    function stop(message) {
      if (seq !== state.seq) return;
      setBusy(false);
      setStage("error");
      showError("[data-preview-error]", message);
      if (window.HeritageAuth) HeritageAuth.refresh();
    }

    function tick() {
      if (seq !== state.seq) { setBusy(false); return; }
      if (Date.now() - startedAt >= POLL_MAX_MS) {
        stop("生图结果查询超时，请到「我的作品」核对生成记录，勿重复生成。");
        return;
      }
      apiRequest("/image/result/" + encodeURIComponent(body.request_id), {
        method: "GET",
        timeout: 15000
      }).then(function (resp) {
        if (seq !== state.seq) { setBusy(false); return; }
        // 仅 200 且业务 code=0 时按状态处理；401/403 或明确业务错误停止，不继续轮询
        if (!resp || resp.status !== 200 || !resp.data || resp.data.code !== 0) {
          if (resp && ((resp.data && (resp.data.code === 40101 || resp.data.code === 40102)) || resp.status === 401)) {
            if (window.HeritageAuth) HeritageAuth.refresh();
            stop("登录状态已变化，请到「我的作品」核对生成记录，勿重复生成。");
            return;
          }
          stop("生图结果查询失败，请到「我的作品」核对生成记录，勿重复生成。");
          return;
        }
        var data = resp.data.data || {};
        if (data.status === "success") {
          setBusy(false);
          renderResult(data.result || {});
          if (window.HeritageAuth) HeritageAuth.refresh();
          return;
        }
        if (data.status === "failed") {
          stop("本次生图未成功，请到「我的作品」核对生成记录，勿重复生成。");
          return;
        }
        if (data.status === "unknown") {
          stop("生图结果未知，请到「我的作品」核对生成记录，勿重复生成。");
          return;
        }
        // pending 或其他状态：继续轮询
        setTimeout(tick, POLL_INTERVAL);
      }).catch(function () {
        // 单次查询网络异常：不立即失败，继续轮询直到超时
        if (seq !== state.seq) { setBusy(false); return; }
        setTimeout(tick, POLL_INTERVAL);
      });
    }

    setTimeout(tick, POLL_INTERVAL);
  }

  function submit(body) {
    if (state.busy) return;
    var problem = validate(body);
    if (problem) {
      showError("[data-image-error]", problem);
      return;
    }
    if (state.options && state.options.configured === false && !window.HeritageAuth?.getState().quota?.image?.personal) {
      showError("[data-image-error]",
        "AI 图片创作服务尚未开放，请稍后再试；当前不会消耗额度。");
      return;
    }
    // 全站暂停/预算或今日额度用完：阻止生成，避免误报或空耗
    if (window.HeritageAuth && HeritageAuth.quotaGate) {
      var gate = HeritageAuth.quotaGate("image");
      if (gate.blocked) {
        showError("[data-image-error]", gate.message || "当前无法使用 AI 图片创作，请稍后再试。");
        return;
      }
    }

    showError("[data-image-error]", "");
    showError("[data-preview-error]", "");
    state.retro = state.result;
    setBusy(true);
    setStage("loading");
    if (!state.retro) {
      // 首次生成时清掉旧图片，避免加载期间显示上一次的结果
      var oldImg = $("[data-result-img]");
      if (oldImg) oldImg.removeAttribute("src");
    }

    var seq = ++state.seq;
    apiRequest("/generate-image", {
      method: "POST",
      body: JSON.stringify(body),
      timeout: 75000,
    }).then(function (resp) {
      if (seq !== state.seq) return;
      if (isOk(resp)) {
        setBusy(false);
        renderResult(payload(resp) || {});
        if (window.HeritageAuth) HeritageAuth.refresh();
        return;
      }
      // 网络中断/超时/502/503/504/50402 且带 request_id：改为轮询原请求，禁止再次 POST
      if (isPollableFailure(resp) && body.request_id) {
        pollResult(body, seq);
        return;
      }
      setBusy(false);
      restoreAfterFailure();
      handleFailure(resp, body);
      if (window.HeritageAuth) HeritageAuth.refresh();
    }).catch(function () {
      if (seq !== state.seq) return;
      // 网络异常兜底：带 request_id 时轮询原请求，禁止再次 POST
      if (body.request_id) {
        pollResult(body, seq);
        return;
      }
      setBusy(false);
      restoreAfterFailure();
      showError("[data-preview-error]", "网络异常或请求超时，请检查网络后重试。");
    });
  }

  /* ---------- 额度显示 ---------- */

  function updateQuota() {
    var auth = window.HeritageAuth ? HeritageAuth.getState() : null;
    var image = auth && auth.quota ? auth.quota.image : null;
    var line = $("[data-image-quota]");
    var inline = $("[data-image-quota-inline]");
    if (image && image.personal) {
      if (line) { line.hidden = false; line.textContent = "个人火山方舟密钥 · 由服务商计费"; }
      if (inline) inline.textContent = "个人密钥";
      return;
    }
    if (image && (typeof image.remaining === "number" || typeof image.limit === "number")) {
      var gate = (window.HeritageAuth && HeritageAuth.quotaGate) ? HeritageAuth.quotaGate("image") : null;
      var balance = gate && gate.balance != null ? gate.balance : image.remaining;
      var limitText = typeof image.limit === "number" ? "/" + image.limit : "";
      var svc = image.service_message ? String(image.service_message) : "";
      if (line) {
        line.hidden = false;
        line.textContent = "今日生图剩余 " + balance + limitText + " 次"
          + (typeof image.used === "number" ? "（已用 " + image.used + " 次）" : "")
          + (svc ? " · " + svc : "");
      }
      if (inline) inline.textContent = "今日剩余 " + balance + " 次" + (svc ? " · " + svc : "");
      // 全站暂停或今日额度用完：禁用生成按钮（busy 时由 setBusy 管理）
      var btn = $("[data-generate]");
      if (btn && !state.busy) btn.disabled = !!(gate && gate.blocked);
      return;
    }
    var authStatus = auth ? auth.status : "";
    if (line) {
      if (authStatus === "anonymous") {
        // 未登录时整行隐藏：登录引导卡里已经说明「今日额度可在右上角查看」，
        // 页头再写一遍「登录后可查看生图额度」是重复文案，还会让首屏更空。
        line.hidden = true;
        line.textContent = "";
      } else if (authStatus === "unknown" || (auth && auth.quotaError)) {
        line.hidden = false;
        line.textContent = "额度暂不可用：" + (auth && auth.quotaError ? auth.quotaError : "暂时无法确认登录状态。");
      } else {
        line.hidden = false;
        line.textContent = "生图额度加载中…";
      }
    }
    if (inline) inline.textContent = "本次剩余 — 次";
  }

  /* ---------- 事件绑定 ---------- */

  function bindOnce() {
    if (state.bound) return;
    state.bound = true;

    var form = $("[data-image-form]");
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        submit(collectBody());
      });
    }

    var select = $("[data-project-select]");
    if (select) select.addEventListener("change", onProjectChange);

    var prompt = $("[data-prompt]");
    if (prompt) {
      prompt.addEventListener("input", function () {
        updateCounts();
        if (!$("[data-image-error]").hidden) showError("[data-image-error]", "");
        compose();
      });
    }

    var clear = $("[data-prompt-clear]");
    if (clear) {
      clear.addEventListener("click", function () {
        if (!prompt) return;
        prompt.value = "";
        state.edited = false;
        updateCounts();
        compose();
        prompt.focus();
      });
    }

    var optimize = $("[data-optimize]");
    if (optimize) {
      optimize.addEventListener("change", function () {
        state.edited = false;
        compose();
      });
    }

    var finalPrompt = $("[data-final-prompt]");
    if (finalPrompt) {
      finalPrompt.addEventListener("input", function () {
        state.edited = finalPrompt.value.trim().length > 0;
        updateCounts();
        var hint = $("[data-prompt-hint]");
        if (hint) {
          hint.textContent = state.edited
            ? "已手动编辑提示词；点击“重新生成提示词”可恢复自动组合。"
            : "提示词由项目名称、纹样、色彩、创作类型与风格组合而成，可自行调整。";
        }
      });
    }

    var regenerate = $("[data-regenerate]");
    if (regenerate) {
      regenerate.addEventListener("click", function () {
        state.edited = false;
        compose();
        updateCounts();
        var hint = $("[data-prompt-hint]");
        if (hint) hint.textContent = "提示词由项目名称、纹样、色彩、创作类型与风格组合而成，可自行调整。";
      });
    }

    renderExamples(selectedProject());

    var restart = $("[data-restart]");
    if (restart) {
      restart.addEventListener("click", function () {
        clearResult(true);
        var input = $("[data-prompt]");
        if (input) input.focus();
      });
    }

    var viewLarge = $("[data-view-large]");
    var dialog = $("[data-lightbox]");
    if (viewLarge && dialog) {
      viewLarge.addEventListener("click", function () {
        if (!state.result) return;
        var big = $("[data-lightbox-img]");
        if (big) big.src = state.result.image_url + "?t=" + Date.now();
        if (typeof dialog.showModal === "function") dialog.showModal();
        else dialog.setAttribute("open", "");
      });
      var close = $("[data-lightbox-close]");
      if (close) {
        close.addEventListener("click", function () {
          dialog.close();
        });
      }
      dialog.addEventListener("click", function (event) {
        if (event.target === dialog) dialog.close();
      });
    }

    var openPublish = $("[data-open-publish]");
    if (openPublish) openPublish.addEventListener("click", openPublishDialog);
    var publishForm = $("[data-publish-form]");
    if (publishForm) publishForm.addEventListener("submit", publishArtwork);
    var publishTitle = $("[data-publish-title]");
    if (publishTitle) publishTitle.addEventListener("input", updatePublishCounts);
    var publishDesc = $("[data-publish-desc]");
    if (publishDesc) publishDesc.addEventListener("input", updatePublishCounts);
    var publishCancel = $("[data-publish-cancel]");
    if (publishCancel) {
      publishCancel.addEventListener("click", function () {
        if (state.publishing) return;
        closePublishDialog();
      });
    }
    var publishDialog = $("[data-publish-dialog]");
    if (publishDialog) {
      publishDialog.addEventListener("cancel", function (event) {
        if (state.publishing) event.preventDefault();
      });
      publishDialog.addEventListener("click", function (event) {
        if (event.target === publishDialog && !state.publishing) closePublishDialog();
      });
      publishDialog.addEventListener("close", function () {
        if (!state.publishing) showPublishError("");
      });
    }
    syncPublishButtons();

    if (window.HeritageAuth) {
      HeritageAuth.onChange(function (authState) {
        updateQuota();
        var authed = authState.status === "authed" && authState.user;
        var nowUser = authed ? String(authState.user.user_id || "") : "";
        var switched = state.lastUser !== null && nowUser !== state.lastUser;
        state.lastUser = nowUser;
        if (!authed || switched) {
          clearResult(false);
          var selectBox = $("[data-project-select]");
          if (selectBox) selectBox.value = "0";
          renderProjectRef(null);
        }
        // 登录发生在其它标签页时，本页需要补拉选项与项目
        if (authed && !state.options) {
          loadOptions().then(compose);
        }
        if (authed && Object.keys(state.projects).length === 0) {
          loadProjects().then(function () {
            applyRequestedHeritage();
            renderProjectRef(selectedProject());
            compose();
          });
        }
      });
    }

    updateCounts();
    updateQuota();
  }

  function boot() {
    bindOnce();
    setStage("empty");
    Promise.all([loadOptions(), loadProjects()]).then(function () {
      applyRequestedHeritage();
      renderProjectRef(selectedProject());
      renderExamples(selectedProject());
      compose();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
