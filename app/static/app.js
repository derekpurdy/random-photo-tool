const scanButton = document.querySelector("#scan-button");
const statusTitle = document.querySelector("#status-title");
const statusMessage = document.querySelector("#status-message");
const statusIndicator = document.querySelector("#status-indicator");
const progressTrack = document.querySelector("#progress-track");
const progressBar = document.querySelector("#progress-bar");
const scanSummary = document.querySelector("#scan-summary");
const results = document.querySelector("#results");
const resultCount = document.querySelector("#result-count");
const issuesSection = document.querySelector("#issues-section");
const issuesList = document.querySelector("#issues-list");
const deleteDialog = document.querySelector("#delete-dialog");
const deleteFileDetails = document.querySelector("#delete-file-details");
const deleteError = document.querySelector("#delete-error");
const confirmDeleteButton = document.querySelector("#confirm-delete");

let pollTimer;
let displayedScanId;
let pendingDelete;

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes;
  let unitIndex = -1;
  do {
    value /= 1024;
    unitIndex += 1;
  } while (value >= 1024 && unitIndex < units.length - 1);
  return `${value.toFixed(1)} ${units[unitIndex]}`;
}

function formatDate(value) {
  return new Date(value).toLocaleString();
}

function setStatus(status, message = "") {
  statusIndicator.dataset.status = status;
  statusMessage.textContent = message;
  scanButton.disabled = status === "running";

  const labels = {
    running: "Scan in progress",
    completed: "Scan complete",
    failed: "Scan failed",
    interrupted: "Scan interrupted",
    idle: "Ready when you are",
  };
  statusTitle.textContent = labels[status] || "Scan status";
  progressTrack.hidden = status !== "running";
}

function makeDetail(label, value, className = "") {
  const wrapper = document.createElement("div");
  wrapper.className = `file-detail ${className}`.trim();
  const term = document.createElement("dt");
  term.textContent = label;
  const description = document.createElement("dd");
  description.textContent = value;
  wrapper.append(term, description);
  return wrapper;
}

function makeKeywordDetail(keywords) {
  const wrapper = document.createElement("div");
  wrapper.className = "file-detail keyword-detail";
  const term = document.createElement("dt");
  term.textContent = "Keywords";
  const description = document.createElement("dd");
  if (keywords.length === 0) {
    description.textContent = "Not recorded";
  } else {
    description.className = "keyword-list";
    for (const keyword of keywords) {
      const tag = document.createElement("span");
      tag.className = "keyword-tag";
      tag.textContent = keyword;
      description.append(tag);
    }
  }
  wrapper.append(term, description);
  return wrapper;
}

function renderGroups(groups, scanId) {
  results.replaceChildren();
  resultCount.textContent = `${groups.length} ${
    groups.length === 1 ? "set" : "sets"
  }`;

  if (groups.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    const icon = document.createElement("span");
    icon.className = "empty-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = "✓";
    const heading = document.createElement("h3");
    heading.textContent = "Your images are unique";
    const message = document.createElement("p");
    message.textContent =
      "No duplicate images were found. Non-image files are not shown.";
    empty.append(icon, heading, message);
    results.append(empty);
    return;
  }

  for (const [index, group] of groups.entries()) {
    const card = document.createElement("article");
    card.className = "duplicate-group";

    const heading = document.createElement("header");
    heading.className = "group-heading";
    const title = document.createElement("div");
    const groupLabel = document.createElement("p");
    groupLabel.className = "group-label";
    groupLabel.textContent = `MATCH ${String(index + 1).padStart(2, "0")}`;
    const groupTitle = document.createElement("h3");
    groupTitle.textContent = `${group.files.length} identical images`;
    title.append(groupLabel, groupTitle);
    const groupSize = document.createElement("span");
    groupSize.className = "group-size";
    groupSize.textContent = `${formatBytes(group.size_bytes)} each`;
    heading.append(title, groupSize);
    card.append(heading);

    const imageGrid = document.createElement("div");
    imageGrid.className = "image-grid";
    for (const file of group.files) {
      const fileCard = document.createElement("section");
      fileCard.className = "image-card";
      const imageFrame = document.createElement("div");
      imageFrame.className = "image-frame";
      const image = document.createElement("img");
      image.src = `/api/scans/${scanId}/files/${file.id}/preview`;
      image.alt = `Preview of ${file.path}`;
      image.loading = "lazy";
      image.addEventListener("error", () => {
        imageFrame.classList.add("image-unavailable");
        image.alt = "Preview unavailable; run a new scan";
      });
      imageFrame.append(image);

      const fileInfo = document.createElement("div");
      fileInfo.className = "image-info";
      const fileName = document.createElement("h4");
      fileName.textContent = file.path.split("/").pop();
      const filePath = document.createElement("p");
      filePath.className = "file-path";
      filePath.textContent = file.path;
      fileInfo.append(fileName, filePath);

      const details = document.createElement("dl");
      details.className = "file-details";
      details.append(
        makeDetail("Format", file.image_format),
        makeDetail("Dimensions", `${file.width} × ${file.height} px`),
        makeDetail("File size", formatBytes(group.size_bytes)),
        makeDetail("Modified", formatDate(file.modified_at)),
        makeDetail("Captured", file.capture_date || "Not recorded"),
        makeKeywordDetail(file.keywords),
        makeDetail(
          "Location",
          file.latitude == null || file.longitude == null
            ? "Not recorded"
            : `${file.latitude.toFixed(5)}, ${file.longitude.toFixed(5)}`,
        ),
      );

      const deleteButton = document.createElement("button");
      deleteButton.className = "delete-button";
      deleteButton.type = "button";
      deleteButton.textContent = "Delete this copy";
      deleteButton.dataset.fileId = file.id;
      deleteButton.dataset.filePath = file.path;
      fileCard.append(imageFrame, fileInfo, details, deleteButton);
      imageGrid.append(fileCard);
    }
    card.append(imageGrid);

    const fingerprint = document.createElement("p");
    fingerprint.className = "fingerprint";
    const fingerprintLabel = document.createElement("span");
    fingerprintLabel.textContent = "SHA-256";
    const fingerprintValue = document.createElement("code");
    fingerprintValue.textContent = group.sha256;
    fingerprint.append(fingerprintLabel, fingerprintValue);
    card.append(fingerprint);
    results.append(card);
  }
}

async function loadDetails(scan) {
  if (!scan || scan.id !== displayedScanId || scan.status !== "completed") {
    return;
  }

  const [duplicateResponse, issueResponse] = await Promise.all([
    fetch(`/api/scans/${scan.id}/duplicates`),
    fetch(`/api/scans/${scan.id}/issues`),
  ]);
  if (!duplicateResponse.ok || !issueResponse.ok) {
    throw new Error("Could not load scan results.");
  }

  const duplicateData = await duplicateResponse.json();
  const issueData = await issueResponse.json();
  renderGroups(duplicateData.groups, scan.id);
  issuesList.replaceChildren();
  issuesSection.hidden = issueData.issues.length === 0;
  for (const issue of issueData.issues) {
    const item = document.createElement("li");
    item.textContent = `${issue.path}: ${issue.message}`;
    issuesList.append(item);
  }
}

async function refreshStatus() {
  const response = await fetch("/api/scans/latest");
  if (!response.ok) throw new Error("Could not load scan status.");
  const { scan } = await response.json();

  if (!scan) {
    setStatus("idle", "Your mounted photo library is ready to scan.");
    return;
  }

  displayedScanId = scan.id;
  scanSummary.hidden = false;
  document.querySelector("#files-scanned").textContent =
    scan.files_scanned.toLocaleString();
  document.querySelector("#duplicate-groups").textContent =
    scan.duplicate_groups.toLocaleString();
  document.querySelector("#duplicate-files").textContent =
    scan.duplicate_files.toLocaleString();
  document.querySelector("#issue-count").textContent =
    scan.error_count.toLocaleString();

  if (scan.status === "running") {
    const candidateCount = scan.candidate_files;
    const comparedCount = scan.files_hashed + scan.files_reused;
    const percentage =
      candidateCount > 0
        ? Math.min(100, (comparedCount / candidateCount) * 100)
        : 0;
    progressBar.style.width = `${percentage}%`;
    const phase =
      scan.phase === "indexing"
        ? `Checked ${scan.files_scanned.toLocaleString()} images so far.`
        : `Compared ${comparedCount.toLocaleString()} of ${candidateCount.toLocaleString()} possible matches; ` +
          `reused ${scan.files_reused.toLocaleString()} cached hashes.`;
    setStatus("running", phase);
    results.replaceChildren();
    resultCount.textContent = "Scanning";
    issuesSection.hidden = true;
    const scanning = document.createElement("div");
    scanning.className = "empty-state";
    scanning.textContent = "Results will appear when the scan is complete.";
    results.append(scanning);
  } else if (scan.status === "completed") {
    setStatus(
      "completed",
      `Finished ${formatDate(scan.completed_at)}.`,
    );
    await loadDetails(scan);
  } else {
    setStatus(scan.status, scan.error_message || "The scan did not complete.");
  }

  if (scan.status !== "running") {
    window.clearInterval(pollTimer);
  }
}

function showDeleteDialog(button) {
  pendingDelete = {
    fileId: button.dataset.fileId,
    filePath: button.dataset.filePath,
  };
  deleteFileDetails.textContent = pendingDelete.filePath;
  deleteError.hidden = true;
  confirmDeleteButton.disabled = false;
  deleteDialog.showModal();
}

results.addEventListener("click", (event) => {
  const button = event.target.closest(".delete-button");
  if (button) showDeleteDialog(button);
});

document.querySelector("#cancel-delete").addEventListener("click", () => {
  deleteDialog.close();
  pendingDelete = undefined;
});

confirmDeleteButton.addEventListener("click", async () => {
  if (!pendingDelete || !displayedScanId) return;
  confirmDeleteButton.disabled = true;
  deleteError.hidden = true;
  try {
    const response = await fetch(
      `/api/scans/${displayedScanId}/files/${pendingDelete.fileId}`,
      { method: "DELETE" },
    );
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not delete image.");
    deleteDialog.close();
    pendingDelete = undefined;
    await refreshStatus();
  } catch (error) {
    deleteError.textContent = error.message;
    deleteError.hidden = false;
    confirmDeleteButton.disabled = false;
  }
});

scanButton.addEventListener("click", async () => {
  scanButton.disabled = true;
  statusMessage.textContent = "Starting scan…";
  try {
    const response = await fetch("/api/scans", { method: "POST" });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.detail || "Could not start scan.");
    }
    displayedScanId = data.scan.id;
    await refreshStatus();
    window.clearInterval(pollTimer);
    pollTimer = window.setInterval(() => {
      refreshStatus().catch(showError);
    }, 1500);
  } catch (error) {
    scanButton.disabled = false;
    showError(error);
  }
});

function showError(error) {
  setStatus("failed", error.message);
}

refreshStatus()
  .then(() => {
    if (statusIndicator.dataset.status === "running") {
      pollTimer = window.setInterval(() => {
        refreshStatus().catch(showError);
      }, 1500);
    }
  })
  .catch(showError);
