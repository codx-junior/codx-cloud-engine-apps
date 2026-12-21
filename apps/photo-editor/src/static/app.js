const form = document.querySelector("#edit-form");
const fileInput = document.querySelector("#photo");
const dropZone = document.querySelector("#drop-zone");
const localPreview = document.querySelector("#local-preview");
const fileMeta = document.querySelector("#file-meta");
const requestInput = document.querySelector("#request");
const submitButton = document.querySelector("#submit");
const resetButton = document.querySelector("#reset");
const statusEl = document.querySelector("#status");
const resultPanel = document.querySelector("#result-panel");
const resultSummary = document.querySelector("#result-summary");
const warningBox = document.querySelector("#warning-box");
const unsupportedBox = document.querySelector("#unsupported-box");
const compare = document.querySelector("#compare");
const beforeImage = document.querySelector("#before");
const afterImage = document.querySelector("#after");
const downloadLink = document.querySelector("#download");
const metaRow = document.querySelector("#meta-row");
const scriptEl = document.querySelector("#script");
const analysisEl = document.querySelector("#analysis");
const plannerEl = document.querySelector("#planner-info");

let previewUrl = null;

function formatBytes(bytes) {
  if (!Number.isFinite(bytes)) return "";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function setStatus(message, isError = false) {
  statusEl.textContent = message;
  statusEl.classList.toggle("is-error", isError);
}

function showSelectedFile() {
  const file = fileInput.files && fileInput.files[0];
  if (!file) {
    fileMeta.textContent = "JPEG, PNG, WebP · up to 25 MB";
    localPreview.hidden = true;
    localPreview.removeAttribute("src");
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = null;
    return;
  }
  fileMeta.textContent = `${file.name} · ${formatBytes(file.size)}`;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = URL.createObjectURL(file);
  localPreview.src = previewUrl;
  localPreview.hidden = false;
}

function setBusy(busy) {
  submitButton.disabled = busy;
  resetButton.disabled = busy;
  submitButton.textContent = busy ? "Analyzing photo…" : "Analyze & generate EditScript";
}

function clearResult() {
  resultPanel.hidden = true;
  warningBox.hidden = true;
  unsupportedBox.hidden = true;
  downloadLink.hidden = true;
  compare.hidden = false;
  metaRow.replaceChildren();
  scriptEl.textContent = "";
  analysisEl.textContent = "";
  plannerEl.textContent = "";
  resultSummary.textContent = "";
  beforeImage.removeAttribute("src");
  afterImage.removeAttribute("src");
}

function appendMeta(label) {
  const item = document.createElement("span");
  item.className = "meta";
  item.textContent = label;
  metaRow.append(item);
}

function renderResult(payload) {
  resultPanel.hidden = false;
  resultSummary.textContent = payload.summary || payload.message || "";
  warningBox.hidden = true;
  unsupportedBox.hidden = true;
  downloadLink.hidden = true;
  compare.hidden = false;

  if (Array.isArray(payload.warnings) && payload.warnings.length) {
    warningBox.textContent = payload.warnings.join(" ");
    warningBox.hidden = false;
  }
  if (!payload.supported) {
    unsupportedBox.textContent = payload.message || "This request is outside the supported edit set.";
    unsupportedBox.hidden = false;
    compare.hidden = true;
    downloadLink.hidden = true;
  } else if (payload.preview) {
    beforeImage.src = payload.preview.before;
    afterImage.src = payload.preview.after;
    downloadLink.href = payload.result_url;
    downloadLink.hidden = false;
  }

  metaRow.replaceChildren();
  appendMeta(`job ${String(payload.job_id || "").slice(0, 8)}`);
  if (payload.analysis && payload.analysis.faces) {
    appendMeta(`${payload.analysis.faces.length} face${payload.analysis.faces.length === 1 ? "" : "s"}`);
  }
  if (payload.analysis && payload.analysis.image) {
    appendMeta(`source ${payload.analysis.image.width}×${payload.analysis.image.height}`);
    if (payload.analysis.image.face_detector) {
      appendMeta(payload.analysis.image.face_detector);
    }
  }
  if (payload.output) {
    appendMeta(`output ${payload.output.width}×${payload.output.height}`);
  }
  if (payload.planner) {
    appendMeta(payload.planner.provider || "planner");
    if (payload.planner.model) appendMeta(payload.planner.model);
    if (payload.planner.used_vision) appendMeta("vision analysis");
    if (payload.planner.fallback) appendMeta("fallback plan");
  }

  scriptEl.textContent = JSON.stringify(payload.plan || {}, null, 2);
  analysisEl.textContent = JSON.stringify(payload.analysis || {}, null, 2);
  plannerEl.textContent = JSON.stringify(payload.planner || {}, null, 2);
  resultPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function readResponse(response) {
  const text = await response.text();
  let payload = null;
  try {
    payload = JSON.parse(text);
  } catch {
    // A proxy may return a non-JSON auth or gateway page.
  }
  if (!response.ok) {
    const message = payload && payload.message
      ? payload.message
      : `Request failed with HTTP ${response.status}.`;
    throw new Error(message);
  }
  if (!payload) throw new Error("The server returned an unreadable response.");
  return payload;
}

fileInput.addEventListener("change", showSelectedFile);

for (const chip of document.querySelectorAll(".chip")) {
  chip.addEventListener("click", () => {
    requestInput.value = chip.dataset.prompt || "";
    requestInput.focus();
  });
}

for (const eventName of ["dragenter", "dragover"]) {
  dropZone.addEventListener(eventName, (event) => {
    event.preventDefault();
    dropZone.classList.add("is-dragging");
  });
}
for (const eventName of ["dragleave", "drop"]) {
  dropZone.addEventListener(eventName, (event) => {
    event.preventDefault();
    dropZone.classList.remove("is-dragging");
  });
}
dropZone.addEventListener("drop", (event) => {
  const files = event.dataTransfer && event.dataTransfer.files;
  if (files && files.length) {
    fileInput.files = files;
    showSelectedFile();
  }
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearResult();
  const file = fileInput.files && fileInput.files[0];
  if (!file) {
    setStatus("Choose a base photo first.", true);
    return;
  }
  if (!requestInput.value.trim()) {
    setStatus("Describe the edit you want.", true);
    requestInput.focus();
    return;
  }
  setBusy(true);
  setStatus("Analyzing the photo and asking the AI planner for an EditScript…");
  try {
    const formData = new FormData();
    formData.append("photo", file);
    formData.append("request", requestInput.value.trim());
    const response = await fetch("/api/v1/edit", { method: "POST", body: formData });
    const payload = await readResponse(response);
    renderResult(payload);
    setStatus(
      payload.supported
        ? "Rendered. Review the result, then download the PNG."
        : "The planner declined this request as outside the supported edit set."
    );
  } catch (error) {
    setStatus(error instanceof Error ? error.message : "The request failed.", true);
  } finally {
    setBusy(false);
  }
});

resetButton.addEventListener("click", () => {
  form.reset();
  clearResult();
  showSelectedFile();
  setStatus("");
  requestInput.focus();
});
