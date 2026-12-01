const careFilters = document.querySelector("[data-care-filters]");
const careOutput = document.querySelectorAll("[data-care-output]");
if (careFilters && careOutput.length) {
  const fields = [...careFilters.elements].filter(field => field.name);
  const applied = fields.map(field => field.value);
  const hint = careFilters.querySelector("[data-pending-filters]");
  const refreshOutputState = () => {
    const pending = fields.some((field, index) => field.validity.badInput || field.value !== applied[index]);
    careOutput.forEach(button => { button.disabled = pending; });
    hint.hidden = !pending;
  };
  careFilters.addEventListener("input", refreshOutputState);
  careFilters.addEventListener("change", refreshOutputState);
  window.addEventListener("pageshow", refreshOutputState);
}

const careTable = document.querySelector("[data-care-table]");
if (careTable) {
  careTable.classList.add("is-clickable");
  careTable.addEventListener("click", event => {
    if (event.defaultPrevented || event.target.closest("a") || window.getSelection()?.isCollapsed === false) return;
    const sourceLink = event.target.closest("tr")?.querySelector("[data-care-source]");
    if (sourceLink) sourceLink.click();
  });
}
