/* ============================================================
   上传作品页交互（S12.1）
   - 选择 / 拖拽图片 → 本地预览 → 用户点击“确认上传”后才请求后端
   - 上传成功显示后端返回的真实图片（私有临时文件，不公开）
   - 切换账号或退出登录时立即清空上一个账号的预览、文件信息与结果
   - 所有异步请求返回后都检查账号是否已变化，避免旧结果显示在新账号页面
   ============================================================ */
(function () {
  "use strict";

  var MAX_BYTES = 5 * 1024 * 1024;
  var ALLOWED_MIME = { "image/jpeg": "JPG", "image/png": "PNG", "image/webp": "WebP" };
  var EXT_FORMAT = { jpg: "JPG", jpeg: "JPG", png: "PNG", webp: "WebP" };

  var state = {
    userKey: null,       // 当前登录用户标识（user_id）；变化即清空页面
    seq: 0,              // 账号变化/清空时 +1，用于丢弃旧请求的结果
    previewSeq: 0,       // 预览图加载序号，避免旧图片 onload 覆盖新选择
    file: null,
    previewUrl: "",
    uploaded: null,      // 后端返回的上传信息
    published: null,     // 发布成功后的作品信息
    publishing: false,   // 是否正在发布作品
    publishLocked: false, // 40902：图片已发布/已被作品引用，禁止继续提交与移除
    busy: false,
    booted: false,
  };

  function $(selector) {
    return document.querySelector(selector);
  }

  function isAuthed() {
    var auth = window.HeritageAuth;
    return !!(auth && auth.getState && auth.getState().status === "authed");
  }

  function currentUserKey() {
    var auth = window.HeritageAuth;
    var s = auth && auth.getState ? auth.getState() : null;
    if (!s || s.status !== "authed" || !s.user) return null;
    return String(s.user.user_id);
  }

  /* ---------- 展示辅助 ---------- */

  function setState(name) {
    var app = $("[data-upload-app]");
    if (app) app.setAttribute("data-upload-state", name);
  }

  function showStatus(text, kind) {
    var box = $("[data-status]");
    if (!box) return;
    box.className = "upload-status" + (kind ? " is-" + kind : "");
    box.textContent = text || "";
    box.hidden = !text;
  }

  function formatSize(bytes) {
    var n = Number(bytes) || 0;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / (1024 * 1024)).toFixed(2) + " MB";
  }

  function formatExpires(text) {
    var raw = String(text || "");
    var m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})/.exec(raw);
    if (!m) return raw || "—";
    return m[2] + "月" + m[3] + "日 " + m[4] + ":" + m[5];
  }

  function ttlHours(uploaded) {
    if (!uploaded) return 24;
    var created = Date.parse(String(uploaded.created_at || "").replace(" ", "T") + "+08:00");
    var expires = Date.parse(String(uploaded.expires_at || "").replace(" ", "T") + "+08:00");
    if (isNaN(created) || isNaN(expires)) return 24;
    var hours = Math.round((expires - created) / 3600000);
    return hours > 0 ? hours : 24;
  }

  function revokePreview() {
    if (state.previewUrl) {
      try { URL.revokeObjectURL(state.previewUrl); } catch (err) { /* ignore */ }
      state.previewUrl = "";
    }
  }

  /* ---------- 界面重置 ---------- */

  function hideResult() {
    var card = $("[data-result]");
    if (card) card.hidden = true;
    var img = $("[data-result-img]");
    if (img) img.removeAttribute("src");
  }

  function resetPreviewImage(img) {
    if (!img) return;
    // 清除上一张损坏图片留下的隐藏态、错误类和汉字兜底占位，确保下一次选择可正常预览
    img.hidden = false;
    img.loading = "eager";
    img.classList.remove("hs-image-loading", "hs-image-loaded", "hs-image-error");
    img.removeAttribute("data-hs-image-state");
    var frame = img.parentNode;
    if (frame) {
      var fallbacks = frame.querySelectorAll(".hs-image-fallback");
      for (var i = 0; i < fallbacks.length; i++) fallbacks[i].remove();
    }
  }

  function clearSelection() {
    state.previewSeq += 1;
    revokePreview();
    state.file = null;
    var input = $("[data-file-input]");
    if (input) input.value = "";
    var preview = $("[data-preview]");
    if (preview) preview.hidden = true;
    var img = $("[data-preview-img]");
    if (img) {
      resetPreviewImage(img);
      img.removeAttribute("src");
    }
    // 同时清空文件名/大小/尺寸/格式，避免切换账号或退出后残留上一个账号的文件信息
    var metaNodes = document.querySelectorAll(
      "[data-meta-name], [data-meta-size], [data-meta-dims], [data-meta-format]");
    for (var i = 0; i < metaNodes.length; i++) {
      metaNodes[i].textContent = "";
    }
    var empty = $("[data-preview-empty]");
    if (empty) empty.hidden = false;
  }

  function setResultLockedView(locked) {
    var title = $("[data-result-title]");
    if (title) title.textContent = locked ? "图片已发布或已被作品引用" : "上传成功 · 私人临时文件";
    var note = $("[data-result-note]");
    if (note) note.hidden = !!locked;
    var lockedNote = $("[data-result-locked-note]");
    if (lockedNote) lockedNote.hidden = !locked;
  }

  function clearPublishForm() {
    state.publishLocked = false;
    setResultLockedView(false);
    var form = $("[data-publish-form]");
    if (form) form.hidden = true;
    var title = $("[data-publish-title]");
    if (title) {
      title.value = "";
      title.disabled = false;
    }
    var desc = $("[data-publish-desc]");
    if (desc) {
      desc.value = "";
      desc.disabled = false;
    }
    var err = $("[data-publish-error]");
    if (err) {
      err.textContent = "";
      err.hidden = true;
    }
    var recovery = $("[data-publish-recovery]");
    if (recovery) recovery.hidden = true;
    updatePublishCounts();
  }

  function hidePublished() {
    var card = $("[data-published]");
    if (card) card.hidden = true;
    var img = $("[data-published-img]");
    if (img) img.removeAttribute("src");
    var title = $("[data-published-title]");
    if (title) title.textContent = "—";
    var id = $("[data-published-id]");
    if (id) id.textContent = "—";
    var source = $("[data-published-source]");
    if (source) source.textContent = "普通上传";
    var view = $("[data-published-view]");
    if (view) view.href = "artwork-detail.html";
  }

  function updatePublishCounts() {
    var title = $("[data-publish-title]");
    var desc = $("[data-publish-desc]");
    var titleCount = $("[data-publish-title-count]");
    var descCount = $("[data-publish-desc-count]");
    if (titleCount) titleCount.textContent = String(title ? title.value.length : 0) + "/50";
    if (descCount) descCount.textContent = String(desc ? desc.value.length : 0) + "/300";
  }

  function showPublishError(message) {
    var box = $("[data-publish-error]");
    if (!box) return;
    box.textContent = message || "";
    box.hidden = !message;
  }

  function clearAll() {
    state.seq += 1;
    state.busy = false;
    state.publishing = false;
    state.publishLocked = false;
    state.uploaded = null;
    state.published = null;
    clearSelection();
    hideResult();
    clearPublishForm();
    hidePublished();
    showStatus("", "");
    setState("idle");
    syncButtons();
  }

  function syncButtons() {
    var locked = state.busy || state.publishing;
    var confirmBtn = $("[data-confirm]");
    if (confirmBtn) {
      confirmBtn.disabled = locked || !state.file || !!state.uploaded || !!state.published;
      confirmBtn.textContent = state.uploaded ? "已上传"
        : (confirmBtn.getAttribute("data-retry") === "1" ? "重新上传" : "确认上传");
    }
    var chooseAgain = $("[data-choose-again]");
    if (chooseAgain) chooseAgain.disabled = locked || !!state.uploaded || !!state.published;
    var removeBtn = $("[data-remove]");
    if (removeBtn) {
      removeBtn.disabled = locked;
      removeBtn.hidden = !!state.uploaded || !!state.published;
    }
    var removeUploaded = $("[data-remove-uploaded]");
    if (removeUploaded) {
      // 已发布成功或后端确认已发布/被引用（40902）后，不再提供临时图片移除操作
      removeUploaded.disabled = locked || !!state.published || state.publishLocked;
      removeUploaded.hidden = !!state.published || state.publishLocked;
    }
    var publishBtn = $("[data-publish-submit]");
    if (publishBtn) {
      publishBtn.disabled = locked || !state.uploaded || !!state.published || state.publishLocked;
      publishBtn.textContent = state.publishing ? "发布中…" : "确认发布";
    }
    var title = $("[data-publish-title]");
    if (title) title.disabled = state.publishing || state.publishLocked;
    var desc = $("[data-publish-desc]");
    if (desc) desc.disabled = state.publishing || state.publishLocked;
    var recovery = $("[data-publish-recovery]");
    if (recovery) recovery.hidden = !state.publishLocked;
    var another = $("[data-upload-another]");
    if (another) another.disabled = state.publishing;
    var zone = $("[data-dropzone]");
    if (zone) zone.classList.toggle("is-disabled", locked || !!state.uploaded || !!state.published);
  }

  /* ---------- 选择与本地预览 ---------- */

  function formatOfFile(file) {
    var name = String(file.name || "");
    var ext = name.indexOf(".") >= 0 ? name.split(".").pop().toLowerCase() : "";
    var byExt = EXT_FORMAT[ext] || "";
    var byMime = ALLOWED_MIME[file.type] || "";
    if (!byExt || !byMime || byExt !== byMime) return null;
    return byMime;
  }

  function pickFile(file) {
    if (!file) return;
    if (state.busy || state.publishing) return;
    if (state.publishLocked) {
      showStatus("这张图片已发布或已被作品引用，请点击“继续上传新作品”后再选择新图片。", "info");
      return;
    }
    if (state.published) {
      showStatus("请点击“继续上传新作品”后再选择新图片。", "info");
      return;
    }
    if (state.uploaded) {
      showStatus("请先移除当前已上传的图片，再选择新图片。", "info");
      return;
    }
    clearSelection();
    hideResult();
    clearPublishForm();
    hidePublished();

    var format = formatOfFile(file);
    if (!format) {
      setState("error");
      showStatus("仅支持 JPG、PNG、WebP 格式的图片，请重新选择。", "error");
      return;
    }
    if (file.size === 0) {
      setState("error");
      showStatus("图片文件为空，请重新选择。", "error");
      return;
    }
    if (file.size > MAX_BYTES) {
      setState("error");
      showStatus("图片超过 5MB 大小限制，请压缩后再上传。", "error");
      return;
    }

    state.file = file;
    state.previewUrl = URL.createObjectURL(file);
    var seq = ++state.previewSeq;

    var empty = $("[data-preview-empty]");
    if (empty) empty.hidden = true;
    var preview = $("[data-preview]");
    if (preview) preview.hidden = false;
    var nameNode = $("[data-meta-name]");
    if (nameNode) nameNode.textContent = file.name || "未命名图片";
    var sizeNode = $("[data-meta-size]");
    if (sizeNode) sizeNode.textContent = formatSize(file.size);
    var formatNode = $("[data-meta-format]");
    if (formatNode) formatNode.textContent = format;
    var dimsNode = $("[data-meta-dims]");
    if (dimsNode) dimsNode.textContent = "读取中…";

    var img = $("[data-preview-img]");
    resetPreviewImage(img);
    // C-04：预览图解码期间显示统一骨架占位
    var frame = img.parentNode;
    if (frame && window.HeritageStates) {
      window.HeritageStates.showLoading(frame, { layout: "detail", count: 1, message: "正在读取图片预览…" });
      frame.appendChild(img);
    }
    img.onload = function () {
      if (seq !== state.previewSeq) return;
      if (frame && window.HeritageStates) window.HeritageStates.hideLoading(frame);
      if (dimsNode) dimsNode.textContent = img.naturalWidth + " × " + img.naturalHeight + " 像素";
    };
    img.onerror = function () {
      if (seq !== state.previewSeq) return;
      if (frame && window.HeritageStates) window.HeritageStates.hideLoading(frame);
      // 本地文件损坏时清除选择并回到既有「未选择图片」空态，避免破图与骨架同时残留
      clearSelection();
      setState("error");
      showStatus("图片无法预览，可能已损坏或不是有效图片，请重新选择。", "error");
    };
    img.src = state.previewUrl;

    var confirmBtn = $("[data-confirm]");
    if (confirmBtn) confirmBtn.setAttribute("data-retry", "0");
    showStatus("", "");
    setState("selected");
    syncButtons();
  }

  function openPicker() {
    if (state.busy || state.publishing || state.uploaded || state.published || state.publishLocked) {
      if (state.publishLocked) {
        showStatus("这张图片已发布或已被作品引用，请点击“继续上传新作品”后再选择新图片。", "info");
      } else if (state.uploaded) {
        showStatus("请先移除当前已上传的图片，再选择新图片。", "info");
      } else if (state.published) {
        showStatus("请点击“继续上传新作品”后再选择新图片。", "info");
      }
      return;
    }
    var input = $("[data-file-input]");
    if (input) input.click();
  }

  /* ---------- 上传与移除 ---------- */

  function messageForFailure(resp, body) {
    // E-02：通用码文案统一由 apiMessage / Http.MESSAGES 提供，此处仅处理上传域专有码
    var code = body && body.code;
    var generic = apiMessage({ data: body, status: resp && resp.status, code: code }, true);
    if (resp && resp.status === 401 || code === 40101 || code === 40102) {
      return "登录状态已过期，请重新登录后再上传。";
    }
    if (code === 41301) return (body && body.message) || "图片超过 5MB 大小限制，请压缩后再上传。";
    if (code === 41501) return (body && body.message) || "不支持的文件类型，仅支持 JPG、PNG、WebP。";
    if (code === 42901) return "上传过于频繁，请稍后再试。";
    if (code === 50310) return "图片上传服务尚未开放，请稍后重试。";
    if (code === 50311) return "图片保存失败，请稍后重试。";
    if (code === 40001) return (body && body.message) || "上传参数有误，请重新选择图片。";
    if (body && body.message) return body.message;
    return generic || "上传失败，请稍后重试。";
  }

  function upload() {
    if (state.busy || state.publishing || !state.file) return;
    if (!isAuthed()) {
      showStatus("登录状态已过期，请重新登录后再上传。", "error");
      if (window.HeritageAuth) window.HeritageAuth.refresh();
      return;
    }
    var seq = state.seq;
    var file = state.file;
    var form = new FormData();
    form.append("file", file, file.name || "image");

    state.busy = true;
    setState("uploading");
    showStatus("正在上传，请稍候…", "info");
    syncButtons();

    window.Http.raw("/api/upload", { fetch: { method: "POST", body: form, credentials: "include" } })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (body) {
          return { ok: res.ok, status: res.status, body: body || {} };
        });
      })
      .then(function (resp) {
        // 异步返回时检查账号状态：期间切换账号/退出则丢弃结果
        if (seq !== state.seq || currentUserKey() !== state.userKey || !isAuthed()) return;
        state.busy = false;
        var body = resp.body || {};
        if (resp.ok && body.code === 0 && body.data) {
          onUploadSuccess(body.data);
          return;
        }
        var msg = messageForFailure(resp, body);
        var confirmBtn = $("[data-confirm]");
        if (confirmBtn) confirmBtn.setAttribute("data-retry", "1");
        setState("error");
        showStatus(msg, "error");
        syncButtons();
        if (resp.status === 401 || body.code === 40101 || body.code === 40102) {
          if (window.HeritageAuth) window.HeritageAuth.refresh();
        }
      })
      .catch(function () {
        if (seq !== state.seq || currentUserKey() !== state.userKey || !isAuthed()) return;
        state.busy = false;
        var confirmBtn = $("[data-confirm]");
        if (confirmBtn) confirmBtn.setAttribute("data-retry", "1");
        setState("error");
        showStatus("网络异常，上传失败，请检查网络后重试。", "error");
        syncButtons();
      });
  }

  function onUploadSuccess(data) {
    state.uploaded = data;
    state.published = null;
    state.publishing = false;
    state.publishLocked = false;
    hidePublished();
    var card = $("[data-result]");
    if (card) card.hidden = false;
    var img = $("[data-result-img]");
    if (img) {
      img.onerror = function () {
        // F-03：统一语义占位 + 重试入口
        if (window.HeritageStates) {
          window.HeritageStates.imageFallback(img, {
            mark: "图", label: "临时图片暂时不可用",
            onRetry: function () { window.HeritageStates.retryImage(img, data.image_url); }
          });
        }
        showStatus("临时图片无法加载，可能已过期或被移除，请重新上传。", "error");
      };
      img.src = data.image_url;
    }
    var hours = $("[data-ttl-hours]");
    if (hours) hours.textContent = String(ttlHours(data));
    var expires = $("[data-result-expires]");
    if (expires) expires.textContent = formatExpires(data.expires_at);
    // 上传成功只展示发布表单，必须由用户主动填写并点击“确认发布”
    clearPublishForm();
    var form = $("[data-publish-form]");
    if (form) form.hidden = false;
    setState("success");
    showStatus("图片上传成功，已保存为私人临时文件（尚未公开发布）。", "success");
    syncButtons();
  }

  function publishFailureMessage(resp, body) {
    var code = body && body.code;
    if (resp && resp.status === 401 || code === 40101 || code === 40102) {
      return "登录状态已过期，请重新登录后再发布。";
    }
    if (code === 40902) {
      var base = (body && body.message) || "该作品已发布或已被作品引用，请勿重复提交";
      if (!/[。！!]$/.test(base)) base += "。";
      return base + "请点击“继续上传新作品”开始新的创作。";
    }
    if (code === 40401) return (body && body.message) || "图片不存在或不可发布，请重新上传。";
    if (code === 40001 || code === 40002) return (body && body.message) || "作品信息填写有误，请检查后重试。";
    if (code === 50310) return "图片上传服务尚未开放，请稍后重试。";
    if (code === 50311) return "作品发布失败，请稍后重试。";
    if (code === 42901) return "操作过于频繁，请稍后再试。";
    if (body && body.message) return body.message;
    return "发布失败，请稍后重试。";
  }

  function finishPublishFailure(statusText, message, locked) {
    state.publishing = false;
    // 清除“正在发布作品”提示，替换为与当前状态一致的结果提示，避免同时出现冲突状态
    if (locked) state.publishLocked = true;
    setResultLockedView(!!locked);
    setState("success");
    showStatus(statusText, locked ? "info" : "error");
    showPublishError(message);
    syncButtons();
  }

  function publishArtwork() {
    if (state.busy || state.publishing || !state.uploaded || state.published || state.publishLocked) return;
    if (!isAuthed()) {
      showPublishError("登录状态已过期，请重新登录后再发布。");
      if (window.HeritageAuth) window.HeritageAuth.refresh();
      return;
    }
    var titleInput = $("[data-publish-title]");
    var descInput = $("[data-publish-desc]");
    var title = titleInput ? String(titleInput.value || "").trim() : "";
    var description = descInput ? String(descInput.value || "").trim() : "";
    if (!title) {
      showPublishError("请填写作品标题。");
      if (titleInput) titleInput.focus();
      return;
    }
    if (title.length > 50) {
      showPublishError("作品标题不能超过 50 个字符。");
      if (titleInput) titleInput.focus();
      return;
    }
    if (description.length > 300) {
      showPublishError("作品简介不能超过 300 个字符。");
      if (descInput) descInput.focus();
      return;
    }
    showPublishError("");
    var seq = state.seq;
    var userKey = state.userKey;
    var fileId = state.uploaded.file_id;
    state.publishing = true;
    setState("publishing");
    showStatus("正在发布作品，请稍候…", "info");
    syncButtons();

    postArtwork({ title: title, description: description, file_id: fileId })
      .then(function (resp) {
        if (seq !== state.seq || currentUserKey() !== userKey || !isAuthed()) return;
        var body = resp.data;
        if (body.code === 0) {
          onPublishSuccess(body.data);
          return;
        }
        if (body.code === 40902) {
          // 40902：后端已确认该图片已发布或被作品引用，禁止继续提交和移除临时图片
          finishPublishFailure(
            "该图片已发布或被作品引用，不能继续重复发布或移除。",
            publishFailureMessage(resp, body),
            true);
        } else {
          finishPublishFailure(
            "作品发布未完成，请查看下方提示后重试。",
            publishFailureMessage(resp, body),
            false);
        }
        if (resp.status === 401 || body.code === 40101 || body.code === 40102) {
          if (window.HeritageAuth) window.HeritageAuth.refresh();
        }
      })
      .catch(function () {
        if (seq !== state.seq || currentUserKey() !== userKey || !isAuthed()) return;
        // 网络中断时无法确认服务端是否已提交：不自动重试、不重复创建作品，
        // 仅结束发布中状态并允许用户手动重试；若服务端已成功，重试会收到 40902。
        finishPublishFailure(
          "网络异常，暂未确认作品是否发布成功；请检查网络后手动重试。",
          "网络异常，暂未确认作品是否发布成功，请检查网络后手动重试；系统不会重复创建作品。",
          false);
      });
  }

  function onPublishSuccess(data) {
    state.published = data;
    state.uploaded = null;
    state.publishing = false;
    state.publishLocked = false;
    state.busy = false;
    hideResult();
    clearPublishForm();
    clearSelection();
    var card = $("[data-published]");
    if (card) card.hidden = false;
    var title = $("[data-published-title]");
    if (title) title.textContent = data.title || "—";
    var id = $("[data-published-id]");
    if (id) id.textContent = String(data.id);
    var source = $("[data-published-source]");
    if (source) source.textContent = data.is_ai_generated ? "AI 生成" : "普通上传";
    var view = $("[data-published-view]");
    if (view) view.href = "artwork-detail.html?id=" + encodeURIComponent(String(data.id));
    var img = $("[data-published-img]");
    if (img) {
      img.onerror = function () {
        // F-03：统一语义占位 + 重试入口
        if (window.HeritageStates) {
          window.HeritageStates.imageFallback(img, {
            mark: "遗", label: "作品展示图片暂时不可用",
            onRetry: function () { window.HeritageStates.retryImage(img, data.image_url); }
          });
        }
        showStatus("作品展示图片暂时无法加载，请稍后刷新页面。", "error");
      };
      img.src = data.image_url;
    }
    setState("published");
    showStatus("作品发布成功，已公开展示。", "success");
    syncButtons();
  }

  function uploadAnother() {
    if (state.publishing) return;
    state.published = null;
    state.publishLocked = false;
    state.uploaded = null;
    state.busy = false;
    hidePublished();
    clearPublishForm();
    clearSelection();
    hideResult();
    setState("idle");
    showStatus("", "");
    syncButtons();
  }

  function removeUploaded() {
    if (state.busy || state.publishing || !state.uploaded || state.published || state.publishLocked) return;
    if (!isAuthed()) {
      showStatus("登录状态已过期，请重新登录。", "error");
      if (window.HeritageAuth) window.HeritageAuth.refresh();
      return;
    }
    var seq = state.seq;
    var fileId = state.uploaded.file_id;
    state.busy = true;
    syncButtons();
    showStatus("正在移除图片…", "info");

    window.Http.raw("/api/uploads/" + encodeURIComponent(String(fileId)), {
      fetch: { method: "DELETE", credentials: "include" }
    })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (body) {
          return { ok: res.ok, status: res.status, body: body || {} };
        });
      })
      .then(function (resp) {
        if (seq !== state.seq || currentUserKey() !== state.userKey || !isAuthed()) return;
        state.busy = false;
        var body = resp.body || {};
        if ((resp.ok && body.code === 0) || body.code === 40401) {
          state.uploaded = null;
          hideResult();
          clearPublishForm();
          hidePublished();
          clearSelection();
          setState("idle");
          showStatus("已移除这张未发布的图片。", "success");
          syncButtons();
          return;
        }
        var msg = messageForFailure(resp, body);
        if (body.code === 40301) msg = (body.message) || "该图片已发布为作品，不能移除。";
        setState("error");
        showStatus(msg, "error");
        syncButtons();
        if (resp.status === 401 || body.code === 40101 || body.code === 40102) {
          if (window.HeritageAuth) window.HeritageAuth.refresh();
        }
      })
      .catch(function () {
        if (seq !== state.seq || currentUserKey() !== state.userKey || !isAuthed()) return;
        state.busy = false;
        setState("error");
        showStatus("网络异常，移除失败，请稍后重试。", "error");
        syncButtons();
      });
  }

  /* ---------- 登录状态变化 ---------- */

  function handleAuth(authState) {
    var key = currentUserKey();
    var authed = !!(authState && authState.status === "authed" && key);
    if (key !== state.userKey) {
      // 切换账号 / 退出登录 / 登录状态失效：立即清空上一个账号的全部内容
      clearAll();
      state.userKey = key;
    }
    var app = $("[data-upload-app]");
    if (app) app.hidden = !authed;
    if (!authed) {
      // 未登录时也不保留任何预览、上传结果与发布信息
      if (state.file || state.uploaded || state.previewUrl || state.published
          || state.publishing || state.publishLocked) {
        clearAll();
      }
      syncButtons();
    }
  }

  /* ---------- 事件绑定 ---------- */

  function bindOnce() {
    if (state.booted) return;
    state.booted = true;

    var input = $("[data-file-input]");
    if (input) {
      input.addEventListener("change", function () {
        var file = input.files && input.files[0];
        if (file) pickFile(file);
      });
    }

    var zone = $("[data-dropzone]");
    if (zone) {
      zone.addEventListener("click", function (event) {
        if (event.target === input) return;
        openPicker();
      });
      zone.addEventListener("keydown", function (event) {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          openPicker();
        }
      });
      ["dragenter", "dragover"].forEach(function (name) {
        zone.addEventListener(name, function (event) {
          event.preventDefault();
          event.stopPropagation();
          if (state.busy || state.uploaded) return;
          zone.classList.add("is-dragover");
        });
      });
      zone.addEventListener("dragleave", function (event) {
        event.preventDefault();
        if (event.relatedTarget && zone.contains(event.relatedTarget)) return;
        zone.classList.remove("is-dragover");
      });
      zone.addEventListener("drop", function (event) {
        event.preventDefault();
        event.stopPropagation();
        zone.classList.remove("is-dragover");
        var files = event.dataTransfer && event.dataTransfer.files;
        if (files && files.length) pickFile(files[0]);
      });
    }

    // 阻止浏览器在页面其他区域直接打开拖入的文件
    ["dragover", "drop"].forEach(function (name) {
      window.addEventListener(name, function (event) {
        if (!event.target || !event.target.closest || !event.target.closest("[data-dropzone]")) {
          event.preventDefault();
        }
      });
    });

    var confirmBtn = $("[data-confirm]");
    if (confirmBtn) confirmBtn.addEventListener("click", upload);
    var chooseAgain = $("[data-choose-again]");
    if (chooseAgain) chooseAgain.addEventListener("click", openPicker);
    var removeBtn = $("[data-remove]");
    if (removeBtn) {
      removeBtn.addEventListener("click", function () {
        if (state.busy) return;
        clearSelection();
        setState("idle");
        showStatus("", "");
        syncButtons();
      });
    }
    var removeUploadedBtn = $("[data-remove-uploaded]");
    if (removeUploadedBtn) removeUploadedBtn.addEventListener("click", removeUploaded);

    var publishBtn = $("[data-publish-submit]");
    if (publishBtn) publishBtn.addEventListener("click", publishArtwork);
    var publishTitle = $("[data-publish-title]");
    if (publishTitle) publishTitle.addEventListener("input", updatePublishCounts);
    var publishDesc = $("[data-publish-desc]");
    if (publishDesc) publishDesc.addEventListener("input", updatePublishCounts);
    var anotherBtn = $("[data-upload-another]");
    if (anotherBtn) anotherBtn.addEventListener("click", uploadAnother);
    var resetBtn = $("[data-publish-reset]");
    if (resetBtn) resetBtn.addEventListener("click", uploadAnother);

    window.addEventListener("beforeunload", revokePreview);

    var auth = window.HeritageAuth;
    if (auth && auth.onChange) auth.onChange(handleAuth);
    handleAuth(auth && auth.getState ? auth.getState() : null);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindOnce);
  } else {
    bindOnce();
  }
})();
