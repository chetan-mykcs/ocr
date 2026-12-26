(() => {
  "use strict";

  const API_BASE = "/api/v1";
  const PROCESSING_STATUSES = new Set([
    "uploaded", "validating", "queued", "extracting",
    "ocr_processing", "normalizing", "indexing"
  ]);

  const state = {
    workspaces: [],
    activeWorkspaceId: null,
    documents: [],
    selectedDocIds: new Set(),
    activeViewerDocId: null,
    activeQueryId: null,
    activeQueryResult: null,
    pollTimer: null,
  };

  // DOM refs
  const el = (id) => document.getElementById(id);

  function escapeHtml(value) {
    const str = value === null || value === undefined ? "" : String(value);
    return str
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatDuration(ms) {
    if (ms === null || ms === undefined || Number.isNaN(Number(ms))) return "";
    const secs = Number(ms) / 1000;
    if (secs < 1) return `${Math.round(Number(ms))}ms`;
    if (secs < 60) return `${secs.toFixed(1)}s`;
    const mins = Math.floor(secs / 60);
    const rem = Math.round(secs % 60);
    return `${mins}m ${rem}s`;
  }

  function parsePageNumbers(raw) {
    const s = (raw || "").trim();
    if (!s) return null;
    const pages = new Set();
    for (const part of s.split(",")) {
      const token = part.trim();
      if (!token) continue;
      const rangeMatch = token.match(/^(\d+)\s*-\s*(\d+)$/);
      if (rangeMatch) {
        const a = parseInt(rangeMatch[1], 10);
        const b = parseInt(rangeMatch[2], 10);
        if (a < 1 || b < 1 || b < a) {
          throw new Error(`Invalid page range: "${token}". Use positive ascending numbers (e.g. 1-3).`);
        }
        for (let p = a; p <= b; p += 1) {
          pages.add(p);
          if (pages.size > 200) throw new Error("Maximum 200 pages can be selected at once.");
        }
      } else if (/^\d+$/.test(token)) {
        const p = parseInt(token, 10);
        if (p < 1) throw new Error("Page numbers must be >= 1.");
        pages.add(p);
      } else {
        throw new Error(`Invalid page filter: "${token}". Use formats like 5 or 1,3-5.`);
      }
    }
    return pages.size > 0 ? Array.from(pages).sort((a, b) => a - b) : null;
  }

  function formatBytes(bytes) {
    if (!bytes && bytes !== 0) return "-";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function showNotice(targetId, message, kind = "info") {
    const node = el(targetId);
    if (!node) return;
    if (!message) {
      node.classList.add("hidden");
      node.textContent = "";
      return;
    }
    node.textContent = message;
    node.className = "inline-notice";
    if (kind === "error") node.classList.add("error");
    if (kind === "success") node.classList.add("success");
  }

  function statusBadgeClass(status) {
    if (status === "completed") return "badge-completed";
    if (status === "completed_with_warnings") return "badge-completed_with_warnings";
    if (status === "failed") return "badge-failed";
    if (PROCESSING_STATUSES.has(status)) return "badge-active";
    return "badge-neutral";
  }

  async function apiFetch(path, options = {}) {
    const resp = await fetch(`${API_BASE}${path}`, options);
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const data = await resp.json();
        if (Array.isArray(data.detail)) {
          detail = data.detail
            .map((e) => `${e.loc ? e.loc.join(".") + ": " : ""}${e.msg || JSON.stringify(e)}`)
            .join("; ");
        } else if (data.detail && typeof data.detail === "object") {
          detail = JSON.stringify(data.detail);
        } else if (data.detail) {
          detail = String(data.detail);
        } else if (data.error) {
          detail = typeof data.error === "object" ? JSON.stringify(data.error) : String(data.error);
        } else {
          detail = JSON.stringify(data);
        }
      } catch (_) {
        // ignore JSON parse failure
      }
      throw new Error(detail);
    }
    const contentType = resp.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      return resp.json();
    }
    return resp.text();
  }

  // Tabs
  function initTabs() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tab;
        document.querySelectorAll(".tab-btn").forEach((b) => {
          b.classList.toggle("active", b === btn);
          b.setAttribute("aria-selected", b === btn ? "true" : "false");
        });
        document.querySelectorAll(".tab-pane").forEach((pane) => {
          pane.classList.toggle("active", pane.id === target);
        });
        if (target === "systemTab") {
          loadSystemCapabilities();
        }
      });
    });
  }

  function switchTab(tabId) {
    const btn = document.querySelector(`.tab-btn[data-tab="${tabId}"]`);
    if (btn) btn.click();
  }

  // System Health & Capabilities
  async function loadSystemCapabilities() {
    const pill = el("systemStatusPill");
    const panel = el("systemPanel");
    try {
      const [health, caps] = await Promise.all([
        apiFetch("/system/health"),
        apiFetch("/system/capabilities"),
      ]);
      pill.textContent = health.status === "ok" ? "Ready (CPU)" : health.status;
      pill.className = `badge ${health.status === "ok" ? "badge-completed" : "badge-completed_with_warnings"}`;

      const ocrList = (caps.ocr_engines || []).map((e) =>
        `<li><strong>${escapeHtml(e.name)}</strong>: ${e.available ? "Available" : "Not installed"}${e.version ? ` (${escapeHtml(e.version)})` : ""}</li>`
      ).join("") || "<li>None reported</li>";

      const parserList = (caps.parsers || []).map((p) =>
        `<span class="badge badge-neutral">${escapeHtml(p)}</span>`
      ).join(" ");

      const llmText = caps.llm && caps.llm.available
        ? `${caps.llm.model_name || "Local GGUF"}${caps.llm.loaded ? " (loaded)" : " (ready)"}`
        : "Not loaded (Keyword-only mode active)";
      const modeBanner = el("queryModeBanner");
      if (modeBanner && caps.llm && caps.llm.available) {
        modeBanner.innerHTML = `<strong>Local LLM Ready (${escapeHtml(caps.llm.model_name || "GGUF")}):</strong> Complex extraction, JSON-schema, and multi-field prompts run 100% offline on CPU. Short lookups use fast SQLite FTS5 keyword mode.`;
        modeBanner.classList.remove("warning");
      }

      const ramInfo = caps.memory || {};
      const ramText = ramInfo.total_gb
        ? `${ramInfo.available_gb ?? "?"} GB free / ${ramInfo.total_gb} GB total`
        : "Unavailable";

      panel.innerHTML = `
        <div class="kv-grid">
          <div class="kv-card">
            <div class="kv-label">Runtime Mode</div>
            <div class="kv-value">${caps.offline_mode ? "100% Offline" : "Unknown"}</div>
          </div>
          <div class="kv-card">
            <div class="kv-label">Local LLM</div>
            <div class="kv-value">${escapeHtml(llmText)}</div>
          </div>
          <div class="kv-card">
            <div class="kv-label">OCR Worker Pool</div>
            <div class="kv-value">${escapeHtml(caps.worker_concurrency ?? 1)} sequential worker</div>
          </div>
          <div class="kv-card">
            <div class="kv-label">Memory (RAM)</div>
            <div class="kv-value">${escapeHtml(ramText)}</div>
          </div>
        </div>
        <div class="result-card">
          <h4>Offline OCR Engines</h4>
          <ul>${ocrList}</ul>
        </div>
        <div class="result-card">
          <h4>Document Parsers</h4>
          <div style="display:flex;flex-wrap:wrap;gap:6px;">${parserList}</div>
        </div>
        <div class="result-card">
          <h4>Retrieval Mode</h4>
          <p class="muted-text">SQLite FTS5 keyword &amp; exact-match search active. Embeddings: ${caps.embeddings_available ? "Available" : "Disabled (keyword-only fallback)"}.</p>
        </div>
      `;
    } catch (err) {
      pill.textContent = "Backend error";
      pill.className = "badge badge-failed";
      panel.innerHTML = `<div class="inline-notice error">Failed to load capabilities: ${escapeHtml(err.message)}</div>`;
    }
  }

  // Workspaces
  async function loadWorkspaces(selectId = null) {
    try {
      const data = await apiFetch("/workspaces");
      state.workspaces = Array.isArray(data) ? data : (data.workspaces || []);
      const select = el("workspaceSelect");
      if (state.workspaces.length === 0) {
        select.innerHTML = `<option value="">No workspaces yet</option>`;
        state.activeWorkspaceId = null;
        state.documents = [];
        renderDocuments();
        return;
      }

      if (selectId && state.workspaces.some((w) => w.workspace_id === selectId || w.id === selectId)) {
        state.activeWorkspaceId = selectId;
      } else if (!state.activeWorkspaceId || !state.workspaces.some((w) => (w.workspace_id || w.id) === state.activeWorkspaceId)) {
        state.activeWorkspaceId = state.workspaces[0].workspace_id || state.workspaces[0].id;
      }

      select.innerHTML = state.workspaces.map((w) => {
        const id = w.workspace_id || w.id;
        return `<option value="${escapeHtml(id)}" ${id === state.activeWorkspaceId ? "selected" : ""}>${escapeHtml(w.name)}</option>`;
      }).join("");

      await loadDocuments();
    } catch (err) {
      showNotice("uploadStatus", `Error loading workspaces: ${err.message}`, "error");
    }
  }

  async function createWorkspace(name, description) {
    const ws = await apiFetch("/workspaces", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, description }),
    });
    const newId = ws.workspace_id || ws.id;
    await loadWorkspaces(newId);
  }

  async function deleteActiveWorkspace() {
    if (!state.activeWorkspaceId) return;
    const ws = state.workspaces.find((w) => (w.workspace_id || w.id) === state.activeWorkspaceId);
    const label = ws ? ws.name : state.activeWorkspaceId;
    if (!window.confirm(`Delete workspace "${label}" and all its indexed documents?`)) return;
    try {
      await apiFetch(`/workspaces/${encodeURIComponent(state.activeWorkspaceId)}`, { method: "DELETE" });
      state.activeWorkspaceId = null;
      state.selectedDocIds.clear();
      state.activeViewerDocId = null;
      await loadWorkspaces();
    } catch (err) {
      showNotice("uploadStatus", `Delete failed: ${err.message}`, "error");
    }
  }

  // Documents
  async function loadDocuments() {
    if (!state.activeWorkspaceId) {
      state.documents = [];
      renderDocuments();
      return;
    }
    try {
      const data = await apiFetch(`/workspaces/${encodeURIComponent(state.activeWorkspaceId)}/documents`);
      state.documents = Array.isArray(data) ? data : (data.documents || []);
      renderDocuments();
      schedulePollingIfNeeded();
    } catch (err) {
      showNotice("uploadStatus", `Failed to load documents: ${err.message}`, "error");
    }
  }

  function schedulePollingIfNeeded() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
    const anyProcessing = state.documents.some((d) => PROCESSING_STATUSES.has(d.status));
    if (anyProcessing) {
      state.pollTimer = setTimeout(() => loadDocuments(), 1500);
    }
  }

  function renderDocuments() {
    el("docCountBadge").textContent = String(state.documents.length);
    const container = el("documentList");
    if (!state.activeWorkspaceId) {
      container.innerHTML = `<div class="empty-state small">Create or select a workspace to manage documents.</div>`;
      return;
    }
    if (state.documents.length === 0) {
      container.innerHTML = `<div class="empty-state small">No documents yet. Drop files or folders above to ingest locally.</div>`;
      return;
    }

    container.innerHTML = state.documents.map((doc) => {
      const docId = doc.document_id || doc.id;
      const checked = state.selectedDocIds.has(docId) ? "checked" : "";
      const active = state.activeViewerDocId === docId ? "active" : "";
      const fmt = (doc.detected_format || doc.format || "unknown").toUpperCase();
      const pages = doc.page_count ? `${doc.page_count} unit(s)` : "";
      const procTime = formatDuration(doc.processing_time_ms);
      const errHtml = doc.error_message
        ? `<div class="doc-error">${escapeHtml(doc.error_message)}</div>`
        : "";
      return `
        <div class="doc-item ${active}" data-doc-id="${escapeHtml(docId)}">
          <div class="doc-item-top">
            <input type="checkbox" class="doc-check" data-doc-id="${escapeHtml(docId)}" ${checked} aria-label="Select ${escapeHtml(doc.original_filename)}">
            <div class="doc-item-info">
              <div class="doc-name" title="${escapeHtml(doc.original_filename)}">${escapeHtml(doc.original_filename)}</div>
              <div class="doc-meta">${escapeHtml(fmt)} &middot; ${formatBytes(doc.file_size)} ${pages ? `&middot; ${escapeHtml(pages)}` : ""}${procTime ? ` &middot; ${escapeHtml(procTime)}` : ""}</div>
            </div>
          </div>
          <div class="doc-item-bottom">
            <span class="badge ${statusBadgeClass(doc.status)}">${escapeHtml(doc.status)}</span>
            <button type="button" class="btn btn-ghost btn-xs view-doc-btn" data-doc-id="${escapeHtml(docId)}">Inspect</button>
          </div>
          ${errHtml}
        </div>
      `;
    }).join("");

    container.querySelectorAll(".doc-check").forEach((cb) => {
      cb.addEventListener("click", (e) => {
        e.stopPropagation();
        const id = cb.dataset.docId;
        if (cb.checked) state.selectedDocIds.add(id);
        else state.selectedDocIds.delete(id);
        updateSelectAllCheckbox();
      });
    });

    container.querySelectorAll(".view-doc-btn, .doc-item").forEach((node) => {
      node.addEventListener("click", (e) => {
        if (e.target.classList.contains("doc-check")) return;
        const id = node.dataset.docId;
        if (id) openDocumentViewer(id);
      });
    });
  }

  function updateSelectAllCheckbox() {
    const allCb = el("selectAllDocsCheckbox");
    allCb.checked = state.documents.length > 0 && state.selectedDocIds.size === state.documents.length;
  }

  async function uploadFiles(fileList) {
    if (!fileList || fileList.length === 0) return;
    if (!state.activeWorkspaceId) {
      showNotice("uploadStatus", "Please create or select a workspace first.", "error");
      return;
    }
    const formData = new FormData();
    Array.from(fileList).forEach((f) => formData.append("files", f, f.name));
    showNotice("uploadStatus", `Uploading ${fileList.length} file(s)...`, "info");
    try {
      const result = await apiFetch(`/workspaces/${encodeURIComponent(state.activeWorkspaceId)}/documents`, {
        method: "POST",
        body: formData,
      });
      const accepted = (result.documents || []).length;
      const skipped = (result.duplicates || []).length;
      const rejected = (result.rejected || []).length;
      let msg = `Queued ${accepted} file(s).`;
      if (skipped) msg += ` ${skipped} duplicate(s) skipped.`;
      if (rejected) msg += ` ${rejected} rejected.`;
      showNotice("uploadStatus", msg, rejected ? "error" : "success");
      await loadDocuments();
    } catch (err) {
      showNotice("uploadStatus", `Upload failed: ${err.message}`, "error");
    }
  }

  // Document Viewer
  async function openDocumentViewer(docId) {
    state.activeViewerDocId = docId;
    renderDocuments();
    switchTab("viewerTab");

    const header = el("viewerHeader");
    const content = el("viewerContent");
    content.innerHTML = `<div class="empty-state">Loading extracted content...</div>`;

    try {
      const [meta, docContent] = await Promise.all([
        apiFetch(`/documents/${encodeURIComponent(docId)}`),
        apiFetch(`/documents/${encodeURIComponent(docId)}/content`),
      ]);
      header.classList.remove("hidden");
      el("viewerDocTitle").textContent = meta.original_filename || docId;
      const procTime = formatDuration(meta.processing_time_ms);
      el("viewerDocMeta").textContent =
        `Status: ${meta.status} | Format: ${meta.detected_format || meta.format || "unknown"} | Units: ${(docContent.units || []).length}${procTime ? ` | Processed in: ${procTime}` : ""} | SHA-256: ${(meta.sha256 || "").slice(0, 12)}...`;

      const units = docContent.units || [];
      if (units.length === 0) {
        if (PROCESSING_STATUSES.has(meta.status)) {
          content.innerHTML = `<div class="inline-notice">This document is still processing (<strong>${escapeHtml(meta.status)}</strong>). Content will appear once extraction completes.</div>`;
        } else if (meta.status === "failed") {
          content.innerHTML = `<div class="inline-notice error">Processing failed: ${escapeHtml(meta.error_message || "Unknown error")}. Use Reprocess to retry.</div>`;
        } else {
          content.innerHTML = `<div class="empty-state">No extracted text or tables were found in this document.</div>`;
        }
        return;
      }

      content.innerHTML = units.map((unit) => {
        const label = unit.sheet_name
          ? `Sheet: ${unit.sheet_name}`
          : `${unit.unit_type || "Page"} ${unit.page_number ?? ""}`;
        const blocksHtml = (unit.blocks || []).map((b) => {
          const conf = b.confidence !== null && b.confidence !== undefined
            ? `conf: ${(Number(b.confidence) * (Number(b.confidence) <= 1 ? 100 : 1)).toFixed(1)}%`
            : "";
          return `
            <div class="block-item">
              <div class="block-meta">
                <span><strong>${escapeHtml(b.block_type || "block")}</strong></span>
                ${b.source_method ? `<span class="badge badge-neutral">${escapeHtml(b.source_method)}</span>` : ""}
                ${conf ? `<span>${escapeHtml(conf)}</span>` : ""}
                ${b.block_id ? `<span>id: ${escapeHtml(b.block_id)}</span>` : ""}
              </div>
              <div class="block-text">${escapeHtml(b.text || "")}</div>
            </div>
          `;
        }).join("");

        const tablesHtml = (unit.tables || []).map((t) => {
          const rows = t.rows || [];
          const trs = rows.map((row, idx) =>
            `<tr>${row.map((cell) => idx === 0 ? `<th>${escapeHtml(cell)}</th>` : `<td>${escapeHtml(cell)}</td>`).join("")}</tr>`
          ).join("");
          return `
            <div class="data-table-wrap">
              <div class="block-meta"><strong>Table ${escapeHtml(t.table_id || "")}</strong>${t.source_method ? ` <span class="badge badge-neutral">${escapeHtml(t.source_method)}</span>` : ""}</div>
              <table class="data-table">${trs}</table>
            </div>
          `;
        }).join("");

        const usePageBtn = unit.page_number !== null && unit.page_number !== undefined
          ? `<button type="button" class="btn btn-secondary btn-xs use-page-btn" data-page="${escapeHtml(unit.page_number)}" data-doc-id="${escapeHtml(docId)}">Use page in query</button>`
          : "";
        return `
          <div class="unit-card">
            <div class="unit-header">
              <span>${escapeHtml(label)}</span>
              <span style="display:flex;align-items:center;gap:8px;">
                <span>${(unit.blocks || []).length} blocks &middot; ${(unit.tables || []).length} tables</span>
                ${usePageBtn}
              </span>
            </div>
            ${blocksHtml}
            ${tablesHtml}
          </div>
        `;
      }).join("");

      content.querySelectorAll(".use-page-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const pg = btn.dataset.page;
          const targetDocId = btn.dataset.docId;
          state.activeViewerDocId = targetDocId;
          el("scopeSelect").value = "single";
          el("pagesInput").value = pg;
          switchTab("queryTab");
          el("queryInput").focus();
        });
      });
    } catch (err) {
      content.innerHTML = `<div class="inline-notice error">Failed to load document content: ${escapeHtml(err.message)}</div>`;
    }
  }

  async function reprocessActiveDoc() {
    if (!state.activeViewerDocId) return;
    try {
      await apiFetch(`/documents/${encodeURIComponent(state.activeViewerDocId)}/reprocess`, { method: "POST" });
      showNotice("uploadStatus", "Document queued for reprocessing.", "info");
      await loadDocuments();
    } catch (err) {
      showNotice("uploadStatus", `Reprocess failed: ${err.message}`, "error");
    }
  }

  async function deleteActiveDoc() {
    if (!state.activeViewerDocId) return;
    if (!window.confirm("Delete this document and all extracted data?")) return;
    try {
      await apiFetch(`/documents/${encodeURIComponent(state.activeViewerDocId)}`, { method: "DELETE" });
      state.selectedDocIds.delete(state.activeViewerDocId);
      state.activeViewerDocId = null;
      el("viewerHeader").classList.add("hidden");
      el("viewerContent").innerHTML = `<div class="empty-state">Document deleted.</div>`;
      await loadDocuments();
    } catch (err) {
      showNotice("uploadStatus", `Delete failed: ${err.message}`, "error");
    }
  }

  // Queries & Evidence
  async function submitQuery(event) {
    event.preventDefault();
    const prompt = el("queryInput").value.trim();
    if (!prompt) {
      showNotice("queryProgress", "Enter a question or extraction prompt.", "error");
      return;
    }
    if (!state.activeWorkspaceId) {
      showNotice("queryProgress", "Create or select a workspace first.", "error");
      return;
    }

    const scope = el("scopeSelect").value;
    const outputFormat = el("formatSelect").value;
    let documentIds = null;
    if (scope === "selected") {
      documentIds = Array.from(state.selectedDocIds);
      if (documentIds.length === 0) {
        showNotice("queryProgress", "Select at least one document in the left pane, or switch scope to 'All workspace docs'.", "error");
        return;
      }
    } else if (scope === "single") {
      if (!state.activeViewerDocId) {
        showNotice("queryProgress", "Inspect a document first, or switch scope to 'All workspace docs'.", "error");
        return;
      }
      documentIds = [state.activeViewerDocId];
    }

    let pageNumbers = null;
    try {
      pageNumbers = parsePageNumbers(el("pagesInput").value);
    } catch (err) {
      showNotice("queryProgress", err.message, "error");
      return;
    }

    el("submitQueryBtn").disabled = true;
    const queryStartedAt = Date.now();
    showNotice("queryProgress", "Generating answer with local offline AI (CPU)... 0s", "info");
    const progressTimer = setInterval(() => {
      const secs = Math.floor((Date.now() - queryStartedAt) / 1000);
      showNotice("queryProgress", `Generating answer with local offline AI (CPU)... ${secs}s`, "info");
    }, 1000);
    try {
      const payload = {
        workspace_id: state.activeWorkspaceId,
        prompt,
        document_ids: documentIds,
        page_numbers: pageNumbers,
        output_format: outputFormat,
      };
      const result = await apiFetch("/queries", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.activeQueryId = result.query_id;
      state.activeQueryResult = result;
      showNotice("queryProgress", "");
      renderQueryResult(result);

      const evData = await apiFetch(`/queries/${encodeURIComponent(result.query_id)}/evidence`);
      renderEvidence(evData.evidence || result.evidence || []);
      el("exportBar").classList.remove("hidden");
    } catch (err) {
      showNotice("queryProgress", `Query failed: ${err.message}`, "error");
    } finally {
      clearInterval(progressTimer);
      el("submitQueryBtn").disabled = false;
    }
  }

  function renderQueryResult(res) {
    const container = el("resultsContainer");
    const modeLabel = res.retrieval_mode || "keyword_only";
    const statusLabel = res.status || "completed";
    const docsSearched = (res.documents_searched || []).length;
    const unprocessed = res.unprocessed_documents || [];

    const unprocessedHtml = unprocessed.length > 0
      ? `<div class="inline-notice" style="margin-bottom:8px;">
           <strong>Not yet processed (${unprocessed.length}):</strong>
           ${unprocessed.map((d) => escapeHtml(`${d.filename} [${d.status}]`)).join(", ")}
           — results reflect only indexed documents.
         </div>`
      : "";

    const llmJson = res.structured_output && res.structured_output.llm_json !== undefined
      ? res.structured_output.llm_json
      : null;
    const isJsonDisplay =
      llmJson !== null ||
      (res.structured_output && (res.output_format === "json" || el("formatSelect").value === "json"));
    const bodyHtml = isJsonDisplay
      ? `<pre class="result-pre">${escapeHtml(JSON.stringify(llmJson !== null ? llmJson : res.structured_output, null, 2))}</pre>`
      : `<div class="result-answer">${escapeHtml(res.answer || "No matching content found.")}</div>`;
    const modeBadgeClass = modeLabel === "local_llm_offline" ? "badge-active" : "badge-neutral";

    const plan = res.query_plan || {};
    const entitiesText = (plan.entities || []).length ? plan.entities.join(", ") : "general";

    const queryTimeStr = formatDuration(res.query_time_ms);
    const pagesList = Array.isArray(res.pages_searched) && res.pages_searched.length > 0
      ? res.pages_searched.join(", ")
      : "";

    container.innerHTML = `
      <div class="result-card">
        <div class="result-meta">
          <span class="badge ${statusBadgeClass(statusLabel)}">${escapeHtml(statusLabel)}</span>
          <span class="badge ${modeBadgeClass}">Mode: ${escapeHtml(modeLabel)}</span>
          <span class="badge badge-neutral">Docs searched: ${docsSearched}</span>
          ${pagesList ? `<span class="badge badge-neutral">Pages: ${escapeHtml(pagesList)}</span>` : ""}
          ${queryTimeStr ? `<span class="badge badge-neutral">Time: ${escapeHtml(queryTimeStr)}</span>` : ""}
          <span class="badge badge-neutral">Intent: ${escapeHtml(plan.intent || "search")}</span>
        </div>
        ${unprocessedHtml}
        ${bodyHtml}
        <div class="plan-summary">
          <strong>Query Plan:</strong> Entities: ${escapeHtml(entitiesText)} &middot;
          Exact terms: ${escapeHtml((plan.exact_terms || []).join(", ") || "none")} &middot;
          Output: ${escapeHtml(plan.output_format || "answer")}
        </div>
      </div>
    `;
  }

  function renderEvidence(evidenceList) {
    el("evidenceCountBadge").textContent = String(evidenceList.length);
    const container = el("evidenceList");
    if (!evidenceList || evidenceList.length === 0) {
      container.innerHTML = `<div class="empty-state small">No supporting evidence citations found for this query.</div>`;
      return;
    }

    container.innerHTML = evidenceList.map((ev, idx) => {
      const loc = ev.page_number !== null && ev.page_number !== undefined
        ? `Page ${ev.page_number}`
        : (ev.sheet_name ? `Sheet ${ev.sheet_name}` : "Document");
      const conf = ev.confidence !== null && ev.confidence !== undefined
        ? `conf ${(Number(ev.confidence) * (Number(ev.confidence) <= 1 ? 100 : 1)).toFixed(1)}%`
        : "";
      return `
        <div class="evidence-card">
          <div class="evidence-card-top">
            <span>#${idx + 1} ${escapeHtml(ev.document_name || ev.document_id || "Document")}</span>
            <span class="badge badge-neutral">${escapeHtml(loc)}</span>
          </div>
          <div class="evidence-snippet">${escapeHtml(ev.text || ev.snippet || "")}</div>
          <div class="evidence-footer">
            ${ev.source_method ? `<span>Method: ${escapeHtml(ev.source_method)}</span>` : ""}
            ${conf ? `<span>${escapeHtml(conf)}</span>` : ""}
            ${ev.block_id ? `<span>Block: ${escapeHtml(ev.block_id)}</span>` : ""}
          </div>
        </div>
      `;
    }).join("");
  }

  async function triggerExport(format) {
    if (!state.activeQueryId) {
      showNotice("exportStatus", "Run a query first before exporting.", "error");
      return;
    }
    showNotice("exportStatus", `Generating ${format.toUpperCase()} export...`, "info");
    try {
      const exp = await apiFetch("/exports", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          query_id: state.activeQueryId,
          format,
        }),
      });
      const downloadUrl = `${API_BASE}/exports/${encodeURIComponent(exp.export_id)}/download`;
      const a = document.createElement("a");
      a.href = downloadUrl;
      a.download = exp.filename || `export.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      showNotice("exportStatus", `Export ready: ${exp.filename || format.toUpperCase()}`, "success");
    } catch (err) {
      showNotice("exportStatus", `Export failed: ${err.message}`, "error");
    }
  }

  // Event wiring
  function bindEvents() {
    el("workspaceSelect").addEventListener("change", (e) => {
      state.activeWorkspaceId = e.target.value || null;
      state.selectedDocIds.clear();
      state.activeViewerDocId = null;
      loadDocuments();
    });

    el("newWorkspaceBtn").addEventListener("click", () => {
      el("workspaceModal").classList.remove("hidden");
      el("wsNameInput").focus();
    });
    el("cancelWsModalBtn").addEventListener("click", () => {
      el("workspaceModal").classList.add("hidden");
    });
    el("workspaceForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = el("wsNameInput").value.trim();
      const desc = el("wsDescInput").value.trim();
      if (!name) return;
      try {
        await createWorkspace(name, desc);
        el("wsNameInput").value = "";
        el("wsDescInput").value = "";
        el("workspaceModal").classList.add("hidden");
      } catch (err) {
        window.alert(`Failed to create workspace: ${err.message}`);
      }
    });

    el("deleteWorkspaceBtn").addEventListener("click", deleteActiveWorkspace);
    el("systemStatusPill").addEventListener("click", () => switchTab("systemTab"));

    // Upload controls
    const dropZone = el("dropZone");
    el("selectFilesBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      el("fileInput").click();
    });
    el("selectFolderBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      el("folderInput").click();
    });
    dropZone.addEventListener("click", () => el("fileInput").click());
    el("fileInput").addEventListener("change", (e) => {
      uploadFiles(e.target.files);
      e.target.value = "";
    });
    el("folderInput").addEventListener("change", (e) => {
      uploadFiles(e.target.files);
      e.target.value = "";
    });
    ["dragenter", "dragover"].forEach((evt) => {
      dropZone.addEventListener(evt, (e) => {
        e.preventDefault();
        dropZone.classList.add("dragover");
      });
    });
    ["dragleave", "drop"].forEach((evt) => {
      dropZone.addEventListener(evt, (e) => {
        e.preventDefault();
        dropZone.classList.remove("dragover");
      });
    });
    dropZone.addEventListener("drop", (e) => {
      if (e.dataTransfer && e.dataTransfer.files) {
        uploadFiles(e.dataTransfer.files);
      }
    });

    el("selectAllDocsCheckbox").addEventListener("change", (e) => {
      if (e.target.checked) {
        state.documents.forEach((d) => state.selectedDocIds.add(d.document_id || d.id));
      } else {
        state.selectedDocIds.clear();
      }
      renderDocuments();
    });
    el("refreshDocsBtn").addEventListener("click", loadDocuments);
    el("reprocessDocBtn").addEventListener("click", reprocessActiveDoc);
    el("deleteDocBtn").addEventListener("click", deleteActiveDoc);
    el("queryForm").addEventListener("submit", submitQuery);

    document.querySelectorAll(".export-btn").forEach((btn) => {
      btn.addEventListener("click", () => triggerExport(btn.dataset.format));
    });
  }

  // Init
  initTabs();
  bindEvents();
  loadSystemCapabilities();
  loadWorkspaces();
})();
