/**
 * USeP College of Engineering — 1-Year CQI Revisit & Comparison Manager
 * Self-contained IIFE module exposing window.CqiRevisitUI.
 * Adapts automatically to Light Mode and Night Mode ([data-theme="dark"]).
 * Compatible with browser <script> and Node.js CommonJS / DOM-mock test harnesses.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.CqiRevisitUI = api;
  }
  if (root && typeof root === "object") {
    root.CqiRevisitUI = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const IMPLEMENTATION_STATUSES = [
    "Implemented",
    "Partially Implemented",
    "Not Implemented",
    "Pending"
  ];

  const OVERALL_REVISIT_STATUSES = [
    "Completed",
    "In Progress",
    "Pending"
  ];

  const state = {
    lastBannerMountId: "dashCqiRevisitMount",
    lastPanelCourseId: "",
    lastPanelMountId: "cqiRevisitComparisonMount",
    archivesCache: [],
    stylesInjected: false,
    modalEscBound: false
  };

  function getDoc() {
    if (typeof document !== "undefined" && document) return document;
    if (root && root.document) return root.document;
    return null;
  }

  function getFetch() {
    if (typeof fetch === "function") return fetch;
    if (root && typeof root.fetch === "function") return root.fetch;
    return null;
  }

  function escHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function toast(msg, type) {
    if (root && typeof root.showLiveToast === "function") {
      root.showLiveToast(msg, type || "info");
    } else if (root && typeof root.showToast === "function") {
      root.showToast(msg, type || "info");
    }
  }

  function resolveMountEl(mountIdOrEl, defaultId) {
    const doc = getDoc();
    if (!doc) return null;
    if (mountIdOrEl && typeof mountIdOrEl === "object" && "innerHTML" in mountIdOrEl) {
      return mountIdOrEl;
    }
    const id = String(mountIdOrEl || defaultId || "").trim();
    if (!id || typeof doc.getElementById !== "function") return null;
    return doc.getElementById(id);
  }

  function formatPstDateTime(raw) {
    const s = String(raw || "").trim();
    if (!s) return "—";
    if (root && typeof root.formatWorkflowTimestamp === "function" && s.indexOf("T") !== -1) {
      try {
        return root.formatWorkflowTimestamp(s);
      } catch (_) {}
    }
    // Date-only YYYY-MM-DD
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
      try {
        const parts = s.split("-");
        const d = new Date(Date.UTC(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]), 12, 0, 0));
        return d.toLocaleDateString("en-US", {
          timeZone: "Asia/Manila",
          month: "short",
          day: "numeric",
          year: "numeric"
        }) + " (PST)";
      } catch (_) {
        return s + " (PST)";
      }
    }
    try {
      const normalized = /[zZ]|[+-]\d{2}:?\d{2}$/.test(s) ? s : (s.indexOf("T") !== -1 ? s + "+08:00" : s);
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

  function formatPct(val) {
    if (val === null || val === undefined || val === "") return "—";
    const n = Number(val);
    if (!Number.isFinite(n)) return "—";
    return n.toFixed(1) + "%";
  }

  function formatDelta(val) {
    if (val === null || val === undefined || val === "") {
      return { text: "—", cls: "is-neutral" };
    }
    const n = Number(val);
    if (!Number.isFinite(n)) return { text: "—", cls: "is-neutral" };
    const rounded = Math.round(n * 10) / 10;
    if (rounded > 0) {
      return { text: `+${rounded.toFixed(1)}% ▲`, cls: "is-positive" };
    }
    if (rounded < 0) {
      return { text: `${rounded.toFixed(1)}% ▼`, cls: "is-negative" };
    }
    return { text: "0.0% —", cls: "is-neutral" };
  }

  function injectStylesOnce() {
    if (state.stylesInjected) return;
    const doc = getDoc();
    if (!doc || !doc.head || typeof doc.createElement !== "function") return;
    if (typeof doc.getElementById === "function" && doc.getElementById("usepCqiRevisitStyles")) {
      state.stylesInjected = true;
      return;
    }
    const style = doc.createElement("style");
    style.id = "usepCqiRevisitStyles";
    style.textContent = [
      ".cqi-rev-wrap { display: flex; flex-direction: column; gap: 12px; color: var(--usep-text, #0f172a); }",
      ".cqi-rev-alert { background: linear-gradient(135deg, var(--usep-warning-bg, #fffbeb) 0%, #fef3c7 100%); border: 1px solid var(--usep-warning-border, #fcd34d); border-left: 5px solid var(--usep-warning, #d97706); border-radius: var(--usep-radius-md, 10px); padding: 14px 16px; box-shadow: var(--usep-shadow-sm, 0 1px 3px rgba(15,23,42,0.08)); display: flex; flex-direction: column; gap: 10px; }",
      "html[data-theme=\"dark\"] .cqi-rev-alert { background: linear-gradient(135deg, rgba(245, 158, 11, 0.16) 0%, rgba(120, 53, 15, 0.24) 100%); border-color: rgba(251, 191, 36, 0.36); border-left-color: #fbbf24; }",
      ".cqi-rev-alert-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }",
      ".cqi-rev-alert-title { margin: 0; font-size: 0.96rem; font-weight: 800; color: var(--usep-warning-dark, #92400e); display: flex; align-items: center; gap: 8px; }",
      "html[data-theme=\"dark\"] .cqi-rev-alert-title { color: #fde68a; }",
      ".cqi-rev-due-list { display: flex; flex-direction: column; gap: 8px; }",
      ".cqi-rev-due-item { background: var(--usep-surface, #ffffff); border: 1px solid var(--usep-warning-border, #fde68a); border-radius: 8px; padding: 10px 12px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }",
      "html[data-theme=\"dark\"] .cqi-rev-due-item { background: rgba(15, 23, 42, 0.72); border-color: rgba(251, 191, 36, 0.28); }",
      ".cqi-rev-due-meta { display: flex; flex-direction: column; gap: 3px; min-width: 240px; flex: 1 1 320px; }",
      ".cqi-rev-due-course { font-size: 0.88rem; font-weight: 800; color: var(--usep-text, #0f172a); display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }",
      ".cqi-rev-due-sub { font-size: 0.77rem; color: var(--usep-text-secondary, #334155); display: flex; flex-wrap: wrap; gap: 10px; }",
      ".cqi-rev-due-reason { font-size: 0.76rem; font-weight: 600; color: var(--usep-warning-dark, #92400e); }",
      "html[data-theme=\"dark\"] .cqi-rev-due-reason { color: #fcd34d; }",
      ".cqi-rev-btn { appearance: none; border: 1px solid transparent; border-radius: 7px; padding: 7px 12px; font-family: inherit; font-size: 0.78rem; font-weight: 700; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; transition: background 140ms ease, transform 120ms ease, box-shadow 140ms ease; }",
      ".cqi-rev-btn:active { transform: scale(0.985); }",
      ".cqi-rev-btn--primary { background: var(--usep-maroon, #7f1d1d); color: #ffffff; border-color: var(--usep-maroon-dark, #5f1212); }",
      ".cqi-rev-btn--primary:hover { background: var(--usep-maroon-light, #991b1b); }",
      "html[data-theme=\"dark\"] .cqi-rev-btn--primary { background: #be123c; border-color: #fb7185; color: #ffffff; }",
      "html[data-theme=\"dark\"] .cqi-rev-btn--primary:hover { background: #e11d48; }",
      ".cqi-rev-btn--secondary { background: var(--usep-surface-subtle, #f8fafc); color: var(--usep-text, #0f172a); border-color: var(--usep-border, #cbd5e1); }",
      ".cqi-rev-btn--secondary:hover { background: var(--usep-slate-200, #e2e8f0); }",
      "html[data-theme=\"dark\"] .cqi-rev-btn--secondary { background: #1e293b; color: #e2e8f0; border-color: #475569; }",
      "html[data-theme=\"dark\"] .cqi-rev-btn--secondary:hover { background: #334155; }",
      ".cqi-rev-btn--save { background: var(--usep-primary, #1d4ed8); color: #ffffff; padding: 9px 16px; font-size: 0.84rem; }",
      ".cqi-rev-btn--save:hover { background: var(--usep-primary-hover, #1e40af); }",
      ".cqi-rev-btn:disabled { opacity: 0.65; cursor: not-allowed; }",
      ".cqi-rev-tracker { background: var(--usep-surface, #ffffff); border: 1px solid var(--usep-border-subtle, #e2e8f0); border-radius: var(--usep-radius-md, 10px); overflow: hidden; box-shadow: var(--usep-shadow-xs, 0 1px 2px rgba(15,23,42,0.05)); }",
      "html[data-theme=\"dark\"] .cqi-rev-tracker { background: #1e293b; border-color: #334155; }",
      ".cqi-rev-tracker-summary { list-style: none; cursor: pointer; padding: 10px 14px; display: flex; align-items: center; justify-content: space-between; gap: 10px; font-size: 0.83rem; font-weight: 800; color: var(--usep-text, #0f172a); background: var(--usep-surface-subtle, #f8fafc); user-select: none; }",
      "html[data-theme=\"dark\"] .cqi-rev-tracker-summary { background: #162032; color: #f8fafc; }",
      ".cqi-rev-tracker-body { padding: 12px 14px; border-top: 1px solid var(--usep-border-subtle, #e2e8f0); overflow-x: auto; }",
      "html[data-theme=\"dark\"] .cqi-rev-tracker-body { border-top-color: #334155; }",
      ".cqi-rev-pill { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px; font-size: 0.71rem; font-weight: 800; border: 1px solid transparent; white-space: nowrap; }",
      ".cqi-rev-pill--due { background: var(--usep-warning-bg, #fef3c7); color: var(--usep-warning-dark, #92400e); border-color: var(--usep-warning-border, #fde68a); }",
      ".cqi-rev-pill--completed { background: var(--usep-success-bg, #dcfce7); color: var(--usep-success-dark, #166534); border-color: var(--usep-success-border, #bbf7d0); }",
      ".cqi-rev-pill--upcoming { background: var(--usep-info-bg, #eff6ff); color: var(--usep-info-dark, #1e3a8a); border-color: var(--usep-info-border, #bfdbfe); }",
      ".cqi-rev-pill--declined { background: var(--usep-danger-bg, #fee2e2); color: var(--usep-danger-dark, #991b1b); border-color: var(--usep-danger-border, #fecaca); }",
      ".cqi-rev-pill--neutral { background: var(--usep-slate-100, #f1f5f9); color: var(--usep-text-secondary, #334155); border-color: var(--usep-border, #cbd5e1); }",
      "html[data-theme=\"dark\"] .cqi-rev-pill--neutral { background: #334155; color: #e2e8f0; border-color: #475569; }",
      ".cqi-rev-panel { background: var(--usep-surface, #ffffff); border: 1px solid var(--usep-border-subtle, #e2e8f0); border-radius: var(--usep-radius-lg, 14px); padding: 16px 18px; display: flex; flex-direction: column; gap: 16px; box-shadow: var(--usep-shadow-sm, 0 1px 3px rgba(15,23,42,0.06)); color: var(--usep-text, #0f172a); }",
      "html[data-theme=\"dark\"] .cqi-rev-panel { background: #1e293b; border-color: #334155; color: #f8fafc; }",
      ".cqi-rev-panel-head { display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 10px; border-bottom: 1px solid var(--usep-border-subtle, #e2e8f0); padding-bottom: 10px; }",
      "html[data-theme=\"dark\"] .cqi-rev-panel-head { border-bottom-color: #334155; }",
      ".cqi-rev-panel-title { margin: 0; font-size: 1.02rem; font-weight: 800; color: var(--usep-text, #0f172a); display: flex; align-items: center; gap: 8px; }",
      ".cqi-rev-compare-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; }",
      ".cqi-rev-compare-card { background: var(--usep-surface-subtle, #f8fafc); border: 1px solid var(--usep-border-subtle, #e2e8f0); border-left: 4px solid var(--usep-border-strong, #94a3b8); border-radius: 10px; padding: 12px 14px; display: flex; flex-direction: column; gap: 5px; }",
      ".cqi-rev-compare-card--baseline { border-left-color: var(--usep-maroon, #7f1d1d); }",
      ".cqi-rev-compare-card--current { border-left-color: var(--usep-primary, #1d4ed8); }",
      "html[data-theme=\"dark\"] .cqi-rev-compare-card { background: #162032; border-color: #334155; }",
      "html[data-theme=\"dark\"] .cqi-rev-compare-card--baseline { border-left-color: #fb7185; }",
      "html[data-theme=\"dark\"] .cqi-rev-compare-card--current { border-left-color: #60a5fa; }",
      ".cqi-rev-card-kicker { font-size: 0.7rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.05em; color: var(--usep-muted, #64748b); }",
      ".cqi-rev-card-main { font-size: 0.92rem; font-weight: 800; color: var(--usep-text, #0f172a); }",
      ".cqi-rev-card-line { font-size: 0.78rem; color: var(--usep-text-secondary, #334155); }",
      ".cqi-rev-section-title { margin: 0 0 8px; font-size: 0.84rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.03em; color: var(--usep-text-secondary, #334155); }",
      ".cqi-rev-table-wrap { width: 100%; overflow-x: auto; border: 1px solid var(--usep-border-subtle, #e2e8f0); border-radius: 9px; }",
      "html[data-theme=\"dark\"] .cqi-rev-table-wrap { border-color: #334155; }",
      ".cqi-rev-table { width: 100%; border-collapse: collapse; font-size: 0.81rem; }",
      ".cqi-rev-table th, .cqi-rev-table td { padding: 8px 10px; border-bottom: 1px solid var(--usep-border-subtle, #e2e8f0); text-align: left; vertical-align: middle; }",
      ".cqi-rev-table th { font-size: 0.73rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.03em; background: var(--usep-surface-subtle, #f8fafc); color: var(--usep-text-secondary, #334155); }",
      "html[data-theme=\"dark\"] .cqi-rev-table th { background: #162032; color: #cbd5e1; border-bottom-color: #334155; }",
      "html[data-theme=\"dark\"] .cqi-rev-table td { border-bottom-color: #283548; color: #e2e8f0; }",
      ".cqi-rev-table tr:last-child td { border-bottom: none; }",
      ".cqi-rev-delta { font-weight: 800; font-variant-numeric: tabular-nums; }",
      ".cqi-rev-delta.is-positive { color: var(--usep-success, #15803d); }",
      ".cqi-rev-delta.is-negative { color: var(--usep-danger, #b91c1c); }",
      ".cqi-rev-delta.is-neutral { color: var(--usep-muted, #64748b); }",
      "html[data-theme=\"dark\"] .cqi-rev-delta.is-positive { color: #34d399; }",
      "html[data-theme=\"dark\"] .cqi-rev-delta.is-negative { color: #fb7185; }",
      ".cqi-rev-select, .cqi-rev-input, .cqi-rev-textarea { width: 100%; box-sizing: border-box; font-family: inherit; font-size: 0.81rem; color: var(--usep-text, #0f172a); background: var(--usep-surface, #ffffff); border: 1px solid var(--usep-border, #cbd5e1); border-radius: 6px; padding: 6px 9px; }",
      "html[data-theme=\"dark\"] .cqi-rev-select, html[data-theme=\"dark\"] .cqi-rev-input, html[data-theme=\"dark\"] .cqi-rev-textarea { background: #0f172a; color: #f8fafc; border-color: #475569; }",
      ".cqi-rev-textarea { min-height: 76px; resize: vertical; }",
      ".cqi-rev-eval-footer { display: flex; flex-direction: column; gap: 10px; background: var(--usep-surface-subtle, #f8fafc); border: 1px solid var(--usep-border-subtle, #e2e8f0); border-radius: 10px; padding: 12px 14px; }",
      "html[data-theme=\"dark\"] .cqi-rev-eval-footer { background: #162032; border-color: #334155; }",
      ".cqi-rev-eval-actions { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }",
      ".cqi-rev-feedback { font-size: 0.8rem; font-weight: 700; min-height: 18px; }",
      ".cqi-rev-feedback.is-ok { color: var(--usep-success, #15803d); }",
      ".cqi-rev-feedback.is-err { color: var(--usep-danger, #b91c1c); }",
      "html[data-theme=\"dark\"] .cqi-rev-feedback.is-ok { color: #34d399; }",
      "html[data-theme=\"dark\"] .cqi-rev-feedback.is-err { color: #fb7185; }",
      ".cqi-rev-empty { padding: 12px 14px; border-radius: 9px; border: 1px dashed var(--usep-border, #cbd5e1); background: var(--usep-surface-subtle, #f8fafc); font-size: 0.82rem; color: var(--usep-muted, #64748b); }",
      "html[data-theme=\"dark\"] .cqi-rev-empty { background: #162032; border-color: #475569; color: #94a3b8; }",
      ".cqi-rev-modal-backdrop { position: fixed; inset: 0; z-index: 1050; background: rgba(2, 6, 23, 0.62); backdrop-filter: blur(3px); display: none; align-items: center; justify-content: center; padding: 18px; }",
      ".cqi-rev-modal-backdrop.is-open { display: flex; }",
      ".cqi-rev-modal-dialog { width: 100%; max-width: 1040px; max-height: 90vh; overflow-y: auto; background: var(--usep-surface, #ffffff); color: var(--usep-text, #0f172a); border: 1px solid var(--usep-border, #cbd5e1); border-radius: 14px; box-shadow: var(--usep-shadow-modal, 0 24px 56px rgba(2,6,23,0.42)); }",
      "html[data-theme=\"dark\"] .cqi-rev-modal-dialog { background: #1e293b; border-color: #475569; color: #f8fafc; }",
      ".cqi-rev-modal-top { position: sticky; top: 0; z-index: 2; display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 18px; background: var(--usep-surface-subtle, #f8fafc); border-bottom: 1px solid var(--usep-border-subtle, #e2e8f0); }",
      "html[data-theme=\"dark\"] .cqi-rev-modal-top { background: #162032; border-bottom-color: #334155; }",
      ".cqi-rev-modal-body { padding: 16px 18px; }",
      ".cqi-rev-modal-close { appearance: none; border: 1px solid var(--usep-border, #cbd5e1); background: var(--usep-surface, #ffffff); color: var(--usep-text, #0f172a); border-radius: 7px; width: 32px; height: 32px; font-size: 1.15rem; font-weight: 800; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; }",
      "html[data-theme=\"dark\"] .cqi-rev-modal-close { background: #1e293b; color: #f8fafc; border-color: #475569; }"
    ].join("\n");
    doc.head.appendChild(style);
    state.stylesInjected = true;
  }

  function _normalizeArchivesList(json) {
    if (Array.isArray(json)) return json;
    if (json && Array.isArray(json.archives)) return json.archives;
    if (json && Array.isArray(json.items)) return json.items;
    return [];
  }

  function _statusPillMeta(archive) {
    const statusStr = String((archive && archive.overall_revisit_status) || "Pending").trim();
    const low = statusStr.toLowerCase();
    if (low === "completed" || low === "verified" || low === "closed") {
      return { cls: "cqi-rev-pill--completed", label: `✓ ${statusStr}` };
    }
    if (archive && archive.is_revisit_due === true) {
      return { cls: "cqi-rev-pill--due", label: "⏰ Revisit Due" };
    }
    if (low === "in progress") {
      return { cls: "cqi-rev-pill--upcoming", label: "In Progress" };
    }
    return { cls: "cqi-rev-pill--upcoming", label: statusStr || "Upcoming" };
  }

  function _formatAySem(rec) {
    if (!rec || typeof rec !== "object") return "—";
    if (rec.semester_ay) return String(rec.semester_ay);
    const parts = [rec.semester, rec.academic_year ? `AY ${rec.academic_year}` : ""].filter(Boolean);
    return parts.join(" · ") || "—";
  }

  function _bindBannerActions(mountEl) {
    if (!mountEl || typeof mountEl.addEventListener !== "function") return;
    if (mountEl._cqiBannerBound) return;
    mountEl._cqiBannerBound = true;
    mountEl.addEventListener("click", function (ev) {
      const target = ev && ev.target;
      if (!target) return;
      let btn = null;
      if (typeof target.closest === "function") {
        btn = target.closest("[data-cqi-inspect]");
      } else if (typeof target.getAttribute === "function" && target.getAttribute("data-cqi-inspect")) {
        btn = target;
      }
      if (!btn || typeof btn.getAttribute !== "function") return;
      const archiveId = String(btn.getAttribute("data-archive-id") || "");
      const courseId = String(btn.getAttribute("data-course-id") || "");
      openComparisonModal(archiveId, courseId);
    });
  }

  function renderDashboardBannerFromData(mountEl, archives) {
    if (!mountEl) return;
    const list = Array.isArray(archives) ? archives : [];
    const dueList = list.filter(function (a) { return Boolean(a && a.is_revisit_due === true); });

    let alertHtml = "";
    if (dueList.length > 0) {
      const itemsHtml = dueList.map(function (a) {
        const archiveId = String(a.archive_id || a.id || "");
        const courseId = String(a.course_id || "");
        const courseLabel = [a.course_code || courseId, a.section ? `(${a.section})` : "", a.course_title ? `— ${a.course_title}` : ""].filter(Boolean).join(" ");
        const ayText = _formatAySem(a);
        const dueDatePst = formatPstDateTime(a.revisit_due_at || a.revisit_due_date);
        const reason = String(a.revisit_trigger_reason || a.due_reason || a.trigger_reason || "1-Year post-approval revisit schedule reached");
        return `
          <div class="cqi-rev-due-item" data-archive-id="${escHtml(archiveId)}">
            <div class="cqi-rev-due-meta">
              <div class="cqi-rev-due-course">
                <span>${escHtml(courseLabel)}</span>
                <span class="cqi-rev-pill cqi-rev-pill--due">Revisit Due</span>
              </div>
              <div class="cqi-rev-due-sub">
                <span><strong>Archived Term:</strong> ${escHtml(ayText)}</span>
                <span><strong>Revisit Due (PST):</strong> ${escHtml(dueDatePst)}</span>
              </div>
              <div class="cqi-rev-due-reason">Trigger: ${escHtml(reason)}</div>
            </div>
            <div>
              <button type="button" class="cqi-rev-btn cqi-rev-btn--primary" data-cqi-inspect="1" data-archive-id="${escHtml(archiveId)}" data-course-id="${escHtml(courseId)}">
                🔍 Inspect 1-Year Comparison
              </button>
            </div>
          </div>
        `;
      }).join("");

      alertHtml = `
        <div class="cqi-rev-alert" role="alert" aria-label="1-Year CQI Revisit Due Alert">
          <div class="cqi-rev-alert-head">
            <h3 class="cqi-rev-alert-title">
              <span>⏰</span>
              <span>1-Year CQI Revisit Due (${dueList.length} ${dueList.length === 1 ? "course" : "courses"})</span>
            </h3>
            <span class="cqi-rev-pill cqi-rev-pill--due">Action Required</span>
          </div>
          <div class="cqi-rev-due-list">${itemsHtml}</div>
        </div>
      `;
    }

    const trackerRowsHtml = list.length > 0 ? `
      <div class="cqi-rev-table-wrap">
        <table class="cqi-rev-table">
          <thead>
            <tr>
              <th>Course</th>
              <th>Archived Term</th>
              <th>Archived At (PST)</th>
              <th>Revisit Due (PST)</th>
              <th>Revisit Status</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            ${list.map(function (a) {
              const archiveId = String(a.archive_id || a.id || "");
              const courseId = String(a.course_id || "");
              const pill = _statusPillMeta(a);
              const code = [a.course_code || courseId, a.section ? `(${a.section})` : ""].filter(Boolean).join(" ");
              return `
                <tr>
                  <td>
                    <div style="font-weight:800;">${escHtml(code)}</div>
                    ${a.course_title ? `<div style="font-size:0.74rem; color:var(--usep-muted, #64748b);">${escHtml(a.course_title)}</div>` : ""}
                  </td>
                  <td>${escHtml(_formatAySem(a))}</td>
                  <td>${escHtml(formatPstDateTime(a.archived_at))}</td>
                  <td>${escHtml(formatPstDateTime(a.revisit_due_at || a.revisit_due_date))}</td>
                  <td><span class="cqi-rev-pill ${pill.cls}">${escHtml(pill.label)}</span></td>
                  <td>
                    <button type="button" class="cqi-rev-btn cqi-rev-btn--secondary" data-cqi-inspect="1" data-archive-id="${escHtml(archiveId)}" data-course-id="${escHtml(courseId)}">
                      Inspect Comparison
                    </button>
                  </td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
    ` : `<div class="cqi-rev-empty">No completed CQI cycles have been archived yet. A cycle is archived automatically once both its CLO Assessment Report and CQI Plan are approved.</div>`;

    const trackerHtml = `
      <details class="cqi-rev-tracker" ${dueList.length > 0 ? "" : ""}>
        <summary class="cqi-rev-tracker-summary">
          <span>📦 Archived CQI Cycles &amp; 1-Year Revisit Schedule (${list.length})</span>
          <span style="font-size:0.75rem; color:var(--usep-muted, #64748b);">Click to expand/collapse</span>
        </summary>
        <div class="cqi-rev-tracker-body">
          ${trackerRowsHtml}
        </div>
      </details>
    `;

    mountEl.innerHTML = `<div class="cqi-rev-wrap">${alertHtml}${trackerHtml}</div>`;
    _bindBannerActions(mountEl);
  }

  async function loadDashboardBanner(mountId) {
    injectStylesOnce();
    const resolvedId = typeof mountId === "string" && mountId.trim() ? mountId.trim() : state.lastBannerMountId;
    if (typeof mountId === "string" && mountId.trim()) {
      state.lastBannerMountId = mountId.trim();
    }
    const mountEl = resolveMountEl(mountId, resolvedId);
    if (!mountEl) return null;

    const fetchFn = getFetch();
    if (!fetchFn) return null;

    try {
      const resp = await fetchFn("/api/cqi/archives", { credentials: "same-origin" });
      if (!resp.ok) {
        if (resp.status === 401 || resp.status === 403) {
          mountEl.innerHTML = "";
          return null;
        }
        throw new Error(`HTTP ${resp.status}`);
      }
      const json = await resp.json();
      const archives = _normalizeArchivesList(json);
      state.archivesCache = archives;
      renderDashboardBannerFromData(mountEl, archives);
      return json;
    } catch (err) {
      mountEl.innerHTML = `<div class="cqi-rev-empty">Unable to load CQI revisit schedule (${escHtml(err && err.message ? err.message : "Error")}).</div>`;
      return null;
    }
  }

  function _extractComparisonRows(payload, archive) {
    if (payload && Array.isArray(payload.comparison_rows)) return payload.comparison_rows;
    if (payload && Array.isArray(payload.clo_comparison)) return payload.clo_comparison;
    if (payload && Array.isArray(payload.rows)) return payload.rows;
    const base = (archive && Array.isArray(archive.baseline_clo_metrics)) ? archive.baseline_clo_metrics : [];
    return base.map(function (b) {
      return {
        clo_id: b.clo_id || b.co_id || b.clo || "",
        target_pct: b.target_pct !== undefined ? b.target_pct : b.target,
        baseline_pct: b.baseline_pct !== undefined ? b.baseline_pct : b.attainment_pct,
        current_pct: null,
        delta_pct: null,
        status: "Awaiting Current Data"
      };
    });
  }

  function _normalizeActions(payload, archive) {
    const raw = (payload && Array.isArray(payload.recommended_actions) && payload.recommended_actions) ||
      (archive && Array.isArray(archive.recommended_actions) && archive.recommended_actions) ||
      (payload && Array.isArray(payload.actions) && payload.actions) ||
      [];
    return raw.map(function (act, idx) {
      const item = act && typeof act === "object" ? act : { planned_action: String(act || "") };
      const rawStatus = String(item.implementation_status || "Pending").trim();
      const matchedStatus = IMPLEMENTATION_STATUSES.find(function (s) {
        return s.toLowerCase() === rawStatus.toLowerCase();
      }) || "Pending";
      return {
        action_id: String(item.action_id || item.id || `act_${idx + 1}`),
        clo_id: String(item.clo_id || item.co_id || item.clo || "General"),
        planned_action: String(item.planned_action || item.action || item.description || ""),
        target_outcome: String(item.target_outcome || item.target || ""),
        implementation_status: matchedStatus,
        effectiveness_notes: String(item.effectiveness_notes || item.notes || "")
      };
    });
  }

  function _renderComparisonView(containerEl, payload, context) {
    if (!containerEl) return;
    const archive = (payload && payload.archive && typeof payload.archive === "object")
      ? payload.archive
      : (payload && typeof payload === "object" ? payload : {});
    const current = (payload && payload.current_offering && typeof payload.current_offering === "object")
      ? payload.current_offering
      : ((payload && payload.current_course && typeof payload.current_course === "object") ? payload.current_course : null);

    const archiveId = String(archive.archive_id || (context && context.archiveId) || "");
    const courseId = String(archive.course_id || (context && context.courseId) || "");
    const pill = _statusPillMeta(archive);
    const rows = _extractComparisonRows(payload, archive);
    const actions = _normalizeActions(payload, archive);

    const baselineCourseTitle = [archive.course_code || courseId, archive.course_title ? `— ${archive.course_title}` : ""].filter(Boolean).join(" ");
    const currentCourseTitle = current
      ? [current.course_code || archive.course_code || "", current.course_title ? `— ${current.course_title}` : ""].filter(Boolean).join(" ")
      : "No matching newer offering found yet";

    const currentRevStatus = String(archive.overall_revisit_status || "Pending").trim();
    const defaultSelectStatus = currentRevStatus.toLowerCase() === "pending" || !currentRevStatus
      ? "Completed"
      : (OVERALL_REVISIT_STATUSES.find(function (s) { return s.toLowerCase() === currentRevStatus.toLowerCase(); }) || "Completed");

    const cloRowsHtml = rows.length > 0 ? rows.map(function (r) {
      const cloLabel = String(r.clo_id || r.clo || r.co_id || "—");
      const targetVal = r.target_pct !== undefined ? r.target_pct : r.target;
      const baseVal = r.baseline_pct !== undefined ? r.baseline_pct : (r.archived_pct !== undefined ? r.archived_pct : r.baseline_attainment_pct);
      const currVal = r.current_pct !== undefined ? r.current_pct : (r.current_attainment_pct !== undefined ? r.current_attainment_pct : null);
      let deltaVal = r.delta_pct !== undefined ? r.delta_pct : r.delta;
      if ((deltaVal === undefined || deltaVal === null) && Number.isFinite(Number(currVal)) && Number.isFinite(Number(baseVal))) {
        deltaVal = Number(currVal) - Number(baseVal);
      }
      const deltaMeta = formatDelta(deltaVal);
      let statusLabel = String(r.status || r.comparison_status || "").trim();
      if (!statusLabel) {
        if (currVal === null || currVal === undefined) {
          statusLabel = "Awaiting Current Data";
        } else if (deltaVal > 0) {
          statusLabel = "Improved";
        } else if (deltaVal < 0) {
          statusLabel = "Declined";
        } else {
          statusLabel = "Unchanged";
        }
      }
      const stLow = statusLabel.toLowerCase();
      let statusPillCls = "cqi-rev-pill--neutral";
      if (stLow.indexOf("improv") !== -1 || stLow.indexOf("met") !== -1) statusPillCls = "cqi-rev-pill--completed";
      else if (stLow.indexOf("declin") !== -1 || stLow.indexOf("below") !== -1 || stLow.indexOf("not met") !== -1) statusPillCls = "cqi-rev-pill--declined";
      else if (stLow.indexOf("await") !== -1) statusPillCls = "cqi-rev-pill--upcoming";

      return `
        <tr>
          <td style="font-weight:800;">${escHtml(cloLabel)}</td>
          <td>${escHtml(formatPct(targetVal))}</td>
          <td><strong>${escHtml(formatPct(baseVal))}</strong></td>
          <td><strong>${escHtml(formatPct(currVal))}</strong></td>
          <td><span class="cqi-rev-delta ${deltaMeta.cls}">${escHtml(deltaMeta.text)}</span></td>
          <td><span class="cqi-rev-pill ${statusPillCls}">${escHtml(statusLabel)}</span></td>
        </tr>
      `;
    }).join("") : `
      <tr>
        <td colspan="6" style="text-align:center; color:var(--usep-muted, #64748b); padding:14px;">No baseline CLO metrics recorded for this archive.</td>
      </tr>
    `;

    const actionsRowsHtml = actions.length > 0 ? actions.map(function (act, idx) {
      return `
        <tr data-action-row="${idx}">
          <td style="font-weight:800; white-space:nowrap;">${escHtml(act.clo_id)}</td>
          <td>
            <div style="font-weight:700;">${escHtml(act.planned_action || "—")}</div>
            ${act.target_outcome ? `<div style="font-size:0.74rem; color:var(--usep-muted, #64748b); margin-top:2px;">Target: ${escHtml(act.target_outcome)}</div>` : ""}
          </td>
          <td style="min-width:175px;">
            <select class="cqi-rev-select" data-cqi-action-status="1" data-action-id="${escHtml(act.action_id)}" data-action-idx="${idx}" aria-label="Implementation status for ${escHtml(act.clo_id)}">
              ${IMPLEMENTATION_STATUSES.map(function (st) {
                return `<option value="${escHtml(st)}" ${act.implementation_status === st ? "selected" : ""}>${escHtml(st)}</option>`;
              }).join("")}
            </select>
          </td>
          <td style="min-width:210px;">
            <input type="text" class="cqi-rev-input" data-cqi-action-notes="1" data-action-id="${escHtml(act.action_id)}" data-action-idx="${idx}" value="${escHtml(act.effectiveness_notes)}" placeholder="Enter observed effectiveness notes..." aria-label="Effectiveness notes for ${escHtml(act.clo_id)}" />
          </td>
        </tr>
      `;
    }).join("") : `
      <tr>
        <td colspan="4" style="text-align:center; color:var(--usep-muted, #64748b); padding:14px;">No recommended CQI actions were itemized in this archived cycle.</td>
      </tr>
    `;

    containerEl.innerHTML = `
      <div class="cqi-rev-panel" data-archive-id="${escHtml(archiveId)}" data-course-id="${escHtml(courseId)}">
        <div class="cqi-rev-panel-head">
          <div>
            <h3 class="cqi-rev-panel-title">
              <span>🔄</span>
              <span>1-Year CQI Revisit &amp; Comparison View</span>
            </h3>
            <div style="font-size:0.78rem; color:var(--usep-muted, #64748b); margin-top:2px;">
              Compare archived baseline CLO attainment &amp; planned CQI interventions against the current course offering.
            </div>
          </div>
          <span class="cqi-rev-pill ${pill.cls}">${escHtml(pill.label)}</span>
        </div>

        <div class="cqi-rev-compare-grid">
          <div class="cqi-rev-compare-card cqi-rev-compare-card--baseline">
            <div class="cqi-rev-card-kicker">📦 Archived Baseline</div>
            <div class="cqi-rev-card-main">${escHtml(baselineCourseTitle)}</div>
            <div class="cqi-rev-card-line"><strong>AY / Sem:</strong> ${escHtml(_formatAySem(archive))}${archive.section ? ` · Sec ${escHtml(archive.section)}` : ""}</div>
            <div class="cqi-rev-card-line"><strong>Archived At (PST):</strong> ${escHtml(formatPstDateTime(archive.archived_at))}</div>
            <div class="cqi-rev-card-line"><strong>Revisit Due (PST):</strong> ${escHtml(formatPstDateTime(archive.revisit_due_at || archive.revisit_due_date))}</div>
            ${archive.revisit_trigger_reason ? `<div class="cqi-rev-card-line"><strong>Trigger:</strong> ${escHtml(archive.revisit_trigger_reason)}</div>` : ""}
          </div>

          <div class="cqi-rev-compare-card cqi-rev-compare-card--current">
            <div class="cqi-rev-card-kicker">📊 Current Offering</div>
            <div class="cqi-rev-card-main">${escHtml(currentCourseTitle)}</div>
            ${current ? `
              <div class="cqi-rev-card-line"><strong>AY / Sem:</strong> ${escHtml(_formatAySem(current))}${current.section ? ` · Sec ${escHtml(current.section)}` : ""}</div>
              <div class="cqi-rev-card-line"><strong>Enrolled / Assessed:</strong> ${escHtml(String(current.student_count !== undefined ? current.student_count : (current.total_students !== undefined ? current.total_students : "—")))}</div>
            ` : `
              <div class="cqi-rev-card-line">Live current offering metrics will appear when a matching offering has class record scores.</div>
            `}
            <div class="cqi-rev-card-line"><strong>Revisit Status:</strong> ${escHtml(currentRevStatus)}</div>
            ${archive.revisit_evaluated_at ? `<div class="cqi-rev-card-line"><strong>Last Evaluated (PST):</strong> ${escHtml(formatPstDateTime(archive.revisit_evaluated_at))}${archive.revisit_evaluated_by ? ` by ${escHtml(archive.revisit_evaluated_by)}` : ""}</div>` : ""}
          </div>
        </div>

        <div>
          <h4 class="cqi-rev-section-title">Baseline vs. Current CLO Attainment</h4>
          <div class="cqi-rev-table-wrap">
            <table class="cqi-rev-table">
              <thead>
                <tr>
                  <th>CLO</th>
                  <th>Target %</th>
                  <th>Archived Baseline %</th>
                  <th>Current Offering %</th>
                  <th>Change Δ</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>${cloRowsHtml}</tbody>
            </table>
          </div>
        </div>

        <div>
          <h4 class="cqi-rev-section-title">Recommended CQI Actions &amp; Implementation Tracking</h4>
          <div class="cqi-rev-table-wrap">
            <table class="cqi-rev-table">
              <thead>
                <tr>
                  <th>CLO</th>
                  <th>Planned Action &amp; Target Outcome</th>
                  <th>Implementation Status</th>
                  <th>Effectiveness Notes</th>
                </tr>
              </thead>
              <tbody>${actionsRowsHtml}</tbody>
            </table>
          </div>
        </div>

        <div class="cqi-rev-eval-footer">
          <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
            <label for="${escHtml(archiveId)}_overallSummary" style="font-size:0.82rem; font-weight:800;">Overall Effectiveness Summary</label>
            <div style="display:inline-flex; align-items:center; gap:8px;">
              <label for="${escHtml(archiveId)}_overallStatus" style="font-size:0.76rem; font-weight:700; color:var(--usep-muted, #64748b);">Evaluation Status:</label>
              <select id="${escHtml(archiveId)}_overallStatus" class="cqi-rev-select" data-cqi-overall-status="1" style="width:auto; min-width:140px;">
                ${OVERALL_REVISIT_STATUSES.map(function (st) {
                  return `<option value="${escHtml(st)}" ${defaultSelectStatus === st ? "selected" : ""}>${escHtml(st)}</option>`;
                }).join("")}
              </select>
            </div>
          </div>
          <textarea id="${escHtml(archiveId)}_overallSummary" class="cqi-rev-textarea" data-cqi-overall-summary="1" placeholder="Summarize overall CQI action effectiveness, cohort attainment gains/gaps, and follow-up recommendations...">${escHtml(archive.overall_effectiveness_summary || "")}</textarea>
          <div class="cqi-rev-eval-actions">
            <div class="cqi-rev-feedback" data-cqi-save-feedback="1" role="status" aria-live="polite"></div>
            <button type="button" class="cqi-rev-btn cqi-rev-btn--save" data-cqi-save-revisit="1" data-archive-id="${escHtml(archiveId)}" data-course-id="${escHtml(courseId)}">
              💾 Save 1-Year Revisit Evaluation
            </button>
          </div>
        </div>
      </div>
    `;

    _bindSaveHandler(containerEl, archiveId, courseId, actions);
  }

  function _bindSaveHandler(containerEl, archiveId, courseId, initialActions) {
    if (!containerEl || typeof containerEl.querySelector !== "function") return;
    const saveBtn = containerEl.querySelector("[data-cqi-save-revisit]");
    if (!saveBtn || saveBtn._cqiSaveBound) return;
    saveBtn._cqiSaveBound = true;

    saveBtn.addEventListener("click", async function () {
      const fetchFn = getFetch();
      if (!fetchFn) return;
      const feedbackEl = containerEl.querySelector("[data-cqi-save-feedback]");
      const summaryEl = containerEl.querySelector("[data-cqi-overall-summary]");
      const overallStatusEl = containerEl.querySelector("[data-cqi-overall-status]");
      const statusEls = containerEl.querySelectorAll ? Array.from(containerEl.querySelectorAll("[data-cqi-action-status]")) : [];
      const notesEls = containerEl.querySelectorAll ? Array.from(containerEl.querySelectorAll("[data-cqi-action-notes]")) : [];

      const notesByIdx = {};
      notesEls.forEach(function (inp) {
        const idx = String(inp.getAttribute ? inp.getAttribute("data-action-idx") : "");
        notesByIdx[idx] = String(inp.value || "").trim();
      });

      const updatedActions = (Array.isArray(initialActions) ? initialActions : []).map(function (act, idx) {
        const sel = statusEls.find(function (el) {
          return String(el.getAttribute ? el.getAttribute("data-action-idx") : "") === String(idx);
        });
        const statusVal = sel && sel.value ? String(sel.value).trim() : act.implementation_status;
        const notesVal = notesByIdx[String(idx)] !== undefined ? notesByIdx[String(idx)] : act.effectiveness_notes;
        return {
          action_id: act.action_id,
          clo_id: act.clo_id,
          planned_action: act.planned_action,
          target_outcome: act.target_outcome,
          implementation_status: statusVal,
          effectiveness_notes: notesVal
        };
      });

      const payload = {
        recommended_actions: updatedActions,
        actions: updatedActions,
        overall_effectiveness_summary: summaryEl ? String(summaryEl.value || "").trim() : "",
        overall_revisit_status: overallStatusEl && overallStatusEl.value ? String(overallStatusEl.value).trim() : "Completed"
      };

      const origText = saveBtn.textContent;
      saveBtn.disabled = true;
      saveBtn.textContent = "⏳ Saving Evaluation...";
      if (feedbackEl) {
        feedbackEl.className = "cqi-rev-feedback";
        feedbackEl.textContent = "Saving 1-year revisit evaluation...";
      }

      try {
        const resp = await fetchFn(`/api/cqi/archives/${encodeURIComponent(archiveId)}/revisit`, {
          method: "PUT",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        const json = await resp.json().catch(function () { return {}; });
        if (!resp.ok || json.success === false) {
          throw new Error(json.error || `HTTP ${resp.status}`);
        }
        if (feedbackEl) {
          feedbackEl.className = "cqi-rev-feedback is-ok";
          feedbackEl.textContent = "✓ Saved 1-Year Revisit Evaluation successfully.";
        }
        toast("✓ 1-Year CQI Revisit Evaluation saved!", "success");

        // Refresh dashboard banner & inline panel cleanly
        if (state.lastBannerMountId) {
          loadDashboardBanner(state.lastBannerMountId);
        }
        if (state.lastPanelCourseId && state.lastPanelMountId) {
          const panelMount = resolveMountEl(state.lastPanelMountId);
          if (panelMount && panelMount !== containerEl) {
            renderCourseRevisitPanel(state.lastPanelCourseId, state.lastPanelMountId);
          }
        }
      } catch (err) {
        if (feedbackEl) {
          feedbackEl.className = "cqi-rev-feedback is-err";
          feedbackEl.textContent = `Save failed: ${err && err.message ? err.message : "Error"}`;
        }
        toast(`Failed to save CQI revisit evaluation: ${err && err.message ? err.message : "Error"}`, "warning");
      } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = origText;
      }
    });
  }

  async function _fetchComparison(courseId, archiveId) {
    const fetchFn = getFetch();
    if (!fetchFn) throw new Error("Fetch API unavailable");
    const cid = String(courseId || "").trim();
    const aid = String(archiveId || "").trim();
    let targetCid = cid;
    if (!targetCid && aid) {
      const cached = state.archivesCache.find(function (a) {
        return String(a.archive_id || a.id || "") === aid;
      });
      if (cached && cached.course_id) {
        targetCid = String(cached.course_id);
      } else {
        targetCid = aid.replace(/^arch_/, "");
      }
    }
    const qs = aid ? `?archive_id=${encodeURIComponent(aid)}` : "";
    const url = `/api/courses/${encodeURIComponent(targetCid)}/cqi/revisit-comparison${qs}`;
    const resp = await fetchFn(url, { credentials: "same-origin" });
    const json = await resp.json().catch(function () { return {}; });
    if (!resp.ok) {
      if (resp.status === 404) {
        return { success: true, has_archive: false, archive: null };
      }
      throw new Error(json.error || `HTTP ${resp.status}`);
    }
    return json;
  }

  async function renderCourseRevisitPanel(courseId, mountId, opts) {
    injectStylesOnce();
    const resolvedMountId = typeof mountId === "string" && mountId.trim() ? mountId.trim() : state.lastPanelMountId;
    const mountEl = resolveMountEl(mountId, resolvedMountId);
    if (!mountEl) return null;

    const cid = String(courseId || "").trim();
    state.lastPanelCourseId = cid;
    if (typeof mountId === "string" && mountId.trim()) {
      state.lastPanelMountId = mountId.trim();
    }

    if (!cid) {
      mountEl.innerHTML = '<div class="cqi-rev-empty">Select an active course to view its 1-Year CQI Revisit &amp; Comparison.</div>';
      return null;
    }

    const options = opts && typeof opts === "object" ? opts : {};
    mountEl.innerHTML = '<div class="cqi-rev-empty">Loading 1-year CQI revisit comparison...</div>';

    try {
      const json = await _fetchComparison(cid, options.archiveId || options.archive_id || "");
      const hasArchive = Boolean(json && (json.archive || json.baseline_clo_metrics) && json.has_archive !== false);
      if (!hasArchive) {
        mountEl.innerHTML = '<div class="cqi-rev-empty">No archived CQI baseline found for this course yet. Once a cycle\'s CLO Assessment Report and CQI Plan are both approved, its 1-year revisit comparison will appear here.</div>';
        return json;
      }
      _renderComparisonView(mountEl, json, {
        courseId: cid,
        archiveId: String((json.archive && json.archive.archive_id) || options.archiveId || "")
      });
      return json;
    } catch (err) {
      mountEl.innerHTML = `<div class="cqi-rev-empty" style="color:var(--usep-danger, #b91c1c);">Unable to load 1-year CQI revisit comparison (${escHtml(err && err.message ? err.message : "Error")}).</div>`;
      return null;
    }
  }

  function _ensureModal() {
    const doc = getDoc();
    if (!doc || !doc.body || typeof doc.getElementById !== "function") return null;
    let backdrop = doc.getElementById("cqiRevisitComparisonModal");
    if (!backdrop && typeof doc.createElement === "function") {
      backdrop = doc.createElement("div");
      backdrop.id = "cqiRevisitComparisonModal";
      backdrop.className = "cqi-rev-modal-backdrop";
      backdrop.setAttribute("role", "dialog");
      backdrop.setAttribute("aria-modal", "true");
      backdrop.setAttribute("aria-labelledby", "cqiRevisitModalTitle");
      backdrop.innerHTML = `
        <div class="cqi-rev-modal-dialog">
          <div class="cqi-rev-modal-top">
            <div id="cqiRevisitModalTitle" style="font-size:0.98rem; font-weight:800;">🔄 1-Year CQI Revisit &amp; Comparison</div>
            <button type="button" class="cqi-rev-modal-close" id="cqiRevisitModalCloseBtn" aria-label="Close comparison modal">&times;</button>
          </div>
          <div class="cqi-rev-modal-body" id="cqiRevisitModalBody"></div>
        </div>
      `;
      doc.body.appendChild(backdrop);

      const closeFn = function () {
        closeComparisonModal();
      };
      const closeBtn = doc.getElementById("cqiRevisitModalCloseBtn");
      if (closeBtn && typeof closeBtn.addEventListener === "function") {
        closeBtn.addEventListener("click", closeFn);
      }
      if (typeof backdrop.addEventListener === "function") {
        backdrop.addEventListener("click", function (ev) {
          if (ev && ev.target === backdrop) closeFn();
        });
      }
      if (!state.modalEscBound && typeof doc.addEventListener === "function") {
        state.modalEscBound = true;
        doc.addEventListener("keydown", function (ev) {
          if (ev && ev.key === "Escape") {
            const modal = doc.getElementById("cqiRevisitComparisonModal");
            if (modal && modal.classList && modal.classList.contains("is-open")) {
              closeFn();
            }
          }
        });
      }
    }
    return backdrop;
  }

  function closeComparisonModal() {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return;
    const backdrop = doc.getElementById("cqiRevisitComparisonModal");
    if (backdrop && backdrop.classList) {
      backdrop.classList.remove("is-open");
    }
  }

  async function openComparisonModal(archiveId, courseId) {
    injectStylesOnce();
    const doc = getDoc();
    const backdrop = _ensureModal();
    if (!backdrop || !doc) return null;

    if (backdrop.classList) backdrop.classList.add("is-open");
    const bodyEl = doc.getElementById("cqiRevisitModalBody");
    if (!bodyEl) return null;

    bodyEl.innerHTML = '<div class="cqi-rev-empty">Loading 1-year CQI comparison data...</div>';

    try {
      const json = await _fetchComparison(courseId, archiveId);
      const hasArchive = Boolean(json && (json.archive || json.baseline_clo_metrics) && json.has_archive !== false);
      if (!hasArchive) {
        bodyEl.innerHTML = '<div class="cqi-rev-empty">Archived CQI cycle details could not be found.</div>';
        return json;
      }
      _renderComparisonView(bodyEl, json, {
        archiveId: String(archiveId || (json.archive && json.archive.archive_id) || ""),
        courseId: String(courseId || (json.archive && json.archive.course_id) || "")
      });
      return json;
    } catch (err) {
      bodyEl.innerHTML = `<div class="cqi-rev-empty" style="color:var(--usep-danger, #b91c1c);">Unable to load 1-year CQI comparison (${escHtml(err && err.message ? err.message : "Error")}).</div>`;
      return null;
    }
  }

  return {
    IMPLEMENTATION_STATUSES: IMPLEMENTATION_STATUSES,
    OVERALL_REVISIT_STATUSES: OVERALL_REVISIT_STATUSES,
    loadDashboardBanner: loadDashboardBanner,
    renderDashboardBannerFromData: renderDashboardBannerFromData,
    renderCourseRevisitPanel: renderCourseRevisitPanel,
    openComparisonModal: openComparisonModal,
    closeComparisonModal: closeComparisonModal,
    formatPstDateTime: formatPstDateTime
  };
});
