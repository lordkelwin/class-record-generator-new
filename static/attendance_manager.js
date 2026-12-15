/**
 * USeP College of Engineering — Faculty Attendance Console & Live QR Modal
 * Self-contained IIFE module exposing window.AttendanceManager.
 * Supports Light Mode and Night Mode (html[data-theme="dark"]).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.AttendanceManager = api;
  }
  if (root && typeof root === "object") {
    root.AttendanceManager = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const POLL_INTERVAL_MS = 4000;
  const NO_CLASS_REASONS = [
    "Holiday",
    "University Activity",
    "Weather/Class Suspension",
    "Custom Note"
  ];

  const state = {
    courseId: "",
    data: null,
    isLoading: false,
    isPollingInFlight: false,
    pollTimer: null,
    countdownTimer: null,
    countdownAnchorMs: 0,
    stylesInjected: false,
    escBound: false,
    lastMountEl: null,
    activeModalId: ""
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

  function getCsrfToken() {
    if (root && root.CSRF_TOKEN) return String(root.CSRF_TOKEN);
    const doc = getDoc();
    if (doc && typeof doc.querySelector === "function") {
      const meta = doc.querySelector('meta[name="csrf-token"]');
      if (meta && typeof meta.getAttribute === "function") {
        return String(meta.getAttribute("content") || "");
      }
    }
    return "";
  }

  function escHtml(val) {
    if (val === null || val === undefined) return "";
    return String(val)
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

  function getTodayPstYmd() {
    try {
      const s = new Intl.DateTimeFormat("en-CA", {
        timeZone: "Asia/Manila",
        year: "numeric",
        month: "2-digit",
        day: "2-digit"
      }).format(new Date());
      if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
    } catch (_) {}
    const d = new Date(Date.now() + 8 * 3600 * 1000);
    return d.toISOString().slice(0, 10);
  }

  function getNowPstHm() {
    try {
      const s = new Intl.DateTimeFormat("en-GB", {
        timeZone: "Asia/Manila",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false
      }).format(new Date());
      if (/^\d{2}:\d{2}$/.test(s)) return s;
    } catch (_) {}
    const d = new Date(Date.now() + 8 * 3600 * 1000);
    return d.toISOString().slice(11, 16);
  }

  function formatMmSs(totalSec) {
    const s = Math.max(0, Math.floor(Number(totalSec) || 0));
    const mins = Math.floor(s / 60);
    const secs = s % 60;
    return String(mins).padStart(2, "0") + ":" + String(secs).padStart(2, "0");
  }

  function formatPstShort(raw) {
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
        hour: "numeric",
        minute: "2-digit",
        second: "2-digit",
        hour12: true
      }) + " PST";
    } catch (_) {
      return s;
    }
  }

  function resolveMount(mountIdOrEl) {
    if (mountIdOrEl && typeof mountIdOrEl === "object" && "innerHTML" in mountIdOrEl) {
      state.lastMountEl = mountIdOrEl;
      return mountIdOrEl;
    }
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return null;
    const id = String(mountIdOrEl || "attendanceConsoleMount").trim();
    const el = doc.getElementById(id) || state.lastMountEl;
    if (el) state.lastMountEl = el;
    return el;
  }

  function injectStylesOnce() {
    if (state.stylesInjected) return;
    const doc = getDoc();
    if (!doc || !doc.head || typeof doc.createElement !== "function") return;
    if (typeof doc.getElementById === "function" && doc.getElementById("usepAttendanceStyles")) {
      state.stylesInjected = true;
      return;
    }
    const style = doc.createElement("style");
    style.id = "usepAttendanceStyles";
    style.textContent = [
      ".att-console { display: flex; flex-direction: column; gap: 16px; color: var(--usep-text, #0f172a); }",
      ".att-card { background: var(--usep-surface, #ffffff); border: 1px solid var(--usep-border-subtle, #e2e8f0); border-radius: var(--usep-radius-lg, 14px); padding: 16px 18px; box-shadow: var(--usep-shadow-sm, 0 1px 3px rgba(15,23,42,0.06)); }",
      "html[data-theme=\"dark\"] .att-card { background: #1e293b; border-color: #334155; color: #f8fafc; }",
      ".att-head { display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 12px; border-bottom: 1px solid var(--usep-border-subtle, #e2e8f0); padding-bottom: 12px; margin-bottom: 14px; }",
      "html[data-theme=\"dark\"] .att-head { border-bottom-color: #334155; }",
      ".att-title { margin: 0; font-size: 1.14rem; font-weight: 800; color: var(--usep-text, #0f172a); display: flex; align-items: center; gap: 8px; }",
      ".att-sub { font-size: 0.8rem; color: var(--usep-muted, #64748b); margin-top: 3px; }",
      ".att-toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }",
      ".att-btn { appearance: none; border: 1px solid transparent; border-radius: 8px; padding: 8px 13px; font-family: inherit; font-size: 0.8rem; font-weight: 700; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; transition: background 140ms ease, transform 120ms ease, box-shadow 140ms ease; }",
      ".att-btn:active { transform: scale(0.985); }",
      ".att-btn:disabled { opacity: 0.6; cursor: not-allowed; }",
      ".att-btn--primary { background: var(--usep-maroon, #7f1d1d); color: #ffffff; border-color: var(--usep-maroon-dark, #5f1212); }",
      ".att-btn--primary:hover { background: var(--usep-maroon-light, #991b1b); }",
      "html[data-theme=\"dark\"] .att-btn--primary { background: #be123c; border-color: #fb7185; color: #ffffff; }",
      ".att-btn--makeup { background: var(--usep-warning-bg, #fef3c7); color: var(--usep-warning-dark, #92400e); border-color: var(--usep-warning-border, #fde68a); }",
      "html[data-theme=\"dark\"] .att-btn--makeup { background: rgba(245, 158, 11, 0.2); color: #fde68a; border-color: rgba(251, 191, 36, 0.45); }",
      ".att-btn--secondary { background: var(--usep-surface-subtle, #f8fafc); color: var(--usep-text, #0f172a); border-color: var(--usep-border, #cbd5e1); }",
      "html[data-theme=\"dark\"] .att-btn--secondary { background: #162032; color: #e2e8f0; border-color: #475569; }",
      ".att-btn--danger { background: var(--usep-danger-bg, #fee2e2); color: var(--usep-danger-dark, #991b1b); border-color: var(--usep-danger-border, #fecaca); }",
      "html[data-theme=\"dark\"] .att-btn--danger { background: rgba(244, 63, 94, 0.18); color: #fda4af; border-color: rgba(251, 113, 133, 0.38); }",
      ".att-btn--live { background: var(--usep-success-bg, #dcfce7); color: var(--usep-success-dark, #166534); border-color: var(--usep-success-border, #bbf7d0); }",
      "html[data-theme=\"dark\"] .att-btn--live { background: rgba(16, 185, 129, 0.2); color: #6ee7b7; border-color: rgba(52, 211, 153, 0.45); }",
      ".att-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 14px; }",
      ".att-kpi-card { background: var(--usep-surface-subtle, #f8fafc); border: 1px solid var(--usep-border-subtle, #e2e8f0); border-left: 4px solid var(--usep-primary, #1d4ed8); border-radius: 10px; padding: 11px 13px; }",
      "html[data-theme=\"dark\"] .att-kpi-card { background: #162032; border-color: #334155; }",
      ".att-kpi-card--maroon { border-left-color: var(--usep-maroon, #7f1d1d); }",
      ".att-kpi-card--green { border-left-color: var(--usep-success, #15803d); }",
      ".att-kpi-card--amber { border-left-color: var(--usep-warning, #d97706); }",
      ".att-kpi-card--slate { border-left-color: var(--usep-muted, #64748b); }",
      ".att-kpi-label { font-size: 0.7rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.04em; color: var(--usep-muted, #64748b); }",
      ".att-kpi-val { font-size: 1.38rem; font-weight: 800; margin-top: 3px; color: var(--usep-text, #0f172a); font-variant-numeric: tabular-nums; }",
      ".att-live-banner { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; padding: 11px 14px; border-radius: 10px; background: var(--usep-success-bg, #dcfce7); border: 1px solid var(--usep-success-border, #bbf7d0); color: var(--usep-success-dark, #166534); margin-bottom: 14px; }",
      "html[data-theme=\"dark\"] .att-live-banner { background: rgba(16, 185, 129, 0.14); border-color: rgba(52, 211, 153, 0.36); color: #6ee7b7; }",
      ".att-table-wrap { width: 100%; overflow-x: auto; border: 1px solid var(--usep-border-subtle, #e2e8f0); border-radius: 10px; background: var(--usep-surface, #ffffff); }",
      "html[data-theme=\"dark\"] .att-table-wrap { border-color: #334155; background: #1e293b; }",
      ".att-table { width: 100%; border-collapse: collapse; font-size: 0.8rem; min-width: 720px; }",
      ".att-table th, .att-table td { padding: 8px 10px; border-bottom: 1px solid var(--usep-border-subtle, #e2e8f0); border-right: 1px solid var(--usep-border-subtle, #e2e8f0); vertical-align: top; }",
      "html[data-theme=\"dark\"] .att-table th, html[data-theme=\"dark\"] .att-table td { border-color: #334155; color: #e2e8f0; }",
      ".att-table th { background: var(--usep-surface-subtle, #f8fafc); font-size: 0.73rem; font-weight: 800; color: var(--usep-text-secondary, #334155); text-align: left; white-space: nowrap; }",
      "html[data-theme=\"dark\"] .att-table th { background: #162032; color: #cbd5e1; }",
      ".att-sticky-id { position: sticky; left: 0; z-index: 2; background: inherit; min-width: 105px; font-family: var(--usep-font-mono, monospace); font-weight: 700; }",
      ".att-sticky-name { position: sticky; left: 105px; z-index: 2; background: inherit; min-width: 175px; font-weight: 700; }",
      ".att-table tbody tr { background: var(--usep-surface, #ffffff); }",
      "html[data-theme=\"dark\"] .att-table tbody tr { background: #1e293b; }",
      ".att-table tbody tr:nth-child(even) { background: var(--usep-surface-subtle, #f8fafc); }",
      "html[data-theme=\"dark\"] .att-table tbody tr:nth-child(even) { background: #162032; }",
      ".att-pill { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px; font-size: 0.7rem; font-weight: 800; border: 1px solid transparent; white-space: nowrap; }",
      ".att-pill--present { background: var(--usep-success-bg, #dcfce7); color: var(--usep-success-dark, #166534); border-color: var(--usep-success-border, #bbf7d0); }",
      ".att-pill--tardy { background: var(--usep-warning-bg, #fef3c7); color: var(--usep-warning-dark, #92400e); border-color: var(--usep-warning-border, #fde68a); }",
      ".att-pill--absent { background: var(--usep-danger-bg, #fee2e2); color: var(--usep-danger-dark, #991b1b); border-color: var(--usep-danger-border, #fecaca); }",
      ".att-pill--regular { background: var(--usep-info-bg, #eff6ff); color: var(--usep-info-dark, #1e3a8a); border-color: var(--usep-info-border, #bfdbfe); }",
      ".att-pill--makeup { background: var(--usep-warning-bg, #fef3c7); color: var(--usep-warning-dark, #92400e); border-color: var(--usep-warning-border, #fde68a); }",
      ".att-pill--noclass { background: var(--usep-slate-100, #f1f5f9); color: var(--usep-muted, #64748b); border-color: var(--usep-border, #cbd5e1); }",
      "html[data-theme=\"dark\"] .att-pill--noclass { background: #334155; color: #cbd5e1; border-color: #475569; }",
      ".att-cell { display: flex; flex-direction: column; gap: 4px; min-width: 132px; }",
      ".att-cell-top { display: flex; align-items: center; justify-content: space-between; gap: 4px; }",
      ".att-sig-thumb-btn { appearance: none; border: 1px solid #cbd5e1; background: #ffffff; border-radius: 6px; padding: 2px 4px; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; width: fit-content; }",
      ".att-sig-thumb-btn:hover { border-color: var(--usep-primary, #1d4ed8); }",
      ".att-sig-thumb { max-width: 110px; max-height: 30px; object-fit: contain; display: block; }",
      ".att-ts-text { font-size: 0.67rem; color: var(--usep-muted, #64748b); line-height: 1.25; }",
      ".att-manual-select { font-family: inherit; font-size: 0.72rem; font-weight: 700; padding: 2px 5px; border-radius: 5px; border: 1px solid var(--usep-border, #cbd5e1); background: var(--usep-surface, #ffffff); color: var(--usep-text, #0f172a); }",
      "html[data-theme=\"dark\"] .att-manual-select { background: #0f172a; color: #f8fafc; border-color: #475569; }",
      ".att-modal-backdrop { position: fixed; inset: 0; z-index: 1080; background: rgba(2, 6, 23, 0.66); backdrop-filter: blur(3px); display: none; align-items: center; justify-content: center; padding: 16px; }",
      ".att-modal-backdrop.is-open { display: flex; }",
      ".att-modal-dialog { width: 100%; max-width: 560px; max-height: 92vh; overflow-y: auto; background: var(--usep-surface, #ffffff); color: var(--usep-text, #0f172a); border: 1px solid var(--usep-border, #cbd5e1); border-radius: 14px; box-shadow: 0 24px 56px rgba(2, 6, 23, 0.45); }",
      ".att-modal-dialog--wide { max-width: 860px; }",
      "html[data-theme=\"dark\"] .att-modal-dialog { background: #1e293b; border-color: #475569; color: #f8fafc; }",
      ".att-modal-head { position: sticky; top: 0; z-index: 2; display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 13px 18px; background: var(--usep-surface-subtle, #f8fafc); border-bottom: 1px solid var(--usep-border-subtle, #e2e8f0); }",
      "html[data-theme=\"dark\"] .att-modal-head { background: #162032; border-bottom-color: #334155; }",
      ".att-modal-title { margin: 0; font-size: 1rem; font-weight: 800; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }",
      ".att-modal-close { appearance: none; border: 1px solid var(--usep-border, #cbd5e1); background: var(--usep-surface, #ffffff); color: var(--usep-text, #0f172a); border-radius: 8px; width: 32px; height: 32px; font-size: 1.15rem; font-weight: 800; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; }",
      "html[data-theme=\"dark\"] .att-modal-close { background: #1e293b; color: #f8fafc; border-color: #475569; }",
      ".att-modal-body { padding: 16px 18px; display: flex; flex-direction: column; gap: 14px; }",
      ".att-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }",
      ".att-field { display: flex; flex-direction: column; gap: 5px; }",
      ".att-field label { font-size: 0.74rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.03em; color: var(--usep-text-secondary, #334155); }",
      "html[data-theme=\"dark\"] .att-field label { color: #cbd5e1; }",
      ".att-input, .att-select { width: 100%; box-sizing: border-box; font-family: inherit; font-size: 0.86rem; padding: 8px 10px; border-radius: 8px; border: 1px solid var(--usep-border, #cbd5e1); background: var(--usep-surface, #ffffff); color: var(--usep-text, #0f172a); }",
      "html[data-theme=\"dark\"] .att-input, html[data-theme=\"dark\"] .att-select { background: #0f172a; color: #f8fafc; border-color: #475569; }",
      ".att-qr-grid { display: grid; grid-template-columns: minmax(240px, 310px) 1fr; gap: 18px; align-items: start; }",
      ".att-qr-pad { background: #ffffff !important; color: #0f172a !important; padding: 16px; border-radius: 14px; border: 2px solid #e2e8f0; display: flex; flex-direction: column; align-items: center; justify-content: center; box-shadow: 0 4px 16px rgba(15, 23, 42, 0.12); }",
      ".att-qr-pad svg { width: 100%; max-width: 260px; height: auto; display: block; }",
      ".att-feed-list { max-height: 280px; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; }",
      ".att-feed-item { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 8px 10px; border-radius: 9px; background: var(--usep-surface-subtle, #f8fafc); border: 1px solid var(--usep-border-subtle, #e2e8f0); }",
      "html[data-theme=\"dark\"] .att-feed-item { background: #162032; border-color: #334155; }",
      ".att-empty { padding: 24px 16px; text-align: center; border: 1px dashed var(--usep-border, #cbd5e1); border-radius: 10px; color: var(--usep-muted, #64748b); font-size: 0.85rem; }",
      "@media (max-width: 720px) { .att-qr-grid { grid-template-columns: 1fr; } .att-form-grid { grid-template-columns: 1fr; } }"
    ].join("\n");
    doc.head.appendChild(style);
    state.stylesInjected = true;
  }

  function bindGlobalEscOnce() {
    if (state.escBound) return;
    const doc = getDoc();
    if (!doc || typeof doc.addEventListener !== "function") return;
    state.escBound = true;
    doc.addEventListener("keydown", function (ev) {
      if (ev && ev.key === "Escape" && state.activeModalId) {
        closeModal(state.activeModalId);
      }
    });
  }

  function ensureModalContainer(id, wide) {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function" || typeof doc.createElement !== "function") return null;
    let el = doc.getElementById(id);
    if (!el) {
      el = doc.createElement("div");
      el.id = id;
      el.className = "att-modal-backdrop";
      el.setAttribute("role", "dialog");
      el.setAttribute("aria-modal", "true");
      if (doc.body && typeof doc.body.appendChild === "function") {
        doc.body.appendChild(el);
      }
      if (typeof el.addEventListener === "function") {
        el.addEventListener("click", function (ev) {
          if (ev && ev.target === el) closeModal(id);
        });
      }
    }
    el._isWide = Boolean(wide);
    return el;
  }

  function openModalElement(id) {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return;
    const el = doc.getElementById(id);
    if (!el) return;
    if (el.classList && typeof el.classList.add === "function") {
      el.classList.add("is-open");
    } else {
      el.className = (el.className || "").replace(/\bis-open\b/g, "").trim() + " is-open";
    }
    state.activeModalId = id;
    syncPollingState();
  }

  function closeModal(id) {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return;
    const targetIds = id ? [id] : ["attStartQrModal", "attNoClassModal", "attLiveQrModal", "attSigInspectModal"];
    targetIds.forEach(function (mid) {
      const el = doc.getElementById(mid);
      if (!el) return;
      if (el.classList && typeof el.classList.remove === "function") {
        el.classList.remove("is-open");
      } else {
        el.className = (el.className || "").replace(/\bis-open\b/g, "").trim();
      }
      if (state.activeModalId === mid) state.activeModalId = "";
    });
    if (!id || id === "attLiveQrModal") {
      stopCountdownTimer();
    }
    syncPollingState();
  }

  function isAttendanceUiVisible() {
    const doc = getDoc();
    if (!doc || doc.hidden) return false;
    if (typeof doc.getElementById === "function") {
      const tab = doc.getElementById("tab-attendance");
      if (tab && tab.classList && typeof tab.classList.contains === "function" && tab.classList.contains("active")) {
        return true;
      }
      const qrModal = doc.getElementById("attLiveQrModal");
      if (qrModal && qrModal.classList && typeof qrModal.classList.contains === "function" && qrModal.classList.contains("is-open")) {
        return true;
      }
    }
    return false;
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
    state.isPollingInFlight = false;
  }

  function startPolling() {
    if (state.pollTimer || !state.courseId) return;
    state.pollTimer = setInterval(function () {
      if (!state.courseId || !isAttendanceUiVisible()) {
        if (!state.courseId) stopPolling();
        return;
      }
      pollAttendanceBackground();
    }, POLL_INTERVAL_MS);
  }

  function syncPollingState() {
    if (state.courseId && isAttendanceUiVisible()) {
      startPolling();
    } else if (!state.courseId) {
      stopPolling();
    }
  }

  function stopCountdownTimer() {
    if (state.countdownTimer) {
      clearInterval(state.countdownTimer);
      state.countdownTimer = null;
    }
  }

  function getActiveSession(data) {
    const d = data || state.data;
    if (!d) return null;
    if (d.active_session && typeof d.active_session === "object") {
      return d.active_session;
    }
    const sessions = Array.isArray(d.sessions) ? d.sessions : [];
    return sessions.find(function (s) { return s && s.status === "active"; }) || null;
  }

  function computeKpis(data) {
    const d = data || {};
    const k = d.kpis || d.summary || {};
    const sessions = Array.isArray(d.sessions) ? d.sessions : [];
    const roster = Array.isArray(d.roster) ? d.roster : (Array.isArray(d.students) ? d.students : []);
    const conducted = sessions.filter(function (s) {
      return s && s.session_type !== "no_class" && s.status !== "no_class";
    });
    const noClass = sessions.filter(function (s) {
      return s && (s.session_type === "no_class" || s.status === "no_class");
    });
    const makeUp = sessions.filter(function (s) {
      return s && s.session_type === "make_up";
    });
    let avgPct = k.average_attendance_pct !== undefined ? k.average_attendance_pct : k.avg_attendance_pct;
    if (avgPct === undefined) {
      if (roster.length > 0 && conducted.length > 0) {
        const sum = roster.reduce(function (acc, st) { return acc + Number(st.attendance_pct || 0); }, 0);
        avgPct = Math.round((sum / roster.length) * 10) / 10;
      } else {
        avgPct = 0;
      }
    }
    return {
      enrolled_students: Number(k.enrolled_students !== undefined ? k.enrolled_students : (k.total_students !== undefined ? k.total_students : roster.length)),
      conducted_sessions: Number(k.conducted_sessions !== undefined ? k.conducted_sessions : (k.total_sessions !== undefined ? k.total_sessions : conducted.length)),
      average_attendance_pct: Number(avgPct || 0),
      no_class_days: Number(k.no_class_days !== undefined ? k.no_class_days : (k.no_class_count !== undefined ? k.no_class_count : noClass.length)),
      make_up_classes: Number(k.make_up_classes !== undefined ? k.make_up_classes : (k.make_up_count !== undefined ? k.make_up_count : makeUp.length))
    };
  }

  function getSessionTypeBadgeHtml(sess) {
    if (!sess) return "";
    if (sess.session_type === "no_class" || sess.status === "no_class") {
      return '<span class="att-pill att-pill--noclass">🚫 No Class</span>';
    }
    if (sess.session_type === "make_up") {
      return '<span class="att-pill att-pill--makeup">📅 Make-Up Class</span>';
    }
    return '<span class="att-pill att-pill--regular">📘 Regular Class</span>';
  }

  function getStatusPillHtml(status) {
    const s = String(status || "").trim();
    const low = s.toLowerCase();
    if (low === "present") return '<span class="att-pill att-pill--present">Present</span>';
    if (low === "tardy") return '<span class="att-pill att-pill--tardy">Tardy</span>';
    if (low === "absent") return '<span class="att-pill att-pill--absent">Absent</span>';
    return '<span class="att-pill att-pill--noclass">' + escHtml(s || "Pending") + "</span>";
  }

  function getLiveWindowText(sess) {
    if (!sess) return "Session Closed";
    if (sess.status !== "active") return "Session Closed";
    const win = sess.window || sess.window_info || {};
    const dtSec = Math.max(0, Math.floor((Date.now() - (state.countdownAnchorMs || Date.now())) / 1000));
    const presLeft = Math.max(0, Number(win.present_remaining_sec || 0) - dtSec);
    const tardyLeft = Math.max(0, Number(win.tardy_remaining_sec || 0) - dtSec);
    if (presLeft > 0) {
      return "Present Window: " + formatMmSs(presLeft) + " left · Tardy closes in " + formatMmSs(tardyLeft);
    }
    if (tardyLeft > 0) {
      return "Tardy Window: " + formatMmSs(tardyLeft) + " left";
    }
    return "Check-In Window Elapsed — Ready to End Session";
  }

  function renderRosterTable(dataOrOpts, mountIdOrEl) {
    injectStylesOnce();
    const mountEl = resolveMount(mountIdOrEl || (dataOrOpts && dataOrOpts.mountEl));
    if (!mountEl) return "";

    const data = (dataOrOpts && dataOrOpts.sessions) ? dataOrOpts : (state.data || {});
    if (dataOrOpts && dataOrOpts.sessions) {
      state.data = dataOrOpts;
      state.countdownAnchorMs = Date.now();
    }

    const sessions = Array.isArray(data.sessions) ? data.sessions : [];
    const roster = Array.isArray(data.roster) ? data.roster : (Array.isArray(data.students) ? data.students : []);
    const kpis = computeKpis(data);
    const activeSess = getActiveSession(data);

    let liveBannerHtml = "";
    if (activeSess) {
      const recCount = activeSess.records ? Object.keys(activeSess.records).length : Number(activeSess.recorded_count || 0);
      liveBannerHtml =
        '<div class="att-live-banner">' +
          "<div>" +
            '<strong>📡 Live QR Session Active:</strong> ' +
            getSessionTypeBadgeHtml(activeSess) + " " +
            escHtml(activeSess.session_date || "") + " &middot; " +
            '<span id="attInlineCountdown">' + escHtml(getLiveWindowText(activeSess)) + "</span> &middot; " +
            "<strong>" + recCount + " / " + kpis.enrolled_students + "</strong> confirmed" +
          "</div>" +
          '<div class="att-toolbar">' +
            '<button type="button" class="att-btn att-btn--live" data-att-action="view-qr">View Active QR</button>' +
            '<button type="button" class="att-btn att-btn--danger" data-att-action="end-session" data-session-id="' + escHtml(activeSess.session_id) + '">⏹ End Session</button>' +
          "</div>" +
        "</div>";
    }

    let tableHtml = "";
    if (!roster.length) {
      tableHtml = '<div class="att-empty">No enrolled students found in this course roster yet. Add students in Step 4 (Class Record) or import a roster first.</div>';
    } else {
      const sessionHeaders = sessions.map(function (sess) {
        const isNoClass = sess.session_type === "no_class" || sess.status === "no_class";
        const isActive = sess.status === "active";
        return (
          '<th data-session-col="' + escHtml(sess.session_id) + '">' +
            '<div style="display:flex;flex-direction:column;gap:3px;">' +
              "<span>" + escHtml(sess.session_date || "—") + "</span>" +
              "<div>" + getSessionTypeBadgeHtml(sess) + "</div>" +
              (sess.session_label ? '<span style="font-weight:600;font-size:0.68rem;opacity:0.85;">' + escHtml(sess.session_label) + "</span>" : "") +
              (isNoClass && sess.no_class_reason ? '<span style="font-weight:600;font-size:0.67rem;opacity:0.8;">' + escHtml(sess.no_class_reason) + "</span>" : "") +
              (isActive ? '<span class="att-pill att-pill--present">● LIVE</span>' : "") +
            "</div>" +
          "</th>"
        );
      }).join("");

      const rowsHtml = roster.map(function (st) {
        const sid = String(st.student_id || "");
        const fullName = String(st.full_name || st.name || "—");
        const sessMap = st.sessions || st.records || st.attendance_by_session || {};

        let pCount = 0;
        let tCount = 0;
        let aCount = 0;

        const cellsHtml = sessions.map(function (sess) {
          const isNoClass = sess.session_type === "no_class" || sess.status === "no_class";
          if (isNoClass) {
            return (
              "<td>" +
                '<div class="att-cell">' +
                  '<span class="att-pill att-pill--noclass">No Class</span>' +
                  (sess.no_class_reason ? '<span class="att-ts-text">' + escHtml(sess.no_class_reason) + "</span>" : "") +
                "</div>" +
              "</td>"
            );
          }

          const rec = (sessMap && sessMap[sess.session_id]) ||
            (sess.records && (sess.records[sid.toLowerCase()] || sess.records[sid])) ||
            null;
          const statusVal = rec && rec.status ? String(rec.status) : (sess.status === "closed" ? "Absent" : "Pending");
          const low = statusVal.toLowerCase();
          if (low === "present") pCount += 1;
          else if (low === "tardy") tCount += 1;
          else if (low === "absent") aCount += 1;

          const sigSrc = rec ? (rec.signature_data_uri || rec.signature_data || rec.signature_url || "") : "";
          const pstTs = rec ? (rec.checked_in_display_pst || (rec.checked_in_at ? formatPstShort(rec.checked_in_at) : "")) : "";
          const verHash = rec ? (rec.verification_hash || "") : "";

          let sigHtml = "";
          if (sigSrc) {
            sigHtml =
              '<button type="button" class="att-sig-thumb-btn" title="Click to inspect student e-signature" ' +
                'data-att-inspect-sig="1" ' +
                'data-student-name="' + escHtml(fullName) + '" ' +
                'data-student-id="' + escHtml(sid) + '" ' +
                'data-status="' + escHtml(statusVal) + '" ' +
                'data-pst="' + escHtml(pstTs) + '" ' +
                'data-hash="' + escHtml(verHash) + '" ' +
                'data-sig-src="' + escHtml(sigSrc) + '">' +
                '<img class="att-sig-thumb" src="' + escHtml(sigSrc) + '" alt="E-Signature of ' + escHtml(fullName) + '" />' +
              "</button>";
          }

          const selectHtml =
            '<select class="att-manual-select" aria-label="Manual status for ' + escHtml(fullName) + '" ' +
              'data-att-manual-session="' + escHtml(sess.session_id) + '" ' +
              'data-att-manual-student="' + escHtml(sid) + '">' +
              '<option value=""' + (low === "pending" ? " selected" : "") + ">Override...</option>" +
              '<option value="Present"' + (low === "present" ? " selected" : "") + ">Present</option>" +
              '<option value="Tardy"' + (low === "tardy" ? " selected" : "") + ">Tardy</option>" +
              '<option value="Absent"' + (low === "absent" ? " selected" : "") + ">Absent</option>" +
            "</select>";

          return (
            "<td>" +
              '<div class="att-cell">' +
                '<div class="att-cell-top">' +
                  getStatusPillHtml(statusVal) +
                  selectHtml +
                "</div>" +
                sigHtml +
                (pstTs ? '<span class="att-ts-text">' + escHtml(pstTs) + "</span>" : "") +
              "</div>" +
            "</td>"
          );
        }).join("");

        const finalP = st.present_count !== undefined ? Number(st.present_count) : pCount;
        const finalT = st.tardy_count !== undefined ? Number(st.tardy_count) : tCount;
        const finalA = st.absent_count !== undefined ? Number(st.absent_count) : aCount;
        const denom = finalP + finalT + finalA;
        const pct = st.attendance_pct !== undefined
          ? Number(st.attendance_pct)
          : (denom > 0 ? Math.round(((finalP + finalT) / denom) * 1000) / 10 : 100);
        const pctCls = pct >= 80 ? "att-pill--present" : (pct >= 60 ? "att-pill--tardy" : "att-pill--absent");

        return (
          '<tr data-student-row="' + escHtml(sid) + '">' +
            '<td class="att-sticky-id">' + escHtml(sid) + "</td>" +
            '<td class="att-sticky-name">' + escHtml(fullName) + "</td>" +
            cellsHtml +
            '<td style="text-align:center;font-weight:800;">' + finalP + "</td>" +
            '<td style="text-align:center;font-weight:800;">' + finalT + "</td>" +
            '<td style="text-align:center;font-weight:800;">' + finalA + "</td>" +
            '<td style="text-align:center;"><span class="att-pill ' + pctCls + '">' + pct.toFixed(1) + "%</span></td>" +
          "</tr>"
        );
      }).join("");

      tableHtml =
        '<div class="att-table-wrap">' +
          '<table class="att-table" id="attRosterMatrixTable">' +
            "<thead><tr>" +
              '<th class="att-sticky-id">Student ID</th>' +
              '<th class="att-sticky-name">Full Name</th>' +
              sessionHeaders +
              '<th style="text-align:center;">Present</th>' +
              '<th style="text-align:center;">Tardy</th>' +
              '<th style="text-align:center;">Absent</th>' +
              '<th style="text-align:center;">Attendance %</th>' +
            "</tr></thead>" +
            "<tbody>" + rowsHtml + "</tbody>" +
          "</table>" +
        "</div>";
    }

    const html =
      '<div class="att-console">' +
        '<div class="att-card">' +
          '<div class="att-head">' +
            "<div>" +
              '<h2 class="att-title"><span>📱</span> Live QR Attendance Console</h2>' +
              '<div class="att-sub">Philippine Standard Time (Asia/Manila) verified check-in, cursive e-signature receipts, and single-device anti-proxy lock.</div>' +
            "</div>" +
            '<div class="att-toolbar">' +
              (activeSess ? '<button type="button" class="att-btn att-btn--live" data-att-action="view-qr">📡 View Active QR</button>' : "") +
              '<button type="button" class="att-btn att-btn--primary" data-att-action="start-regular">📱 Start QR Attendance</button>' +
              '<button type="button" class="att-btn att-btn--makeup" data-att-action="start-makeup">📅 Make-Up Class</button>' +
              '<button type="button" class="att-btn att-btn--secondary" data-att-action="no-class">🚫 Mark No Class</button>' +
              '<button type="button" class="att-btn att-btn--secondary" data-att-action="export-xlsx">📊 Export .xlsx</button>' +
              '<button type="button" class="att-btn att-btn--secondary" data-att-action="export-pdf">📄 Export .pdf</button>' +
            "</div>" +
          "</div>" +
          '<div class="att-kpi-grid">' +
            '<div class="att-kpi-card"><div class="att-kpi-label">Enrolled Students</div><div class="att-kpi-val">' + kpis.enrolled_students + "</div></div>" +
            '<div class="att-kpi-card att-kpi-card--maroon"><div class="att-kpi-label">Conducted Sessions</div><div class="att-kpi-val">' + kpis.conducted_sessions + "</div></div>" +
            '<div class="att-kpi-card att-kpi-card--green"><div class="att-kpi-label">Average Attendance %</div><div class="att-kpi-val">' + kpis.average_attendance_pct.toFixed(1) + "%</div></div>" +
            '<div class="att-kpi-card att-kpi-card--slate"><div class="att-kpi-label">No Class Days</div><div class="att-kpi-val">' + kpis.no_class_days + "</div></div>" +
            '<div class="att-kpi-card att-kpi-card--amber"><div class="att-kpi-label">Make-Up Classes</div><div class="att-kpi-val">' + kpis.make_up_classes + "</div></div>" +
          "</div>" +
          liveBannerHtml +
          tableHtml +
        "</div>" +
      "</div>";

    mountEl.innerHTML = html;
    bindMountEvents(mountEl);
    if (activeSess) startInlineCountdown();
    return html;
  }

  function startInlineCountdown() {
    if (state.countdownTimer) return;
    state.countdownTimer = setInterval(function () {
      const doc = getDoc();
      if (!doc || typeof doc.getElementById !== "function") return;
      const activeSess = getActiveSession(state.data);
      if (!activeSess) {
        stopCountdownTimer();
        return;
      }
      const txt = getLiveWindowText(activeSess);
      const inlineEl = doc.getElementById("attInlineCountdown");
      if (inlineEl) inlineEl.textContent = txt;
      const modalCdEl = doc.getElementById("attModalCountdown");
      if (modalCdEl) modalCdEl.textContent = txt;
    }, 1000);
  }

  function findClosestAttr(target, attrName) {
    let cur = target;
    while (cur) {
      if (typeof cur.getAttribute === "function" && cur.getAttribute(attrName) !== null && cur.getAttribute(attrName) !== undefined) {
        return cur;
      }
      cur = cur.parentNode || cur.parentElement || null;
    }
    return null;
  }

  function bindMountEvents(mountEl) {
    if (!mountEl || typeof mountEl.addEventListener !== "function") return;
    if (mountEl._attBound) return;
    mountEl._attBound = true;

    mountEl.addEventListener("click", function (ev) {
      const target = ev && ev.target;
      if (!target) return;
      const actionBtn = typeof target.closest === "function"
        ? target.closest("[data-att-action]")
        : findClosestAttr(target, "data-att-action");
      if (actionBtn && typeof actionBtn.getAttribute === "function") {
        const act = actionBtn.getAttribute("data-att-action");
        if (act === "start-regular") return openStartQrModal("regular");
        if (act === "start-makeup") return openStartQrModal("make_up");
        if (act === "no-class") return openNoClassModal();
        if (act === "view-qr") return openActiveQrModal();
        if (act === "export-xlsx") return exportAttendance("xlsx");
        if (act === "export-pdf") return exportAttendance("pdf");
        if (act === "end-session") {
          const sid = actionBtn.getAttribute("data-session-id");
          return endSession(sid);
        }
      }
      const sigBtn = typeof target.closest === "function"
        ? target.closest("[data-att-inspect-sig]")
        : findClosestAttr(target, "data-att-inspect-sig");
      if (sigBtn && typeof sigBtn.getAttribute === "function") {
        openSignatureInspectModal({
          full_name: sigBtn.getAttribute("data-student-name"),
          student_id: sigBtn.getAttribute("data-student-id"),
          status: sigBtn.getAttribute("data-status"),
          checked_in_display_pst: sigBtn.getAttribute("data-pst"),
          verification_hash: sigBtn.getAttribute("data-hash"),
          signature_data_uri: sigBtn.getAttribute("data-sig-src")
        });
      }
    });

    mountEl.addEventListener("change", function (ev) {
      const sel = ev && ev.target;
      if (!sel || typeof sel.getAttribute !== "function") return;
      const sessId = sel.getAttribute("data-att-manual-session");
      const studId = sel.getAttribute("data-att-manual-student");
      if (!sessId || !studId || !sel.value) return;
      setManualStatus(sessId, studId, sel.value);
    });
  }

  async function loadForCourse(courseId, opts) {
    injectStylesOnce();
    bindGlobalEscOnce();
    const cid = String(courseId || "").trim();
    if (!cid) return null;
    const isCourseChanged = state.courseId && state.courseId !== cid;
    if (isCourseChanged) {
      stopPolling();
      stopCountdownTimer();
    }
    state.courseId = cid;
    const mountEl = resolveMount(opts && opts.mountEl);

    if (opts && opts.data) {
      state.data = opts.data;
      state.countdownAnchorMs = Date.now();
      renderRosterTable(opts.data, mountEl);
      syncPollingState();
      return opts.data;
    }

    const fetchFn = getFetch();
    if (!fetchFn) return null;
    if (mountEl && !state.data) {
      mountEl.innerHTML = '<div class="att-card"><div class="att-empty">Loading course attendance data...</div></div>';
    }
    state.isLoading = true;
    try {
      const res = await fetchFn("/api/courses/" + encodeURIComponent(cid) + "/attendance");
      if (!res.ok) {
        const err = await res.json().catch(function () { return {}; });
        if (mountEl) {
          mountEl.innerHTML = '<div class="att-card"><div class="att-empty">' + escHtml(err.error || "Unable to load attendance console.") + "</div></div>";
        }
        return null;
      }
      const data = await res.json();
      state.data = data;
      state.countdownAnchorMs = Date.now();
      renderRosterTable(data, mountEl);
      syncPollingState();
      return data;
    } catch (_) {
      if (mountEl) {
        mountEl.innerHTML = '<div class="att-card"><div class="att-empty">Network error loading attendance console.</div></div>';
      }
      return null;
    } finally {
      state.isLoading = false;
    }
  }

  async function pollAttendanceBackground() {
    const cid = state.courseId;
    const fetchFn = getFetch();
    if (!cid || !fetchFn || state.isPollingInFlight || state.isLoading) return;
    const doc = getDoc();
    if (doc && doc.activeElement && doc.activeElement.classList && typeof doc.activeElement.classList.contains === "function" && doc.activeElement.classList.contains("att-manual-select")) {
      return;
    }
    state.isPollingInFlight = true;
    try {
      const res = await fetchFn("/api/courses/" + encodeURIComponent(cid) + "/attendance?bg=1", {
        headers: { "X-Idle-Ignore": "1" }
      });
      if (!res.ok) return;
      const data = await res.json();
      if (state.courseId !== cid) return;
      state.data = data;
      state.countdownAnchorMs = Date.now();
      renderRosterTable(data);
      updateActiveQrModalContent();
    } catch (_) {
    } finally {
      state.isPollingInFlight = false;
    }
  }

  function reset() {
    stopPolling();
    stopCountdownTimer();
    state.courseId = "";
    state.data = null;
    state.isLoading = false;
    state.isPollingInFlight = false;
    closeModal();
    const doc = getDoc();
    const mount = (doc && typeof doc.getElementById === "function" && doc.getElementById("attendanceConsoleMount")) || state.lastMountEl;
    if (mount) {
      mount.innerHTML = "";
    }
  }

  function openStartQrModal(defaultType) {
    injectStylesOnce();
    bindGlobalEscOnce();
    const sType = defaultType === "make_up" ? "make_up" : "regular";
    const modal = ensureModalContainer("attStartQrModal", false);
    if (!modal) return;
    const todayYmd = getTodayPstYmd();
    const nowHm = getNowPstHm();

    modal.innerHTML =
      '<div class="att-modal-dialog">' +
        '<div class="att-modal-head">' +
          '<h3 class="att-modal-title">' + (sType === "make_up" ? "📅 Schedule / Start Make-Up Class QR" : "📱 Start Live QR Attendance") + "</h3>" +
          '<button type="button" class="att-modal-close" data-att-close="attStartQrModal" aria-label="Close">&times;</button>' +
        "</div>" +
        '<form id="attStartQrForm" class="att-modal-body">' +
          '<div class="att-form-grid">' +
            '<div class="att-field">' +
              '<label for="attStartType">Class Type</label>' +
              '<select id="attStartType" class="att-select">' +
                '<option value="regular"' + (sType === "regular" ? " selected" : "") + ">Regular Class</option>" +
                '<option value="make_up"' + (sType === "make_up" ? " selected" : "") + ">Make-Up Class</option>" +
              "</select>" +
            "</div>" +
            '<div class="att-field">' +
              '<label for="attStartDate">Session Date (PST)</label>' +
              '<input type="date" id="attStartDate" class="att-input" value="' + escHtml(todayYmd) + '" required />' +
            "</div>" +
            '<div class="att-field" id="attStartTimeWrap" style="' + (sType === "make_up" ? "" : "display:none;") + '">' +
              '<label for="attStartTime">Make-Up Start Time (PST)</label>' +
              '<input type="time" id="attStartTime" class="att-input" value="' + escHtml(nowHm) + '" />' +
            "</div>" +
            '<div class="att-field">' +
              '<label for="attSessionLabel">Session Label (Optional)</label>' +
              '<input type="text" id="attSessionLabel" class="att-input" placeholder="e.g. Week 8 Lecture" />' +
            "</div>" +
            '<div class="att-field">' +
              '<label for="attPresentCutoff">Present Cutoff (minutes)</label>' +
              '<input type="number" id="attPresentCutoff" class="att-input" min="1" max="180" value="15" required />' +
            "</div>" +
            '<div class="att-field">' +
              '<label for="attTardyCutoff">Tardy Cutoff (minutes)</label>' +
              '<input type="number" id="attTardyCutoff" class="att-input" min="1" max="360" value="30" required />' +
            "</div>" +
          "</div>" +
          '<div id="attStartQrError" style="color:var(--usep-danger,#b91c1c);font-size:0.8rem;font-weight:700;display:none;"></div>' +
          '<div style="display:flex;justify-content:flex-end;gap:8px;">' +
            '<button type="button" class="att-btn att-btn--secondary" data-att-close="attStartQrModal">Cancel</button>' +
            '<button type="submit" id="attStartSubmitBtn" class="att-btn att-btn--primary">Generate Live QR Code</button>' +
          "</div>" +
        "</form>" +
      "</div>";

    bindModalGenericActions(modal, "attStartQrModal");
    const doc = getDoc();
    const typeSel = doc && typeof doc.getElementById === "function" ? doc.getElementById("attStartType") : null;
    const timeWrap = doc && typeof doc.getElementById === "function" ? doc.getElementById("attStartTimeWrap") : null;
    if (typeSel && timeWrap && typeof typeSel.addEventListener === "function") {
      typeSel.addEventListener("change", function () {
        timeWrap.style.display = typeSel.value === "make_up" ? "" : "none";
      });
    }

    const form = doc && typeof doc.getElementById === "function" ? doc.getElementById("attStartQrForm") : null;
    if (form && typeof form.addEventListener === "function") {
      form.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const errEl = doc.getElementById("attStartQrError");
        const submitBtn = doc.getElementById("attStartSubmitBtn");
        const chosenType = (doc.getElementById("attStartType") && doc.getElementById("attStartType").value) || "regular";
        const sessionDate = (doc.getElementById("attStartDate") && doc.getElementById("attStartDate").value) || todayYmd;
        const startTime = (doc.getElementById("attStartTime") && doc.getElementById("attStartTime").value) || "";
        const label = (doc.getElementById("attSessionLabel") && doc.getElementById("attSessionLabel").value.trim()) || "";
        const presentCutoff = Number((doc.getElementById("attPresentCutoff") && doc.getElementById("attPresentCutoff").value) || 15);
        const tardyCutoff = Number((doc.getElementById("attTardyCutoff") && doc.getElementById("attTardyCutoff").value) || 30);

        if (tardyCutoff < presentCutoff) {
          if (errEl) {
            errEl.textContent = "Tardy cutoff must be greater than or equal to Present cutoff.";
            errEl.style.display = "block";
          }
          return;
        }
        if (errEl) errEl.style.display = "none";
        if (submitBtn) submitBtn.disabled = true;
        try {
          const fetchFn = getFetch();
          const res = await fetchFn("/api/courses/" + encodeURIComponent(state.courseId) + "/attendance/sessions", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-CSRF-Token": getCsrfToken()
            },
            body: JSON.stringify({
              session_type: chosenType,
              session_date: sessionDate,
              start_time: chosenType === "make_up" ? startTime : "",
              label: label,
              present_cutoff_min: presentCutoff,
              tardy_cutoff_min: tardyCutoff,
              close_previous: true
            })
          });
          const payload = await res.json().catch(function () { return {}; });
          if (!res.ok) {
            if (errEl) {
              errEl.textContent = payload.error || "Failed to start QR attendance session.";
              errEl.style.display = "block";
            }
            return;
          }
          if (payload.attendance) {
            state.data = payload.attendance;
            if (!state.data.active_session && payload.session) {
              state.data.active_session = payload.session;
            }
          } else {
            await loadForCourse(state.courseId);
          }
          state.countdownAnchorMs = Date.now();
          renderRosterTable(state.data);
          closeModal("attStartQrModal");
          openActiveQrModal();
          toast("Live QR attendance session started.", "success");
        } catch (_) {
          if (errEl) {
            errEl.textContent = "Network error starting attendance session.";
            errEl.style.display = "block";
          }
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    }

    openModalElement("attStartQrModal");
  }

  function openNoClassModal() {
    injectStylesOnce();
    bindGlobalEscOnce();
    const modal = ensureModalContainer("attNoClassModal", false);
    if (!modal) return;
    const todayYmd = getTodayPstYmd();
    const optionsHtml = NO_CLASS_REASONS.map(function (r) {
      return '<option value="' + escHtml(r) + '">' + escHtml(r) + "</option>";
    }).join("");

    modal.innerHTML =
      '<div class="att-modal-dialog">' +
        '<div class="att-modal-head">' +
          '<h3 class="att-modal-title">🚫 Mark No Class Conducted</h3>' +
          '<button type="button" class="att-modal-close" data-att-close="attNoClassModal" aria-label="Close">&times;</button>' +
        "</div>" +
        '<form id="attNoClassForm" class="att-modal-body">' +
          '<p style="margin:0;font-size:0.82rem;color:var(--usep-muted,#64748b);">Recording a No Class day logs zero absences and excludes the date from student attendance percentages.</p>' +
          '<div class="att-field">' +
            '<label for="attNoClassDate">Date (PST)</label>' +
            '<input type="date" id="attNoClassDate" class="att-input" value="' + escHtml(todayYmd) + '" required />' +
          "</div>" +
          '<div class="att-field">' +
            '<label for="attNoClassReason">Reason</label>' +
            '<select id="attNoClassReason" class="att-select">' + optionsHtml + "</select>" +
          "</div>" +
          '<div class="att-field">' +
            '<label for="attNoClassNote">Custom Note / Details</label>' +
            '<input type="text" id="attNoClassNote" class="att-input" placeholder="Optional details (required if Custom Note selected)" />' +
          "</div>" +
          '<div id="attNoClassError" style="color:var(--usep-danger,#b91c1c);font-size:0.8rem;font-weight:700;display:none;"></div>' +
          '<div style="display:flex;justify-content:flex-end;gap:8px;">' +
            '<button type="button" class="att-btn att-btn--secondary" data-att-close="attNoClassModal">Cancel</button>' +
            '<button type="submit" id="attNoClassSubmitBtn" class="att-btn att-btn--primary">Save No Class Day</button>' +
          "</div>" +
        "</form>" +
      "</div>";

    bindModalGenericActions(modal, "attNoClassModal");
    const doc = getDoc();
    const form = doc && typeof doc.getElementById === "function" ? doc.getElementById("attNoClassForm") : null;
    if (form && typeof form.addEventListener === "function") {
      form.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const errEl = doc.getElementById("attNoClassError");
        const submitBtn = doc.getElementById("attNoClassSubmitBtn");
        const sessionDate = (doc.getElementById("attNoClassDate") && doc.getElementById("attNoClassDate").value) || todayYmd;
        const reason = (doc.getElementById("attNoClassReason") && doc.getElementById("attNoClassReason").value) || "Holiday";
        const customNote = (doc.getElementById("attNoClassNote") && doc.getElementById("attNoClassNote").value.trim()) || "";

        if (reason === "Custom Note" && !customNote) {
          if (errEl) {
            errEl.textContent = "Please enter details for Custom Note.";
            errEl.style.display = "block";
          }
          return;
        }
        if (errEl) errEl.style.display = "none";
        if (submitBtn) submitBtn.disabled = true;
        try {
          const fetchFn = getFetch();
          const res = await fetchFn("/api/courses/" + encodeURIComponent(state.courseId) + "/attendance/no-class", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-CSRF-Token": getCsrfToken()
            },
            body: JSON.stringify({
              session_date: sessionDate,
              reason: reason,
              custom_note: customNote
            })
          });
          const payload = await res.json().catch(function () { return {}; });
          if (!res.ok) {
            if (errEl) {
              errEl.textContent = payload.error || "Failed to record No Class day.";
              errEl.style.display = "block";
            }
            return;
          }
          if (payload.attendance) {
            state.data = payload.attendance;
            renderRosterTable(state.data);
          } else {
            await loadForCourse(state.courseId);
          }
          closeModal("attNoClassModal");
          toast("No Class Conducted recorded — zero absences logged.", "success");
        } catch (_) {
          if (errEl) {
            errEl.textContent = "Network error saving No Class day.";
            errEl.style.display = "block";
          }
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    }

    openModalElement("attNoClassModal");
  }

  function renderLiveFeedItemsHtml(activeSess) {
    const recordsObj = (activeSess && activeSess.records) || {};
    const list = Object.values(recordsObj).sort(function (a, b) {
      return String(b.checked_in_at || "").localeCompare(String(a.checked_in_at || ""));
    });
    if (!list.length) {
      return '<div class="att-empty">Waiting for students to scan the QR code and confirm attendance...</div>';
    }
    return list.map(function (r) {
      const sigSrc = r.signature_data_uri || r.signature_data || r.signature_url || "";
      const pstTs = r.checked_in_display_pst || formatPstShort(r.checked_in_at);
      return (
        '<div class="att-feed-item">' +
          '<div style="display:flex;flex-direction:column;gap:2px;min-width:0;">' +
            '<div style="font-weight:800;font-size:0.84rem;">' + escHtml(r.full_name || r.student_id) + "</div>" +
            '<div style="font-size:0.74rem;color:var(--usep-muted,#64748b);">' + escHtml(r.student_id || "") + " &middot; " + escHtml(pstTs) + "</div>" +
          "</div>" +
          '<div style="display:flex;align-items:center;gap:8px;flex-shrink:0;">' +
            (sigSrc ? '<div style="background:#ffffff;border:1px solid #cbd5e1;border-radius:6px;padding:2px 5px;"><img src="' + escHtml(sigSrc) + '" alt="Signature" style="max-height:28px;max-width:92px;display:block;" /></div>' : "") +
            getStatusPillHtml(r.status || "Present") +
          "</div>" +
        "</div>"
      );
    }).join("");
  }

  function updateActiveQrModalContent() {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return;
    const modal = doc.getElementById("attLiveQrModal");
    if (!modal || !modal.classList || !modal.classList.contains("is-open")) return;
    const activeSess = getActiveSession(state.data);
    if (!activeSess) return;
    const kpis = computeKpis(state.data);
    const recCount = activeSess.records ? Object.keys(activeSess.records).length : Number(activeSess.recorded_count || 0);
    const countEl = doc.getElementById("attModalConfirmedCount");
    if (countEl) countEl.textContent = recCount + " / " + kpis.enrolled_students + " Students Confirmed";
    const feedEl = doc.getElementById("attModalLiveFeed");
    if (feedEl) feedEl.innerHTML = renderLiveFeedItemsHtml(activeSess);
    const cdEl = doc.getElementById("attModalCountdown");
    if (cdEl) cdEl.textContent = getLiveWindowText(activeSess);
  }

  function openActiveQrModal(sessionOverride) {
    injectStylesOnce();
    bindGlobalEscOnce();
    const activeSess = (sessionOverride && typeof sessionOverride === "object") ? sessionOverride : getActiveSession(state.data);
    if (!activeSess) {
      toast("No active QR attendance session right now. Start one first.", "warning");
      return;
    }
    const modal = ensureModalContainer("attLiveQrModal", true);
    if (!modal) return;
    const kpis = computeKpis(state.data);
    const recCount = activeSess.records ? Object.keys(activeSess.records).length : Number(activeSess.recorded_count || 0);
    const qrSvg = activeSess.qr_svg || (state.data && state.data.active_qr_svg) || "";
    const checkinUrl = activeSess.checkin_url || (state.data && state.data.active_checkin_url) || (activeSess.session_token ? "/attendance/check-in/" + activeSess.session_token : "");

    modal.innerHTML =
      '<div class="att-modal-dialog att-modal-dialog--wide">' +
        '<div class="att-modal-head">' +
          '<h3 class="att-modal-title">📡 Live Class Attendance QR ' + getSessionTypeBadgeHtml(activeSess) + "</h3>" +
          '<button type="button" class="att-modal-close" data-att-close="attLiveQrModal" aria-label="Close">&times;</button>' +
        "</div>" +
        '<div class="att-modal-body">' +
          '<div class="att-qr-grid">' +
            '<div style="display:flex;flex-direction:column;gap:10px;align-items:stretch;">' +
              '<div class="att-qr-pad" id="attQrWhitePad">' +
                (qrSvg || '<div style="padding:32px;color:#0f172a;font-weight:700;">QR Preview Unavailable</div>') +
                '<div style="margin-top:8px;font-size:0.74rem;font-weight:800;color:#0f172a;">Scan to Confirm Attendance</div>' +
              "</div>" +
              '<div style="display:flex;gap:6px;align-items:center;">' +
                '<input type="text" readonly id="attCheckinUrlInput" class="att-input" value="' + escHtml(checkinUrl) + '" style="font-size:0.75rem;" />' +
                '<button type="button" id="attCopyUrlBtn" class="att-btn att-btn--secondary" style="white-space:nowrap;">Copy</button>' +
              "</div>" +
            "</div>" +
            '<div style="display:flex;flex-direction:column;gap:12px;min-width:0;">' +
              '<div class="att-live-banner" style="margin-bottom:0;">' +
                '<div style="display:flex;flex-direction:column;gap:3px;">' +
                  '<span style="font-size:0.74rem;font-weight:800;text-transform:uppercase;">PST Window Countdown</span>' +
                  '<strong id="attModalCountdown" style="font-size:0.95rem;">' + escHtml(getLiveWindowText(activeSess)) + "</strong>" +
                "</div>" +
              "</div>" +
              '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">' +
                '<strong id="attModalConfirmedCount" style="font-size:0.92rem;">' + recCount + " / " + kpis.enrolled_students + " Students Confirmed</strong>" +
                '<button type="button" id="attEndSessionBtn" class="att-btn att-btn--danger" data-att-end-modal="' + escHtml(activeSess.session_id) + '">⏹ End Attendance Session</button>' +
              "</div>" +
              '<div id="attModalLiveFeed" class="att-feed-list">' + renderLiveFeedItemsHtml(activeSess) + "</div>" +
            "</div>" +
          "</div>" +
        "</div>" +
      "</div>";

    bindModalGenericActions(modal, "attLiveQrModal");
    const doc = getDoc();
    const copyBtn = doc && typeof doc.getElementById === "function" ? doc.getElementById("attCopyUrlBtn") : null;
    const urlInput = doc && typeof doc.getElementById === "function" ? doc.getElementById("attCheckinUrlInput") : null;
    if (copyBtn && typeof copyBtn.addEventListener === "function") {
      copyBtn.addEventListener("click", async function () {
        const txt = urlInput ? urlInput.value : checkinUrl;
        try {
          if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
            await navigator.clipboard.writeText(txt);
          } else if (urlInput && typeof urlInput.select === "function") {
            urlInput.select();
            if (doc && typeof doc.execCommand === "function") doc.execCommand("copy");
          }
          copyBtn.textContent = "✓ Copied";
          setTimeout(function () { copyBtn.textContent = "Copy"; }, 1800);
        } catch (_) {}
      });
    }
    const endBtn = doc && typeof doc.getElementById === "function" ? doc.getElementById("attEndSessionBtn") : null;
    if (endBtn && typeof endBtn.addEventListener === "function") {
      endBtn.addEventListener("click", function () {
        endSession(activeSess.session_id);
      });
    }

    startInlineCountdown();
    openModalElement("attLiveQrModal");
  }

  function openSignatureInspectModal(info) {
    injectStylesOnce();
    bindGlobalEscOnce();
    const modal = ensureModalContainer("attSigInspectModal", false);
    if (!modal) return;
    const d = info || {};
    modal.innerHTML =
      '<div class="att-modal-dialog">' +
        '<div class="att-modal-head">' +
          '<h3 class="att-modal-title">✍️ Verified Student Attendance Receipt</h3>' +
          '<button type="button" class="att-modal-close" data-att-close="attSigInspectModal" aria-label="Close">&times;</button>' +
        "</div>" +
        '<div class="att-modal-body">' +
          '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">' +
            "<div><strong>" + escHtml(d.full_name || "—") + '</strong><div style="font-size:0.8rem;color:var(--usep-muted,#64748b);">' + escHtml(d.student_id || "—") + "</div></div>" +
            getStatusPillHtml(d.status || "Present") +
          "</div>" +
          '<div style="background:#ffffff;border:1px solid #cbd5e1;border-radius:10px;padding:12px;text-align:center;">' +
            (d.signature_data_uri ? '<img src="' + escHtml(d.signature_data_uri) + '" alt="Student Signature" style="max-width:100%;max-height:110px;object-fit:contain;" />' : '<span style="color:#64748b;">No signature image</span>') +
          "</div>" +
          '<div style="font-size:0.8rem;display:flex;flex-direction:column;gap:4px;">' +
            "<div><strong>PST Timestamp:</strong> " + escHtml(d.checked_in_display_pst || "—") + "</div>" +
            '<div><strong>Verification Hash:</strong> <code>' + escHtml(d.verification_hash || "—") + "</code></div>" +
          "</div>" +
        "</div>" +
      "</div>";
    bindModalGenericActions(modal, "attSigInspectModal");
    openModalElement("attSigInspectModal");
  }

  function bindModalGenericActions(modal, modalId) {
    if (!modal || typeof modal.querySelectorAll !== "function") return;
    const btns = modal.querySelectorAll("[data-att-close]");
    if (btns && typeof btns.forEach === "function") {
      btns.forEach(function (b) {
        if (typeof b.addEventListener === "function") {
          b.addEventListener("click", function () { closeModal(modalId); });
        }
      });
    }
  }

  async function endSession(sessionId) {
    const cid = state.courseId;
    const sid = String(sessionId || "").trim();
    const fetchFn = getFetch();
    if (!cid || !sid || !fetchFn) return null;
    try {
      const res = await fetchFn("/api/courses/" + encodeURIComponent(cid) + "/attendance/sessions/" + encodeURIComponent(sid) + "/end", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken()
        },
        body: JSON.stringify({})
      });
      const payload = await res.json().catch(function () { return {}; });
      if (!res.ok) {
        toast(payload.error || "Failed to end attendance session.", "error");
        return null;
      }
      closeModal("attLiveQrModal");
      if (payload.attendance) {
        state.data = payload.attendance;
        renderRosterTable(state.data);
      } else {
        await loadForCourse(cid);
      }
      toast("Attendance session ended and absences finalized.", "success");
      return payload;
    } catch (_) {
      toast("Network error ending attendance session.", "error");
      return null;
    }
  }

  async function setManualStatus(sessionId, studentId, statusVal) {
    const cid = state.courseId;
    const fetchFn = getFetch();
    if (!cid || !sessionId || !studentId || !statusVal || !fetchFn) return null;
    try {
      const res = await fetchFn("/api/courses/" + encodeURIComponent(cid) + "/attendance/sessions/" + encodeURIComponent(sessionId) + "/manual", {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken()
        },
        body: JSON.stringify({
          student_id: studentId,
          status: statusVal
        })
      });
      const payload = await res.json().catch(function () { return {}; });
      if (!res.ok) {
        toast(payload.error || "Failed to update student attendance.", "error");
        return null;
      }
      if (payload.attendance) {
        state.data = payload.attendance;
        renderRosterTable(state.data);
      } else {
        await loadForCourse(cid);
      }
      toast("Updated " + studentId + " to " + statusVal + ".", "success");
      return payload;
    } catch (_) {
      toast("Network error updating student attendance.", "error");
      return null;
    }
  }

  function exportAttendance(format) {
    const cid = state.courseId;
    if (!cid) {
      toast("Select a course first.", "warning");
      return "";
    }
    const ext = String(format || "xlsx").toLowerCase() === "pdf" ? "pdf" : "xlsx";
    const url = "/api/courses/" + encodeURIComponent(cid) + "/attendance/export." + ext;
    const win = typeof window !== "undefined" ? window : root;
    if (win && win.location && typeof win.location.assign === "function") {
      win.location.assign(url);
    } else if (win && win.location) {
      win.location.href = url;
    }
    return url;
  }

  return {
    loadForCourse: loadForCourse,
    reset: reset,
    openStartQrModal: openStartQrModal,
    openNoClassModal: openNoClassModal,
    openActiveQrModal: openActiveQrModal,
    exportAttendance: exportAttendance,
    renderRosterTable: renderRosterTable,
    endSession: endSession,
    setManualStatus: setManualStatus,
    closeModal: closeModal,
    pollAttendanceBackground: pollAttendanceBackground,
    _getState: function () { return state; }
  };
});
