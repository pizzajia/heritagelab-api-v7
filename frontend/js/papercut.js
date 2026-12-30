(() => {
  const get = id => document.getElementById("papercut-" + id);
  const form = get("form"), file = get("file"), status = get("status");
  const preview = get("preview");
  const panel = get("panel"), buttons = document.querySelectorAll("[data-creation-mode]");
  const original = document.querySelector(".image-head");
  const app = document.querySelector("[data-image-app]");
  let result = null, request = null, generation = 0;
  let sourceUrl = null, owner = null;
  let selection = null, dragStart = null;
  const svgUrl = svg => "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);

  function clearResult() {
    generation++;
    if (request) request.abort();
    request = null;
    result = null;
    preview.hidden = true;
    get("design").removeAttribute("src");
    get("warnings").textContent = "";
    get("subject").textContent = "";
    get("reference").hidden = true;
    get("link").removeAttribute("href");
    get("save-status").textContent = "";
    get("save").disabled = false;
    form.querySelector("[type=submit]").disabled = false;
    get("cancel").hidden = true;
    status.textContent = "";
  }

  function setMode(mode) {
    const paper = mode === "papercut";
    panel.hidden = !paper;
    original.hidden = app.hidden = paper;
    for (const button of buttons) {
      const active = button.dataset.creationMode === mode;
      button.classList.toggle("btn-solid", active);
      button.setAttribute("aria-pressed", String(active));
    }
  }
  for (const button of buttons) button.addEventListener("click", () => {
    setMode(button.dataset.creationMode);
    // B-02：统一走 UrlState
    window.UrlState.writeParams({ mode: button.dataset.creationMode === "papercut" ? "papercut" : "" });
    document.dispatchEvent(new Event("creation-mode-changed"));
  });
  get("cancel").onclick = () => {
    clearResult();
    status.textContent = "已取消显示本次结果。已提交的服务器分析可能仍在处理。";
  };
  setMode(window.UrlState.readParams().get("mode") === "papercut" ? "papercut" : "image");

  function clearSource() {
    if (sourceUrl) URL.revokeObjectURL(sourceUrl);
    sourceUrl = null;
    get("source").removeAttribute("src");
    get("source").hidden = true;
    get("crop").hidden = true;
    get("selection").hidden = true;
    selection = dragStart = null;
  }
  file.addEventListener("change", () => {
    clearResult();
    clearSource();
    if (file.files[0]) {
      sourceUrl = URL.createObjectURL(file.files[0]);
      get("source").src = sourceUrl;
      get("source").hidden = false;
      get("crop").hidden = false;
    }
  });
  const cropImage = get("source");
  function cropPoint(event) {
    const rect = cropImage.getBoundingClientRect();
    return [Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width)),
            Math.max(0,Math.min(1,(event.clientY-rect.top)/rect.height))];
  }
  function updateCrop(event) {
    const end = cropPoint(event);
    selection = [Math.min(dragStart[0],end[0]),Math.min(dragStart[1],end[1]),
                 Math.max(dragStart[0],end[0]),Math.max(dragStart[1],end[1])];
    const box = get("selection");
    box.hidden = false;
    Object.assign(box.style, {left:selection[0]*100+"%",top:selection[1]*100+"%",
      width:(selection[2]-selection[0])*100+"%",height:(selection[3]-selection[1])*100+"%"});
  }
  cropImage.addEventListener("pointerdown", event => {
    clearResult();
    dragStart = cropPoint(event);
    cropImage.setPointerCapture(event.pointerId);
  });
  cropImage.addEventListener("pointermove", event => { if (dragStart) updateCrop(event); });
  cropImage.addEventListener("pointerup", event => {
    if (!dragStart) return;
    updateCrop(event);
    dragStart = null;
    if (selection[2]-selection[0]<.05 || selection[3]-selection[1]<.05) {
      selection=null; get("selection").hidden=true;
    }
  });
  cropImage.addEventListener("pointercancel", () => {dragStart=null;selection=null;get("selection").hidden=true;});
  get("reset-crop").onclick = () => {clearResult();selection=null;get("selection").hidden=true;};
  form.querySelectorAll("select,input[type=range],input[type=checkbox]").forEach(control => control.addEventListener("change", clearResult));
  form.querySelectorAll('input[name="style"]').forEach(input => input.addEventListener("change", clearResult));
  window.addEventListener("pageshow", clearResult);
  clearResult();
  get("local-ai").addEventListener("change", () => {
    if (get("local-ai").checked) get("complex").checked = false;
  });
  get("complex").addEventListener("change", () => {
    if (get("complex").checked) get("local-ai").checked = false;
  });

  if (window.HeritageAuth) {
    const updateOwner = state => {
      const next = state.status === "authed" && state.user ? String(state.user.user_id) : null;
      if (next !== owner) {
        clearResult();
        clearSource();
        file.value = "";
        owner = next;
        get("vision").checked = false;
        get("vision-option").hidden = true;
        if (next) window.Http.raw("/api/papercut/options", { fetch: { credentials: "same-origin" } })
          .then(response => response.json()).then(payload => {
            if (owner === next && payload.code === 0)
              get("vision-option").hidden = !payload.data.vision_available;
            if (owner === next && payload.code === 0) {
              get("local-ai-option").hidden = !payload.data.local_ai_available;
              get("local-ai").checked = !!payload.data.local_ai_available;
            }
          }).catch(() => {});
      }
    };
    HeritageAuth.onChange(updateOwner);
    updateOwner(HeritageAuth.getState());
  }
  form.addEventListener("submit", async event => {
    event.preventDefault();
    clearResult();
    if (!owner) { status.textContent = "请先登录后继续操作。"; return; }
    if (!file.files[0]) return;
    if (file.files[0].size > 5 * 1024 * 1024) {
      status.textContent = "参考图片不能超过 5 MB。";
      return;
    }
    const token = generation;
    const body = new FormData(form);
    body.set("file", file.files[0]);
    body.set("expected_owner", owner);
    if (selection) body.set("selection",selection.map(value=>Math.round(value*1000)).join(","));
    if (get("vision").checked && !get("vision-option").hidden) {
      body.set("use_vision", "true");
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      const hex = Array.from(bytes, value => value.toString(16).padStart(2,"0")).join("");
      body.set("request_id", hex);
    }
    request = new AbortController();
    form.querySelector("[type=submit]").disabled = true;
    get("cancel").hidden = false;
    status.textContent = "正在分析图片并计算剪纸结构，请稍候…";
    try {
      // E-03：走统一请求层的非 JSON 通道，复用超时/凭证/取消
      const response = await window.Http.raw("/api/papercut/generate", {
        signal: request.signal,
        fetch: { method: "POST", body: body, credentials: "same-origin" }
      });
      const payload = await response.json();
      if (token !== generation) return;
      if (payload.code !== 0) {
        window.HLAccount?.billing(payload);
        status.textContent = payload.message || "生成失败，请重试。";
        return;
      }
      const art = payload.data.master.art;
      if (art?.key !== body.get("style")) {
        status.textContent = "当前服务未加载所选风格，请更新服务后重试。";
        return;
      }
      result = payload.data;
      if (art) {
        get("style-title").textContent = art.name + " · " + art.composition;
        get("style-note").textContent = art.note + " " + art.validation_scope + "。";
        get("link").href = art.url;
        get("link").textContent = "中国非遗网 · " + art.name + " ↗";
        get("reference-state").textContent = art.status;
        get("reference").hidden = false;
      }
      get("design").src = svgUrl(result.preview);
      const warnings = result.master.warnings || [];
      get("warnings").textContent = warnings.length ? "请先核对以下提示：" + warnings.join("；") : "";
      const subject = result.master.subject;
      get("subject").textContent = result.mode === "vision_assisted"
        ? "AI 识别：" + subject.label + "。主要特征：" + (subject.vision_features || []).join("、")
        : (result.mode === "local_ai" ? "本地 U²-Net AI 主体识别结果"
           : subject.extraction === "grabcut_foreground" ? "本地复杂背景分割结果" : "本地图像处理结果");
      preview.hidden = false;
      status.textContent = "设计已完成，可直接下载或私有保存。";
    } catch (error) {
      if (token === generation) status.textContent = "生成未完成，请检查网络后重试。";
    } finally {
      if (token === generation) {
        request = null;
        form.querySelector("[type=submit]").disabled = false;
        get("cancel").hidden = true;
      }
    }
  });

  function download(url, name) {
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    document.body.append(link);
    link.click();
    link.remove();
  }
  const filename = ext => (result.master.art?.name || "剪纸成品") + "." + ext;
  get("download-svg").onclick = () => result && result.final_svg &&
    download(svgUrl(result.final_svg), filename("svg"));
  get("download").onclick = () => result && download("data:image/png;base64," + result.final_png, filename("png"));
  get("save").onclick = async () => {
    if (!result) return;
    const current = result, token = generation;
    get("save").disabled = true;
    get("save-status").textContent = "正在私有保存成品…";
    try {
      const blob = await window.Http.raw("data:image/png;base64," + current.final_png).then(r => r.blob());
      if (token !== generation) return;
      const body = new FormData();
      body.set("file", blob, "papercut.png");
      body.set("expected_owner", owner);
      const payload = await window.Http.raw("/api/papercut/drafts", {
        fetch: { method: "POST", body: body, credentials: "same-origin" }
      }).then(response => response.json());
      if (token !== generation) return;
      get("save-status").textContent = payload.code === 0
        ? "已私有保存，请前往我的作品查看。" : payload.message;
      if (payload.code !== 0) get("save").disabled = false;
    } catch (error) {
      if (token === generation) {
        get("save-status").textContent = "保存结果未确认，请前往我的作品核对。";
      }
    }
  };
  window.addEventListener("pagehide", () => {
    clearResult();
    clearSource();
    file.value = "";
  });
})();
