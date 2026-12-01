import { detectPaper, straightenPaper } from "./scan-geometry.js";

const form = document.querySelector("#upload-form");
const dialog = document.querySelector("#camera-scanner");
const open = document.querySelector("#scan-open");
const native = document.querySelector("#camera-input");

if (window.isSecureContext && form && dialog && typeof dialog.showModal === "function" &&
    typeof DataTransfer === "function" && navigator.mediaDevices?.getUserMedia) {
  const video = dialog.querySelector("video");
  const overlay = dialog.querySelector("#scan-overlay");
  const preview = dialog.querySelector("#scan-preview");
  const status = dialog.querySelector("#scan-status");
  const take = dialog.querySelector("#scan-take");
  const keep = dialog.querySelector("#scan-keep");
  const retry = dialog.querySelector("#scan-retry");
  const system = dialog.querySelector("#scan-system");
  const sample = document.createElement("canvas");
  const original = document.createElement("canvas");
  const light = sample.getContext("2d", { willReadFrequently: true });
  let stream, timer, cameraTimer, points, candidate, stableFrames, captured, corners;
  let generation = 0;

  function say(message) {
    if (status.textContent !== message) status.textContent = message;
  }

  function stop() {
    generation++;
    window.clearInterval(timer);
    window.clearTimeout(cameraTimer);
    stream?.getTracks().forEach(track => track.stop());
    stream = null;
    video.srcObject = null;
    take.disabled = true;
  }

  function cameraUnavailable() {
    stop();
    video.hidden = overlay.hidden = take.hidden = true;
    say("网页相机暂不可用，可以使用系统相机");
  }

  function scanFrame(frame) {
    const width = frame.videoWidth || frame.width;
    const height = frame.videoHeight || frame.height;
    const scale = Math.min(1, 300 / Math.max(width, height));
    const shortWidth = Math.round(width * scale);
    const shortHeight = Math.round(height * scale);
    if (sample.width !== shortWidth || sample.height !== shortHeight) {
      sample.width = shortWidth;
      sample.height = shortHeight;
    }
    light.drawImage(frame, 0, 0, sample.width, sample.height);
    return detectPaper(light.getImageData(0, 0, sample.width, sample.height));
  }

  function showFrame() {
    if (video.readyState < 2 || !video.videoWidth) return;
    window.clearTimeout(cameraTimer);
    take.disabled = false;
    const detected = scanFrame(video);
    const samePage = detected && candidate && detected.every((point, index) =>
      Math.hypot(point.x - candidate[index].x, point.y - candidate[index].y) < 0.045);
    stableFrames = detected ? (samePage ? stableFrames + 1 : 1) : 0;
    candidate = detected;
    points = stableFrames >= 2 ? detected : null;
    if (overlay.width !== sample.width || overlay.height !== sample.height) {
      overlay.width = sample.width;
      overlay.height = sample.height;
    }
    const pen = overlay.getContext("2d");
    pen.clearRect(0, 0, overlay.width, overlay.height);
    if (points) {
      pen.beginPath();
      points.forEach((point, index) => {
        const operation = index ? "lineTo" : "moveTo";
        pen[operation](point.x * overlay.width, point.y * overlay.height);
      });
      pen.closePath();
      pen.strokeStyle = "#75f4b0";
      pen.lineWidth = 2;
      pen.stroke();
    }
    say(points ? "已找到纸张边框" : "请让纸张四角都进入画面");
  }

  async function start() {
    stop();
    const started = generation;
    captured = null;
    candidate = null;
    points = null;
    stableFrames = 0;
    overlay.getContext("2d").clearRect(0, 0, overlay.width, overlay.height);
    preview.hidden = retry.hidden = keep.hidden = true;
    video.hidden = overlay.hidden = take.hidden = false;
    take.disabled = true;
    say("正在打开相机");
    try {
      const active = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: "environment" }, width: { ideal: 2560 }, height: { ideal: 1920 } },
      });
      if (!dialog.open || generation !== started) {
        active.getTracks().forEach(track => track.stop());
        return;
      }
      stream = active;
      video.srcObject = active;
      active.getVideoTracks().forEach(track => track.addEventListener("ended", () => {
        if (generation === started) cameraUnavailable();
      }));
      cameraTimer = window.setTimeout(cameraUnavailable, 7000);
      await video.play();
      if (generation === started) timer = window.setInterval(showFrame, 220);
    } catch {
      if (generation !== started) return;
      cameraUnavailable();
    }
  }

  open.hidden = false;
  native.closest("label").hidden = true;
  open.addEventListener("click", () => {
    dialog.showModal();
    start();
  });
  retry.addEventListener("click", start);
  take.addEventListener("click", () => {
    if (video.readyState < 2 || !video.videoWidth) return;
    const scale = Math.min(1, 3000 / Math.max(video.videoWidth, video.videoHeight));
    original.width = Math.round(video.videoWidth * scale);
    original.height = Math.round(video.videoHeight * scale);
    original.getContext("2d", { willReadFrequently: true }).drawImage(video, 0, 0, original.width, original.height);
    const framed = scanFrame(original);
    const matchesViewfinder = framed && points && framed.every((point, index) =>
      Math.hypot(point.x - points[index].x, point.y - points[index].y) < 0.07);
    corners = matchesViewfinder && straightenPaper(original, preview, framed) ? framed : null;
    stop();
    if (!corners) {
      preview.width = original.width;
      preview.height = original.height;
      preview.getContext("2d").drawImage(original, 0, 0);
    }
    video.hidden = overlay.hidden = take.hidden = true;
    preview.hidden = retry.hidden = keep.hidden = false;
    keep.disabled = true;
    say(corners ? "已按纸张边框截取" : "边框未识别，已保留全图");
    const savedGeneration = generation;
    original.toBlob(blob => {
      if (generation !== savedGeneration || !dialog.open) return;
      if (!blob) {
        say("照片未能保存，请重拍");
        return;
      }
      captured = new File([blob], "拍照-" + Date.now() + ".jpg", { type: "image/jpeg" });
      keep.disabled = false;
    }, "image/jpeg", 0.94);
  });
  keep.addEventListener("click", () => {
    if (!captured) return;
    form.dispatchEvent(new CustomEvent("scan-photo", { detail: { file: captured, corners } }));
    dialog.close();
  });
  system.addEventListener("click", () => {
    stop();
    dialog.close();
    native.click();
  });
  dialog.querySelector("#scan-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", stop);
  window.addEventListener("pagehide", stop);
}
