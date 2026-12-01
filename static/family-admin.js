const copyButton = document.querySelector("#copy-invite-code");
if (copyButton) {
  const codeField = document.querySelector("#device-invite-code");
  const status = document.querySelector("#invite-copy-status");
  copyButton.hidden = false;
  copyButton.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(codeField.value);
      status.textContent = "配对码已复制，可以发给家人。";
    } catch {
      codeField.focus();
      codeField.select();
      codeField.setSelectionRange(0, codeField.value.length);
      status.textContent = "已选中配对码，请长按或使用复制快捷键完成复制。";
    }
  });
}

const updateAccount = document.querySelector("#admin-update-account");
if (updateAccount) {
  const username = updateAccount.querySelector("[name=username]");
  const password = updateAccount.querySelector("[name=password]");
  function validateAccountChange() {
    const empty = !username.value.trim() && !password.value;
    username.setCustomValidity(empty ? "请填写新登录名或新密码，至少修改一项。" : "");
  }
  updateAccount.addEventListener("input", validateAccountChange);
  updateAccount.addEventListener("submit", event => {
    validateAccountChange();
    if (!updateAccount.reportValidity()) event.preventDefault();
  });
}
