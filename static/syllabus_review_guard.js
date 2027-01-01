/* ==========================================================================
   USeP College of Engineering — Syllabus Review Lock, Change Detection &
   Mandatory Pre-Approval Inspection Guard
   ========================================================================== */
(function (global) {
  "use strict";

  const IN_REVIEW_STATUSES = [
    "for_committee_review",
    "for_committee_chair",
    "for_program_head",
    "for_qa_countersign",
    "for_student_acknowledgment",
    "for_dean_approval",
    "revision_for_program_head",
    "revision_for_associate_dean",
    "revision_for_dean",
  ];

  const INSPECTION_MODAL_ID = "syllabusInspectionModal";
  const ACK_BYPASS_REQ_MODAL_ID = "ackBypassRequestModal";
  const ACK_BYPASS_REV_MODAL_ID = "ackBypassReviewModal";
  const ACK_BYPASS_DETAILS_MODAL_ID = "ackBypassDetailsModal";
  const STYLE_TAG_ID = "syllabusReviewGuardStyles";

  const BYPASS_TYPE_MID07_ACK = "FM-USeP-MID-07_ACKNOWLEDGMENT";
  const ACK_BYPASS_REASON_CATEGORIES = [
    "Academic Calendar / Deadline Urgency",
    "Late Roster Encoding",
    "Technical / Access Barrier",
    "Administrative Directive",
    "Other",
  ];
  const ACK_BYPASS_MIN_REASON_LEN = 15;
  const ACK_BYPASS_TRIVIAL_REASONS = new Set([
    "n/a", "na", "none", "nil", "test", "bypass", "urgent", "ok", "tbd", "-",
  ]);

  const _ackBypassReqState = {
    courseId: null,
    statusData: null,
    isSubmitting: false,
  };
  const _ackBypassRevState = {
    courseId: null,
    statusData: null,
    isSubmitting: false,
  };
  const _ackBypassDetailsState = {
    courseId: null,
    statusData: null,
  };
  let _escapeListenerBound = false;

  /**
   * Normalized Admin role check used consistently across all bypass UI surfaces.
   * Strictly false for students and non-admin roles.
   */
  function isAdminUser(user) {
    if (!user || typeof user !== "object") return false;
    const role = String(user.role || "").trim().toLowerCase();
    if (role === "student") return false;
    if (["admin", "superadmin", "college_admin"].includes(role)) return true;
    if (Boolean(user.is_admin)) return true;
    if (
      Array.isArray(user.workflow_roles) &&
      user.workflow_roles.some((r) => String(r).trim().toLowerCase() === "admin")
    ) {
      return true;
    }
    if (
      Array.isArray(user.roles) &&
      user.roles.some((r) => String(r).trim().toLowerCase() === "admin")
    ) {
      return true;
    }
    return false;
  }

  const _modalState = {
    courseId: null,
    opts: {},
    payload: null,
    inspectedAt: "",
    sigCanvas: null,
    sigCtx: null,
    sigDrawing: false,
    sigHasDrawn: false,
    useCustomSigPad: false,
    isSubmitting: false,
    conflictBannerMsg: "",
  };

  function _esc(val) {
    if (typeof global.escapeHtml === "function") {
      return global.escapeHtml(val == null ? "" : String(val));
    }
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function _toast(message, type) {
    if (typeof global.showLiveToast === "function") {
      global.showLiveToast(message, type || "info");
    } else if (typeof global.showToast === "function") {
      global.showToast(message, type || "info");
    } else {
      global.alert(message);
    }
  }

  function _formatPst(isoStr) {
    if (!isoStr) return "—";
    if (typeof global.formatWorkflowTimestamp === "function") {
      return global.formatWorkflowTimestamp(isoStr);
    }
    try {
      const d = new Date(isoStr);
      if (isNaN(d.getTime())) return String(isoStr);
      return (
        d.toLocaleString("en-US", {
          timeZone: "Asia/Manila",
          month: "short",
          day: "numeric",
          year: "numeric",
          hour: "2-digit",
          minute: "2-digit",
          hour12: true,
        }) + " PST"
      );
    } catch (e) {
      return String(isoStr);
    }
  }

  function _nowPstIso() {
    try {
      const now = new Date();
      const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: "Asia/Manila",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }).formatToParts(now);
      const map = {};
      parts.forEach((p) => {
        if (p.type !== "literal") map[p.type] = p.value;
      });
      const hh = map.hour === "24" ? "00" : map.hour;
      return `${map.year}-${map.month}-${map.day}T${hh}:${map.minute}:${map.second}+08:00`;
    } catch (e) {
      return new Date().toISOString();
    }
  }

  function _shortHash(h) {
    if (!h) return "—";
    const s = String(h).trim();
    return s.length > 12 ? s.slice(0, 12) + "…" : s;
  }

  function _getCsrfToken() {
    if (global.CSRF_TOKEN) return String(global.CSRF_TOKEN);
    try {
      const meta = document.querySelector('meta[name="csrf-token"]');
      if (meta && meta.getAttribute("content")) return String(meta.getAttribute("content"));
    } catch (_) {}
    return "";
  }

  function _buildJsonHeaders(extra) {
    const token = _getCsrfToken();
    const headers = Object.assign({ "Content-Type": "application/json" }, extra || {});
    if (token) {
      headers["X-CSRF-Token"] = token;
      headers["X-CSRFToken"] = token;
    }
    return headers;
  }

  function _validateBypassReason(raw) {
    const text = String(raw || "").trim();
    if (!text) {
      return { valid: false, error: "Written justification is required." };
    }
    const normalized = text.toLowerCase().replace(/\s+/g, " ");
    const strippedPunct = normalized.replace(/[^a-z0-9/ -]/g, "").trim();
    if (ACK_BYPASS_TRIVIAL_REASONS.has(normalized) || ACK_BYPASS_TRIVIAL_REASONS.has(strippedPunct)) {
      return {
        valid: false,
        error: "Please provide a specific, substantive academic/administrative justification (not 'N/A', 'none', 'test', or similar placeholder).",
      };
    }
    if (text.length < ACK_BYPASS_MIN_REASON_LEN) {
      return {
        valid: false,
        error: `Justification must be at least ${ACK_BYPASS_MIN_REASON_LEN} characters (currently ${text.length}/${ACK_BYPASS_MIN_REASON_LEN}).`,
      };
    }
    return { valid: true, error: "" };
  }

  function _ensureEscapeListener() {
    if (_escapeListenerBound || typeof document === "undefined") return;
    _escapeListenerBound = true;
    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      const detailsModal = document.getElementById(ACK_BYPASS_DETAILS_MODAL_ID);
      if (detailsModal && detailsModal.style.display === "flex") {
        closeAckBypassDetailsModal();
        return;
      }
      const revModal = document.getElementById(ACK_BYPASS_REV_MODAL_ID);
      if (revModal && revModal.style.display === "flex") {
        closeAckBypassReviewModal();
        return;
      }
      const reqModal = document.getElementById(ACK_BYPASS_REQ_MODAL_ID);
      if (reqModal && reqModal.style.display === "flex") {
        closeAckBypassRequestModal();
        return;
      }
      const inspModal = document.getElementById(INSPECTION_MODAL_ID);
      if (inspModal && inspModal.style.display === "flex") {
        closeSyllabusInspectionModal();
      }
    });
  }

  function _hasValidAuthorizedAckBypass(wf, data) {
    const w = wf || {};
    const d = data || {};
    const ab = w.ack_bypass || d.ack_bypass || null;
    return Boolean(
      (ab && ab.bypass_status === "authorized_by_program_head") ||
      w.approved_under_ack_bypass === true ||
      d.approved_under_ack_bypass === true
    );
  }

  function _normalizeAckCounts(src, fallbackStats) {
    const s = src || {};
    const fs = fallbackStats || {};
    const total = Number(
      s.total_enrolled != null ? s.total_enrolled : (fs.total_students != null ? fs.total_students : 0)
    );
    const acked = Number(
      s.actual_ack_count != null ? s.actual_ack_count : (fs.total_acknowledged != null ? fs.total_acknowledged : 0)
    );
    const pct =
      s.actual_ack_pct != null
        ? Number(s.actual_ack_pct)
        : fs.percentage != null
          ? Number(fs.percentage)
          : total > 0
            ? Math.round((acked / total) * 100)
            : 0;
    const minReq =
      s.min_required != null
        ? Number(s.min_required)
        : fs.min_required != null
          ? Number(fs.min_required)
          : Math.ceil(total * 0.8);
    const pending = Math.max(0, total - acked);
    return { total, acked, pct, minReq, pending };
  }

  function _getHostState() {
    if (global.__srgHostBridge && typeof global.__srgHostBridge.getState === "function") {
      try {
        return global.__srgHostBridge.getState() || {};
      } catch (_) {}
    }
    return {
      currentCourseId: global.currentCourseId || null,
      currentWorkflow: global.currentWorkflow || null,
      currentUser: global.CURRENT_USER || null,
      approvalsState: global.approvalsState || null,
    };
  }

  function _getCurrentUser() {
    const host = _getHostState();
    return host.currentUser || global.CURRENT_USER || null;
  }

  function _getActiveCourseId() {
    const host = _getHostState();
    return host.currentCourseId || global.currentCourseId || null;
  }

  function isInReview(wf) {
    return Boolean(wf && IN_REVIEW_STATUSES.includes(wf.status));
  }

  function ensureStyles() {
    if (document.getElementById(STYLE_TAG_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_TAG_ID;
    style.textContent = `
      /* Light Mode Styles for Syllabus Review Guard */
      .srg-lock-banner--in-review {
        background: #fffbeb !important;
        border: 1.5px solid #f59e0b !important;
        color: #78350f !important;
      }
      .srg-lock-banner--in-review h4 { color: #92400e !important; }
      .srg-lock-banner--in-review .srg-lock-sub { color: #78350f !important; }
      .srg-lock-banner--in-review .srg-lock-pill {
        background: #fef3c7;
        color: #92400e;
        border: 1px solid #f59e0b;
      }

      .srg-lock-banner--approved {
        background: #fef2f2 !important;
        border: 1.5px solid #f87171 !important;
        color: #7f1d1d !important;
      }
      .srg-lock-banner--approved h4 { color: #991b1b !important; }
      .srg-lock-banner--approved .srg-lock-sub { color: #7f1d1d !important; }

      .srg-lock-banner--revision {
        background: #fffbeb !important;
        border: 1.5px solid #f59e0b !important;
        color: #78350f !important;
      }
      .srg-lock-banner--revision h4 { color: #92400e !important; }
      .srg-lock-banner--revision .srg-lock-sub { color: #78350f !important; }
      .srg-lock-banner--revision .srg-lock-pill {
        background: #fef3c7;
        color: #92400e;
        border: 1px solid #f59e0b;
      }

      .srg-changes-alert {
        background: #fffbeb;
        border: 1.5px solid #f59e0b;
        border-radius: 10px;
        padding: 12px 14px;
        margin-top: 10px;
        margin-bottom: 10px;
        color: #78350f;
        box-shadow: 0 2px 6px rgba(245, 158, 11, 0.12);
      }
      .srg-changes-alert-head {
        display: flex;
        justify-content: space-between;
        align-items: flex-start;
        flex-wrap: wrap;
        gap: 10px;
        margin-bottom: 8px;
      }
      .srg-changes-title {
        margin: 0;
        font-size: 0.92rem;
        font-weight: 800;
        color: #92400e;
        display: flex;
        align-items: center;
        gap: 6px;
        flex-wrap: wrap;
      }
      .srg-changes-meta {
        font-size: 0.75rem;
        color: #78350f;
        margin-top: 3px;
        line-height: 1.45;
      }
      .srg-badge-warn {
        display: inline-block;
        padding: 2px 8px;
        border-radius: 999px;
        font-size: 0.7rem;
        font-weight: 800;
        background: #fef3c7;
        color: #92400e;
        border: 1px solid #f59e0b;
      }
      .srg-badge-info {
        display: inline-block;
        padding: 2px 8px;
        border-radius: 999px;
        font-size: 0.7rem;
        font-weight: 700;
        background: #dbeafe;
        color: #1e40af;
        border: 1px solid #93c5fd;
      }
      .srg-badge-ok {
        display: inline-block;
        padding: 2px 8px;
        border-radius: 999px;
        font-size: 0.7rem;
        font-weight: 800;
        background: #dcfce7;
        color: #166534;
        border: 1px solid #86efac;
      }
      .srg-badge-danger {
        display: inline-block;
        padding: 2px 8px;
        border-radius: 999px;
        font-size: 0.7rem;
        font-weight: 800;
        background: #fee2e2;
        color: #991b1b;
        border: 1px solid #fca5a5;
      }
      .srg-diff-wrap {
        overflow-x: auto;
        border: 1px solid #fde68a;
        border-radius: 8px;
        background: #ffffff;
        margin-top: 8px;
      }
      .srg-diff-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.76rem;
        text-align: left;
      }
      .srg-diff-table th {
        background: #fef3c7;
        color: #78350f;
        font-weight: 800;
        padding: 7px 10px;
        border-bottom: 1px solid #fde68a;
        white-space: nowrap;
      }
      .srg-diff-table td {
        padding: 7px 10px;
        border-bottom: 1px solid #f1f5f9;
        vertical-align: top;
        color: #0f172a;
        word-break: break-word;
      }
      .srg-diff-before {
        background: #fef2f2;
        color: #991b1b;
        border-radius: 4px;
        padding: 4px 6px;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        font-size: 0.72rem;
        white-space: pre-wrap;
      }
      .srg-diff-after {
        background: #f0fdf4;
        color: #166534;
        border-radius: 4px;
        padding: 4px 6px;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        font-size: 0.72rem;
        white-space: pre-wrap;
      }
      .srg-bypass-log {
        margin-top: 8px;
        background: #f8fafc;
        border: 1px solid #cbd5e1;
        border-radius: 10px;
        padding: 7px 10px;
        font-size: 0.75rem;
        color: #334155;
      }
      .srg-bypass-log summary {
        cursor: pointer;
        font-weight: 700;
        color: #1e293b;
      }
      .srg-bypass-entry {
        margin-top: 6px;
        padding: 6px 8px;
        border-left: 3px solid #f59e0b;
        background: #ffffff;
        border-radius: 4px;
      }

      /* Full-Screen / Wide Inspection Modal */
      #${INSPECTION_MODAL_ID} {
        position: fixed;
        inset: 0;
        background: rgba(15, 23, 42, 0.72);
        backdrop-filter: blur(3px);
        z-index: 1250;
        display: none;
        align-items: center;
        justify-content: center;
        padding: 16px;
      }
      .srg-modal-box {
        background: #ffffff;
        color: #0f172a;
        border: 1px solid #cbd5e1;
        border-radius: 14px;
        width: min(1260px, 97vw);
        height: min(94vh, 980px);
        max-height: 95vh;
        display: flex;
        flex-direction: column;
        overflow: hidden;
        box-shadow: 0 24px 60px rgba(15, 23, 42, 0.35);
      }
      .srg-modal-header {
        background: linear-gradient(135deg, #7f1d1d 0%, #4c1d3d 48%, #1e3a8a 100%);
        color: #ffffff;
        padding: 14px 20px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 12px;
        flex-shrink: 0;
        border-bottom: 2px solid rgba(245, 158, 11, 0.55);
      }
      .srg-modal-header h3 {
        margin: 0;
        font-size: 1.08rem;
        font-weight: 800;
        color: #ffffff;
      }
      .srg-modal-sub {
        font-size: 0.76rem;
        color: #e2e8f0;
        margin-top: 2px;
      }
      .srg-modal-close {
        background: rgba(255, 255, 255, 0.16);
        border: 1px solid rgba(255, 255, 255, 0.35);
        color: #ffffff;
        width: 32px;
        height: 32px;
        border-radius: 8px;
        font-size: 1.25rem;
        line-height: 1;
        cursor: pointer;
      }
      .srg-modal-close:hover { background: rgba(255, 255, 255, 0.28); }
      .srg-modal-body {
        flex: 1;
        overflow-y: auto;
        padding: 16px 20px;
        background: #f8fafc;
        display: flex;
        flex-direction: column;
        gap: 14px;
      }
      .srg-section-card {
        background: #ffffff;
        border: 1px solid #cbd5e1;
        border-radius: 10px;
        padding: 14px 16px;
        box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
      }
      .srg-section-title {
        margin: 0 0 10px;
        font-size: 0.92rem;
        font-weight: 800;
        color: #1e3a8a;
        border-bottom: 1px solid #e2e8f0;
        padding-bottom: 6px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
      }
      .srg-info-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
        gap: 10px;
      }
      .srg-kv {
        background: #f8fafc;
        border: 1px solid #e2e8f0;
        border-radius: 7px;
        padding: 8px 10px;
        font-size: 0.78rem;
      }
      .srg-kv-label {
        font-size: 0.68rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: #64748b;
        margin-bottom: 2px;
      }
      .srg-kv-val {
        color: #0f172a;
        font-weight: 600;
        white-space: pre-wrap;
        word-break: break-word;
      }
      .srg-table-wrap {
        overflow-x: auto;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
      }
      .srg-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.76rem;
        text-align: left;
      }
      .srg-table th {
        background: #f1f5f9;
        color: #1e293b;
        font-weight: 800;
        padding: 7px 9px;
        border-bottom: 1px solid #cbd5e1;
        white-space: nowrap;
      }
      .srg-table td {
        padding: 7px 9px;
        border-bottom: 1px solid #e2e8f0;
        vertical-align: top;
        color: #0f172a;
        white-space: pre-wrap;
        word-break: break-word;
      }
      .srg-rubric-box {
        border: 1px solid #cbd5e1;
        border-radius: 8px;
        padding: 10px 12px;
        margin-bottom: 10px;
        background: #f8fafc;
      }
      .srg-modal-footer {
        background: #ffffff;
        border-top: 1.5px solid #cbd5e1;
        padding: 12px 20px;
        flex-shrink: 0;
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      .srg-footer-grid {
        display: grid;
        grid-template-columns: 1.3fr 1fr;
        gap: 14px;
        align-items: start;
      }
      @media (max-width: 860px) {
        .srg-footer-grid { grid-template-columns: 1fr; }
      }
      .srg-confirm-box {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 8px 12px;
        border-radius: 8px;
        background: #eff6ff;
        border: 1.5px solid #93c5fd;
        font-size: 0.82rem;
        font-weight: 700;
        color: #1e3a8a;
        cursor: pointer;
      }
      .srg-bypass-inline-box {
        margin-top: 8px;
        padding: 8px 10px;
        border-radius: 8px;
        background: #fffbeb;
        border: 1px solid #f59e0b;
        color: #92400e;
        font-size: 0.78rem;
      }
      .srg-sig-preview-box {
        border: 1.5px dashed #94a3b8;
        border-radius: 8px;
        padding: 8px;
        background: #f8fafc;
        text-align: center;
      }
      .srg-conflict-banner {
        background: #fef2f2;
        border: 1.5px solid #ef4444;
        border-radius: 9px;
        padding: 10px 14px;
        color: #991b1b;
        font-size: 0.8rem;
        font-weight: 700;
      }

      /* Night Mode ([data-theme="dark"]) — High Contrast Slate Tokens */
      [data-theme="dark"] .srg-lock-banner--in-review {
        background: rgba(245, 158, 11, 0.16) !important;
        border-color: rgba(251, 191, 36, 0.48) !important;
        color: #F8FAFC !important;
      }
      [data-theme="dark"] .srg-lock-banner--in-review h4 { color: #FCD34D !important; }
      [data-theme="dark"] .srg-lock-banner--in-review .srg-lock-sub { color: #CBD5E1 !important; }
      [data-theme="dark"] .srg-lock-banner--in-review .srg-lock-pill {
        background: rgba(245, 158, 11, 0.22);
        color: #FDE68A;
        border-color: rgba(251, 191, 36, 0.45);
      }

      [data-theme="dark"] .srg-lock-banner--approved {
        background: rgba(244, 63, 94, 0.12) !important;
        border: 1px solid rgba(251, 113, 133, 0.35) !important;
        border-radius: 12px !important;
        color: #E2E8F0 !important;
        box-shadow: none !important;
      }
      [data-theme="dark"] .srg-lock-banner--approved h4 { color: #FDA4AF !important; }
      [data-theme="dark"] .srg-lock-banner--approved .srg-lock-sub { color: #E2E8F0 !important; }
      [data-theme="dark"] .srg-lock-banner--approved .srg-lock-action-btn,
      [data-theme="dark"] .srg-lock-banner--approved button.btn-danger {
        background: rgba(225, 29, 72, 0.28) !important;
        color: #FFE4E6 !important;
        border: 1px solid rgba(251, 113, 133, 0.55) !important;
        box-shadow: none !important;
      }
      [data-theme="dark"] .srg-lock-banner--approved .srg-lock-action-btn:hover,
      [data-theme="dark"] .srg-lock-banner--approved button.btn-danger:hover {
        background: #BE123C !important;
        color: #FFE4E6 !important;
        border-color: rgba(251, 113, 133, 0.75) !important;
      }

      [data-theme="dark"] .srg-lock-banner--revision {
        background: rgba(245, 158, 11, 0.16) !important;
        border-color: rgba(251, 191, 36, 0.48) !important;
        color: #F8FAFC !important;
      }
      [data-theme="dark"] .srg-lock-banner--revision h4 { color: #FCD34D !important; }
      [data-theme="dark"] .srg-lock-banner--revision .srg-lock-sub { color: #CBD5E1 !important; }
      [data-theme="dark"] .srg-lock-banner--revision .srg-lock-pill {
        background: rgba(245, 158, 11, 0.22);
        color: #FDE68A;
        border-color: rgba(251, 191, 36, 0.45);
      }

      [data-theme="dark"] .srg-changes-alert {
        background: rgba(245, 158, 11, 0.14);
        border-color: rgba(251, 191, 36, 0.45);
        color: #F8FAFC;
      }
      [data-theme="dark"] .srg-changes-title { color: #FCD34D; }
      [data-theme="dark"] .srg-changes-meta { color: #CBD5E1; }
      [data-theme="dark"] .srg-badge-warn {
        background: rgba(245, 158, 11, 0.22);
        color: #FDE68A;
        border-color: rgba(251, 191, 36, 0.45);
      }
      [data-theme="dark"] .srg-badge-info {
        background: rgba(59, 130, 246, 0.22);
        color: #BFDBFE;
        border-color: rgba(96, 165, 250, 0.45);
      }
      [data-theme="dark"] .srg-badge-ok {
        background: rgba(34, 197, 94, 0.22);
        color: #86EFAC;
        border-color: rgba(74, 222, 128, 0.45);
      }
      [data-theme="dark"] .srg-badge-danger {
        background: rgba(239, 68, 68, 0.22);
        color: #FCA5A5;
        border-color: rgba(248, 113, 113, 0.45);
      }
      [data-theme="dark"] .srg-diff-wrap {
        background: #0F172A;
        border-color: #334155;
      }
      [data-theme="dark"] .srg-diff-table th {
        background: #273549;
        color: #FDE68A;
        border-bottom-color: #334155;
      }
      [data-theme="dark"] .srg-diff-table td {
        color: #F8FAFC;
        border-bottom-color: #334155;
      }
      [data-theme="dark"] .srg-diff-before {
        background: rgba(239, 68, 68, 0.16);
        color: #FCA5A5;
      }
      [data-theme="dark"] .srg-diff-after {
        background: rgba(34, 197, 94, 0.16);
        color: #86EFAC;
      }
      [data-theme="dark"] .srg-bypass-log {
        background: #1E293B;
        border-color: #334155;
        border-radius: 10px;
        color: #CBD5E1;
      }
      [data-theme="dark"] .srg-bypass-log summary { color: #F8FAFC; }
      [data-theme="dark"] .srg-bypass-entry {
        background: #0F172A;
        color: #CBD5E1;
      }

      [data-theme="dark"] .srg-modal-box {
        background: #1E293B;
        color: #F8FAFC;
        border-color: #334155;
      }
      [data-theme="dark"] .srg-modal-body {
        background: #0F172A;
      }
      [data-theme="dark"] .srg-section-card {
        background: #1E293B;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .srg-section-title {
        color: #93C5FD;
        border-bottom-color: #334155;
      }
      [data-theme="dark"] .srg-kv {
        background: #273549;
        border-color: #334155;
      }
      [data-theme="dark"] .srg-kv-label { color: #CBD5E1; }
      [data-theme="dark"] .srg-kv-val { color: #F8FAFC; }
      [data-theme="dark"] .srg-table-wrap { border-color: #334155; }
      [data-theme="dark"] .srg-table th {
        background: #273549;
        color: #F8FAFC;
        border-bottom-color: #334155;
      }
      [data-theme="dark"] .srg-table td {
        color: #CBD5E1;
        border-bottom-color: #334155;
      }
      [data-theme="dark"] .srg-rubric-box {
        background: #273549;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .srg-modal-footer {
        background: #1E293B;
        border-top-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .srg-confirm-box {
        background: rgba(59, 130, 246, 0.16);
        border-color: rgba(96, 165, 250, 0.45);
        color: #BFDBFE;
      }
      [data-theme="dark"] .srg-bypass-inline-box {
        background: rgba(245, 158, 11, 0.16);
        border-color: rgba(251, 191, 36, 0.45);
        color: #FDE68A;
      }
      [data-theme="dark"] .srg-sig-preview-box {
        background: #0F172A;
        border-color: #334155;
        color: #CBD5E1;
      }
      [data-theme="dark"] .srg-conflict-banner {
        background: rgba(239, 68, 68, 0.18);
        border-color: rgba(248, 113, 113, 0.5);
        color: #FCA5A5;
      }
      [data-theme="dark"] #${INSPECTION_MODAL_ID} textarea,
      [data-theme="dark"] #${INSPECTION_MODAL_ID} input[type="text"] {
        background: #0F172A;
        color: #F8FAFC;
        border-color: #334155;
      }

      /* Syllabus Reader & Author Signature Snapshot (Light & Dark Mode) */
      .srg-reader-wrap {
        display: flex;
        flex-direction: column;
        gap: 14px;
      }
      .srg-author-sig-box {
        border: 1px solid #cbd5e1;
        border-radius: 10px;
        padding: 12px 14px;
        background: #f8fafc;
        color: #0f172a;
        display: flex;
        flex-direction: column;
        gap: 6px;
      }
      .srg-author-sig-img-wrap {
        display: flex;
        align-items: center;
        justify-content: center;
        min-height: 60px;
        padding: 8px 12px;
        background: #ffffff;
        border: 1px dashed #94a3b8;
        border-radius: 8px;
      }
      .srg-author-sig-img-wrap img {
        max-height: 56px;
        max-width: 100%;
        object-fit: contain;
      }
      .srg-author-sig-fallback {
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        min-height: 56px;
        padding: 8px 12px;
        background: #f1f5f9;
        border: 1px dashed #94a3b8;
        border-radius: 8px;
        text-align: center;
      }
      .srg-author-sig-script {
        font-family: Georgia, "Times New Roman", serif;
        font-style: italic;
        font-size: 1.05rem;
        font-weight: 600;
        color: #1e293b;
        letter-spacing: 0.02em;
      }
      .srg-author-sig-name {
        font-size: 0.82rem;
        font-weight: 800;
        color: #0f172a;
        text-transform: uppercase;
        border-top: 1px solid #64748b;
        padding-top: 4px;
      }
      .srg-author-sig-meta {
        font-size: 0.72rem;
        color: #475569;
      }
      .srg-author-sig-warning {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        align-self: flex-start;
        padding: 3px 9px;
        border-radius: 999px;
        font-size: 0.7rem;
        font-weight: 700;
        background: #fef3c7;
        color: #92400e;
        border: 1px solid #f59e0b;
      }
      [data-theme="dark"] .srg-author-sig-box {
        background: #1E293B;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .srg-author-sig-img-wrap {
        background: #E2E8F0;
        border-color: #64748B;
      }
      [data-theme="dark"] .srg-author-sig-fallback {
        background: #0F172A;
        border-color: #475569;
      }
      [data-theme="dark"] .srg-author-sig-script {
        color: #E2E8F0;
      }
      [data-theme="dark"] .srg-author-sig-name {
        color: #F8FAFC;
        border-top-color: #64748B;
      }
      [data-theme="dark"] .srg-author-sig-meta {
        color: #CBD5E1;
      }
      [data-theme="dark"] .srg-author-sig-warning {
        background: rgba(245, 158, 11, 0.2);
        color: #FDE68A;
        border-color: rgba(251, 191, 36, 0.45);
      }

      /* Two-Step FM-USeP-MID-07 Bypass Modals, Summary Card & Stepper Pills */
      .wf-bypass-pill {
        display: inline-block;
        margin-top: 4px;
        padding: 2px 7px;
        border-radius: 999px;
        font-size: 0.64rem;
        font-weight: 800;
        line-height: 1.25;
        letter-spacing: 0.01em;
        white-space: normal;
        max-width: 170px;
      }
      .wf-bypass-pill--pending {
        background: #fef3c7;
        color: #92400e;
        border: 1px solid #f59e0b;
      }
      .wf-bypass-pill--authorized {
        background: #e0e7ff;
        color: #3730a3;
        border: 1px solid #6366f1;
      }
      .wf-bypass-pill--rejected {
        background: #ffe4e6;
        color: #9f1239;
        border: 1px solid #fb7185;
      }
      [data-theme="dark"] .wf-bypass-pill--pending {
        background: rgba(245, 158, 11, 0.22);
        color: #FDE68A;
        border-color: rgba(251, 191, 36, 0.55);
      }
      [data-theme="dark"] .wf-bypass-pill--authorized {
        background: rgba(99, 102, 241, 0.24);
        color: #C7D2FE;
        border-color: rgba(129, 140, 248, 0.6);
      }
      [data-theme="dark"] .wf-bypass-pill--rejected {
        background: rgba(244, 63, 94, 0.22);
        color: #FECDD3;
        border-color: rgba(251, 113, 133, 0.55);
      }

      .srg-ack-bypass-summary {
        background: linear-gradient(135deg, #eef2ff 0%, #fffbeb 100%);
        border: 1.5px solid #6366f1;
        border-radius: 10px;
        padding: 12px 14px;
        margin-bottom: 12px;
        color: #1e293b;
        box-shadow: 0 2px 6px rgba(79, 70, 229, 0.1);
      }
      .srg-ack-bypass-summary-head {
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
        margin-bottom: 8px;
        padding-bottom: 6px;
        border-bottom: 1px solid rgba(99, 102, 241, 0.28);
      }
      .srg-ack-bypass-summary-title {
        margin: 0;
        font-size: 0.9rem;
        font-weight: 800;
        color: #312e81;
      }
      .srg-ack-bypass-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
        gap: 8px;
        font-size: 0.77rem;
      }
      .srg-ack-bypass-cell {
        background: rgba(255, 255, 255, 0.85);
        border: 1px solid rgba(99, 102, 241, 0.25);
        border-radius: 7px;
        padding: 7px 9px;
      }
      .srg-ack-bypass-label {
        font-size: 0.67rem;
        font-weight: 800;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: #4338ca;
        margin-bottom: 2px;
      }
      .srg-ack-bypass-val {
        color: #0f172a;
        font-weight: 600;
        word-break: break-word;
        white-space: pre-wrap;
      }
      [data-theme="dark"] .srg-ack-bypass-summary {
        background: linear-gradient(135deg, rgba(49, 46, 129, 0.36) 0%, rgba(120, 53, 15, 0.26) 100%);
        border-color: rgba(129, 140, 248, 0.58);
        color: #F8FAFC;
      }
      [data-theme="dark"] .srg-ack-bypass-summary-head {
        border-bottom-color: rgba(129, 140, 248, 0.35);
      }
      [data-theme="dark"] .srg-ack-bypass-summary-title { color: #C7D2FE; }
      [data-theme="dark"] .srg-ack-bypass-cell {
        background: rgba(15, 23, 42, 0.72);
        border-color: rgba(129, 140, 248, 0.32);
      }
      [data-theme="dark"] .srg-ack-bypass-label { color: #A5B4FC; }
      [data-theme="dark"] .srg-ack-bypass-val { color: #F8FAFC; }

      .srg-bypass-entry--pending { border-left-color: #f59e0b !important; }
      .srg-bypass-entry--authorized { border-left-color: #6366f1 !important; }
      .srg-bypass-entry--rejected { border-left-color: #e11d48 !important; }
      .srg-bypass-entry--withdrawn { border-left-color: #64748b !important; }

      .srg-status-pill {
        display: inline-block;
        padding: 1px 7px;
        border-radius: 999px;
        font-size: 0.67rem;
        font-weight: 800;
        vertical-align: middle;
      }
      .srg-status-pill--pending { background: #fef3c7; color: #92400e; border: 1px solid #f59e0b; }
      .srg-status-pill--authorized { background: #e0e7ff; color: #3730a3; border: 1px solid #6366f1; }
      .srg-status-pill--rejected { background: #ffe4e6; color: #9f1239; border: 1px solid #fb7185; }
      .srg-status-pill--withdrawn { background: #e2e8f0; color: #334155; border: 1px solid #94a3b8; }
      [data-theme="dark"] .srg-status-pill--pending { background: rgba(245, 158, 11, 0.24); color: #FDE68A; border-color: rgba(251, 191, 36, 0.5); }
      [data-theme="dark"] .srg-status-pill--authorized { background: rgba(99, 102, 241, 0.26); color: #C7D2FE; border-color: rgba(129, 140, 248, 0.55); }
      [data-theme="dark"] .srg-status-pill--rejected { background: rgba(244, 63, 94, 0.24); color: #FECDD3; border-color: rgba(251, 113, 133, 0.55); }
      [data-theme="dark"] .srg-status-pill--withdrawn { background: rgba(148, 163, 184, 0.2); color: #E2E8F0; border-color: rgba(148, 163, 184, 0.45); }

      /* Centered Scrollable Two-Step Bypass Modals */
      .srg-ack-modal-overlay {
        position: fixed;
        inset: 0;
        background: rgba(15, 23, 42, 0.68);
        backdrop-filter: blur(3px);
        z-index: 1200;
        display: none;
        align-items: center;
        justify-content: center;
        padding: 16px;
      }
      .srg-ack-modal-box {
        background: #ffffff;
        color: #0f172a;
        border: 1px solid #cbd5e1;
        border-radius: 14px;
        width: min(680px, 95vw);
        max-height: 90dvh;
        display: flex;
        flex-direction: column;
        overflow: hidden;
        box-shadow: 0 24px 60px rgba(15, 23, 42, 0.35);
      }
      .srg-ack-modal-box--wide {
        width: min(760px, 95vw);
      }
      .srg-ack-modal-header {
        background: linear-gradient(135deg, #7f1d1d 0%, #92400e 100%);
        color: #ffffff;
        padding: 14px 18px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 10px;
        flex-shrink: 0;
        border-bottom: 2px solid rgba(251, 191, 36, 0.5);
      }
      .srg-ack-modal-header--review {
        background: linear-gradient(135deg, #1e3a8a 0%, #3730a3 100%);
        border-bottom-color: rgba(165, 180, 252, 0.6);
      }
      .srg-ack-modal-header h3 {
        margin: 0;
        font-size: 1.02rem;
        font-weight: 800;
        color: #ffffff;
      }
      .srg-ack-modal-sub {
        font-size: 0.74rem;
        color: #f1f5f9;
        margin-top: 2px;
      }
      .srg-ack-modal-body {
        flex: 1 1 auto;
        min-height: 0;
        overflow-y: auto;
        -webkit-overflow-scrolling: touch;
        padding: 16px 18px;
        background: #f8fafc;
        display: flex;
        flex-direction: column;
        gap: 12px;
      }
      .srg-ack-modal-footer {
        flex-shrink: 0;
        padding: 12px 18px;
        background: #ffffff;
        border-top: 1px solid #cbd5e1;
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
      }
      .srg-ack-snapshot {
        background: #fffbeb;
        border: 1.5px solid #f59e0b;
        border-radius: 10px;
        padding: 10px 12px;
        font-size: 0.8rem;
        color: #78350f;
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
      }
      .srg-ack-form-group {
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .srg-ack-form-group label {
        font-size: 0.79rem;
        font-weight: 700;
        color: #1e293b;
      }
      .srg-ack-form-group select,
      .srg-ack-form-group input[type="text"],
      .srg-ack-form-group textarea {
        width: 100%;
        box-sizing: border-box;
        padding: 8px 10px;
        border: 1px solid #cbd5e1;
        border-radius: 7px;
        font-size: 0.82rem;
        background: #ffffff;
        color: #0f172a;
        font-family: inherit;
      }
      .srg-ack-form-group select:focus,
      .srg-ack-form-group input[type="text"]:focus,
      .srg-ack-form-group textarea:focus {
        outline: 2px solid #3b82f6;
        outline-offset: 1px;
        border-color: #3b82f6;
      }
      .srg-ack-error-inline {
        background: #fef2f2;
        border: 1px solid #fca5a5;
        color: #991b1b;
        border-radius: 7px;
        padding: 7px 10px;
        font-size: 0.78rem;
        font-weight: 700;
      }
      .srg-ack-unsigned-list {
        max-height: 165px;
        overflow-y: auto;
        border: 1px solid #cbd5e1;
        border-radius: 8px;
        background: #ffffff;
      }
      .srg-ack-card {
        background: #ffffff;
        border: 1px solid #cbd5e1;
        border-radius: 9px;
        padding: 10px 12px;
        font-size: 0.8rem;
      }
      .srg-ack-card-title {
        font-size: 0.76rem;
        font-weight: 800;
        text-transform: uppercase;
        letter-spacing: 0.03em;
        color: #1e3a8a;
        margin: 0 0 6px;
      }
      .srg-ack-decision-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 10px;
      }
      @media (max-width: 640px) {
        .srg-ack-decision-grid { grid-template-columns: 1fr; }
        .srg-ack-modal-box { max-height: 94dvh; border-radius: 10px; }
      }
      .srg-ack-decision-pane {
        border: 1.5px solid #cbd5e1;
        border-radius: 9px;
        padding: 10px 12px;
        background: #ffffff;
        display: flex;
        flex-direction: column;
        gap: 8px;
      }
      .srg-ack-decision-pane--auth {
        border-color: #6366f1;
        background: #eef2ff;
      }
      .srg-ack-decision-pane--reject {
        border-color: #fb7185;
        background: #fff1f2;
      }

      [data-theme="dark"] .srg-ack-modal-box {
        background: #1E293B;
        color: #F8FAFC;
        border-color: #334155;
      }
      [data-theme="dark"] .srg-ack-modal-body { background: #0F172A; }
      [data-theme="dark"] .srg-ack-modal-footer {
        background: #1E293B;
        border-top-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .srg-ack-snapshot {
        background: rgba(245, 158, 11, 0.16);
        border-color: rgba(251, 191, 36, 0.5);
        color: #FDE68A;
      }
      [data-theme="dark"] .srg-ack-form-group label { color: #E2E8F0; }
      [data-theme="dark"] .srg-ack-form-group select,
      [data-theme="dark"] .srg-ack-form-group input[type="text"],
      [data-theme="dark"] .srg-ack-form-group textarea {
        background: #0F172A;
        color: #F8FAFC;
        border-color: #475569;
      }
      [data-theme="dark"] .srg-ack-error-inline {
        background: rgba(239, 68, 68, 0.18);
        border-color: rgba(248, 113, 113, 0.55);
        color: #FCA5A5;
      }
      [data-theme="dark"] .srg-ack-unsigned-list,
      [data-theme="dark"] .srg-ack-card {
        background: #1E293B;
        border-color: #334155;
        color: #E2E8F0;
      }
      [data-theme="dark"] .srg-ack-card-title { color: #93C5FD; }
      [data-theme="dark"] .srg-ack-decision-pane--auth {
        background: rgba(67, 56, 202, 0.2);
        border-color: rgba(129, 140, 248, 0.55);
      }
      [data-theme="dark"] .srg-ack-decision-pane--reject {
        background: rgba(190, 18, 60, 0.2);
        border-color: rgba(251, 113, 133, 0.55);
      }

      /* Semantic High-Contrast Bypass Action Buttons & Diagnostic Pills */
      .srg-btn-bypass-request {
        background: #f59e0b !important;
        color: #1e1b0a !important;
        border: 1.5px solid #b45309 !important;
        font-weight: 800 !important;
        box-shadow: 0 1px 2px rgba(180, 83, 9, 0.22);
      }
      .srg-btn-bypass-request:hover {
        background: #d97706 !important;
        color: #ffffff !important;
        border-color: #92400e !important;
      }
      .srg-btn-bypass-withdraw {
        background: #fff1f2 !important;
        color: #9f1239 !important;
        border: 1.5px solid #e11d48 !important;
        font-weight: 700 !important;
      }
      .srg-btn-bypass-withdraw:hover {
        background: #e11d48 !important;
        color: #ffffff !important;
        border-color: #be123c !important;
      }
      .srg-btn-bypass-review {
        background: #3730a3 !important;
        color: #ffffff !important;
        border: 1.5px solid #312e81 !important;
        font-weight: 800 !important;
        box-shadow: 0 1px 3px rgba(55, 48, 163, 0.28);
      }
      .srg-btn-bypass-review:hover {
        background: #312e81 !important;
        color: #ffffff !important;
        border-color: #1e1b4b !important;
      }
      .srg-btn-bypass-view {
        background: #eef2ff !important;
        color: #3730a3 !important;
        border: 1.5px solid #6366f1 !important;
        font-weight: 700 !important;
      }
      .srg-btn-bypass-view:hover {
        background: #4f46e5 !important;
        color: #ffffff !important;
        border-color: #4338ca !important;
      }
      .srg-bypass-ineligible-pill {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        padding: 3px 9px;
        border-radius: 999px;
        font-size: 0.7rem;
        font-weight: 700;
        line-height: 1.25;
        background: #f1f5f9;
        color: #475569;
        border: 1px dashed #94a3b8;
        cursor: help;
        max-width: 300px;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
        vertical-align: middle;
      }
      .srg-bypass-ineligible-pill--compact {
        margin-top: 3px;
        padding: 1px 6px;
        font-size: 0.62rem;
        max-width: 150px;
      }
      .wf-bypass-step-btn {
        margin-top: 4px;
        padding: 2px 7px !important;
        font-size: 0.63rem !important;
        line-height: 1.25 !important;
        border-radius: 999px !important;
        cursor: pointer;
        white-space: nowrap;
      }
      [data-theme="dark"] .srg-btn-bypass-request {
        background: rgba(245, 158, 11, 0.28) !important;
        color: #FEF3C7 !important;
        border-color: #FBBF24 !important;
        box-shadow: none;
      }
      [data-theme="dark"] .srg-btn-bypass-request:hover {
        background: #D97706 !important;
        color: #FFFFFF !important;
        border-color: #FCD34D !important;
      }
      [data-theme="dark"] .srg-btn-bypass-withdraw {
        background: rgba(225, 29, 72, 0.22) !important;
        color: #FFE4E6 !important;
        border-color: #FB7185 !important;
      }
      [data-theme="dark"] .srg-btn-bypass-withdraw:hover {
        background: #E11D48 !important;
        color: #FFFFFF !important;
        border-color: #FDA4AF !important;
      }
      [data-theme="dark"] .srg-btn-bypass-review {
        background: #4F46E5 !important;
        color: #FFFFFF !important;
        border-color: #A5B4FC !important;
      }
      [data-theme="dark"] .srg-btn-bypass-review:hover {
        background: #4338CA !important;
        color: #FFFFFF !important;
        border-color: #C7D2FE !important;
      }
      [data-theme="dark"] .srg-btn-bypass-view {
        background: rgba(99, 102, 241, 0.22) !important;
        color: #E0E7FF !important;
        border-color: #818CF8 !important;
      }
      [data-theme="dark"] .srg-btn-bypass-view:hover {
        background: #4F46E5 !important;
        color: #FFFFFF !important;
        border-color: #A5B4FC !important;
      }
      [data-theme="dark"] .srg-bypass-ineligible-pill {
        background: rgba(30, 41, 59, 0.85);
        color: #CBD5E1;
        border-color: #475569;
      }
    `;
    document.head.appendChild(style);
  }

  function _bypassStatusMeta(statusVal) {
    const raw = String(statusVal || "").toLowerCase();
    if (raw.includes("pending")) {
      return {
        label: "Pending Program Head Authorization",
        pillCls: "srg-status-pill--pending",
        entryCls: "srg-bypass-entry--pending",
      };
    }
    if (raw.includes("authorized") || raw.includes("endorsed")) {
      return {
        label: "Authorized & Endorsed to Dean",
        pillCls: "srg-status-pill--authorized",
        entryCls: "srg-bypass-entry--authorized",
      };
    }
    if (raw.includes("reject")) {
      return {
        label: "Rejected",
        pillCls: "srg-status-pill--rejected",
        entryCls: "srg-bypass-entry--rejected",
      };
    }
    if (raw.includes("withdraw")) {
      return {
        label: "Withdrawn",
        pillCls: "srg-status-pill--withdrawn",
        entryCls: "srg-bypass-entry--withdrawn",
      };
    }
    return {
      label: statusVal || "Recorded",
      pillCls: "srg-status-pill--withdrawn",
      entryCls: "srg-bypass-entry--pending",
    };
  }

  function renderAckBypassBadgeHtml(ackBypass, fallbackStats, approvedUnderBypass) {
    const ab = ackBypass && typeof ackBypass === "object" ? ackBypass : null;
    if (!ab && !approvedUnderBypass) return "";
    const status = (ab && ab.bypass_status) || (approvedUnderBypass ? "authorized_by_program_head" : "");
    const counts = _normalizeAckCounts(ab, fallbackStats);
    const rateTxt = `${counts.acked}/${counts.total}, ${counts.pct}%`;
    if (status === "pending_program_head") {
      return `<div class="wf-bypass-pill wf-bypass-pill--pending">Bypass Pending PH Auth (${_esc(rateTxt)})</div>`;
    }
    if (status === "authorized_by_program_head" || approvedUnderBypass) {
      return `<div class="wf-bypass-pill wf-bypass-pill--authorized">Bypass Authorized by PH (${_esc(rateTxt)}) &rarr; Endorsed to Dean</div>`;
    }
    if (status === "rejected_by_program_head") {
      return `<div class="wf-bypass-pill wf-bypass-pill--rejected">Bypass Rejected by PH (${_esc(rateTxt)})</div>`;
    }
    return "";
  }

  function renderAckBypassSummaryCardHtml(wf, data) {
    ensureStyles();
    const w = wf || {};
    const d = data || {};
    const ab = w.ack_bypass || d.ack_bypass || null;
    const rateSnap = w.ack_rate_at_bypass || d.ack_rate_at_bypass || null;
    const isAuthorized = Boolean(
      (ab && ab.bypass_status === "authorized_by_program_head") ||
      w.approved_under_ack_bypass === true ||
      d.approved_under_ack_bypass === true
    );
    if (!isAuthorized) return "";

    const rec = Object.assign({}, ab || {}, rateSnap || {});
    const liveStats = d.student_ack_stats || w.student_ack_stats || {};
    const atCounts = _normalizeAckCounts(rec, liveStats);
    const liveCounts = _normalizeAckCounts(null, liveStats);
    const reasonCat = rec.reason_category || "Administrative Directive";
    const reasonText = rec.bypass_reason || "—";
    const memoRef = rec.memo_ref || "";
    const reqName = rec.requested_by_name || rec.requested_by || "Administrator";
    const reqRole = rec.requested_by_role ? ` (${String(rec.requested_by_role).toUpperCase()})` : "";
    const reqTs = rec.requested_at_pst || (rec.requested_at ? _formatPst(rec.requested_at) : "—");
    const authName = rec.authorized_by_name || rec.program_head_authorized_by_name || rec.program_head_authorized_by || rec.authorized_by || "Program Head";
    const authProg = rec.program_code || rec.program_head_program_code || rec.assigned_program_code || "";
    const authTs = rec.program_head_authorized_at_pst || rec.decided_at_pst || (rec.stamped_at_pst || "—");
    const authRemarks = rec.decision_remarks || "";

    return `
      <div class="srg-ack-bypass-summary" role="region" aria-label="Authorized FM-USeP-MID-07 Bypass Summary">
        <div class="srg-ack-bypass-summary-head">
          <h4 class="srg-ack-bypass-summary-title">
            🛡️ Authorized FM-USeP-MID-07 Bypass Summary
          </h4>
          <span class="srg-status-pill srg-status-pill--authorized">
            ${w.approved_under_ack_bypass || d.approved_under_ack_bypass ? "Approved Under Authorized Bypass" : "Authorized by Program Head &rarr; Endorsed to Dean"}
          </span>
        </div>
        <div class="srg-ack-bypass-grid">
          <div class="srg-ack-bypass-cell">
            <div class="srg-ack-bypass-label">Acknowledgment Rate at Bypass</div>
            <div class="srg-ack-bypass-val">${_esc(atCounts.acked)} / ${_esc(atCounts.total)} (${_esc(atCounts.pct)}%) &bull; Standard: &ge; 80% (${_esc(atCounts.minReq)} req.)</div>
          </div>
          <div class="srg-ack-bypass-cell">
            <div class="srg-ack-bypass-label">Current Live Signed Rate</div>
            <div class="srg-ack-bypass-val">${_esc(liveCounts.acked)} / ${_esc(liveCounts.total)} (${_esc(liveCounts.pct)}%) &bull; ${liveCounts.pending} unsigned</div>
          </div>
          <div class="srg-ack-bypass-cell">
            <div class="srg-ack-bypass-label">Reason Category${memoRef ? " &bull; Memo / Ref No." : ""}</div>
            <div class="srg-ack-bypass-val">${_esc(reasonCat)}${memoRef ? ` &bull; Ref: ${_esc(memoRef)}` : ""}</div>
          </div>
          <div class="srg-ack-bypass-cell">
            <div class="srg-ack-bypass-label">Admin Requester</div>
            <div class="srg-ack-bypass-val">${_esc(reqName)}${_esc(reqRole)}<br><span style="font-size:0.71rem; opacity:0.85;">${_esc(reqTs)}</span></div>
          </div>
          <div class="srg-ack-bypass-cell">
            <div class="srg-ack-bypass-label">Program Head Authorizer${authProg ? ` (${_esc(authProg)})` : ""}</div>
            <div class="srg-ack-bypass-val">${_esc(authName)}<br><span style="font-size:0.71rem; opacity:0.85;">${_esc(authTs)}</span></div>
          </div>
          <div class="srg-ack-bypass-cell" style="grid-column: 1 / -1;">
            <div class="srg-ack-bypass-label">Stated Bypass Justification</div>
            <div class="srg-ack-bypass-val">${_esc(reasonText)}</div>
          </div>
          ${authRemarks ? `
            <div class="srg-ack-bypass-cell" style="grid-column: 1 / -1;">
              <div class="srg-ack-bypass-label">Program Head Authorization Remarks</div>
              <div class="srg-ack-bypass-val">"${_esc(authRemarks)}"</div>
            </div>
          ` : ""}
        </div>
        <div style="margin-top:8px; font-size:0.72rem; opacity:0.9;">
          Mandatory inspection-before-lock remains active. Unsigned student signatures are never fabricated; missing students must sign FM-USeP-MID-07 in the Student Portal before final grades unlock.
        </div>
      </div>
    `;
  }

  function _renderBypassAuditLogHtml(bypassLog) {
    if (!Array.isArray(bypassLog) || bypassLog.length === 0) return "";
    const entriesHtml = bypassLog
      .slice()
      .reverse()
      .map((entry) => {
        const isMid07 =
          entry.bypass_type === BYPASS_TYPE_MID07_ACK ||
          entry.type === BYPASS_TYPE_MID07_ACK ||
          Boolean(entry.bypass_status || entry.actual_ack_count != null || entry.requested_by);

        if (isMid07) {
          const meta = _bypassStatusMeta(entry.status || entry.status_label || entry.bypass_status);
          const counts = _normalizeAckCounts(entry, null);
          const countsTxt = entry.total_enrolled != null || entry.actual_ack_count != null
            ? `${counts.acked}/${counts.total} enrolled (${counts.pct}%)`
            : "";
          const cat = entry.reason_category ? `<strong>${_esc(entry.reason_category)}</strong>` : "";
          const reason = entry.bypass_reason || entry.reason || "";
          const memo = entry.memo_ref ? ` &bull; Ref: <code>${_esc(entry.memo_ref)}</code>` : "";
          const reqWho = entry.requested_by_name || entry.requested_by || entry.full_name || entry.username || "";
          const reqTs = entry.requested_at_pst || (entry.requested_at ? _formatPst(entry.requested_at) : "");
          const authWho = entry.program_head_authorized_by_name || entry.authorized_by_name || entry.decided_by_name || entry.program_head_authorized_by || entry.decided_by || "";
          const authTs = entry.program_head_authorized_at_pst || entry.decided_at_pst || entry.timestamp_pst || _formatPst(entry.timestamp || entry.at);
          const remarks = entry.decision_remarks || entry.remarks || "";

          return `
            <div class="srg-bypass-entry ${meta.entryCls}">
              <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:6px;">
                <div>
                  <strong>FM-USeP-MID-07 Ack Bypass</strong>
                  <span class="srg-status-pill ${meta.pillCls}" style="margin-left:5px;">${_esc(entry.status || meta.label)}</span>
                </div>
                <span style="font-size:0.7rem; opacity:0.85;">${_esc(authTs || reqTs)}</span>
              </div>
              ${countsTxt ? `<div style="margin-top:3px;"><strong>Ack Rate:</strong> ${_esc(countsTxt)}${memo}</div>` : ""}
              ${(cat || reason) ? `<div style="margin-top:2px;">${cat}${cat && reason ? ": " : ""}${reason ? _esc(reason) : ""}</div>` : ""}
              <div style="margin-top:3px; font-size:0.71rem; opacity:0.9;">
                ${reqWho ? `<span><strong>Requester:</strong> ${_esc(reqWho)}${reqTs ? ` (${_esc(reqTs)})` : ""}</span>` : ""}
                ${authWho ? `<span style="margin-left:8px;"><strong>PH / Actor:</strong> ${_esc(authWho)}${entry.program_head_program_code ? ` (${_esc(entry.program_head_program_code)})` : ""}</span>` : ""}
              </div>
              ${remarks ? `<div style="margin-top:2px;"><strong>Remarks:</strong> "${_esc(remarks)}"</div>` : ""}
            </div>
          `;
        }

        const who = entry.full_name || entry.username || "Signatory";
        const role = entry.step_label || entry.role || "Reviewer";
        const ts = _formatPst(entry.timestamp || entry.at);
        const prevH = _shortHash(entry.previous_hash);
        const currH = _shortHash(entry.current_hash);
        const count = entry.diff_count != null ? entry.diff_count : (Array.isArray(entry.diff_summary) ? entry.diff_summary.length : 0);
        const rem = entry.remarks ? `<div style="margin-top:3px;"><strong>Remarks:</strong> "${_esc(entry.remarks)}"</div>` : "";
        const sumList = Array.isArray(entry.diff_summary) && entry.diff_summary.length
          ? `<div style="margin-top:3px; opacity:0.9;"><strong>Fields:</strong> ${_esc(entry.diff_summary.slice(0, 6).join("; "))}${entry.diff_summary.length > 6 ? "…" : ""}</div>`
          : "";
        return `
          <div class="srg-bypass-entry">
            <div><strong>${_esc(who)}</strong> (${_esc(role)}) &bull; <span>${_esc(ts)}</span></div>
            <div style="margin-top:2px;">Bypassed <strong>${_esc(count)}</strong> change(s) &bull; Hash: <code>${_esc(prevH)}</code> &rarr; <code>${_esc(currH)}</code></div>
            ${rem}
            ${sumList}
          </div>
        `;
      })
      .join("");

    return `
      <details class="srg-bypass-log">
        <summary>📜 Bypass Audit Log (${bypassLog.length} entry${bypassLog.length === 1 ? "" : "ies"})</summary>
        <div>${entriesHtml}</div>
      </details>
    `;
  }

  function _renderDiffRowsHtml(changesDiff) {
    if (!Array.isArray(changesDiff) || changesDiff.length === 0) {
      return `
        <tr>
          <td colspan="4" style="font-style:italic; opacity:0.85;">
            Content hash mismatch detected against submitted baseline (no granular field diff entries available).
          </td>
        </tr>
      `;
    }
    return changesDiff
      .map((item) => {
        const sec = item.section || "Syllabus";
        const fld = item.label || item.field || "Field";
        const beforeVal = item.before === undefined || item.before === null || item.before === "" ? "—" : String(item.before);
        const afterVal = item.after === undefined || item.after === null || item.after === "" ? "—" : String(item.after);
        return `
          <tr>
            <td style="font-weight:700; white-space:nowrap;">${_esc(sec)}</td>
            <td style="font-weight:600;">${_esc(fld)}</td>
            <td><div class="srg-diff-before">${_esc(beforeVal)}</div></td>
            <td><div class="srg-diff-after">${_esc(afterVal)}</div></td>
          </tr>
        `;
      })
      .join("");
  }

  /**
   * Renders the "Changes Detected Since Submission" alert, Before vs. After diff table,
   * Bypass / Return action buttons, and collapsible Bypass Audit Log.
   */
  function renderChangesDetectedBannerHtml(wf, courseId, opts) {
    ensureStyles();
    const o = opts || {};
    const workflow = wf || {};
    const bypassLog = Array.isArray(workflow.change_bypass_log) ? workflow.change_bypass_log : [];
    const changeDetected = Boolean(workflow.change_detected || o.changeDetectedFallback);

    if (!changeDetected && bypassLog.length === 0) {
      return "";
    }

    if (!changeDetected && bypassLog.length > 0) {
      return _renderBypassAuditLogHtml(bypassLog);
    }

    const cid = courseId || _getActiveCourseId() || "";
    const diffList = Array.isArray(workflow.changes_diff) ? workflow.changes_diff : [];
    const diffCount = workflow.diff_count != null ? workflow.diff_count : (o.diffCountFallback != null ? o.diffCountFallback : diffList.length);
    const subHash = _shortHash(workflow.submitted_hash);
    const curHash = _shortHash(workflow.current_hash || workflow.content_hash);
    const modBy = workflow.last_modified_by || (diffList[0] && diffList[0].changed_by) || "";
    const modAt = workflow.last_modified_at || (diffList[0] && diffList[0].changed_at) || "";

    const user = _getCurrentUser();
    const canAct = o.canAct !== undefined
      ? Boolean(o.canAct)
      : Boolean(workflow.can_sign || isAdminUser(user));
    const showActions = o.showActions !== false && canAct && cid;
    const hideReturnBtn = Boolean(o.hideReturnButton);
    const safeCidAttr = _esc(cid).replace(/'/g, "\\'");

    const bypassOnclick = o.inInspectionModal
      ? `window.SyllabusReviewGuard._bypassInsideInspectionModal('${safeCidAttr}')`
      : `window.SyllabusReviewGuard.bypassChangesFromUI('${safeCidAttr}')`;

    const returnOnclick = o.context === "stepper" && typeof global.openSignatureModal === "function"
      ? `openSignatureModal('return')`
      : `if(typeof quickSignRequest==='function'){quickSignRequest('${safeCidAttr}','return');}else if(typeof openSignatureModal==='function'){openSignatureModal('return');}`;

    return `
      <div class="srg-changes-alert" data-course-id="${_esc(cid)}">
        <div class="srg-changes-alert-head">
          <div>
            <h4 class="srg-changes-title">
              <span>⚠️ Changes Detected Since Submission</span>
              <span class="srg-badge-warn">${_esc(diffCount || diffList.length || 1)} Difference(s)</span>
            </h4>
            <div class="srg-changes-meta">
              Submitted hash <code>${_esc(subHash)}</code> differs from current hash <code>${_esc(curHash)}</code>.
              ${workflow.submitted_by_name ? `Submitted by <strong>${_esc(workflow.submitted_by_name)}</strong>${workflow.submitted_at ? ` (${_esc(_formatPst(workflow.submitted_at))})` : ""}. ` : ""}
              ${modBy || modAt ? `Last modified${modBy ? ` by <strong>${_esc(modBy)}</strong>` : ""}${modAt ? ` at ${_esc(_formatPst(modAt))}` : ""}.` : ""}
            </div>
          </div>
          ${showActions ? `
            <div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
              <button type="button" class="btn btn-warning btn-sm" style="font-weight:700;" onclick="${bypassOnclick}">
                ✅ Bypass Changes &amp; Proceed
              </button>
              ${hideReturnBtn ? "" : `
                <button type="button" class="btn btn-danger btn-sm" style="font-weight:700;" onclick="${returnOnclick}">
                  ↩️ Return for Revision
                </button>
              `}
            </div>
          ` : ""}
        </div>

        <div class="srg-diff-wrap">
          <table class="srg-diff-table">
            <thead>
              <tr>
                <th>Section</th>
                <th>Field</th>
                <th>Before (Submitted)</th>
                <th>After (Current)</th>
              </tr>
            </thead>
            <tbody>
              ${_renderDiffRowsHtml(diffList)}
            </tbody>
          </table>
        </div>
        ${_renderBypassAuditLogHtml(bypassLog)}
      </div>
    `;
  }

  function _syncWorkflowIntoLocalState(courseId, nextWf) {
    if (!nextWf) return;
    if (courseId && global.currentCourseId === courseId) {
      const prevWf = global.currentWorkflow;
      if (prevWf && nextWf.is_author === undefined && prevWf.is_author !== undefined) {
        nextWf.is_author = prevWf.is_author;
      }
      global.currentWorkflow = nextWf;
      if (global.currentCourse) global.currentCourse.workflow = nextWf;
      if (typeof global.computeWorkflowSyncHash === "function") {
        global.lastWorkflowSyncHash = global.computeWorkflowSyncHash(nextWf);
      }
    }
    if (global.approvalsState && courseId) {
      const lists = [
        global.approvalsState.pendingActionForMe,
        global.approvalsState.mySubmissions,
        global.approvalsState.institutionalRequests,
      ];
      lists.forEach((arr) => {
        if (!Array.isArray(arr)) return;
        arr.forEach((item) => {
          if (item && item.id === courseId) {
            item.workflow = nextWf;
            item.change_detected = Boolean(nextWf.change_detected);
            item.diff_count = Number(nextWf.diff_count || 0);
            if (nextWf.ack_bypass !== undefined) item.ack_bypass = nextWf.ack_bypass;
            if (nextWf.approved_under_ack_bypass !== undefined) item.approved_under_ack_bypass = Boolean(nextWf.approved_under_ack_bypass);
            if (nextWf.ack_rate_at_bypass !== undefined) item.ack_rate_at_bypass = nextWf.ack_rate_at_bypass;
            if (nextWf.can_review_ack_bypass !== undefined) item.can_review_ack_bypass = Boolean(nextWf.can_review_ack_bypass);
            if (nextWf.can_review_bypass !== undefined) item.can_review_bypass = Boolean(nextWf.can_review_bypass);
            if (nextWf.can_request_ack_bypass !== undefined) item.can_request_ack_bypass = Boolean(nextWf.can_request_ack_bypass);
            if (nextWf.can_request_bypass !== undefined) item.can_request_bypass = Boolean(nextWf.can_request_bypass);
            if (nextWf.can_withdraw_bypass !== undefined) item.can_withdraw_bypass = Boolean(nextWf.can_withdraw_bypass);
            if (nextWf.bypass_status !== undefined) item.bypass_status = nextWf.bypass_status;
            if (nextWf.bypass_block_reason !== undefined) item.bypass_block_reason = nextWf.bypass_block_reason;
            if (nextWf.bypass_request !== undefined) item.bypass_request = nextWf.bypass_request;
            if (nextWf.status === "approved" || nextWf.resolved === true) {
              item.user_can_act = false;
              item.resolved = true;
            }
          }
        });
      });
      if (nextWf.status === "approved" || nextWf.resolved === true) {
        global.approvalsState.pendingActionForMe = (global.approvalsState.pendingActionForMe || []).filter(
          (item) => item && item.id !== courseId
        );
      }
    }
  }

  function _refreshAllViewsAfterWorkflowChange(courseId, nextWf, options) {
    if (global.__srgHostBridge && typeof global.__srgHostBridge.applyWorkflowUpdate === "function") {
      global.__srgHostBridge.applyWorkflowUpdate(courseId, nextWf, options || {});
      return;
    }
    if (typeof global.invalidateCourseCache === "function" && courseId) {
      global.invalidateCourseCache(courseId);
    }
    _syncWorkflowIntoLocalState(courseId, nextWf);
    if (typeof global.renderWorkflowStepper === "function") {
      global.renderWorkflowStepper({ skipAckReload: true });
    }
    if (typeof global.checkSyllabusLock === "function") {
      global.checkSyllabusLock();
    }
    if (typeof global.renderApprovalsList === "function") {
      global.renderApprovalsList();
    }
    if (typeof global.loadApprovalRequests === "function") {
      global.loadApprovalRequests(true, true).catch(() => {});
    }
  }

  /**
   * Calls POST /api/courses/<courseId>/workflow/bypass-changes with optional remarks.
   */
  async function bypassChangesFromUI(courseId, remarksOverride, refreshCallback) {
    const cid = courseId || _getActiveCourseId();
    if (!cid) return null;

    let remarks = remarksOverride;
    if (remarks === undefined || remarks === null) {
      const entered = global.prompt(
        "Bypass detected changes and proceed with review?\nOptional audit remarks (leave blank or enter reason):",
        ""
      );
      if (entered === null) {
        return null;
      }
      remarks = entered;
    }

    try {
      const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/workflow/bypass-changes`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ remarks: String(remarks || "").trim() }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        _toast(data.error || "Failed to bypass detected changes.", "error");
        return null;
      }

      _refreshAllViewsAfterWorkflowChange(cid, data.workflow || null);
      _toast(data.message || "Changes bypassed and logged to audit trail.", "success");

      if (typeof refreshCallback === "function") {
        await refreshCallback(data);
      }
      return data;
    } catch (err) {
      console.error("Bypass changes error:", err);
      _toast("Network error bypassing changes: " + err.message, "error");
      return null;
    }
  }

  function _ensureInspectionModalDom() {
    ensureStyles();
    let modal = document.getElementById(INSPECTION_MODAL_ID);
    if (modal) return modal;

    modal = document.createElement("div");
    modal.id = INSPECTION_MODAL_ID;
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "sylInspectModalTitle");
    modal.onclick = function (e) {
      if (e.target === modal) closeSyllabusInspectionModal();
    };
    modal.innerHTML = `
      <div class="srg-modal-box">
        <div class="srg-modal-header">
          <div>
            <h3 id="sylInspectModalTitle">🔍 Mandatory Syllabus Inspection &amp; Final Approval</h3>
            <div id="sylInspectModalSubtitle" class="srg-modal-sub">Loading full syllabus snapshot...</div>
          </div>
          <div style="display:flex; align-items:center; gap:8px;">
            <a id="sylInspectPdfLink" href="#" target="_blank" class="btn btn-outline btn-sm" style="display:none;">📄 Download Syllabus PDF</a>
            <button type="button" class="srg-modal-close" aria-label="Close" onclick="window.SyllabusReviewGuard.closeSyllabusInspectionModal()">&times;</button>
          </div>
        </div>
        <div id="sylInspectBody" class="srg-modal-body"></div>
        <div id="sylInspectFooter" class="srg-modal-footer"></div>
      </div>
    `;
    document.body.appendChild(modal);
    return modal;
  }

  function closeSyllabusInspectionModal() {
    const modal = document.getElementById(INSPECTION_MODAL_ID);
    if (modal) modal.style.display = "none";
    _modalState.isSubmitting = false;
    _modalState.conflictBannerMsg = "";
  }

  function _renderKv(label, val) {
    const display = val === undefined || val === null || String(val).trim() === "" ? "—" : String(val);
    return `
      <div class="srg-kv">
        <div class="srg-kv-label">${_esc(label)}</div>
        <div class="srg-kv-val">${_esc(display)}</div>
      </div>
    `;
  }

  /**
   * Renders the syllabus author's immutable e-signature snapshot (image or graceful
   * italic name + PST submission stamp fallback + warning pill when missing).
   */
  function formatAuthorSignatureHtml(snapshot) {
    if (typeof document !== "undefined" && document.head) ensureStyles();
    const s = snapshot && typeof snapshot === "object" ? snapshot : {};
    const fullName = String(s.full_name || s.username || "Faculty Author").trim();
    const positionTitle = String(s.position_title || "Faculty").trim();
    const submittedPst = String(s.submitted_at_pst || "").trim() || (s.submitted_at ? _formatPst(s.submitted_at) : "—");
    const sigData = String(s.signature_data || "").trim();
    const hasImg = Boolean(s.has_signature_image && sigData);
    const warningMsg = String(s.missing_signature_warning || "").trim();

    const sigVisualHtml = hasImg
      ? `<div class="srg-author-sig-img-wrap">
           <img src="${_esc(sigData)}" alt="Author E-Signature (${_esc(fullName)})" />
         </div>`
      : `<div class="srg-author-sig-fallback">
           <div class="srg-author-sig-script">${_esc(fullName)}</div>
           <div class="srg-author-sig-meta">Submitted: ${_esc(submittedPst)}</div>
         </div>`;

    const warningHtml = warningMsg
      ? `<div class="srg-author-sig-warning" role="status">⚠ ${_esc(warningMsg)}</div>`
      : "";

    return `
      <div class="srg-author-sig-box" data-sig-source="${_esc(s.source || "fallback")}">
        ${sigVisualHtml}
        <div class="srg-author-sig-name">${_esc(fullName.toUpperCase())}</div>
        <div class="srg-author-sig-meta">${_esc(positionTitle)} &bull; Date Submitted: ${_esc(submittedPst)}</div>
        ${warningHtml}
      </div>
    `;
  }

  /**
   * Renders a clean, Light & Dark Mode readable syllabus inspection reader
   * (Course Metadata, Description, CLOs, PGO/PI/IGA/CDIO Alignment, Grading Plan,
   * Rubrics, Learning Plan, References & Policies) from an inspection payload.
   */
  function renderSyllabusReaderHtml(payload) {
    if (typeof document !== "undefined" && document.head) ensureStyles();
    const data = payload && typeof payload === "object" ? payload : {};
    const meta = (data && data.metadata) || {};
    const wf = (data && data.workflow) || {};
    const changeInfo = (data && data.change_info) || {};

    const courseCode = meta.course_code || data.course_code || "";
    const courseTitle = meta.course_title || data.course_title || "";
    const section = Array.isArray(meta.sections) && meta.sections.length ? meta.sections.join(", ") : (meta.section || data.section || "");
    const programs = Array.isArray(meta.programs) && meta.programs.length ? meta.programs.join(", ") : (meta.program_code || data.program_code || "");
    const semesterAy = meta.semester_ay || data.semester_ay || "";
    const creditUnits = meta.credit_units || data.credit_units || "";
    const facultyName = meta.faculty_name || data.faculty_name || data.owner || "";
    const college = meta.college || data.college || "College of Engineering";

    // Prerequisites / Corequisites
    const prereqRows = Array.isArray(meta.prereq_coreq_table) ? meta.prereq_coreq_table : [];
    const prereqHtml = prereqRows.length
      ? prereqRows
          .map((r) => `${r.req_type || "Pre-req"}: ${r.course_code || ""} ${r.course_title || ""}`.trim())
          .join("\n")
      : `Prerequisites: ${meta.prerequisites || "None"}\nCorequisites: ${meta.corequisites || "None"}`;

    // SDGs
    const sdgRows = Array.isArray(meta.sdg_table) ? meta.sdg_table : [];
    const sdgHtml = sdgRows.length
      ? sdgRows.map((s) => `${s.sdg || s.code || ""} ${s.title || s.description || ""}`.trim()).join("\n")
      : (meta.sdg_alignments || "—");

    // 2. CLOs & PGO/PI/IGA/CDIO Alignment
    const clos = Array.isArray(data.course_outcomes) ? data.course_outcomes : [];
    const cloRowsHtml = clos.length
      ? clos
          .map((co) => {
            const pgo = co.program_outcomes || co.pgo_code || "—";
            const pi = co.performance_indicator || "—";
            const iga = co.iga_aligned || co.iga || "—";
            const cdio = co.cdio_skills || co.cdio_aligned || co.cdio || "—";
            const ied = co.ied_level || co.ied || "—";
            const targets = `${co.target_score_pct != null ? co.target_score_pct : 75}% score / ${co.target_class_pass_pct != null ? co.target_class_pass_pct : 50}% pass`;
            return `
              <tr>
                <td style="font-weight:800; white-space:nowrap;">${_esc(co.co_id || "CLO")}</td>
                <td>${_esc(co.description || "—")}</td>
                <td>${_esc(pgo)}</td>
                <td>${_esc(pi)}</td>
                <td>${_esc(iga)}</td>
                <td>${_esc(cdio)}</td>
                <td style="font-weight:700; text-align:center;">${_esc(ied)}</td>
                <td style="white-space:nowrap;">${_esc(targets)}</td>
              </tr>
            `;
          })
          .join("")
      : `<tr><td colspan="8" style="text-align:center; font-style:italic;">No Course Learning Outcomes recorded.</td></tr>`;

    // 3. Assessment Activities & Grading Plan + Terms
    const acts = Array.isArray(meta.syllabus_assessment_activities) ? meta.syllabus_assessment_activities : [];
    const actsRowsHtml = acts.length
      ? acts
          .map((a) => {
            const itemsSummary = a.is_major_assessment
              ? `Major (${a.major_scope || "independent"}: ${a.items_count || 1})`
              : `Mid: ${a.items_midterm != null ? a.items_midterm : (a.items_per_term || 1)} / Fin: ${a.items_finals != null ? a.items_finals : (a.items_per_term || 1)}`;
            return `
              <tr>
                <td style="font-weight:800;">${_esc(a.code || "—")}</td>
                <td>${_esc(a.type || "Summative")}</td>
                <td style="font-weight:600;">${_esc(a.activity || "—")}</td>
                <td>${_esc(a.description || "—")}</td>
                <td>${_esc(a.clo_aligned || "—")}</td>
                <td>${_esc(itemsSummary)}</td>
                <td style="font-weight:700;">${_esc(a.weight_pct != null ? a.weight_pct + "%" : "—")}</td>
              </tr>
            `;
          })
          .join("")
      : `<tr><td colspan="7" style="text-align:center; font-style:italic;">No assessment activities declared.</td></tr>`;

    const terms = Array.isArray(data.terms) ? data.terms : [];
    const gradingScheme = meta.grading_scheme || "term_based";
    const termsSummary = terms.length
      ? terms.map((t) => `${t.name || t.term || "Term"}: ${t.weight_pct != null ? t.weight_pct + "%" : "—"}`).join(" • ")
      : gradingScheme === "lecture_lab"
        ? `Lecture: ${meta.lecture_weight != null ? meta.lecture_weight : 60}% • Laboratory: ${meta.lab_weight != null ? meta.lab_weight : 40}%`
        : `Midterm: ${meta.midterm_weight != null ? meta.midterm_weight : 50}% • Finals: ${meta.finals_weight != null ? meta.finals_weight : 50}%`;

    // 4. Measurement Rubrics
    const rubrics = Array.isArray(data.rubrics) ? data.rubrics : [];
    const rubricsHtml = rubrics.length
      ? rubrics
          .map((rub, idx) => {
            const criteria = Array.isArray(rub.criteria) ? rub.criteria : [];
            const acc = Array.isArray(rub.assessment_codes) && rub.assessment_codes.length
              ? rub.assessment_codes.join(", ")
              : (rub.assessment_code || "—");
            const critRows = criteria.length
              ? criteria
                  .map((c) => {
                    const wt = rub.scoring_mode === "points"
                      ? `${c.max_points != null ? c.max_points : (c.weight_pct || 0)} pts`
                      : `${c.weight_pct != null ? c.weight_pct : 0}%`;
                    const descMap = c.descriptors || c.level_descriptions || {};
                    const descTxt = typeof descMap === "object"
                      ? Object.entries(descMap).map(([k, v]) => `${k}: ${v}`).join(" | ")
                      : String(descMap || "");
                    return `
                      <tr>
                        <td style="font-weight:700;">${_esc(c.name || c.criterion || "Criterion")}</td>
                        <td style="white-space:nowrap; font-weight:700;">${_esc(wt)}</td>
                        <td>${_esc(c.description || descTxt || "—")}</td>
                      </tr>
                    `;
                  })
                  .join("")
              : `<tr><td colspan="3" style="font-style:italic;">No criteria defined.</td></tr>`;
            return `
              <div class="srg-rubric-box">
                <div style="display:flex; justify-content:space-between; flex-wrap:wrap; gap:6px; margin-bottom:6px;">
                  <strong>Rubric #${idx + 1}: ${_esc(rub.title || "Untitled Rubric")}</strong>
                  <span class="srg-badge-info">Mode: ${_esc(rub.scoring_mode || "percentage")} &bull; Assessments: ${_esc(acc)} &bull; CLOs: ${_esc(rub.clo_ids_str || "—")}</span>
                </div>
                <div class="srg-table-wrap">
                  <table class="srg-table">
                    <thead><tr><th>Criterion</th><th>Weight / Pts</th><th>Descriptors</th></tr></thead>
                    <tbody>${critRows}</tbody>
                  </table>
                </div>
              </div>
            `;
          })
          .join("")
      : `<div style="font-size:0.78rem; font-style:italic; opacity:0.8;">No measurement rubrics defined.</div>`;

    // 5. Learning Plan Table
    const lpRows = Array.isArray(meta.learning_plan_table) ? meta.learning_plan_table : [];
    const lpHtml = lpRows.length
      ? lpRows
          .map(
            (r, idx) => `
            <tr>
              <td style="font-weight:700; text-align:center;">${idx + 1}</td>
              <td>${_esc(r.time_frame || "—")}</td>
              <td>${_esc(r.ilo || "—")}</td>
              <td style="font-weight:700;">${_esc(r.clo || "—")}</td>
              <td>${_esc(r.topics || "—")}</td>
              <td>${_esc(r.tla || "—")}</td>
              <td>${_esc(r.required_reading || "—")}</td>
              <td>${_esc(r.assessment_activities || "—")}</td>
            </tr>
          `
          )
          .join("")
      : `<tr><td colspan="8" style="text-align:center; font-style:italic;">No Learning Plan entries recorded.</td></tr>`;

    // 6. References & Course Policies
    const refs = Array.isArray(meta.references_table) ? meta.references_table : [];
    const refsHtml = refs.length
      ? refs.map((r) => `<tr><td style="font-weight:700; width:90px;">${_esc(r.code || "—")}</td><td>${_esc(r.reference || "—")}</td></tr>`).join("")
      : `<tr><td colspan="2" style="font-style:italic;">No references listed.</td></tr>`;

    const pols = Array.isArray(meta.policies_table) ? meta.policies_table : [];
    const polsHtml = pols.length
      ? pols
          .map(
            (p, idx) => `
            <tr>
              <td style="font-weight:700; width:50px; text-align:center;">${_esc(p.number || String(idx + 1))}</td>
              <td style="font-weight:700; width:220px;">${_esc(p.title || "Policy")}</td>
              <td>${_esc(p.description || "—")}</td>
            </tr>
          `
          )
          .join("")
      : `<tr><td colspan="3" style="font-style:italic;">No classroom policies listed.</td></tr>`;

    return `
      <div class="srg-reader-wrap">
        <!-- 1. Institutional Header & Course Info -->
        <div class="srg-section-card">
          <div class="srg-section-title">
            <span>🏛️ I. Institutional Header &amp; Course Information</span>
            <span class="srg-badge-info">Hash: ${_esc(_shortHash(changeInfo.current_hash || wf.current_hash || wf.content_hash))}</span>
          </div>
          <div style="display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px; margin-bottom:10px; font-size:0.8rem;">
            <div>
              <strong>${_esc(meta.university || "University of Southeastern Philippines")}</strong> &bull;
              ${_esc(college)} &bull; ${_esc(meta.campus || "Obrero Campus")}
            </div>
            <div>
              <strong>Version:</strong> ${_esc(meta.version_number || "2026-1.0")} (${_esc(meta.version_note || "New")})
            </div>
          </div>
          <div class="srg-info-grid">
            ${_renderKv("Course Code", courseCode)}
            ${_renderKv("Course Title", courseTitle)}
            ${_renderKv("Program(s)", programs)}
            ${_renderKv("Section(s)", section)}
            ${_renderKv("Semester / AY", semesterAy)}
            ${_renderKv("Credit Units & Format", `${creditUnits}${meta.lec_lab ? " (" + meta.lec_lab + ")" : ""}`)}
            ${_renderKv("Year Level / Schedule / Room", `${meta.year_level || "—"} | ${meta.schedule || "—"} | ${meta.room || "—"}`)}
            ${_renderKv("Faculty in Charge", `${facultyName}${meta.faculty_email ? "\n" + meta.faculty_email : ""}${meta.consultation_hours ? "\nConsult: " + meta.consultation_hours : ""}`)}
            ${_renderKv("Program Head / Dean", `Program Head: ${meta.program_head || "—"}\nDean: ${meta.dean_name || "—"}`)}
          </div>
          <div class="srg-info-grid" style="margin-top:10px;">
            ${_renderKv("Course Description", meta.course_description)}
            ${_renderKv("Pre-requisites & Co-requisites", prereqHtml)}
            ${_renderKv("SDG Alignments", sdgHtml)}
            ${_renderKv("Student Workload", meta.workload_description)}
            ${_renderKv("Passing Grade Conditions", `${meta.passing_grade_conditions || "Minimum passing mark applies."}\nBase Passing Cutoff: ${meta.passing_percentage || 75}%`)}
          </div>
        </div>

        <!-- 2. Course Learning Outcomes & Alignment -->
        <div class="srg-section-card">
          <div class="srg-section-title">
            <span>🎯 II. Course Learning Outcomes (CLOs) &amp; PGO / PI / IGA / CDIO Alignment</span>
            <span class="srg-badge-info">${clos.length} CLO(s)</span>
          </div>
          <div class="srg-table-wrap">
            <table class="srg-table">
              <thead>
                <tr>
                  <th>CLO</th>
                  <th>Description</th>
                  <th>PGO</th>
                  <th>Performance Indicator (PI)</th>
                  <th>IGA</th>
                  <th>CDIO</th>
                  <th>I-E-D</th>
                  <th>Targets</th>
                </tr>
              </thead>
              <tbody>${cloRowsHtml}</tbody>
            </table>
          </div>
        </div>

        <!-- 3. Assessment Activities & Grading Plan -->
        <div class="srg-section-card">
          <div class="srg-section-title">
            <span>📊 III. Assessment Activities, Grading Plan &amp; Terms</span>
            <span class="srg-badge-info">${_esc(gradingScheme)} &bull; ${_esc(termsSummary)}</span>
          </div>
          <div class="srg-table-wrap">
            <table class="srg-table">
              <thead>
                <tr>
                  <th>Code</th>
                  <th>Type</th>
                  <th>Activity</th>
                  <th>Description</th>
                  <th>Aligned CLOs</th>
                  <th>Items / Scope</th>
                  <th>Weight</th>
                </tr>
              </thead>
              <tbody>${actsRowsHtml}</tbody>
            </table>
          </div>
        </div>

        <!-- 4. Measurement Rubrics -->
        <div class="srg-section-card">
          <div class="srg-section-title">
            <span>📐 IV. Measurement System (Rubrics)</span>
            <span class="srg-badge-info">${rubrics.length} Rubric(s)</span>
          </div>
          ${rubricsHtml}
        </div>

        <!-- 5. Learning Plan Table -->
        <div class="srg-section-card">
          <div class="srg-section-title">
            <span>📅 V. Course Learning Plan</span>
            <span class="srg-badge-info">${lpRows.length} Row(s)</span>
          </div>
          <div class="srg-table-wrap">
            <table class="srg-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Time Frame</th>
                  <th>Intended Learning Outcomes (ILO)</th>
                  <th>CLOs</th>
                  <th>Topics</th>
                  <th>TLA</th>
                  <th>Required Reading</th>
                  <th>Assessment Activities</th>
                </tr>
              </thead>
              <tbody>${lpHtml}</tbody>
            </table>
          </div>
        </div>

        <!-- 6. References & Course Policies -->
        <div class="srg-section-card">
          <div class="srg-section-title">
            <span>📚 VI. References &amp; Classroom Policies</span>
          </div>
          <div style="display:grid; grid-template-columns:1fr 1fr; gap:12px;">
            <div>
              <div style="font-size:0.78rem; font-weight:700; margin-bottom:6px;">References (${refs.length})</div>
              <div class="srg-table-wrap">
                <table class="srg-table">
                  <thead><tr><th>Code</th><th>Citation</th></tr></thead>
                  <tbody>${refsHtml}</tbody>
                </table>
              </div>
            </div>
            <div>
              <div style="font-size:0.78rem; font-weight:700; margin-bottom:6px;">Classroom Policies (${pols.length})</div>
              <div class="srg-table-wrap">
                <table class="srg-table">
                  <thead><tr><th>#</th><th>Policy</th><th>Details</th></tr></thead>
                  <tbody>${polsHtml}</tbody>
                </table>
              </div>
            </div>
          </div>
        </div>
      </div>
    `;
  }

  function _renderInspectionBody(data) {
    const wf = (data && data.workflow) || {};
    const changeInfo = (data && data.change_info) || {};
    const cid = (data && data.course_id) || _modalState.courseId || "";

    // Change detection or conflict banner
    let changeBannerHtml = "";
    if (_modalState.conflictBannerMsg) {
      changeBannerHtml += `
        <div class="srg-conflict-banner">
          ⚠️ ${_esc(_modalState.conflictBannerMsg)}
        </div>
      `;
    }
    const mergedWf = Object.assign({}, wf, {
      change_detected: Boolean(changeInfo.change_detected || wf.change_detected),
      changes_diff: changeInfo.changes_diff || wf.changes_diff || [],
      diff_count: changeInfo.diff_count != null ? changeInfo.diff_count : wf.diff_count,
      submitted_hash: changeInfo.submitted_hash || wf.submitted_hash,
      current_hash: changeInfo.current_hash || wf.current_hash || wf.content_hash,
      last_modified_at: changeInfo.last_modified_at || wf.last_modified_at,
      last_modified_by: changeInfo.last_modified_by || wf.last_modified_by,
    });
    changeBannerHtml += renderChangesDetectedBannerHtml(mergedWf, cid, {
      canAct: Boolean(data.can_bypass_changes || data.user_can_act || isAdminUser(_getCurrentUser())),
      inInspectionModal: true,
      hideReturnButton: true,
    });

    // 7. Student Acknowledgment, Author Signature Snapshot & Sealed Signatures
    const ack = data.student_ack_stats || wf.student_ack_stats || {};
    const totalAck = Number(ack.total_acknowledged || 0);
    const totalStu = Number(ack.total_students || 0);
    const ackPct = ack.percentage != null ? Number(ack.percentage) : (totalStu > 0 ? Math.round((totalAck / totalStu) * 100) : 0);
    const minReq = ack.min_required != null ? ack.min_required : Math.ceil(totalStu * 0.8);
    const meetsAck = Boolean(ack.meets_threshold);

    const authorSnap = data.author_signature_snapshot || wf.author_signature_snapshot || null;
    const authorSigSectionHtml = authorSnap
      ? `<div style="margin-bottom:10px;">
           <div style="font-size:0.76rem; font-weight:700; margin-bottom:6px;">Author Conforme Signature Snapshot</div>
           ${formatAuthorSignatureHtml(authorSnap)}
         </div>`
      : "";

    const sigs = Array.isArray(wf.signatures) ? wf.signatures : [];
    const sigsHtml = sigs.length
      ? `<div class="srg-info-grid">${sigs
          .map(
            (s) => `
          <div class="srg-kv">
            <div class="srg-kv-label">${_esc(s.action_label || s.label || s.step || "Signatory")}</div>
            <div class="srg-kv-val">${_esc(s.full_name || s.username || "—")}${s.title ? ` (${_esc(s.title)})` : ""}</div>
            ${s.signature_data ? `<div style="margin:6px 0; text-align:center; background:#ffffff; border:1px dashed #cbd5e1; border-radius:4px; padding:4px;"><img src="${_esc(s.signature_data)}" alt="Signature" style="max-height:40px; max-width:100%; object-fit:contain;" /></div>` : ""}
            <div style="font-size:0.7rem; opacity:0.85;">Signed: ${_esc(_formatPst(s.signed_at))}</div>
            ${s.remarks ? `<div style="font-size:0.7rem; margin-top:3px; font-style:italic;">"${_esc(s.remarks)}"</div>` : ""}
          </div>
        `
          )
          .join("")}</div>`
      : `<div style="font-size:0.78rem; font-style:italic; opacity:0.8;">No sealed signatures yet in this cycle.</div>`;

      const hasAuthorizedBypass = _hasValidAuthorizedAckBypass(wf, data);
      const bypassSummaryHtml = hasAuthorizedBypass ? renderAckBypassSummaryCardHtml(wf, data) : "";
      const bypassBadgeClass = meetsAck ? "srg-badge-ok" : (hasAuthorizedBypass ? "srg-badge-info" : "srg-badge-warn");
      const bypassBadgeLabel = meetsAck
        ? "80% Threshold Met"
        : hasAuthorizedBypass
          ? "Authorized Bypass (Endorsed to Dean)"
          : `Requires ${minReq} (80%)`;

      return `
      ${changeBannerHtml}
      ${bypassSummaryHtml}
      ${renderSyllabusReaderHtml(data)}

      <!-- 7. Student Acknowledgment & Sealed Signatures -->
      <div class="srg-section-card">
        <div class="srg-section-title">
          <span>📜 VII. Student Acknowledgment (FM-USeP-MID-07) &amp; Sealed Signatures</span>
          <span class="${bypassBadgeClass}">
            ${totalAck}/${totalStu} Students (${ackPct}%) — ${bypassBadgeLabel}
          </span>
        </div>
        ${!meetsAck && wf.status === "for_dean_approval" && !hasAuthorizedBypass ? `
          <div class="srg-conflict-banner" style="margin-bottom:10px;">
            🔒 Student acknowledgment is below the 80% threshold (${totalAck}/${totalStu}, ${ackPct}%). Dean approval is blocked until at least ${minReq} students sign FM-USeP-MID-07.
          </div>
        ` : ""}
        ${authorSigSectionHtml}
        ${sigsHtml}
      </div>
    `;
  }

  function _renderInspectionFooter(data) {
    const footer = document.getElementById("sylInspectFooter");
    if (!footer) return;

    const wf = (data && data.workflow) || {};
    const changeInfo = (data && data.change_info) || {};
    const hasChanges = Boolean(changeInfo.change_detected || wf.change_detected);
    const ack = data.student_ack_stats || wf.student_ack_stats || {};
    const isDeanStep = wf.status === "for_dean_approval";
    const hasAuthorizedBypass = _hasValidAuthorizedAckBypass(wf, data);
    const ackBlocked = Boolean(isDeanStep && ack && ack.meets_threshold === false && !hasAuthorizedBypass);

    const user = _getCurrentUser();
    const hasSavedSig = Boolean(user && (user.signature_data || user.has_signature));
    const savedSigImg = user && user.signature_data ? user.signature_data : "";

    footer.innerHTML = `
      <div class="srg-footer-grid">
        <div>
          <label class="srg-confirm-box" for="sylInspectConfirmChk">
            <input type="checkbox" id="sylInspectConfirmChk" style="width:16px; height:16px; cursor:pointer;" />
            <span>I have inspected and reviewed this syllabus</span>
          </label>
          ${hasChanges ? `
            <div class="srg-bypass-inline-box">
              <label style="display:flex; align-items:center; gap:7px; font-weight:700; cursor:pointer;">
                <input type="checkbox" id="sylInspectBypassChk" style="width:15px; height:15px; cursor:pointer;" />
                <span>Acknowledge &amp; bypass detected changes since submission to proceed with approval</span>
              </label>
              <input type="text" id="sylInspectBypassRemarks" placeholder="Optional bypass audit remarks..." style="width:100%; margin-top:6px; padding:5px 8px; border:1px solid #d97706; border-radius:6px; font-size:0.77rem;" />
            </div>
          ` : ""}
          <div style="margin-top:8px;">
            <label for="sylInspectRemarks" style="display:block; font-size:0.77rem; font-weight:700; margin-bottom:3px;">
              Dean / Signatory Remarks <span style="font-weight:500; opacity:0.8;">(required when returning for revision)</span>:
            </label>
            <textarea id="sylInspectRemarks" rows="2" style="width:100%; padding:6px 8px; border:1px solid #cbd5e1; border-radius:6px; font-size:0.78rem;" placeholder="Enter approval remarks or specific revision instructions..."></textarea>
          </div>
        </div>

        <div>
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
            <span style="font-size:0.77rem; font-weight:700;">Electronic Signature Seal:</span>
            ${hasSavedSig ? `
              <button type="button" id="sylInspectTogglePadBtn" class="btn btn-outline-secondary btn-sm" style="font-size:0.7rem; padding:2px 8px;">
                Draw New Signature
              </button>
            ` : ""}
          </div>

          <div id="sylInspectSavedSigWrap" class="srg-sig-preview-box" style="display:${hasSavedSig ? "block" : "none"};">
            ${savedSigImg
              ? `<img src="${_esc(savedSigImg)}" alt="Saved E-Signature" style="max-height:56px; max-width:100%; object-fit:contain;" />`
              : `<div style="font-size:0.76rem; font-weight:700;">✓ Saved profile e-signature on file</div>`}
            <div style="font-size:0.7rem; margin-top:3px; opacity:0.85;">
              Signed as <strong>${_esc((user && (user.full_name || user.username)) || "Signatory")}</strong>
            </div>
          </div>

          <div id="sylInspectDrawPadWrap" class="srg-sig-preview-box" style="display:${hasSavedSig ? "none" : "block"};">
            <canvas id="sylInspectSigCanvas" width="380" height="84" style="width:100%; height:84px; background:#ffffff; border-radius:4px; border:1px solid #cbd5e1; touch-action:none; cursor:crosshair; display:block;"></canvas>
            <div style="display:flex; justify-content:space-between; align-items:center; margin-top:4px;">
              <span style="font-size:0.69rem; opacity:0.8;">Draw your signature above</span>
              <button type="button" id="sylInspectClearPadBtn" class="btn btn-outline-secondary btn-sm" style="font-size:0.69rem; padding:2px 7px;">Clear</button>
            </div>
          </div>
        </div>
      </div>

      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; padding-top:6px; border-top:1px solid rgba(148,163,184,0.3);">
        <div style="font-size:0.72rem; opacity:0.8;">
          SHA-256 hash sealed on approval: <code>${_esc(_shortHash(changeInfo.current_hash || wf.current_hash || wf.content_hash))}</code>
        </div>
        <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center;">
          <button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeSyllabusInspectionModal()">Cancel</button>
          <button type="button" id="sylInspectReturnBtn" class="btn btn-danger btn-sm" style="font-weight:700;">↩️ Return for Revision</button>
          <button type="button" id="sylInspectApproveBtn" class="btn btn-success btn-sm" style="font-weight:800;" disabled>✅ Confirm Approve &amp; Lock Syllabus</button>
        </div>
      </div>
    `;

    _modalState.useCustomSigPad = !hasSavedSig;
    _initInspectionSigPad();

    const confirmChk = document.getElementById("sylInspectConfirmChk");
    const bypassChk = document.getElementById("sylInspectBypassChk");
    const approveBtn = document.getElementById("sylInspectApproveBtn");
    const returnBtn = document.getElementById("sylInspectReturnBtn");
    const togglePadBtn = document.getElementById("sylInspectTogglePadBtn");
    const clearPadBtn = document.getElementById("sylInspectClearPadBtn");

    function updateApproveBtnState() {
      if (!approveBtn) return;
      const confirmed = Boolean(confirmChk && confirmChk.checked);
      const bypassReady = !hasChanges || Boolean(bypassChk && bypassChk.checked);
      approveBtn.disabled = _modalState.isSubmitting || ackBlocked || !confirmed || !bypassReady;
      if (ackBlocked) {
        approveBtn.title = "Blocked until student acknowledgment reaches 80%.";
      } else if (!confirmed) {
        approveBtn.title = "Check 'I have inspected and reviewed this syllabus' to enable approval.";
      } else if (!bypassReady) {
        approveBtn.title = "Detected changes must be bypassed or returned for revision before approving.";
      } else {
        approveBtn.title = "Confirm Approve & Lock Syllabus";
      }
    }

    if (confirmChk) confirmChk.onchange = updateApproveBtnState;
    if (bypassChk) bypassChk.onchange = updateApproveBtnState;
    updateApproveBtnState();

    if (togglePadBtn) {
      togglePadBtn.onclick = function () {
        _modalState.useCustomSigPad = !_modalState.useCustomSigPad;
        const savedWrap = document.getElementById("sylInspectSavedSigWrap");
        const padWrap = document.getElementById("sylInspectDrawPadWrap");
        if (savedWrap) savedWrap.style.display = _modalState.useCustomSigPad ? "none" : "block";
        if (padWrap) padWrap.style.display = _modalState.useCustomSigPad ? "block" : "none";
        togglePadBtn.textContent = _modalState.useCustomSigPad ? "Use Saved Signature" : "Draw New Signature";
      };
    }

    if (clearPadBtn) {
      clearPadBtn.onclick = _clearInspectionSigPad;
    }

    if (returnBtn) {
      returnBtn.onclick = function () {
        _submitInspectionDecision("return");
      };
    }

    if (approveBtn) {
      approveBtn.onclick = function () {
        _submitInspectionDecision("approve");
      };
    }
  }

  function _initInspectionSigPad() {
    const canvas = document.getElementById("sylInspectSigCanvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    _modalState.sigCanvas = canvas;
    _modalState.sigCtx = ctx;
    _modalState.sigDrawing = false;
    _modalState.sigHasDrawn = false;
    ctx.strokeStyle = "#0f172a";
    ctx.lineWidth = 2.2;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    function getPos(e) {
      const rect = canvas.getBoundingClientRect();
      const clientX = e.touches ? e.touches[0].clientX : e.clientX;
      const clientY = e.touches ? e.touches[0].clientY : e.clientY;
      return {
        x: ((clientX - rect.left) / rect.width) * canvas.width,
        y: ((clientY - rect.top) / rect.height) * canvas.height,
      };
    }

    function start(e) {
      e.preventDefault();
      _modalState.sigDrawing = true;
      const pos = getPos(e);
      ctx.beginPath();
      ctx.moveTo(pos.x, pos.y);
    }
    function move(e) {
      if (!_modalState.sigDrawing) return;
      e.preventDefault();
      const pos = getPos(e);
      ctx.lineTo(pos.x, pos.y);
      ctx.stroke();
      _modalState.sigHasDrawn = true;
    }
    function end() {
      _modalState.sigDrawing = false;
    }

    canvas.onmousedown = start;
    canvas.onmousemove = move;
    canvas.onmouseup = end;
    canvas.onmouseleave = end;
    canvas.ontouchstart = start;
    canvas.ontouchmove = move;
    canvas.ontouchend = end;
  }

  function _clearInspectionSigPad() {
    if (_modalState.sigCtx && _modalState.sigCanvas) {
      _modalState.sigCtx.clearRect(0, 0, _modalState.sigCanvas.width, _modalState.sigCanvas.height);
    }
    _modalState.sigHasDrawn = false;
  }

  async function _loadAndRenderInspection(courseId) {
    const bodyEl = document.getElementById("sylInspectBody");
    const footerEl = document.getElementById("sylInspectFooter");
    const subEl = document.getElementById("sylInspectModalSubtitle");
    const pdfLink = document.getElementById("sylInspectPdfLink");

    if (bodyEl) {
      bodyEl.innerHTML = `<div style="padding:36px; text-align:center; font-weight:700;">⏳ Loading full syllabus inspection snapshot...</div>`;
    }
    if (footerEl) footerEl.innerHTML = "";

    try {
      const res = await fetch(`/api/courses/${encodeURIComponent(courseId)}/workflow/inspection`);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (bodyEl) {
          bodyEl.innerHTML = `<div class="srg-conflict-banner">Failed to load syllabus inspection: ${_esc(data.error || "HTTP " + res.status)}</div>`;
        }
        if (footerEl) {
          footerEl.innerHTML = `<div style="display:flex; justify-content:flex-end;"><button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeSyllabusInspectionModal()">Close</button></div>`;
        }
        return;
      }

      _modalState.payload = data;
      _modalState.inspectedAt = _nowPstIso();
      if (subEl) {
        const cc = data.course_code || (data.metadata && data.metadata.course_code) || "";
        const ct = data.course_title || (data.metadata && data.metadata.course_title) || "";
        const sec = data.section || (data.metadata && data.metadata.section) || "";
        const stage = (data.workflow && data.workflow.status_label) || "Dean Approval";
        subEl.textContent = `${cc}${sec ? " (" + sec + ")" : ""} — ${ct} • Stage: ${stage}`;
      }
      if (pdfLink) {
        pdfLink.href = `/api/courses/${encodeURIComponent(courseId)}/export-pdf`;
        pdfLink.style.display = "inline-flex";
      }

      if (bodyEl) bodyEl.innerHTML = _renderInspectionBody(data);
      _renderInspectionFooter(data);
    } catch (err) {
      console.error("Failed to fetch syllabus inspection:", err);
      if (bodyEl) {
        bodyEl.innerHTML = `<div class="srg-conflict-banner">Network error loading syllabus inspection: ${_esc(err.message)}</div>`;
      }
    }
  }

  async function _bypassInsideInspectionModal(courseId) {
    const remEl = document.getElementById("sylInspectBypassRemarks");
    const remOverride = remEl && remEl.value.trim() ? remEl.value.trim() : undefined;
    const res = await bypassChangesFromUI(courseId, remOverride, async () => {
      _modalState.conflictBannerMsg = "";
      await _loadAndRenderInspection(courseId);
    });
    return res;
  }

  async function _submitInspectionDecision(decision) {
    const cid = _modalState.courseId;
    const data = _modalState.payload || {};
    const wf = data.workflow || {};
    const changeInfo = data.change_info || {};
    const hasChanges = Boolean(changeInfo.change_detected || wf.change_detected);
    const currentHash = changeInfo.current_hash || wf.current_hash || wf.content_hash || "";

    const remarksEl = document.getElementById("sylInspectRemarks");
    const remarks = remarksEl ? remarksEl.value.trim() : "";

    if (decision === "return" && !remarks) {
      _toast("Please enter remarks explaining why the syllabus is being returned for revision.", "warning");
      if (remarksEl) remarksEl.focus();
      return;
    }

    const confirmChk = document.getElementById("sylInspectConfirmChk");
    const bypassChk = document.getElementById("sylInspectBypassChk");
    const bypassRemEl = document.getElementById("sylInspectBypassRemarks");

    if (decision === "approve") {
      if (!confirmChk || !confirmChk.checked) {
        _toast("Please check 'I have inspected and reviewed this syllabus' before approving.", "warning");
        return;
      }
      if (hasChanges && (!bypassChk || !bypassChk.checked)) {
        _toast("Changes were detected since submission. Bypass changes or return for revision.", "warning");
        return;
      }
    }

    const user = _getCurrentUser();
    let sigDataUrl = "";
    if (_modalState.useCustomSigPad) {
      if (decision === "approve" && !_modalState.sigHasDrawn && !(user && user.has_signature)) {
        _toast("Please draw your e-signature before confirming approval.", "warning");
        return;
      }
      if (_modalState.sigHasDrawn && _modalState.sigCanvas) {
        sigDataUrl = _modalState.sigCanvas.toDataURL("image/png");
      }
    } else if (user && user.signature_data) {
      sigDataUrl = user.signature_data;
    }

    const approveBtn = document.getElementById("sylInspectApproveBtn");
    const returnBtn = document.getElementById("sylInspectReturnBtn");
    _modalState.isSubmitting = true;
    if (approveBtn) {
      approveBtn.disabled = true;
      if (decision === "approve") approveBtn.textContent = "Approving & Locking...";
    }
    if (returnBtn) {
      returnBtn.disabled = true;
      if (decision === "return") returnBtn.textContent = "Returning...";
    }

    try {
      const bodyPayload = {
        decision: decision,
        remarks: remarks,
        expected_hash: currentHash,
        inspection_confirmed: decision === "approve",
        inspected_at: _modalState.inspectedAt || _nowPstIso(),
        bypass_changes: Boolean(decision === "approve" && hasChanges && bypassChk && bypassChk.checked),
        bypass_remarks: bypassRemEl ? bypassRemEl.value.trim() : "",
        signature_data: sigDataUrl,
      };

      const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/workflow/sign`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(bodyPayload),
      });
      const respJson = await res.json().catch(() => ({}));

      if (res.status === 409) {
        _modalState.isSubmitting = false;
        _modalState.conflictBannerMsg =
          respJson.error ||
          "The syllabus was modified during inspection. Review the updated diff below and choose 'Bypass Changes & Proceed' or 'Return for Revision'.";
        await _loadAndRenderInspection(cid);
        _toast("Conflict (409): Syllabus changed during inspection. Live diff refreshed.", "warning");
        return;
      }

      if (!res.ok) {
        _modalState.isSubmitting = false;
        if (approveBtn) {
          approveBtn.textContent = "✅ Confirm Approve & Lock Syllabus";
          approveBtn.disabled = !(confirmChk && confirmChk.checked) || (hasChanges && !(bypassChk && bypassChk.checked));
        }
        if (returnBtn) {
          returnBtn.textContent = "↩️ Return for Revision";
          returnBtn.disabled = false;
        }
        _toast(respJson.error || "Action failed.", "error");
        return;
      }

      // 200 OK
      closeSyllabusInspectionModal();
      _refreshAllViewsAfterWorkflowChange(cid, respJson.workflow || null, { syncPayloadHash: true });
      _toast(respJson.message || (decision === "return" ? "Syllabus returned for revision." : "Syllabus approved and locked!"), "success");

      if (_modalState.opts && typeof _modalState.opts.onSuccess === "function") {
        _modalState.opts.onSuccess(respJson);
      }
    } catch (err) {
      console.error("Inspection decision error:", err);
      _modalState.isSubmitting = false;
      if (approveBtn) {
        approveBtn.textContent = "✅ Confirm Approve & Lock Syllabus";
        approveBtn.disabled = !(confirmChk && confirmChk.checked) || (hasChanges && !(bypassChk && bypassChk.checked));
      }
      if (returnBtn) {
        returnBtn.textContent = "↩️ Return for Revision";
        returnBtn.disabled = false;
      }
      _toast("Network error submitting decision: " + err.message, "error");
    }
  }

  /**
   * Opens the wide/full-screen mandatory syllabus inspection modal before Dean approval & lock.
   */
  async function openSyllabusInspectionModal(courseId, opts) {
    const cid = courseId || _getActiveCourseId();
    if (!cid) {
      _toast("No active course selected.", "warning");
      return;
    }
    _ensureEscapeListener();
    const modal = _ensureInspectionModalDom();
    _modalState.courseId = cid;
    _modalState.opts = opts || {};
    _modalState.payload = null;
    _modalState.isSubmitting = false;
    _modalState.conflictBannerMsg = "";
    modal.style.display = "flex";
    await _loadAndRenderInspection(cid);
  }

  /* =========================================================================
     Two-Step FM-USeP-MID-07 Student Acknowledgment Bypass Modals
     (Admin Request -> Assigned Program Head Authorization -> Dean Inspection)
     ========================================================================= */

  function _ensureAckBypassRequestModalDom() {
    ensureStyles();
    _ensureEscapeListener();
    let modal = document.getElementById(ACK_BYPASS_REQ_MODAL_ID);
    if (modal) return modal;

    modal = document.createElement("div");
    modal.id = ACK_BYPASS_REQ_MODAL_ID;
    modal.className = "srg-ack-modal-overlay";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "ackBypassReqTitle");
    modal.onclick = function (e) {
      if (e.target === modal) closeAckBypassRequestModal();
    };
    modal.innerHTML = `
      <div class="srg-ack-modal-box">
        <div class="srg-ack-modal-header">
          <div>
            <h3 id="ackBypassReqTitle">Request FM-USeP-MID-07 Bypass</h3>
            <div id="ackBypassReqSubtitle" class="srg-ack-modal-sub">Two-Step Authorization: Admin Request &rarr; Program Head &rarr; Dean</div>
          </div>
          <button type="button" class="srg-modal-close" aria-label="Close" onclick="window.SyllabusReviewGuard.closeAckBypassRequestModal()">&times;</button>
        </div>
        <div id="ackBypassReqBody" class="srg-ack-modal-body"></div>
        <div id="ackBypassReqFooter" class="srg-ack-modal-footer"></div>
      </div>
    `;
    document.body.appendChild(modal);
    return modal;
  }

  function closeAckBypassRequestModal() {
    const modal = document.getElementById(ACK_BYPASS_REQ_MODAL_ID);
    if (modal) modal.style.display = "none";
    _ackBypassReqState.isSubmitting = false;
  }

  async function _loadAckBypassStatus(courseId) {
    const res = await fetch(`/api/courses/${encodeURIComponent(courseId)}/workflow/ack-bypass/status?_t=${Date.now()}`, {
      credentials: "same-origin",
      cache: "no-store",
      headers: { "Cache-Control": "no-cache" },
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `Failed to load bypass status (HTTP ${res.status})`);
    }
    return data;
  }

  function _renderAckBypassReqModalContent(data) {
    const bodyEl = document.getElementById("ackBypassReqBody");
    const footEl = document.getElementById("ackBypassReqFooter");
    if (!bodyEl || !footEl) return;

    const cid = _ackBypassReqState.courseId;
    const safeCid = _esc(cid).replace(/'/g, "\\'");
    const ab = data.ack_bypass || null;
    const stats = data.student_ack_stats || {};
    const counts = _normalizeAckCounts(null, stats);
    const categories = Array.isArray(data.bypass_reason_categories) && data.bypass_reason_categories.length
      ? data.bypass_reason_categories
      : ACK_BYPASS_REASON_CATEGORIES;
    const isPending = Boolean(ab && ab.bypass_status === "pending_program_head");
    const isAuthorized = Boolean(ab && ab.bypass_status === "authorized_by_program_head");
    const canReq = data.can_request_ack_bypass !== false && !isPending && !isAuthorized && !stats.meets_threshold;

    const snapshotHtml = `
      <div class="srg-ack-snapshot">
        <div>
          <strong>Live FM-USeP-MID-07 Snapshot:</strong>
          ${counts.acked} of ${counts.total} enrolled students acknowledged (<strong>${counts.pct}%</strong>)
        </div>
        <div>
          <strong>${counts.pending}</strong> pending unsigned &bull; Standard: <strong>&ge; 80% (${counts.minReq} req.)</strong>
        </div>
      </div>
    `;

    if (isPending) {
      bodyEl.innerHTML = `
        ${snapshotHtml}
        <div class="srg-ack-card">
          <h4 class="srg-ack-card-title">Pending Bypass Request Already Active</h4>
          <div style="margin-bottom:4px;">
            <span class="srg-status-pill srg-status-pill--pending">Pending Program Head Authorization</span>
          </div>
          <div><strong>Category:</strong> ${_esc(ab.reason_category || "—")}</div>
          <div style="margin-top:3px;"><strong>Stated Reason:</strong> ${_esc(ab.bypass_reason || "—")}</div>
          ${ab.memo_ref ? `<div style="margin-top:3px;"><strong>Memo / Ref No.:</strong> ${_esc(ab.memo_ref)}</div>` : ""}
          <div style="margin-top:4px; font-size:0.74rem; opacity:0.85;">
            Requested by <strong>${_esc(ab.requested_by_name || ab.requested_by || "Admin")}</strong> at ${_esc(ab.requested_at_pst || _formatPst(ab.requested_at))}
          </div>
        </div>
      `;
      footEl.innerHTML = `
        <button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeAckBypassRequestModal()">Close</button>
        <button type="button" class="btn btn-sm srg-btn-bypass-withdraw" onclick="window.SyllabusReviewGuard.withdrawAckBypass('${safeCid}').then(function(r){ if(r) window.SyllabusReviewGuard.closeAckBypassRequestModal(); })">
          ↩️ Withdraw Pending Bypass
        </button>
      `;
      return;
    }

    if (isAuthorized) {
      bodyEl.innerHTML = `${snapshotHtml}${renderAckBypassSummaryCardHtml({ ack_bypass: ab, approved_under_ack_bypass: data.approved_under_ack_bypass, ack_rate_at_bypass: data.ack_rate_at_bypass, student_ack_stats: stats }, data)}`;
      footEl.innerHTML = `
        <span style="font-size:0.74rem; opacity:0.85;">Bypass already authorized and endorsed to Dean.</span>
        <button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeAckBypassRequestModal()">Close</button>
      `;
      return;
    }

    if (!canReq) {
      const why = stats.meets_threshold
        ? "The 80% student acknowledgment threshold has already been met. No bypass is needed."
        : "You do not currently have permission to submit a bypass request for this course at its current workflow stage.";
      bodyEl.innerHTML = `${snapshotHtml}<div class="srg-ack-error-inline">${_esc(why)}</div>`;
      footEl.innerHTML = `
        <span></span>
        <button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeAckBypassRequestModal()">Close</button>
      `;
      return;
    }

    const catOptionsHtml = categories
      .map((cat) => `<option value="${_esc(cat)}">${_esc(cat)}</option>`)
      .join("");

    bodyEl.innerHTML = `
      ${snapshotHtml}
      <div class="srg-ack-card" style="font-size:0.76rem;">
        Submitting this request does <strong>not</strong> fabricate student signatures and does <strong>not</strong> bypass directly to the Dean.
        The assigned Program Head must review unsigned students and authorize the bypass before Dean inspection.
      </div>
      <div id="ackBypassReqError" class="srg-ack-error-inline" style="display:none;"></div>
      <div class="srg-ack-form-group">
        <label for="ackBypassReqCategory">Reason Category <span style="color:#dc2626;">*</span></label>
        <select id="ackBypassReqCategory">${catOptionsHtml}</select>
      </div>
      <div class="srg-ack-form-group">
        <label for="ackBypassReqReason">
          Written Justification <span style="color:#dc2626;">*</span>
          <span id="ackBypassReqCharCount" style="font-weight:500; font-size:0.72rem; opacity:0.8; float:right;">0 / ${ACK_BYPASS_MIN_REASON_LEN} min chars</span>
        </label>
        <textarea id="ackBypassReqReason" rows="4" placeholder="Explain clearly why the FM-USeP-MID-07 threshold is being escalated for Program Head authorization (minimum 15 characters)..."></textarea>
      </div>
      <div class="srg-ack-form-group">
        <label for="ackBypassReqMemo">Memo / Reference No. <span style="font-weight:500; opacity:0.75;">(optional)</span></label>
        <input type="text" id="ackBypassReqMemo" placeholder="e.g., MEMO-COE-2026-042" />
      </div>
      <label class="srg-confirm-box" for="ackBypassReqConfirmChk" style="font-size:0.78rem;">
        <input type="checkbox" id="ackBypassReqConfirmChk" style="width:16px; height:16px; flex-shrink:0; cursor:pointer;" />
        <span>I confirm submitting this FM-USeP-MID-07 bypass request with the stated reason to the assigned Program Head for authorization.</span>
      </label>
    `;

    footEl.innerHTML = `
      <button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeAckBypassRequestModal()">Cancel</button>
      <button type="button" id="ackBypassReqSubmitBtn" class="btn btn-sm srg-btn-bypass-request">
        🛡️ Submit Request to Program Head
      </button>
    `;

    const reasonEl = document.getElementById("ackBypassReqReason");
    const countEl = document.getElementById("ackBypassReqCharCount");
    const errEl = document.getElementById("ackBypassReqError");
    const submitBtn = document.getElementById("ackBypassReqSubmitBtn");

    function showReqErr(msg) {
      if (!errEl) return;
      errEl.textContent = msg;
      errEl.style.display = msg ? "block" : "none";
    }

    if (reasonEl && countEl) {
      reasonEl.addEventListener("input", function () {
        const len = String(reasonEl.value || "").trim().length;
        countEl.textContent = `${len} / ${ACK_BYPASS_MIN_REASON_LEN} min chars`;
        if (errEl && errEl.style.display === "block" && _validateBypassReason(reasonEl.value).valid) {
          showReqErr("");
        }
      });
    }

    if (submitBtn) {
      submitBtn.onclick = async function () {
        if (_ackBypassReqState.isSubmitting) return;
        const catEl = document.getElementById("ackBypassReqCategory");
        const memoEl = document.getElementById("ackBypassReqMemo");
        const chkEl = document.getElementById("ackBypassReqConfirmChk");

        const reasonCategory = catEl ? catEl.value : categories[0];
        const bypassReason = reasonEl ? String(reasonEl.value || "").trim() : "";
        const memoRef = memoEl ? String(memoEl.value || "").trim() : "";
        const confirmed = Boolean(chkEl && chkEl.checked);

        const validation = _validateBypassReason(bypassReason);
        if (!validation.valid) {
          showReqErr(validation.error);
          if (reasonEl) reasonEl.focus();
          return;
        }
        if (!confirmed) {
          showReqErr("Please tick the confirmation checkbox before submitting the bypass request.");
          if (chkEl) chkEl.focus();
          return;
        }

        showReqErr("");
        _ackBypassReqState.isSubmitting = true;
        submitBtn.disabled = true;
        submitBtn.textContent = "Submitting Request...";

        try {
          const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/workflow/ack-bypass/request`, {
            method: "POST",
            credentials: "same-origin",
            cache: "no-store",
            headers: _buildJsonHeaders(),
            body: JSON.stringify({
              reason_category: reasonCategory,
              bypass_reason: bypassReason,
              memo_ref: memoRef,
              confirmed: true,
            }),
          });
          const resp = await res.json().catch(() => ({}));
          if (!res.ok) {
            _ackBypassReqState.isSubmitting = false;
            submitBtn.disabled = false;
            submitBtn.textContent = "Submit Request to Program Head";
            showReqErr(resp.error || `Failed to submit bypass request (HTTP ${res.status}).`);
            return;
          }

          closeAckBypassRequestModal();
          _refreshAllViewsAfterWorkflowChange(cid, resp.workflow || null);
          _toast(resp.message || "FM-USeP-MID-07 bypass request sent to Program Head for authorization.", "success");
        } catch (err) {
          _ackBypassReqState.isSubmitting = false;
          submitBtn.disabled = false;
          submitBtn.textContent = "Submit Request to Program Head";
          showReqErr("Network error submitting bypass request: " + err.message);
        }
      };
    }
  }

  async function openAckBypassRequestModal(courseId) {
    const cid = courseId || _getActiveCourseId();
    if (!cid) {
      _toast("No active course selected.", "warning");
      return;
    }
    const modal = _ensureAckBypassRequestModalDom();
    const bodyEl = document.getElementById("ackBypassReqBody");
    const footEl = document.getElementById("ackBypassReqFooter");
    _ackBypassReqState.courseId = cid;
    _ackBypassReqState.statusData = null;
    _ackBypassReqState.isSubmitting = false;
    modal.style.display = "flex";
    if (bodyEl) bodyEl.innerHTML = `<div style="padding:28px; text-align:center; font-weight:700;">⏳ Loading live FM-USeP-MID-07 status...</div>`;
    if (footEl) footEl.innerHTML = `<button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeAckBypassRequestModal()">Close</button>`;

    try {
      const data = await _loadAckBypassStatus(cid);
      _ackBypassReqState.statusData = data;
      _renderAckBypassReqModalContent(data);
    } catch (err) {
      if (bodyEl) bodyEl.innerHTML = `<div class="srg-ack-error-inline">${_esc(err.message)}</div>`;
    }
  }

  async function withdrawAckBypass(courseId, reasonOverride) {
    const cid = courseId || _getActiveCourseId();
    if (!cid) return null;

    let reason = reasonOverride;
    if (reason === undefined || reason === null) {
      const entered = global.prompt(
        "Withdraw the pending FM-USeP-MID-07 bypass request?\nOptional reason for withdrawal:",
        ""
      );
      if (entered === null) return null;
      reason = entered;
    }

    try {
      const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/workflow/ack-bypass/withdraw`, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: _buildJsonHeaders(),
        body: JSON.stringify({ reason: String(reason || "").trim() }),
      });
      const resp = await res.json().catch(() => ({}));
      if (!res.ok) {
        _toast(resp.error || `Failed to withdraw bypass request (HTTP ${res.status}).`, "error");
        return null;
      }
      _refreshAllViewsAfterWorkflowChange(cid, resp.workflow || null);
      _toast(resp.message || "Pending FM-USeP-MID-07 bypass request withdrawn.", "success");
      return resp;
    } catch (err) {
      _toast("Network error withdrawing bypass request: " + err.message, "error");
      return null;
    }
  }

  function _ensureAckBypassReviewModalDom() {
    ensureStyles();
    _ensureEscapeListener();
    let modal = document.getElementById(ACK_BYPASS_REV_MODAL_ID);
    if (modal) return modal;

    modal = document.createElement("div");
    modal.id = ACK_BYPASS_REV_MODAL_ID;
    modal.className = "srg-ack-modal-overlay";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "ackBypassRevTitle");
    modal.onclick = function (e) {
      if (e.target === modal) closeAckBypassReviewModal();
    };
    modal.innerHTML = `
      <div class="srg-ack-modal-box srg-ack-modal-box--wide">
        <div class="srg-ack-modal-header srg-ack-modal-header--review">
          <div>
            <h3 id="ackBypassRevTitle">Review FM-USeP-MID-07 Bypass Request</h3>
            <div id="ackBypassRevSubtitle" class="srg-ack-modal-sub">Program Head Authorization Step (Two-Party Verification)</div>
          </div>
          <button type="button" class="srg-modal-close" aria-label="Close" onclick="window.SyllabusReviewGuard.closeAckBypassReviewModal()">&times;</button>
        </div>
        <div id="ackBypassRevBody" class="srg-ack-modal-body"></div>
        <div id="ackBypassRevFooter" class="srg-ack-modal-footer"></div>
      </div>
    `;
    document.body.appendChild(modal);
    return modal;
  }

  function closeAckBypassReviewModal() {
    const modal = document.getElementById(ACK_BYPASS_REV_MODAL_ID);
    if (modal) modal.style.display = "none";
    _ackBypassRevState.isSubmitting = false;
  }

  function _renderAckBypassRevModalContent(data) {
    const bodyEl = document.getElementById("ackBypassRevBody");
    const footEl = document.getElementById("ackBypassRevFooter");
    if (!bodyEl || !footEl) return;

    const cid = _ackBypassRevState.courseId;
    const safeCid = _esc(cid).replace(/'/g, "\\'");
    const ab = data.ack_bypass || {};
    const stats = data.student_ack_stats || {};
    const counts = _normalizeAckCounts(null, stats);
    const unsigned = Array.isArray(data.unsigned_students) ? data.unsigned_students : [];
    const isPending = ab.bypass_status === "pending_program_head";
    const canReview = Boolean(data.can_review_ack_bypass) && isPending;

    const unsignedTableHtml = unsigned.length
      ? `
        <div class="srg-ack-unsigned-list">
          <table class="srg-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Student ID</th>
                <th>Student Name</th>
                <th>Program / Year</th>
                <th>Email</th>
              </tr>
            </thead>
            <tbody>
              ${unsigned.map((stu, idx) => `
                <tr>
                  <td>${idx + 1}</td>
                  <td style="font-weight:700;">${_esc(stu.student_id || "—")}</td>
                  <td>${_esc(stu.name || "—")}</td>
                  <td>${_esc(stu.program_year || "—")}</td>
                  <td>${_esc(stu.email || "—")}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      `
      : `<div style="font-size:0.78rem; font-style:italic; opacity:0.85;">No unsigned students found in current roster.</div>`;

    const requestDetailsHtml = ab.bypass_id || ab.bypass_reason
      ? `
        <div class="srg-ack-card">
          <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:6px; margin-bottom:6px;">
            <h4 class="srg-ack-card-title" style="margin:0;">Admin Bypass Request Details</h4>
            <button type="button" class="btn btn-outline-primary btn-sm" style="font-weight:700;" onclick="window.SyllabusReviewGuard.openSyllabusInspectionModal('${safeCid}')">
              🔍 Inspect Syllabus
            </button>
          </div>
          <div class="srg-ack-bypass-grid">
            <div class="srg-kv">
              <div class="srg-kv-label">Requested By</div>
              <div class="srg-kv-val">${_esc(ab.requested_by_name || ab.requested_by || "—")}${ab.requested_by_role ? ` (${_esc(String(ab.requested_by_role).toUpperCase())})` : ""}</div>
            </div>
            <div class="srg-kv">
              <div class="srg-kv-label">Request Timestamp (PST)</div>
              <div class="srg-kv-val">${_esc(ab.requested_at_pst || (ab.requested_at ? _formatPst(ab.requested_at) : "—"))}</div>
            </div>
            <div class="srg-kv">
              <div class="srg-kv-label">Reason Category</div>
              <div class="srg-kv-val">${_esc(ab.reason_category || "—")}</div>
            </div>
            <div class="srg-kv">
              <div class="srg-kv-label">Memo / Reference No.</div>
              <div class="srg-kv-val">${_esc(ab.memo_ref || "None provided")}</div>
            </div>
          </div>
          <div class="srg-kv" style="margin-top:8px;">
            <div class="srg-kv-label">Stated Bypass Justification</div>
            <div class="srg-kv-val">${_esc(ab.bypass_reason || "—")}</div>
          </div>
        </div>
      `
      : `<div class="srg-ack-error-inline">No active bypass request was found for this course.</div>`;

    const decisionHtml = canReview
      ? `
        <div id="ackBypassRevError" class="srg-ack-error-inline" style="display:none;"></div>
        <div class="srg-ack-decision-grid">
          <div class="srg-ack-decision-pane srg-ack-decision-pane--auth">
            <h4 class="srg-ack-card-title" style="color:#3730a3; margin:0;">Authorize Bypass &amp; Endorse to Dean</h4>
            <div class="srg-ack-form-group">
              <label for="ackBypassAuthRemarks">Authorization Remarks <span style="font-weight:500; opacity:0.75;">(optional)</span></label>
              <textarea id="ackBypassAuthRemarks" rows="3" placeholder="Optional authorization note for the Dean and audit trail..."></textarea>
            </div>
            <label class="srg-confirm-box" for="ackBypassAuthConfirmChk" style="font-size:0.75rem;">
              <input type="checkbox" id="ackBypassAuthConfirmChk" style="width:15px; height:15px; flex-shrink:0; cursor:pointer;" />
              <span>I authorize bypassing the FM-USeP-MID-07 threshold for the stated reason and endorse this syllabus to the Dean for inspection and final approval.</span>
            </label>
            <button type="button" id="ackBypassAuthBtn" class="btn btn-sm srg-btn-bypass-review">
              Authorize Bypass &amp; Endorse to Dean
            </button>
          </div>

          <div class="srg-ack-decision-pane srg-ack-decision-pane--reject">
            <h4 class="srg-ack-card-title" style="color:#9f1239; margin:0;">Reject Bypass Request</h4>
            <div class="srg-ack-form-group">
              <label for="ackBypassRejectRemarks">Rejection Reason <span style="color:#dc2626;">*</span></label>
              <textarea id="ackBypassRejectRemarks" rows="3" placeholder="Required: Explain why this bypass request is rejected. Syllabus stays at FM-USeP-MID-07..."></textarea>
            </div>
            <div style="font-size:0.72rem; opacity:0.85;">
              Rejecting keeps the syllabus at <strong>FM-USeP-MID-07</strong> so remaining students can sign.
            </div>
            <button type="button" id="ackBypassRejectBtn" class="btn btn-sm srg-btn-bypass-withdraw" style="margin-top:auto;">
              Reject Bypass Request
            </button>
          </div>
        </div>
      `
      : `
        <div class="srg-ack-card" style="font-size:0.78rem;">
          <strong>Read-Only View:</strong>
          ${!isPending
            ? `This bypass request is currently <strong>${_esc(ab.status_label || ab.bypass_status || "not pending")}</strong>.`
            : "Only the assigned Program Head (who did not submit the bypass request) can authorize or reject this request."}
        </div>
      `;

    bodyEl.innerHTML = `
      <div class="srg-ack-snapshot">
        <div>
          <strong>Live FM-USeP-MID-07 Snapshot:</strong>
          ${counts.acked} / ${counts.total} (<strong>${counts.pct}%</strong>) acknowledged
        </div>
        <div>
          <strong>${counts.pending}</strong> unsigned student(s) &bull; Standard: <strong>&ge; 80% (${counts.minReq} req.)</strong>
        </div>
      </div>
      ${requestDetailsHtml}
      <div class="srg-ack-card">
        <h4 class="srg-ack-card-title">Unsigned / Pending Students (${unsigned.length})</h4>
        ${unsignedTableHtml}
      </div>
      ${decisionHtml}
    `;

    footEl.innerHTML = `
      <span style="font-size:0.73rem; opacity:0.8;">Two-party verification required &bull; Decision logged to audit trail in PST</span>
      <button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeAckBypassReviewModal()">Close</button>
    `;

    if (!canReview) return;

    const errEl = document.getElementById("ackBypassRevError");
    const authBtn = document.getElementById("ackBypassAuthBtn");
    const rejectBtn = document.getElementById("ackBypassRejectBtn");

    function showRevErr(msg) {
      if (!errEl) return;
      errEl.textContent = msg;
      errEl.style.display = msg ? "block" : "none";
    }

    async function submitDecision(decision) {
      if (_ackBypassRevState.isSubmitting) return;
      let remarks = "";
      let confirmed = false;

      if (decision === "authorize") {
        const chk = document.getElementById("ackBypassAuthConfirmChk");
        const rem = document.getElementById("ackBypassAuthRemarks");
        remarks = rem ? String(rem.value || "").trim() : "";
        confirmed = Boolean(chk && chk.checked);
        if (!confirmed) {
          showRevErr("Please check the authorization confirmation box before endorsing to the Dean.");
          if (chk) chk.focus();
          return;
        }
      } else {
        const rem = document.getElementById("ackBypassRejectRemarks");
        remarks = rem ? String(rem.value || "").trim() : "";
        if (!remarks) {
          showRevErr("Please provide a rejection reason explaining why the bypass request is denied.");
          if (rem) rem.focus();
          return;
        }
      }

      showRevErr("");
      _ackBypassRevState.isSubmitting = true;
      if (authBtn) authBtn.disabled = true;
      if (rejectBtn) rejectBtn.disabled = true;
      if (decision === "authorize" && authBtn) authBtn.textContent = "Authorizing...";
      if (decision === "reject" && rejectBtn) rejectBtn.textContent = "Rejecting...";

      try {
        const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/workflow/ack-bypass/decision`, {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: _buildJsonHeaders(),
          body: JSON.stringify({
            decision: decision,
            remarks: remarks,
            confirmed: confirmed,
          }),
        });
        const resp = await res.json().catch(() => ({}));
        if (!res.ok) {
          _ackBypassRevState.isSubmitting = false;
          if (authBtn) {
            authBtn.disabled = false;
            authBtn.textContent = "Authorize Bypass & Endorse to Dean";
          }
          if (rejectBtn) {
            rejectBtn.disabled = false;
            rejectBtn.textContent = "Reject Bypass Request";
          }
          showRevErr(resp.error || `Failed to submit decision (HTTP ${res.status}).`);
          return;
        }

        closeAckBypassReviewModal();
        _refreshAllViewsAfterWorkflowChange(cid, resp.workflow || null);
        _toast(
          resp.message ||
            (decision === "authorize"
              ? "Bypass authorized and syllabus endorsed to the Dean for inspection."
              : "Bypass request rejected. Syllabus remains at FM-USeP-MID-07."),
          "success"
        );
      } catch (err) {
        _ackBypassRevState.isSubmitting = false;
        if (authBtn) {
          authBtn.disabled = false;
          authBtn.textContent = "Authorize Bypass & Endorse to Dean";
        }
        if (rejectBtn) {
          rejectBtn.disabled = false;
          rejectBtn.textContent = "Reject Bypass Request";
        }
        showRevErr("Network error submitting decision: " + err.message);
      }
    }

    if (authBtn) authBtn.onclick = function () { submitDecision("authorize"); };
    if (rejectBtn) rejectBtn.onclick = function () { submitDecision("reject"); };
  }

  async function openAckBypassReviewModal(courseId) {
    const cid = courseId || _getActiveCourseId();
    if (!cid) {
      _toast("No active course selected.", "warning");
      return;
    }
    const modal = _ensureAckBypassReviewModalDom();
    const bodyEl = document.getElementById("ackBypassRevBody");
    const footEl = document.getElementById("ackBypassRevFooter");
    _ackBypassRevState.courseId = cid;
    _ackBypassRevState.statusData = null;
    _ackBypassRevState.isSubmitting = false;
    modal.style.display = "flex";
    if (bodyEl) bodyEl.innerHTML = `<div style="padding:28px; text-align:center; font-weight:700;">⏳ Loading bypass request and unsigned student list...</div>`;
    if (footEl) footEl.innerHTML = `<button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeAckBypassReviewModal()">Close</button>`;

    try {
      const data = await _loadAckBypassStatus(cid);
      _ackBypassRevState.statusData = data;
      _renderAckBypassRevModalContent(data);
    } catch (err) {
      if (bodyEl) bodyEl.innerHTML = `<div class="srg-ack-error-inline">${_esc(err.message)}</div>`;
    }
  }

  function _ensureAckBypassDetailsModalDom() {
    ensureStyles();
    _ensureEscapeListener();
    let modal = document.getElementById(ACK_BYPASS_DETAILS_MODAL_ID);
    if (modal) return modal;

    modal = document.createElement("div");
    modal.id = ACK_BYPASS_DETAILS_MODAL_ID;
    modal.className = "srg-ack-modal-overlay";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "ackBypassDetailsTitle");
    modal.onclick = function (e) {
      if (e.target === modal) closeAckBypassDetailsModal();
    };
    modal.innerHTML = `
      <div class="srg-ack-modal-box srg-ack-modal-box--wide">
        <div class="srg-ack-modal-header srg-ack-modal-header--review">
          <div>
            <h3 id="ackBypassDetailsTitle">FM-USeP-MID-07 Bypass Status &amp; Audit Details</h3>
            <div id="ackBypassDetailsSubtitle" class="srg-ack-modal-sub">Two-Step Authorization Record &amp; Trail</div>
          </div>
          <button type="button" class="srg-modal-close" aria-label="Close" onclick="window.SyllabusReviewGuard.closeAckBypassDetailsModal()">&times;</button>
        </div>
        <div id="ackBypassDetailsBody" class="srg-ack-modal-body"></div>
        <div id="ackBypassDetailsFooter" class="srg-ack-modal-footer"></div>
      </div>
    `;
    document.body.appendChild(modal);
    return modal;
  }

  function closeAckBypassDetailsModal() {
    const modal = document.getElementById(ACK_BYPASS_DETAILS_MODAL_ID);
    if (modal) modal.style.display = "none";
  }

  function _renderAckBypassDetailsModalContent(data) {
    const bodyEl = document.getElementById("ackBypassDetailsBody");
    const footEl = document.getElementById("ackBypassDetailsFooter");
    const subEl = document.getElementById("ackBypassDetailsSubtitle");
    if (!bodyEl || !footEl) return;

    const cid = _ackBypassDetailsState.courseId;
    const safeCid = _esc(cid).replace(/'/g, "\\'");
    const ab = (data && (data.ack_bypass || data.bypass_request)) || null;
    const rateSnap = (data && data.ack_rate_at_bypass) || null;
    const stats = (data && data.student_ack_stats) || {};
    const counts = _normalizeAckCounts(null, stats);
    const unsigned = Array.isArray(data && data.unsigned_students) ? data.unsigned_students : [];
    const bypassLog = Array.isArray(data && (data.change_bypass_log || data.bypass_log))
      ? (data.change_bypass_log || data.bypass_log)
      : [];
    const user = _getCurrentUser();
    const isAdmin = isAdminUser(user);
    const bypassStatus = String((data && data.bypass_status) || (ab && ab.bypass_status) || (data && data.approved_under_ack_bypass ? "authorized_by_program_head" : "none")).toLowerCase();
    const isPending = bypassStatus === "pending_program_head";
    const isAuthorized = bypassStatus === "authorized_by_program_head" || Boolean(data && data.approved_under_ack_bypass);
    const canWithdraw = Boolean(
      (data && data.can_withdraw_bypass === true) ||
      (isAdmin && isPending)
    );
    const canReview = Boolean(
      isPending && ((data && data.can_review_bypass === true) || (data && data.can_review_ack_bypass === true))
    );
    const canRequest = Boolean(
      (data && data.can_request_bypass === true) || (data && data.can_request_ack_bypass === true)
    );
    const blockReason = String((data && data.bypass_block_reason) || "").trim();
    const statusMeta = _bypassStatusMeta(bypassStatus === "none" ? "No Active Request" : bypassStatus);

    if (subEl) {
      subEl.textContent = `Course ID: ${cid} • Status: ${bypassStatus === "none" ? "No Active Bypass" : statusMeta.label}`;
    }

    const snapshotHtml = `
      <div class="srg-ack-snapshot">
        <div>
          <strong>Live FM-USeP-MID-07 Snapshot:</strong>
          ${counts.acked} / ${counts.total} enrolled students acknowledged (<strong>${counts.pct}%</strong>)
        </div>
        <div>
          <strong>${counts.pending}</strong> unsigned &bull; Standard: <strong>&ge; 80% (${counts.minReq} req.)</strong>
        </div>
      </div>
    `;

    let coreHtml = "";
    if (isAuthorized) {
      coreHtml = renderAckBypassSummaryCardHtml(
        {
          ack_bypass: ab,
          approved_under_ack_bypass: Boolean(data && data.approved_under_ack_bypass),
          ack_rate_at_bypass: rateSnap,
          student_ack_stats: stats,
        },
        data
      );
    } else if (ab && (ab.bypass_id || ab.bypass_reason || bypassStatus !== "none")) {
      coreHtml = `
        <div class="srg-ack-card">
          <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:6px; margin-bottom:8px;">
            <h4 class="srg-ack-card-title" style="margin:0;">Bypass Request Details</h4>
            <span class="srg-status-pill ${statusMeta.pillCls}">${_esc(ab.status_label || statusMeta.label)}</span>
          </div>
          <div class="srg-ack-bypass-grid">
            <div class="srg-kv">
              <div class="srg-kv-label">Requested By</div>
              <div class="srg-kv-val">${_esc(ab.requested_by_name || ab.requested_by || "—")}${ab.requested_by_role ? ` (${_esc(String(ab.requested_by_role).toUpperCase())})` : ""}</div>
            </div>
            <div class="srg-kv">
              <div class="srg-kv-label">Request Timestamp (PST)</div>
              <div class="srg-kv-val">${_esc(ab.requested_at_pst || (ab.requested_at ? _formatPst(ab.requested_at) : "—"))}</div>
            </div>
            <div class="srg-kv">
              <div class="srg-kv-label">Reason Category</div>
              <div class="srg-kv-val">${_esc(ab.reason_category || "—")}</div>
            </div>
            <div class="srg-kv">
              <div class="srg-kv-label">Memo / Reference No.</div>
              <div class="srg-kv-val">${_esc(ab.memo_ref || "None provided")}</div>
            </div>
            ${ab.decided_by_name || ab.decided_by || ab.program_head_authorized_by_name ? `
              <div class="srg-kv">
                <div class="srg-kv-label">Reviewed / Decided By</div>
                <div class="srg-kv-val">${_esc(ab.program_head_authorized_by_name || ab.decided_by_name || ab.decided_by || "—")}${ab.program_head_program_code ? ` (${_esc(ab.program_head_program_code)})` : ""}</div>
              </div>
              <div class="srg-kv">
                <div class="srg-kv-label">Decision Timestamp (PST)</div>
                <div class="srg-kv-val">${_esc(ab.program_head_authorized_at_pst || ab.decided_at_pst || "—")}</div>
              </div>
            ` : ""}
          </div>
          <div class="srg-kv" style="margin-top:8px;">
            <div class="srg-kv-label">Stated Bypass Justification</div>
            <div class="srg-kv-val">${_esc(ab.bypass_reason || "—")}</div>
          </div>
          ${ab.decision_remarks ? `
            <div class="srg-kv" style="margin-top:8px;">
              <div class="srg-kv-label">Decision / Withdrawal Remarks</div>
              <div class="srg-kv-val">"${_esc(ab.decision_remarks)}"</div>
            </div>
          ` : ""}
        </div>
      `;
    } else {
      coreHtml = `
        <div class="srg-ack-card" style="font-size:0.8rem;">
          <strong>No active bypass request recorded for this cycle.</strong>
          ${blockReason ? `<div style="margin-top:6px;"><span class="srg-bypass-ineligible-pill" title="${_esc(blockReason)}">ℹ️ ${_esc(blockReason)}</span></div>` : ""}
        </div>
      `;
    }

    const unsignedHtml = unsigned.length
      ? `
        <div class="srg-ack-card">
          <h4 class="srg-ack-card-title">Unsigned / Pending Students (${unsigned.length})</h4>
          <div class="srg-ack-unsigned-list">
            <table class="srg-table">
              <thead>
                <tr><th>#</th><th>Student ID</th><th>Student Name</th><th>Program / Year</th><th>Email</th></tr>
              </thead>
              <tbody>
                ${unsigned.map((stu, idx) => `
                  <tr>
                    <td>${idx + 1}</td>
                    <td style="font-weight:700;">${_esc(stu.student_id || "—")}</td>
                    <td>${_esc(stu.name || "—")}</td>
                    <td>${_esc(stu.program_year || "—")}</td>
                    <td>${_esc(stu.email || "—")}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      `
      : "";

    const auditHtml = bypassLog.length ? _renderBypassAuditLogHtml(bypassLog) : "";

    bodyEl.innerHTML = `${snapshotHtml}${coreHtml}${unsignedHtml}${auditHtml}`;

    const footBtns = [];
    if (canReview) {
      footBtns.push(`<button type="button" class="btn btn-sm srg-btn-bypass-review" onclick="window.SyllabusReviewGuard.closeAckBypassDetailsModal(); window.SyllabusReviewGuard.openAckBypassReviewModal('${safeCid}');">📋 Review Bypass Request</button>`);
    }
    if (canWithdraw) {
      footBtns.push(`<button type="button" class="btn btn-sm srg-btn-bypass-withdraw" onclick="window.SyllabusReviewGuard.withdrawAckBypass('${safeCid}').then(function(r){ if(r) window.SyllabusReviewGuard.closeAckBypassDetailsModal(); })">↩️ Withdraw Pending Bypass</button>`);
    }
    if (canRequest && !isPending && !isAuthorized) {
      footBtns.push(`<button type="button" class="btn btn-sm srg-btn-bypass-request" onclick="window.SyllabusReviewGuard.closeAckBypassDetailsModal(); window.SyllabusReviewGuard.openAckBypassRequestModal('${safeCid}');">🛡️ Request Bypass (Send to Program Head)</button>`);
    }

    footEl.innerHTML = `
      <div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
        ${footBtns.join("") || `<span style="font-size:0.73rem; opacity:0.8;">Read-only audit snapshot &bull; Timestamps in PST</span>`}
      </div>
      <button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeAckBypassDetailsModal()">Close</button>
    `;
  }

  async function openAckBypassDetailsModal(courseId) {
    const cid = courseId || _getActiveCourseId();
    if (!cid) {
      _toast("No active course selected.", "warning");
      return;
    }
    const modal = _ensureAckBypassDetailsModalDom();
    const bodyEl = document.getElementById("ackBypassDetailsBody");
    const footEl = document.getElementById("ackBypassDetailsFooter");
    _ackBypassDetailsState.courseId = cid;
    _ackBypassDetailsState.statusData = null;
    modal.style.display = "flex";
    if (bodyEl) bodyEl.innerHTML = `<div style="padding:28px; text-align:center; font-weight:700;">⏳ Loading FM-USeP-MID-07 bypass status &amp; audit details...</div>`;
    if (footEl) footEl.innerHTML = `<span></span><button type="button" class="btn btn-light btn-sm" onclick="window.SyllabusReviewGuard.closeAckBypassDetailsModal()">Close</button>`;

    try {
      const data = await _loadAckBypassStatus(cid);
      _ackBypassDetailsState.statusData = data;
      _renderAckBypassDetailsModalContent(data);
    } catch (err) {
      if (bodyEl) bodyEl.innerHTML = `<div class="srg-ack-error-inline">${_esc(err.message)}</div>`;
    }
  }

  global.isAdminUser = isAdminUser;
  global.openAckBypassRequestModal = openAckBypassRequestModal;
  global.openAckBypassReviewModal = openAckBypassReviewModal;
  global.openAckBypassDetailsModal = openAckBypassDetailsModal;
  global.withdrawAckBypass = withdrawAckBypass;

  global.SyllabusReviewGuard = {
    IN_REVIEW_STATUSES: IN_REVIEW_STATUSES,
    ACK_BYPASS_REASON_CATEGORIES: ACK_BYPASS_REASON_CATEGORIES,
    isAdminUser: isAdminUser,
    isInReview: isInReview,
    renderChangesDetectedBannerHtml: renderChangesDetectedBannerHtml,
    renderSyllabusReaderHtml: renderSyllabusReaderHtml,
    formatAuthorSignatureHtml: formatAuthorSignatureHtml,
    renderAckBypassBadgeHtml: renderAckBypassBadgeHtml,
    renderAckBypassSummaryCardHtml: renderAckBypassSummaryCardHtml,
    bypassChangesFromUI: bypassChangesFromUI,
    openSyllabusInspectionModal: openSyllabusInspectionModal,
    closeSyllabusInspectionModal: closeSyllabusInspectionModal,
    openAckBypassRequestModal: openAckBypassRequestModal,
    closeAckBypassRequestModal: closeAckBypassRequestModal,
    openAckBypassReviewModal: openAckBypassReviewModal,
    closeAckBypassReviewModal: closeAckBypassReviewModal,
    openAckBypassDetailsModal: openAckBypassDetailsModal,
    closeAckBypassDetailsModal: closeAckBypassDetailsModal,
    withdrawAckBypass: withdrawAckBypass,
    _bypassInsideInspectionModal: _bypassInsideInspectionModal,
  };
})(window);
