"use strict";
const aiSelector = document.querySelector("#ai-provider");
if (aiSelector) {
  aiSelector.addEventListener("change", () => {
    const form = aiSelector.form;
    form.elements.base_url.value = "";
    form.elements.model.value = "";
    form.elements.api_key.value = "";
    form.elements.consent.checked = false;
    const deleteKey = form.elements.delete_key;
    if (deleteKey) deleteKey.checked = false;
  });
}

// The preview stays usable as an open dialog if scripts are disabled.
const diagnosticsDialog = document.getElementById("diagnostics-dialog");
if (diagnosticsDialog && typeof diagnosticsDialog.showModal === "function") {
  diagnosticsDialog.removeAttribute("open");
  diagnosticsDialog.showModal();
  diagnosticsDialog.addEventListener("cancel", event => {
    event.preventDefault();
    window.location.href = "/settings-center";
  });
}
