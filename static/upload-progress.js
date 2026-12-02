const taskPanel = document.querySelector("[data-upload-task]");
if (taskPanel) {
  const state = taskPanel.querySelector("[data-task-state]");
  const retry = taskPanel.querySelector("[data-task-retry]");
  let timer;
  async function refreshTask() {
    try {
      const response = await fetch(taskPanel.dataset.uploadTask, {
        headers: { Accept: "application/json" }, redirect: "error"
      });
      if (!response.ok) throw new Error();
      const task = await response.json();
      if (task.next) {
        window.location.replace(task.next);
        return;
      }
      retry.hidden = task.state !== "failed";
      if (task.state === "failed") {
        state.textContent = task.error || "整理暂未完成，照片已保留，可以重试。";
        return;
      }
      state.textContent = task.phase === "review" ? (task.state === "queued" ? "等待 AI 核对" : "AI 正在核对原件")
        + " · 已完成 " + task.processed + "/" + task.total + " 份"
        : task.state === "queued" ? "已加入处理队列"
        : task.phase === "grouping" ? "正在按原件整理资料分组"
        : "正在识别文字" + (task.total ? " · " + (task.processed || 0) + "/" + task.total : "");
    } catch {
      state.textContent = "暂时无法连接，照片已保存，正在重新连接。";
    }
    timer = window.setTimeout(refreshTask, 2000);
  }
  refreshTask();
  window.addEventListener("pagehide", () => window.clearTimeout(timer));
}
