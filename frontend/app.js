const state = {
  repo: null,
  activeTab: "tree",
};

const els = {
  repoName: document.querySelector("#repoName"),
  repoRoot: document.querySelector("#repoRoot"),
  initButton: document.querySelector("#initButton"),
  headHash: document.querySelector("#headHash"),
  indexCount: document.querySelector("#indexCount"),
  commitCount: document.querySelector("#commitCount"),
  commitList: document.querySelector("#commitList"),
  fileSelect: document.querySelector("#fileSelect"),
  addButton: document.querySelector("#addButton"),
  messageInput: document.querySelector("#messageInput"),
  commitButton: document.querySelector("#commitButton"),
  treePanel: document.querySelector("#treePanel"),
  indexPanel: document.querySelector("#indexPanel"),
  previewMeta: document.querySelector("#previewMeta"),
  previewEmpty: document.querySelector("#previewEmpty"),
  previewContent: document.querySelector("#previewContent"),
  toast: document.querySelector("#toast"),
};

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const payload = await response.json();
  if (!payload.ok) {
    throw new Error(payload.error || "request failed");
  }
  return payload;
}

function showToast(message) {
  els.toast.textContent = message;
  els.toast.classList.remove("hidden");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => els.toast.classList.add("hidden"), 2800);
}

function iconFor(type) {
  return type === "tree" ? "dir" : "file";
}

function basename(path) {
  const parts = path.split("/");
  return parts[parts.length - 1] || path;
}

function renderRepo(repo) {
  state.repo = repo;
  els.repoName.textContent = repo.repo;
  els.repoRoot.textContent = repo.root;
  els.initButton.disabled = repo.exists;
  els.initButton.textContent = repo.exists ? "Initialized" : "Initialize";
  els.headHash.textContent = repo.head ? repo.head.slice(0, 12) : "none";
  els.indexCount.textContent = `${repo.index.length} ${repo.index.length === 1 ? "file" : "files"}`;
  els.commitCount.textContent = String(repo.commits.length);

  renderFilePicker(repo.workingFiles);
  renderCommits(repo.commits);
  renderRows(els.treePanel, repo.tree, false);
  renderRows(els.indexPanel, repo.index.map((entry) => ({ ...entry, type: "blob" })), true);

  if (!repo.exists) {
    els.treePanel.innerHTML = `<div class="empty">Repository is not initialized.</div>`;
  } else if (!repo.tree.length) {
    els.treePanel.innerHTML = `<div class="empty">No committed files yet.</div>`;
  }
}

function renderFilePicker(files) {
  els.fileSelect.innerHTML = "";
  files.forEach((path) => {
    const option = document.createElement("option");
    option.value = path;
    option.textContent = path;
    els.fileSelect.appendChild(option);
  });
}

function renderCommits(commits) {
  els.commitList.innerHTML = "";
  if (!commits.length) {
    els.commitList.innerHTML = `<div class="empty">No commits yet.</div>`;
    return;
  }
  commits.forEach((commit) => {
    const button = document.createElement("button");
    button.className = "commit";
    button.innerHTML = `
      <strong>${escapeHtml(commit.message || "(no message)")}</strong>
      <span>${commit.short}</span>
    `;
    button.title = commit.sha1;
    els.commitList.appendChild(button);
  });
}

function renderRows(container, rows, staged) {
  container.innerHTML = "";
  if (!rows.length) {
    container.innerHTML = `<div class="empty">${staged ? "No staged files." : "No files to show."}</div>`;
    return;
  }

  rows.forEach((row) => {
    const item = document.createElement("div");
    item.className = `row ${row.type === "blob" ? "file" : ""}`;
    item.innerHTML = `
      <span class="type">${iconFor(row.type)}</span>
      <span class="path">${escapeHtml(row.path || row.name)}</span>
      <code class="meta">${escapeHtml(row.short || "")}</code>
      <span class="meta mode">${escapeHtml(row.mode || "")}</span>
    `;
    if (row.type === "blob") {
      item.addEventListener("click", () => loadPreview(row.path));
    }
    container.appendChild(item);
  });
}

async function loadPreview(path) {
  try {
    const payload = await api(`/api/file?path=${encodeURIComponent(path)}`);
    els.previewMeta.textContent = `${basename(path)} · ${payload.size} bytes`;
    els.previewContent.textContent = payload.content || "";
    els.previewEmpty.classList.add("hidden");
    els.previewContent.classList.remove("hidden");
  } catch (error) {
    showToast(error.message);
  }
}

async function refresh() {
  const payload = await api("/api/repo");
  renderRepo(payload.data);
}

async function postAction(path, body, success) {
  try {
    const payload = await api(path, {
      method: "POST",
      body: JSON.stringify(body),
    });
    renderRepo(payload.data);
    showToast(payload.output || success);
  } catch (error) {
    showToast(error.message);
  }
}

function selectedFiles() {
  return Array.from(els.fileSelect.selectedOptions).map((option) => option.value);
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

els.initButton.addEventListener("click", () => postAction("/api/init", {}, "Repository initialized"));

els.addButton.addEventListener("click", () => {
  postAction("/api/add", { paths: selectedFiles() }, "Files added");
});

els.commitButton.addEventListener("click", () => {
  const message = els.messageInput.value.trim();
  postAction(
    "/api/commit",
    { message, author: "Tiny Git UI <tiny-git-ui@example.com>" },
    "Committed"
  );
  els.messageInput.value = "";
});

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    state.activeTab = tab.dataset.tab;
    document.querySelectorAll(".tab").forEach((item) => item.classList.remove("active"));
    tab.classList.add("active");
    els.treePanel.classList.toggle("hidden", state.activeTab !== "tree");
    els.indexPanel.classList.toggle("hidden", state.activeTab !== "index");
  });
});

refresh().catch((error) => showToast(error.message));
