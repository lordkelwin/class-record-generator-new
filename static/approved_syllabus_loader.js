/* ==========================================================================
   USeP CoE — Load Existing Approved Syllabus (Discovery, Preview & Clone UI)
   Self-contained IIFE module exposing window.ApprovedSyllabusLoader.
   Supports Light Mode & Night Mode ([data-theme="dark"]).
   Consumes:
     GET  /api/syllabi/approved-candidates?course_code=...&program_code=...&exclude_course_id=...
     GET  /api/syllabi/approved-candidates/<source_id>/preview
     POST /api/courses/<target_id>/load-approved-syllabus
   ========================================================================== */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.ApprovedSyllabusLoader = api;
  }
  if (root && typeof root === "object") {
    root.ApprovedSyllabusLoader = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (globalScope) {
  "use strict";

  const STYLE_ID = "approved-syllabus-loader-styles";
  const PREVIEW_BACKDROP_ID = "approvedSyllabusPreviewBackdrop";
  const CONFIRM_BACKDROP_ID = "approvedSyllabusConfirmBackdrop";
  const MODAL_BOX_ID = "addCourseApprovedSyllabusBox";
  const MODAL_SELECT_ID = "modalApprovedSyllabusSelect";
  const TOOLBAR_BTN_ID = "btnLoadApprovedSyllabus";
  const PROVENANCE_BANNER_ID = "syllabusProvenanceBanner";
  const DEBOUNCE_MS = 300;
  const EDITABLE_STATUSES = ["draft", "returned"];

  let stylesInjected = false;
  let lastFocusedEl = null;
  let activePreviewAbort = null;
  let activePreviewSeq = 0;
  let activePreviewOpts = null;
  let escKeyHandlerBound = false;

  const modalState = {
    candidates: [],
    selectedId: "",
    mode: "blank",
    courseCode: "",
    programCode: "",
    debounceTimer: null,
    abortCtrl: null,
    reqSeq: 0,
  };

  const toolbarState = {
    courseId: "",
    courseCode: "",
    programCode: "",
    workflow: null,
    isLocked: false,
    candidates: [],
    abortCtrl: null,
    reqSeq: 0,
  };

  function _doc() {
    return typeof document !== "undefined" ? document : null;
  }

  function _esc(val) {
    if (val === null || val === undefined) return "";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function _getCsrfToken() {
    const doc = _doc();
    if (doc) {
      const meta = doc.querySelector('meta[name="csrf-token"]');
      const metaVal = meta && meta.getAttribute("content");
      if (metaVal) return String(metaVal).trim();
    }
    if (globalScope && globalScope.CSRF_TOKEN) {
      return String(globalScope.CSRF_TOKEN).trim();
    }
    return "";
  }

  function _toast(message, type) {
    const t = type || "info";
    if (globalScope && typeof globalScope.showLiveToast === "function") {
      globalScope.showLiveToast(message, t);
      return;
    }
    if (globalScope && typeof globalScope.showToast === "function") {
      globalScope.showToast(message, t);
      return;
    }
    if (typeof console !== "undefined") {
      console.log("[ApprovedSyllabusLoader]", t, message);
    }
  }

  function _clearAutoSaveTimers() {
    try {
      if (globalScope && globalScope.autoSaveTimer) {
        clearTimeout(globalScope.autoSaveTimer);
        globalScope.autoSaveTimer = null;
      }
    } catch (_) {}
    try {
      if (globalScope && typeof globalScope.__clearSyllabusAutoSaveTimers === "function") {
        globalScope.__clearSyllabusAutoSaveTimers();
      }
    } catch (_) {}
  }

  function _candidateId(c) {
    if (!c) return "";
    return String(c.course_id || c.syllabus_id || "").trim();
  }

  function _formatTerm(c) {
    if (!c) return "Approved Term";
    const ay = String(c.academic_year || "").trim();
    const sem = String(c.semester || "").trim();
    if (ay && sem) return `${ay}, ${sem}`;
    if (c.semester_ay) return String(c.semester_ay).trim();
    return ay || sem || "Approved Term";
  }

  function _isOwnCandidate(c) {
    if (!c) return false;
    if (c.is_own === true) return true;
    return String(c.ownership_scope || "").toLowerCase().includes("your");
  }

  function _isEditableWorkflow(workflow, isLocked) {
    if (isLocked) return false;
    if (!workflow) return true;
    if (workflow.is_locked === true || workflow.locked === true) return false;
    const status = String(workflow.status || "draft").trim().toLowerCase();
    return EDITABLE_STATUSES.includes(status);
  }

  function _groupCandidates(candidates) {
    const own = [];
    const program = [];
    (Array.isArray(candidates) ? candidates : []).forEach((c) => {
      if (_isOwnCandidate(c)) own.push(c);
      else program.push(c);
    });
    return { own, program };
  }

  function _formatOptionText(c) {
    const term = _formatTerm(c);
    const author = String(c.author_name || "Faculty").trim();
    const clos = Number.isFinite(Number(c.clo_count)) ? Number(c.clo_count) : 0;
    const asmts = Number.isFinite(Number(c.assessment_count)) ? Number(c.assessment_count) : 0;
    const cqiTag = c.has_cqi_plan ? " \u2022 Has CQI Plan" : "";
    return `${term} — ${author} (${clos} CLO${clos === 1 ? "" : "s"}, ${asmts} Assessment${asmts === 1 ? "" : "s"})${cqiTag}`;
  }

  function _renderGroupedOptions(candidates, selectedId) {
    const { own, program } = _groupCandidates(candidates);
    const buildOpt = (c) => {
      const id = _candidateId(c);
      const sel = id === selectedId ? " selected" : "";
      return `<option value="${_esc(id)}"${sel}>${_esc(_formatOptionText(c))}</option>`;
    };
    let html = "";
    if (own.length) {
      html += `<optgroup label="Your Approved Syllabi">${own.map(buildOpt).join("")}</optgroup>`;
    }
    if (program.length) {
      html += `<optgroup label="Program Approved Syllabi">${program.map(buildOpt).join("")}</optgroup>`;
    }
    return html;
  }

  function _renderTextOrList(value) {
    if (value === null || value === undefined || value === "") {
      return '<span class="asl-muted">—</span>';
    }
    if (Array.isArray(value)) {
      const clean = value
        .map((item) => {
          if (item === null || item === undefined) return "";
          if (typeof item === "string" || typeof item === "number") return String(item).trim();
          if (typeof item === "object") {
            return String(
              item.text || item.title || item.description || item.policy || item.reference || item.name || item.code || ""
            ).trim();
          }
          return "";
        })
        .filter(Boolean);
      if (!clean.length) return '<span class="asl-muted">—</span>';
      return `<ul class="asl-list">${clean.map((x) => `<li>${_esc(x)}</li>`).join("")}</ul>`;
    }
    return `<div class="asl-preline">${_esc(String(value))}</div>`;
  }

  function injectStylesOnce() {
    const doc = _doc();
    if (!doc || stylesInjected || doc.getElementById(STYLE_ID)) {
      stylesInjected = true;
      return;
    }
    const style = doc.createElement("style");
    style.id = STYLE_ID;
    style.textContent = `
      /* ===== Approved Syllabus Loader (Light Mode Defaults) ===== */
      .asl-modal-box {
        background: #eff6ff;
        border: 1.5px solid #93c5fd;
        border-radius: 10px;
        padding: 12px 14px;
        color: #0f172a;
        font-size: 0.84rem;
      }
      .asl-modal-box-head {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
        margin-bottom: 8px;
        font-weight: 600;
        color: #1e3a8a;
        line-height: 1.35;
      }
      .asl-modal-box-icon {
        font-size: 1.05rem;
        line-height: 1;
      }
      .asl-radio-row {
        display: flex;
        flex-wrap: wrap;
        gap: 14px;
        margin-bottom: 8px;
      }
      .asl-radio-label {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        font-weight: 600;
        font-size: 0.82rem;
        color: #1e293b;
        cursor: pointer;
        user-select: none;
      }
      .asl-radio-label input[type="radio"] {
        accent-color: #1d4ed8;
        cursor: pointer;
        margin: 0;
      }
      .asl-picker-row {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }
      .asl-picker-row select {
        flex: 1 1 260px;
        min-width: 0;
        padding: 7px 10px;
        border-radius: 7px;
        border: 1px solid #cbd5e1;
        background: #ffffff;
        color: #0f172a;
        font-size: 0.82rem;
        font-weight: 500;
      }
      .asl-picker-row select:disabled {
        opacity: 0.65;
        cursor: not-allowed;
        background: #f1f5f9;
      }
      .asl-btn-badge {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        min-width: 19px;
        height: 19px;
        padding: 0 6px;
        margin-left: 6px;
        border-radius: 999px;
        background: #1d4ed8;
        color: #ffffff;
        font-size: 0.72rem;
        font-weight: 700;
        line-height: 1;
      }
      /* Provenance banner */
      .asl-prov-banner {
        display: flex;
        flex-direction: column;
        gap: 8px;
        background: #eff6ff;
        border: 1px solid #93c5fd;
        border-left: 4px solid #1d4ed8;
        border-radius: 10px;
        padding: 10px 14px;
        color: #1e3a8a;
        font-size: 0.84rem;
      }
      .asl-prov-main {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        flex-wrap: wrap;
      }
      .asl-prov-title {
        display: inline-flex;
        align-items: center;
        gap: 8px;
        font-weight: 700;
        color: #1e3a8a;
      }
      .asl-prov-meta {
        font-size: 0.76rem;
        color: #475569;
        font-weight: 500;
      }
      .asl-prov-pills {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
      }
      .asl-advisory-pill {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        padding: 4px 10px;
        border-radius: 999px;
        font-size: 0.75rem;
        font-weight: 600;
        border: 1px solid transparent;
        line-height: 1.3;
      }
      .asl-advisory-pill.is-cqi {
        background: #fef3c7;
        border-color: #fcd34d;
        color: #92400e;
      }
      .asl-advisory-pill.is-drift {
        background: #ffedd5;
        border-color: #fdba74;
        color: #9a3412;
      }
      .asl-advisory-pill.is-info {
        background: #e0f2fe;
        border-color: #7dd3fc;
        color: #075985;
      }
      /* Portal modal backdrop */
      .asl-portal-backdrop {
        position: fixed;
        inset: 0;
        display: flex;
        align-items: center;
        justify-content: center;
        padding: 1rem;
        z-index: 10050;
        background: rgba(15, 23, 42, 0.62);
        backdrop-filter: blur(2px);
      }
      .asl-portal-backdrop.asl-confirm-backdrop {
        z-index: 10060;
      }
      .asl-dialog {
        width: min(1040px, 95vw);
        max-height: 90dvh;
        display: flex;
        flex-direction: column;
        overflow: hidden;
        background: #ffffff;
        color: #0f172a;
        border: 1px solid #cbd5e1;
        border-radius: 14px;
        box-shadow: 0 24px 64px rgba(15, 23, 42, 0.35);
      }
      .asl-dialog.asl-dialog-sm {
        width: min(490px, 94vw);
      }
      .asl-dialog-header {
        flex: 0 0 auto;
        display: flex;
        align-items: flex-start;
        justify-content: space-between;
        gap: 12px;
        padding: 14px 18px;
        background: #f8fafc;
        border-bottom: 1px solid #e2e8f0;
      }
      .asl-dialog-title-wrap {
        min-width: 0;
        flex: 1 1 auto;
      }
      .asl-dialog-title {
        margin: 0;
        font-size: 1.05rem;
        font-weight: 800;
        color: #0f172a;
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }
      .asl-dialog-sub {
        margin: 4px 0 0;
        font-size: 0.8rem;
        color: #475569;
      }
      .asl-header-switcher {
        margin-top: 8px;
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }
      .asl-header-switcher label {
        font-size: 0.76rem;
        font-weight: 700;
        color: #334155;
      }
      .asl-header-switcher select {
        flex: 1 1 280px;
        max-width: 560px;
        padding: 5px 9px;
        border-radius: 7px;
        border: 1px solid #93c5fd;
        background: #ffffff;
        color: #0f172a;
        font-size: 0.8rem;
        font-weight: 600;
      }
      .asl-close-btn {
        flex: 0 0 auto;
        width: 32px;
        height: 32px;
        border-radius: 8px;
        border: 1px solid #cbd5e1;
        background: #ffffff;
        color: #334155;
        font-size: 1.25rem;
        line-height: 1;
        cursor: pointer;
        display: inline-flex;
        align-items: center;
        justify-content: center;
      }
      .asl-close-btn:hover {
        background: #fee2e2;
        border-color: #fca5a5;
        color: #991b1b;
      }
      .asl-dialog-body {
        flex: 1 1 auto;
        min-height: 0;
        overflow-y: auto;
        -webkit-overflow-scrolling: touch;
        padding: 16px 18px;
        display: flex;
        flex-direction: column;
        gap: 14px;
      }
      .asl-dialog-footer {
        flex: 0 0 auto;
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        flex-wrap: wrap;
        padding: 12px 18px;
        background: #f8fafc;
        border-top: 1px solid #e2e8f0;
      }
      .asl-footer-note {
        font-size: 0.76rem;
        color: #64748b;
      }
      .asl-footer-actions {
        display: flex;
        align-items: center;
        gap: 8px;
        margin-left: auto;
      }
      /* Preview sections */
      .asl-section {
        border: 1px solid #e2e8f0;
        border-radius: 10px;
        background: #ffffff;
        overflow: hidden;
      }
      .asl-section-head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        padding: 9px 13px;
        background: #f8fafc;
        border-bottom: 1px solid #e2e8f0;
        font-size: 0.85rem;
        font-weight: 700;
        color: #1e293b;
      }
      .asl-section-count {
        font-size: 0.72rem;
        font-weight: 700;
        padding: 2px 8px;
        border-radius: 999px;
        background: #e2e8f0;
        color: #334155;
      }
      .asl-section-body {
        padding: 11px 13px;
        font-size: 0.82rem;
        color: #1e293b;
        line-height: 1.45;
      }
      .asl-info-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
        gap: 10px;
        margin-bottom: 10px;
      }
      .asl-info-item {
        background: #f8fafc;
        border: 1px solid #e2e8f0;
        border-radius: 7px;
        padding: 7px 9px;
      }
      .asl-info-label {
        font-size: 0.69rem;
        text-transform: uppercase;
        letter-spacing: 0.03em;
        font-weight: 700;
        color: #64748b;
        margin-bottom: 2px;
      }
      .asl-info-val {
        font-size: 0.82rem;
        font-weight: 600;
        color: #0f172a;
      }
      .asl-table-wrap {
        width: 100%;
        overflow-x: auto;
      }
      .asl-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.79rem;
      }
      .asl-table th,
      .asl-table td {
        border: 1px solid #e2e8f0;
        padding: 6px 8px;
        text-align: left;
        vertical-align: top;
      }
      .asl-table th {
        background: #f1f5f9;
        color: #334155;
        font-weight: 700;
        white-space: nowrap;
      }
      .asl-chip {
        display: inline-block;
        padding: 1px 6px;
        margin: 1px 3px 1px 0;
        border-radius: 5px;
        font-size: 0.7rem;
        font-weight: 700;
        background: #e0f2fe;
        color: #075985;
        border: 1px solid #bae6fd;
      }
      .asl-chip.is-pgo { background: #fef2f2; color: #991b1b; border-color: #fecaca; }
      .asl-chip.is-iga { background: #fef3c7; color: #92400e; border-color: #fde68a; }
      .asl-chip.is-cdio { background: #f3e8ff; color: #6b21a8; border-color: #e9d5ff; }
      .asl-chip.is-ied { background: #dcfce7; color: #166534; border-color: #bbf7d0; }
      .asl-chip.is-fa { background: #dbeafe; color: #1e40af; border-color: #bfdbfe; }
      .asl-chip.is-sa { background: #fce7f3; color: #9d174d; border-color: #fbcfe8; }
      .asl-callout {
        border-radius: 9px;
        padding: 10px 12px;
        font-size: 0.8rem;
        border: 1px solid #fcd34d;
        background: #fffbeb;
        color: #78350f;
        line-height: 1.45;
      }
      .asl-callout.is-error {
        border-color: #fca5a5;
        background: #fef2f2;
        color: #991b1b;
      }
      .asl-callout.is-drift {
        border-color: #fdba74;
        background: #fff7ed;
        color: #9a3412;
      }
      .asl-loading {
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        gap: 10px;
        padding: 48px 18px;
        color: #475569;
        text-align: center;
      }
      .asl-spinner {
        width: 30px;
        height: 30px;
        border-radius: 999px;
        border: 3px solid #cbd5e1;
        border-top-color: #1d4ed8;
        animation: asl-spin 0.8s linear infinite;
      }
      @keyframes asl-spin { to { transform: rotate(360deg); } }
      .asl-preline { white-space: pre-wrap; word-break: break-word; }
      .asl-list { margin: 0; padding-left: 18px; }
      .asl-list li { margin-bottom: 3px; }
      .asl-muted { color: #64748b; }
      .asl-rubric-card {
        border: 1px solid #e2e8f0;
        border-radius: 8px;
        padding: 9px 11px;
        background: #f8fafc;
        margin-bottom: 8px;
      }
      .asl-rubric-card:last-child { margin-bottom: 0; }
      .asl-rubric-title { font-weight: 700; color: #0f172a; margin-bottom: 4px; font-size: 0.82rem; }
      .asl-scope-badge {
        font-size: 0.7rem;
        font-weight: 700;
        padding: 2px 8px;
        border-radius: 999px;
        background: #dcfce7;
        color: #166534;
        border: 1px solid #bbf7d0;
      }
      .asl-scope-badge.is-program {
        background: #e0f2fe;
        color: #075985;
        border-color: #bae6fd;
      }

      /* ===== Night Mode ([data-theme="dark"]) ===== */
      [data-theme="dark"] .asl-modal-box {
        background: rgba(30, 58, 138, 0.24);
        border-color: rgba(96, 165, 250, 0.45);
        color: #e2e8f0;
      }
      [data-theme="dark"] .asl-modal-box-head { color: #bfdbfe; }
      [data-theme="dark"] .asl-radio-label { color: #e2e8f0; }
      [data-theme="dark"] .asl-picker-row select {
        background: #0f172a;
        border-color: #475569;
        color: #f8fafc;
      }
      [data-theme="dark"] .asl-picker-row select:disabled {
        background: #1e293b;
        color: #94a3b8;
      }
      [data-theme="dark"] .asl-prov-banner {
        background: rgba(30, 58, 138, 0.28);
        border-color: rgba(96, 165, 250, 0.45);
        border-left-color: #60a5fa;
        color: #dbeafe;
      }
      [data-theme="dark"] .asl-prov-title { color: #bfdbfe; }
      [data-theme="dark"] .asl-prov-meta { color: #cbd5e1; }
      [data-theme="dark"] .asl-advisory-pill.is-cqi {
        background: rgba(217, 119, 6, 0.22);
        border-color: rgba(251, 191, 36, 0.45);
        color: #fde68a;
      }
      [data-theme="dark"] .asl-advisory-pill.is-drift {
        background: rgba(234, 88, 12, 0.22);
        border-color: rgba(251, 146, 60, 0.45);
        color: #fed7aa;
      }
      [data-theme="dark"] .asl-advisory-pill.is-info {
        background: rgba(2, 132, 199, 0.22);
        border-color: rgba(56, 189, 248, 0.45);
        color: #bae6fd;
      }
      [data-theme="dark"] .asl-dialog {
        background: #1e293b;
        color: #f1f5f9;
        border-color: #475569;
      }
      [data-theme="dark"] .asl-dialog-header,
      [data-theme="dark"] .asl-dialog-footer {
        background: #0f172a;
        border-color: #334155;
      }
      [data-theme="dark"] .asl-dialog-title { color: #f8fafc; }
      [data-theme="dark"] .asl-dialog-sub,
      [data-theme="dark"] .asl-footer-note { color: #94a3b8; }
      [data-theme="dark"] .asl-header-switcher label { color: #cbd5e1; }
      [data-theme="dark"] .asl-header-switcher select {
        background: #1e293b;
        border-color: #60a5fa;
        color: #f8fafc;
      }
      [data-theme="dark"] .asl-close-btn {
        background: #1e293b;
        border-color: #475569;
        color: #e2e8f0;
      }
      [data-theme="dark"] .asl-close-btn:hover {
        background: rgba(185, 28, 28, 0.35);
        border-color: #f87171;
        color: #fecaca;
      }
      [data-theme="dark"] .asl-section {
        background: #0f172a;
        border-color: #334155;
      }
      [data-theme="dark"] .asl-section-head {
        background: #162032;
        border-color: #334155;
        color: #f1f5f9;
      }
      [data-theme="dark"] .asl-section-count {
        background: #334155;
        color: #e2e8f0;
      }
      [data-theme="dark"] .asl-section-body { color: #e2e8f0; }
      [data-theme="dark"] .asl-info-item,
      [data-theme="dark"] .asl-rubric-card {
        background: #1e293b;
        border-color: #334155;
      }
      [data-theme="dark"] .asl-info-label { color: #94a3b8; }
      [data-theme="dark"] .asl-info-val,
      [data-theme="dark"] .asl-rubric-title { color: #f8fafc; }
      [data-theme="dark"] .asl-table th,
      [data-theme="dark"] .asl-table td { border-color: #334155; }
      [data-theme="dark"] .asl-table th {
        background: #1e293b;
        color: #cbd5e1;
      }
      [data-theme="dark"] .asl-chip { background: rgba(2, 132, 199, 0.25); color: #bae6fd; border-color: rgba(56, 189, 248, 0.4); }
      [data-theme="dark"] .asl-chip.is-pgo { background: rgba(185, 28, 28, 0.28); color: #fecaca; border-color: rgba(248, 113, 113, 0.4); }
      [data-theme="dark"] .asl-chip.is-iga { background: rgba(217, 119, 6, 0.28); color: #fde68a; border-color: rgba(251, 191, 36, 0.4); }
      [data-theme="dark"] .asl-chip.is-cdio { background: rgba(126, 34, 206, 0.28); color: #e9d5ff; border-color: rgba(192, 132, 252, 0.4); }
      [data-theme="dark"] .asl-chip.is-ied { background: rgba(21, 128, 61, 0.28); color: #bbf7d0; border-color: rgba(74, 222, 128, 0.4); }
      [data-theme="dark"] .asl-chip.is-fa { background: rgba(29, 78, 216, 0.3); color: #bfdbfe; border-color: rgba(96, 165, 250, 0.45); }
      [data-theme="dark"] .asl-chip.is-sa { background: rgba(190, 24, 93, 0.28); color: #fbcfe8; border-color: rgba(244, 114, 182, 0.4); }
      [data-theme="dark"] .asl-callout {
        background: rgba(217, 119, 6, 0.16);
        border-color: rgba(251, 191, 36, 0.45);
        color: #fde68a;
      }
      [data-theme="dark"] .asl-callout.is-error {
        background: rgba(185, 28, 28, 0.2);
        border-color: rgba(248, 113, 113, 0.45);
        color: #fecaca;
      }
      [data-theme="dark"] .asl-callout.is-drift {
        background: rgba(234, 88, 12, 0.2);
        border-color: rgba(251, 146, 60, 0.45);
        color: #fed7aa;
      }
      [data-theme="dark"] .asl-loading,
      [data-theme="dark"] .asl-muted { color: #94a3b8; }
      [data-theme="dark"] .asl-spinner {
        border-color: #334155;
        border-top-color: #60a5fa;
      }
      [data-theme="dark"] .asl-scope-badge {
        background: rgba(21, 128, 61, 0.26);
        color: #bbf7d0;
        border-color: rgba(74, 222, 128, 0.45);
      }
      [data-theme="dark"] .asl-scope-badge.is-program {
        background: rgba(2, 132, 199, 0.26);
        color: #bae6fd;
        border-color: rgba(56, 189, 248, 0.45);
      }
      [data-theme="dark"] .asl-btn-badge {
        background: #3b82f6;
        color: #ffffff;
      }
    `;
    doc.head.appendChild(style);
    stylesInjected = true;
  }

  /* ================= Entry Point A: #newSubjectModal ================= */

  function resetModalBox() {
    if (modalState.debounceTimer) {
      clearTimeout(modalState.debounceTimer);
      modalState.debounceTimer = null;
    }
    if (modalState.abortCtrl) {
      try { modalState.abortCtrl.abort(); } catch (_) {}
      modalState.abortCtrl = null;
    }
    modalState.reqSeq += 1;
    modalState.candidates = [];
    modalState.selectedId = "";
    modalState.mode = "blank";
    modalState.courseCode = "";
    modalState.programCode = "";

    const doc = _doc();
    const box = doc && doc.getElementById(MODAL_BOX_ID);
    if (box) {
      box.style.display = "none";
      box.innerHTML = "";
    }
  }

  function _syncModalBoxUi() {
    const doc = _doc();
    if (!doc) return;
    const box = doc.getElementById(MODAL_BOX_ID);
    if (!box) return;
    const sel = doc.getElementById(MODAL_SELECT_ID);
    if (sel) {
      sel.disabled = modalState.mode !== "load";
      if (modalState.selectedId && sel.value !== modalState.selectedId) {
        sel.value = modalState.selectedId;
      }
    }
    const radios = box.querySelectorAll('input[name="modalApprovedLoadMode"]');
    radios.forEach((r) => {
      r.checked = r.value === modalState.mode;
    });
  }

  function _renderModalBox() {
    const doc = _doc();
    if (!doc) return;
    const box = doc.getElementById(MODAL_BOX_ID);
    if (!box) return;

    const list = modalState.candidates;
    if (!list.length) {
      box.style.display = "none";
      box.innerHTML = "";
      return;
    }
    injectStylesOnce();

    const latest = list[0];
    const latestTerm = _formatTerm(latest);
    const codeLabel = modalState.courseCode || (latest && latest.course_code) || "this course";
    const count = list.length;

    box.style.display = "block";
    box.innerHTML = `
      <div class="asl-modal-box">
        <div class="asl-modal-box-head">
          <span class="asl-modal-box-icon" aria-hidden="true">📚</span>
          <span><strong>${count}</strong> approved syllabus record${count === 1 ? "" : "s"} found for <strong>${_esc(codeLabel)}</strong> (latest: ${_esc(latestTerm)})</span>
        </div>
        <div class="asl-radio-row" role="radiogroup" aria-label="Syllabus starting option">
          <label class="asl-radio-label">
            <input type="radio" name="modalApprovedLoadMode" value="blank"${modalState.mode === "blank" ? " checked" : ""} />
            <span>Start with Blank Syllabus</span>
          </label>
          <label class="asl-radio-label">
            <input type="radio" name="modalApprovedLoadMode" value="load"${modalState.mode === "load" ? " checked" : ""} />
            <span>Load Selected Approved Syllabus</span>
          </label>
        </div>
        <div class="asl-picker-row">
          <select id="${MODAL_SELECT_ID}" aria-label="Select approved syllabus"${modalState.mode === "load" ? "" : " disabled"}>
            ${_renderGroupedOptions(list, modalState.selectedId)}
          </select>
          <button type="button" class="btn btn-outline-primary btn-sm" data-asl-modal-preview="1" style="font-weight:700; white-space:nowrap;">
            👁 Preview
          </button>
        </div>
      </div>
    `;

    box.querySelectorAll('input[name="modalApprovedLoadMode"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        modalState.mode = radio.value === "load" ? "load" : "blank";
        _syncModalBoxUi();
      });
    });

    const sel = doc.getElementById(MODAL_SELECT_ID);
    if (sel) {
      sel.addEventListener("change", () => {
        modalState.selectedId = String(sel.value || "").trim();
      });
    }

    const previewBtn = box.querySelector("[data-asl-modal-preview]");
    if (previewBtn) {
      previewBtn.addEventListener("click", () => {
        const picked = modalState.selectedId || _candidateId(list[0]);
        openPreviewModal({
          candidates: list,
          initialId: picked,
          loadButtonLabel: "Use This Approved Syllabus",
          onLoad: (chosenId) => {
            modalState.selectedId = String(chosenId || "").trim();
            modalState.mode = "load";
            _syncModalBoxUi();
            closePreviewModal();
            _toast("Approved syllabus selected. Click Create Subject & Open to clone it into your new draft.", "info");
          },
        });
      });
    }
  }

  function onModalCourseInput(opts) {
    const o = opts || {};
    const courseCode = String(o.courseCode || "").trim();
    const programCode = String(o.programCode || "").trim();

    if (modalState.debounceTimer) {
      clearTimeout(modalState.debounceTimer);
      modalState.debounceTimer = null;
    }

    if (courseCode.length < 2) {
      resetModalBox();
      return;
    }

    modalState.courseCode = courseCode;
    modalState.programCode = programCode;

    modalState.debounceTimer = setTimeout(async () => {
      if (modalState.abortCtrl) {
        try { modalState.abortCtrl.abort(); } catch (_) {}
      }
      const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
      modalState.abortCtrl = ctrl;
      const seq = ++modalState.reqSeq;

      const params = new URLSearchParams();
      params.set("course_code", courseCode);
      if (programCode) params.set("program_code", programCode);

      try {
        const res = await fetch(`/api/syllabi/approved-candidates?${params.toString()}`, {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store",
          signal: ctrl ? ctrl.signal : undefined,
        });
        if (seq !== modalState.reqSeq) return;
        if (!res.ok) {
          modalState.candidates = [];
          modalState.selectedId = "";
          modalState.mode = "blank";
          _renderModalBox();
          return;
        }
        const data = await res.json().catch(() => ({}));
        if (seq !== modalState.reqSeq) return;
        const candidates = Array.isArray(data.candidates) ? data.candidates : [];
        if (!candidates.length) {
          modalState.candidates = [];
          modalState.selectedId = "";
          modalState.mode = "blank";
          _renderModalBox();
          return;
        }
        const stillExists = candidates.some((c) => _candidateId(c) === modalState.selectedId);
        modalState.candidates = candidates;
        modalState.selectedId = stillExists ? modalState.selectedId : _candidateId(candidates[0]);
        if (!stillExists) modalState.mode = "blank";
        _renderModalBox();
      } catch (err) {
        if (err && err.name === "AbortError") return;
        if (seq !== modalState.reqSeq) return;
        modalState.candidates = [];
        modalState.selectedId = "";
        modalState.mode = "blank";
        _renderModalBox();
      }
    }, DEBOUNCE_MS);
  }

  function getSelectedSourceSyllabusIdForModal() {
    const doc = _doc();
    if (!doc) return "";
    const checked = doc.querySelector('input[name="modalApprovedLoadMode"]:checked');
    if (!checked || checked.value !== "load") return "";
    const sel = doc.getElementById(MODAL_SELECT_ID);
    const val = sel ? String(sel.value || "").trim() : modalState.selectedId;
    return val || "";
  }

  /* ================= Entry Point B: Toolbar Button ================= */

  function _updateToolbarButton() {
    const doc = _doc();
    if (!doc) return;
    const btn = doc.getElementById(TOOLBAR_BTN_ID);
    if (!btn) return;
    injectStylesOnce();

    const editable = _isEditableWorkflow(toolbarState.workflow, toolbarState.isLocked);
    const count = toolbarState.candidates.length;
    if (!toolbarState.courseId || !editable || count === 0) {
      btn.style.display = "none";
      btn.disabled = true;
      btn.innerHTML = "📚 Load Approved Syllabus";
      return;
    }
    btn.style.display = "inline-flex";
    btn.disabled = false;
    btn.innerHTML = `📚 Load Approved Syllabus <span class="asl-btn-badge">${count}</span>`;
    btn.title = `${count} approved syllabus record${count === 1 ? "" : "s"} available to preview and load into this draft.`;
  }

  function syncToolbarLockState(opts) {
    const o = opts || {};
    if ("workflow" in o) toolbarState.workflow = o.workflow || null;
    if ("isLocked" in o) toolbarState.isLocked = Boolean(o.isLocked);
    _updateToolbarButton();
  }

  async function checkForActiveCourse(opts) {
    const o = opts || {};
    const courseId = String(o.courseId || "").trim();
    const courseCode = String(o.courseCode || "").trim();
    const programCode = String(o.programCode || "").trim();
    const workflow = o.workflow || null;
    const isLocked = Boolean(o.isLocked);

    if (toolbarState.abortCtrl) {
      try { toolbarState.abortCtrl.abort(); } catch (_) {}
      toolbarState.abortCtrl = null;
    }
    const seq = ++toolbarState.reqSeq;

    toolbarState.courseId = courseId;
    toolbarState.courseCode = courseCode;
    toolbarState.programCode = programCode;
    toolbarState.workflow = workflow;
    toolbarState.isLocked = isLocked;
    toolbarState.candidates = [];
    _updateToolbarButton();

    if (!courseId || !courseCode || !_isEditableWorkflow(workflow, isLocked)) {
      return;
    }

    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    toolbarState.abortCtrl = ctrl;

    const params = new URLSearchParams();
    params.set("course_code", courseCode);
    if (programCode) params.set("program_code", programCode);
    params.set("exclude_course_id", courseId);

    try {
      const res = await fetch(`/api/syllabi/approved-candidates?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        signal: ctrl ? ctrl.signal : undefined,
      });
      if (seq !== toolbarState.reqSeq) return;
      if (!res.ok) {
        toolbarState.candidates = [];
        _updateToolbarButton();
        return;
      }
      const data = await res.json().catch(() => ({}));
      if (seq !== toolbarState.reqSeq) return;
      toolbarState.candidates = Array.isArray(data.candidates) ? data.candidates : [];
      _updateToolbarButton();
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (seq !== toolbarState.reqSeq) return;
      toolbarState.candidates = [];
      _updateToolbarButton();
    }
  }

  function openToolbarPicker() {
    if (!toolbarState.courseId) return;
    if (!_isEditableWorkflow(toolbarState.workflow, toolbarState.isLocked)) {
      _toast("This syllabus is locked and cannot be replaced.", "warning");
      return;
    }
    if (!toolbarState.candidates.length) {
      _toast("No approved syllabi available for this course.", "info");
      return;
    }
    const targetCourseId = toolbarState.courseId;
    openPreviewModal({
      candidates: toolbarState.candidates,
      initialId: _candidateId(toolbarState.candidates[0]),
      loadButtonLabel: "Load Into This Course",
      onLoad: (sourceId) => {
        closePreviewModal();
        loadIntoCourse(targetCourseId, sourceId, { confirmReplace: false });
      },
    });
  }

  function resetForCourseSwitch() {
    if (toolbarState.abortCtrl) {
      try { toolbarState.abortCtrl.abort(); } catch (_) {}
      toolbarState.abortCtrl = null;
    }
    toolbarState.reqSeq += 1;
    toolbarState.courseId = "";
    toolbarState.courseCode = "";
    toolbarState.programCode = "";
    toolbarState.workflow = null;
    toolbarState.isLocked = false;
    toolbarState.candidates = [];
    _updateToolbarButton();

    const doc = _doc();
    const banner = doc && doc.getElementById(PROVENANCE_BANNER_ID);
    if (banner) {
      banner.style.display = "none";
      banner.innerHTML = "";
    }
    closePreviewModal();
    closeConfirmDialog();
  }

  /* ================= Centered Preview Modal (document.body Portal) ================= */

  function _ensureEscapeHandler() {
    const doc = _doc();
    if (!doc || escKeyHandlerBound) return;
    escKeyHandlerBound = true;
    doc.addEventListener("keydown", (ev) => {
      if (ev.key !== "Escape") return;
      if (doc.getElementById(CONFIRM_BACKDROP_ID)) {
        closeConfirmDialog(false);
        return;
      }
      if (doc.getElementById(PREVIEW_BACKDROP_ID)) {
        closePreviewModal();
      }
    });
  }

  function _restoreBodyScrollIfNoPortal() {
    const doc = _doc();
    if (!doc) return;
    if (!doc.getElementById(PREVIEW_BACKDROP_ID) && !doc.getElementById(CONFIRM_BACKDROP_ID)) {
      doc.body.style.overflow = "";
    }
  }

  function closePreviewModal() {
    if (activePreviewAbort) {
      try { activePreviewAbort.abort(); } catch (_) {}
      activePreviewAbort = null;
    }
    activePreviewSeq += 1;
    activePreviewOpts = null;
    const doc = _doc();
    const el = doc && doc.getElementById(PREVIEW_BACKDROP_ID);
    if (el && el.parentNode) el.parentNode.removeChild(el);
    _restoreBodyScrollIfNoPortal();
    if (lastFocusedEl && typeof lastFocusedEl.focus === "function") {
      try { lastFocusedEl.focus(); } catch (_) {}
    }
    lastFocusedEl = null;
  }

  function _renderChips(items, cls) {
    if (!items) return "";
    const arr = Array.isArray(items)
      ? items
      : String(items)
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
    return arr
      .filter((x) => x !== null && x !== undefined && String(x).trim() !== "")
      .map((x) => `<span class="asl-chip ${cls || ""}">${_esc(String(x).trim())}</span>`)
      .join("");
  }

  function _formatMappingCell(co, keys) {
    for (let i = 0; i < keys.length; i += 1) {
      const val = co[keys[i]];
      if (val !== undefined && val !== null && val !== "" && (!Array.isArray(val) || val.length > 0)) {
        if (Array.isArray(val)) {
          return val
            .map((v) => (typeof v === "object" && v ? v.code || v.label || v.name || v.id || "" : String(v)))
            .filter(Boolean);
        }
        return val;
      }
    }
    return "";
  }

  function _buildPreviewBodyHtml(preview) {
    const p = preview || {};
    const meta = p.metadata || {};
    const clos = Array.isArray(p.course_outcomes) ? p.course_outcomes : [];
    const activities = Array.isArray(p.syllabus_assessment_activities) ? p.syllabus_assessment_activities : [];
    const categories = Array.isArray(p.categories) ? p.categories : [];
    const lp = Array.isArray(p.learning_plan_table) ? p.learning_plan_table : [];
    const rawTos = p.tos;
    const tosRows = Array.isArray(rawTos)
      ? rawTos
      : rawTos && Array.isArray(rawTos.items)
        ? rawTos.items
        : rawTos && Array.isArray(rawTos.rows)
          ? rawTos.rows
          : [];
    const rubrics = Array.isArray(p.rubrics) ? p.rubrics : [];
    const refs = p.references_table || meta.references || [];
    const policies = p.policies_table || meta.classroom_policies || [];
    const advisories = Array.isArray(p.drift_advisories) ? p.drift_advisories : [];
    const parts = [];

    // 1. CQI & Drift hints
    if (p.has_cqi_plan || p.cqi_hint) {
      const hintText = p.cqi_hint
        ? typeof p.cqi_hint === "string"
          ? p.cqi_hint
          : p.cqi_hint.message || p.cqi_hint.summary || "This approved offering includes a recorded CQI Plan."
        : "This approved offering includes a recorded CQI Plan. Review prior recommendations before submitting this term.";
      parts.push(`<div class="asl-callout">💡 <strong>Prior CQI Plan Available:</strong> ${_esc(hintText)}</div>`);
    }
    advisories.forEach((adv) => {
      if (!adv) return;
      const cls = adv.type === "curriculum_drift" ? "is-drift" : "";
      const title = adv.title || (adv.type === "curriculum_drift" ? "Curriculum Drift Advisory" : "Advisory");
      const msg = adv.message || "";
      parts.push(`<div class="asl-callout ${cls}">⚠️ <strong>${_esc(title)}:</strong> ${_esc(msg)}</div>`);
    });

    // 2. Course Info
    const weightBits = [];
    if (meta.midterm_weight !== undefined && meta.midterm_weight !== null && meta.midterm_weight !== "") {
      weightBits.push(`Midterm: ${meta.midterm_weight}%`);
    }
    if (meta.finals_weight !== undefined && meta.finals_weight !== null && meta.finals_weight !== "") {
      weightBits.push(`Finals: ${meta.finals_weight}%`);
    }
    if (meta.project_weight) weightBits.push(`Project: ${meta.project_weight}%`);
    if (meta.lecture_weight) weightBits.push(`Lecture: ${meta.lecture_weight}%`);
    if (meta.lab_weight) weightBits.push(`Lab: ${meta.lab_weight}%`);
    if (meta.passing_percentage !== undefined && meta.passing_percentage !== null && meta.passing_percentage !== "") {
      weightBits.push(`Passing: ${meta.passing_percentage}%`);
    }

    parts.push(`
      <section class="asl-section">
        <div class="asl-section-head"><span>1. Course Information</span><span class="asl-section-count">${_esc(p.program_code || (p.programs || []).join(", ") || "Course")}</span></div>
        <div class="asl-section-body">
          <div class="asl-info-grid">
            <div class="asl-info-item"><div class="asl-info-label">Course Code</div><div class="asl-info-val">${_esc(p.course_code || "—")}</div></div>
            <div class="asl-info-item"><div class="asl-info-label">Course Title</div><div class="asl-info-val">${_esc(p.course_title || "—")}</div></div>
            <div class="asl-info-item"><div class="asl-info-label">Credit Units / Format</div><div class="asl-info-val">${_esc([meta.credit_units, meta.lec_lab].filter(Boolean).join(" • ") || "—")}</div></div>
            <div class="asl-info-item"><div class="asl-info-label">Year Level</div><div class="asl-info-val">${_esc(meta.year_level || "—")}</div></div>
            <div class="asl-info-item"><div class="asl-info-label">Prerequisites</div><div class="asl-info-val">${_esc(meta.prerequisites || "None")}</div></div>
            <div class="asl-info-item"><div class="asl-info-label">Co-requisites</div><div class="asl-info-val">${_esc(meta.corequisites || "None")}</div></div>
          </div>
          <div style="margin-bottom:8px;"><strong>Course Description:</strong> ${_renderTextOrList(meta.course_description)}</div>
          ${meta.workload_description ? `<div style="margin-bottom:8px;"><strong>Student Workload:</strong> ${_renderTextOrList(meta.workload_description)}</div>` : ""}
          ${meta.passing_grade_conditions ? `<div><strong>Passing Grade Conditions:</strong> ${_renderTextOrList(meta.passing_grade_conditions)}</div>` : ""}
        </div>
      </section>
    `);

    // 3. CLOs
    let cloHtml = '<span class="asl-muted">No Course Learning Outcomes recorded.</span>';
    if (clos.length) {
      cloHtml = `
        <div class="asl-table-wrap">
          <table class="asl-table">
            <thead>
              <tr>
                <th style="width:76px;">CLO</th>
                <th>Outcome Statement</th>
                <th style="width:230px;">PGO / PI / IGA / CDIO / IED</th>
              </tr>
            </thead>
            <tbody>
              ${clos
                .map((co) => {
                  const id = co.co_id || co.code || co.id || "CLO";
                  const desc = co.description || co.statement || co.outcome || "";
                  const pgo = _formatMappingCell(co, ["pgo", "pgos", "pgo_codes", "po"]);
                  const pi = _formatMappingCell(co, ["pi", "pis", "pi_codes", "pgo_pi"]);
                  const iga = _formatMappingCell(co, ["iga", "igas", "iga_codes"]);
                  const cdio = _formatMappingCell(co, ["cdio", "cdios", "cdio_codes"]);
                  const ied = _formatMappingCell(co, ["ied", "ied_level", "level"]);
                  const chips = [
                    _renderChips(pgo, "is-pgo"),
                    _renderChips(pi, ""),
                    _renderChips(iga, "is-iga"),
                    _renderChips(cdio, "is-cdio"),
                    _renderChips(ied, "is-ied"),
                  ]
                    .filter(Boolean)
                    .join(" ");
                  return `<tr><td><strong>${_esc(id)}</strong></td><td>${_esc(desc)}</td><td>${chips || '<span class="asl-muted">—</span>'}</td></tr>`;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      `;
    }
    parts.push(`
      <section class="asl-section">
        <div class="asl-section-head"><span>2. Course Learning Outcomes (CLOs)</span><span class="asl-section-count">${clos.length} CLO${clos.length === 1 ? "" : "s"}</span></div>
        <div class="asl-section-body">${cloHtml}</div>
      </section>
    `);

    // 4. FA/SA Assessment Plan & Grading Weights
    let assessHtml = "";
    if (weightBits.length || meta.grading_system_type || meta.grading_mode) {
      assessHtml += `<div style="margin-bottom:10px; display:flex; flex-wrap:wrap; gap:6px; align-items:center;">
        ${meta.grading_system_type || meta.grading_mode ? `<span class="asl-chip">${_esc(meta.grading_system_type || meta.grading_mode)}</span>` : ""}
        ${weightBits.map((w) => `<span class="asl-chip is-ied">${_esc(w)}</span>`).join("")}
      </div>`;
    }
    if (activities.length) {
      assessHtml += `
        <div class="asl-table-wrap">
          <table class="asl-table">
            <thead>
              <tr>
                <th>Code</th>
                <th>Type</th>
                <th>Assessment Activity / Task</th>
                <th>Term</th>
                <th>Weight / Pts</th>
                <th>CLO(s)</th>
              </tr>
            </thead>
            <tbody>
              ${activities
                .map((a) => {
                  const typ = String(a.assessment_type || a.type || a.category || "").trim();
                  const typCls = typ.toUpperCase().includes("FA") ? "is-fa" : typ.toUpperCase().includes("SA") ? "is-sa" : "";
                  const cloVal = a.clo || a.co_id || a.clos || a.aligned_clos || "";
                  const cloStr = Array.isArray(cloVal) ? cloVal.join(", ") : String(cloVal || "");
                  const wt = a.weight !== undefined && a.weight !== null && a.weight !== ""
                    ? `${a.weight}%`
                    : a.points !== undefined && a.points !== null && a.points !== ""
                      ? `${a.points} pts`
                      : "—";
                  return `<tr>
                    <td><strong>${_esc(a.assessment_code || a.code || "—")}</strong></td>
                    <td>${typ ? `<span class="asl-chip ${typCls}">${_esc(typ)}</span>` : "—"}</td>
                    <td>${_esc(a.title || a.name || a.activity || a.description || "—")}</td>
                    <td>${_esc(a.term || a.period || "—")}</td>
                    <td>${_esc(wt)}</td>
                    <td>${_esc(cloStr || "—")}</td>
                  </tr>`;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      `;
    } else if (categories.length) {
      assessHtml += `
        <div class="asl-table-wrap">
          <table class="asl-table">
            <thead><tr><th>Category</th><th>Weight</th><th>Term</th><th>Items</th></tr></thead>
            <tbody>
              ${categories
                .map((cat) => {
                  const items = Array.isArray(cat.items) ? cat.items : [];
                  return `<tr>
                    <td><strong>${_esc(cat.name || cat.category || "Category")}</strong></td>
                    <td>${_esc(cat.weight !== undefined && cat.weight !== null ? `${cat.weight}%` : "—")}</td>
                    <td>${_esc(cat.term || "—")}</td>
                    <td>${items.length} item${items.length === 1 ? "" : "s"}</td>
                  </tr>`;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      `;
    } else {
      assessHtml += '<span class="asl-muted">No assessment activities recorded.</span>';
    }
    const totalAssessCount = activities.length || categories.reduce((acc, c) => acc + (Array.isArray(c.items) ? c.items.length : 0), 0);
    parts.push(`
      <section class="asl-section">
        <div class="asl-section-head"><span>3. FA / SA Assessment Plan &amp; Grading Weights</span><span class="asl-section-count">${totalAssessCount} item${totalAssessCount === 1 ? "" : "s"}</span></div>
        <div class="asl-section-body">${assessHtml}</div>
      </section>
    `);

    // 5. Learning Plan
    let lpHtml = '<span class="asl-muted">No Learning Plan rows recorded.</span>';
    if (lp.length) {
      lpHtml = `
        <div class="asl-table-wrap">
          <table class="asl-table">
            <thead>
              <tr>
                <th style="width:86px;">Time Frame</th>
                <th>Topics / Content</th>
                <th>CLO / ILO</th>
                <th>TLA</th>
                <th>Assessment</th>
              </tr>
            </thead>
            <tbody>
              ${lp
                .map((row) => `
                  <tr>
                    <td>${_esc(row.time_frame || row.week || "—")}</td>
                    <td class="asl-preline">${_esc(row.topics || row.topic || "—")}</td>
                    <td class="asl-preline">${_esc([row.clo, row.ilo].filter(Boolean).join("\n") || "—")}</td>
                    <td class="asl-preline">${_esc(row.tla || row.teaching_learning_activities || "—")}</td>
                    <td class="asl-preline">${_esc(row.assessment_activities || row.assessment || "—")}</td>
                  </tr>
                `)
                .join("")}
            </tbody>
          </table>
        </div>
      `;
    }
    parts.push(`
      <section class="asl-section">
        <div class="asl-section-head"><span>4. Learning Plan</span><span class="asl-section-count">${lp.length} row${lp.length === 1 ? "" : "s"}</span></div>
        <div class="asl-section-body">${lpHtml}</div>
      </section>
    `);

    // 6. Table of Specifications (TOS)
    let tosHtml = '<span class="asl-muted">No Table of Specifications rows included.</span>';
    if (tosRows.length) {
      tosHtml = `
        <div class="asl-table-wrap">
          <table class="asl-table">
            <thead>
              <tr>
                <th>Topic / Outcome</th>
                <th>Hours</th>
                <th>%</th>
                <th>Items</th>
              </tr>
            </thead>
            <tbody>
              ${tosRows
                .map((r) => `
                  <tr>
                    <td>${_esc(r.topic || r.topics || r.description || r.outcome || r.title || "—")}</td>
                    <td>${_esc(r.hours ?? r.time_hours ?? "—")}</td>
                    <td>${_esc(r.percentage ?? r.weight_pct ?? r.weight ?? "—")}</td>
                    <td>${_esc(r.total_items ?? r.items ?? r.item_count ?? "—")}</td>
                  </tr>
                `)
                .join("")}
            </tbody>
          </table>
        </div>
      `;
    }
    parts.push(`
      <section class="asl-section">
        <div class="asl-section-head"><span>5. Table of Specifications (TOS)</span><span class="asl-section-count">${tosRows.length} row${tosRows.length === 1 ? "" : "s"}</span></div>
        <div class="asl-section-body">${tosHtml}</div>
      </section>
    `);

    // 7. Rubrics
    let rubricHtml = '<span class="asl-muted">No rubrics recorded.</span>';
    if (rubrics.length) {
      rubricHtml = rubrics
        .map((rb) => {
          const criteria = Array.isArray(rb.criteria) ? rb.criteria : [];
          return `
            <div class="asl-rubric-card">
              <div class="asl-rubric-title">${_esc(rb.title || rb.name || rb.rubric_title || "Rubric")}</div>
              ${criteria.length ? `<ul class="asl-list">${criteria.map((cr) => `<li><strong>${_esc(cr.name || cr.criterion || cr.title || "Criterion")}</strong>${cr.weight !== undefined && cr.weight !== null && cr.weight !== "" ? ` (${_esc(cr.weight)}%)` : ""}${cr.description ? ` — ${_esc(cr.description)}` : ""}</li>`).join("")}</ul>` : '<span class="asl-muted">No criteria listed.</span>'}
            </div>
          `;
        })
        .join("");
    }
    parts.push(`
      <section class="asl-section">
        <div class="asl-section-head"><span>6. Rubrics</span><span class="asl-section-count">${rubrics.length} rubric${rubrics.length === 1 ? "" : "s"}</span></div>
        <div class="asl-section-body">${rubricHtml}</div>
      </section>
    `);

    // 8. References & Policies
    parts.push(`
      <section class="asl-section">
        <div class="asl-section-head"><span>7. References &amp; Classroom Policies</span></div>
        <div class="asl-section-body">
          <div style="margin-bottom:10px;"><strong>References:</strong> ${_renderTextOrList(refs)}</div>
          <div><strong>Classroom Policies:</strong> ${_renderTextOrList(policies)}</div>
        </div>
      </section>
    `);

    return parts.join("");
  }

  async function _loadPreviewIntoModal(sourceId) {
    const doc = _doc();
    if (!doc) return;
    const bodyEl = doc.getElementById("aslPreviewBody");
    const subEl = doc.getElementById("aslPreviewSubtitle");
    const loadBtn = doc.getElementById("aslPreviewLoadBtn");
    if (!bodyEl) return;

    if (activePreviewAbort) {
      try { activePreviewAbort.abort(); } catch (_) {}
    }
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    activePreviewAbort = ctrl;
    const seq = ++activePreviewSeq;

    if (loadBtn) loadBtn.disabled = true;
    bodyEl.innerHTML = `
      <div class="asl-loading">
        <div class="asl-spinner" aria-hidden="true"></div>
        <div><strong>Loading approved syllabus preview...</strong></div>
        <div style="font-size:0.78rem;">Fetching sanitized instructional content (read-only).</div>
      </div>
    `;

    try {
      const res = await fetch(`/api/syllabi/approved-candidates/${encodeURIComponent(sourceId)}/preview`, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        signal: ctrl ? ctrl.signal : undefined,
      });
      if (seq !== activePreviewSeq) return;
      const data = await res.json().catch(() => ({}));
      if (seq !== activePreviewSeq) return;
      if (!res.ok) {
        throw new Error(data.error || `Unable to load preview (HTTP ${res.status})`);
      }
      const preview = data.preview || data;
      if (subEl) {
        const own = _isOwnCandidate(preview);
        const badgeCls = own ? "asl-scope-badge" : "asl-scope-badge is-program";
        const scopeTxt = preview.scope_label || preview.ownership_scope || (own ? "Your Syllabus" : "Program Reference");
        const approvedAt = preview.approved_at_pst ? ` • Approved: ${_esc(preview.approved_at_pst)}` : "";
        subEl.innerHTML = `${_esc(preview.course_code || "")}${preview.course_title ? " — " + _esc(preview.course_title) : ""} • ${_esc(_formatTerm(preview))} • Author: ${_esc(preview.author_name || "Faculty")}${approvedAt} <span class="${badgeCls}" style="margin-left:6px;">${_esc(scopeTxt)}</span>`;
      }
      bodyEl.innerHTML = _buildPreviewBodyHtml(preview);
      bodyEl.scrollTop = 0;
      if (loadBtn) {
        loadBtn.disabled = false;
        loadBtn.dataset.sourceId = sourceId;
      }
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (seq !== activePreviewSeq) return;
      const msg = (err && err.message) || "Failed to load syllabus preview.";
      bodyEl.innerHTML = `
        <div class="asl-callout is-error">
          <strong>Preview Unavailable:</strong> ${_esc(msg)}
          <div style="margin-top:10px;">
            <button type="button" class="btn btn-light btn-sm" id="aslPreviewRetryBtn">🔄 Retry</button>
          </div>
        </div>
      `;
      const retry = doc.getElementById("aslPreviewRetryBtn");
      if (retry) retry.addEventListener("click", () => _loadPreviewIntoModal(sourceId));
    }
  }

  function openPreviewModal(opts) {
    const doc = _doc();
    if (!doc) return;
    injectStylesOnce();
    _ensureEscapeHandler();

    const o = opts || {};
    const candidates = Array.isArray(o.candidates) ? o.candidates : [];
    const initialId = String(o.initialId || _candidateId(candidates[0]) || "").trim();
    if (!initialId) return;

    const existing = doc.getElementById(PREVIEW_BACKDROP_ID);
    if (existing && existing.parentNode) existing.parentNode.removeChild(existing);

    lastFocusedEl = doc.activeElement || null;
    activePreviewOpts = { candidates, onLoad: typeof o.onLoad === "function" ? o.onLoad : null };

    const backdrop = doc.createElement("div");
    backdrop.id = PREVIEW_BACKDROP_ID;
    backdrop.className = "asl-portal-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "aslPreviewTitle");

    const switcherHtml =
      candidates.length >= 2
        ? `
          <div class="asl-header-switcher">
            <label for="aslPreviewSwitcher">Compare Revision:</label>
            <select id="aslPreviewSwitcher">
              ${_renderGroupedOptions(candidates, initialId)}
            </select>
          </div>
        `
        : "";

    const loadLabel = o.loadButtonLabel || "Load Into This Course";

    backdrop.innerHTML = `
      <div class="asl-dialog">
        <div class="asl-dialog-header">
          <div class="asl-dialog-title-wrap">
            <h3 id="aslPreviewTitle" class="asl-dialog-title">📚 Approved Syllabus Preview</h3>
            <p id="aslPreviewSubtitle" class="asl-dialog-sub">Read-only snapshot — student rosters, scores, and e-signatures are excluded.</p>
            ${switcherHtml}
          </div>
          <button type="button" class="asl-close-btn" id="aslPreviewCloseX" aria-label="Close preview">&times;</button>
        </div>
        <div id="aslPreviewBody" class="asl-dialog-body"></div>
        <div class="asl-dialog-footer">
          <span class="asl-footer-note">Clones start fresh as a <strong>Draft</strong> — offering identity (section, term, schedule) is preserved.</span>
          <div class="asl-footer-actions">
            <button type="button" class="btn btn-light" id="aslPreviewCancelBtn">Cancel</button>
            <button type="button" class="btn btn-primary" id="aslPreviewLoadBtn" data-source-id="${_esc(initialId)}" disabled>
              ${_esc(loadLabel)}
            </button>
          </div>
        </div>
      </div>
    `;

    doc.body.appendChild(backdrop);
    doc.body.style.overflow = "hidden";

    backdrop.addEventListener("click", (ev) => {
      if (ev.target === backdrop) closePreviewModal();
    });
    const closeX = doc.getElementById("aslPreviewCloseX");
    if (closeX) closeX.addEventListener("click", closePreviewModal);
    const cancelBtn = doc.getElementById("aslPreviewCancelBtn");
    if (cancelBtn) cancelBtn.addEventListener("click", closePreviewModal);

    const switcher = doc.getElementById("aslPreviewSwitcher");
    if (switcher) {
      switcher.addEventListener("change", () => {
        const nextId = String(switcher.value || "").trim();
        if (nextId) _loadPreviewIntoModal(nextId);
      });
    }

    const loadBtn = doc.getElementById("aslPreviewLoadBtn");
    if (loadBtn) {
      loadBtn.addEventListener("click", () => {
        const chosenId = String(loadBtn.dataset.sourceId || initialId).trim();
        if (activePreviewOpts && activePreviewOpts.onLoad && chosenId) {
          activePreviewOpts.onLoad(chosenId);
        }
      });
    }

    if (closeX) {
      try { closeX.focus(); } catch (_) {}
    }
    _loadPreviewIntoModal(initialId);
  }

  /* ================= Confirm Replace Dialog ================= */

  let confirmResolver = null;

  function closeConfirmDialog(result) {
    const doc = _doc();
    const el = doc && doc.getElementById(CONFIRM_BACKDROP_ID);
    if (el && el.parentNode) el.parentNode.removeChild(el);
    _restoreBodyScrollIfNoPortal();
    if (confirmResolver) {
      const fn = confirmResolver;
      confirmResolver = null;
      fn(Boolean(result));
    }
  }

  function _showReplaceConfirmDialog(message) {
    const doc = _doc();
    if (!doc) {
      return Promise.resolve(false);
    }
    injectStylesOnce();
    _ensureEscapeHandler();

    if (doc.getElementById(CONFIRM_BACKDROP_ID)) closeConfirmDialog(false);

    return new Promise((resolve) => {
      confirmResolver = resolve;
      const backdrop = doc.createElement("div");
      backdrop.id = CONFIRM_BACKDROP_ID;
      backdrop.className = "asl-portal-backdrop asl-confirm-backdrop";
      backdrop.setAttribute("role", "alertdialog");
      backdrop.setAttribute("aria-modal", "true");
      backdrop.setAttribute("aria-labelledby", "aslConfirmTitle");

      backdrop.innerHTML = `
        <div class="asl-dialog asl-dialog-sm">
          <div class="asl-dialog-header">
            <div class="asl-dialog-title-wrap">
              <h3 id="aslConfirmTitle" class="asl-dialog-title">⚠️ Replace Current Draft?</h3>
            </div>
            <button type="button" class="asl-close-btn" id="aslConfirmCloseX" aria-label="Cancel">&times;</button>
          </div>
          <div class="asl-dialog-body" style="gap:10px;">
            <p style="margin:0; font-size:0.86rem; line-height:1.5;">
              ${_esc(message || "This draft syllabus already contains edits. Loading the selected approved syllabus will replace the draft instructional content.")}
            </p>
            <div class="asl-callout">
              Your target offering identity (<strong>section, schedule, room, academic term</strong>) stays intact, and workflow restarts cleanly as a <strong>Draft</strong>.
            </div>
          </div>
          <div class="asl-dialog-footer">
            <div class="asl-footer-actions">
              <button type="button" class="btn btn-light" id="aslConfirmCancelBtn">Cancel</button>
              <button type="button" class="btn btn-danger" id="aslConfirmOkBtn" style="font-weight:700;">Replace Current Draft</button>
            </div>
          </div>
        </div>
      `;

      doc.body.appendChild(backdrop);
      doc.body.style.overflow = "hidden";

      backdrop.addEventListener("click", (ev) => {
        if (ev.target === backdrop) closeConfirmDialog(false);
      });
      const cx = doc.getElementById("aslConfirmCloseX");
      const cbtn = doc.getElementById("aslConfirmCancelBtn");
      const ok = doc.getElementById("aslConfirmOkBtn");
      if (cx) cx.addEventListener("click", () => closeConfirmDialog(false));
      if (cbtn) cbtn.addEventListener("click", () => closeConfirmDialog(false));
      if (ok) {
        ok.addEventListener("click", () => closeConfirmDialog(true));
        try { ok.focus(); } catch (_) {}
      }
    });
  }

  /* ================= Load Execution ================= */

  async function loadIntoCourse(targetCourseId, sourceSyllabusId, opts) {
    const targetId = String(targetCourseId || "").trim();
    const sourceId = String(sourceSyllabusId || "").trim();
    const confirmReplace = Boolean(opts && opts.confirmReplace);
    if (!targetId || !sourceId) return null;

    globalScope._isLoadingApprovedSyllabus = true;
    _clearAutoSaveTimers();

    try {
      const headers = { "Content-Type": "application/json" };
      const csrf = _getCsrfToken();
      if (csrf) headers["X-CSRFToken"] = csrf;

      const res = await fetch(`/api/courses/${encodeURIComponent(targetId)}/load-approved-syllabus`, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers,
        body: JSON.stringify({
          source_syllabus_id: sourceId,
          confirm_replace_draft: confirmReplace,
        }),
      });

      const data = await res.json().catch(() => ({}));

      if (res.status === 409 && data && data.requires_confirmation && !confirmReplace) {
        const confirmed = await _showReplaceConfirmDialog(data.error);
        if (!confirmed) return null;
        return await loadIntoCourse(targetId, sourceId, { confirmReplace: true });
      }

      if (res.status === 423) {
        _toast(data.error || "This syllabus is locked and cannot be overwritten.", "warning");
        return null;
      }

      if (!res.ok) {
        throw new Error(data.error || `Failed to load approved syllabus (HTTP ${res.status})`);
      }

      // Invalidate cache & hydrate workspace cleanly
      if (globalScope && typeof globalScope.invalidateCourseCache === "function") {
        try { globalScope.invalidateCourseCache(targetId); } catch (_) {}
      }
      if (globalScope && typeof globalScope.hydrateCourseWorkspace === "function") {
        try { globalScope.hydrateCourseWorkspace(targetId, data); } catch (err) {
          console.error("hydrateCourseWorkspace failed after clone:", err);
        }
      }
      // Refresh/reset AssessmentUploadsManager safely (cloned syllabus starts in Draft)
      if (globalScope && globalScope.AssessmentUploadsManager) {
        const doc = _doc();
        const isUploadsTabActive = Boolean(
          doc && doc.getElementById("tab-assessment-uploads") &&
          doc.getElementById("tab-assessment-uploads").classList.contains("active")
        );
        const wfStatus = String((data.workflow && data.workflow.status) || "draft").toLowerCase();
        try {
          if (typeof globalScope.AssessmentUploadsManager.reset === "function") {
            globalScope.AssessmentUploadsManager.reset();
          }
          if (isUploadsTabActive && wfStatus === "approved" && typeof globalScope.AssessmentUploadsManager.load === "function") {
            globalScope.AssessmentUploadsManager.load(targetId, true);
          }
        } catch (_) {}
      }

      renderProvenanceBanner(data.provenance, data.drift_advisories);
      _toast(
        data.message || "Approved syllabus loaded into draft. Review and submit fresh for this term.",
        "success"
      );
      return data;
    } catch (err) {
      const msg = (err && err.message) || "Could not load approved syllabus.";
      _toast(msg, "error");
      return null;
    } finally {
      globalScope._isLoadingApprovedSyllabus = false;
    }
  }

  /* ================= Provenance Banner & Drift Advisories ================= */

  function renderProvenanceBanner(provenance, advisories) {
    const doc = _doc();
    if (!doc) return;
    const banner = doc.getElementById(PROVENANCE_BANNER_ID);
    if (!banner) return;

    if (!provenance || typeof provenance !== "object" || !Object.keys(provenance).length) {
      banner.style.display = "none";
      banner.innerHTML = "";
      return;
    }

    injectStylesOnce();

    const ay = String(provenance.cloned_from_academic_year || "").trim();
    const sem = String(provenance.cloned_from_semester || "").trim();
    const termLabel = ay && sem ? `${ay}, ${sem}` : (provenance.cloned_from_term || ay || sem || "Previous Term");
    const author = String(provenance.cloned_from_author || "").trim();
    const approvedAt = String(provenance.cloned_from_approved_at_pst || "").trim();
    const scope = String(provenance.cloned_from_ownership_scope || "").trim();

    const metaBits = [];
    if (author) metaBits.push(`Source author: ${author}`);
    if (approvedAt) metaBits.push(`Approved: ${approvedAt}`);
    if (scope) metaBits.push(scope);

    const advList = Array.isArray(advisories) ? advisories : [];
    const pillsHtml = advList
      .filter((a) => a && (a.title || a.message))
      .map((a) => {
        const typ = String(a.type || "").toLowerCase();
        const cls = typ === "prior_cqi_plan" ? "is-cqi" : typ === "curriculum_drift" ? "is-drift" : "is-info";
        const icon = typ === "prior_cqi_plan" ? "💡" : typ === "curriculum_drift" ? "⚠️" : "ℹ️";
        const label = a.title || (typ === "prior_cqi_plan" ? "Prior CQI Plan" : typ === "curriculum_drift" ? "Curriculum Drift" : "Advisory");
        const titleAttr = a.message ? ` title="${_esc(a.message)}"` : "";
        const detail = a.message ? ` — ${a.message}` : "";
        return `<span class="asl-advisory-pill ${cls}"${titleAttr}>${icon} <strong>${_esc(label)}</strong>${_esc(detail)}</span>`;
      })
      .join("");

    banner.style.display = "block";
    banner.innerHTML = `
      <div class="asl-prov-banner">
        <div class="asl-prov-main">
          <div class="asl-prov-title">
            <span aria-hidden="true">📋</span>
            <span>Loaded from Approved Syllabus — ${_esc(termLabel)} &bull; Review &amp; submit fresh for this term</span>
          </div>
          ${metaBits.length ? `<div class="asl-prov-meta">${_esc(metaBits.join(" • "))}</div>` : ""}
        </div>
        ${pillsHtml ? `<div class="asl-prov-pills">${pillsHtml}</div>` : ""}
      </div>
    `;
  }

  return {
    injectStylesOnce,
    onModalCourseInput,
    getSelectedSourceSyllabusIdForModal,
    resetModalBox,
    checkForActiveCourse,
    syncToolbarLockState,
    openToolbarPicker,
    openPreviewModal,
    closePreviewModal,
    loadIntoCourse,
    renderProvenanceBanner,
    resetForCourseSwitch,
  };
});
