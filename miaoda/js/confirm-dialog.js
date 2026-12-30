/* ============================================================
   前台高危操作确认弹窗（J-05）
   - 原生 <dialog> + showModal()，自带焦点陷阱与 Esc 语义；
   - 标题中立交代对象、描述写清不可逆后果、按钮用动宾文案；
   - 默认焦点在「取消」，点击遮罩不关闭，避免误触危险操作；
   - 返回 Promise<boolean>，供前台剪纸/我的作品等删除场景复用。
   用法：window.ConfirmDialog.open({ title, description, impact,
         confirmLabel, cancelLabel, danger }).then(function(ok){ ... });
   ============================================================ */
(function () {
  "use strict";

  var ID = "hsConfirmDialog";

  function removeOld() {
    var old = document.getElementById(ID);
    if (old && old.parentNode) old.parentNode.removeChild(old);
  }

  function open(options) {
    var config = options || {};
    removeOld();
    return new Promise(function (resolve) {
      var ui = window.UI;
      if (!ui || typeof document.createElement("dialog") === "undefined") {
        resolve(window.confirm(config.description || config.title || "确认继续？"));
        return;
      }
      var dialog = document.createElement("dialog");
      dialog.id = ID;
      dialog.className = "hs-confirm-dialog";
      dialog.setAttribute("aria-labelledby", "hsConfirmTitle");
      dialog.setAttribute("aria-describedby", "hsConfirmDesc");
      if (config.danger !== false) dialog.classList.add("hs-confirm-dialog--danger");

      var title = ui.el("h2", "hs-confirm-title", config.title || "确认操作");
      title.id = "hsConfirmTitle";
      var desc = ui.el("p", "hs-confirm-desc", config.description || "请确认是否继续。");
      desc.id = "hsConfirmDesc";
      dialog.appendChild(title);
      dialog.appendChild(desc);
      if (config.impact) {
        var impact = ui.el("p", "hs-confirm-impact", config.impact);
        impact.setAttribute("role", "note");
        dialog.appendChild(impact);
      }

      var actions = ui.el("div", "hs-confirm-actions");
      var cancel = ui.el("button", "btn", config.cancelLabel || "取消");
      cancel.type = "button";
      var confirm = ui.el("button", "btn btn-solid", config.confirmLabel || "彻底删除");
      confirm.type = "button";
      actions.appendChild(cancel);
      actions.appendChild(confirm);
      dialog.appendChild(actions);
      document.body.appendChild(dialog);

      var settled = false;
      function finish(result) {
        if (settled) return;
        settled = true;
        if (dialog.open) {
          try { dialog.close(); } catch (err) { /* 忽略 */ }
        }
        removeOld();
        resolve(result);
      }
      cancel.addEventListener("click", function () { finish(false); });
      confirm.addEventListener("click", function () { finish(true); });
      // J-06 精神：点击遮罩、Esc 均视为「取消」，不误触危险操作
      dialog.addEventListener("cancel", function (event) { event.preventDefault(); finish(false); });
      dialog.addEventListener("click", function (event) { if (event.target === dialog) finish(false); });

      if (typeof dialog.showModal === "function") dialog.showModal();
      else dialog.setAttribute("open", "");
      // 默认焦点放在安全选项，避免回车直接触发删除
      cancel.focus();
    });
  }

  window.ConfirmDialog = { open: open };
})();
