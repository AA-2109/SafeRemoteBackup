"use strict";

const form = document.getElementById("upload-form");
if (form) {
  const input = document.getElementById("file-upload");
  const dropZone = document.getElementById("drop-zone");
  const queue = document.getElementById("upload-queue");
  const button = document.getElementById("upload-button");
  const csrfToken = form.dataset.csrfToken;
  const chunkSize = Number(form.dataset.chunkSize);
  const maxUploadBytes = Number(form.dataset.maxUploadBytes);
  let selectedFiles = [];

  function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    const units = ["KiB", "MiB", "GiB"];
    let value = bytes / 1024;
    for (const unit of units) {
      if (value < 1024 || unit === "GiB") return `${value.toFixed(1)} ${unit}`;
      value /= 1024;
    }
    return `${bytes} B`;
  }

  function renderQueue() {
    queue.replaceChildren();
    selectedFiles.forEach((file) => {
      const item = document.createElement("li");
      const row = document.createElement("div");
      row.className = "row";
      const name = document.createElement("span");
      name.className = "name";
      name.textContent = `${file.name} (${formatBytes(file.size)})`;
      const status = document.createElement("span");
      status.className = "status";
      status.textContent = file.size > maxUploadBytes
        ? `Too large: limit is ${formatBytes(maxUploadBytes)} per file`
        : "Queued";
      const progress = document.createElement("progress");
      progress.max = Math.max(file.size, 1);
      progress.value = 0;
      row.append(name, status);
      item.append(row, progress);
      queue.append(item);
      file._status = status;
      file._progress = progress;
    });
  }

  function setFiles(files) {
    selectedFiles = Array.from(files);
    renderQueue();
  }

  input.addEventListener("change", () => setFiles(input.files));
  ["dragenter", "dragover"].forEach((eventName) => {
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropZone.classList.add("dragging");
    });
  });
  ["dragleave", "drop"].forEach((eventName) => {
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropZone.classList.remove("dragging");
    });
  });
  dropZone.addEventListener("drop", (event) => {
    setFiles(event.dataTransfer.files);
  });

  async function api(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: { "X-CSRF-Token": csrfToken, ...(options.headers || {}) },
    });
    let payload = {};
    try { payload = await response.json(); } catch (_error) { /* HTML error */ }
    if (!response.ok) {
      throw new Error(payload.error || `Upload failed (HTTP ${response.status}).`);
    }
    return payload;
  }

  async function uploadFile(file) {
    if (file.size > maxUploadBytes) {
      throw new Error(`Too large: limit is ${formatBytes(maxUploadBytes)} per file.`);
    }
    file._status.textContent = "Starting…";
    const init = await api("/upload/chunked/init", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename: file.name, size: file.size }),
    });
    try {
      for (let index = 0; index < init.total_chunks; index += 1) {
        const start = index * init.chunk_size;
        const chunk = file.slice(start, Math.min(start + init.chunk_size, file.size));
        const result = await api(
          `/upload/chunked/${encodeURIComponent(init.upload_id)}/chunk/${index}`,
          { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: chunk });
        file._progress.value = result.received_bytes;
        const percent = file.size === 0 ? 100
          : Math.round((result.received_bytes / file.size) * 100);
        file._status.textContent = `${percent}%`;
      }
      file._status.textContent = "Finishing…";
      const done = await api(
        `/upload/chunked/${encodeURIComponent(init.upload_id)}/complete`,
        { method: "POST" });
      file._progress.value = Math.max(file.size, 1);
      file._status.textContent = done.status === "duplicate"
        ? `Already backed up (${done.rel_path})`
        : `Uploaded (${done.rel_path})`;
    } catch (error) {
      try {
        await api(`/upload/chunked/${encodeURIComponent(init.upload_id)}/abort`,
                  { method: "POST" });
      } catch (_abortError) { /* server sweep will clean it up */ }
      throw error;
    }
  }

  form.addEventListener("submit", async (event) => {
    if (!window.fetch || selectedFiles.length === 0) return; // no-JS fallback
    event.preventDefault();
    button.disabled = true;
    try {
      for (const file of selectedFiles) {
        try {
          await uploadFile(file);
        } catch (error) {
          file._status.textContent = error.message;
        }
      }
    } finally {
      button.disabled = false;
    }
  });
}
