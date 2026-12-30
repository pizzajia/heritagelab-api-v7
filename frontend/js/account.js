(function () {
  "use strict";
  async function request(route, body) {
    const resp = await apiRequest("/auth/" + route, body ? {method:"POST", body:JSON.stringify(body)} : {});
    if (!resp || !resp.data || resp.data.code !== 0)
      throw new Error(resp?.data?.message || "连接失败，请稍后重试。");
    return resp.data.data;
  }
  function phoneForm(bind, ready, done) {
    const form = document.createElement("form");
    form.className = "hl-phone";
    form.innerHTML = `<label>中国大陆手机号<input type="tel" autocomplete="tel-national" required maxlength="11" pattern="1[3-9][0-9]{9}" placeholder="请输入 11 位手机号"></label>
      <label>短信验证码<span class="hl-row"><input inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required placeholder="6 位验证码"><button type="button">获取验证码</button></span></label>
      <small>${bind ? "绑定后可用手机号登录当前账号。" : "新手机号验证后自动注册。已有账号请先用密码登录，再绑定手机号，以保留原作品。"}</small>
      <p role="status"></p><button class="hl-primary">${bind ? "确认绑定" : "登录 / 注册"}</button>`;
    const [phone, code] = form.querySelectorAll("input");
    const [send, submit] = form.querySelectorAll("button");
    const status = form.querySelector("p");
    if (!ready) {
      send.disabled = submit.disabled = true;
      status.textContent = "短信服务尚未开通，请使用账号密码登录。";
    }
    send.onclick = async () => {
      if (!phone.reportValidity()) return;
      send.disabled = true;
      status.textContent = "发送中…";
      try {
        await request("sms",{phone:phone.value,bind});
        status.textContent = "验证码已发送，5 分钟内有效。";
        code.focus();
        let left = 60;
        send.textContent = left + " 秒";
        const timer = setInterval(() => {
          if (!form.isConnected || --left <= 0) {
            clearInterval(timer);
            send.disabled = false;
            send.textContent = "重新获取";
          } else send.textContent = left + " 秒";
        },1000);
      } catch (e) { status.textContent = e.message; send.disabled = false; }
    };
    form.onsubmit = async event => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      try {
        await request("phone",{phone:phone.value,code:code.value,bind});
        HeritageAuth.broadcast();
        done();
      } catch(e) { status.textContent = e.message; submit.disabled = false; }
    };
    return form;
  }
  function setup(password, done) {
    const tabs = document.createElement("div");
    tabs.className = "hl-tabs";
    tabs.innerHTML = '<button type="button">手机验证码</button><button type="button">账号密码</button>';
    const [mobile, normal] = tabs.children;
    password.before(tabs);
    const sms = phoneForm(false,true,done);
    tabs.after(sms);
    function show(usePhone) {
      password.hidden = usePhone;
      sms.hidden = !usePhone;
      mobile.setAttribute("aria-pressed",String(usePhone));
      normal.setAttribute("aria-pressed",String(!usePhone));
      password.parentElement.querySelector("[data-form-error]").hidden = true;
    }
    mobile.onclick = () => show(true);
    normal.onclick = () => show(false);
    show(false);
    let touched = false;
    tabs.addEventListener("click", () => { touched = true; });
    password.addEventListener("input", () => { touched = true; });
    request("methods").then(data => {
      if (!data.sms) sms.replaceWithUnavailable();
      else if (!touched && !password.contains(document.activeElement) && !tabs.contains(document.activeElement)) show(true);
    }).catch(() => {});
    sms.replaceWithUnavailable = () => {
      sms.querySelectorAll("button").forEach(b => b.disabled = true);
      sms.querySelector("p").textContent = "短信服务尚未开通，请使用账号密码登录。";
    };
  }
  function open() {
    const box = document.createElement("dialog");
    box.className = "hl-account";
    box.innerHTML = `<header><h2>账号与 API Key</h2><button type="button" aria-label="关闭">关闭</button></header>
      <div class="hl-content">正在读取账号…</div>`;
    box.querySelector("button").onclick = () => box.close();
    box.onclose = () => box.remove();
    document.body.append(box);
    box.showModal();
    const content = box.querySelector(".hl-content");
    async function display() {
      try {
        const data = await request("account");
        content.innerHTML = `<h3>手机号</h3><div class="hl-binding"></div><h3>AI 服务</h3>
          <small>默认使用免费体验额度。启用个人密钥后，相应服务由模型服务商计费，调用失败不会切换为免费额度。密钥加密保存，可跨设备使用。</small>`;
        const binding = content.querySelector(".hl-binding");
        if (data.phone) binding.textContent = data.phone + " · 已绑定";
        else {
          const bind = document.createElement("button");
          bind.textContent = "绑定手机号";
          bind.onclick = () => bind.replaceWith(phoneForm(true,data.sms,display));
          binding.append(bind);
        }
        for (const [provider,title] of [["deepseek","DeepSeek · AI 问答"],["ark","火山方舟 · 绘图与剪纸识别"]]) {
          const item = data.keys[provider];
          const section = document.createElement("section");
          section.innerHTML = `<strong>${title}</strong><small></small>
            <input type="password" autocomplete="off" spellcheck="false" maxlength="512" aria-label="${title} 密钥" placeholder="${item ? "粘贴新密钥以更换" : "粘贴 API Key"}">
            <div class="hl-actions"></div><p role="status"></p>`;
          const info = section.querySelector("small");
          info.textContent = item ? (item.enabled ? "个人密钥" : "免费体验") + " · ••••" + item.suffix : "免费体验";
          const input = section.querySelector("input");
          const status = section.querySelector("p");
          const actions = section.querySelector(".hl-actions");
          function add(label,action) {
            const button = document.createElement("button");
            button.textContent = label;
            if (action === "save") button.className = "hl-primary";
            actions.append(button);
            button.onclick = async () => {
              const key = ["test","save"].includes(action) ? input.value.trim() : "";
              if (action === "delete" && !confirm("删除此密钥并改用免费体验？")) return;
              if (action === "save" && item && !confirm("更换已保存的密钥并启用？")) return;
              actions.querySelectorAll("button").forEach(b => b.disabled = true);
              status.textContent = "处理中…";
              try {
                await request("key",{provider,action,key});
                if (action === "test") status.textContent = "模型列表访问成功，具体模型权限以实际调用为准。";
                else {
                  input.value = "";
                  await display();
                  HeritageAuth.broadcast();
                  HeritageAuth.refresh();
                }
              } catch (e) { status.textContent = e.message; }
              finally { actions.querySelectorAll("button").forEach(b => b.disabled = false); }
            };
          }
          add("测试连接","test");
          add(item ? "更换并启用" : "保存并启用","save");
          if (item) {
            add(item.enabled ? "切换免费体验" : "启用个人密钥",item.enabled ? "disable" : "enable");
            add("删除","delete");
          }
          content.append(section);
        }
      } catch(e) { content.textContent = e.message; }
    }
    display();
  }
  window.HLAccount = {open,setup};
})();
