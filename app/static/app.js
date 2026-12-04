const scanButton = document.querySelector("#scan-button");
const statusTitle = document.querySelector("#status-title");
const statusMessage = document.querySelector("#status-message");
const statusIndicator = document.querySelector("#status-indicator");
const progressTrack = document.querySelector("#progress-track");
const progressBar = document.querySelector("#progress-bar");
const scanSummary = document.querySelector("#scan-summary");
const resultsTitle = document.querySelector("#results-title");
const results = document.querySelector("#results");
const resultCount = document.querySelector("#result-count");
const similarPagination = document.querySelector("#similar-pagination");
const similarPageStatus = document.querySelector("#similar-page-status");
const previousSimilarPage = document.querySelector("#previous-similar-page");
const nextSimilarPage = document.querySelector("#next-similar-page");
const issuesSection = document.querySelector("#issues-section");
const issuesList = document.querySelector("#issues-list");
const deleteDialog = document.querySelector("#delete-dialog");
const deleteFileDetails = document.querySelector("#delete-file-details");
const deleteError = document.querySelector("#delete-error");
const deleteDialogWarning = document.querySelector("#delete-dialog .dialog-warning");
const confirmDeleteButton = document.querySelector("#confirm-delete");
const identicalFilter = document.querySelector("#identical-filter");
const similarFilter = document.querySelector("#similar-filter");
const similarityControl = document.querySelector("#similarity-control");
const similarityThreshold = document.querySelector("#similarity-threshold");
const similarityValue = document.querySelector("#similarity-value");
const defaultDeleteWarning = deleteDialogWarning.textContent.trim();
const SIMILAR_PAGE_SIZE = 10;

let pollTimer;
let displayedScanId;
let pendingDelete;
let displayedMatchType = "identical";
let identicalGroups = [];
let similarGroups = [];
let similarPage = 1;
let similarPageCount = 0;
let similarTotalGroups = 0;
let similarLoading = false;
let similarRequestId = 0;
let similarLoadedScanId;
let similarLoadedThreshold;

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

function renderGroups(groups, scanId, isSimilar = false, isLive = false) {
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
    heading.textContent = isLive
      ? "No matches yet"
      : isSimilar
        ? "No similar photos found"
        : "Your images are unique";
    const message = document.createElement("p");
    message.textContent = isLive
      ? "Matching images will appear here as the scan progresses."
      : isSimilar
        ? `No visual matches meet the ${similarityThreshold.value}% threshold.`
        : "No identical images were found. Non-image files are not shown.";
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
    groupLabel.textContent = `${isSimilar ? "SIMILAR" : "IDENTICAL"} MATCH ${String(index + 1).padStart(2, "0")}`;
    const groupTitle = document.createElement("h3");
    groupTitle.textContent = isSimilar
      ? `${group.files.length} visually similar images`
      : `${group.files.length} identical images`;
    title.append(groupLabel, groupTitle);
    const groupSize = document.createElement("span");
    groupSize.className = isSimilar
      ? "group-size similarity-score"
      : "group-size";
    groupSize.textContent = isSimilar
      ? `${group.similarity.toFixed(1)}% match`
      : `${formatBytes(group.size_bytes)} each`;
    heading.append(title, groupSize);
    card.append(heading);

    if (isSimilar) {
      const notice = document.createElement("p");
      notice.className = "similarity-notice";
      notice.textContent =
        "Approximate match. Confirm the images before deleting either file.";
      card.append(notice);
    }

    const imageGrid = document.createElement("div");
    imageGrid.className = "image-grid";
    for (const file of group.files) {
      const fileCard = document.createElement("section");
      fileCard.className = "image-card";
      const imageFrame = document.createElement("div");
      imageFrame.className = "image-frame";
      const image = document.createElement("img");
      image.src = isLive
        ? `/api/scans/${scanId}/live/files/preview?path=${encodeURIComponent(file.path)}`
        : `/api/scans/${scanId}/files/${file.id}/preview`;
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
        makeDetail(
          "File size",
          formatBytes(isSimilar ? file.size_bytes : group.size_bytes),
        ),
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

      if (!isLive) {
        const deleteButton = document.createElement("button");
        deleteButton.className = "delete-button";
        deleteButton.type = "button";
        deleteButton.textContent = "Delete this copy";
        deleteButton.dataset.fileId = file.id;
        deleteButton.dataset.filePath = file.path;
        deleteButton.dataset.matchType = isSimilar ? "similar" : "identical";
        if (isSimilar) {
          deleteButton.dataset.similarity = group.similarity.toFixed(1);
          deleteButton.textContent = "Delete this image";
        }
        fileCard.append(deleteButton);
      }
      fileCard.prepend(imageFrame, fileInfo, details);
      imageGrid.append(fileCard);
    }
    card.append(imageGrid);

    if (!isSimilar) {
      const fingerprint = document.createElement("p");
      fingerprint.className = "fingerprint";
      const fingerprintLabel = document.createElement("span");
      fingerprintLabel.textContent = "SHA-256";
      const fingerprintValue = document.createElement("code");
      fingerprintValue.textContent = group.sha256;
      fingerprint.append(fingerprintLabel, fingerprintValue);
      card.append(fingerprint);
    }
    results.append(card);
  }
}

function renderSelectedGroups() {
  const isSimilar = displayedMatchType === "similar";
  resultsTitle.textContent = isSimilar
    ? "Similar images"
    : "Identical images";
  if (!displayedScanId) {
    similarPagination.hidden = true;
    return;
  }
  const isLive = statusIndicator.dataset.status === "running";
  if (isSimilar && similarLoading && !isLive) {
    resultCount.textContent = "Loading";
    similarPagination.hidden = true;
    const loading = document.createElement("div");
    loading.className = "empty-state";
    loading.setAttribute("role", "status");
    loading.textContent = "Loading similar matches...";
    results.replaceChildren(loading);
    return;
  }

  let groups = identicalGroups;
  if (isSimilar && isLive) {
    const threshold = Number(similarityThreshold.value);
    const matchingGroups = similarGroups.filter(
      (group) => group.similarity >= threshold,
    );
    similarTotalGroups = matchingGroups.length;
    similarPageCount = Math.ceil(similarTotalGroups / SIMILAR_PAGE_SIZE);
    similarPage = Math.min(similarPage, Math.max(1, similarPageCount));
    const start = (similarPage - 1) * SIMILAR_PAGE_SIZE;
    groups = matchingGroups.slice(start, start + SIMILAR_PAGE_SIZE);
  } else if (isSimilar) {
    groups = similarGroups;
  }

  renderGroups(groups, displayedScanId, isSimilar, isLive);
  if (isSimilar) {
    resultCount.textContent =
      `${similarTotalGroups} match${similarTotalGroups === 1 ? "" : "es"}`;
    similarPagination.hidden = similarPageCount <= 1;
    similarPageStatus.textContent =
      `Page ${similarPage} of ${similarPageCount}`;
    previousSimilarPage.disabled = similarPage <= 1 || similarLoading;
    nextSimilarPage.disabled =
      similarPage >= similarPageCount || similarLoading;
  } else {
    similarPagination.hidden = true;
  }
}

function selectMatchType(matchType) {
  displayedMatchType = matchType;
  const isSimilar = matchType === "similar";
  identicalFilter.setAttribute("aria-pressed", String(!isSimilar));
  similarFilter.setAttribute("aria-pressed", String(isSimilar));
  similarityControl.hidden = !isSimilar;
  if (
    isSimilar
    && statusIndicator.dataset.status === "completed"
    && !similarLoading
    && (
      similarLoadedScanId !== displayedScanId
      || similarLoadedThreshold !== Number(similarityThreshold.value)
    )
  ) {
    loadSimilarPage(1).catch(showError);
    return;
  }
  renderSelectedGroups();
}

async function loadSimilarPage(page) {
  if (
    !displayedScanId
    || statusIndicator.dataset.status !== "completed"
  ) {
    return;
  }

  const scanId = displayedScanId;
  const threshold = Number(similarityThreshold.value);
  const requestId = ++similarRequestId;
  similarLoading = true;
  if (displayedMatchType === "similar") renderSelectedGroups();

  try {
    const response = await fetch(
      `/api/scans/${scanId}/similar?minimum_similarity=${threshold}&page=${page}`,
      { cache: "no-store" },
    );
    if (!response.ok) throw new Error("Could not load similar matches.");
    const data = await response.json();
    if (
      requestId !== similarRequestId
      || scanId !== displayedScanId
      || threshold !== Number(similarityThreshold.value)
    ) {
      return;
    }

    similarGroups = data.groups;
    similarPage = data.page;
    similarPageCount = data.total_pages;
    similarTotalGroups = data.total_groups;
    similarLoadedScanId = scanId;
    similarLoadedThreshold = threshold;
    similarLoading = false;
    if (displayedMatchType === "similar") renderSelectedGroups();
  } catch (error) {
    if (requestId === similarRequestId) {
      similarLoading = false;
      if (displayedMatchType === "similar") {
        similarPagination.hidden = true;
        resultCount.textContent = "Unavailable";
        results.replaceChildren();
      }
      throw error;
    }
  }
}

function resetSimilarResults() {
  similarRequestId += 1;
  similarGroups = [];
  similarPage = 1;
  similarPageCount = 0;
  similarTotalGroups = 0;
  similarLoading = false;
  similarLoadedScanId = undefined;
  similarLoadedThreshold = undefined;
  similarPagination.hidden = true;
}

async function loadDetails(scan) {
  if (!scan || scan.id !== displayedScanId || scan.status !== "completed") {
    return;
  }

  similarPage = 1;
  const [duplicateResponse, issueResponse] = await Promise.all([
    fetch(`/api/scans/${scan.id}/duplicates`),
    fetch(`/api/scans/${scan.id}/issues`),
    loadSimilarPage(1),
  ]);
  if (scan.id !== displayedScanId) return;
  if (!duplicateResponse.ok || !issueResponse.ok) {
    throw new Error("Could not load scan results.");
  }

  const duplicateData = await duplicateResponse.json();
  const issueData = await issueResponse.json();
  identicalGroups = duplicateData.groups;
  renderSelectedGroups();
  issuesList.replaceChildren();
  issuesSection.hidden = issueData.issues.length === 0;
  for (const issue of issueData.issues) {
    const item = document.createElement("li");
    item.textContent = `${issue.path}: ${issue.message}`;
    issuesList.append(item);
  }
}

async function loadLiveResults(scan) {
  const response = await fetch(`/api/scans/${scan.id}/live`);
  if (response.status === 404) return false;
  if (!response.ok) throw new Error("Could not load live scan results.");
  const data = await response.json();
  if (
    scan.id !== displayedScanId
    || statusIndicator.dataset.status !== "running"
  ) {
    return true;
  }
  identicalGroups = data.groups;
  similarGroups = data.similar_groups;
  renderSelectedGroups();
  return true;
}

async function refreshStatus(skipLiveResults = false) {
  const response = await fetch("/api/scans/latest", { cache: "no-store" });
  if (!response.ok) throw new Error("Could not load scan status.");
  const { scan } = await response.json();

  if (!scan) {
    setStatus("idle", "Your mounted photo library is ready to scan.");
    return;
  }

  if (scan.id !== displayedScanId) {
    resetSimilarResults();
    identicalGroups = [];
  }
  displayedScanId = scan.id;
  scanSummary.hidden = false;
  document.querySelector("#files-scanned").textContent =
    scan.files_scanned.toLocaleString();
  document.querySelector("#files-reused").textContent =
    scan.files_reused.toLocaleString();
  document.querySelector("#files-hashed").textContent =
    scan.files_hashed.toLocaleString();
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
    if (!skipLiveResults && !(await loadLiveResults(scan))) {
      await refreshStatus(true);
      return;
    }
    issuesSection.hidden = true;
  } else if (scan.status === "completed") {
    setStatus(
      "completed",
      `Finished ${formatDate(scan.completed_at)}. Cached hashes reused: ` +
        `${scan.files_reused.toLocaleString()}. New hash attempts: ` +
        `${scan.files_hashed.toLocaleString()}.`,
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
    matchType: button.dataset.matchType,
  };
  deleteFileDetails.textContent = pendingDelete.filePath;
  deleteDialogWarning.textContent =
    pendingDelete.matchType === "similar"
      ? `This image is an approximate match (${button.dataset.similarity}%). Confirm it is the one you want to permanently remove.`
      : defaultDeleteWarning;
  deleteError.hidden = true;
  confirmDeleteButton.disabled = false;
  deleteDialog.showModal();
}

function changeSimilarPage(direction) {
  if (similarLoading) return;
  const page = similarPage + direction;
  if (page < 1 || page > similarPageCount) return;
  if (statusIndicator.dataset.status === "running") {
    similarPage = page;
    renderSelectedGroups();
    return;
  }
  loadSimilarPage(page).catch(showError);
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

identicalFilter.addEventListener("click", () => selectMatchType("identical"));
similarFilter.addEventListener("click", () => selectMatchType("similar"));
similarityThreshold.addEventListener("input", () => {
  similarityValue.textContent = `${similarityThreshold.value}%`;
  similarPage = 1;
  if (statusIndicator.dataset.status === "completed") {
    loadSimilarPage(1).catch(showError);
  } else {
    renderSelectedGroups();
  }
});
previousSimilarPage.addEventListener("click", () => changeSimilarPage(-1));
nextSimilarPage.addEventListener("click", () => changeSimilarPage(1));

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
