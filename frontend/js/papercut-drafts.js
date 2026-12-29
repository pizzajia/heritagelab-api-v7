/* ============================================================
   私有剪纸成品列表（S18 / S18-R）
   - 只读取 GET /api/papercut/drafts；归属完全由服务端会话决定
   - 退出登录、切换账号、会话未知（unknown）时立即清空列表并隐藏面板
   - 往返缓存（bfcache）：pagehide(persisted) 先清空；pageshow(persisted)
     重新确认会话，即使仍是同一账号也重新获取列表（同账号跨标签删除后可更新）
   - 任何迟到的旧响应都通过 generation 序号和当前账号双重校验后丢弃
   ============================================================ */
(() => {
  const panel = document.getElementById("private-papercuts");
  if (!panel) return;
  const list = document.getElementById("private-papercuts-list");
  const status = document.getElementById("private-papercuts-status");
  let owner = null;          // 当前已确认的登录用户 ID（字符串）或 null
  let generation = 0;        // 请求序号：每次清理或刷新都会递增，旧响应自动失效
  let seenRevision = null;   // 已处理过的会话复核修订号（auth.js 的 authRevision）
  let restorePending = false; // 是否正在从往返缓存恢复

  function currentOwner() {
    const state = window.HeritageAuth && HeritageAuth.getState ? HeritageAuth.getState() : null;
    return state && state.status === "authed" && state.user ? String(state.user.user_id) : null;
  }

  // 清空列表 DOM；先去掉图片地址，避免私有图片残留在页面或缓存快照里
  function clearList() {
    for (const img of list.querySelectorAll("img")) img.removeAttribute("src");
    list.replaceChildren();
  }

  // 让所有已发出的旧请求失效，并立即清理旧私人数据
  function discard(message) {
    generation++;
    clearList();
    status.textContent = message || "";
    panel.hidden = true;
  }

  async function refresh() {
    const token = ++generation;
    clearList();
    if (!owner || currentOwner() !== owner) {
      status.textContent = "";
      panel.hidden = true;
      return;
    }
    panel.hidden = false;
    status.textContent = "正在加载私有剪纸作品…";
    try {
      // E-03：走统一请求层，复用超时/凭证/错误码映射
      const result = await window.Http.request("/papercut/drafts", { base: "/api" });
      const response = { status: result.status };
      const payload = { code: result.code, message: result.message, data: result.data };
      // 退出、换号或已经发起新刷新后，迟到的旧响应一律丢弃
      if (token !== generation) return;
      if (currentOwner() !== owner) {
        discard("登录账号已变化，请刷新页面。");
        return;
      }
      if (payload.code !== 0) {
        clearList();
        // 会话已失效：清理旧列表并让 auth.js 重新确认登录状态
        if (response.status === 401 || payload.code === 40101 || payload.code === 40102) {
          discard("");
          if (window.HeritageAuth) HeritageAuth.refresh();
          return;
        }
        status.textContent = payload.message || "暂时无法加载私有剪纸作品，请刷新重试。";
        return;
      }
      const data = payload.data || {};
      if (String(data.owner) !== owner) {
        discard("登录账号已变化，请刷新页面。");
        return;
      }
      const items = Array.isArray(data.items) ? data.items : [];
      status.textContent = items.length ? "仅当前账号可见。" : "暂无私有剪纸作品。";
      for (const item of items) {
        const card = document.createElement("article");
        card.className = "card";
        const img = document.createElement("img");
        img.src = item.url;
        img.alt = "私有剪纸成品";
        img.style.width = "100%";
        const link = document.createElement("a");
        link.className = "btn";
        link.href = item.url;
        link.download = "剪纸成品.png";
        link.textContent = "下载";
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "btn";
        remove.textContent = "删除";
        remove.onclick = async () => {
          // J-05：原生 <dialog> 确认，标题中立、交代不可逆后果、按钮用动宾文案
          const confirmed = window.ConfirmDialog
            ? await window.ConfirmDialog.open({
                title: "删除私有剪纸作品",
                description: "即将删除这件仅当前账号可见的私有剪纸成品。",
                impact: "此操作不可撤销，删除后无法恢复该作品。",
                confirmLabel: "彻底删除",
                cancelLabel: "保留作品"
              })
            : false; // 确认组件不可用时一律不删除，绝不退回阻塞式原生 confirm
          if (!confirmed) return;
          remove.disabled = true;
          if (window.HeritageStates && window.HeritageStates.setBusy) {
            window.HeritageStates.setBusy(remove, true);
          }
          const deleteToken = generation;
          try {
            const deleteResult = await window.Http.request(item.url.replace("/api", ""), {
              base: "/api", method: "DELETE", unknownOnError: false
            });
            const body = { code: deleteResult.code, message: deleteResult.message, data: deleteResult.data };
            // 删除期间退出、换号或列表已刷新：旧响应直接忽略
            if (deleteToken !== generation || currentOwner() !== owner) return;
            if (body.code === 0) {
              await refresh();
            } else {
              remove.disabled = false;
              if (window.HeritageStates && window.HeritageStates.setBusy) {
                window.HeritageStates.setBusy(remove, false);
              }
              if (body.code === 40101 || body.code === 40102) {
                discard("");
                if (window.HeritageAuth) HeritageAuth.refresh();
                return;
              }
              status.textContent = body.message || "删除失败，请刷新页面核对。";
            }
          } catch (error) {
            remove.disabled = false;
            if (window.HeritageStates && window.HeritageStates.setBusy) {
              window.HeritageStates.setBusy(remove, false);
            }
            if (deleteToken === generation) status.textContent = "删除结果未确认，请刷新页面核对。";
          }
        };
        card.append(img, link, remove);
        list.append(card);
      }
    } catch (error) {
      if (token === generation) {
        clearList();
        status.textContent = "暂时无法加载私有剪纸作品，请刷新重试。";
      }
    }
  }

  // 进入往返缓存或恢复前：先清空页面上的旧私人数据，复核完成前不显示任何旧列表
  function clearForRestore() {
    restorePending = true;
    discard("");
  }

  function update(state) {
    const authed = state && state.status === "authed" && state.user;
    const next = authed ? String(state.user.user_id) : null;
    const revision = state && typeof state.authRevision === "number" ? state.authRevision : null;
    if (!next) {
      // 退出登录、切换中的会话未知/加载中：清空旧私人数据
      restorePending = false;
      owner = null;
      seenRevision = revision;
      discard("");
      return;
    }
    if (next !== owner) {
      // 换号：先清空旧列表，再按新账号重新请求
      owner = next;
      seenRevision = revision;
      restorePending = false;
      refresh();
      return;
    }
    // 同账号：普通额度刷新不重复请求；往返缓存恢复或会话复核完成（修订号变化）必须重新获取列表
    if (restorePending || revision !== seenRevision) {
      seenRevision = revision;
      restorePending = false;
      refresh();
    }
  }

  window.addEventListener("pagehide", event => {
    if (event.persisted) clearForRestore();
    else discard("");
  });
  window.addEventListener("pageshow", event => {
    if (!event.persisted) return;
    clearForRestore();
    if (window.HeritageAuth && typeof HeritageAuth.refresh === "function") HeritageAuth.refresh();
  });

  if (window.HeritageAuth) {
    HeritageAuth.onChange(update);
    update(HeritageAuth.getState());
  }
  // B-01 / B-03：登录态四态由 AppStore 统一暴露，unknown/loading 立即清私人数据
  if (window.AppStore) {
    AppStore.subscribe(function (current) {
      if (current.status === "unknown" || current.status === "loading") discard("");
    });
  }
})();
