document.querySelectorAll("form[data-auto-submit]").forEach(form => {
  if (typeof form.requestSubmit !== "function") return;
  form.addEventListener("change", () => form.requestSubmit());
  form.querySelector("[data-filter-submit]").hidden = true;
});

document.querySelectorAll("[data-print]").forEach(button => {
  button.hidden = false;
  button.addEventListener("click", () => window.print());
});

document.querySelectorAll(".member-picker").forEach(picker => {
  const form = picker.closest("form");
  const summary = form.querySelector("[data-member-summary]");
  if (!summary) return;

  const options = [...picker.querySelectorAll("[name=member]")];
  const patient = form.querySelector("[data-patient-name]");
  const matchButton = form.querySelector("[data-match-member]");
  const patientName = patient?.dataset.patientName.trim().normalize("NFKC");
  const match = options.find(option => option.dataset.name.trim().normalize("NFKC") === patientName);

  function showMember() {
    const selected = options.find(option => option.checked);
    summary.hidden = !selected;
    summary.querySelector("[data-current-member]").textContent = selected?.dataset.name ?? "";
    if (matchButton) matchButton.hidden = !match || match === selected;
  }

  if (match) {
    matchButton.textContent = "选为 " + match.dataset.name;
    matchButton.addEventListener("click", () => {
      match.checked = true;
      match.focus();
      match.dispatchEvent(new Event("change", { bubbles: true }));
    });
  }

  picker.addEventListener("change", showMember);
  showMember();
});

function warnBeforeLeaving(event) {
  event.preventDefault();
  event.returnValue = true;
}

const uploadForm = document.querySelector("#upload-form");
if (uploadForm) {
  const camera = document.querySelector("#camera-input");
  const album = document.querySelector("#album-input");
  const list = document.querySelector("#file-list");
  const submit = document.querySelector("#submit-photos");
  const feedback = document.querySelector("#upload-feedback");
  const progress = document.querySelector("#upload-progress");
  const progressTitle = document.querySelector("#progress-title");
  const progressStatus = document.querySelector("#progress-status");
  const photoCorners = document.querySelector("#photo-corners");
  const csrf = uploadForm.querySelector("[name=csrf]").value;
  const batchUrl = uploadForm.dataset.batchUrl;
  const photos = [];
  const cornersByPhoto = new WeakMap();
  let pending = false;
  let currentJob = null;

  function showUploadFeedback(message) {
    feedback.textContent = message;
    feedback.hidden = false;
    feedback.scrollIntoView({ block: "nearest" });
  }

  function abandonJob() {
    if (!currentJob) return;
    const abandoned = currentJob;
    currentJob = null;
    const body = new FormData();
    body.set("csrf", csrf);
    fetch(batchUrl + "/" + abandoned.id + "/cancel", {
      method: "POST", headers: { Accept: "application/json" }, body, keepalive: true,
    }).catch(() => {});
    submit.textContent = "上传并识别";
  }

  function showSelection() {
    let transfer;
    if (typeof DataTransfer === "function") transfer = new DataTransfer();
    list.replaceChildren();
    photos.forEach((photo, index) => {
      transfer?.items.add(photo);
      const chip = document.createElement("div");
      chip.className = "file-chip";
      const label = document.createElement("span");
      label.textContent = (index + 1) + ". " + photo.name;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.setAttribute("aria-label", "移除 " + photo.name);
      remove.textContent = "×";
      remove.addEventListener("click", () => {
        abandonJob();
        photos.splice(index, 1);
        feedback.hidden = true;
        showSelection();
      });
      chip.append(label, remove);
      list.append(chip);
    });
    if (transfer) album.files = transfer.files;
    if (photoCorners) {
      const corners = photos.map(photo => cornersByPhoto.get(photo) ?? null);
      photoCorners.value = corners.some(Boolean) ? JSON.stringify(corners) : "";
    }
  }

  function addPhotos(incoming, corners) {
    if (pending) return;
    if (incoming.some(photo => photo.size === 0 || photo.size > 16 * 1024 * 1024)) {
      showUploadFeedback("每张照片需小于 16 MB，且文件不能为空。");
      return;
    }
    abandonJob();
    photos.push(...incoming);
    if (corners && incoming[0]) cornersByPhoto.set(incoming[0], corners);
    feedback.hidden = true;
    showSelection();
  }

  uploadForm.addEventListener("scan-photo", event => {
    const { file, corners } = event.detail;
    addPhotos([file], corners);
  });

  for (const input of [camera, album]) {
    input.addEventListener("change", () => {
      addPhotos([...input.files]);
      camera.value = "";
      showSelection();
    });
  }
  uploadForm.querySelectorAll("[name=member], [name=codex], [name=type]").forEach(input => {
    input.addEventListener("change", abandonJob);
  });

  progress.addEventListener("cancel", event => {
    if (pending) event.preventDefault();
  });

  function finishUpload() {
    pending = false;
    submit.disabled = false;
    window.removeEventListener("beforeunload", warnBeforeLeaving);
    if (typeof progress.close === "function" && progress.open) progress.close();
    else progress.removeAttribute("open");
  }

  function requestUpload(url, body, sent) {
    return new Promise((resolve, reject) => {
      const upload = new XMLHttpRequest();
      upload.open("POST", url);
      upload.setRequestHeader("Accept", "application/json");
      upload.responseType = "json";
      upload.timeout = sent ? 300000 : 90000;
      if (sent) upload.upload.addEventListener("progress", sent);
      upload.addEventListener("load", () => {
        if (upload.status >= 200 && upload.status < 300 && upload.response) {
          resolve(upload.response);
          return;
        }
        const error = new Error(upload.response?.error ??
          (upload.status === 413 ? "照片传输未完成，请点继续上传。" : "上传暂时未完成，请点继续上传。"));
        error.retryable = upload.status >= 500 || upload.status === 0;
        if (upload.responseURL && /\/(?:login|remote-access)$/.test(new URL(upload.responseURL).pathname)) {
          error.message = "请在新页面完成登录或设备配对，再回到此页继续上传。";
        }
        reject(error);
      });
      for (const event of ["error", "timeout", "abort"]) {
        upload.addEventListener(event, () => {
          const error = new Error("连接中断，已选照片仍在。请检查网络后点继续上传。");
          error.retryable = true;
          reject(error);
        });
      }
      upload.send(body);
    });
  }

  async function sendWithRetry(url, body, sent) {
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        return await requestUpload(url, body, sent);
      } catch (error) {
        if (!error.retryable || attempt === 2) throw error;
        progressStatus.textContent = "连接暂时中断，正在继续上传。";
        await new Promise(resolve => setTimeout(resolve, 600 * (attempt + 1)));
      }
    }
  }

  function createJob() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    return {
      id: [...bytes].map(value => value.toString(16).padStart(2, "0")).join(""),
      photos: [...photos],
      member: uploadForm.querySelector("[name=member]:checked").value,
      codex: uploadForm.querySelector("[name=codex]").checked,
      type: uploadForm.querySelector("[name=type]").value,
      received: 0,
    };
  }

  function acceptedCount(result, job) {
    if (!Number.isInteger(result.received) || result.received < 0 || result.received > job.photos.length) {
      throw new Error("未能确认上传位置，已选照片仍在，请点继续上传。");
    }
    return result.received;
  }

  async function uploadPhotos(job) {
    const startBody = new FormData();
    startBody.set("csrf", csrf);
    startBody.set("batch_id", job.id);
    startBody.set("count", job.photos.length);
    startBody.set("member", job.member);
    startBody.set("codex", job.codex ? "1" : "0");
    startBody.set("type", job.type);
    const started = await sendWithRetry(batchUrl, startBody);
    if (started.next) return started.next;
    job.received = acceptedCount(started, job);
    const totalBytes = job.photos.reduce((total, file) => total + file.size, 0);

    while (job.received < job.photos.length) {
      const offset = job.received;
      const chunk = [];
      let chunkBytes = 0;
      for (const photo of job.photos.slice(offset)) {
        if (chunk.length === 4 || (chunk.length && chunkBytes + photo.size > 30 * 1024 * 1024)) break;
        chunk.push(photo);
        chunkBytes += photo.size;
      }
      const body = new FormData();
      body.set("csrf", csrf);
      body.set("offset", offset);
      chunk.forEach(photo => body.append("photos", photo));
      const corners = chunk.map(photo => cornersByPhoto.get(photo) ?? null);
      body.set("photo_corners", corners.some(Boolean) ? JSON.stringify(corners) : "");
      const acceptedBytes = job.photos.slice(0, offset).reduce((total, file) => total + file.size, 0);
      progressTitle.textContent = "正在上传 " + job.photos.length + " 张照片";
      progressStatus.textContent = "已接收 " + offset + " / " + job.photos.length + " 张";
      const uploaded = await sendWithRetry(batchUrl + "/" + job.id + "/photos", body, event => {
        if (event.lengthComputable) {
          const fraction = Math.min(event.loaded / event.total, 1);
          const percent = Math.floor((acceptedBytes + fraction * chunkBytes) * 100 / totalBytes);
          progressStatus.textContent = "已发送 " + percent + "% · 已接收 " + job.received + " / " + job.photos.length + " 张";
        }
      });
      if (uploaded.next) return uploaded.next;
      const received = acceptedCount(uploaded, job);
      if (received < offset + chunk.length) {
        throw new Error("部分照片尚未确认接收，已选照片仍在，请点继续上传。");
      }
      job.received = received;
    }
    progressTitle.textContent = "照片已上传";
    progressStatus.textContent = "已接收 " + job.received + " 张，正在准备核对页。";
    const finishBody = new FormData();
    finishBody.set("csrf", csrf);
    const finished = await sendWithRetry(batchUrl + "/" + job.id + "/finish", finishBody);
    if (!finished.next) throw new Error("核对页暂时未准备好，请点继续上传。");
    return finished.next;
  }

  uploadForm.addEventListener("submit", async event => {
    if (pending) {
      event.preventDefault();
      return;
    }
    if (!photos.length) {
      event.preventDefault();
      showUploadFeedback("请先拍照或从相册选择照片。");
      return;
    }
    if (!batchUrl || !window.crypto?.getRandomValues) return;
    event.preventDefault();
    currentJob ??= createJob();
    pending = true;
    submit.disabled = true;
    feedback.hidden = true;
    progressTitle.textContent = "正在上传 " + photos.length + " 张照片";
    progressStatus.textContent = "已接收 " + currentJob.received + " / " + photos.length + " 张";
    if (typeof progress.showModal === "function") progress.showModal();
    else progress.setAttribute("open", "");
    window.addEventListener("beforeunload", warnBeforeLeaving);
    try {
      const next = await uploadPhotos(currentJob);
      finishUpload();
      window.location.assign(next);
    } catch (error) {
      finishUpload();
      submit.textContent = "继续上传";
      showUploadFeedback(error.message);
    }
  });
}

const reviewForm = document.querySelector("#review-form");
if (reviewForm) {
  const kind = document.querySelector("#doc-kind");
  const receipt = document.querySelector("#receipt-fields");
  const clinical = document.querySelector("#clinical-fields");
  const include = document.querySelector("#include-receipt");
  const aiStatus = document.querySelector("[data-ai-status]");
  let reviewEdited = false;
  const editedFields = new Set();
  const reviewDraftKey = "family-review:" + window.location.pathname;

  function showReceiptFields() {
    receipt.hidden = kind.value !== "receipt";
    receipt.disabled = receipt.hidden;
    clinical.hidden = !receipt.hidden;
    clinical.disabled = clinical.hidden;
  }

  kind.addEventListener("change", () => {
    if (kind.value === "receipt" && receipt.disabled) include.checked = true;
    showReceiptFields();
  });
  showReceiptFields();

  const photoReference = document.querySelector(".photo-reference");
  if (window.matchMedia("(min-width: 761px)").matches) photoReference.open = true;

  window.visualViewport?.addEventListener("resize", () => {
    const keyboardOpen = document.documentElement.clientHeight - window.visualViewport.height > 150;
    document.body.classList.toggle("review-keyboard-open", keyboardOpen);
  });

  function markReviewEdited(event) {
    if (event?.target.name) editedFields.add(event.target.name);
    reviewEdited = true;
    window.addEventListener("beforeunload", warnBeforeLeaving);
  }

  reviewForm.addEventListener("input", markReviewEdited);
  reviewForm.addEventListener("change", markReviewEdited);
  reviewForm.addEventListener("submit", () => {
    try { sessionStorage.removeItem(reviewDraftKey); } catch {}
    window.removeEventListener("beforeunload", warnBeforeLeaving);
  });

  try {
    const saved = JSON.parse(sessionStorage.getItem(reviewDraftKey) || "null");
    sessionStorage.removeItem(reviewDraftKey);
    if (saved && Date.now() - saved.at < 120000) {
      for (const [name, values] of Object.entries(saved.fields)) {
        for (const field of reviewForm.querySelectorAll("[name]")) {
          if (field.name !== name || ["csrf", "version"].includes(name)) continue;
          if (field.type === "checkbox" || field.type === "radio") field.checked = values.includes(field.value);
          else field.value = values[0] || "";
          editedFields.add(name);
        }
      }
      showReceiptFields();
      markReviewEdited();
    }
  } catch {}

  document.querySelectorAll('form[action$="/remove-duplicate"]').forEach(form => {
    form.addEventListener("submit", () => {
      if (!reviewEdited || document.querySelectorAll(".photo-pages > figure").length <= 1) return;
      const values = new FormData(reviewForm);
      const fields = {};
      for (const name of editedFields) fields[name] = values.getAll(name);
      try {
        sessionStorage.setItem(reviewDraftKey, JSON.stringify({ at: Date.now(), fields }));
        window.removeEventListener("beforeunload", warnBeforeLeaving);
      } catch {}
    });
  });

  if (aiStatus) {
    const retryForm = document.querySelector("[data-ai-retry]");
    let timer;
    let suggestionButton;
    function offerSuggestions(draft) {
      if (suggestionButton) suggestionButton.remove();
      suggestionButton = document.createElement("button");
      suggestionButton.type = "button";
      suggestionButton.className = "button secondary";
      suggestionButton.textContent = "填入尚未填写的字段";
      suggestionButton.addEventListener("click", () => {
        const values = { ...draft, ...(draft.clinical || {}) };
        for (const [name, value] of Object.entries(values)) {
          const field = reviewForm.elements.namedItem(name);
          if (!field || editedFields.has(name) || typeof value !== "string") continue;
          if (name === "kind" && field.value === "other") {
            field.value = value;
            showReceiptFields();
          } else if (!field.value) {
            field.value = value;
          }
        }
        markReviewEdited();
        suggestionButton.remove();
        aiStatus.textContent = "已填入空白字段，请对照原件核对。";
      });
      aiStatus.after(suggestionButton);
    }
    async function readAIStatus() {
      window.clearTimeout(timer);
      try {
        const response = await fetch(aiStatus.dataset.aiStatus, { redirect: "error" });
        if (!response.ok) throw new Error();
        const status = await response.json();
        if (retryForm) retryForm.hidden = status.pending;
        if (status.pending) {
          aiStatus.textContent = status.queued ? "已进入整理队列，稍后自动处理。" : "正在整理，可以先核对原图。";
          timer = window.setTimeout(readAIStatus, 2500);
        } else if (status.has_suggestions && !reviewEdited) {
          if (aiStatus.dataset.waiting === "true") window.location.reload();
        } else if (status.has_suggestions) {
          aiStatus.textContent = "整理已完成，已保留你的修改。";
          offerSuggestions(status.draft);
        } else if (status.unavailable) {
          aiStatus.textContent = "整理暂未完成，照片和文字已保留，可以重试。";
        } else if (aiStatus.dataset.waiting === "true") {
          aiStatus.textContent = "整理已完成，没有新增字段，请对照原件核对。";
        }
        aiStatus.dataset.waiting = String(status.pending);
      } catch {
        aiStatus.textContent = "暂时无法读取进度，正在重新连接。";
        timer = window.setTimeout(readAIStatus, 5000);
      }
    }
    if (retryForm) retryForm.addEventListener("submit", async event => {
      event.preventDefault();
      const button = retryForm.querySelector("button");
      button.disabled = true;
      try {
        const response = await fetch(retryForm.action, { method: "POST", body: new FormData(retryForm),
          headers: { Accept: "application/json" }, redirect: "error" });
        if (!response.ok) throw new Error();
        aiStatus.dataset.waiting = "true";
        readAIStatus();
      } catch {
        aiStatus.textContent = "暂时无法启动整理，请刷新后重试。";
      } finally {
        button.disabled = false;
      }
    });
    readAIStatus();
    window.addEventListener("pagehide", () => window.clearTimeout(timer));
  }
}

const photoDialog = document.querySelector("#photo-dialog");
if (typeof photoDialog?.showModal === "function") {
  const preview = photoDialog.querySelector("img");
  const photoScroll = photoDialog.querySelector(".photo-dialog-scroll");
  const zoom = photoDialog.querySelector("[data-photo-zoom]");

  function setZoom(enlarged) {
    photoScroll.classList.toggle("photo-zoomed", enlarged);
    zoom.textContent = enlarged ? "缩小" : "放大";
    zoom.setAttribute("aria-pressed", String(enlarged));
  }

  document.querySelectorAll(".photo-preview").forEach(link => {
    link.addEventListener("click", event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      preview.src = link.href;
      preview.alt = link.getAttribute("aria-label") || link.textContent;
      setZoom(false);
      photoDialog.showModal();
      photoScroll.scrollTo(0, 0);
    });
  });

  zoom.addEventListener("click", () => setZoom(zoom.getAttribute("aria-pressed") !== "true"));
  photoDialog.addEventListener("close", () => preview.removeAttribute("src"));
}
