/* ==========================================================================
   USeP CoE — Step 5: Assessment Uploads Manager (FA / SA Evidence & Artifacts)
   Self-contained IIFE module exposing window.AssessmentUploadsManager.
   Supports Light Mode & Night Mode ([data-theme="dark"]).
   Consumes:
     GET    /api/courses/<course_id>/assessment-uploads
     POST   /api/courses/<course_id>/assessment-uploads
     GET    /api/courses/<course_id>/assessment-uploads/<upload_id>/file(?download=1)
     DELETE /api/courses/<course_id>/assessment-uploads/<upload_id>
   ========================================================================== */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.AssessmentUploadsManager = api;
  }
  if (root && typeof root === "object") {
    root.AssessmentUploadsManager = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (globalScope) {
  "use strict";

  const ACCEPTED_EXTS = ["pdf", "docx", "xlsx", "pptx", "png", "jpg", "jpeg"];
  const ACCEPT_ATTR = ".pdf,.docx,.xlsx,.pptx,.png,.jpg,.jpeg";
  const MAX_UPLOAD_BYTES = 15 * 1024 * 1024;
  const TERM_ORDER = ["Midterm", "Finals", "Major Assessment"];

  const state = {
    courseId: "",
    slots: [],
    groups: [],
    unlinkedUploads: [],
    stats: {
      total_slots: 0,
      uploaded_slots: 0,
      pending_slots: 0,
      completion_pct: 0,
      total_files: 0
    },
    evidenceIndex: null,
    termFilter: "ALL",
    typeFilter: "ALL",
    loading: false,
    error: null,
    loadSeq: 0,
    stylesInjected: false,
    uploadingSlots: {}, // assessment_key -> { pct, label }
    lastMountEl: null
  };

  function getDoc() {
    if (typeof document !== "undefined" && document) return document;
    if (globalScope && globalScope.document) return globalScope.document;
    return null;
  }

  function getFetch() {
    if (typeof fetch === "function") return fetch;
    if (globalScope && typeof globalScope.fetch === "function") return globalScope.fetch;
    return null;
  }

  function getCsrfToken() {
    if (globalScope && globalScope.CSRF_TOKEN) return String(globalScope.CSRF_TOKEN);
    const doc = getDoc();
    if (doc && typeof doc.querySelector === "function") {
      const meta = doc.querySelector('meta[name="csrf-token"]');
      if (meta && typeof meta.getAttribute === "function") {
        return String(meta.getAttribute("content") || "");
      }
    }
    return "";
  }

  function esc(val) {
    if (globalScope && typeof globalScope.escapeHtml === "function") {
      return globalScope.escapeHtml(val);
    }
    if (val === null || val === undefined) return "";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function toast(msg, type) {
    if (globalScope && typeof globalScope.showLiveToast === "function") {
      globalScope.showLiveToast(msg, type || "info");
    } else if (globalScope && typeof globalScope.showToast === "function") {
      globalScope.showToast(msg, type || "info");
    }
  }

  function formatBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) return "0 B";
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function formatPstFallback(raw) {
    const s = String(raw || "").trim();
    if (!s) return "—";
    if (/PST$/i.test(s)) return s;
    try {
      const normalized = /[zZ]|[+-]\d{2}:?\d{2}$/.test(s)
        ? s
        : (s.indexOf("T") !== -1 ? s + "+08:00" : s);
      const d = new Date(normalized);
      if (isNaN(d.getTime())) return s;
      return d.toLocaleString("en-US", {
        timeZone: "Asia/Manila",
        month: "short",
        day: "numeric",
        year: "numeric",
        hour: "numeric",
        minute: "2-digit",
        hour12: true
      }) + " PST";
    } catch (_) {
      return s;
    }
  }

  function fileIconForName(filename) {
    const ext = String(filename || "").split(".").pop().toLowerCase();
    if (ext === "pdf") return "📕";
    if (ext === "docx") return "📘";
    if (ext === "xlsx") return "📗";
    if (ext === "pptx") return "📙";
    if (ext === "png" || ext === "jpg" || ext === "jpeg") return "🖼️";
    return "📄";
  }

  function normalizeTerm(term, isMajor) {
    const raw = String(term || "").trim();
    if (isMajor || /major/i.test(raw)) return "Major Assessment";
    if (/final/i.test(raw)) return "Finals";
    if (/midterm/i.test(raw)) return "Midterm";
    return raw || "Midterm";
  }

  function normalizeType(aType) {
    return String(aType || "SA").trim().toUpperCase() === "FA" ? "FA" : "SA";
  }

  function resolveMount(mountIdOrEl) {
    if (mountIdOrEl && typeof mountIdOrEl === "object" && "innerHTML" in mountIdOrEl) {
      state.lastMountEl = mountIdOrEl;
      return mountIdOrEl;
    }
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return null;
    const id = String(mountIdOrEl || "assessmentUploadsMount").trim();
    const el = doc.getElementById(id) || state.lastMountEl;
    if (el) state.lastMountEl = el;
    return el;
  }

  function injectStylesOnce() {
    if (state.stylesInjected) return;
    const doc = getDoc();
    if (!doc || !doc.head || typeof doc.createElement !== "function") return;
    if (typeof doc.getElementById === "function" && doc.getElementById("usepAssessmentUploadsStyles")) {
      state.stylesInjected = true;
      return;
    }
    const style = doc.createElement("style");
    style.id = "usepAssessmentUploadsStyles";
    style.textContent = [
      ".au-wrap { display: flex; flex-direction: column; gap: 16px; color: var(--usep-text, #0f172a); }",
      ".au-card { background: var(--usep-surface, #ffffff); border: 1px solid var(--usep-border, #cbd5e1); border-radius: 12px; padding: 16px 18px; box-shadow: var(--usep-shadow-sm, 0 1px 3px rgba(15,23,42,0.06)); }",
      "[data-theme=\"dark\"] .au-card { background: var(--usep-surface, #1e293b); border-color: var(--usep-border, #334155); color: var(--usep-text, #f8fafc); }",
      ".au-kpi-header { display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 14px; }",
      ".au-kpi-title { margin: 0; font-size: 1.12rem; font-weight: 800; color: var(--usep-text, #0f172a); display: flex; align-items: center; gap: 8px; }",
      ".au-kpi-sub { font-size: 0.8rem; color: var(--usep-text-secondary, #475569); margin-top: 3px; }",
      ".au-kpi-metrics { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }",
      ".au-kpi-stat { background: var(--usep-surface-subtle, #f8fafc); border: 1px solid var(--usep-border, #cbd5e1); border-radius: 10px; padding: 8px 14px; min-width: 140px; }",
      "[data-theme=\"dark\"] .au-kpi-stat { background: var(--usep-surface-subtle, #162032); border-color: var(--usep-border, #334155); }",
      ".au-kpi-stat-lbl { font-size: 0.69rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.04em; color: var(--usep-text-secondary, #475569); }",
      ".au-kpi-stat-val { font-size: 1.12rem; font-weight: 800; color: var(--usep-text, #0f172a); font-variant-numeric: tabular-nums; margin-top: 2px; }",
      ".au-progress-track { width: 100%; height: 9px; border-radius: 999px; background: var(--usep-surface-subtle, #e2e8f0); border: 1px solid var(--usep-border, #cbd5e1); overflow: hidden; margin-top: 12px; }",
      "[data-theme=\"dark\"] .au-progress-track { background: #0f172a; border-color: var(--usep-border, #334155); }",
      ".au-progress-fill { height: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--usep-primary, #1d4ed8), var(--usep-teal, #0f766e), var(--usep-success, #15803d)); transition: width 240ms ease; }",
      ".au-toolbar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--usep-border, #cbd5e1); }",
      ".au-filter-group { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }",
      ".au-filter-lbl { font-size: 0.72rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.04em; color: var(--usep-text-secondary, #475569); margin-right: 4px; }",
      ".au-pill-btn { appearance: none; border: 1px solid var(--usep-border, #cbd5e1); background: var(--usep-surface-subtle, #f8fafc); color: var(--usep-text-secondary, #334155); border-radius: 999px; padding: 4px 12px; font-family: inherit; font-size: 0.76rem; font-weight: 700; cursor: pointer; transition: all 140ms ease; }",
      ".au-pill-btn:hover { border-color: var(--usep-primary, #1d4ed8); color: var(--usep-primary, #1d4ed8); }",
      ".au-pill-btn.is-active { background: var(--usep-primary, #1d4ed8); border-color: var(--usep-primary, #1d4ed8); color: #ffffff; }",
      "[data-theme=\"dark\"] .au-pill-btn { background: var(--usep-surface-subtle, #162032); border-color: var(--usep-border, #334155); color: var(--usep-text-secondary, #cbd5e1); }",
      "[data-theme=\"dark\"] .au-pill-btn.is-active { background: var(--usep-primary, #3b82f6); border-color: var(--usep-primary, #60a5fa); color: #ffffff; }",
      ".au-term-section { display: flex; flex-direction: column; gap: 12px; }",
      ".au-term-header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; padding-bottom: 8px; border-bottom: 1.5px solid var(--usep-border, #cbd5e1); }",
      ".au-term-title { margin: 0; font-size: 1rem; font-weight: 800; color: var(--usep-text, #0f172a); }",
      ".au-type-group { display: flex; flex-direction: column; gap: 10px; margin-top: 4px; }",
      ".au-type-header { display: flex; align-items: center; gap: 8px; font-size: 0.82rem; font-weight: 800; color: var(--usep-text-secondary, #334155); }",
      ".au-slot-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(360px, 1fr)); gap: 14px; }",
      "@media (max-width: 720px) { .au-slot-grid { grid-template-columns: 1fr; } }",
      ".au-slot-card { background: var(--usep-surface-subtle, #f8fafc); border: 1px solid var(--usep-border, #cbd5e1); border-radius: 11px; padding: 14px; display: flex; flex-direction: column; gap: 10px; transition: border-color 150ms ease, box-shadow 150ms ease; }",
      ".au-slot-card.is-uploaded { border-left: 4px solid var(--usep-success, #15803d); }",
      ".au-slot-card.is-pending { border-left: 4px solid var(--usep-warning, #d97706); }",
      "[data-theme=\"dark\"] .au-slot-card { background: var(--usep-surface-subtle, #162032); border-color: var(--usep-border, #334155); }",
      ".au-slot-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }",
      ".au-slot-title { font-size: 0.92rem; font-weight: 800; color: var(--usep-text, #0f172a); line-height: 1.3; }",
      ".au-slot-meta { font-size: 0.75rem; color: var(--usep-text-secondary, #475569); margin-top: 2px; }",
      ".au-badge { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px; font-size: 0.69rem; font-weight: 800; border: 1px solid transparent; white-space: nowrap; }",
      ".au-badge--fa { background: #dbeafe; color: #1e40af; border-color: #93c5fd; }",
      "[data-theme=\"dark\"] .au-badge--fa { background: rgba(59, 130, 246, 0.22); color: #93c5fd; border-color: rgba(96, 165, 250, 0.4); }",
      ".au-badge--sa { background: #f3e8ff; color: #6b21a8; border-color: #d8b4fe; }",
      "[data-theme=\"dark\"] .au-badge--sa { background: rgba(168, 85, 247, 0.22); color: #d8b4fe; border-color: rgba(192, 132, 252, 0.4); }",
      ".au-badge--uploaded { background: var(--usep-success-bg, #dcfce7); color: var(--usep-success-dark, #166534); border-color: var(--usep-success-border, #bbf7d0); }",
      "[data-theme=\"dark\"] .au-badge--uploaded { background: rgba(16, 185, 129, 0.2); color: #6ee7b7; border-color: rgba(52, 211, 153, 0.4); }",
      ".au-badge--pending { background: var(--usep-warning-bg, #fef3c7); color: var(--usep-warning-dark, #92400e); border-color: var(--usep-warning-border, #fde68a); }",
      "[data-theme=\"dark\"] .au-badge--pending { background: rgba(245, 158, 11, 0.2); color: #fde68a; border-color: rgba(251, 191, 36, 0.4); }",
      ".au-badge--clo { background: var(--usep-info-bg, #eff6ff); color: var(--usep-info-dark, #1e3a8a); border-color: var(--usep-info-border, #bfdbfe); }",
      "[data-theme=\"dark\"] .au-badge--clo { background: rgba(56, 189, 248, 0.16); color: #bae6fd; border-color: rgba(56, 189, 248, 0.35); }",
      ".au-badge--cdio { background: var(--usep-teal-bg, #ccfbf1); color: var(--usep-teal, #0f766e); border-color: var(--usep-teal-border, #99f6e4); }",
      "[data-theme=\"dark\"] .au-badge--cdio { background: rgba(20, 184, 166, 0.18); color: #5eead4; border-color: rgba(94, 234, 212, 0.36); }",
      ".au-badge--iga { background: var(--usep-surface, #ffffff); color: var(--usep-text-secondary, #334155); border-color: var(--usep-border, #cbd5e1); }",
      "[data-theme=\"dark\"] .au-badge--iga { background: #0f172a; color: #cbd5e1; border-color: #475569; }",
      ".au-tags-row { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }",
      ".au-dropzone { border: 1.5px dashed var(--usep-border-strong, #94a3b8); border-radius: 9px; padding: 11px 12px; text-align: center; background: var(--usep-surface, #ffffff); color: var(--usep-text-secondary, #475569); cursor: pointer; transition: border-color 140ms ease, background 140ms ease; }",
      ".au-dropzone:hover, .au-dropzone.is-dragover { border-color: var(--usep-primary, #1d4ed8); background: var(--usep-info-bg, #eff6ff); color: var(--usep-text, #0f172a); }",
      "[data-theme=\"dark\"] .au-dropzone { background: var(--usep-surface, #1e293b); border-color: #475569; color: var(--usep-text-secondary, #cbd5e1); }",
      "[data-theme=\"dark\"] .au-dropzone:hover, [data-theme=\"dark\"] .au-dropzone.is-dragover { border-color: #60a5fa; background: rgba(59, 130, 246, 0.14); color: #f8fafc; }",
      ".au-slot-progress { background: var(--usep-surface, #ffffff); border: 1px solid var(--usep-border, #cbd5e1); border-radius: 8px; padding: 8px 10px; }",
      "[data-theme=\"dark\"] .au-slot-progress { background: var(--usep-surface, #1e293b); border-color: var(--usep-border, #334155); }",
      ".au-slot-progress-bar-wrap { width: 100%; height: 6px; border-radius: 999px; background: var(--usep-surface-subtle, #e2e8f0); overflow: hidden; margin-top: 5px; }",
      "[data-theme=\"dark\"] .au-slot-progress-bar-wrap { background: #0f172a; }",
      ".au-slot-progress-bar { height: 100%; border-radius: 999px; background: var(--usep-primary, #1d4ed8); transition: width 120ms ease; }",
      ".au-file-list { display: flex; flex-direction: column; gap: 8px; }",
      ".au-file-item { background: var(--usep-surface, #ffffff); border: 1px solid var(--usep-border, #cbd5e1); border-radius: 8px; padding: 9px 11px; display: flex; flex-direction: column; gap: 6px; }",
      "[data-theme=\"dark\"] .au-file-item { background: var(--usep-surface, #1e293b); border-color: var(--usep-border, #334155); }",
      ".au-file-row { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; flex-wrap: wrap; }",
      ".au-file-name { font-size: 0.81rem; font-weight: 700; color: var(--usep-text, #0f172a); word-break: break-word; }",
      ".au-file-meta { font-size: 0.71rem; color: var(--usep-text-secondary, #64748b); }",
      ".au-file-actions { display: flex; gap: 5px; flex-wrap: wrap; align-items: center; }",
      ".au-btn-xs { appearance: none; border: 1px solid var(--usep-border, #cbd5e1); background: var(--usep-surface-subtle, #f8fafc); color: var(--usep-text, #0f172a); border-radius: 6px; padding: 3px 8px; font-family: inherit; font-size: 0.72rem; font-weight: 700; cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 3px; }",
      ".au-btn-xs:hover { border-color: var(--usep-primary, #1d4ed8); color: var(--usep-primary, #1d4ed8); }",
      "[data-theme=\"dark\"] .au-btn-xs { background: var(--usep-surface-subtle, #162032); border-color: #475569; color: #e2e8f0; }",
      ".au-btn-xs--danger { background: var(--usep-danger-bg, #fee2e2); color: var(--usep-danger-dark, #991b1b); border-color: var(--usep-danger-border, #fecaca); }",
      "[data-theme=\"dark\"] .au-btn-xs--danger { background: rgba(244, 63, 94, 0.2); color: #fda4af; border-color: rgba(251, 113, 133, 0.38); }",
      ".au-context-snippet { font-size: 0.73rem; line-height: 1.38; color: var(--usep-text-secondary, #475569); background: var(--usep-surface-subtle, #f8fafc); border: 1px solid var(--usep-border, #cbd5e1); border-radius: 6px; padding: 6px 8px; }",
      "[data-theme=\"dark\"] .au-context-snippet { background: var(--usep-surface-subtle, #162032); border-color: #334155; color: #cbd5e1; }",
      ".au-unlinked-card { border: 1.5px solid var(--usep-warning-border, #fde68a); border-left: 4px solid var(--usep-warning, #d97706); }",
      "[data-theme=\"dark\"] .au-unlinked-card { border-color: rgba(251, 191, 36, 0.38); }"
    ].join("\n");
    doc.head.appendChild(style);
    state.stylesInjected = true;
  }

  function collectAllKnownUploads() {
    const seen = new Set();
    const out = [];
    (state.slots || []).forEach(slot => {
      (slot && Array.isArray(slot.files) ? slot.files : []).forEach(f => {
        if (f && f.upload_id && !seen.has(f.upload_id)) {
          seen.add(f.upload_id);
          out.push(f);
        }
      });
    });
    (state.unlinkedUploads || []).forEach(f => {
      if (f && f.upload_id && !seen.has(f.upload_id)) {
        seen.add(f.upload_id);
        out.push(f);
      }
    });
    return out;
  }

  function recomputeLocalStats(slots, unlinked) {
    const totalSlots = slots.length;
    const uploadedSlots = slots.filter(s => Array.isArray(s.files) && s.files.length > 0).length;
    const pendingSlots = Math.max(0, totalSlots - uploadedSlots);
    const completionPct = totalSlots > 0 ? Math.round((uploadedSlots / totalSlots) * 1000) / 10 : 0;
    const slotFiles = slots.reduce((acc, s) => acc + (Array.isArray(s.files) ? s.files.length : 0), 0);
    const unlinkedCount = Array.isArray(unlinked) ? unlinked.length : 0;
    return {
      total_slots: totalSlots,
      uploaded_slots: uploadedSlots,
      pending_slots: pendingSlots,
      completion_pct: completionPct,
      total_files: slotFiles + unlinkedCount
    };
  }

  function buildSlotsFromBlueprint(bp, knownUploads) {
    const categories = (bp && Array.isArray(bp.categories)) ? bp.categories : [];
    const outcomes = (bp && Array.isArray(bp.course_outcomes)) ? bp.course_outcomes : [];
    const coLookup = {};
    outcomes.forEach(co => {
      if (co && co.co_id) {
        coLookup[String(co.co_id).trim().toUpperCase()] = co;
      }
    });

    const uploads = Array.isArray(knownUploads) ? knownUploads : collectAllKnownUploads();
    const matchedIds = new Set();
    const slots = [];

    categories.forEach((cat, cIdx) => {
      if (!cat) return;
      const catId = String(cat.category_id || `CAT_${cIdx + 1}`).trim();
      const term = normalizeTerm(cat.term, cat.is_major_assessment);
      const aType = normalizeType(cat.assessment_type);
      const aCode = String(cat.assessment_code || "").trim();
      const catName = String(cat.name || aCode || catId).trim();

      (Array.isArray(cat.items) ? cat.items : []).forEach((it, iIdx) => {
        if (!it) return;
        const itemId = String(it.item_id || `ITEM_${iIdx + 1}`).trim();
        const key = `${catId}::${itemId}`;
        const rawClos = String(it.co_id || "")
          .split(/[,;/\s]+/)
          .map(s => s.trim().toUpperCase())
          .filter(Boolean);
        const alignedClos = Array.from(new Set(rawClos));
        const alignedIga = [];
        const igaSet = new Set();
        alignedClos.forEach(cid => {
          const coObj = coLookup[cid];
          if (coObj && Array.isArray(coObj.iga_aligned)) {
            coObj.iga_aligned.forEach(g => {
              const clean = String(g || "").trim().toUpperCase();
              if (clean && !igaSet.has(clean)) {
                igaSet.add(clean);
                alignedIga.push(clean);
              }
            });
          }
        });

        const existingSlot = (state.slots || []).find(s =>
          s.assessment_key === key || (s.category_id === catId && s.item_id === itemId)
        );
        const matchedFiles = uploads.filter(u => {
          if (!u || !u.upload_id) return false;
          if (u.assessment_key === key) return true;
          if (u.category_id && u.item_id && u.category_id === catId && u.item_id === itemId) return true;
          if (!u.category_id && u.item_id && u.item_id === itemId) return true;
          return false;
        });
        matchedFiles.forEach(f => matchedIds.add(f.upload_id));

        slots.push({
          assessment_key: key,
          category_id: catId,
          item_id: itemId,
          assessment_code: aCode,
          assessment_type: aType,
          term: term,
          category_name: catName,
          title: String(it.name || itemId).trim(),
          max_score: Number(it.max_score) || 0,
          weight_pct: Number(it.weight_pct) || 0,
          aligned_clos: alignedClos,
          aligned_cdio: (existingSlot && Array.isArray(existingSlot.aligned_cdio)) ? existingSlot.aligned_cdio : [],
          aligned_iga: alignedIga.length ? alignedIga : ((existingSlot && Array.isArray(existingSlot.aligned_iga)) ? existingSlot.aligned_iga : []),
          status: matchedFiles.length > 0 ? "Uploaded" : "Pending Upload",
          files: matchedFiles,
          file_count: matchedFiles.length
        });
      });
    });

    const unlinked = uploads.filter(u => u && u.upload_id && !matchedIds.has(u.upload_id));
    return { slots, unlinked };
  }

  function applyPayload(data, cid) {
    if (cid) state.courseId = cid;
    state.slots = Array.isArray(data && data.slots) ? data.slots : [];
    state.groups = Array.isArray(data && data.groups) ? data.groups : [];
    state.unlinkedUploads = Array.isArray(data && data.unlinked_uploads) ? data.unlinked_uploads : [];
    state.stats = (data && data.stats) ? data.stats : recomputeLocalStats(state.slots, state.unlinkedUploads);
    state.evidenceIndex = (data && data.evidence_index) ? data.evidence_index : null;
  }

  async function load(courseId, forceRefresh) {
    const cid = courseId || (globalScope && globalScope.currentCourseId) || state.courseId;
    const mount = resolveMount();
    injectStylesOnce();

    if (!cid) {
      state.courseId = "";
      if (mount) {
        mount.innerHTML = `
          <div class="au-card" style="text-align:center; padding:28px; color:var(--usep-text-secondary, #64748b);">
            Select or create a course first to manage Step 5 Assessment Uploads.
          </div>`;
      }
      return null;
    }

    if (!forceRefresh && state.courseId === cid && state.slots.length > 0 && !state.loading && !state.error) {
      render();
      return state;
    }

    const seq = ++state.loadSeq;
    state.courseId = cid;
    state.loading = true;
    state.error = null;

    if (mount && state.slots.length === 0) {
      mount.innerHTML = `
        <div class="au-card" style="text-align:center; padding:32px; color:var(--usep-text-secondary, #475569);">
          <div style="font-size:1.4rem; margin-bottom:6px;">⏳</div>
          <strong>Loading declared assessment upload slots...</strong>
          <div style="font-size:0.78rem; margin-top:4px;">Syncing Step 2 FA/SA items, CLO alignments, and stored evidence files.</div>
        </div>`;
    }

    const fetchFn = getFetch();
    if (!fetchFn) {
      state.loading = false;
      return null;
    }

    try {
      const res = await fetchFn(`/api/courses/${encodeURIComponent(cid)}/assessment-uploads`);
      const data = await res.json().catch(() => ({}));
      if (seq !== state.loadSeq) return null;
      if (globalScope && globalScope.currentCourseId && globalScope.currentCourseId !== cid) return null;
      if (!res.ok) {
        throw new Error((data && data.error) || `HTTP ${res.status}`);
      }
      applyPayload(data, cid);
      state.loading = false;
      render();
      return data;
    } catch (err) {
      if (seq !== state.loadSeq) return null;
      state.loading = false;
      state.error = err && err.message ? err.message : String(err);
      if (mount) {
        mount.innerHTML = `
          <div class="au-card" style="border-color:var(--usep-danger-border, #fecaca); background:var(--usep-danger-bg, #fee2e2); color:var(--usep-danger-dark, #991b1b);">
            <h3 style="margin:0 0 6px;">Failed to Load Assessment Uploads</h3>
            <p style="margin:0 0 12px; font-size:0.84rem;">${esc(state.error)}</p>
            <button type="button" class="btn btn-primary btn-sm" onclick="window.AssessmentUploadsManager.refresh()">🔄 Retry</button>
          </div>`;
      }
      return null;
    }
  }

  function refresh() {
    const cid = (globalScope && globalScope.currentCourseId) || state.courseId;
    return load(cid, true);
  }

  function reset() {
    state.loadSeq += 1;
    state.courseId = "";
    state.slots = [];
    state.groups = [];
    state.unlinkedUploads = [];
    state.stats = {
      total_slots: 0,
      uploaded_slots: 0,
      pending_slots: 0,
      completion_pct: 0,
      total_files: 0
    };
    state.evidenceIndex = null;
    state.termFilter = "ALL";
    state.typeFilter = "ALL";
    state.loading = false;
    state.error = null;
    state.uploadingSlots = {};
    const mount = resolveMount();
    if (mount) {
      mount.innerHTML = "";
    }
  }

  function onBlueprintAssessmentsChanged() {
    const bp = globalScope && globalScope.blueprint;
    if (!bp) return;
    const known = collectAllKnownUploads();
    const rebuilt = buildSlotsFromBlueprint(bp, known);
    state.slots = rebuilt.slots;
    state.unlinkedUploads = rebuilt.unlinked;
    state.stats = recomputeLocalStats(state.slots, state.unlinkedUploads);
    const doc = getDoc();
    const tabEl = doc && doc.getElementById ? doc.getElementById("tab-assessment-uploads") : null;
    if (tabEl && tabEl.classList && tabEl.classList.contains("active")) {
      render();
    }
  }

  function _matchCategoryAndItemIds(catOrId, itemOrId) {
    const catId = typeof catOrId === "object" && catOrId
      ? String(catOrId.category_id || "").trim()
      : String(catOrId || "").trim();
    const itemId = typeof itemOrId === "object" && itemOrId
      ? String(itemOrId.item_id || "").trim()
      : String(itemOrId || "").trim();
    return { catId, itemId };
  }

  function hasUploadsForItem(catOrId, itemOrId) {
    const { catId, itemId } = _matchCategoryAndItemIds(catOrId, itemOrId);
    if (!itemId && !catId) return false;
    const key = (catId && itemId) ? `${catId}::${itemId}` : "";
    const inSlots = (state.slots || []).some(s => {
      const files = Array.isArray(s.files) ? s.files : [];
      if (!files.length) return false;
      if (key && s.assessment_key === key) return true;
      if (catId && itemId && s.category_id === catId && s.item_id === itemId) return true;
      if (!catId && itemId && s.item_id === itemId) return true;
      return files.some(f =>
        (key && f.assessment_key === key) ||
        (catId && itemId && f.category_id === catId && f.item_id === itemId) ||
        (itemId && f.item_id === itemId)
      );
    });
    if (inSlots) return true;
    return (state.unlinkedUploads || []).some(f =>
      (key && f.assessment_key === key) ||
      (catId && itemId && f.category_id === catId && f.item_id === itemId)
    );
  }

  function hasUploadsForCategory(catOrId) {
    const catObj = typeof catOrId === "object" && catOrId ? catOrId : null;
    const catId = catObj ? String(catObj.category_id || "").trim() : String(catOrId || "").trim();
    const itemIds = catObj && Array.isArray(catObj.items)
      ? catObj.items.map(it => String((it && it.item_id) || "").trim()).filter(Boolean)
      : [];

    const inSlots = (state.slots || []).some(s => {
      const files = Array.isArray(s.files) ? s.files : [];
      if (!files.length) return false;
      if (catId && s.category_id === catId) return true;
      if (itemIds.length && itemIds.includes(s.item_id) && (!catId || !s.category_id || s.category_id === catId)) {
        return true;
      }
      return files.some(f => catId && f.category_id === catId);
    });
    if (inSlots) return true;
    return (state.unlinkedUploads || []).some(f => catId && f.category_id === catId);
  }

  function getUploadedCount() {
    if (state.stats && Number.isFinite(Number(state.stats.total_files))) {
      return Number(state.stats.total_files);
    }
    return collectAllKnownUploads().length;
  }

  function setTermFilter(term) {
    state.termFilter = String(term || "ALL");
    render();
  }

  function setTypeFilter(aType) {
    state.typeFilter = String(aType || "ALL").toUpperCase();
    render();
  }

  function validateClientFiles(fileList) {
    const valid = [];
    const errors = [];
    Array.from(fileList || []).forEach(file => {
      if (!file) return;
      const name = String(file.name || "");
      const ext = name.includes(".") ? name.split(".").pop().toLowerCase() : "";
      if (!ACCEPTED_EXTS.includes(ext)) {
        errors.push(`"${name}" has an unsupported file type (.${ext || "unknown"}). Allowed: ${ACCEPTED_EXTS.join(", ").toUpperCase()}.`);
        return;
      }
      if (Number(file.size) > MAX_UPLOAD_BYTES) {
        errors.push(`"${name}" exceeds the 15 MB limit (${formatBytes(file.size)}).`);
        return;
      }
      valid.push(file);
    });
    return { valid, errors };
  }

  function setSlotProgress(assessmentKey, pct, label) {
    if (pct === null) {
      delete state.uploadingSlots[assessmentKey];
    } else {
      state.uploadingSlots[assessmentKey] = {
        pct: Math.max(0, Math.min(100, Math.round(Number(pct) || 0))),
        label: label || "Uploading..."
      };
    }
    const doc = getDoc();
    if (!doc || typeof doc.querySelector !== "function") return;
    const escapedKey = assessmentKey.replace(/["\\]/g, "\\$&");
    const box = doc.querySelector(`[data-au-progress="${escapedKey}"]`);
    if (box) {
      if (pct === null) {
        box.style.display = "none";
      } else {
        box.style.display = "block";
        const bar = box.querySelector(".au-slot-progress-bar");
        const txt = box.querySelector(".au-slot-progress-text");
        if (bar) bar.style.width = `${state.uploadingSlots[assessmentKey].pct}%`;
        if (txt) txt.textContent = `${state.uploadingSlots[assessmentKey].label} (${state.uploadingSlots[assessmentKey].pct}%)`;
      }
    }
  }

  async function uploadFilesForSlot(assessmentKey, categoryId, itemId, fileList, replaceUploadId) {
    const cid = state.courseId || (globalScope && globalScope.currentCourseId);
    if (!cid) {
      toast("Select a course first before uploading assessment files.", "warning");
      return false;
    }
    const { valid, errors } = validateClientFiles(fileList);
    if (errors.length) {
      toast(errors[0], "error");
    }
    if (!valid.length) return false;

    const fd = new FormData();
    valid.forEach(f => fd.append("files", f));
    fd.append("assessment_key", assessmentKey);
    fd.append("category_id", categoryId || "");
    fd.append("item_id", itemId || "");
    if (replaceUploadId) {
      fd.append("replace_upload_id", replaceUploadId);
    }
    const csrf = getCsrfToken();
    if (csrf) fd.append("_csrf", csrf);

    const url = `/api/courses/${encodeURIComponent(cid)}/assessment-uploads`;
    setSlotProgress(assessmentKey, 5, replaceUploadId ? "Replacing file..." : "Uploading file(s)...");

    try {
      let data;
      if (typeof XMLHttpRequest !== "undefined") {
        data = await new Promise((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          xhr.open("POST", url, true);
          if (csrf) {
            xhr.setRequestHeader("X-CSRF-Token", csrf);
          }
          if (xhr.upload) {
            xhr.upload.onprogress = (ev) => {
              if (ev && ev.lengthComputable && ev.total > 0) {
                const pct = Math.min(95, Math.round((ev.loaded / ev.total) * 95));
                setSlotProgress(assessmentKey, pct, "Uploading...");
              }
            };
          }
          xhr.onload = () => {
            let parsed = {};
            try { parsed = JSON.parse(xhr.responseText || "{}"); } catch (_) {}
            if (xhr.status >= 200 && xhr.status < 300) {
              resolve(parsed);
            } else {
              reject(new Error((parsed && parsed.error) || `Upload failed (${xhr.status})`));
            }
          };
          xhr.onerror = () => reject(new Error("Network error during upload."));
          xhr.send(fd);
        });
      } else {
        const fetchFn = getFetch();
        if (!fetchFn) throw new Error("Upload transport unavailable.");
        const headers = csrf ? { "X-CSRF-Token": csrf } : {};
        const res = await fetchFn(url, { method: "POST", body: fd, headers });
        data = await res.json().catch(() => ({}));
        if (!res.ok) {
          throw new Error((data && data.error) || `Upload failed (${res.status})`);
        }
      }

      setSlotProgress(assessmentKey, 100, "Uploaded");
      setSlotProgress(assessmentKey, null);
      if (data && (Array.isArray(data.slots) || data.stats)) {
        applyPayload(data, cid);
        render();
      } else {
        await refresh();
      }
      toast(replaceUploadId ? "✓ Assessment file replaced." : `✓ Uploaded ${valid.length} file(s).`, "success");
      return true;
    } catch (err) {
      setSlotProgress(assessmentKey, null);
      toast(`⚠ ${err && err.message ? err.message : "Upload failed"}`, "error");
      render();
      return false;
    }
  }

  function triggerFilePicker(assessmentKey, categoryId, itemId, replaceUploadId) {
    const doc = getDoc();
    if (!doc || typeof doc.createElement !== "function") return;
    const input = doc.createElement("input");
    input.type = "file";
    input.accept = ACCEPT_ATTR;
    input.multiple = !replaceUploadId;
    input.onchange = () => {
      if (input.files && input.files.length > 0) {
        uploadFilesForSlot(assessmentKey, categoryId, itemId, input.files, replaceUploadId || "");
      }
    };
    input.click();
  }

  function handleSlotFileInput(el, assessmentKey, categoryId, itemId) {
    if (!el || !el.files || !el.files.length) return;
    const files = Array.from(el.files);
    try { el.value = ""; } catch (_) {}
    uploadFilesForSlot(assessmentKey, categoryId, itemId, files, "");
  }

  function handleDrop(ev, el, assessmentKey, categoryId, itemId) {
    if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
    if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
    if (el && el.classList) el.classList.remove("is-dragover");
    const files = ev && ev.dataTransfer && ev.dataTransfer.files ? ev.dataTransfer.files : null;
    if (files && files.length > 0) {
      uploadFilesForSlot(assessmentKey, categoryId, itemId, files, "");
    }
  }

  async function deleteFile(uploadId, filename) {
    const cid = state.courseId || (globalScope && globalScope.currentCourseId);
    if (!cid || !uploadId) return false;
    const confirmFn = globalScope && typeof globalScope.confirm === "function" ? globalScope.confirm : null;
    if (confirmFn && !confirmFn(`Delete "${filename || "this uploaded file"}" from Assessment Uploads?`)) {
      return false;
    }
    const fetchFn = getFetch();
    if (!fetchFn) return false;
    const csrf = getCsrfToken();
    const headers = csrf ? { "X-CSRF-Token": csrf } : {};

    try {
      const res = await fetchFn(
        `/api/courses/${encodeURIComponent(cid)}/assessment-uploads/${encodeURIComponent(uploadId)}`,
        { method: "DELETE", headers }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error((data && data.error) || `Delete failed (${res.status})`);
      }
      if (data && (Array.isArray(data.slots) || data.stats)) {
        applyPayload(data, cid);
        render();
      } else {
        await refresh();
      }
      toast("✓ Assessment file deleted.", "success");
      return true;
    } catch (err) {
      toast(`⚠ ${err && err.message ? err.message : "Delete failed"}`, "error");
      return false;
    }
  }

  function buildFileUrl(uploadId, download) {
    const cid = state.courseId || (globalScope && globalScope.currentCourseId) || "";
    const base = `/api/courses/${encodeURIComponent(cid)}/assessment-uploads/${encodeURIComponent(uploadId)}/file`;
    return download ? `${base}?download=1` : base;
  }

  function renderFileItemHtml(file, slot, allowReplace) {
    const uid = file.upload_id || "";
    const fname = file.filename || "Uploaded File";
    const previewUrl = buildFileUrl(uid, false);
    const downloadUrl = buildFileUrl(uid, true);
    const pstTime = file.uploaded_at_display || formatPstFallback(file.uploaded_at);
    const sizeText = formatBytes(file.file_size);
    const snippet = String(file.context_snippet || file.extracted_context || "").trim();
    const shortSnippet = snippet.length > 220 ? snippet.slice(0, 217).trimEnd() + "..." : snippet;

    return `
      <div class="au-file-item" data-upload-id="${esc(uid)}">
        <div class="au-file-row">
          <div style="min-width:0; flex:1 1 200px;">
            <div class="au-file-name">${fileIconForName(fname)} ${esc(fname)}</div>
            <div class="au-file-meta">
              <span>${esc(sizeText)}</span>
              &bull; <span>${esc(pstTime)}</span>
              ${file.uploaded_by_name ? ` &bull; <span>${esc(file.uploaded_by_name)}</span>` : ""}
            </div>
          </div>
          <div class="au-file-actions">
            <a class="au-btn-xs" href="${esc(previewUrl)}" target="_blank" rel="noopener" title="Preview file in browser">👁️ Preview</a>
            <a class="au-btn-xs" href="${esc(downloadUrl)}" download="${esc(fname)}" title="Download file">⬇️ Download</a>
            ${allowReplace && slot ? `
              <button type="button" class="au-btn-xs" onclick="window.AssessmentUploadsManager.triggerFilePicker('${esc(slot.assessment_key)}', '${esc(slot.category_id || "")}', '${esc(slot.item_id || "")}', '${esc(uid)}')" title="Replace this file">
                ♻️ Replace
              </button>` : ""}
            <button type="button" class="au-btn-xs au-btn-xs--danger" onclick="window.AssessmentUploadsManager.deleteFile('${esc(uid)}', '${esc(fname)}')" title="Delete this file">
              🗑️ Delete
            </button>
          </div>
        </div>
        ${shortSnippet ? `
          <div class="au-context-snippet" title="Extracted document context for CLO / CDIO / CQI synthesis">
            <strong>Context Preview:</strong> ${esc(shortSnippet)}
          </div>` : ""}
      </div>
    `;
  }

  function renderSlotCardHtml(slot) {
    const key = String(slot.assessment_key || "");
    const files = Array.isArray(slot.files) ? slot.files : [];
    const isUploaded = files.length > 0;
    const aType = normalizeType(slot.assessment_type);
    const clos = Array.isArray(slot.aligned_clos) ? slot.aligned_clos : [];
    const cdios = Array.isArray(slot.aligned_cdio) ? slot.aligned_cdio : [];
    const igas = Array.isArray(slot.aligned_iga) ? slot.aligned_iga : [];
    const prog = state.uploadingSlots[key] || null;
    const inputId = `auFileInput_${key.replace(/[^a-zA-Z0-9_-]/g, "_")}`;

    return `
      <div class="au-slot-card ${isUploaded ? "is-uploaded" : "is-pending"}" data-assessment-key="${esc(key)}">
        <div class="au-slot-top">
          <div style="min-width:0;">
            <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-bottom:3px;">
              <span class="au-badge ${aType === "FA" ? "au-badge--fa" : "au-badge--sa"}">${esc(aType)}</span>
              ${slot.assessment_code ? `<span class="au-badge au-badge--iga">${esc(slot.assessment_code)}</span>` : ""}
              <span style="font-size:0.74rem; font-weight:700; color:var(--usep-text-secondary, #475569);">${esc(slot.category_name || "")}</span>
            </div>
            <div class="au-slot-title">${esc(slot.item_id || "")}${slot.title ? ` — ${esc(slot.title)}` : ""}</div>
            <div class="au-slot-meta">
              Max Score: <strong>${esc(slot.max_score ?? 0)} pts</strong>
              &bull; Weight: <strong>${esc(slot.weight_pct ?? 0)}%</strong>
              &bull; Term: <strong>${esc(slot.term || "Midterm")}</strong>
            </div>
          </div>
          <span class="au-badge ${isUploaded ? "au-badge--uploaded" : "au-badge--pending"}">
            ${isUploaded ? `✔ Uploaded (${files.length})` : "Pending Upload"}
          </span>
        </div>

        <div class="au-tags-row">
          ${clos.map(c => `<span class="au-badge au-badge--clo">${esc(c)}</span>`).join("")}
          ${cdios.map(d => `<span class="au-badge au-badge--cdio">CDIO ${esc(d)}</span>`).join("")}
          ${igas.map(g => `<span class="au-badge au-badge--iga">${esc(g)}</span>`).join("")}
          ${(!clos.length && !cdios.length && !igas.length)
            ? `<span style="font-size:0.72rem; color:var(--usep-text-secondary, #64748b); font-style:italic;">No CLO/CDIO/IGA tags mapped yet</span>`
            : ""}
        </div>

        <div class="au-dropzone"
             onclick="document.getElementById('${esc(inputId)}')?.click()"
             ondragover="event.preventDefault(); this.classList.add('is-dragover');"
             ondragleave="this.classList.remove('is-dragover');"
             ondrop="window.AssessmentUploadsManager.handleDrop(event, this, '${esc(key)}', '${esc(slot.category_id || "")}', '${esc(slot.item_id || "")}')">
          <div style="font-size:0.8rem; font-weight:700;">📤 Drag &amp; drop assessment file(s) here or <span style="text-decoration:underline;">browse</span></div>
          <div style="font-size:0.71rem; margin-top:2px;">Accepted: PDF, DOCX, XLSX, PPTX, PNG, JPG (max 15 MB)</div>
          <input id="${esc(inputId)}" type="file" multiple accept="${ACCEPT_ATTR}" style="display:none;"
                 onchange="window.AssessmentUploadsManager.handleSlotFileInput(this, '${esc(key)}', '${esc(slot.category_id || "")}', '${esc(slot.item_id || "")}')" />
        </div>

        <div class="au-slot-progress" data-au-progress="${esc(key)}" style="display:${prog ? "block" : "none"};">
          <div class="au-slot-progress-text" style="font-size:0.73rem; font-weight:700; color:var(--usep-primary, #1d4ed8);">
            ${prog ? `${esc(prog.label)} (${prog.pct}%)` : "Uploading..."}
          </div>
          <div class="au-slot-progress-bar-wrap">
            <div class="au-slot-progress-bar" style="width:${prog ? prog.pct : 0}%;"></div>
          </div>
        </div>

        ${files.length > 0 ? `
          <div class="au-file-list">
            ${files.map(f => renderFileItemHtml(f, slot, true)).join("")}
          </div>` : ""}
      </div>
    `;
  }

  function groupSlotsByTermAndType(slots) {
    const terms = [];
    const seen = new Set();
    TERM_ORDER.forEach(t => {
      if (slots.some(s => normalizeTerm(s.term) === t)) {
        seen.add(t);
        terms.push(t);
      }
    });
    slots.forEach(s => {
      const t = normalizeTerm(s.term);
      if (!seen.has(t)) {
        seen.add(t);
        terms.push(t);
      }
    });
    return terms.map(term => {
      const termSlots = slots.filter(s => normalizeTerm(s.term) === term);
      const faSlots = termSlots.filter(s => normalizeType(s.assessment_type) === "FA");
      const saSlots = termSlots.filter(s => normalizeType(s.assessment_type) === "SA");
      return { term, faSlots, saSlots, total: termSlots.length };
    });
  }

  function render() {
    const mount = resolveMount();
    if (!mount) return;
    injectStylesOnce();

    const slots = Array.isArray(state.slots) ? state.slots : [];
    const unlinked = Array.isArray(state.unlinkedUploads) ? state.unlinkedUploads : [];
    const stats = state.stats || recomputeLocalStats(slots, unlinked);
    const totalSlots = Number(stats.total_slots || slots.length || 0);
    const uploadedSlots = Number(stats.uploaded_slots || 0);
    const totalFiles = Number(stats.total_files || collectAllKnownUploads().length || 0);
    const pct = totalSlots > 0 ? Math.min(100, Math.round((uploadedSlots / totalSlots) * 1000) / 10) : 0;

    const filteredSlots = slots.filter(s => {
      if (state.termFilter !== "ALL" && normalizeTerm(s.term).toLowerCase() !== state.termFilter.toLowerCase()) {
        return false;
      }
      if (state.typeFilter !== "ALL" && normalizeType(s.assessment_type) !== state.typeFilter) {
        return false;
      }
      return true;
    });

    const termGroups = groupSlotsByTermAndType(filteredSlots);
    const hasMajor = slots.some(s => normalizeTerm(s.term) === "Major Assessment");
    const termFilterChoices = ["ALL", "Midterm", "Finals"].concat(hasMajor ? ["Major Assessment"] : []);

    const groupsHtml = termGroups.length > 0
      ? termGroups.map(g => {
          const uploadedInTerm = g.faSlots.concat(g.saSlots).filter(s => (s.files || []).length > 0).length;
          return `
            <div class="au-card au-term-section">
              <div class="au-term-header">
                <h3 class="au-term-title">📚 ${esc(g.term)}</h3>
                <span class="au-badge ${uploadedInTerm === g.total && g.total > 0 ? "au-badge--uploaded" : "au-badge--pending"}">
                  ${uploadedInTerm} / ${g.total} Uploaded
                </span>
              </div>
              ${g.faSlots.length > 0 ? `
                <div class="au-type-group">
                  <div class="au-type-header">
                    <span class="au-badge au-badge--fa">FA</span>
                    <span>FA – Formative Assessment (${g.faSlots.length})</span>
                  </div>
                  <div class="au-slot-grid">${g.faSlots.map(renderSlotCardHtml).join("")}</div>
                </div>` : ""}
              ${g.saSlots.length > 0 ? `
                <div class="au-type-group" style="${g.faSlots.length ? "margin-top:8px;" : ""}">
                  <div class="au-type-header">
                    <span class="au-badge au-badge--sa">SA</span>
                    <span>SA – Summative Assessment (${g.saSlots.length})</span>
                  </div>
                  <div class="au-slot-grid">${g.saSlots.map(renderSlotCardHtml).join("")}</div>
                </div>` : ""}
            </div>
          `;
        }).join("")
      : `
        <div class="au-card" style="text-align:center; padding:28px; color:var(--usep-text-secondary, #64748b);">
          ${slots.length === 0
            ? 'No declared assessment items found in Step 2 (Assessments Setup). Add FA/SA items in Step 2 to generate upload slots automatically.'
            : 'No assessment slots match the selected Term / Type filter.'}
        </div>
      `;

    const unlinkedHtml = unlinked.length > 0
      ? `
        <div class="au-card au-unlinked-card" id="auUnlinkedSection">
          <div class="au-term-header" style="margin-bottom:10px;">
            <div>
              <h3 class="au-term-title">📦 Unlinked / Archived Assessment Files (${unlinked.length})</h3>
              <div style="font-size:0.78rem; color:var(--usep-text-secondary, #475569); margin-top:2px;">
                Preserved files whose original assessment slot was removed or renamed in Step 2.
              </div>
            </div>
          </div>
          <div class="au-file-list">
            ${unlinked.map(f => `
              <div>
                <div style="font-size:0.72rem; font-weight:700; color:var(--usep-text-secondary, #64748b); margin-bottom:3px;">
                  Original Slot: ${esc(f.item_id || f.assessment_code || f.assessment_key || "Unlinked")}
                  ${f.title ? `— ${esc(f.title)}` : ""}
                  ${f.term ? ` (${esc(f.term)})` : ""}
                </div>
                ${renderFileItemHtml(f, null, false)}
              </div>
            `).join("")}
          </div>
        </div>
      `
      : "";

    mount.innerHTML = `
      <div class="au-wrap">
        <div class="au-card">
          <div class="au-kpi-header">
            <div>
              <h2 class="au-kpi-title">📎 Step 5: Assessment Uploads (FA / SA Evidence &amp; Instruments)</h2>
              <div class="au-kpi-sub">
                Upload formative &amp; summative assessment questionnaires, rubrics, and sample evidence. Files automatically link into CLO, CDIO &amp; IGA, and CQI reports.
              </div>
            </div>
            <div class="au-kpi-metrics">
              <div class="au-kpi-stat">
                <div class="au-kpi-stat-lbl">Completion</div>
                <div class="au-kpi-stat-val" id="auKpiCompletionText">${uploadedSlots} / ${totalSlots} assessments uploaded</div>
              </div>
              <div class="au-kpi-stat">
                <div class="au-kpi-stat-lbl">Files Attached</div>
                <div class="au-kpi-stat-val" id="auKpiTotalFiles">${totalFiles} file${totalFiles === 1 ? "" : "s"} (${pct}%)</div>
              </div>
              <button type="button" class="btn btn-light btn-sm" onclick="window.AssessmentUploadsManager.refresh()" style="font-weight:700;">
                🔄 Refresh
              </button>
            </div>
          </div>
          <div class="au-progress-track" aria-label="Assessment upload completion">
            <div class="au-progress-fill" style="width:${pct}%;"></div>
          </div>
          <div class="au-toolbar">
            <div class="au-filter-group">
              <span class="au-filter-lbl">Term:</span>
              ${termFilterChoices.map(t => `
                <button type="button" class="au-pill-btn ${state.termFilter === t ? "is-active" : ""}"
                        onclick="window.AssessmentUploadsManager.setTermFilter('${esc(t)}')">
                  ${t === "ALL" ? "All" : esc(t)}
                </button>
              `).join("")}
            </div>
            <div class="au-filter-group">
              <span class="au-filter-lbl">Type:</span>
              ${["ALL", "FA", "SA"].map(tp => `
                <button type="button" class="au-pill-btn ${state.typeFilter === tp ? "is-active" : ""}"
                        onclick="window.AssessmentUploadsManager.setTypeFilter('${tp}')">
                  ${tp === "ALL" ? "All" : tp}
                </button>
              `).join("")}
            </div>
          </div>
        </div>

        ${groupsHtml}
        ${unlinkedHtml}
      </div>
    `;
  }

  return {
    load,
    reset,
    refresh,
    onBlueprintAssessmentsChanged,
    hasUploadsForItem,
    hasUploadsForCategory,
    getUploadedCount,
    setTermFilter,
    setTypeFilter,
    triggerFilePicker,
    handleSlotFileInput,
    handleDrop,
    uploadFilesForSlot,
    deleteFile,
    render,
    getState: () => state
  };
});
