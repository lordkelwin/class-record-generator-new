/* ==========================================================================
   USeP College of Engineering — Student Monitoring & Unofficial TOR Module
   Mounts inside #studentMonitoringRoot.
   Modals portal-mounted on document.body with body scroll lock & reliable cleanup.
   Relies on .sm-* semantic classes from static/theme_and_shell.css (Light & Dark).
   Consumes:
     GET /api/student-monitoring/directory?search=&program=&year_level=&academic_year=&semester=&standing=&delinquency=&loa_status=&batch=&batch_order=&sort_by=
     GET /api/student-monitoring/students/<id>/tor
     GET /api/student-monitoring/students/<id>/loa
     POST /api/student-monitoring/students/<id>/loa
     PUT /api/student-monitoring/students/<id>/loa/<loa_id>
     DELETE /api/student-monitoring/students/<id>/loa/<loa_id>
     GET /api/student-monitoring/students/<id>/loa/<loa_id>/attachment
     GET /api/student-monitoring/students/<id>/export?format=pdf|docx
     GET /api/student-monitoring/export-summary?format=xlsx|pdf&...
     POST /api/student-monitoring/students/<id>/transcript-overrides
     DELETE /api/student-monitoring/students/<id>/transcript-overrides/<override_id>
     GET /api/student-monitoring/students/<id>/delinquency-notices
     POST /api/student-monitoring/students/<id>/delinquency-notices/export
     GET /api/student-monitoring/policy
     PUT /api/student-monitoring/policy
   Exposes:
     window.StudentMonitoring = {
       init, refresh, openTorModal, closeTorModal,
       openPolicyModal, closePolicyModal, openNoticeModal, closeNoticeModal,
       openLoaModal, closeLoaModal,
       handoffToPlanOfStudy, exportTor, exportSummaryXlsx, exportSummaryPdf,
       expandAllCohorts, collapseAllCohorts, parseStudentIdCohort,
       formatYearLevel, isStudentDelinquent, showBasisPopover, hideBasisPopover
     }
   ========================================================================== */
(function (globalScope) {
  "use strict";

  const ROOT_ID = "studentMonitoringRoot";
  const TOR_BACKDROP_ID = "smTorModalBackdrop";
  const POLICY_BACKDROP_ID = "smPolicyModalBackdrop";
  const NOTICE_BACKDROP_ID = "smNoticeModalBackdrop";
  const LOA_BACKDROP_ID = "smLoaModalBackdrop";
  const STUDENT_BACKDROP_ID = "smStudentModalBackdrop";
  const CREDENTIALS_BACKDROP_ID = "smCredentialsModalBackdrop";
  const SM_MGMT_STYLE_ID = "smStudentMgmtStyles";
  const BASIS_POPOVER_ID = "smBasisPopover";
  const BODY_LOCK_CLASS = "sm-body-scroll-lock";
  const STUDENT_ID_STD_RE = /^\d{4}-\d{5}$/;
  const STUDENT_YEAR_LEVEL_OPTIONS = [
    "1st Year",
    "2nd Year",
    "3rd Year",
    "4th Year",
    "5th Year",
  ];
  const STUDENT_ENTRY_SEM_OPTIONS = [
    "1st Semester",
    "2nd Semester",
    "Midyear",
  ];
  const UNOFFICIAL_BANNER_TEXT =
    "UNOFFICIAL TRANSCRIPT — FOR INTERNAL ACADEMIC MONITORING ONLY (NOT FOR OFFICIAL REGISTRAR ISSUANCE)";
  const OFFICIAL_DISMISSED_TIER = "Dismissed from the Academic Unit";
  const LOA_STATUS_OPTIONS = ["Approved LOA", "Pending LOA"];
  const LOA_CATEGORIES = ["Personal", "Financial", "Family", "Medical/Health", "Other"];
  const LOA_ALLOWED_ATTACHMENT_EXTS = [".pdf", ".png", ".jpg", ".jpeg"];
  const MAX_LOA_ATTACHMENT_BYTES = 5 * 1024 * 1024;

  const DELINQUENCY_SUB_BASIS_LABELS = {
    warning_25_50:
      "WARNING, due to failure in 25%-50% of the total number of academic units enrolled in the last semester",
    probation_after_warning:
      "Failure in 25%-50% of the total number of academic units enrolled in the last semester after a Warning status.",
    probation_passing_lt_50:
      "Obtaining passing grades in less than 50% of the total number of academic units enrolled in the last semester.",
    dismissed_after_probation:
      "Failure in more than 50% of the total number of academic units enrolled in the last semester, after being on Probation.",
    dismissed_3_subjects_2_consec:
      "Failure in 3 subjects for 2 consecutive semesters",
    dismissed_gt_75_pct:
      "Failure in more than 75% of the total number of academic units enrolled in the last semester",
    dismissed_100_pct:
      "Failure in 100% of academic units enrolled in the last semester",
  };

  const DELINQUENCY_ADVISORY_LABELS = {
    normal_load: "Carry a normal academic load for the current semester.",
    limited_75_load:
      "Carry only a limited load of not more than 75% of the regular load for the current semester.",
    report_ugto:
      "Report to the University Guidance and Testing Office (UGTO) for evaluation to qualify for another field of study.",
  };

  const DEFAULT_FILTERS = {
    search: "",
    program: "",
    year_level: "",
    academic_year: "",
    semester: "",
    standing: "",
    delinquency: "",
    loa_status: "",
    batch: "",
    batch_order: "newest",
    sort_by: "id_asc",
    residency_alert: false,
  };

  const state = {
    initialized: false,
    loading: false,
    error: "",
    directory: null,
    students: [],
    cohortGroups: null,
    kpis: {},
    filtersOptions: {},
    policy: null,
    scope: "",
    scopeLabel: "",
    canExportSummary: false,
    canEditPolicy: false,
    canManageStudents: false,
    allowedPrograms: [],
    availablePrograms: [],
    isProgramLocked: false,
    generatedAtPst: "",
    filters: Object.assign({}, DEFAULT_FILTERS),
    collapsedCohorts: {}, // { [cohort_key]: boolean }
    expandedRemarks: {}, // { [student_id]: boolean }
    searchTimer: null,
    rootDelegated: false,

    // Modal tracking
    torModalEl: null,
    torData: null,
    torLoading: false,
    torError: "",
    torExpandedClos: {}, // { [rowKey]: boolean }
    torRemovedCoursesExpanded: false,
    torRevokedLoaExpanded: false,
    selectedTorTermKey: "",
    torPortalConfirmAction: "", // "" | "disable" | "enable" | "reset"
    torPortalBusy: false,

    // Add / Edit Student modal state (portal-mounted on document.body)
    studentModalEl: null,
    studentModalMode: "add", // "add" | "edit"
    studentEditId: "",
    studentSaving: false,
    studentError: "",
    studentForceShowNonstandard: false,
    studentDraft: null,
    studentProgramScope: null, // { allowedPrograms, availablePrograms, isProgramLocked }

    // One-Time Portal Credentials modal state (portal-mounted on document.body; NEVER persisted)
    credModalEl: null,
    credData: null,
    credPasswordVisible: false,
    credCopied: false,
    credCopyTimer: null,

    // Leave of Absence (LOA) modal state (portal-mounted on document.body)
    loaModalEl: null,
    loaStudentId: "",
    loaEditRecord: null,
    loaSaving: false,
    loaError: "",
    loaConflicts: [],
    loaConflictMessage: "",
    loaDraft: null,
    loaAttachmentFile: null,

    // Manual / External Grade form state inside Unofficial TOR modal
    manualFormOpen: false,
    manualEditEntryId: null,
    manualFormMode: "curriculum",
    manualFormSaving: false,
    manualFormError: "",
    manualFormDraft: null,
    curriculumCatalogByProg: {},
    curriculumCatalogLoading: false,
    curriculumSearchQuery: "",

    policyModalEl: null,
    policyLoading: false,
    policySaving: false,
    policyError: "",
    policyCanEdit: false,
    policyForm: null,

    // Pre-export Notice of Scholastic Delinquency modal tracking
    noticeModalEl: null,
    noticeStudentId: "",
    noticeLoading: false,
    noticeExporting: false,
    noticeExportFmt: "",
    noticeError: "",
    noticeData: null,
    noticeDraft: null,

    // Basis popover tracking
    basisPopoverEl: null,
    basisPopoverTrigger: null,
    basisPopoverPinned: false,
    basisPopoverCloseTimer: null,
    popoverListenersBound: false,

    // Scroll lock & global listeners
    prevBodyOverflow: null,
    bodyLocked: false,
    globalListenersBound: false,
  };

  function getDoc() {
    return typeof document !== "undefined" ? document : null;
  }

  function esc(val) {
    if (typeof globalScope.escapeHtml === "function") {
      return globalScope.escapeHtml(val == null ? "" : String(val));
    }
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function toast(msg, type) {
    if (typeof globalScope.showLiveToast === "function") {
      globalScope.showLiveToast(msg, type || "info");
    } else if (typeof globalScope.showToast === "function") {
      globalScope.showToast(msg, type || "info");
    }
  }

  function getCsrfToken() {
    if (globalScope.CSRF_TOKEN) return String(globalScope.CSRF_TOKEN);
    const doc = getDoc();
    if (doc) {
      const meta = doc.querySelector('meta[name="csrf-token"]');
      if (meta) return String(meta.getAttribute("content") || "");
    }
    return "";
  }

  function fmtNum(val, digits) {
    const n = Number(val);
    if (!Number.isFinite(n)) return "—";
    return n.toFixed(typeof digits === "number" ? digits : 2);
  }

  function fmtUnits(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return "0.0";
    return n.toFixed(1);
  }

  function fmtPct(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return "—";
    return `${n.toFixed(1)}%`;
  }

  function fmtGrade(val) {
    if (val === null || val === undefined || val === "") return "—";
    if (typeof val === "number") return Number.isFinite(val) ? val.toFixed(2) : "—";
    const s = String(val).trim();
    if (!s) return "—";
    const n = Number(s);
    if (/^-?\d+(?:\.\d+)?$/.test(s) && Number.isFinite(n)) {
      return n.toFixed(2);
    }
    return s;
  }

  function formatYearLevel(val) {
    if (val === null || val === undefined) return "—";
    let s = String(val).trim().replace(/\s+/g, " ");
    if (!s) return "—";

    const leadingYear = /^year\s+(.+)$/i.exec(s);
    if (leadingYear && /year/i.test(leadingYear[1])) {
      s = leadingYear[1].trim();
    }

    const ordinals = {
      "1": "1st Year",
      "2": "2nd Year",
      "3": "3rd Year",
      "4": "4th Year",
      "5": "5th Year",
      "6": "6th Year",
    };
    if (Object.prototype.hasOwnProperty.call(ordinals, s)) {
      return ordinals[s];
    }
    const yearNum = /^year\s+([1-6])$/i.exec(s);
    if (yearNum && ordinals[yearNum[1]]) {
      return ordinals[yearNum[1]];
    }
    return s;
  }

  function standingPillClass(standing) {
    const s = String(standing || "").trim().toLowerCase();
    if (s === "new / no grades yet" || s.includes("no grades yet")) return "sm-pill is-new-student";
    if (s === "regular") return "sm-pill is-regular";
    if (s.includes("irregular")) return "sm-pill is-irregular";
    return "sm-pill is-neutral";
  }

  function delinquencyPillClass(tier) {
    const s = String(tier || "").trim().toLowerCase();
    if (s === "new / no grades yet" || s.includes("no grades yet")) return "sm-pill is-new-student";
    if (s.includes("dismiss") || s.includes("advisement")) return "sm-pill is-dismissal";
    if (s.includes("probation")) return "sm-pill is-probation";
    if (s.includes("warning")) return "sm-pill is-warning";
    if (s.includes("good")) return "sm-pill is-good";
    return "sm-pill is-neutral";
  }

  function getPortalBadgeInfo(rec) {
    if (!rec || typeof rec !== "object") return null;
    const rawStatus = rec.portal_access_status != null ? String(rec.portal_access_status).trim() : "";
    const hasEnabledBool = typeof rec.portal_access_enabled === "boolean";
    if (!rawStatus && !hasEnabledBool) return null;

    const stLow = rawStatus.toLowerCase();
    if (rec.portal_access_enabled === false || stLow === "disabled") {
      return { label: "Disabled", cls: "sm-portal-badge is-disabled", title: "Student Portal access is disabled" };
    }
    if (stLow === "active") {
      return { label: "Portal Active", cls: "sm-portal-badge is-active", title: "Student Portal access is active" };
    }
    if (stLow === "pending first sign-in" || stLow === "password setup sent" || stLow.includes("pending")) {
      return { label: "Pending Setup", cls: "sm-portal-badge is-pending", title: rawStatus || "Pending first sign-in" };
    }
    if (rec.portal_access_enabled === true) {
      return { label: "Portal Active", cls: "sm-portal-badge is-active", title: rawStatus || "Student Portal access is active" };
    }
    return { label: "Disabled", cls: "sm-portal-badge is-disabled", title: rawStatus || "Disabled" };
  }

  function renderPortalBadge(rec) {
    const info = getPortalBadgeInfo(rec);
    if (!info) return "";
    return `<span class="${info.cls}" title="${esc(info.title)}">${esc(info.label)}</span>`;
  }

  function isStandardStudentId(sid) {
    return STUDENT_ID_STD_RE.test(String(sid || "").trim());
  }

  function normalizeProgramEntry(entry) {
    if (entry && typeof entry === "object") {
      const code = String(entry.code || entry.program_code || entry.value || "").trim();
      const name = String(entry.name || entry.program_name || entry.label || code).trim();
      if (!code) return null;
      return { value: code, label: name && name !== code ? `${code} — ${name}` : code };
    }
    const code = String(entry == null ? "" : entry).trim();
    if (!code) return null;
    return { value: code, label: code };
  }

  function normalizeProgramList(arr) {
    if (!Array.isArray(arr)) return [];
    const seen = new Set();
    const out = [];
    arr.forEach((item) => {
      const norm = normalizeProgramEntry(item);
      if (!norm || seen.has(norm.value)) return;
      seen.add(norm.value);
      out.push(norm);
    });
    return out;
  }

  function getActiveProgramScope(sourceObj) {
    const src = sourceObj && typeof sourceObj === "object" ? sourceObj : null;
    const allowedRaw = src && Array.isArray(src.allowed_programs)
      ? src.allowed_programs
      : state.allowedPrograms;
    const availRaw = src && Array.isArray(src.available_programs)
      ? src.available_programs
      : state.availablePrograms;
    const locked = src && typeof src.is_program_locked === "boolean"
      ? src.is_program_locked
      : Boolean(state.isProgramLocked);
    return {
      allowedPrograms: normalizeProgramList(allowedRaw),
      availablePrograms: normalizeProgramList(availRaw),
      isProgramLocked: locked,
    };
  }

  function buildJsonHeaders(includeContentType) {
    const csrf = getCsrfToken();
    const headers = {
      Accept: "application/json",
      "X-CSRF-Token": csrf || "",
      "X-CSRFToken": csrf || "",
    };
    if (includeContentType) {
      headers["Content-Type"] = "application/json";
    }
    return headers;
  }

  function ensureStudentMgmtStyles() {
    const doc = getDoc();
    if (!doc || !doc.head || doc.getElementById(SM_MGMT_STYLE_ID)) return;
    const style = doc.createElement("style");
    style.id = SM_MGMT_STYLE_ID;
    style.textContent = `
      .sm-btn-add-student {
        background: #15803d;
        color: #ffffff;
        border: 1px solid #166534;
        font-weight: 700;
        box-shadow: 0 1px 2px rgba(21, 128, 61, 0.25);
      }
      .sm-btn-add-student:hover:not(:disabled) {
        background: #166534;
        border-color: #14532d;
      }
      .sm-btn-edit-student {
        background: rgba(255, 255, 255, 0.16);
        color: #ffffff;
        border: 1px solid rgba(255, 255, 255, 0.34);
      }
      .sm-btn-edit-student:hover:not(:disabled) {
        background: rgba(255, 255, 255, 0.26);
      }
      .sm-btn-portal-disable {
        background: #b91c1c;
        color: #ffffff;
        border: 1px solid #991b1b;
      }
      .sm-btn-portal-disable:hover:not(:disabled) {
        background: #991b1b;
      }
      .sm-btn-portal-enable {
        background: #15803d;
        color: #ffffff;
        border: 1px solid #166534;
      }
      .sm-btn-portal-enable:hover:not(:disabled) {
        background: #166534;
      }
      .sm-btn-portal-reset {
        background: #b45309;
        color: #ffffff;
        border: 1px solid #92400e;
      }
      .sm-btn-portal-reset:hover:not(:disabled) {
        background: #92400e;
      }
      .sm-roster-id-cell {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        gap: 3px;
      }
      .sm-portal-badge {
        display: inline-flex;
        align-items: center;
        padding: 1px 7px;
        border-radius: 999px;
        font-size: 0.65rem;
        font-weight: 700;
        line-height: 1.4;
        letter-spacing: 0.01em;
        border: 1px solid transparent;
        white-space: nowrap;
      }
      .sm-portal-badge.is-active {
        background: #dcfce7;
        color: #166534;
        border-color: #86efac;
      }
      .sm-portal-badge.is-pending {
        background: #fef3c7;
        color: #92400e;
        border-color: #fcd34d;
      }
      .sm-portal-badge.is-disabled {
        background: #f1f5f9;
        color: #475569;
        border-color: #cbd5e1;
      }
      .sm-modal-header .sm-portal-badge.is-active {
        background: rgba(22, 163, 74, 0.9);
        color: #ffffff;
        border-color: rgba(187, 247, 208, 0.6);
      }
      .sm-modal-header .sm-portal-badge.is-pending {
        background: rgba(217, 119, 6, 0.92);
        color: #ffffff;
        border-color: rgba(254, 243, 199, 0.55);
      }
      .sm-modal-header .sm-portal-badge.is-disabled {
        background: rgba(15, 23, 42, 0.45);
        color: #e2e8f0;
        border-color: rgba(226, 232, 240, 0.35);
      }
      .sm-pill.is-new-student {
        background: #eff6ff;
        color: #1e40af;
        border-color: #bfdbfe;
      }
      #smStudentModalBackdrop {
        z-index: 10075;
      }
      #smCredentialsModalBackdrop {
        z-index: 10090;
      }
      .sm-student-dialog {
        width: min(760px, 95vw);
        max-height: 90dvh;
        display: flex;
        flex-direction: column;
        overflow: hidden;
      }
      .sm-cred-dialog {
        width: min(560px, 95vw);
        max-height: 90dvh;
        display: flex;
        flex-direction: column;
        overflow: hidden;
      }
      .sm-form-grid {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 12px;
      }
      @media (max-width: 640px) {
        .sm-form-grid {
          grid-template-columns: 1fr;
        }
      }
      .sm-form-field {
        display: flex;
        flex-direction: column;
        gap: 4px;
        min-width: 0;
      }
      .sm-form-field-full {
        grid-column: 1 / -1;
      }
      .sm-form-field .sm-input,
      .sm-form-field .sm-select {
        width: 100%;
      }
      .sm-form-field .sm-input[readonly],
      .sm-form-field .sm-select:disabled {
        background: #f1f5f9;
        color: #475569;
        cursor: not-allowed;
      }
      .sm-form-help {
        font-size: 0.72rem;
        color: #64748b;
        line-height: 1.35;
      }
      .sm-form-lock-note {
        font-size: 0.72rem;
        font-weight: 600;
        color: #1d4ed8;
      }
      .sm-inline-warning {
        margin-top: 6px;
        padding: 10px 12px;
        border-radius: 8px;
        background: #fffbeb;
        border: 1px solid #fcd34d;
        color: #92400e;
        font-size: 0.78rem;
        line-height: 1.4;
      }
      .sm-inline-warning-check {
        display: flex;
        align-items: flex-start;
        gap: 8px;
        margin-top: 8px;
        font-weight: 600;
        cursor: pointer;
      }
      .sm-inline-warning-check input[type="checkbox"] {
        margin-top: 2px;
        flex-shrink: 0;
      }
      .sm-portal-consent-box {
        padding: 12px 14px;
        border-radius: 10px;
        background: #eff6ff;
        border: 1px solid #bfdbfe;
        color: #1e3a8a;
        font-size: 0.8rem;
        line-height: 1.45;
      }
      .sm-portal-consent-check {
        display: flex;
        align-items: center;
        gap: 8px;
        font-weight: 700;
        cursor: pointer;
        margin-bottom: 4px;
      }
      .sm-portal-readonly-box {
        padding: 10px 12px;
        border-radius: 8px;
        background: #f8fafc;
        border: 1px solid #cbd5e1;
        color: #334155;
        font-size: 0.78rem;
        display: flex;
        align-items: center;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: 8px;
      }
      .sm-inline-confirm-bar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        flex-wrap: wrap;
        padding: 11px 14px;
        border-radius: 9px;
        background: #fffbeb;
        border: 1px solid #f59e0b;
        color: #78350f;
        font-size: 0.8rem;
        line-height: 1.4;
      }
      .sm-inline-confirm-bar.is-danger {
        background: #fef2f2;
        border-color: #f87171;
        color: #7f1d1d;
      }
      .sm-inline-confirm-bar.is-enable {
        background: #f0fdf4;
        border-color: #4ade80;
        color: #14532d;
      }
      .sm-inline-confirm-actions {
        display: flex;
        align-items: center;
        gap: 6px;
        flex-shrink: 0;
      }
      .sm-cred-security-notice {
        padding: 10px 12px;
        border-radius: 8px;
        background: #fef2f2;
        border: 1px solid #fca5a5;
        color: #991b1b;
        font-size: 0.79rem;
        font-weight: 600;
        line-height: 1.4;
      }
      .sm-cred-grid {
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      .sm-cred-row {
        display: flex;
        flex-direction: column;
        gap: 3px;
        padding: 9px 12px;
        border-radius: 8px;
        background: #f8fafc;
        border: 1px solid #e2e8f0;
      }
      .sm-cred-lbl {
        font-size: 0.69rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: #64748b;
      }
      .sm-cred-val {
        font-size: 0.9rem;
        font-weight: 700;
        color: #0f172a;
        word-break: break-all;
      }
      .sm-cred-val a {
        color: #1d4ed8;
        text-decoration: underline;
      }
      .sm-cred-pw-wrap {
        display: flex;
        align-items: center;
        gap: 8px;
        margin-top: 2px;
      }
      .sm-cred-pw-input {
        flex: 1 1 auto;
        font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
        font-size: 0.96rem;
        font-weight: 700;
        letter-spacing: 0.04em;
        padding: 7px 10px;
        border-radius: 6px;
        border: 1px solid #94a3b8;
        background: #ffffff;
        color: #0f172a;
      }
      [data-theme="dark"] .sm-modal-dialog,
      [data-theme="dark"] .sm-student-dialog,
      [data-theme="dark"] .sm-cred-dialog {
        background: #0f172a;
        color: #f8fafc;
        border-color: #334155;
      }
      [data-theme="dark"] .sm-modal-footer {
        background: #1e293b;
        border-top-color: #334155;
        color: #cbd5e1;
      }
      [data-theme="dark"] .sm-portal-badge.is-active {
        background: rgba(22, 163, 74, 0.22);
        color: #86efac;
        border-color: rgba(74, 222, 128, 0.42);
      }
      [data-theme="dark"] .sm-portal-badge.is-pending {
        background: rgba(245, 158, 11, 0.2);
        color: #fde68a;
        border-color: rgba(251, 191, 36, 0.45);
      }
      [data-theme="dark"] .sm-portal-badge.is-disabled {
        background: rgba(148, 163, 184, 0.16);
        color: #cbd5e1;
        border-color: rgba(148, 163, 184, 0.35);
      }
      [data-theme="dark"] .sm-pill.is-new-student {
        background: rgba(59, 130, 246, 0.18);
        color: #bfdbfe;
        border-color: rgba(96, 165, 250, 0.4);
      }
      [data-theme="dark"] .sm-form-field .sm-input[readonly],
      [data-theme="dark"] .sm-form-field .sm-select:disabled {
        background: #1e293b;
        color: #94a3b8;
        border-color: #334155;
      }
      [data-theme="dark"] .sm-form-help {
        color: #94a3b8;
      }
      [data-theme="dark"] .sm-form-lock-note {
        color: #93c5fd;
      }
      [data-theme="dark"] .sm-inline-warning {
        background: rgba(245, 158, 11, 0.14);
        border-color: rgba(251, 191, 36, 0.45);
        color: #fde68a;
      }
      [data-theme="dark"] .sm-portal-consent-box {
        background: rgba(59, 130, 246, 0.14);
        border-color: rgba(96, 165, 250, 0.4);
        color: #dbeafe;
      }
      [data-theme="dark"] .sm-portal-readonly-box {
        background: #1e293b;
        border-color: #334155;
        color: #e2e8f0;
      }
      [data-theme="dark"] .sm-inline-confirm-bar {
        background: rgba(245, 158, 11, 0.15);
        border-color: rgba(251, 191, 36, 0.5);
        color: #fef3c7;
      }
      [data-theme="dark"] .sm-inline-confirm-bar.is-danger {
        background: rgba(239, 68, 68, 0.16);
        border-color: rgba(248, 113, 113, 0.5);
        color: #fee2e2;
      }
      [data-theme="dark"] .sm-inline-confirm-bar.is-enable {
        background: rgba(34, 197, 94, 0.15);
        border-color: rgba(74, 222, 128, 0.5);
        color: #dcfce7;
      }
      [data-theme="dark"] .sm-cred-security-notice {
        background: rgba(239, 68, 68, 0.18);
        border-color: rgba(248, 113, 113, 0.45);
        color: #fecaca;
      }
      [data-theme="dark"] .sm-cred-row {
        background: #1e293b;
        border-color: #334155;
      }
      [data-theme="dark"] .sm-cred-lbl {
        color: #94a3b8;
      }
      [data-theme="dark"] .sm-cred-val {
        color: #f8fafc;
      }
      [data-theme="dark"] .sm-cred-val a {
        color: #93c5fd;
      }
      [data-theme="dark"] .sm-cred-pw-input {
        background: #0f172a;
        border-color: #475569;
        color: #f8fafc;
      }
    `;
    doc.head.appendChild(style);
  }

  function isStudentDelinquent(rec) {
    if (!rec || typeof rec !== "object") return false;
    if (rec.is_delinquent === true) return true;
    const tier = String(
      rec.delinquency_tier ||
        rec.current_delinquency_status ||
        rec.delinquency_status ||
        "Good Standing"
    ).trim();
    return Boolean(tier && tier !== "Good Standing");
  }

  function formatSubBasisLabel(entry) {
    if (entry && typeof entry === "object") {
      const label = entry.label || entry.description || entry.text || "";
      if (label) return String(label);
      const code = String(entry.code || entry.key || "").trim();
      return DELINQUENCY_SUB_BASIS_LABELS[code] || code || "";
    }
    const key = String(entry == null ? "" : entry).trim();
    if (!key) return "";
    return DELINQUENCY_SUB_BASIS_LABELS[key] || key;
  }

  function formatActorLabel(actor, fallback) {
    if (actor && typeof actor === "object") {
      return String(actor.full_name || actor.name || actor.username || fallback || "").trim();
    }
    return String(actor || fallback || "").trim();
  }

  function cloStatusPillClass(status) {
    const s = String(status || "").trim().toLowerCase();
    if (s === "met") return "sm-pill is-met";
    if (s === "developing") return "sm-pill is-developing";
    if (s.includes("not")) return "sm-pill is-not-met";
    return "sm-pill is-neutral";
  }

  function remarksPillClass(remarks, surveyGated) {
    if (surveyGated) return "sm-pill is-survey";
    const s = String(remarks || "").trim().toLowerCase();
    if (s === "passed") return "sm-pill is-regular";
    if (s === "failed") return "sm-pill is-dismissal";
    if (s === "inc") return "sm-pill is-warning";
    if (s === "drp" || s === "dropped") return "sm-pill is-neutral";
    if (s.includes("survey")) return "sm-pill is-survey";
    return "sm-pill is-neutral";
  }

  function parseStudentIdCohort(sid) {
    const raw = String(sid == null ? "" : sid).trim();
    const m = /^(\d{4})-(\d+)$/.exec(raw);
    if (m) {
      return {
        cohort_year: Number(m[1]),
        cohort_key: m[1] + "-xxxxx",
        cohort_label: m[1] + "-xxxxx (Batch " + m[1] + ")",
        id_suffix_num: parseInt(m[2], 10),
        is_unclassified: false,
      };
    }
    return {
      cohort_year: null,
      cohort_key: "OTHER",
      cohort_label: "Other / Unclassified IDs",
      id_suffix_num: null,
      is_unclassified: true,
    };
  }

  function delinquencyRank(tier) {
    const s = String(tier || "").trim().toLowerCase();
    if (s.includes("dismiss") || s.includes("advisement")) return 4;
    if (s.includes("probation")) return 3;
    if (s.includes("warning")) return 2;
    if (s.includes("good")) return 1;
    return 0;
  }

  function isIrregularOrDelinquent(rec) {
    if (!rec || typeof rec !== "object") return false;
    const standing = String(rec.current_standing || rec.standing || "").trim().toLowerCase();
    const delinq = String(
      rec.current_delinquency_status || rec.delinquency_status || rec.delinquency || ""
    )
      .trim()
      .toLowerCase();
    if (standing.includes("irregular")) return true;
    if (delinq && !delinq.includes("good standing") && delinq !== "good") return true;
    if (Array.isArray(rec.failed_courses) && rec.failed_courses.length > 0) return true;
    if (rec.plan_of_study_handoff && Array.isArray(rec.plan_of_study_handoff.failed_courses) && rec.plan_of_study_handoff.failed_courses.length > 0) {
      return true;
    }
    return false;
  }

  /* ==========================================================================
     Body Scroll Lock & Global Dismissal Listeners
     ========================================================================== */
  function hasOpenModal() {
    return Boolean(
      state.credModalEl ||
        state.studentModalEl ||
        state.torModalEl ||
        state.policyModalEl ||
        state.noticeModalEl ||
        state.loaModalEl
    );
  }

  function lockBodyScroll() {
    const doc = getDoc();
    if (!doc || !doc.body || state.bodyLocked) return;
    state.prevBodyOverflow = doc.body.style.overflow;
    doc.body.style.overflow = "hidden";
    if (doc.body.classList && typeof doc.body.classList.add === "function") {
      doc.body.classList.add(BODY_LOCK_CLASS);
    }
    state.bodyLocked = true;
  }

  function unlockBodyScrollIfNoneOpen() {
    if (hasOpenModal()) return;
    const doc = getDoc();
    if (!doc || !doc.body || !state.bodyLocked) return;
    doc.body.style.overflow = state.prevBodyOverflow != null ? state.prevBodyOverflow : "";
    if (doc.body.classList && typeof doc.body.classList.remove === "function") {
      doc.body.classList.remove(BODY_LOCK_CLASS);
    }
    state.prevBodyOverflow = null;
    state.bodyLocked = false;
  }

  function handleGlobalKeydown(e) {
    if (!e || e.key !== "Escape") return;
    if (state.credModalEl) {
      e.preventDefault();
      closeCredentialsModal();
    } else if (state.studentModalEl) {
      e.preventDefault();
      closeStudentModal();
    } else if (state.loaModalEl) {
      e.preventDefault();
      closeLoaModal();
    } else if (state.noticeModalEl) {
      e.preventDefault();
      closeNoticeModal();
    } else if (state.policyModalEl) {
      e.preventDefault();
      closePolicyModal();
    } else if (state.torModalEl) {
      e.preventDefault();
      closeTorModal();
    }
  }

  function handleGlobalNavigation() {
    if (state.credModalEl) closeCredentialsModal();
    if (state.studentModalEl) closeStudentModal();
    if (state.loaModalEl) closeLoaModal();
    if (state.noticeModalEl) closeNoticeModal();
    if (state.policyModalEl) closePolicyModal();
    if (state.torModalEl) closeTorModal();
  }

  function bindGlobalListeners() {
    if (state.globalListenersBound) return;
    const doc = getDoc();
    if (doc && typeof doc.addEventListener === "function") {
      doc.addEventListener("keydown", handleGlobalKeydown);
    }
    if (typeof globalScope.addEventListener === "function") {
      globalScope.addEventListener("popstate", handleGlobalNavigation);
      globalScope.addEventListener("hashchange", handleGlobalNavigation);
    }
    state.globalListenersBound = true;
  }

  function unbindGlobalListenersIfNoneOpen() {
    if (hasOpenModal() || !state.globalListenersBound) return;
    const doc = getDoc();
    if (doc && typeof doc.removeEventListener === "function") {
      doc.removeEventListener("keydown", handleGlobalKeydown);
    }
    if (typeof globalScope.removeEventListener === "function") {
      globalScope.removeEventListener("popstate", handleGlobalNavigation);
      globalScope.removeEventListener("hashchange", handleGlobalNavigation);
    }
    state.globalListenersBound = false;
  }

  /* ==========================================================================
     Viewport-Safe Calculation Basis Portal Popover (mounted on document.body)
     ========================================================================== */
  function findClosest(el, selector) {
    if (!el || typeof el.closest !== "function") return null;
    return el.closest(selector);
  }

  function nodeContains(container, target) {
    if (!container || !target) return false;
    if (container === target) return true;
    if (typeof container.contains === "function") return container.contains(target);
    return false;
  }

  function clearBasisPopoverCloseTimer() {
    if (state.basisPopoverCloseTimer) {
      clearTimeout(state.basisPopoverCloseTimer);
      state.basisPopoverCloseTimer = null;
    }
  }

  function scheduleBasisPopoverHide(delayMs) {
    clearBasisPopoverCloseTimer();
    if (state.basisPopoverPinned) return;
    state.basisPopoverCloseTimer = setTimeout(() => {
      state.basisPopoverCloseTimer = null;
      if (!state.basisPopoverPinned) {
        hideBasisPopover();
      }
    }, typeof delayMs === "number" ? delayMs : 120);
  }

  function positionBasisPopover(popover, triggerEl) {
    const doc = getDoc();
    if (!popover || !doc) return;

    const vw =
      typeof globalScope.innerWidth === "number" && globalScope.innerWidth > 0
        ? globalScope.innerWidth
        : (doc.documentElement && doc.documentElement.clientWidth) || 1280;
    const vh =
      typeof globalScope.innerHeight === "number" && globalScope.innerHeight > 0
        ? globalScope.innerHeight
        : (doc.documentElement && doc.documentElement.clientHeight) || 720;
    const margin = 12;
    const gap = 8;

    const rect =
      triggerEl && typeof triggerEl.getBoundingClientRect === "function"
        ? triggerEl.getBoundingClientRect() || {}
        : {};
    const trigLeft = Number.isFinite(rect.left) ? rect.left : margin;
    const trigTop = Number.isFinite(rect.top) ? rect.top : margin;
    const trigWidth = Number.isFinite(rect.width) ? rect.width : 0;
    const trigHeight = Number.isFinite(rect.height) ? rect.height : 0;
    const trigRight = Number.isFinite(rect.right) ? rect.right : trigLeft + trigWidth;
    const trigBottom = Number.isFinite(rect.bottom) ? rect.bottom : trigTop + trigHeight;

    const popRect =
      popover && typeof popover.getBoundingClientRect === "function"
        ? popover.getBoundingClientRect() || {}
        : {};
    const popW =
      Number.isFinite(popRect.width) && popRect.width > 0
        ? popRect.width
        : Math.min(320, Math.max(120, vw - margin * 2));
    const popH =
      Number.isFinite(popRect.height) && popRect.height > 0 ? popRect.height : 120;

    const centerX = trigLeft + (trigRight - trigLeft) / 2;
    let left = centerX - popW / 2;
    const maxLeft = Math.max(margin, vw - popW - margin);
    if (left < margin) left = margin;
    if (left > maxLeft) left = maxLeft;

    const spaceBelow = vh - margin - (trigBottom + gap);
    const spaceAbove = trigTop - gap - margin;
    let top;
    let placement = "bottom";
    if (spaceBelow >= popH || spaceBelow >= spaceAbove) {
      top = trigBottom + gap;
      placement = "bottom";
    } else {
      top = trigTop - gap - popH;
      placement = "top";
    }
    const maxTop = Math.max(margin, vh - popH - margin);
    if (top < margin) top = margin;
    if (top > maxTop) top = maxTop;

    if (popover.style) {
      popover.style.position = "fixed";
      popover.style.zIndex = "10095";
      popover.style.left = `${Math.round(left)}px`;
      popover.style.top = `${Math.round(top)}px`;
    }
    if (typeof popover.setAttribute === "function") {
      popover.setAttribute("data-placement", placement);
    }
  }

  function closeAllResidencyPopovers(exceptEl) {
    const doc = getDoc();
    if (!doc || typeof doc.querySelectorAll !== "function") return;
    const openWraps = doc.querySelectorAll(".sm-residency-wrap.is-open");
    openWraps.forEach((wrap) => {
      if (exceptEl && wrap === exceptEl) return;
      wrap.classList.remove("is-open");
      wrap.setAttribute("aria-expanded", "false");
    });
  }

  function handlePopoverOutsideClick(e) {
    const target = e && e.target;
    const resWrap = findClosest(target, ".sm-residency-wrap");
    if (!resWrap) {
      closeAllResidencyPopovers(null);
    }
    if (!state.basisPopoverEl) return;
    if (nodeContains(state.basisPopoverEl, target)) return;
    if (nodeContains(state.basisPopoverTrigger, target)) return;
    hideBasisPopover();
  }

  function handlePopoverKeydown(e) {
    if (!e || e.key !== "Escape") return;
    closeAllResidencyPopovers(null);
    if (state.basisPopoverEl) {
      hideBasisPopover();
    }
  }

  function handlePopoverResize() {
    if (!state.basisPopoverEl) return;
    if (!state.basisPopoverTrigger || state.basisPopoverTrigger.isConnected === false) {
      hideBasisPopover();
      return;
    }
    positionBasisPopover(state.basisPopoverEl, state.basisPopoverTrigger);
  }

  function handlePopoverScroll(e) {
    if (!state.basisPopoverEl) return;
    if (e && e.target && nodeContains(state.basisPopoverEl, e.target)) return;
    const trigger = state.basisPopoverTrigger;
    if (!trigger || trigger.isConnected === false) {
      hideBasisPopover();
      return;
    }
    const doc = getDoc();
    const vw =
      typeof globalScope.innerWidth === "number" && globalScope.innerWidth > 0
        ? globalScope.innerWidth
        : (doc && doc.documentElement && doc.documentElement.clientWidth) || 1280;
    const vh =
      typeof globalScope.innerHeight === "number" && globalScope.innerHeight > 0
        ? globalScope.innerHeight
        : (doc && doc.documentElement && doc.documentElement.clientHeight) || 720;
    if (typeof trigger.getBoundingClientRect === "function") {
      const rect = trigger.getBoundingClientRect() || {};
      const hasCoords =
        Number.isFinite(rect.top) &&
        Number.isFinite(rect.bottom) &&
        Number.isFinite(rect.left) &&
        Number.isFinite(rect.right) &&
        (rect.width > 0 || rect.height > 0);
      if (hasCoords && (rect.bottom < 0 || rect.top > vh || rect.right < 0 || rect.left > vw)) {
        hideBasisPopover();
        return;
      }
    }
    positionBasisPopover(state.basisPopoverEl, trigger);
  }

  function bindPopoverListeners() {
    if (state.popoverListenersBound) return;
    const doc = getDoc();
    if (doc && typeof doc.addEventListener === "function") {
      doc.addEventListener("click", handlePopoverOutsideClick);
      doc.addEventListener("keydown", handlePopoverKeydown);
    }
    if (typeof globalScope.addEventListener === "function") {
      globalScope.addEventListener("resize", handlePopoverResize);
      globalScope.addEventListener("scroll", handlePopoverScroll, true);
    }
    state.popoverListenersBound = true;
  }

  function hideBasisPopover() {
    clearBasisPopoverCloseTimer();
    const doc = getDoc();
    if (state.basisPopoverEl && state.basisPopoverEl.parentNode) {
      state.basisPopoverEl.parentNode.removeChild(state.basisPopoverEl);
    }
    if (doc) {
      const stray = doc.getElementById(BASIS_POPOVER_ID);
      if (stray && stray.parentNode) {
        stray.parentNode.removeChild(stray);
      }
    }
    if (
      state.basisPopoverTrigger &&
      typeof state.basisPopoverTrigger.setAttribute === "function"
    ) {
      state.basisPopoverTrigger.setAttribute("aria-expanded", "false");
    }
    state.basisPopoverEl = null;
    state.basisPopoverTrigger = null;
    state.basisPopoverPinned = false;
  }

  function showBasisPopover(triggerEl, opts) {
    const doc = getDoc();
    if (!triggerEl || !doc || !doc.body) return null;

    const pinned = Boolean(opts && opts.pinned);
    const getAttr = (name) =>
      typeof triggerEl.getAttribute === "function" ? String(triggerEl.getAttribute(name) || "") : "";
    const basis = getAttr("data-sm-basis") || "No delinquency rules triggered under current policy.";
    const delinq = getAttr("data-sm-delinq");
    const studentName = getAttr("data-sm-student-name");

    hideBasisPopover();

    const popover = doc.createElement("div");
    popover.id = BASIS_POPOVER_ID;
    popover.className = "sm-basis-popover";
    if (typeof popover.setAttribute === "function") {
      popover.setAttribute("role", "tooltip");
    }

    const pillHtml = delinq
      ? `<span class="${delinquencyPillClass(delinq)}">${esc(delinq)}</span>`
      : "";
    const closeHtml = pinned
      ? `<button type="button" class="sm-basis-popover-close" data-sm-basis-close="1" aria-label="Close calculation basis">&times;</button>`
      : "";
    const studentHtml = studentName
      ? `<div class="sm-basis-popover-student">${esc(studentName)}</div>`
      : "";

    popover.innerHTML = `<div class="sm-basis-popover-head">
        <span class="sm-basis-popover-title">Calculation Basis</span>
        ${pillHtml}
        ${closeHtml}
      </div>
      ${studentHtml}
      <div class="sm-basis-popover-body">${esc(basis)}</div>`;

    if (typeof popover.addEventListener === "function") {
      popover.addEventListener("click", (e) => {
        const closeBtn = findClosest(e && e.target, "[data-sm-basis-close]");
        if (
          closeBtn ||
          (e && e.target && typeof e.target.getAttribute === "function" && e.target.getAttribute("data-sm-basis-close"))
        ) {
          if (typeof e.stopPropagation === "function") e.stopPropagation();
          hideBasisPopover();
        }
      });
      popover.addEventListener("mouseenter", () => {
        clearBasisPopoverCloseTimer();
      });
      popover.addEventListener("mouseleave", () => {
        if (!state.basisPopoverPinned) {
          scheduleBasisPopoverHide(120);
        }
      });
    }

    doc.body.appendChild(popover);
    if (typeof triggerEl.setAttribute === "function") {
      triggerEl.setAttribute("aria-expanded", "true");
    }

    state.basisPopoverEl = popover;
    state.basisPopoverTrigger = triggerEl;
    state.basisPopoverPinned = pinned;

    positionBasisPopover(popover, triggerEl);
    bindPopoverListeners();
    return popover;
  }

  /* ==========================================================================
     API Query Builders & Downloads
     ========================================================================== */
  function buildDirectoryQueryParams(extra) {
    const params = new URLSearchParams();
    const f = state.filters;
    params.set("search", String(f.search || "").trim());
    params.set("program", String(f.program || "").trim());
    params.set("year_level", String(f.year_level || "").trim());
    params.set("academic_year", String(f.academic_year || "").trim());
    params.set("semester", String(f.semester || "").trim());
    params.set("standing", String(f.standing || "").trim());
    params.set("delinquency", String(f.delinquency || "").trim());
    params.set("loa_status", String(f.loa_status || "").trim());
    params.set("batch", String(f.batch || "").trim());
    params.set("batch_order", f.batch_order === "oldest" ? "oldest" : "newest");
    params.set("sort_by", String(f.sort_by || "id_asc").trim() || "id_asc");
    if (extra && typeof extra === "object") {
      Object.keys(extra).forEach((k) => {
        if (extra[k] != null) params.set(k, String(extra[k]));
      });
    }
    return params.toString();
  }

  function triggerDownload(url, fallbackName) {
    const doc = getDoc();
    if (!doc || !doc.body) return;
    const a = doc.createElement("a");
    a.href = url;
    a.download = fallbackName || "";
    a.rel = "noopener";
    doc.body.appendChild(a);
    a.click();
    if (a.parentNode) a.parentNode.removeChild(a);
  }

  function exportTor(studentId, format) {
    const sid = String(studentId || "").trim();
    if (!sid) {
      toast("No student selected for export.", "warning");
      return;
    }
    const fmt = String(format || "pdf").trim().toLowerCase() === "docx" ? "docx" : "pdf";
    const safeId = sid.replace(/[^A-Za-z0-9_-]+/g, "_");
    const url = `/api/student-monitoring/students/${encodeURIComponent(sid)}/export?format=${encodeURIComponent(fmt)}`;
    triggerDownload(url, `Unofficial_TOR_${safeId}.${fmt}`);
    toast(`Downloading Unofficial TOR (${fmt.toUpperCase()})...`, "info");
  }

  function exportSummaryXlsx() {
    if (!state.canExportSummary) {
      toast("Summary export is available only for Program Heads, Deans, and authorized oversight staff.", "warning");
      return;
    }
    const qs = buildDirectoryQueryParams({ format: "xlsx" });
    const url = `/api/student-monitoring/export-summary?${qs}`;
    triggerDownload(url, "Student_Monitoring_Summary.xlsx");
    toast("Downloading Student Monitoring Summary (.xlsx)...", "info");
  }

  function exportSummaryPdf() {
    if (!state.canExportSummary) {
      toast("Summary export is available only for Program Heads, Deans, and authorized oversight staff.", "warning");
      return;
    }
    const qs = buildDirectoryQueryParams({ format: "pdf" });
    const url = `/api/student-monitoring/export-summary?${qs}`;
    triggerDownload(url, "Student_Monitoring_Summary.pdf");
    toast("Downloading Student Monitoring Summary (.pdf)...", "info");
  }

  /* ==========================================================================
     Directory Loading & Filtering
     ========================================================================== */
  async function refresh() {
    const doc = getDoc();
    if (!doc) return;
    const root = doc.getElementById(ROOT_ID);
    if (!root) return;

    state.loading = true;
    state.error = "";
    renderRoot();

    try {
      const qs = buildDirectoryQueryParams();
      const res = await fetch(`/api/student-monitoring/directory?${qs}`, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        const msg = (data && (data.error || data.message)) || `Failed to load directory (HTTP ${res.status})`;
        throw new Error(msg);
      }

      state.directory = data;
      state.students = Array.isArray(data.students) ? data.students : [];
      state.cohortGroups = Array.isArray(data.cohort_groups) ? data.cohort_groups : null;
      state.kpis = data.kpis && typeof data.kpis === "object" ? data.kpis : {};
      state.filtersOptions = data.filters_options && typeof data.filters_options === "object" ? data.filters_options : {};
      state.policy = data.policy && typeof data.policy === "object" ? data.policy : state.policy;
      state.scope = String(data.scope || "");
      state.scopeLabel = String(data.scope_label || data.scope || "Monitoring Scope");
      state.canExportSummary = Boolean(data.can_export_summary);
      state.canEditPolicy = Boolean(data.can_edit_policy);
      state.canManageStudents = Boolean(data.can_manage_students);
      state.allowedPrograms = Array.isArray(data.allowed_programs) ? data.allowed_programs : [];
      state.availablePrograms = Array.isArray(data.available_programs) ? data.available_programs : [];
      state.isProgramLocked = Boolean(data.is_program_locked);
      state.generatedAtPst = String(data.generated_at_pst || "");
    } catch (err) {
      state.error = err && err.message ? err.message : "Unable to load student monitoring directory.";
    } finally {
      state.loading = false;
      renderRoot();
    }
  }

  function getBatchOptions() {
    const opts = state.filtersOptions || {};
    const order = state.filters.batch_order === "oldest" ? "oldest" : "newest";
    let items = [];

    if (Array.isArray(opts.batches) && opts.batches.length) {
      items = opts.batches
        .map((b) => {
          if (b && typeof b === "object") {
            const val = String(
              b.cohort_key != null ? b.cohort_key : b.value != null ? b.value : b.key || ""
            ).trim();
            if (!val) return null;
            const parsed = val === "OTHER" ? parseStudentIdCohort("") : parseStudentIdCohort(val.replace(/-xxxxx$/i, "-00000"));
            const year =
              b.cohort_year != null && Number.isFinite(Number(b.cohort_year))
                ? Number(b.cohort_year)
                : parsed.cohort_year;
            const isUnclassified =
              b.is_unclassified != null ? Boolean(b.is_unclassified) : val === "OTHER" || year == null;
            const count =
              b.count != null && Number.isFinite(Number(b.count)) ? Number(b.count) : null;
            const baseLabel = String(
              b.cohort_label || b.label || (isUnclassified ? "Other / Unclassified IDs" : parsed.cohort_label)
            );
            const chipBase = isUnclassified ? "Other / Unclassified IDs" : val;
            return {
              value: val,
              label: baseLabel,
              chipLabel: chipBase,
              count,
              cohort_year: year,
              is_unclassified: isUnclassified,
            };
          }
          const val = String(b == null ? "" : b).trim();
          if (!val) return null;
          const isUnclassified = val.toUpperCase() === "OTHER";
          const parsed = isUnclassified
            ? parseStudentIdCohort("")
            : parseStudentIdCohort(val.replace(/-xxxxx$/i, "-00000"));
          return {
            value: isUnclassified ? "OTHER" : val,
            label: isUnclassified ? "Other / Unclassified IDs" : parsed.cohort_label,
            chipLabel: isUnclassified ? "Other / Unclassified IDs" : val,
            count: null,
            cohort_year: parsed.cohort_year,
            is_unclassified: isUnclassified,
          };
        })
        .filter(Boolean);
    } else {
      const map = new Map();
      (Array.isArray(state.students) ? state.students : []).forEach((st) => {
        const info = parseStudentIdCohort(st && st.student_id);
        if (!map.has(info.cohort_key)) {
          map.set(info.cohort_key, {
            value: info.cohort_key,
            label: info.cohort_label,
            chipLabel: info.is_unclassified ? "Other / Unclassified IDs" : info.cohort_key,
            count: 0,
            cohort_year: info.cohort_year,
            is_unclassified: info.is_unclassified,
          });
        }
        map.get(info.cohort_key).count += 1;
      });
      items = Array.from(map.values());
    }

    items.sort((a, b) => {
      if (a.is_unclassified !== b.is_unclassified) return a.is_unclassified ? 1 : -1;
      if (a.cohort_year != null && b.cohort_year != null && a.cohort_year !== b.cohort_year) {
        return order === "oldest" ? a.cohort_year - b.cohort_year : b.cohort_year - a.cohort_year;
      }
      return String(a.value).localeCompare(String(b.value));
    });

    return items;
  }

  function sortCohortStudents(students, sortBy) {
    const arr = Array.isArray(students) ? students.slice() : [];
    const mode = String(sortBy || "id_asc");

    function cmpIdAsc(a, b) {
      const sidA = String((a && a.student_id) || "");
      const sidB = String((b && b.student_id) || "");
      const pA = parseStudentIdCohort(sidA);
      const pB = parseStudentIdCohort(sidB);
      if (pA.is_unclassified !== pB.is_unclassified) return pA.is_unclassified ? 1 : -1;
      if (pA.cohort_year != null && pB.cohort_year != null && pA.cohort_year !== pB.cohort_year) {
        return pA.cohort_year - pB.cohort_year;
      }
      const sufA = pA.id_suffix_num != null && Number.isFinite(pA.id_suffix_num) ? pA.id_suffix_num : Infinity;
      const sufB = pB.id_suffix_num != null && Number.isFinite(pB.id_suffix_num) ? pB.id_suffix_num : Infinity;
      if (sufA !== sufB) return sufA - sufB;
      return sidA.localeCompare(sidB);
    }

    arr.sort((a, b) => {
      if (mode === "name_asc") {
        const nA = String((a && (a.full_name || a.student_name || a.student_id)) || "");
        const nB = String((b && (b.full_name || b.student_name || b.student_id)) || "");
        const cmp = nA.localeCompare(nB, undefined, { sensitivity: "base" });
        return cmp !== 0 ? cmp : cmpIdAsc(a, b);
      }
      if (mode === "cgwa_asc") {
        const cA = a && a.cgwa != null && Number.isFinite(Number(a.cgwa)) ? Number(a.cgwa) : Infinity;
        const cB = b && b.cgwa != null && Number.isFinite(Number(b.cgwa)) ? Number(b.cgwa) : Infinity;
        if (cA !== cB) return cA - cB;
        return cmpIdAsc(a, b);
      }
      if (mode === "delinquency_desc") {
        const dA = delinquencyRank(a && (a.current_delinquency_status || a.delinquency_status || a.delinquency));
        const dB = delinquencyRank(b && (b.current_delinquency_status || b.delinquency_status || b.delinquency));
        if (dA !== dB) return dB - dA;
        return cmpIdAsc(a, b);
      }
      return cmpIdAsc(a, b);
    });

    return arr;
  }

  function computeCohortCounts(students) {
    let regular = 0;
    let irregular = 0;
    (Array.isArray(students) ? students : []).forEach((st) => {
      const s = String((st && (st.current_standing || st.standing)) || "Regular")
        .trim()
        .toLowerCase();
      if (s.includes("irregular")) irregular += 1;
      else if (s === "regular") regular += 1;
    });
    return {
      total: Array.isArray(students) ? students.length : 0,
      regular,
      irregular,
    };
  }

  function buildCohortGroupsFromStudents(students) {
    const batchFilter = String(state.filters.batch || "").trim();
    const order = state.filters.batch_order === "oldest" ? "oldest" : "newest";
    const groupMap = new Map();

    (Array.isArray(students) ? students : []).forEach((st) => {
      const parsed = parseStudentIdCohort(st && st.student_id);
      if (batchFilter && parsed.cohort_key !== batchFilter) return;
      if (!groupMap.has(parsed.cohort_key)) {
        groupMap.set(parsed.cohort_key, {
          cohort_key: parsed.cohort_key,
          cohort_label: parsed.cohort_label,
          cohort_year: parsed.cohort_year,
          is_unclassified: parsed.is_unclassified,
          students: [],
        });
      }
      groupMap.get(parsed.cohort_key).students.push(st);
    });

    const groups = Array.from(groupMap.values()).map((g) => {
      const sortedStudents = sortCohortStudents(g.students, state.filters.sort_by);
      const counts = computeCohortCounts(sortedStudents);
      return Object.assign({}, g, {
        students: sortedStudents,
        student_count: counts.total,
        regular_count: counts.regular,
        irregular_count: counts.irregular,
      });
    });

    groups.sort((a, b) => {
      if (a.is_unclassified !== b.is_unclassified) return a.is_unclassified ? 1 : -1;
      if (a.cohort_year != null && b.cohort_year != null && a.cohort_year !== b.cohort_year) {
        return order === "oldest" ? a.cohort_year - b.cohort_year : b.cohort_year - a.cohort_year;
      }
      return String(a.cohort_key).localeCompare(String(b.cohort_key));
    });

    return groups;
  }

  function getDisplayCohortGroups() {
    const batchFilter = String(state.filters.batch || "").trim();
    const filterResidency = Boolean(state.filters.residency_alert);

    if (Array.isArray(state.cohortGroups)) {
      const groups = state.cohortGroups
        .map((g) => {
          if (!g || typeof g !== "object") return null;
          const rawKey = String(g.cohort_key || "").trim();
          const parsedFallback =
            rawKey && rawKey !== "OTHER"
              ? parseStudentIdCohort(rawKey.replace(/-xxxxx$/i, "-00000"))
              : parseStudentIdCohort("");
          const cohortKey = rawKey || parsedFallback.cohort_key;
          if (batchFilter && cohortKey !== batchFilter) return null;
          let rows = Array.isArray(g.students) ? g.students : [];
          if (filterResidency) {
            rows = rows.filter((s) => Boolean(s && s.residency_alert));
          }
          if (!rows.length) return null;
          const counts = computeCohortCounts(rows);
          const isUnclassified =
            g.is_unclassified != null
              ? Boolean(g.is_unclassified)
              : cohortKey === "OTHER" || parsedFallback.is_unclassified;
          const cohortYear =
            g.cohort_year != null && Number.isFinite(Number(g.cohort_year))
              ? Number(g.cohort_year)
              : parsedFallback.cohort_year;
          const cohortLabel = String(
            g.cohort_label || (isUnclassified ? "Other / Unclassified IDs" : parsedFallback.cohort_label)
          );
          return {
            cohort_key: cohortKey,
            cohort_label: cohortLabel,
            cohort_year: cohortYear,
            is_unclassified: isUnclassified,
            students: rows,
            student_count: !filterResidency && g.student_count != null ? Number(g.student_count) : counts.total,
            regular_count: !filterResidency && g.regular_count != null ? Number(g.regular_count) : counts.regular,
            irregular_count: !filterResidency && g.irregular_count != null ? Number(g.irregular_count) : counts.irregular,
          };
        })
        .filter(Boolean);

      return groups;
    }

    return buildCohortGroupsFromStudents(getFilteredDisplayStudents());
  }

  function expandAllCohorts() {
    state.collapsedCohorts = {};
    renderRoot();
  }

  function collapseAllCohorts() {
    const next = {};
    getDisplayCohortGroups().forEach((g) => {
      next[g.cohort_key] = true;
    });
    state.collapsedCohorts = next;
    renderRoot();
  }

  function getFilteredDisplayStudents() {
    const list = Array.isArray(state.students) ? state.students : [];
    if (!state.filters.residency_alert) return list;
    return list.filter((s) => Boolean(s && s.residency_alert));
  }

  function clearFilters() {
    if (state.searchTimer) {
      clearTimeout(state.searchTimer);
      state.searchTimer = null;
    }
    state.filters = Object.assign({}, DEFAULT_FILTERS);
    refresh();
  }

  function toggleKpiFilter(kpiKey) {
    if (kpiKey === "total") {
      state.filters.standing = "";
      state.filters.delinquency = "";
      state.filters.loa_status = "";
      state.filters.residency_alert = false;
      refresh();
      return;
    }
    if (kpiKey === "regular") {
      state.filters.standing = state.filters.standing === "Regular" ? "" : "Regular";
      state.filters.residency_alert = false;
      refresh();
      return;
    }
    if (kpiKey === "irregular") {
      state.filters.standing = state.filters.standing === "Irregular" ? "" : "Irregular";
      state.filters.residency_alert = false;
      refresh();
      return;
    }
    if (kpiKey === "good_standing") {
      state.filters.delinquency =
        state.filters.delinquency === "Good Standing" ? "" : "Good Standing";
      state.filters.residency_alert = false;
      refresh();
      return;
    }
    if (kpiKey === "warning") {
      state.filters.delinquency = state.filters.delinquency === "Warning" ? "" : "Warning";
      state.filters.residency_alert = false;
      refresh();
      return;
    }
    if (kpiKey === "probation") {
      state.filters.delinquency = state.filters.delinquency === "Probation" ? "" : "Probation";
      state.filters.residency_alert = false;
      refresh();
      return;
    }
    if (kpiKey === "dismissal") {
      const currLow = String(state.filters.delinquency || "").trim().toLowerCase();
      state.filters.delinquency = currLow.includes("dismiss") ? "" : OFFICIAL_DISMISSED_TIER;
      state.filters.residency_alert = false;
      refresh();
      return;
    }
    if (kpiKey === "on_loa") {
      state.filters.loa_status = state.filters.loa_status === "on_loa" ? "" : "on_loa";
      state.filters.residency_alert = false;
      refresh();
      return;
    }
    if (kpiKey === "residency_alert") {
      state.filters.residency_alert = !state.filters.residency_alert;
      renderRoot();
    }
  }

  /* ==========================================================================
     Main Directory Rendering
     ========================================================================== */
  function renderSelectOptions(items, selectedVal, placeholder) {
    const arr = Array.isArray(items) ? items : [];
    const sel = String(selectedVal || "");
    const seen = new Set();
    const opts = [`<option value="">${esc(placeholder)}</option>`];
    arr.forEach((item) => {
      const val = typeof item === "object" && item !== null ? String(item.value != null ? item.value : item.code || "") : String(item == null ? "" : item);
      const label = typeof item === "object" && item !== null ? String(item.label || val) : val;
      if (!val || seen.has(val)) return;
      seen.add(val);
      opts.push(`<option value="${esc(val)}"${sel === val ? " selected" : ""}>${esc(label)}</option>`);
    });
    if (sel && !seen.has(sel)) {
      opts.push(`<option value="${esc(sel)}" selected>${esc(sel)}</option>`);
    }
    return opts.join("");
  }

  function renderKpiStrip() {
    const k = state.kpis || {};
    const f = state.filters;
    const total = k.total_students != null ? k.total_students : (k.total_monitored != null ? k.total_monitored : state.students.length);
    const cards = [
      { key: "total", label: "Total Monitored", value: total || 0, active: !f.standing && !f.delinquency && !f.loa_status && !f.residency_alert, tone: "" },
      { key: "regular", label: "Regular", value: k.regular || 0, active: f.standing === "Regular", tone: "is-regular" },
      { key: "irregular", label: "Irregular", value: k.irregular || 0, active: f.standing === "Irregular", tone: "is-irregular" },
      { key: "good_standing", label: "Good Standing", value: k.good_standing || 0, active: f.delinquency === "Good Standing", tone: "is-good" },
      { key: "warning", label: "Warning", value: k.warning || 0, active: f.delinquency === "Warning", tone: "is-warning" },
      { key: "probation", label: "Probation", value: k.probation || 0, active: f.delinquency === "Probation", tone: "is-probation" },
      { key: "dismissal", label: OFFICIAL_DISMISSED_TIER, value: k.dismissal || 0, active: String(f.delinquency || "").toLowerCase().includes("dismiss"), tone: "is-dismissal" },
      { key: "on_loa", label: "On Approved LOA", value: k.on_loa || 0, active: f.loa_status === "on_loa", tone: "sm-kpi-loa" },
      { key: "residency_alert", label: "Residency Alert", value: k.residency_alert || 0, active: Boolean(f.residency_alert), tone: "is-residency" },
    ];
    return `<div class="sm-kpi-strip" role="group" aria-label="Student monitoring summary KPIs">
      ${cards
        .map(
          (c) => `<button type="button" class="sm-kpi-card ${c.tone}${c.active ? " is-active" : ""}" data-sm-action="kpi-filter" data-sm-kpi="${esc(c.key)}" aria-pressed="${c.active ? "true" : "false"}">
            <span class="sm-kpi-label">${esc(c.label)}</span>
            <span class="sm-kpi-value">${esc(c.value)}</span>
          </button>`
        )
        .join("")}
    </div>`;
  }

  function renderFilterBar() {
    const opts = state.filtersOptions || {};
    const f = state.filters;
    const programs = opts.programs || [];
    const yearLevels = (opts.year_levels || ["1", "2", "3", "4", "5", "6"]).map((yl) => {
      if (yl && typeof yl === "object") {
        const val = String(yl.value != null ? yl.value : yl.code || "");
        const rawLbl = yl.label != null ? yl.label : val;
        return { value: val, label: formatYearLevel(rawLbl) };
      }
      const val = String(yl == null ? "" : yl);
      return { value: val, label: formatYearLevel(val) };
    });
    const academicYears = opts.academic_years || [];
    const semesters = opts.semesters || ["1st Semester", "2nd Semester", "Midyear Term"];
    const standings = opts.standings || ["Regular", "Irregular"];
    const delinquencyTiers = opts.delinquency_tiers || [
      "Good Standing",
      "Warning",
      "Probation",
      OFFICIAL_DISMISSED_TIER,
    ];
    const batchOptions = getBatchOptions().map((b) => ({
      value: b.value,
      label: b.count != null && !/\(\d+\)\s*$/.test(b.label) ? `${b.label} (${b.count})` : b.label,
    }));

    return `<div class="sm-filter-bar">
      <div class="sm-filter-field sm-filter-search">
        <label class="sm-filter-label" for="smSearchInput">Search Student</label>
        <input type="search" id="smSearchInput" class="sm-input" placeholder="Student ID or Full Name..." value="${esc(f.search)}" data-sm-filter="search" autocomplete="off" />
      </div>
      <div class="sm-filter-field">
        <label class="sm-filter-label" for="smBatchSelect">Student ID Batch</label>
        <select id="smBatchSelect" class="sm-select" data-sm-filter="batch">
          ${renderSelectOptions(batchOptions, f.batch, "All Batches")}
        </select>
      </div>
      <div class="sm-filter-field">
        <label class="sm-filter-label" for="smProgramSelect">Program</label>
        <select id="smProgramSelect" class="sm-select" data-sm-filter="program">
          ${renderSelectOptions(programs, f.program, "All Programs")}
        </select>
      </div>
      <div class="sm-filter-field">
        <label class="sm-filter-label" for="smYearLevelSelect">Year Level</label>
        <select id="smYearLevelSelect" class="sm-select" data-sm-filter="year_level">
          ${renderSelectOptions(yearLevels, f.year_level, "All Year Levels")}
        </select>
      </div>
      <div class="sm-filter-field">
        <label class="sm-filter-label" for="smAcademicYearSelect">Academic Year</label>
        <select id="smAcademicYearSelect" class="sm-select" data-sm-filter="academic_year">
          ${renderSelectOptions(academicYears, f.academic_year, "All Academic Years")}
        </select>
      </div>
      <div class="sm-filter-field">
        <label class="sm-filter-label" for="smSemesterSelect">Semester</label>
        <select id="smSemesterSelect" class="sm-select" data-sm-filter="semester">
          ${renderSelectOptions(semesters, f.semester, "All Semesters")}
        </select>
      </div>
      <div class="sm-filter-field">
        <label class="sm-filter-label" for="smStandingSelect">Standing</label>
        <select id="smStandingSelect" class="sm-select" data-sm-filter="standing">
          ${renderSelectOptions(standings, f.standing, "All Standings")}
        </select>
      </div>
      <div class="sm-filter-field">
        <label class="sm-filter-label" for="smDelinquencySelect">Delinquency Status</label>
        <select id="smDelinquencySelect" class="sm-select" data-sm-filter="delinquency">
          ${renderSelectOptions(delinquencyTiers, f.delinquency, "All Statuses")}
        </select>
      </div>
      <div class="sm-filter-field">
        <label class="sm-filter-label" for="smLoaStatusSelect">LOA Status</label>
        <select id="smLoaStatusSelect" class="sm-select" data-sm-filter="loa_status">
          ${renderSelectOptions([
            { value: "on_loa", label: "On Approved LOA" },
            { value: "has_loa", label: "Has LOA History" },
            { value: "no_loa", label: "No LOA History" },
          ], f.loa_status, "All Students")}
        </select>
      </div>
      <div class="sm-filter-actions">
        <button type="button" class="sm-loa-filter-chip${f.loa_status === "on_loa" ? " is-active" : ""}" data-sm-action="toggle-loa-chip" aria-pressed="${f.loa_status === "on_loa" ? "true" : "false"}">On Approved LOA</button>
        <button type="button" class="sm-btn sm-btn-secondary" data-sm-action="clear-filters">Clear Filters</button>
      </div>
    </div>`;
  }

  function renderBatchChips() {
    const batches = getBatchOptions();
    const activeBatch = String(state.filters.batch || "");
    const totalCount = batches.reduce((acc, b) => acc + (b.count != null ? b.count : 0), 0);
    const hasCounts = batches.length > 0 && batches.every((b) => b.count != null);
    const allLabel = hasCounts ? `All Batches (${totalCount})` : "All Batches";

    const chips = [
      `<button type="button" class="sm-batch-chip${!activeBatch ? " is-active" : ""}" data-sm-action="select-batch" data-sm-batch="" aria-pressed="${!activeBatch ? "true" : "false"}">${esc(allLabel)}</button>`,
    ];

    batches.forEach((b) => {
      const isActive = activeBatch === b.value;
      const lbl = b.count != null ? `${b.chipLabel} (${b.count})` : b.chipLabel;
      chips.push(
        `<button type="button" class="sm-batch-chip${isActive ? " is-active" : ""}" data-sm-action="select-batch" data-sm-batch="${esc(b.value)}" aria-pressed="${isActive ? "true" : "false"}">${esc(lbl)}</button>`
      );
    });

    return `<div class="sm-batch-chips" role="group" aria-label="Filter by student ID batch">
      ${chips.join("")}
    </div>`;
  }

  function renderCohortToolbar() {
    const f = state.filters;
    const isOldest = f.batch_order === "oldest";
    const sortBy = String(f.sort_by || "id_asc");

    return `<div class="sm-cohort-toolbar">
      <div class="sm-cohort-toolbar-group" role="group" aria-label="Batch sort order">
        <span class="sm-toolbar-label">Batch Order</span>
        <button type="button" class="sm-btn sm-btn-secondary sm-btn-sm sm-cohort-order-btn${!isOldest ? " is-active" : ""}" data-sm-action="batch-order" data-sm-batch-order="newest" aria-pressed="${!isOldest ? "true" : "false"}">Newest Batch First</button>
        <button type="button" class="sm-btn sm-btn-secondary sm-btn-sm sm-cohort-order-btn${isOldest ? " is-active" : ""}" data-sm-action="batch-order" data-sm-batch-order="oldest" aria-pressed="${isOldest ? "true" : "false"}">Oldest Batch First</button>
      </div>
      <div class="sm-cohort-toolbar-group">
        <label class="sm-toolbar-label" for="smSortBySelect">Sort Within Batch</label>
        <select id="smSortBySelect" class="sm-select sm-select-sm" data-sm-action="sort-by">
          <option value="id_asc"${sortBy === "id_asc" ? " selected" : ""}>Student ID (Numeric)</option>
          <option value="name_asc"${sortBy === "name_asc" ? " selected" : ""}>Full Name</option>
          <option value="cgwa_asc"${sortBy === "cgwa_asc" ? " selected" : ""}>CGWA</option>
          <option value="delinquency_desc"${sortBy === "delinquency_desc" ? " selected" : ""}>Delinquency Status</option>
        </select>
      </div>
      <div class="sm-cohort-toolbar-group sm-cohort-toolbar-actions">
        <button type="button" class="sm-btn sm-btn-secondary sm-btn-sm" data-sm-action="expand-all-cohorts">Expand All</button>
        <button type="button" class="sm-btn sm-btn-secondary sm-btn-sm" data-sm-action="collapse-all-cohorts">Collapse All</button>
      </div>
    </div>`;
  }

  function collectStudentRemarks(st, standing, delinq, basis, resAlert, residencyLabel) {
    const out = [];
    const seen = new Set();
    function pushItem(raw) {
      const txt = String(raw == null ? "" : raw).trim();
      if (!txt) return;
      const key = txt.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push(txt);
    }

    if (st && Array.isArray(st.remarks_items) && st.remarks_items.length) {
      st.remarks_items.forEach((item) => {
        if (item && typeof item === "object") {
          pushItem(item.text || item.label || item.message || item.title || "");
        } else {
          pushItem(item);
        }
      });
      return out;
    }

    const reasons = st && Array.isArray(st.standing_reasons) ? st.standing_reasons : [];
    reasons.forEach(pushItem);

    const delLow = String(delinq || "").trim().toLowerCase();
    const isGoodStanding = !delLow || delLow.includes("good standing") || delLow === "good";
    if (!isGoodStanding && basis && basis !== "No delinquency rules triggered under current policy.") {
      pushItem(basis);
    }

    if (resAlert) {
      pushItem(residencyLabel && residencyLabel !== "—" ? `Residency Alert: ${residencyLabel}` : "Residency Alert");
    }

    return out;
  }

  function renderRosterRow(st, gIdx, idx, maxRes) {
    const sid = String(st.student_id || "");
    const fullName = String(st.full_name || st.student_name || sid || "—");
    const prog = String(st.program_code || st.program || "—");
    const yearLbl = formatYearLevel(
      st.current_year_level_label || st.current_year_level || st.year_level
    );
    const standing = String(st.current_standing || st.standing || "Regular");
    const delinq = String(st.current_delinquency_status || st.delinquency_status || st.delinquency || "Good Standing");
    const basis = String(st.delinquency_basis || "No delinquency rules triggered under current policy.");
    const residencyYears = st.residency_years != null ? Number(st.residency_years) : null;
    const residencyLabel = st.residency_label || (residencyYears != null ? `Year ${Math.max(1, Math.ceil(residencyYears))} of ${maxRes}` : "—");
    const resAlert = Boolean(st.residency_alert);
    const isOnApprovedLoa = Boolean(st.is_on_approved_loa);
    const loaExcludedYears = Number(st.loa_excluded_years || 0);
    const loaExcludedSems = Number(st.loa_excluded_semesters || 0);
    const calSpanYears = st.calendar_span_years != null ? Number(st.calendar_span_years) : null;
    const exceedsLoaAllowance = Boolean(st.exceeds_loa_allowance);
    const loaAllowanceWarning = String(st.loa_allowance_warning || "Exceeds max cumulative LOA allowance");
    const residencyBreakdownLabel = String(
      st.residency_breakdown_label ||
      (loaExcludedYears > 0
        ? `${loaExcludedYears.toFixed(1)} yr (${loaExcludedSems} ${loaExcludedSems === 1 ? "sem" : "sems"}) Approved LOA excluded${calSpanYears != null ? ` • Calendar span: ${calSpanYears.toFixed(1)} yrs` : ""}`
        : "")
    );
    const earned = st.total_units_earned != null ? st.total_units_earned : st.units_earned;
    const required = st.curriculum_required_units != null ? st.curriculum_required_units : st.required_units;
    const unitsText = required ? `${fmtUnits(earned)} / ${fmtUnits(required)}` : fmtUnits(earned);
    const cgwaText =
      st.cgwa != null && st.cgwa !== "" && Number.isFinite(Number(st.cgwa))
        ? fmtNum(st.cgwa, 2)
        : "—";
    const portalBadgeHtml = renderPortalBadge(st);
    const showPos = isIrregularOrDelinquent(st);
    const showNoticeBtn = isStudentDelinquent(st);
    const noticeCount = Number(st.delinquency_notices_count || 0);
    const noticeCountPill = noticeCount > 0
      ? `<span class="sm-notice-count-pill">Issued (${esc(noticeCount)})</span>`
      : "";
    const loaRowBadge = isOnApprovedLoa
      ? ` <span class="sm-tor-loa-badge sm-pill">On Approved LOA</span>`
      : "";

    let residencyCellHtml = "";
    if (loaExcludedYears > 0) {
      const countedText = residencyYears != null ? `${residencyYears.toFixed(1)} / ${Number(maxRes).toFixed(1)} yrs` : residencyLabel;
      const exclSub = `${loaExcludedYears.toFixed(1)} yr LOA excl.`;
      residencyCellHtml = `<div class="sm-residency-wrap" tabindex="0" role="button" aria-expanded="false" aria-label="View residency breakdown for ${esc(fullName)}" data-sm-action="toggle-residency-popover">
          <div class="sm-cell-main">${esc(residencyLabel)}</div>
          <div class="sm-residency-sub">${esc(exclSub)}</div>
          <div class="sm-residency-popover" role="tooltip">
            <div><strong>Counted Residency:</strong> ${esc(countedText)}</div>
            <div>${esc(residencyBreakdownLabel)}</div>
            ${exceedsLoaAllowance ? `<div class="sm-loa-warning-badge">${esc(loaAllowanceWarning)}</div>` : ""}
          </div>
        </div>
        ${resAlert ? `<span class="sm-pill is-residency">Residency Alert</span>` : ""}
        ${exceedsLoaAllowance ? `<span class="sm-loa-warning-badge" title="${esc(loaAllowanceWarning)}">LOA Limit Exceeded</span>` : ""}`;
    } else {
      residencyCellHtml = `<div class="sm-cell-main">${esc(residencyLabel)}</div>
        ${resAlert ? `<span class="sm-pill is-residency">Residency Alert</span>` : ""}
        ${exceedsLoaAllowance ? `<span class="sm-loa-warning-badge" title="${esc(loaAllowanceWarning)}">LOA Limit Exceeded</span>` : ""}`;
    }

    const remarkItems = collectStudentRemarks(st, standing, delinq, basis, resAlert, residencyLabel);
    let remarksHtml = "";
    if (!remarkItems.length) {
      const standLow = standing.trim().toLowerCase();
      const delLow = delinq.trim().toLowerCase();
      const cleanLabel =
        standLow === "regular" && (delLow.includes("good standing") || delLow === "good")
          ? "Regular • Good Standing"
          : "No active issues";
      remarksHtml = `<span class="sm-cell-sub sm-remarks-muted">${esc(cleanLabel)}</span>`;
    } else {
      const joinedLen = remarkItems.join(" ").length;
      const needsClamp = remarkItems.length > 2 || joinedLen > 90;
      const isExpanded = Boolean(state.expandedRemarks[sid]);
      const wrapCls = needsClamp
        ? isExpanded
          ? "sm-remark-chips sm-remarks-expanded"
          : "sm-remark-chips sm-remarks-clamped"
        : "sm-remark-chips";
      const chipsHtml = remarkItems
        .map((item) => `<span class="sm-remark-chip">${esc(item)}</span>`)
        .join("");
      const toggleHtml = needsClamp
        ? `<button type="button" class="sm-remark-toggle-btn" data-sm-action="toggle-remark" data-sm-student-id="${esc(sid)}" aria-expanded="${isExpanded ? "true" : "false"}">${isExpanded ? "Show less" : "Show more"}</button>`
        : "";
      remarksHtml = `<div class="${wrapCls}">${chipsHtml}</div>${toggleHtml}`;
    }

    return `<tr>
      <td class="sm-cell-nowrap">
        <div class="sm-roster-id-cell">
          <strong>${esc(sid)}</strong>
          ${portalBadgeHtml}
        </div>
      </td>
      <td>${esc(fullName)}${loaRowBadge}</td>
      <td>
        <div class="sm-cell-main">${esc(prog)}</div>
        <div class="sm-cell-sub">${esc(yearLbl)}</div>
      </td>
      <td>
        <span class="${standingPillClass(standing)}">${esc(standing)}</span>
      </td>
      <td class="sm-col-delinq">
        <div class="sm-delinq-cell">
          <span class="${delinquencyPillClass(delinq)}">${esc(delinq)}</span>
          <button type="button" class="sm-basis-info-btn" data-sm-action="toggle-basis-popover" data-sm-basis="${esc(basis)}" data-sm-delinq="${esc(delinq)}" data-sm-student-name="${esc(fullName)}" aria-label="View calculation basis for ${esc(fullName)}" aria-expanded="false" aria-haspopup="dialog" title="View calculation basis">&#9432;</button>
        </div>
      </td>
      <td class="sm-cell-nowrap">${residencyCellHtml}</td>
      <td class="sm-cell-nowrap">${esc(unitsText)}</td>
      <td class="sm-cell-nowrap"><strong>${esc(cgwaText)}</strong></td>
      <td class="sm-col-remarks">${remarksHtml}</td>
      <td class="sm-cell-nowrap">
        <div class="sm-row-actions">
          <button type="button" class="sm-btn sm-btn-primary sm-btn-sm" data-sm-action="view-tor" data-sm-student-id="${esc(sid)}">View TOR</button>
          ${showPos ? `<button type="button" class="sm-btn sm-btn-pos sm-btn-sm" data-sm-action="handoff-pos" data-sm-student-id="${esc(sid)}">Plan of Study</button>` : ""}
          ${showNoticeBtn ? `<button type="button" class="sm-btn sm-btn-notice sm-btn-sm" data-sm-action="open-delinq-notice" data-sm-student-id="${esc(sid)}">Issue Notice of Scholastic Delinquency</button>` : ""}
          ${noticeCountPill}
        </div>
      </td>
    </tr>`;
  }

  function renderRosterTable() {
    if (state.loading) {
      return `<div class="sm-state-box">Loading student monitoring roster...</div>`;
    }
    if (state.error) {
      return `<div class="sm-state-box is-error">
        <strong>Unable to load student monitoring data.</strong>
        <p>${esc(state.error)}</p>
        <button type="button" class="sm-btn sm-btn-primary" data-sm-action="refresh">Retry</button>
      </div>`;
    }

    const groups = getDisplayCohortGroups();
    if (!groups.length) {
      return `<div class="sm-state-box">
        <strong>No matching students found.</strong>
        <p>Try adjusting or clearing your search and filter criteria.</p>
      </div>`;
    }

    const maxRes = (state.policy && Number(state.policy.max_residency_years)) || 6;

    return groups
      .map((group, gIdx) => {
        const cohortKey = group.cohort_key;
        const isCollapsed = Boolean(state.collapsedCohorts[cohortKey]);
        const count = group.student_count != null ? group.student_count : group.students.length;
        const reg = group.regular_count != null ? group.regular_count : 0;
        const irreg = group.irregular_count != null ? group.irregular_count : 0;
        const summaryText = `${count} ${count === 1 ? "student" : "students"} • ${reg} Regular • ${irreg} Irregular`;
        const bodyRows = group.students
          .map((st, idx) => renderRosterRow(st, gIdx, idx, maxRes))
          .join("");

        return `<section class="sm-cohort-group${isCollapsed ? " is-collapsed" : ""}" data-sm-cohort-key="${esc(cohortKey)}">
          <button type="button" class="sm-cohort-header" data-sm-action="toggle-cohort" data-sm-cohort-key="${esc(cohortKey)}" aria-expanded="${isCollapsed ? "false" : "true"}">
            <span class="sm-cohort-chevron" aria-hidden="true">${isCollapsed ? "▸" : "▾"}</span>
            <span class="sm-cohort-title">${esc(group.cohort_label)}</span>
            <span class="sm-cohort-summary">${esc(summaryText)}</span>
          </button>
          <div class="sm-cohort-body"${isCollapsed ? " hidden" : ""}>
            <div class="sm-table-wrap">
              <table class="sm-table sm-table-roster">
                <thead>
                  <tr>
                    <th>Student ID</th>
                    <th>Full Name</th>
                    <th>Program / Year</th>
                    <th>Standing</th>
                    <th class="sm-col-delinq">Delinquency Status</th>
                    <th>Residency</th>
                    <th>Units Earned / Req</th>
                    <th>CGWA</th>
                    <th class="sm-col-remarks">Remarks</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>${bodyRows}</tbody>
              </table>
            </div>
          </div>
        </section>`;
      })
      .join("");
  }

  function renderRoot() {
    const doc = getDoc();
    if (!doc) return;
    const root = doc.getElementById(ROOT_ID);
    if (!root) return;

    ensureStudentMgmtStyles();
    hideBasisPopover();

    const activeEl = doc.activeElement;
    const restoreSearchFocus = Boolean(activeEl && activeEl.id === "smSearchInput");
    const selStart = restoreSearchFocus && typeof activeEl.selectionStart === "number" ? activeEl.selectionStart : null;
    const selEnd = restoreSearchFocus && typeof activeEl.selectionEnd === "number" ? activeEl.selectionEnd : null;

    const policyLabel = state.canEditPolicy ? "Configure Policy" : "View Policy";
    const scopeText = state.scopeLabel || "Academic Monitoring";

    root.innerHTML = `<div class="sm-root">
      <div class="sm-header-card">
        <div class="sm-header-info">
          <div class="sm-header-title-row">
            <h2 class="sm-title">Student Monitoring &amp; Unofficial TOR</h2>
            <span class="sm-scope-badge">${esc(scopeText)}</span>
          </div>
          ${state.generatedAtPst ? `<div class="sm-header-sub">Last updated: ${esc(state.generatedAtPst)}</div>` : `<div class="sm-header-sub">Internal academic standing, delinquency monitoring, and unofficial transcript review.</div>`}
        </div>
        <div class="sm-header-actions">
          ${state.canManageStudents ? `<button type="button" class="sm-btn sm-btn-add-student" data-sm-action="open-add-student">+ Add Student</button>` : ""}
          <button type="button" class="sm-btn sm-btn-secondary" data-sm-action="refresh"${state.loading ? " disabled" : ""}>Refresh</button>
          <button type="button" class="sm-btn sm-btn-secondary" data-sm-action="open-policy">${esc(policyLabel)}</button>
          ${state.canExportSummary ? `<button type="button" class="sm-btn sm-btn-xlsx" data-sm-action="export-summary">Export Summary (.xlsx)</button><button type="button" class="sm-btn sm-btn-pdf" data-sm-action="export-summary-pdf">Export Summary (.pdf)</button>` : ""}
        </div>
      </div>

      ${renderKpiStrip()}
      ${renderFilterBar()}
      ${renderBatchChips()}
      ${renderCohortToolbar()}
      ${renderRosterTable()}
    </div>`;

    if (restoreSearchFocus) {
      const nextInput = doc.getElementById("smSearchInput");
      if (nextInput) {
        nextInput.focus();
        if (selStart != null && typeof nextInput.setSelectionRange === "function") {
          try {
            nextInput.setSelectionRange(selStart, selEnd != null ? selEnd : selStart);
          } catch (_) {}
        }
      }
    }
  }

  function handleRootClick(e) {
    const target = e.target && e.target.closest ? e.target.closest("[data-sm-action]") : null;
    if (!target) return;
    const action = target.getAttribute("data-sm-action");
    if (action === "toggle-residency-popover") {
      if (typeof e.stopPropagation === "function") e.stopPropagation();
      const willOpen = !target.classList.contains("is-open");
      closeAllResidencyPopovers(willOpen ? target : null);
      target.classList.toggle("is-open", willOpen);
      target.setAttribute("aria-expanded", willOpen ? "true" : "false");
      return;
    } else if (action === "toggle-loa-chip") {
      state.filters.loa_status = state.filters.loa_status === "on_loa" ? "" : "on_loa";
      state.filters.residency_alert = false;
      refresh();
      return;
    } else if (action === "toggle-basis-popover") {
      if (typeof e.stopPropagation === "function") e.stopPropagation();
      if (
        state.basisPopoverEl &&
        state.basisPopoverTrigger === target &&
        state.basisPopoverPinned
      ) {
        hideBasisPopover();
      } else {
        showBasisPopover(target, { pinned: true });
      }
      return;
    } else if (action === "open-add-student") {
      openAddStudentModal();
    } else if (action === "refresh") {
      refresh();
    } else if (action === "open-policy") {
      openPolicyModal();
    } else if (action === "export-summary") {
      exportSummaryXlsx();
    } else if (action === "export-summary-pdf") {
      exportSummaryPdf();
    } else if (action === "clear-filters") {
      clearFilters();
    } else if (action === "select-batch") {
      const nextBatch = target.getAttribute("data-sm-batch") || "";
      state.filters.batch = nextBatch && state.filters.batch === nextBatch ? "" : nextBatch;
      refresh();
    } else if (action === "batch-order") {
      const nextOrder = target.getAttribute("data-sm-batch-order") === "oldest" ? "oldest" : "newest";
      if (state.filters.batch_order !== nextOrder) {
        state.filters.batch_order = nextOrder;
        refresh();
      }
    } else if (action === "expand-all-cohorts") {
      expandAllCohorts();
    } else if (action === "collapse-all-cohorts") {
      collapseAllCohorts();
    } else if (action === "toggle-cohort") {
      const key = target.getAttribute("data-sm-cohort-key") || "";
      if (key) {
        state.collapsedCohorts[key] = !state.collapsedCohorts[key];
        renderRoot();
      }
    } else if (action === "toggle-remark") {
      const sid = target.getAttribute("data-sm-student-id") || "";
      if (sid) {
        state.expandedRemarks[sid] = !state.expandedRemarks[sid];
        renderRoot();
      }
    } else if (action === "kpi-filter") {
      toggleKpiFilter(target.getAttribute("data-sm-kpi") || "");
    } else if (action === "view-tor") {
      openTorModal(target.getAttribute("data-sm-student-id") || "");
    } else if (action === "open-delinq-notice") {
      openNoticeModal(target.getAttribute("data-sm-student-id") || "");
    } else if (action === "handoff-pos") {
      const sid = target.getAttribute("data-sm-student-id") || "";
      const row = state.students.find((s) => String(s.student_id || "") === sid);
      if (row && row.plan_of_study_handoff) {
        handoffToPlanOfStudy(row.plan_of_study_handoff);
      } else {
        handoffToPlanOfStudy(sid);
      }
    }
  }

  function handleRootChange(e) {
    const target = e.target;
    if (!target || !target.getAttribute) return;
    if (target.getAttribute("data-sm-action") === "sort-by") {
      state.filters.sort_by = target.value || "id_asc";
      refresh();
      return;
    }
    const key = target.getAttribute("data-sm-filter");
    if (!key || key === "search") return;
    state.filters[key] = target.value || "";
    refresh();
  }

  function handleRootInput(e) {
    const target = e.target;
    if (!target || !target.getAttribute) return;
    if (target.getAttribute("data-sm-filter") !== "search") return;
    state.filters.search = target.value || "";
    if (state.searchTimer) clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(() => {
      state.searchTimer = null;
      refresh();
    }, 250);
  }

  function handleRootMouseOver(e) {
    if (state.basisPopoverPinned) return;
    const btn = findClosest(e && e.target, ".sm-basis-info-btn");
    if (!btn) return;
    if (e && e.relatedTarget && nodeContains(btn, e.relatedTarget)) return;
    clearBasisPopoverCloseTimer();
    if (state.basisPopoverTrigger !== btn || !state.basisPopoverEl) {
      showBasisPopover(btn, { pinned: false });
    }
  }

  function handleRootMouseOut(e) {
    if (state.basisPopoverPinned) return;
    const btn = findClosest(e && e.target, ".sm-basis-info-btn");
    if (!btn) return;
    const rel = e && e.relatedTarget;
    if (nodeContains(btn, rel) || nodeContains(state.basisPopoverEl, rel)) return;
    scheduleBasisPopoverHide(120);
  }

  function handleRootFocusIn(e) {
    if (state.basisPopoverPinned) return;
    const btn = findClosest(e && e.target, ".sm-basis-info-btn");
    if (!btn) return;
    clearBasisPopoverCloseTimer();
    showBasisPopover(btn, { pinned: false });
  }

  function handleRootFocusOut(e) {
    if (state.basisPopoverPinned) return;
    const btn = findClosest(e && e.target, ".sm-basis-info-btn");
    if (!btn) return;
    const rel = e && e.relatedTarget;
    if (nodeContains(btn, rel) || nodeContains(state.basisPopoverEl, rel)) return;
    scheduleBasisPopoverHide(80);
  }

  function bindRootEvents() {
    if (state.rootDelegated) return;
    const doc = getDoc();
    if (!doc) return;
    const root = doc.getElementById(ROOT_ID);
    if (!root) return;
    root.addEventListener("click", handleRootClick);
    root.addEventListener("change", handleRootChange);
    root.addEventListener("input", handleRootInput);
    root.addEventListener("mouseover", handleRootMouseOver);
    root.addEventListener("mouseout", handleRootMouseOut);
    root.addEventListener("focusin", handleRootFocusIn);
    root.addEventListener("focusout", handleRootFocusOut);
    bindPopoverListeners();
    state.rootDelegated = true;
  }

  /* ==========================================================================
     Unofficial TOR Modal (Portal-mounted on document.body)
     ========================================================================== */
  const ALLOWED_MANUAL_GRADES = [
    "1.00", "1.25", "1.50", "1.75", "2.00", "2.25",
    "2.50", "2.75", "3.00", "5.00", "INC", "DRP",
  ];
  const MANUAL_AY_OPTIONS = [
    "2021-2022", "2022-2023", "2023-2024", "2024-2025",
    "2025-2026", "2026-2027", "2027-2028",
  ];
  const MANUAL_SEMESTERS = ["1st Semester", "2nd Semester", "Midyear Term"];
  const MANUAL_VERIFICATION_OPTIONS = ["Faculty Encoded", "Verified"];

  function resetManualFormState() {
    state.manualFormOpen = false;
    state.manualEditEntryId = null;
    state.manualFormMode = "curriculum";
    state.manualFormSaving = false;
    state.manualFormError = "";
    state.manualFormDraft = null;
    state.curriculumCatalogLoading = false;
    state.curriculumSearchQuery = "";
  }

  function createDefaultManualDraft(tor) {
    return {
      course_code: "",
      course_title: "",
      units: "",
      program_code: String((tor && tor.program_code) || "").trim(),
      prescribed_year_level: "",
      prescribed_semester: "",
      academic_year: String((state.filters && state.filters.academic_year) || "").trim(),
      semester: String((state.filters && state.filters.semester) || "1st Semester").trim() || "1st Semester",
      transmuted_grade: "",
      afg: "",
      afg_rounded: "",
      source_institution: "",
      instructor_name: "",
      verification_status: "Faculty Encoded",
      notes: "",
    };
  }

  function getActiveTorProgram() {
    const tor = state.torData;
    const raw = (tor && (tor.program_code || tor.program)) || "ALL";
    return String(raw).trim().toUpperCase() || "ALL";
  }

  function findManualEntryById(entryId) {
    const targetId = String(entryId || "").trim();
    if (!targetId || !state.torData || !Array.isArray(state.torData.terms)) return null;
    for (let i = 0; i < state.torData.terms.length; i += 1) {
      const term = state.torData.terms[i];
      const enrollments = term && Array.isArray(term.enrollments) ? term.enrollments : [];
      for (let j = 0; j < enrollments.length; j += 1) {
        const enr = enrollments[j];
        if (enr && enr.is_manual && String(enr.entry_id || "") === targetId) {
          return enr;
        }
      }
    }
    return null;
  }

  function syncManualDraftFromDom() {
    const doc = getDoc();
    if (!doc) return;
    if (!state.manualFormDraft) {
      state.manualFormDraft = createDefaultManualDraft(state.torData);
    }
    const d = state.manualFormDraft;
    const map = {
      smManualCourseCode: "course_code",
      smManualCourseTitle: "course_title",
      smManualUnits: "units",
      smManualAcademicYear: "academic_year",
      smManualSemester: "semester",
      smManualTransmutedGrade: "transmuted_grade",
      smManualAfg: "afg",
      smManualAfgRounded: "afg_rounded",
      smManualSourceInstitution: "source_institution",
      smManualInstructorName: "instructor_name",
      smManualVerificationStatus: "verification_status",
      smManualNotes: "notes",
    };
    Object.keys(map).forEach((id) => {
      const el = doc.getElementById(id);
      if (el) {
        d[map[id]] = el.value != null ? String(el.value) : "";
      }
    });
  }

  function renderCurriculumResultsHtml() {
    const prog = getActiveTorProgram();
    if (state.curriculumCatalogLoading) {
      return `<div class="sm-cell-sub">Loading active curriculum catalog for ${esc(prog)}...</div>`;
    }
    const catalog = Array.isArray(state.curriculumCatalogByProg[prog])
      ? state.curriculumCatalogByProg[prog]
      : null;
    if (!catalog) {
      return `<div class="sm-cell-sub">Catalog not loaded yet.</div>`;
    }
    const q = String(state.curriculumSearchQuery || "").trim().toLowerCase();
    const matches = q
      ? catalog.filter((c) => {
          const code = String((c && c.course_code) || "").toLowerCase();
          const title = String((c && c.course_title) || "").toLowerCase();
          return code.includes(q) || title.includes(q);
        })
      : catalog;
    if (!matches.length) {
      return `<div class="sm-cell-sub">No matching curriculum courses found${q ? ` for "${esc(state.curriculumSearchQuery)}"` : ""}. Try Custom / Transferred / Elective mode.</div>`;
    }
    const limit = 60;
    const shown = matches.slice(0, limit);
    const itemsHtml = shown
      .map((c) => {
        const code = String(c.course_code || "").trim();
        const title = String(c.course_title || "").trim();
        const units = c.units != null ? String(c.units) : "";
        const yl = c.year_level != null ? formatYearLevel(c.year_level) : "";
        const pSem = String(c.semester || "").trim();
        const pCode = String(c.program_code || prog).trim();
        const metaParts = [];
        if (units) metaParts.push(`${fmtUnits(units)}u`);
        if (yl && yl !== "—") metaParts.push(yl);
        if (pSem) metaParts.push(pSem);
        return `<button type="button" class="sm-curriculum-item" data-sm-tor-action="pick-curriculum-course" data-sm-course-code="${esc(code)}" data-sm-course-title="${esc(title)}" data-sm-units="${esc(units)}" data-sm-year-level="${esc(yl !== "—" ? yl : "")}" data-sm-prescribed-sem="${esc(pSem)}" data-sm-prog-code="${esc(pCode)}">
          <span class="sm-curriculum-item-main"><strong>${esc(code)}</strong> — ${esc(title)}</span>
          <span class="sm-cell-sub">${esc(metaParts.join(" • "))}</span>
        </button>`;
      })
      .join("");
    const extraNote =
      matches.length > limit
        ? `<div class="sm-cell-sub">Showing first ${limit} of ${matches.length} courses. Narrow your search to filter further.</div>`
        : "";
    return itemsHtml + extraNote;
  }

  function updateCurriculumResultsDom() {
    const doc = getDoc();
    if (!doc) return;
    const container = doc.getElementById("smManualCurriculumResults");
    if (container) {
      container.innerHTML = renderCurriculumResultsHtml();
    }
  }

  async function loadCurriculumCatalog(programCode) {
    const prog = String(programCode || getActiveTorProgram()).trim().toUpperCase() || "ALL";
    if (Array.isArray(state.curriculumCatalogByProg[prog])) {
      updateCurriculumResultsDom();
      return state.curriculumCatalogByProg[prog];
    }
    state.curriculumCatalogLoading = true;
    updateCurriculumResultsDom();
    try {
      const res = await fetch(
        `/api/student-monitoring/curriculum-courses?program=${encodeURIComponent(prog)}`,
        {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store",
          headers: { Accept: "application/json" },
        }
      );
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && (data.error || data.message)) || `Failed to load curriculum courses (HTTP ${res.status})`);
      }
      state.curriculumCatalogByProg[prog] = Array.isArray(data.courses) ? data.courses : [];
    } catch (err) {
      state.curriculumCatalogByProg[prog] = [];
      state.manualFormError = err && err.message ? err.message : "Unable to load curriculum course catalog.";
      if (state.manualFormOpen && state.torModalEl) renderTorModal();
    } finally {
      state.curriculumCatalogLoading = false;
      updateCurriculumResultsDom();
    }
    return state.curriculumCatalogByProg[prog];
  }

  function scrollToManualForm() {
    const doc = getDoc();
    if (!doc) return;
    const card = doc.getElementById("smManualFormCard");
    if (card && typeof card.scrollIntoView === "function") {
      try {
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } catch (_) {}
    }
  }

  function openAddGradeForm(prefill) {
    const tor = state.torData;
    if (!tor || !tor.can_manage_manual_grades) return;
    state.manualFormOpen = true;
    state.manualEditEntryId = null;
    state.manualFormMode = "curriculum";
    state.manualFormSaving = false;
    state.manualFormError = "";
    state.curriculumSearchQuery = "";
    const draft = createDefaultManualDraft(tor);
    if (prefill && typeof prefill === "object") {
      if (prefill.academic_year != null && String(prefill.academic_year).trim() !== "") {
        draft.academic_year = String(prefill.academic_year).trim();
      }
      if (prefill.semester != null && String(prefill.semester).trim() !== "") {
        draft.semester = String(prefill.semester).trim();
      }
    }
    state.manualFormDraft = draft;
    renderTorModal();
    loadCurriculumCatalog(getActiveTorProgram());
    scrollToManualForm();
  }

  function openEditGradeForm(entryId) {
    const tor = state.torData;
    if (!tor || !tor.can_manage_manual_grades) return;
    const entry = findManualEntryById(entryId);
    if (!entry) {
      toast("Manual grade entry could not be found.", "warning");
      return;
    }
    const rawGrade = entry.transmuted_grade != null ? String(entry.transmuted_grade).trim() : "";
    const normGrade = rawGrade && /^-?\d+(?:\.\d+)?$/.test(rawGrade) ? Number(rawGrade).toFixed(2) : rawGrade.toUpperCase();
    state.manualFormOpen = true;
    state.manualEditEntryId = String(entry.entry_id);
    state.manualFormMode = entry.source_mode === "custom" ? "custom" : "curriculum";
    state.manualFormSaving = false;
    state.manualFormError = "";
    state.curriculumSearchQuery = "";
    state.manualFormDraft = {
      course_code: String(entry.course_code || ""),
      course_title: String(entry.course_title || ""),
      units: entry.units != null ? String(entry.units) : "",
      program_code: String(entry.program_code || (tor && tor.program_code) || ""),
      prescribed_year_level: String(entry.prescribed_year_level || ""),
      prescribed_semester: String(entry.prescribed_semester || ""),
      academic_year: String(entry.academic_year || ""),
      semester: String(entry.semester || "1st Semester"),
      transmuted_grade: normGrade,
      afg: entry.afg != null ? String(entry.afg) : "",
      afg_rounded: entry.afg_rounded != null ? String(entry.afg_rounded) : "",
      source_institution: String(entry.source_institution || ""),
      instructor_name: String(entry.instructor_name || entry.instructor || ""),
      verification_status: String(entry.verification_status || "Faculty Encoded"),
      notes: String(entry.notes || ""),
    };
    renderTorModal();
    if (state.manualFormMode === "curriculum") {
      loadCurriculumCatalog(getActiveTorProgram());
    }
    scrollToManualForm();
  }

  function renderManualGradeFormCard(tor) {
    if (!state.manualFormOpen || !tor || !tor.can_manage_manual_grades) return "";
    const d = state.manualFormDraft || createDefaultManualDraft(tor);
    const isEdit = Boolean(state.manualEditEntryId);
    const isCurr = state.manualFormMode !== "custom";
    const disabledAttr = state.manualFormSaving ? " disabled" : "";
    const prescribedParts = [];
    if (d.prescribed_year_level) prescribedParts.push(formatYearLevel(d.prescribed_year_level));
    if (d.prescribed_semester) prescribedParts.push(d.prescribed_semester);
    const prescribedText = prescribedParts.join(" • ");

    const ayDatalist = MANUAL_AY_OPTIONS.map((y) => `<option value="${esc(y)}"></option>`).join("");
    const semOpts = MANUAL_SEMESTERS.map(
      (s) => `<option value="${esc(s)}"${d.semester === s ? " selected" : ""}>${esc(s)}</option>`
    ).join("");
    const gradeOpts = [`<option value="">Select grade...</option>`]
      .concat(
        ALLOWED_MANUAL_GRADES.map(
          (g) => `<option value="${esc(g)}"${String(d.transmuted_grade) === g ? " selected" : ""}>${esc(g)}</option>`
        )
      )
      .join("");
    const verOpts = MANUAL_VERIFICATION_OPTIONS.map(
      (v) => `<option value="${esc(v)}"${(d.verification_status || "Faculty Encoded") === v ? " selected" : ""}>${esc(v)}</option>`
    ).join("");

    const modeSectionHtml = isCurr
      ? `<div class="sm-curriculum-picker">
          <div class="sm-manual-field">
            <label class="sm-filter-label" for="smManualCurriculumSearch">Search Active Curriculum Course (${esc(getActiveTorProgram())})</label>
            <input id="smManualCurriculumSearch" type="search" class="sm-input" placeholder="Search by course code or title..." value="${esc(state.curriculumSearchQuery)}" autocomplete="off"${disabledAttr} />
          </div>
          <div id="smManualCurriculumResults" class="sm-curriculum-results">${renderCurriculumResultsHtml()}</div>
          ${prescribedText ? `<div class="sm-cell-sub">Prescribed Placement: <strong>${esc(prescribedText)}</strong></div>` : ""}
        </div>`
      : "";

    const courseFieldsReadonly = isCurr ? " readonly" : "";

    return `<div id="smManualFormCard" class="sm-manual-form-card" role="region" aria-label="${isEdit ? "Edit Manual / External Grade" : "Add Grade / External Course"}">
      <div class="sm-manual-form-head">
        <div>
          <h4 class="sm-manual-form-title">${isEdit ? "Edit Manual / External Grade" : "Add Grade / External Course"}</h4>
          <div class="sm-cell-sub">Stored separately from Consolidated Class Records. Automatically updates standing, GWA, and Plan of Study handoff.</div>
        </div>
        <button type="button" class="sm-btn-icon-close" data-sm-tor-action="cancel-manual-grade" aria-label="Cancel manual grade form"${disabledAttr}>&times;</button>
      </div>

      <div class="sm-manual-mode-tabs" role="tablist" aria-label="Course entry mode">
        <button type="button" class="sm-manual-mode-tab${isCurr ? " is-active" : ""}" role="tab" aria-selected="${isCurr ? "true" : "false"}" data-sm-tor-action="manual-mode-curriculum"${disabledAttr}>From Active Curriculum</button>
        <button type="button" class="sm-manual-mode-tab${!isCurr ? " is-active" : ""}" role="tab" aria-selected="${!isCurr ? "true" : "false"}" data-sm-tor-action="manual-mode-custom"${disabledAttr}>Custom / Transferred / Elective</button>
      </div>

      ${modeSectionHtml}

      ${state.manualFormError ? `<div class="sm-manual-error" role="alert">${esc(state.manualFormError)}</div>` : ""}

      <div class="sm-manual-grid">
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualCourseCode">Course Code *</label>
          <input id="smManualCourseCode" type="text" class="sm-input" placeholder="e.g. MATH 111" value="${esc(d.course_code)}"${courseFieldsReadonly}${disabledAttr} />
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualCourseTitle">Course Title *</label>
          <input id="smManualCourseTitle" type="text" class="sm-input" placeholder="e.g. Calculus 1" value="${esc(d.course_title)}"${courseFieldsReadonly}${disabledAttr} />
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualUnits">Units *</label>
          <input id="smManualUnits" type="number" step="0.5" min="0.5" max="15" class="sm-input" placeholder="3.0" value="${esc(d.units)}"${courseFieldsReadonly}${disabledAttr} />
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualAcademicYear">Academic Year *</label>
          <input id="smManualAcademicYear" type="text" list="smManualAyList" class="sm-input" placeholder="e.g. 2024-2025" value="${esc(d.academic_year)}" autocomplete="off"${disabledAttr} />
          <datalist id="smManualAyList">${ayDatalist}</datalist>
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualSemester">Semester *</label>
          <select id="smManualSemester" class="sm-select"${disabledAttr}>${semOpts}</select>
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualTransmutedGrade">Transmuted Grade *</label>
          <select id="smManualTransmutedGrade" class="sm-select"${disabledAttr}>${gradeOpts}</select>
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualAfg">AFG (Optional)</label>
          <input id="smManualAfg" type="number" step="0.01" min="0" max="100" class="sm-input" placeholder="e.g. 88.6" value="${esc(d.afg)}"${disabledAttr} />
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualAfgRounded">AFG Rounded (Auto)</label>
          <input id="smManualAfgRounded" type="number" step="1" min="0" max="100" class="sm-input" placeholder="Auto-rounded" value="${esc(d.afg_rounded)}"${disabledAttr} />
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualSourceInstitution">Source Institution (Optional)</label>
          <input id="smManualSourceInstitution" type="text" class="sm-input" placeholder="e.g. Previous University / Campus" value="${esc(d.source_institution)}"${disabledAttr} />
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualInstructorName">Instructor Name (Optional)</label>
          <input id="smManualInstructorName" type="text" class="sm-input" placeholder="e.g. Prof. Juan Dela Cruz" value="${esc(d.instructor_name)}"${disabledAttr} />
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smManualVerificationStatus">Verification Status</label>
          <select id="smManualVerificationStatus" class="sm-select"${disabledAttr}>${verOpts}</select>
        </div>
        <div class="sm-manual-field sm-manual-field-full">
          <label class="sm-filter-label" for="smManualNotes">Notes / Reference (Optional)</label>
          <textarea id="smManualNotes" rows="2" class="sm-input" placeholder="e.g. Credited via transferee evaluation form, TOR ref #, or historical term note..."${disabledAttr}>${esc(d.notes)}</textarea>
        </div>
      </div>

      <div class="sm-manual-actions">
        <button type="button" class="sm-btn sm-btn-secondary sm-btn-sm" data-sm-tor-action="cancel-manual-grade"${disabledAttr}>Cancel</button>
        <button type="button" class="sm-btn sm-btn-primary sm-btn-sm" data-sm-tor-action="save-manual-grade"${disabledAttr}>${state.manualFormSaving ? "Saving..." : (isEdit ? "Update Grade" : "Save Grade")}</button>
      </div>
    </div>`;
  }

  async function saveManualGrade() {
    const tor = state.torData;
    const sid = tor && tor.student_id ? String(tor.student_id).trim() : "";
    if (!tor || !tor.can_manage_manual_grades || !sid || state.manualFormSaving) return;

    syncManualDraftFromDom();
    const d = state.manualFormDraft || {};
    const courseCode = String(d.course_code || "").trim();
    const courseTitle = String(d.course_title || "").trim();
    const unitsNum = d.units === "" ? NaN : Number(d.units);
    const academicYear = String(d.academic_year || "").trim();
    const semester = String(d.semester || "").trim();
    const grade = String(d.transmuted_grade || "").trim();

    if (!courseCode) {
      state.manualFormError = state.manualFormMode === "curriculum"
        ? "Please select a course from the active curriculum list."
        : "Course Code is required.";
      renderTorModal();
      return;
    }
    if (!courseTitle) {
      state.manualFormError = "Course Title is required.";
      renderTorModal();
      return;
    }
    if (!Number.isFinite(unitsNum) || unitsNum <= 0) {
      state.manualFormError = "Units must be a positive number.";
      renderTorModal();
      return;
    }
    if (!academicYear) {
      state.manualFormError = "Academic Year is required (e.g. 2024-2025).";
      renderTorModal();
      return;
    }
    if (!MANUAL_SEMESTERS.includes(semester)) {
      state.manualFormError = "Please select a valid Semester.";
      renderTorModal();
      return;
    }
    if (!ALLOWED_MANUAL_GRADES.includes(grade)) {
      state.manualFormError = "Please select a valid Transmuted Grade.";
      renderTorModal();
      return;
    }

    let afgVal = null;
    if (String(d.afg || "").trim() !== "") {
      const parsedAfg = Number(d.afg);
      if (!Number.isFinite(parsedAfg) || parsedAfg < 0 || parsedAfg > 100) {
        state.manualFormError = "AFG must be a number between 0 and 100.";
        renderTorModal();
        return;
      }
      afgVal = parsedAfg;
    }

    let afgRoundedVal = null;
    if (String(d.afg_rounded || "").trim() !== "") {
      const parsedRounded = Number(d.afg_rounded);
      if (!Number.isFinite(parsedRounded) || parsedRounded < 0 || parsedRounded > 100) {
        state.manualFormError = "AFG Rounded must be a number between 0 and 100.";
        renderTorModal();
        return;
      }
      afgRoundedVal = Math.round(parsedRounded);
    } else if (afgVal !== null) {
      afgRoundedVal = Math.round(afgVal);
    }

    const payload = {
      course_code: courseCode,
      course_title: courseTitle,
      units: unitsNum,
      academic_year: academicYear,
      semester,
      transmuted_grade: grade,
      afg: afgVal,
      afg_rounded: afgRoundedVal,
      source_mode: state.manualFormMode === "custom" ? "custom" : "curriculum",
      program_code: String(d.program_code || (tor && tor.program_code) || "").trim(),
      prescribed_year_level: String(d.prescribed_year_level || "").trim(),
      prescribed_semester: String(d.prescribed_semester || "").trim(),
      source_institution: String(d.source_institution || "").trim(),
      instructor_name: String(d.instructor_name || "").trim(),
      verification_status: String(d.verification_status || "Faculty Encoded").trim() || "Faculty Encoded",
      notes: String(d.notes || "").trim(),
    };

    const isEdit = Boolean(state.manualEditEntryId);
    const url = isEdit
      ? `/api/student-monitoring/students/${encodeURIComponent(sid)}/manual-grades/${encodeURIComponent(state.manualEditEntryId)}`
      : `/api/student-monitoring/students/${encodeURIComponent(sid)}/manual-grades`;
    const method = isEdit ? "PUT" : "POST";
    const csrf = getCsrfToken();

    state.manualFormSaving = true;
    state.manualFormError = "";
    renderTorModal();

    try {
      const res = await fetch(url, {
        method,
        credentials: "same-origin",
        cache: "no-store",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-CSRFToken": csrf || "",
          "X-CSRF-Token": csrf || "",
        },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        const msg = (data && (data.error || data.message)) || `Failed to save grade (HTTP ${res.status})`;
        state.manualFormSaving = false;
        state.manualFormError = msg;
        renderTorModal();
        return;
      }

      resetManualFormState();
      if (data.tor && typeof data.tor === "object") {
        state.torData = data.tor;
      }
      renderTorModal();
      toast(isEdit ? "Manual grade updated." : "Manual grade added.", "success");
      refresh();
    } catch (err) {
      state.manualFormSaving = false;
      state.manualFormError = err && err.message ? err.message : "Network error while saving manual grade.";
      renderTorModal();
    }
  }

  async function deleteManualGrade(entryId) {
    const tor = state.torData;
    const sid = tor && tor.student_id ? String(tor.student_id).trim() : "";
    const eid = String(entryId || "").trim();
    if (!tor || !tor.can_manage_manual_grades || !sid || !eid) return;

    const entry = findManualEntryById(eid);
    const label = entry
      ? `${entry.course_code || "this entry"} (${entry.academic_year || ""} ${entry.semester || ""})`
      : "this manual grade entry";
    const ok = typeof globalScope.confirm === "function"
      ? globalScope.confirm(`Remove manual entry ${label}? This will recompute the student's standing and GWA.`)
      : true;
    if (!ok) return;

    const csrf = getCsrfToken();
    try {
      const res = await fetch(
        `/api/student-monitoring/students/${encodeURIComponent(sid)}/manual-grades/${encodeURIComponent(eid)}`,
        {
          method: "DELETE",
          credentials: "same-origin",
          cache: "no-store",
          headers: {
            Accept: "application/json",
            "X-CSRFToken": csrf || "",
            "X-CSRF-Token": csrf || "",
          },
        }
      );
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && (data.error || data.message)) || `Failed to remove grade (HTTP ${res.status})`);
      }

      if (state.manualEditEntryId && String(state.manualEditEntryId) === eid) {
        resetManualFormState();
      }
      if (data.tor && typeof data.tor === "object") {
        state.torData = data.tor;
      }
      renderTorModal();
      toast("Manual entry removed.", "success");
      refresh();
    } catch (err) {
      toast(err && err.message ? err.message : "Unable to remove manual entry.", "error");
    }
  }

  async function excludeClassRecordCourse(btnEl) {
    const tor = state.torData;
    const sid = tor && tor.student_id ? String(tor.student_id).trim() : "";
    if (!tor || !tor.can_manage_manual_grades || !sid || !btnEl) return;

    const courseId = String(btnEl.getAttribute("data-sm-course-id") || "").trim();
    const courseCode = String(btnEl.getAttribute("data-sm-course-code") || "").trim();
    const courseTitle = String(btnEl.getAttribute("data-sm-course-title") || "").trim();
    const rawUnits = String(btnEl.getAttribute("data-sm-units") || "").trim();
    const academicYear = String(btnEl.getAttribute("data-sm-ay") || "").trim();
    const semester = String(btnEl.getAttribute("data-sm-sem") || "").trim();
    const section = String(btnEl.getAttribute("data-sm-section") || "").trim();
    const grade = String(btnEl.getAttribute("data-sm-grade") || "").trim();

    const promptLabel = `${courseCode || "this course"}${semester || academicYear ? ` (${[semester, academicYear].filter(Boolean).join(" ")})` : ""}`;
    let reason = "";
    if (typeof globalScope.prompt === "function") {
      const entered = globalScope.prompt(
        `Remove ${promptLabel} from this student's Unofficial TOR view?\n(Non-destructive: the live Class Record is preserved and this course can be restored anytime.)\n\nOptional removal reason:`,
        ""
      );
      if (entered === null) return;
      reason = String(entered).trim();
    }

    const parsedUnits = rawUnits !== "" && Number.isFinite(Number(rawUnits)) ? Number(rawUnits) : null;
    const payload = {
      course_id: courseId,
      course_code: courseCode,
      course_title: courseTitle,
      units: parsedUnits,
      academic_year: academicYear,
      semester,
      section,
      transmuted_grade: grade,
      reason,
    };

    const csrf = getCsrfToken();
    try {
      const res = await fetch(
        `/api/student-monitoring/students/${encodeURIComponent(sid)}/transcript-overrides`,
        {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
            "X-CSRF-Token": csrf || "",
            "X-CSRFToken": csrf || "",
          },
          body: JSON.stringify(payload),
        }
      );
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && (data.error || data.message)) || `Failed to remove course (HTTP ${res.status})`);
      }

      if (data.tor && typeof data.tor === "object") {
        state.torData = data.tor;
      }
      renderTorModal();
      toast(`${courseCode || "Course"} removed from Unofficial TOR (can be restored).`, "success");
      refresh();
    } catch (err) {
      toast(err && err.message ? err.message : "Unable to remove course from TOR.", "error");
    }
  }

  async function restoreClassRecordCourse(overrideId) {
    const tor = state.torData;
    const sid = tor && tor.student_id ? String(tor.student_id).trim() : "";
    const oid = String(overrideId || "").trim();
    if (!tor || !tor.can_manage_manual_grades || !sid || !oid) return;

    const csrf = getCsrfToken();
    try {
      const res = await fetch(
        `/api/student-monitoring/students/${encodeURIComponent(sid)}/transcript-overrides/${encodeURIComponent(oid)}`,
        {
          method: "DELETE",
          credentials: "same-origin",
          cache: "no-store",
          headers: {
            Accept: "application/json",
            "X-CSRF-Token": csrf || "",
            "X-CSRFToken": csrf || "",
          },
        }
      );
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && (data.error || data.message)) || `Failed to restore course (HTTP ${res.status})`);
      }

      if (data.tor && typeof data.tor === "object") {
        state.torData = data.tor;
      }
      renderTorModal();
      toast("Course restored to Unofficial TOR.", "success");
      refresh();
    } catch (err) {
      toast(err && err.message ? err.message : "Unable to restore course.", "error");
    }
  }

  function ensureTorBackdrop() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
    ensureStudentMgmtStyles();
    if (state.torModalEl && state.torModalEl.parentNode) return state.torModalEl;

    const existing = doc.getElementById(TOR_BACKDROP_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }

    const backdrop = doc.createElement("div");
    backdrop.id = TOR_BACKDROP_ID;
    backdrop.className = "sm-modal-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "smTorModalTitle");

    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        closeTorModal();
        return;
      }
      const btn = e.target && e.target.closest ? e.target.closest("[data-sm-tor-action]") : null;
      if (!btn) {
        const interactive = e.target && e.target.closest
          ? e.target.closest("button, a, input, select, textarea, label")
          : null;
        if (!interactive) {
          const termCard = e.target && e.target.closest
            ? e.target.closest("[data-sm-term-select]")
            : null;
          if (termCard) {
            const tk = termCard.getAttribute("data-sm-term-key") || "";
            if (tk && tk !== state.selectedTorTermKey) {
              state.selectedTorTermKey = tk;
              updateSelectedTorTermDom();
            }
          }
        }
        return;
      }
      const action = btn.getAttribute("data-sm-tor-action");
      if (action === "close") {
        closeTorModal();
      } else if (action === "export-pdf") {
        const sid = (state.torData && state.torData.student_id) || btn.getAttribute("data-sm-student-id") || "";
        exportTor(sid, "pdf");
      } else if (action === "export-docx") {
        const sid = (state.torData && state.torData.student_id) || btn.getAttribute("data-sm-student-id") || "";
        exportTor(sid, "docx");
      } else if (action === "handoff-pos") {
        if (state.torData && state.torData.plan_of_study_handoff) {
          handoffToPlanOfStudy(state.torData.plan_of_study_handoff);
        } else if (state.torData && state.torData.student_id) {
          handoffToPlanOfStudy(state.torData.student_id);
        }
      } else if (action === "toggle-clo") {
        const rowKey = btn.getAttribute("data-sm-clo-key") || "";
        if (rowKey) {
          state.torExpandedClos[rowKey] = !state.torExpandedClos[rowKey];
          renderTorModal();
        }
      } else if (action === "open-edit-student") {
        openEditStudentModal(state.torData);
      } else if (action === "prompt-disable-portal") {
        state.torPortalConfirmAction = "disable";
        renderTorModal();
        const bodyEl = backdrop.querySelector(".sm-modal-body");
        if (bodyEl) bodyEl.scrollTop = 0;
      } else if (action === "prompt-enable-portal") {
        state.torPortalConfirmAction = "enable";
        renderTorModal();
        const bodyEl = backdrop.querySelector(".sm-modal-body");
        if (bodyEl) bodyEl.scrollTop = 0;
      } else if (action === "prompt-reset-portal") {
        state.torPortalConfirmAction = "reset";
        renderTorModal();
        const bodyEl = backdrop.querySelector(".sm-modal-body");
        if (bodyEl) bodyEl.scrollTop = 0;
      } else if (action === "cancel-portal-confirm") {
        state.torPortalConfirmAction = "";
        renderTorModal();
      } else if (action === "confirm-portal-action") {
        const confirmKind = state.torPortalConfirmAction;
        if (confirmKind === "disable") {
          toggleStudentPortalAccess(false);
        } else if (confirmKind === "enable") {
          toggleStudentPortalAccess(true);
        } else if (confirmKind === "reset") {
          resetStudentPortalPassword();
        }
      } else if (action === "open-add-grade") {
        openAddGradeForm();
      } else if (action === "open-record-loa") {
        openLoaModal(null);
      } else if (action === "edit-loa") {
        openLoaModal(btn.getAttribute("data-sm-loa-id") || "");
      } else if (action === "revoke-loa") {
        revokeLoaRecord(btn.getAttribute("data-sm-loa-id") || "");
      } else if (action === "toggle-revoked-loa") {
        state.torRevokedLoaExpanded = !state.torRevokedLoaExpanded;
        renderTorModal();
      } else if (action === "open-add-grade-term") {
        openAddGradeForm({
          academic_year: btn.getAttribute("data-sm-ay") || "",
          semester: btn.getAttribute("data-sm-sem") || "",
        });
      } else if (action === "open-delinq-notice") {
        const sid = (state.torData && state.torData.student_id) || btn.getAttribute("data-sm-student-id") || "";
        if (sid) openNoticeModal(sid);
      } else if (action === "open-semester-report") {
        const sid = (state.torData && state.torData.student_id) || btn.getAttribute("data-sm-student-id") || "";
        const tk = resolveSelectedOrLatestTorTermKey(state.torData);
        if (sid) openSemesterStoryReport(sid, tk);
      } else if (action === "open-term-report") {
        const sid = (state.torData && state.torData.student_id) || btn.getAttribute("data-sm-student-id") || "";
        const tk = btn.getAttribute("data-sm-term-key") || "";
        if (tk) {
          state.selectedTorTermKey = tk;
          updateSelectedTorTermDom();
        }
        if (sid) openSemesterStoryReport(sid, tk || resolveSelectedOrLatestTorTermKey(state.torData));
      } else if (action === "exclude-class-course") {
        excludeClassRecordCourse(btn);
      } else if (action === "restore-class-course") {
        restoreClassRecordCourse(btn.getAttribute("data-sm-override-id") || "");
      } else if (action === "toggle-removed-courses") {
        state.torRemovedCoursesExpanded = !state.torRemovedCoursesExpanded;
        renderTorModal();
      } else if (action === "manual-mode-curriculum") {
        if (state.manualFormMode !== "curriculum") {
          syncManualDraftFromDom();
          state.manualFormMode = "curriculum";
          state.manualFormError = "";
          renderTorModal();
          loadCurriculumCatalog(getActiveTorProgram());
        }
      } else if (action === "manual-mode-custom") {
        if (state.manualFormMode !== "custom") {
          syncManualDraftFromDom();
          state.manualFormMode = "custom";
          state.manualFormError = "";
          renderTorModal();
        }
      } else if (action === "pick-curriculum-course") {
        syncManualDraftFromDom();
        if (!state.manualFormDraft) state.manualFormDraft = createDefaultManualDraft(state.torData);
        state.manualFormDraft.course_code = btn.getAttribute("data-sm-course-code") || "";
        state.manualFormDraft.course_title = btn.getAttribute("data-sm-course-title") || "";
        state.manualFormDraft.units = btn.getAttribute("data-sm-units") || "";
        state.manualFormDraft.prescribed_year_level = btn.getAttribute("data-sm-year-level") || "";
        state.manualFormDraft.prescribed_semester = btn.getAttribute("data-sm-prescribed-sem") || "";
        state.manualFormDraft.program_code = btn.getAttribute("data-sm-prog-code") || getActiveTorProgram();
        state.manualFormError = "";
        renderTorModal();
      } else if (action === "save-manual-grade") {
        saveManualGrade();
      } else if (action === "cancel-manual-grade") {
        resetManualFormState();
        renderTorModal();
      } else if (action === "edit-manual-grade") {
        openEditGradeForm(btn.getAttribute("data-sm-entry-id") || "");
      } else if (action === "delete-manual-grade") {
        deleteManualGrade(btn.getAttribute("data-sm-entry-id") || "");
      }
    });

    backdrop.addEventListener("input", (e) => {
      const el = e && e.target;
      if (!el || !el.id) return;
      if (el.id === "smManualCurriculumSearch") {
        state.curriculumSearchQuery = el.value || "";
        updateCurriculumResultsDom();
        return;
      }
      if (el.id === "smManualAfg") {
        const doc = getDoc();
        const roundedEl = doc ? doc.getElementById("smManualAfgRounded") : null;
        const raw = String(el.value || "").trim();
        if (roundedEl) {
          if (raw === "") {
            roundedEl.value = "";
          } else {
            const num = Number(raw);
            roundedEl.value = Number.isFinite(num) ? String(Math.round(num)) : "";
          }
        }
      }
      if (el.id.startsWith("smManual")) {
        syncManualDraftFromDom();
      }
    });

    backdrop.addEventListener("change", (e) => {
      const el = e && e.target;
      if (!el || !el.id) return;
      if (el.id.startsWith("smManual")) {
        syncManualDraftFromDom();
      }
    });

    doc.body.appendChild(backdrop);
    state.torModalEl = backdrop;
    lockBodyScroll();
    bindGlobalListeners();
    return backdrop;
  }

  function renderDeltaBar(comp) {
    if (!comp || typeof comp !== "object") return "";
    const standingTrans = comp.standing_transition || `${comp.standing_prev || "—"} → ${comp.standing_curr || "—"}`;
    const delinqTrans = comp.delinquency_transition || `${comp.delinquency_prev || "—"} → ${comp.delinquency_curr || "—"}`;
    const gwaTrend = comp.gwa_trend_label || "N/A";
    const dir = String(comp.delinquency_direction || "").toLowerCase();
    const deltaVal = comp.gwa_delta != null ? Number(comp.gwa_delta) : null;

    let delinqCls = "";
    if (dir === "improved") delinqCls = "sm-delta-improved";
    else if (dir === "escalated" || dir === "declined") delinqCls = "sm-delta-declined";

    let gwaCls = "";
    if (deltaVal != null && Number.isFinite(deltaVal)) {
      if (deltaVal > 0) gwaCls = "sm-delta-improved";
      else if (deltaVal < 0) gwaCls = "sm-delta-declined";
    }

    let standCls = "";
    const stLow = String(standingTrans).toLowerCase();
    if (stLow.includes("restored")) standCls = "sm-delta-improved";
    else if (stLow.includes("regular → irregular") || stLow.includes("regular -> irregular")) standCls = "sm-delta-declined";

    const followingLoaLabel = comp.following_loa_label ? String(comp.following_loa_label) : "";
    const loaTagHtml = followingLoaLabel
      ? `<span class="sm-delta-loa-tag">${esc(followingLoaLabel)}</span>`
      : "";

    return `<div class="sm-delta-bar">
      ${loaTagHtml}
      <div class="sm-delta-item ${standCls}">
        <span class="sm-delta-lbl">Standing:</span>
        <span>${esc(standingTrans)}</span>
      </div>
      <div class="sm-delta-item ${delinqCls}">
        <span class="sm-delta-lbl">Delinquency:</span>
        <span>${esc(delinqTrans)}</span>
      </div>
      <div class="sm-delta-item ${gwaCls}">
        <span class="sm-delta-lbl">GWA Trend:</span>
        <span>${esc(gwaTrend)}</span>
      </div>
    </div>`;
  }

  function renderCloTags(label, tags) {
    const arr = Array.isArray(tags) ? tags.filter((t) => String(t || "").trim()) : [];
    if (!arr.length) return "";
    return arr
      .map((t) => `<span class="sm-tag">${esc(label)}: ${esc(t)}</span>`)
      .join(" ");
  }

  function renderTorCloExpandRow(rowKey, cloPerf) {
    const clos = cloPerf && Array.isArray(cloPerf.clos) ? cloPerf.clos : [];
    if (!clos.length) return "";

    const bodyRows = clos
      .map((c) => {
        const code = c.co_id || c.clo_code || c.code || "—";
        const desc = c.short_description || c.description || "—";
        const score = c.student_score_pct != null ? fmtPct(c.student_score_pct) : "—";
        const target = c.target_pct != null ? fmtPct(c.target_pct) : "—";
        const status = c.status || c.rating || "—";
        const tagHtml = [
          renderCloTags("PI", c.pi_tags),
          renderCloTags("PGO", c.pgo_tags),
          renderCloTags("IGA", c.iga_tags),
          renderCloTags("CDIO", c.cdio_tags),
        ]
          .filter(Boolean)
          .join(" ");

        return `<tr>
          <td class="sm-cell-nowrap"><strong>${esc(code)}</strong></td>
          <td>${esc(desc)}</td>
          <td class="sm-cell-nowrap">${esc(score)}</td>
          <td class="sm-cell-nowrap">${esc(target)}</td>
          <td class="sm-cell-nowrap"><span class="${cloStatusPillClass(status)}">${esc(status)}</span></td>
          <td><div class="sm-tag-list">${tagHtml || '<span class="sm-cell-sub">—</span>'}</div></td>
        </tr>`;
      })
      .join("");

    return `<tr class="sm-clo-expand-row" data-sm-clo-detail="${esc(rowKey)}">
      <td colspan="11">
        <div class="sm-table-wrap">
          <table class="sm-clo-subtable">
            <thead>
              <tr>
                <th>CLO Code</th>
                <th>Short Description</th>
                <th>Student Score %</th>
                <th>Target %</th>
                <th>Rating / Status</th>
                <th>PI / PGO / IGA / CDIO</th>
              </tr>
            </thead>
            <tbody>${bodyRows}</tbody>
          </table>
        </div>
      </td>
    </tr>`;
  }

  function deriveNextAcademicYear(ayStr) {
    const m = /^(\d{4})\s*-\s*(\d{4})$/.exec(String(ayStr || "").trim());
    if (!m) return "";
    const s = parseInt(m[1], 10);
    const e = parseInt(m[2], 10);
    if (!Number.isFinite(s) || !Number.isFinite(e)) return "";
    return `${s + 1}-${e + 1}`;
  }

  function formatLoaDurationBadge(rec, fallbackSem) {
    if (!rec || typeof rec !== "object") {
      if (String(fallbackSem || "").toLowerCase().includes("midyear")) {
        return "Midyear (Supplemental)";
      }
      return "1 Semester (-0.5 yr)";
    }
    const status = String(rec.loa_status || "Approved LOA");
    const isPending = status !== "Approved LOA";
    const durType = String(rec.duration_type || "1_semester");
    const sem = String(rec.semester || fallbackSem || "").trim();
    const isCross = Boolean(rec.is_cross_ay);

    if (durType === "1_school_year") {
      const base = isCross ? "1 School Year — Cross-AY (-1.0 yr)" : "1 School Year (-1.0 yr)";
      return isPending ? `1 School Year${isCross ? " — Cross-AY" : ""} (Not deducted)` : base;
    }
    if (sem.toLowerCase().includes("midyear")) {
      return "Midyear (Supplemental)";
    }
    return isPending ? "1 Semester (Not deducted)" : "1 Semester (-0.5 yr)";
  }

  function formatLoaCoveredSpan(rec) {
    if (!rec || !Array.isArray(rec.covered_terms) || !rec.covered_terms.length) return "";
    return rec.covered_terms
      .map((ct) => {
        if (!ct || typeof ct !== "object") return String(ct || "").trim();
        return ct.term_label || [ct.semester, ct.academic_year].filter(Boolean).join(" ");
      })
      .filter(Boolean)
      .join(" + ");
  }

  function findLoaRecordById(loaId) {
    const targetId = String(loaId || "").trim();
    const tor = state.torData;
    if (!targetId || !tor) return null;
    const activeList = Array.isArray(tor.loa_records) ? tor.loa_records : [];
    for (let i = 0; i < activeList.length; i += 1) {
      if (activeList[i] && String(activeList[i].loa_id || "") === targetId) {
        return activeList[i];
      }
    }
    const terms = Array.isArray(tor.terms) ? tor.terms : [];
    for (let i = 0; i < terms.length; i += 1) {
      const rec = terms[i] && terms[i].loa_record;
      if (rec && String(rec.loa_id || "") === targetId) {
        return rec;
      }
    }
    return null;
  }

  function buildTorTermKey(term) {
    if (!term || typeof term !== "object") return "";
    if (term.term_key) return String(term.term_key).trim();
    const ay = String(term.academic_year || "").trim();
    const sem = String(term.semester || "").trim();
    if (ay || sem) return `${ay}|${sem}`;
    return String(term.term_label || "").trim();
  }

  function resolveSelectedOrLatestTorTermKey(tor) {
    const terms = tor && Array.isArray(tor.terms) ? tor.terms : [];
    if (!terms.length) return "";
    const cur = String(state.selectedTorTermKey || "").trim();
    if (cur && terms.some((t) => buildTorTermKey(t) === cur)) {
      return cur;
    }
    for (let i = terms.length - 1; i >= 0; i -= 1) {
      if (terms[i] && !terms[i].is_loa_term) {
        return buildTorTermKey(terms[i]);
      }
    }
    return buildTorTermKey(terms[terms.length - 1]);
  }

  function updateSelectedTorTermDom() {
    const backdrop = state.torModalEl;
    if (!backdrop || typeof backdrop.querySelectorAll !== "function") return;
    const cur = String(state.selectedTorTermKey || "").trim();
    const cards = backdrop.querySelectorAll("[data-sm-term-select]");
    cards.forEach((card) => {
      const tk = card.getAttribute("data-sm-term-key") || "";
      if (card.classList && typeof card.classList.toggle === "function") {
        card.classList.toggle("sm-term-card--selected", Boolean(cur && tk === cur));
      }
      if (typeof card.setAttribute === "function") {
        card.setAttribute("aria-selected", cur && tk === cur ? "true" : "false");
      }
    });
  }

  function openSemesterStoryReport(studentId, termKey) {
    const sid = String(studentId || "").trim();
    if (!sid) {
      toast("No student selected for Semester Report.", "warning");
      return;
    }
    if (
      globalScope.SemesterStoryReport &&
      typeof globalScope.SemesterStoryReport.open === "function"
    ) {
      globalScope.SemesterStoryReport.open(sid, termKey || "", state.torData || null);
    } else {
      toast("Semester Storytelling Report module is not loaded yet.", "warning");
    }
  }

  function renderTorLoaCard(term, canManageLoa, studentId) {
    const rec = term && term.loa_record && typeof term.loa_record === "object" ? term.loa_record : {};
    const status = String((term && term.loa_status) || rec.loa_status || "Approved LOA");
    const isApproved = status === "Approved LOA";
    const termKey = buildTorTermKey(term);
    const isSelectedTerm = Boolean(termKey && state.selectedTorTermKey === termKey);
    const cardCls = (isApproved
      ? "sm-tor-loa-card sm-tor-loa-card--approved"
      : "sm-tor-loa-card sm-tor-loa-card--pending") + (isSelectedTerm ? " sm-term-card--selected" : "");
    const bannerHeading = isApproved
      ? "APPROVED LEAVE OF ABSENCE (NOT COUNTED IN RESIDENCY)"
      : "PENDING LEAVE OF ABSENCE (RESIDENCY NOT DEDUCTED)";
    const termLabel = (term && term.term_label) || [term && term.semester, term && term.academic_year].filter(Boolean).join(" ") || "LOA Term";
    const durBadge = formatLoaDurationBadge(rec, term && term.semester);
    const coveredSpan = formatLoaCoveredSpan(rec);
    const loaId = String(rec.loa_id || "").trim();
    const sid = String(studentId || (state.torData && state.torData.student_id) || "").trim();

    const metaItems = [];
    if (coveredSpan && rec.duration_type === "1_school_year") {
      metaItems.push(`<span><strong>Covered Terms:</strong> ${esc(coveredSpan)}</span>`);
    }
    if (rec.reference_no) {
      metaItems.push(`<span><strong>Ref / Memo No.:</strong> ${esc(rec.reference_no)}</span>`);
    }
    if (rec.approval_date) {
      metaItems.push(`<span><strong>Approval Date:</strong> ${esc(rec.approval_date)}</span>`);
    }
    if (rec.return_term) {
      metaItems.push(`<span><strong>Return Term:</strong> ${esc(rec.return_term)}</span>`);
    }
    if (rec.category) {
      metaItems.push(`<span><strong>Category:</strong> ${esc(rec.category)}</span>`);
    }
    if (rec.remarks) {
      metaItems.push(`<span><strong>Remarks:</strong> ${esc(rec.remarks)}</span>`);
    }

    const recBy = formatActorLabel(rec.recorded_by, rec.recorded_by_name || rec.recorded_by_username || "");
    const recAt = String(rec.recorded_at_pst || rec.created_at_pst || "").trim();
    const updBy = formatActorLabel(rec.updated_by, rec.updated_by_name || rec.updated_by_username || "");
    const updAt = String(rec.updated_at_pst || "").trim();
    const auditParts = [];
    if (recBy || recAt) {
      auditParts.push(`Recorded${recBy ? ` by ${recBy}` : ""}${recAt ? ` • ${recAt}` : ""}`);
    }
    if ((updBy || updAt) && updAt !== recAt) {
      auditParts.push(`Updated${updBy ? ` by ${updBy}` : ""}${updAt ? ` • ${updAt}` : ""}`);
    }

    const attachHtml = rec.attachment_filename && loaId && sid
      ? `<a class="sm-tor-loa-attach" href="/api/student-monitoring/students/${encodeURIComponent(sid)}/loa/${encodeURIComponent(loaId)}/attachment" target="_blank" rel="noopener noreferrer">&#128206; ${esc(rec.attachment_filename)}</a>`
      : "";

    const actionsHtml = canManageLoa && loaId
      ? `<div class="sm-tor-loa-actions">
          <button type="button" class="sm-btn sm-btn-edit sm-btn-xs" data-sm-tor-action="edit-loa" data-sm-loa-id="${esc(loaId)}">Edit</button>
          <button type="button" class="sm-btn sm-btn-delete sm-btn-xs" data-sm-tor-action="revoke-loa" data-sm-loa-id="${esc(loaId)}">Revoke</button>
        </div>`
      : "";

    const carriedStanding = term && term.standing ? String(term.standing) : "";
    const carriedDelinq = term && (term.delinquency_tier || term.delinquency_status)
      ? String(term.delinquency_tier || term.delinquency_status)
      : "";

    return `<section class="${cardCls}" data-sm-loa-id="${esc(loaId)}" data-sm-term-select="1" data-sm-term-key="${esc(termKey)}" aria-selected="${isSelectedTerm ? "true" : "false"}">
      <div class="sm-term-head">
        <div>
          <div class="sm-tor-loa-badge">${esc(bannerHeading)}</div>
          <h4 class="sm-term-title">${esc(termLabel)}</h4>
        </div>
        <div class="sm-term-head-actions">
          <span class="sm-tor-loa-badge">${esc(durBadge)}</span>
          ${carriedStanding ? `<span class="${standingPillClass(carriedStanding)}">${esc(carriedStanding)}</span>` : ""}
          ${carriedDelinq ? `<span class="${delinquencyPillClass(carriedDelinq)}">${esc(carriedDelinq)}</span>` : ""}
          ${termKey ? `<button type="button" class="sm-btn sm-btn-secondary sm-btn-xs" data-sm-tor-action="open-term-report" data-sm-term-key="${esc(termKey)}" data-sm-student-id="${esc(sid)}" title="Open Semester Report for ${esc(termLabel)}">&#128202; Report</button>` : ""}
          ${actionsHtml}
        </div>
      </div>
      <div class="sm-tor-loa-meta">
        ${metaItems.join("") || "<span>No additional LOA remarks recorded.</span>"}
      </div>
      ${attachHtml || auditParts.length ? `<div class="sm-tor-loa-meta">
        ${attachHtml}
        ${auditParts.length ? `<span class="sm-cell-sub">${esc(auditParts.join(" | "))}</span>` : ""}
      </div>` : ""}
    </section>`;
  }

  function renderTorRevokedLoaPanel(tor) {
    const revoked = tor && Array.isArray(tor.revoked_loa_records) ? tor.revoked_loa_records : [];
    if (!revoked.length) return "";
    const expanded = Boolean(state.torRevokedLoaExpanded);

    const cardsHtml = revoked
      .map((rec) => {
        const coveredSpan = formatLoaCoveredSpan(rec) || [rec.semester, rec.academic_year].filter(Boolean).join(" ") || "LOA Record";
        const durBadge = formatLoaDurationBadge(rec, rec.semester);
        const revBy = formatActorLabel(rec.revoked_by, rec.revoked_by_name || rec.revoked_by_username || "");
        const revAt = String(rec.revoked_at_pst || "").trim();
        const revMeta = [
          rec.reference_no ? `Ref: ${rec.reference_no}` : "",
          rec.loa_status ? `Original Status: ${rec.loa_status}` : "",
          rec.category ? `Category: ${rec.category}` : "",
          rec.revoke_reason ? `Reason: ${rec.revoke_reason}` : "",
          (revBy || revAt) ? `Revoked${revBy ? ` by ${revBy}` : ""}${revAt ? ` • ${revAt}` : ""}` : "",
        ].filter(Boolean);

        return `<div class="sm-tor-loa-card sm-tor-loa-card--revoked">
          <div class="sm-term-head">
            <div>
              <span class="sm-tor-loa-badge">REVOKED LOA</span>
              <strong>${esc(coveredSpan)}</strong>
            </div>
            <span class="sm-cell-sub">${esc(durBadge)}</span>
          </div>
          <div class="sm-tor-loa-meta">
            <span>${esc(revMeta.join(" • ") || "No revocation details recorded.")}</span>
          </div>
        </div>`;
      })
      .join("");

    return `<section class="sm-removed-courses-card" aria-label="Revoked LOA history">
      <button type="button" class="sm-removed-toggle" data-sm-tor-action="toggle-revoked-loa" aria-expanded="${expanded ? "true" : "false"}">
        <span>${expanded ? "▾" : "▸"} Revoked LOA History (${esc(revoked.length)})</span>
        <span class="sm-cell-sub">Revoked leaves do not deduct residency</span>
      </button>
      <div class="sm-removed-body"${expanded ? "" : " hidden"}>
        ${cardsHtml}
      </div>
    </section>`;
  }

  function renderTorTermCard(term, tIdx, canManageManual, canManageLoa) {
    const label = term.term_label || `${term.semester || ""} ${term.academic_year || ""}`.trim() || `Term ${tIdx + 1}`;
    const enrollments = Array.isArray(term.enrollments) ? term.enrollments : [];
    const pendingInc = Array.isArray(term.pending_inc_courses) ? term.pending_inc_courses : [];
    const overlapRec = term.has_loa_overlap_warning && term.loa_record && typeof term.loa_record === "object"
      ? term.loa_record
      : null;
    const overlapBannerHtml = term.has_loa_overlap_warning
      ? `<div class="sm-loa-conflict-box" role="note">
          <strong>LOA Overlap Warning:</strong> This enrolled term overlaps with an active <strong>${esc((overlapRec && overlapRec.loa_status) || term.loa_status || "LOA")}</strong>${overlapRec && overlapRec.reference_no ? ` (Ref: ${esc(overlapRec.reference_no)})` : ""}. Enrolled course grades remain counted.
          ${canManageLoa && overlapRec && overlapRec.loa_id ? ` <button type="button" class="sm-btn sm-btn-edit sm-btn-xs" data-sm-tor-action="edit-loa" data-sm-loa-id="${esc(overlapRec.loa_id)}">Edit LOA</button> <button type="button" class="sm-btn sm-btn-delete sm-btn-xs" data-sm-tor-action="revoke-loa" data-sm-loa-id="${esc(overlapRec.loa_id)}">Revoke LOA</button>` : ""}
        </div>`
      : "";

    const rowsHtml = enrollments
      .map((enr, eIdx) => {
        const rowKey = `${tIdx}_${eIdx}_${enr.course_id || enr.course_code || ""}`;
        const cloPerf = enr.clo_performance && typeof enr.clo_performance === "object" ? enr.clo_performance : {};
        const hasClo = Boolean(cloPerf.has_clo_mapping && Array.isArray(cloPerf.clos) && cloPerf.clos.length);
        const expanded = Boolean(state.torExpandedClos[rowKey]);
        const cloSummary = cloPerf.summary_label || cloPerf.fallback_message || "No CLO mapping recorded yet";
        const gated = Boolean(enr.survey_gated);
        const isManual = Boolean(enr.is_manual);

        let sourceStatusHtml = "";
        if (isManual) {
          const verStatus = String(enr.verification_status || enr.record_status || "Faculty Encoded");
          const verCls = verStatus === "Verified" ? "sm-pill is-regular" : "sm-pill is-warning";
          const noteParts = [];
          if (enr.source_institution) noteParts.push(`Inst: ${enr.source_institution}`);
          if (enr.notes) noteParts.push(enr.notes);
          const noteLine = noteParts.length
            ? `<div class="sm-manual-note-line">${esc(noteParts.join(" • "))}</div>`
            : "";
          const encName =
            (enr.encoded_by && (enr.encoded_by.full_name || enr.encoded_by.username)) || "";
          const encAt = enr.encoded_at_pst || "";
          const auditParts = [];
          if (encName) auditParts.push(`Encoded by ${encName}`);
          if (encAt) auditParts.push(encAt);
          const auditLine = auditParts.length
            ? `<div class="sm-manual-audit">${esc(auditParts.join(" • "))}</div>`
            : "";
          const rowActions =
            canManageManual && enr.entry_id
              ? `<div class="sm-row-actions">
                  <button type="button" class="sm-btn sm-btn-edit sm-btn-xs" data-sm-tor-action="edit-manual-grade" data-sm-entry-id="${esc(enr.entry_id)}">Edit</button>
                  <button type="button" class="sm-btn sm-btn-delete sm-btn-xs" data-sm-tor-action="delete-manual-grade" data-sm-entry-id="${esc(enr.entry_id)}">Remove</button>
                </div>`
              : "";
          sourceStatusHtml = `<div class="sm-source-cell">
            <span class="sm-src-badge is-manual-external">Manual Entry</span>
            <span class="${verCls}">${esc(verStatus)}</span>
            ${noteLine}
            ${auditLine}
            ${rowActions}
          </div>`;
        } else {
          const classRowActions = canManageManual
            ? `<div class="sm-row-actions">
                <button type="button" class="sm-btn sm-btn-remove-course sm-btn-xs" data-sm-tor-action="exclude-class-course" data-sm-course-id="${esc(enr.course_id || "")}" data-sm-course-code="${esc(enr.course_code || "")}" data-sm-course-title="${esc(enr.course_title || "")}" data-sm-units="${esc(enr.units != null ? enr.units : "")}" data-sm-ay="${esc(enr.academic_year || term.academic_year || "")}" data-sm-sem="${esc(enr.semester || term.semester || "")}" data-sm-section="${esc(enr.section || "")}" data-sm-grade="${esc(enr.transmuted_grade != null ? String(enr.transmuted_grade) : "")}">Remove</button>
              </div>`
            : "";
          sourceStatusHtml = `<div class="sm-source-cell">
            <span class="sm-src-badge is-class-record">Class Record</span>
            <span class="sm-cell-sub">${esc(enr.record_status || "Class Record")}</span>
            ${classRowActions}
          </div>`;
        }

        const cloCellHtml = hasClo
          ? `<div class="sm-clo-cell">
              <span class="sm-clo-badge">${esc(cloSummary)}</span>
              <button type="button" class="sm-btn sm-btn-secondary sm-btn-xs" data-sm-tor-action="toggle-clo" data-sm-clo-key="${esc(rowKey)}" aria-expanded="${expanded ? "true" : "false"}">${expanded ? "Hide CLOs" : "Details"}</button>
            </div>`
          : `<span class="sm-cell-sub">${esc(cloSummary || "No CLO mapping recorded yet")}</span>`;

        const mainRow = `<tr>
          <td class="sm-cell-nowrap"><strong>${esc(enr.course_code || "—")}</strong></td>
          <td>${esc(enr.course_title || "—")}</td>
          <td class="sm-cell-nowrap">${esc(fmtUnits(enr.units))}</td>
          <td class="sm-cell-nowrap">${esc(fmtGrade(enr.midterm_grade))}</td>
          <td class="sm-cell-nowrap">${gated ? '<span class="sm-pill is-survey">Survey Req.</span>' : esc(fmtGrade(enr.final_grade))}</td>
          <td class="sm-cell-nowrap">${gated ? "—" : esc(fmtGrade(enr.afg))}</td>
          <td class="sm-cell-nowrap">${gated ? "—" : esc(fmtGrade(enr.afg_rounded))}</td>
          <td class="sm-cell-nowrap"><strong>${gated ? "—" : esc(fmtGrade(enr.transmuted_grade))}</strong></td>
          <td class="sm-col-remarks-tor"><span class="${remarksPillClass(enr.remarks, gated)} sm-pill-wrap">${esc(enr.remarks || "—")}</span></td>
          <td>${sourceStatusHtml}</td>
          <td>${cloCellHtml}</td>
        </tr>`;

        return mainRow + (hasClo && expanded ? renderTorCloExpandRow(rowKey, cloPerf) : "");
      })
      .join("");

    const standingBadge = term.standing
      ? `<span class="${standingPillClass(term.standing)}">${esc(term.standing)}</span>`
      : "";
    const delinqBadge = term.delinquency_status
      ? `<span class="${delinquencyPillClass(term.delinquency_status)}">${esc(term.delinquency_status)}</span>`
      : "";

    const addCourseTermBtn = canManageManual
      ? `<button type="button" class="sm-btn sm-btn-add-course sm-btn-xs" data-sm-tor-action="open-add-grade-term" data-sm-ay="${esc(term.academic_year || "")}" data-sm-sem="${esc(term.semester || "")}">+ Add Course</button>`
      : "";
    const termKey = buildTorTermKey(term);
    const isSelectedTerm = Boolean(termKey && state.selectedTorTermKey === termKey);
    const termSid = (state.torData && state.torData.student_id) || "";
    const termReportBtn = termKey
      ? `<button type="button" class="sm-btn sm-btn-secondary sm-btn-xs" data-sm-tor-action="open-term-report" data-sm-term-key="${esc(termKey)}" data-sm-student-id="${esc(termSid)}" title="Open Semester Report for ${esc(label)}">&#128202; Report</button>`
      : "";

    return `<section class="sm-term-card${isSelectedTerm ? " sm-term-card--selected" : ""}" data-sm-term-select="1" data-sm-term-key="${esc(termKey)}" aria-selected="${isSelectedTerm ? "true" : "false"}">
      <div class="sm-term-head">
        <div>
          <h4 class="sm-term-title">${esc(label)}</h4>
        </div>
        <div class="sm-term-head-actions">
          <div class="sm-term-badges">
            ${standingBadge}
            ${delinqBadge}
          </div>
          ${termReportBtn}
          ${addCourseTermBtn}
        </div>
      </div>

      ${tIdx > 0 && term.previous_term_comparison ? renderDeltaBar(term.previous_term_comparison) : ""}
      ${overlapBannerHtml}

      <div class="sm-table-wrap">
        <table class="sm-table sm-table-tor">
          <thead>
            <tr>
              <th>Code</th>
              <th>Title</th>
              <th>Units</th>
              <th>Midterm</th>
              <th>Final</th>
              <th>AFG</th>
              <th>AFG (Rounded)</th>
              <th>Transmuted</th>
              <th class="sm-col-remarks-tor">Remarks</th>
              <th>Source / Status</th>
              <th>CLO Performance</th>
            </tr>
          </thead>
          <tbody>
            ${rowsHtml || '<tr><td colspan="11" class="sm-empty-row">No courses recorded for this term.</td></tr>'}
          </tbody>
        </table>
      </div>

      <div class="sm-term-footer">
        <div class="sm-term-footer-metrics">
          <span><strong>Enrolled:</strong> ${esc(fmtUnits(term.units_enrolled))}u</span>
          <span><strong>Earned:</strong> ${esc(fmtUnits(term.units_earned))}u</span>
          <span><strong>Failed:</strong> ${esc(fmtUnits(term.units_failed))}u</span>
          <span><strong>Dropped:</strong> ${esc(fmtUnits(term.units_dropped))}u</span>
          <span><strong>Unresolved INC:</strong> ${esc(fmtUnits(term.units_inc))}u${pendingInc.length ? ` (${esc(pendingInc.join(", "))})` : ""}</span>
        </div>
        <div class="sm-term-footer-gwa">
          <strong>Term GWA:</strong> ${esc(term.term_gwa != null ? fmtNum(term.term_gwa, 2) : "N/A")}
        </div>
      </div>
    </section>`;
  }

  function renderRemovedCoursesPanel(tor, canManageManual) {
    const list = tor && Array.isArray(tor.removed_courses) ? tor.removed_courses : [];
    if (!list.length) return "";
    const expanded = Boolean(state.torRemovedCoursesExpanded);

    const rowsHtml = list
      .map((rc) => {
        const termText = [rc.semester, rc.academic_year].filter(Boolean).join(" ") || "—";
        const removedBy = formatActorLabel(rc.removed_by, rc.removed_by_name || rc.removed_by_username || "—");
        const removedAt = String(rc.removed_at_pst || "").trim();
        const auditText = [removedBy, removedAt].filter(Boolean).join(" • ") || "—";
        const restoreBtn =
          canManageManual && rc.override_id
            ? `<button type="button" class="sm-btn sm-btn-restore sm-btn-xs" data-sm-tor-action="restore-class-course" data-sm-override-id="${esc(rc.override_id)}">Restore</button>`
            : `<span class="sm-cell-sub">—</span>`;

        return `<tr>
          <td class="sm-cell-nowrap"><strong>${esc(rc.course_code || "—")}</strong></td>
          <td>${esc(rc.course_title || "—")}</td>
          <td class="sm-cell-nowrap">${esc(termText)}</td>
          <td class="sm-cell-nowrap">${esc(fmtGrade(rc.transmuted_grade))}</td>
          <td>${esc(rc.reason || "—")}</td>
          <td>${esc(auditText)}</td>
          <td class="sm-cell-nowrap">${restoreBtn}</td>
        </tr>`;
      })
      .join("");

    return `<section class="sm-removed-courses-card" aria-label="Removed courses audit log">
      <button type="button" class="sm-removed-toggle" data-sm-tor-action="toggle-removed-courses" aria-expanded="${expanded ? "true" : "false"}">
        <span>${expanded ? "▾" : "▸"} Removed Courses (${esc(list.length)})</span>
        <span class="sm-cell-sub">Non-destructive exclusions — live Class Records preserved</span>
      </button>
      <div class="sm-removed-body"${expanded ? "" : " hidden"}>
        <div class="sm-table-wrap">
          <table class="sm-table">
            <thead>
              <tr>
                <th>Code</th>
                <th>Title</th>
                <th>Term</th>
                <th>Grade</th>
                <th>Reason</th>
                <th>Removed By / PST</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </div>
    </section>`;
  }

  function renderTorNoticeHistorySection(tor) {
    const notices = tor && Array.isArray(tor.delinquency_notices) ? tor.delinquency_notices : [];
    if (!notices.length) return "";

    const itemsHtml = notices
      .map((n) => {
        const refNo = String(n.reference_no || n.notice_id || "—");
        const status = String(n.delinquency_status || "—");
        const termText = [n.semester, n.academic_year].filter(Boolean).join(" ") || "—";
        const fmt = String(n.export_format || "").trim().toUpperCase();
        const issuer = formatActorLabel(n.issued_by, n.issued_by_name || n.issued_by_username || "—");
        const issuedAt = String(n.issued_at_pst || "").trim();
        const metaParts = [termText];
        if (fmt) metaParts.push(fmt);
        if (issuer) metaParts.push(`Issued by ${issuer}`);
        if (issuedAt) metaParts.push(issuedAt);
        return `<div class="sm-notice-history-item">
          <div class="sm-notice-history-main">
            <strong>${esc(refNo)}</strong>
            <span class="${delinquencyPillClass(status)}">${esc(status)}</span>
          </div>
          <div class="sm-cell-sub">${esc(metaParts.join(" • "))}</div>
        </div>`;
      })
      .join("");

    return `<section class="sm-notice-history-card" aria-label="Previously issued delinquency notices">
      <h4 class="sm-notice-history-title">Previously Issued Delinquency Notices (${esc(notices.length)})</h4>
      <div class="sm-notice-history-list">${itemsHtml}</div>
    </section>`;
  }

  function renderTorModal() {
    const backdrop = state.torModalEl;
    if (!backdrop) return;

    const tor = state.torData;
    const sid = (tor && tor.student_id) || "";
    const fullName = (tor && (tor.full_name || tor.student_name)) || "Unofficial TOR";
    const canHandoff = Boolean(tor && isIrregularOrDelinquent(tor));
    const canManageManual = Boolean(tor && tor.can_manage_manual_grades);
    const canManageLoa = Boolean(tor && tor.can_manage_loa);
    const canManageStudent = Boolean(tor && tor.can_manage_students);
    const portalEnabled = tor ? tor.portal_access_enabled !== false : false;
    const torPortalBadgeHtml = tor ? renderPortalBadge(tor) : "";
    const canIssueNotice = Boolean(tor && isStudentDelinquent(tor));
    const isOnApprovedLoa = Boolean(tor && tor.is_on_approved_loa);
    const torNotices = tor && Array.isArray(tor.delinquency_notices) ? tor.delinquency_notices : [];
    const torNoticeCount = Number((tor && tor.delinquency_notices_count != null) ? tor.delinquency_notices_count : torNotices.length);

    let bodyHtml = "";
    if (state.torLoading) {
      bodyHtml = `<div class="sm-state-box">Loading student unofficial transcript record...</div>`;
    } else if (state.torError) {
      bodyHtml = `<div class="sm-state-box is-error">
        <strong>Unable to load Unofficial TOR.</strong>
        <p>${esc(state.torError)}</p>
      </div>`;
    } else if (tor) {
      const reasons = Array.isArray(tor.standing_reasons) ? tor.standing_reasons : [];
      const standing = String(tor.current_standing || tor.standing || "Regular");
      const delinq = String(tor.current_delinquency_status || tor.delinquency_status || "Good Standing");
      const basis = String(tor.delinquency_basis || "No delinquency rules triggered under current policy.");
      const maxRes = (state.policy && Number(state.policy.max_residency_years)) || 6;
      const countedRes = tor.counted_residency_years != null
        ? Number(tor.counted_residency_years)
        : (tor.residency_years != null ? Number(tor.residency_years) : null);
      const loaExclYrs = Number(tor.loa_excluded_years || 0);
      const loaExclSems = Number(tor.loa_excluded_semesters || 0);
      const pendingLoaSems = Number(tor.pending_loa_semesters || 0);
      const calSpanYrs = tor.calendar_span_years != null ? Number(tor.calendar_span_years) : null;
      const exceedsLoaAllowance = Boolean(tor.exceeds_loa_allowance);
      const loaAllowanceWarning = String(tor.loa_allowance_warning || "Exceeds maximum cumulative LOA allowance.");
      const residencyLabel = tor.residency_label || (countedRes != null ? `Year ${Math.max(1, Math.ceil(countedRes))} of ${maxRes}` : "—");
      const earned = tor.total_units_earned != null ? tor.total_units_earned : 0;
      const required = tor.curriculum_required_units != null ? tor.curriculum_required_units : 0;
      const terms = Array.isArray(tor.terms) ? tor.terms : [];

      const residencyLines = [];
      if (countedRes != null) {
        residencyLines.push(`Counted Residency: ${countedRes.toFixed(1)} / ${Number(maxRes).toFixed(1)} yrs`);
      }
      if (loaExclYrs > 0 || loaExclSems > 0) {
        residencyLines.push(`Approved LOA Excluded: ${loaExclYrs.toFixed(1)} yrs (${loaExclSems} ${loaExclSems === 1 ? "sem" : "sems"})`);
      }
      if (calSpanYrs != null) {
        residencyLines.push(`Calendar Span: ${calSpanYrs.toFixed(1)} yrs`);
      }
      if (pendingLoaSems > 0) {
        residencyLines.push(`Pending LOA (not deducted): ${pendingLoaSems} ${pendingLoaSems === 1 ? "sem" : "sems"}`);
      }

      let portalConfirmHtml = "";
      if (canManageStudent && state.torPortalConfirmAction) {
        const cAct = state.torPortalConfirmAction;
        const busyAttr = state.torPortalBusy ? " disabled" : "";
        let barCls = "sm-inline-confirm-bar";
        let msg = "";
        let confirmLabel = "Confirm";
        let confirmBtnCls = "sm-btn sm-btn-primary sm-btn-sm";
        if (cAct === "disable") {
          barCls += " is-danger";
          msg = "Disable Student Portal access for this student? Active student sessions will be revoked immediately. Grades, standings, and audit history remain untouched.";
          confirmLabel = state.torPortalBusy ? "Disabling..." : "Yes, Disable Access";
          confirmBtnCls = "sm-btn sm-btn-portal-disable sm-btn-sm";
        } else if (cAct === "enable") {
          barCls += " is-enable";
          msg = "Re-enable Student Portal access for this student? Grades, standings, and audit history remain untouched.";
          confirmLabel = state.torPortalBusy ? "Enabling..." : "Yes, Enable Access";
          confirmBtnCls = "sm-btn sm-btn-portal-enable sm-btn-sm";
        } else if (cAct === "reset") {
          msg = "Reset Student Portal password? A new one-time temporary password will be generated and shown once. Grades, standings, and audit history remain untouched.";
          confirmLabel = state.torPortalBusy ? "Resetting..." : "Yes, Reset Password";
          confirmBtnCls = "sm-btn sm-btn-portal-reset sm-btn-sm";
        }
        portalConfirmHtml = `<div class="${barCls}" role="alertdialog" aria-label="Confirm portal access change">
          <div>${esc(msg)}</div>
          <div class="sm-inline-confirm-actions">
            <button type="button" class="sm-btn sm-btn-secondary sm-btn-sm" data-sm-tor-action="cancel-portal-confirm"${busyAttr}>Cancel</button>
            <button type="button" class="${confirmBtnCls}" data-sm-tor-action="confirm-portal-action"${busyAttr}>${esc(confirmLabel)}</button>
          </div>
        </div>`;
      }

      bodyHtml = `
        <div class="sm-unofficial-banner" role="note">${esc(UNOFFICIAL_BANNER_TEXT)}</div>
        ${portalConfirmHtml}

        <div class="sm-student-header-grid">
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Student ID</span>
            <span class="sm-meta-val">${esc(sid || "—")}</span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Full Name</span>
            <span class="sm-meta-val">${esc(fullName)}</span>
          </div>
          ${tor.email ? `<div class="sm-meta-box">
            <span class="sm-meta-lbl">Institutional Email</span>
            <span class="sm-meta-val">${esc(tor.email)}</span>
          </div>` : ""}
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Degree Program</span>
            <span class="sm-meta-val">${esc(tor.program_name || tor.program_code || "—")}</span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Curriculum Version</span>
            <span class="sm-meta-val">${esc(tor.curriculum_version || tor.curriculum_label || "Current Curriculum")}</span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Entry Term</span>
            <span class="sm-meta-val">${esc(tor.entry_term || "—")}</span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Current Year Level</span>
            <span class="sm-meta-val">${esc(formatYearLevel(tor.current_year_level_label || tor.current_year_level || tor.year_level))}</span>
          </div>
          <div class="sm-meta-box sm-meta-box-wide">
            <span class="sm-meta-lbl">Current Standing</span>
            <div class="sm-meta-val">
              <span class="${standingPillClass(standing)}">${esc(standing)}</span>
              ${isOnApprovedLoa ? ` <span class="sm-tor-loa-badge sm-pill">On Approved LOA</span>` : ""}
              ${reasons.length ? `<ul class="sm-reasons-list">${reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : `<span class="sm-cell-sub">On track with prescribed curriculum progression.</span>`}
            </div>
          </div>
          <div class="sm-meta-box sm-meta-box-wide">
            <span class="sm-meta-lbl">Delinquency Status &amp; Basis</span>
            <div class="sm-meta-val">
              <span class="${delinquencyPillClass(delinq)}">${esc(delinq)}</span>
              <div class="sm-cell-sub">${esc(basis)}</div>
            </div>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Residency Progress</span>
            <div class="sm-meta-val">
              ${esc(residencyLabel)}
              ${tor.residency_alert ? ` <span class="sm-pill is-residency">Residency Alert</span>` : ""}
              ${exceedsLoaAllowance ? ` <span class="sm-loa-warning-badge">${esc(loaAllowanceWarning)}</span>` : ""}
              ${residencyLines.length ? `<div class="sm-residency-sub">${residencyLines.map((ln) => `<div>${esc(ln)}</div>`).join("")}</div>` : ""}
            </div>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Units Earned / Required</span>
            <span class="sm-meta-val">${esc(required ? `${fmtUnits(earned)} / ${fmtUnits(required)}` : fmtUnits(earned))}</span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Cumulative GWA</span>
            <span class="sm-meta-val">${esc(tor.cgwa != null ? fmtNum(tor.cgwa, 2) : "N/A")}</span>
          </div>
        </div>

        ${renderManualGradeFormCard(tor)}

        <div class="sm-terms-list">
          ${terms.length ? terms.map((t, i) => (t && t.is_loa_term ? renderTorLoaCard(t, canManageLoa, sid) : renderTorTermCard(t, i, canManageManual, canManageLoa))).join("") : `<div class="sm-state-box">No chronological term enrollments found for this student.</div>`}
        </div>

        ${renderTorRevokedLoaPanel(tor)}
        ${renderRemovedCoursesPanel(tor, canManageManual)}
        ${renderTorNoticeHistorySection(tor)}
      `;
    }

    backdrop.innerHTML = `<div class="sm-modal-dialog" role="document">
      <div class="sm-modal-header">
        <div class="sm-modal-title-wrap">
          <h3 id="smTorModalTitle" class="sm-modal-title">Unofficial Transcript of Records — ${esc(fullName)}</h3>
          <div class="sm-modal-meta-badges">
            ${sid ? `<span class="sm-meta-badge">${esc(sid)}</span>` : ""}
            ${torPortalBadgeHtml}
            ${isOnApprovedLoa ? `<span class="sm-tor-loa-badge sm-pill">On Approved LOA</span>` : ""}
            ${torNoticeCount > 0 ? `<span class="sm-notice-count-pill">Issued (${esc(torNoticeCount)})</span>` : ""}
          </div>
        </div>
        <div class="sm-modal-actions">
          ${canManageStudent && sid ? `<button type="button" class="sm-btn sm-btn-edit-student sm-btn-sm" data-sm-tor-action="open-edit-student"${state.torPortalBusy ? " disabled" : ""}>Edit Student</button>` : ""}
          ${canManageStudent && sid ? (portalEnabled ? `<button type="button" class="sm-btn sm-btn-portal-disable sm-btn-sm" data-sm-tor-action="prompt-disable-portal"${state.torPortalBusy ? " disabled" : ""}>Disable Portal Access</button>` : `<button type="button" class="sm-btn sm-btn-portal-enable sm-btn-sm" data-sm-tor-action="prompt-enable-portal"${state.torPortalBusy ? " disabled" : ""}>Enable Portal Access</button>`) : ""}
          ${canManageStudent && sid ? `<button type="button" class="sm-btn sm-btn-portal-reset sm-btn-sm" data-sm-tor-action="prompt-reset-portal"${state.torPortalBusy ? " disabled" : ""}>Reset Portal Password</button>` : ""}
          ${sid ? `<button type="button" class="sm-btn sm-btn-primary sm-btn-sm" data-sm-tor-action="open-semester-report" data-sm-student-id="${esc(sid)}">&#128202; Generate Semester Report</button>` : ""}
          ${canManageLoa ? `<button type="button" class="sm-btn sm-btn-loa sm-btn-sm" data-sm-tor-action="open-record-loa">+ Record Leave of Absence</button>` : ""}
          ${canManageManual ? `<button type="button" class="sm-btn sm-btn-primary sm-btn-sm" data-sm-tor-action="open-add-grade">+ Add Semester / Term</button>` : ""}
          ${canIssueNotice ? `<button type="button" class="sm-btn sm-btn-notice sm-btn-sm" data-sm-tor-action="open-delinq-notice" data-sm-student-id="${esc(sid)}">Issue Notice of Scholastic Delinquency</button>` : ""}
          ${canHandoff ? `<button type="button" class="sm-btn sm-btn-pos sm-btn-sm" data-sm-tor-action="handoff-pos">Generate Plan of Study</button>` : ""}
          ${sid ? `<button type="button" class="sm-btn sm-btn-pdf sm-btn-sm" data-sm-tor-action="export-pdf" data-sm-student-id="${esc(sid)}">Export PDF (.pdf)</button>` : ""}
          ${sid ? `<button type="button" class="sm-btn sm-btn-docx sm-btn-sm" data-sm-tor-action="export-docx" data-sm-student-id="${esc(sid)}">Export Word (.docx)</button>` : ""}
          <button type="button" class="sm-btn-icon-close" data-sm-tor-action="close" aria-label="Close modal">&times;</button>
        </div>
      </div>

      <div class="sm-modal-body">
        ${bodyHtml}
      </div>

      <div class="sm-modal-footer">
        <div class="sm-footer-note">
          ${tor && tor.generated_at_pst ? `Generated: ${esc(tor.generated_at_pst)}` : "Internal academic monitoring record only."}
        </div>
        <div class="sm-modal-actions">
          ${canHandoff ? `<button type="button" class="sm-btn sm-btn-pos sm-btn-sm" data-sm-tor-action="handoff-pos">Generate Plan of Study</button>` : ""}
          ${sid ? `<button type="button" class="sm-btn sm-btn-pdf sm-btn-sm" data-sm-tor-action="export-pdf" data-sm-student-id="${esc(sid)}">Export PDF (.pdf)</button>` : ""}
          ${sid ? `<button type="button" class="sm-btn sm-btn-docx sm-btn-sm" data-sm-tor-action="export-docx" data-sm-student-id="${esc(sid)}">Export Word (.docx)</button>` : ""}
          <button type="button" class="sm-btn sm-btn-close sm-btn-sm" data-sm-tor-action="close">Close</button>
        </div>
      </div>
    </div>`;
  }

  async function openTorModal(studentId) {
    const sid = String(studentId || "").trim();
    if (!sid) return;
    hideBasisPopover();
    state.torLoading = true;
    state.torError = "";
    state.torData = null;
    state.torExpandedClos = {};
    state.torRemovedCoursesExpanded = false;
    state.torRevokedLoaExpanded = false;
    state.selectedTorTermKey = "";
    state.torPortalConfirmAction = "";
    state.torPortalBusy = false;
    resetManualFormState();
    ensureTorBackdrop();
    renderTorModal();

    try {
      const res = await fetch(`/api/student-monitoring/students/${encodeURIComponent(sid)}/tor`, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        const msg = (data && (data.error || data.message)) || `Failed to load TOR (HTTP ${res.status})`;
        throw new Error(msg);
      }
      state.torData = data;
      state.selectedTorTermKey = resolveSelectedOrLatestTorTermKey(data);
    } catch (err) {
      state.torError = err && err.message ? err.message : "Unable to load student TOR record.";
    } finally {
      state.torLoading = false;
      renderTorModal();
    }
  }

  function closeTorModal() {
    if (state.studentModalEl && state.studentModalMode === "edit") closeStudentModal();
    if (state.loaModalEl) closeLoaModal();
    if (state.torModalEl && state.torModalEl.parentNode) {
      state.torModalEl.parentNode.removeChild(state.torModalEl);
    }
    state.torModalEl = null;
    state.torData = null;
    state.torLoading = false;
    state.torError = "";
    state.torExpandedClos = {};
    state.torRemovedCoursesExpanded = false;
    state.torRevokedLoaExpanded = false;
    state.selectedTorTermKey = "";
    state.torPortalConfirmAction = "";
    state.torPortalBusy = false;
    resetManualFormState();
    unlockBodyScrollIfNoneOpen();
    unbindGlobalListenersIfNoneOpen();
  }

  async function refreshTorData(studentId) {
    const sid = String(studentId || (state.torData && state.torData.student_id) || "").trim();
    if (!sid || !state.torModalEl) return;
    try {
      const res = await fetch(`/api/student-monitoring/students/${encodeURIComponent(sid)}/tor`, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      const data = await res.json().catch(() => null);
      if (res.ok && data) {
        state.torData = data;
        if (!state.selectedTorTermKey) {
          state.selectedTorTermKey = resolveSelectedOrLatestTorTermKey(data);
        }
        renderTorModal();
      }
    } catch (_) {}
  }

  async function toggleStudentPortalAccess(enabled) {
    const tor = state.torData;
    const sid = tor && tor.student_id ? String(tor.student_id).trim() : "";
    if (!tor || !tor.can_manage_students || !sid || state.torPortalBusy) return;

    state.torPortalBusy = true;
    renderTorModal();
    try {
      const res = await fetch(
        `/api/student-monitoring/students/${encodeURIComponent(sid)}/portal-access`,
        {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: buildJsonHeaders(true),
          body: JSON.stringify({ enabled: Boolean(enabled) }),
        }
      );
      const data = await res.json().catch(() => null);
      if (!res.ok || !data || data.success === false) {
        throw new Error(
          (data && (data.error || data.message)) ||
            `Failed to update portal access (HTTP ${res.status})`
        );
      }
      state.torPortalConfirmAction = "";
      state.torPortalBusy = false;
      const revoked = Number(data.revoked_sessions || 0);
      const msg = enabled
        ? "Student Portal access enabled."
        : revoked > 0
          ? `Student Portal access disabled (${revoked} active ${revoked === 1 ? "session" : "sessions"} revoked).`
          : "Student Portal access disabled.";
      toast(msg, "success");
      await refreshTorData(sid);
      refresh();
    } catch (err) {
      state.torPortalBusy = false;
      toast(
        err && err.message ? err.message : "Unable to update Student Portal access.",
        "error"
      );
      renderTorModal();
    }
  }

  async function resetStudentPortalPassword() {
    const tor = state.torData;
    const sid = tor && tor.student_id ? String(tor.student_id).trim() : "";
    if (!tor || !tor.can_manage_students || !sid || state.torPortalBusy) return;

    state.torPortalBusy = true;
    renderTorModal();
    try {
      const res = await fetch(
        `/api/student-monitoring/students/${encodeURIComponent(sid)}/reset-portal-access`,
        {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: buildJsonHeaders(true),
          body: JSON.stringify({}),
        }
      );
      const data = await res.json().catch(() => null);
      if (!res.ok || !data || data.success === false) {
        throw new Error(
          (data && (data.error || data.message)) ||
            `Failed to reset portal password (HTTP ${res.status})`
        );
      }
      state.torPortalConfirmAction = "";
      state.torPortalBusy = false;
      await refreshTorData(sid);
      refresh();
      if (data.provisioning && data.provisioning.temporary_password) {
        openCredentialsModal(data.student || tor, data.provisioning);
      } else {
        toast("Student Portal access reset successfully.", "success");
      }
    } catch (err) {
      state.torPortalBusy = false;
      toast(
        err && err.message ? err.message : "Unable to reset Student Portal password.",
        "error"
      );
      renderTorModal();
    }
  }

  /* ==========================================================================
     Add / Edit Student Modal (Portal-mounted on document.body)
     ========================================================================== */
  function createDefaultStudentDraft(mode, existing) {
    const scope = getActiveProgramScope(existing);
    const defaultProg = scope.isProgramLocked
      ? (scope.allowedPrograms[0] ? scope.allowedPrograms[0].value : "")
      : (scope.allowedPrograms.length === 1
          ? scope.allowedPrograms[0].value
          : (state.filters.program || (scope.allowedPrograms[0] && scope.allowedPrograms[0].value) || (scope.availablePrograms[0] && scope.availablePrograms[0].value) || ""));

    if (mode === "edit" && existing && typeof existing === "object") {
      const normYear = formatYearLevel(
        existing.current_year_level_label || existing.current_year_level || existing.year_level || "1st Year"
      );
      const rawSem = String(existing.entry_semester || "1st Semester").trim();
      const normSem = rawSem === "Midyear Term" ? "Midyear" : (rawSem || "1st Semester");
      return {
        student_id: String(existing.student_id || "").trim(),
        confirm_nonstandard_id: false,
        last_name: String(existing.last_name || "").trim(),
        first_name: String(existing.first_name || "").trim(),
        middle_name: String(existing.middle_name || "").trim(),
        suffix: String(existing.suffix || "").trim(),
        email: String(existing.email || "").trim(),
        program_code: String(existing.program_code || existing.program || defaultProg).trim(),
        year_level: STUDENT_YEAR_LEVEL_OPTIONS.includes(normYear) ? normYear : "1st Year",
        entry_academic_year: String(existing.entry_academic_year || "").trim(),
        entry_semester: STUDENT_ENTRY_SEM_OPTIONS.includes(normSem) ? normSem : "1st Semester",
        curriculum_version: String(existing.curriculum_version || "").trim(),
        grant_portal_access: existing.portal_access_enabled !== false,
      };
    }

    const defaultAy =
      (state.filters && state.filters.academic_year) ||
      (Array.isArray(state.filtersOptions && state.filtersOptions.academic_years) && state.filtersOptions.academic_years[0]) ||
      "2026-2027";
    return {
      student_id: "",
      confirm_nonstandard_id: false,
      last_name: "",
      first_name: "",
      middle_name: "",
      suffix: "",
      email: "",
      program_code: defaultProg,
      year_level: "1st Year",
      entry_academic_year: String(defaultAy || "2026-2027").trim(),
      entry_semester: "1st Semester",
      curriculum_version: "",
      grant_portal_access: true,
    };
  }

  function syncStudentDraftFromDom() {
    const doc = getDoc();
    if (!doc) return;
    if (!state.studentDraft) {
      state.studentDraft = createDefaultStudentDraft(state.studentModalMode, null);
    }
    const d = state.studentDraft;
    const textMap = {
      smStuStudentId: "student_id",
      smStuLastName: "last_name",
      smStuFirstName: "first_name",
      smStuMiddleName: "middle_name",
      smStuSuffix: "suffix",
      smStuEmail: "email",
      smStuProgram: "program_code",
      smStuYearLevel: "year_level",
      smStuEntryAy: "entry_academic_year",
      smStuEntrySem: "entry_semester",
      smStuCurriculumVersion: "curriculum_version",
    };
    Object.keys(textMap).forEach((id) => {
      const el = doc.getElementById(id);
      if (el && !el.disabled) {
        d[textMap[id]] = el.value != null ? String(el.value) : "";
      }
    });
    const confirmEl = doc.getElementById("smStuConfirmNonstandard");
    if (confirmEl) {
      d.confirm_nonstandard_id = Boolean(confirmEl.checked);
    }
    const portalEl = doc.getElementById("smStuGrantPortal");
    if (portalEl) {
      d.grant_portal_access = Boolean(portalEl.checked);
    }
  }

  function updateNonstandardIdNoticeDom() {
    const doc = getDoc();
    if (!doc) return;
    const container = doc.getElementById("smStuIdWarningWrap");
    if (!container || state.studentModalMode === "edit") return;
    const d = state.studentDraft || {};
    const rawId = String(d.student_id || "").trim();
    const showWarn =
      (rawId.length > 0 && !isStandardStudentId(rawId)) ||
      state.studentForceShowNonstandard;
    if (!showWarn) {
      container.innerHTML = "";
      return;
    }
    const dis = state.studentSaving ? " disabled" : "";
    container.innerHTML = `<div class="sm-inline-warning" role="alert">
      <div><strong>Non-standard / Legacy Student ID detected:</strong> Standard USeP format is <code>YYYY-NNNNN</code> (e.g., <code>2026-00123</code>).</div>
      <label class="sm-inline-warning-check">
        <input id="smStuConfirmNonstandard" type="checkbox"${d.confirm_nonstandard_id ? " checked" : ""}${dis} />
        <span>Confirm legacy / non-standard Student ID (groups under Other / Unclassified IDs)</span>
      </label>
    </div>`;
  }

  function ensureStudentBackdrop() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
    ensureStudentMgmtStyles();
    if (state.studentModalEl && state.studentModalEl.parentNode) return state.studentModalEl;

    const existing = doc.getElementById(STUDENT_BACKDROP_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }

    const backdrop = doc.createElement("div");
    backdrop.id = STUDENT_BACKDROP_ID;
    backdrop.className = "sm-modal-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "smStudentModalTitle");

    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        closeStudentModal();
        return;
      }
      const btn = findClosest(e && e.target, "[data-sm-student-action]");
      if (!btn) return;
      const action = btn.getAttribute("data-sm-student-action");
      if (action === "close") {
        closeStudentModal();
      } else if (action === "submit") {
        submitStudentForm();
      }
    });

    backdrop.addEventListener("input", (e) => {
      const el = e && e.target;
      if (!el || !el.id || !el.id.startsWith("smStu")) return;
      syncStudentDraftFromDom();
      if (el.id === "smStuStudentId") {
        const raw = String(el.value || "").trim();
        if (isStandardStudentId(raw) || raw === "") {
          state.studentForceShowNonstandard = false;
          if (state.studentDraft) state.studentDraft.confirm_nonstandard_id = false;
        }
        updateNonstandardIdNoticeDom();
      }
    });

    backdrop.addEventListener("change", (e) => {
      const el = e && e.target;
      if (!el || !el.id || !el.id.startsWith("smStu")) return;
      syncStudentDraftFromDom();
      if (el.id === "smStuGrantPortal") {
        const reqMark = doc.getElementById("smStuEmailReqMark");
        if (reqMark) {
          reqMark.textContent = el.checked ? " *" : " (Optional)";
        }
      }
    });

    backdrop.addEventListener("submit", (e) => {
      e.preventDefault();
      submitStudentForm();
    });

    doc.body.appendChild(backdrop);
    state.studentModalEl = backdrop;
    lockBodyScroll();
    bindGlobalListeners();
    return backdrop;
  }

  function renderStudentModal() {
    const backdrop = state.studentModalEl;
    if (!backdrop) return;

    const isEdit = state.studentModalMode === "edit";
    const d = state.studentDraft || createDefaultStudentDraft(state.studentModalMode, null);
    const scope = state.studentProgramScope || getActiveProgramScope(null);
    const dis = state.studentSaving ? " disabled" : "";
    const title = isEdit ? "Edit Student Details" : "Add Student";
    const submitLabel = state.studentSaving
      ? (isEdit ? "Saving..." : "Creating...")
      : (isEdit ? "Save Changes" : "Create Student");

    const isProgLocked = Boolean(scope.isProgramLocked);
    let progOptions = isProgLocked
      ? (scope.allowedPrograms.length ? scope.allowedPrograms : scope.availablePrograms)
      : (scope.allowedPrograms.length ? scope.allowedPrograms : scope.availablePrograms);
    if (!progOptions.length && d.program_code) {
      progOptions = [{ value: d.program_code, label: d.program_code }];
    }
    const selectedProg = isProgLocked && scope.allowedPrograms[0]
      ? scope.allowedPrograms[0].value
      : (d.program_code || (progOptions[0] ? progOptions[0].value : ""));
    if (d.program_code !== selectedProg) {
      d.program_code = selectedProg;
    }

    const progSelectOpts = progOptions
      .map(
        (opt) =>
          `<option value="${esc(opt.value)}"${selectedProg === opt.value ? " selected" : ""}>${esc(opt.label)}</option>`
      )
      .join("");

    const yearOpts = STUDENT_YEAR_LEVEL_OPTIONS.map(
      (yl) => `<option value="${esc(yl)}"${d.year_level === yl ? " selected" : ""}>${esc(yl)}</option>`
    ).join("");

    const semOpts = STUDENT_ENTRY_SEM_OPTIONS.map(
      (s) => `<option value="${esc(s)}"${d.entry_semester === s ? " selected" : ""}>${esc(s)}</option>`
    ).join("");

    const ayOptionsSet = new Set(MANUAL_AY_OPTIONS);
    if (Array.isArray(state.filtersOptions && state.filtersOptions.academic_years)) {
      state.filtersOptions.academic_years.forEach((y) => {
        if (y) ayOptionsSet.add(String(y));
      });
    }
    if (d.entry_academic_year) ayOptionsSet.add(String(d.entry_academic_year));
    const ayDatalist = Array.from(ayOptionsSet)
      .sort()
      .map((y) => `<option value="${esc(y)}"></option>`)
      .join("");

    const rawId = String(d.student_id || "").trim();
    const showNonstdWarn =
      !isEdit &&
      ((rawId.length > 0 && !isStandardStudentId(rawId)) ||
        state.studentForceShowNonstandard);

    const emailReqText = !isEdit && d.grant_portal_access ? " *" : (!isEdit ? " (Optional)" : "");

    const portalSectionHtml = isEdit
      ? `<div class="sm-form-field sm-form-field-full">
          <div class="sm-portal-readonly-box">
            <span><strong>Student Portal Access:</strong> Managed from the Unofficial TOR header (Disable / Enable / Reset Password).</span>
            ${renderPortalBadge(state.torData || { portal_access_enabled: d.grant_portal_access })}
          </div>
        </div>`
      : `<div class="sm-form-field sm-form-field-full">
          <div class="sm-portal-consent-box">
            <label class="sm-portal-consent-check">
              <input id="smStuGrantPortal" type="checkbox"${d.grant_portal_access ? " checked" : ""}${dis} />
              <span>Grant Student Portal Access</span>
            </label>
            <div>Enables live Student Portal sign-in via <strong>@usep.edu.ph Google Sign-In</strong> and generates a <strong>one-time temporary password</strong> that the student must change on first sign-in.</div>
          </div>
        </div>`;

    backdrop.innerHTML = `<div class="sm-modal-dialog sm-student-dialog" role="document">
      <div class="sm-modal-header">
        <div class="sm-modal-title-wrap">
          <h3 id="smStudentModalTitle" class="sm-modal-title">${esc(title)}</h3>
          ${isEdit && state.studentEditId ? `<div class="sm-modal-meta-badges"><span class="sm-meta-badge">${esc(state.studentEditId)}</span></div>` : `<div class="sm-modal-meta-badges"><span class="sm-meta-badge sm-meta-badge-muted">Manual Monitoring Entry</span></div>`}
        </div>
        <div class="sm-modal-actions">
          <button type="button" class="sm-btn-icon-close" data-sm-student-action="close" aria-label="Close student modal"${dis}>&times;</button>
        </div>
      </div>

      <form id="smStudentForm" class="sm-modal-body" novalidate>
        ${state.studentError ? `<div class="sm-manual-error" role="alert">${esc(state.studentError)}</div>` : ""}

        <div class="sm-form-grid">
          <div class="sm-form-field sm-form-field-full">
            <label class="sm-filter-label" for="smStuStudentId">Student ID *</label>
            <input id="smStuStudentId" type="text" class="sm-input" placeholder="e.g. 2026-00123" value="${esc(d.student_id)}" autocomplete="off"${isEdit ? " readonly" : ""}${dis} />
            <div class="sm-form-help">${isEdit ? "Student ID is locked and cannot be changed after creation." : "Standard format: YYYY-NNNNN (e.g., 2026-00123)."}</div>
            <div id="smStuIdWarningWrap">${showNonstdWarn ? `<div class="sm-inline-warning" role="alert">
              <div><strong>Non-standard / Legacy Student ID detected:</strong> Standard USeP format is <code>YYYY-NNNNN</code> (e.g., <code>2026-00123</code>).</div>
              <label class="sm-inline-warning-check">
                <input id="smStuConfirmNonstandard" type="checkbox"${d.confirm_nonstandard_id ? " checked" : ""}${dis} />
                <span>Confirm legacy / non-standard Student ID (groups under Other / Unclassified IDs)</span>
              </label>
            </div>` : ""}</div>
          </div>

          <div class="sm-form-field">
            <label class="sm-filter-label" for="smStuLastName">Last Name *</label>
            <input id="smStuLastName" type="text" class="sm-input" placeholder="e.g. Dela Cruz" value="${esc(d.last_name)}" autocomplete="off"${dis} />
          </div>
          <div class="sm-form-field">
            <label class="sm-filter-label" for="smStuFirstName">First Name *</label>
            <input id="smStuFirstName" type="text" class="sm-input" placeholder="e.g. Juan" value="${esc(d.first_name)}" autocomplete="off"${dis} />
          </div>
          <div class="sm-form-field">
            <label class="sm-filter-label" for="smStuMiddleName">Middle Name</label>
            <input id="smStuMiddleName" type="text" class="sm-input" placeholder="Optional" value="${esc(d.middle_name)}" autocomplete="off"${dis} />
          </div>
          <div class="sm-form-field">
            <label class="sm-filter-label" for="smStuSuffix">Suffix</label>
            <input id="smStuSuffix" type="text" class="sm-input" placeholder="e.g. Jr., III (Optional)" value="${esc(d.suffix)}" autocomplete="off"${dis} />
          </div>

          <div class="sm-form-field sm-form-field-full">
            <label class="sm-filter-label" for="smStuEmail">Institutional Email<span id="smStuEmailReqMark">${esc(emailReqText)}</span></label>
            <input id="smStuEmail" type="email" class="sm-input" placeholder="student@usep.edu.ph" value="${esc(d.email)}" autocomplete="off"${dis} />
            <div class="sm-form-help">Must be a valid <strong>@usep.edu.ph</strong> email address when Student Portal Access is enabled.</div>
          </div>

          <div class="sm-form-field">
            <label class="sm-filter-label" for="smStuProgram">Degree Program *</label>
            <select id="smStuProgram" class="sm-select"${isProgLocked ? " disabled" : ""}${dis}>
              ${progSelectOpts || '<option value="">No programs available</option>'}
            </select>
            ${isProgLocked ? `<div class="sm-form-lock-note">Locked to your assigned program</div>` : ""}
          </div>
          <div class="sm-form-field">
            <label class="sm-filter-label" for="smStuYearLevel">Year Level *</label>
            <select id="smStuYearLevel" class="sm-select"${dis}>${yearOpts}</select>
          </div>

          <div class="sm-form-field">
            <label class="sm-filter-label" for="smStuEntryAy">Entry Academic Year *</label>
            <input id="smStuEntryAy" type="text" list="smStuAyList" class="sm-input" placeholder="e.g. 2026-2027" value="${esc(d.entry_academic_year)}" autocomplete="off"${dis} />
            <datalist id="smStuAyList">${ayDatalist}</datalist>
          </div>
          <div class="sm-form-field">
            <label class="sm-filter-label" for="smStuEntrySem">Entry Semester *</label>
            <select id="smStuEntrySem" class="sm-select"${dis}>${semOpts}</select>
          </div>

          <div class="sm-form-field sm-form-field-full">
            <label class="sm-filter-label" for="smStuCurriculumVersion">Curriculum Version (Optional)</label>
            <input id="smStuCurriculumVersion" type="text" class="sm-input" placeholder="e.g. 2024 Curriculum" value="${esc(d.curriculum_version)}" autocomplete="off"${dis} />
          </div>

          ${portalSectionHtml}
        </div>
      </form>

      <div class="sm-modal-footer">
        <div class="sm-footer-note">${isEdit ? "Changes update the student's monitoring profile immediately." : "New students start with standing \"New / No Grades Yet\" until grades are encoded."}</div>
        <div class="sm-modal-actions">
          <button type="button" class="sm-btn sm-btn-close sm-btn-sm" data-sm-student-action="close"${dis}>Cancel</button>
          <button type="button" class="sm-btn sm-btn-primary sm-btn-sm" data-sm-student-action="submit"${dis}>${esc(submitLabel)}</button>
        </div>
      </div>
    </div>`;
  }

  function openAddStudentModal() {
    if (!state.canManageStudents) {
      toast("You do not have permission to add students.", "warning");
      return;
    }
    hideBasisPopover();
    state.studentModalMode = "add";
    state.studentEditId = "";
    state.studentSaving = false;
    state.studentError = "";
    state.studentForceShowNonstandard = false;
    state.studentProgramScope = getActiveProgramScope(null);
    state.studentDraft = createDefaultStudentDraft("add", null);
    ensureStudentBackdrop();
    renderStudentModal();
  }

  function openEditStudentModal(record) {
    const rec = record && typeof record === "object" ? record : state.torData;
    const canManage = Boolean((rec && rec.can_manage_students) || state.canManageStudents);
    if (!canManage || !rec || !rec.student_id) {
      toast("You do not have permission to edit this student.", "warning");
      return;
    }
    hideBasisPopover();
    state.studentModalMode = "edit";
    state.studentEditId = String(rec.student_id).trim();
    state.studentSaving = false;
    state.studentError = "";
    state.studentForceShowNonstandard = false;
    state.studentProgramScope = getActiveProgramScope(rec);
    state.studentDraft = createDefaultStudentDraft("edit", rec);
    ensureStudentBackdrop();
    renderStudentModal();
  }

  function closeStudentModal() {
    if (state.studentModalEl && state.studentModalEl.parentNode) {
      state.studentModalEl.parentNode.removeChild(state.studentModalEl);
    }
    state.studentModalEl = null;
    state.studentModalMode = "add";
    state.studentEditId = "";
    state.studentSaving = false;
    state.studentError = "";
    state.studentForceShowNonstandard = false;
    state.studentDraft = null;
    state.studentProgramScope = null;
    unlockBodyScrollIfNoneOpen();
    unbindGlobalListenersIfNoneOpen();
  }

  async function submitStudentForm() {
    if (state.studentSaving) return;
    syncStudentDraftFromDom();
    const isEdit = state.studentModalMode === "edit";
    const d = state.studentDraft || {};
    const scope = state.studentProgramScope || getActiveProgramScope(null);

    const studentId = String(isEdit ? state.studentEditId : d.student_id || "").trim();
    const lastName = String(d.last_name || "").trim();
    const firstName = String(d.first_name || "").trim();
    const middleName = String(d.middle_name || "").trim();
    const suffix = String(d.suffix || "").trim();
    const email = String(d.email || "").trim().toLowerCase();
    const programCode = scope.isProgramLocked && scope.allowedPrograms[0]
      ? scope.allowedPrograms[0].value
      : String(d.program_code || "").trim();
    const yearLevel = String(d.year_level || "1st Year").trim();
    const entryAy = String(d.entry_academic_year || "").trim();
    const entrySem = String(d.entry_semester || "1st Semester").trim();
    const curriculumVersion = String(d.curriculum_version || "").trim();
    const grantPortal = Boolean(d.grant_portal_access);

    if (!isEdit && !studentId) {
      state.studentError = "Student ID is required.";
      renderStudentModal();
      return;
    }
    if (!isEdit && !isStandardStudentId(studentId) && !d.confirm_nonstandard_id) {
      state.studentForceShowNonstandard = true;
      state.studentError = "Please confirm the legacy / non-standard Student ID checkbox to continue.";
      renderStudentModal();
      return;
    }
    if (!lastName || !firstName) {
      state.studentError = "Last Name and First Name are required.";
      renderStudentModal();
      return;
    }
    if (!isEdit && grantPortal) {
      if (!email) {
        state.studentError = "Institutional Email (@usep.edu.ph) is required when Student Portal Access is enabled.";
        renderStudentModal();
        return;
      }
      if (!/@usep\.edu\.ph$/i.test(email)) {
        state.studentError = "Institutional Email must end with @usep.edu.ph.";
        renderStudentModal();
        return;
      }
    } else if (email && !/@usep\.edu\.ph$/i.test(email)) {
      state.studentError = "Institutional Email must end with @usep.edu.ph.";
      renderStudentModal();
      return;
    }
    if (!programCode) {
      state.studentError = "Degree Program is required.";
      renderStudentModal();
      return;
    }
    if (!entryAy) {
      state.studentError = "Entry Academic Year is required (e.g., 2026-2027).";
      renderStudentModal();
      return;
    }

    const payload = isEdit
      ? {
          last_name: lastName,
          first_name: firstName,
          middle_name: middleName,
          suffix,
          email,
          program_code: programCode,
          year_level: yearLevel,
          entry_academic_year: entryAy,
          entry_semester: entrySem,
          curriculum_version: curriculumVersion,
        }
      : {
          student_id: studentId,
          confirm_nonstandard_id: Boolean(d.confirm_nonstandard_id),
          last_name: lastName,
          first_name: firstName,
          middle_name: middleName,
          suffix,
          email,
          program_code: programCode,
          year_level: yearLevel,
          entry_academic_year: entryAy,
          entry_semester: entrySem,
          curriculum_version: curriculumVersion,
          grant_portal_access: grantPortal,
        };

    const url = isEdit
      ? `/api/student-monitoring/students/${encodeURIComponent(studentId)}`
      : "/api/student-monitoring/students";
    const method = isEdit ? "PUT" : "POST";

    state.studentSaving = true;
    state.studentError = "";
    renderStudentModal();

    try {
      const res = await fetch(url, {
        method,
        credentials: "same-origin",
        cache: "no-store",
        headers: buildJsonHeaders(true),
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data || data.success === false) {
        if (data && data.error_code === "nonstandard_id_confirmation_required") {
          state.studentForceShowNonstandard = true;
        }
        state.studentSaving = false;
        state.studentError =
          (data && (data.error || data.message)) ||
          `Failed to ${isEdit ? "update" : "create"} student (HTTP ${res.status})`;
        renderStudentModal();
        return;
      }

      const savedStudent = data.student || null;
      const provisioning = data.provisioning || null;
      closeStudentModal();

      if (isEdit) {
        toast("Student details updated.", "success");
        if (state.torModalEl && state.torData && String(state.torData.student_id || "") === studentId) {
          await refreshTorData(studentId);
        }
        refresh();
      } else {
        refresh();
        if (provisioning && provisioning.temporary_password) {
          openCredentialsModal(savedStudent || payload, provisioning);
        } else {
          toast("Student added to monitoring directory.", "success");
        }
      }
    } catch (err) {
      state.studentSaving = false;
      state.studentError =
        err && err.message
          ? err.message
          : `Network error while ${isEdit ? "updating" : "creating"} student.`;
      renderStudentModal();
    }
  }

  /* ==========================================================================
     One-Time Portal Credentials Modal (Portal-mounted on document.body)
     SECURITY: Temporary password exists ONLY in memory while modal is open and
     is explicitly wiped immediately on close. NEVER stored in Web Storage or logs.
     ========================================================================== */
  function ensureCredentialsBackdrop() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
    ensureStudentMgmtStyles();
    if (state.credModalEl && state.credModalEl.parentNode) return state.credModalEl;

    const existing = doc.getElementById(CREDENTIALS_BACKDROP_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }

    const backdrop = doc.createElement("div");
    backdrop.id = CREDENTIALS_BACKDROP_ID;
    backdrop.className = "sm-modal-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "smCredModalTitle");

    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        closeCredentialsModal();
        return;
      }
      const btn = findClosest(e && e.target, "[data-sm-cred-action]");
      if (!btn) return;
      const action = btn.getAttribute("data-sm-cred-action");
      if (action === "close") {
        closeCredentialsModal();
      } else if (action === "toggle-pw") {
        state.credPasswordVisible = !state.credPasswordVisible;
        renderCredentialsModal();
      } else if (action === "copy") {
        copyCredentialsToClipboard();
      }
    });

    doc.body.appendChild(backdrop);
    state.credModalEl = backdrop;
    lockBodyScroll();
    bindGlobalListeners();
    return backdrop;
  }

  function renderCredentialsModal() {
    const backdrop = state.credModalEl;
    if (!backdrop || !state.credData) return;
    const c = state.credData;
    const loginUrl = String(c.portal_login_url || "/student/login");
    const safeLoginUrl = /^(https?:\/\/|\/)/i.test(loginUrl) ? loginUrl : "/student/login";
    const pwType = state.credPasswordVisible ? "text" : "password";
    const toggleLbl = state.credPasswordVisible ? "Hide" : "Show";
    const copyLbl = state.credCopied ? "Copied!" : "Copy Credentials";

    backdrop.innerHTML = `<div class="sm-modal-dialog sm-cred-dialog" role="document">
      <div class="sm-modal-header">
        <div class="sm-modal-title-wrap">
          <h3 id="smCredModalTitle" class="sm-modal-title">One-Time Student Portal Credentials</h3>
          <div class="sm-modal-meta-badges">
            <span class="sm-meta-badge">${esc(c.student_id || "—")}</span>
            ${c.full_name ? `<span class="sm-meta-badge sm-meta-badge-muted">${esc(c.full_name)}</span>` : ""}
          </div>
        </div>
        <div class="sm-modal-actions">
          <button type="button" class="sm-btn-icon-close" data-sm-cred-action="close" aria-label="Close credentials modal">&times;</button>
        </div>
      </div>

      <div class="sm-modal-body">
        <div class="sm-cred-security-notice" role="alert">
          Shown once only — share securely with the student. Password change is required on first sign-in.
        </div>

        <div class="sm-cred-grid">
          <div class="sm-cred-row">
            <span class="sm-cred-lbl">Student ID</span>
            <span class="sm-cred-val">${esc(c.student_id || "—")}</span>
          </div>
          <div class="sm-cred-row">
            <span class="sm-cred-lbl">Institutional Email</span>
            <span class="sm-cred-val">${esc(c.email || "—")}</span>
          </div>
          <div class="sm-cred-row">
            <span class="sm-cred-lbl">Student Portal Sign-In URL</span>
            <span class="sm-cred-val"><a href="${esc(safeLoginUrl)}" target="_blank" rel="noopener noreferrer">${esc(safeLoginUrl)}</a></span>
          </div>
          <div class="sm-cred-row">
            <span class="sm-cred-lbl">Temporary Password</span>
            <div class="sm-cred-pw-wrap">
              <input id="smCredTempPasswordField" type="${pwType}" class="sm-cred-pw-input" value="${esc(c.temporary_password || "")}" readonly autocomplete="off" spellcheck="false" aria-label="One-time temporary password" />
              <button type="button" class="sm-btn sm-btn-secondary sm-btn-sm" data-sm-cred-action="toggle-pw">${esc(toggleLbl)}</button>
            </div>
          </div>
        </div>
      </div>

      <div class="sm-modal-footer">
        <div class="sm-footer-note">Closing this window clears the temporary password immediately.</div>
        <div class="sm-modal-actions">
          <button type="button" class="sm-btn sm-btn-primary sm-btn-sm" data-sm-cred-action="copy">${esc(copyLbl)}</button>
          <button type="button" class="sm-btn sm-btn-close sm-btn-sm" data-sm-cred-action="close">Close &amp; Clear</button>
        </div>
      </div>
    </div>`;
  }

  function openCredentialsModal(student, provisioning) {
    if (!provisioning || !provisioning.temporary_password) return;
    const stu = student && typeof student === "object" ? student : {};
    const fullName =
      String(stu.full_name || "").trim() ||
      [stu.first_name, stu.middle_name, stu.last_name, stu.suffix].filter(Boolean).join(" ").trim();
    const loginPath = String(provisioning.portal_login_url || "/student/login").trim() || "/student/login";

    state.credData = {
      student_id: String(stu.student_id || "").trim(),
      full_name: fullName,
      email: String(provisioning.google_oauth_email || stu.email || "").trim(),
      portal_login_url: loginPath,
      temporary_password: String(provisioning.temporary_password),
    };
    state.credPasswordVisible = false;
    state.credCopied = false;
    if (state.credCopyTimer) {
      clearTimeout(state.credCopyTimer);
      state.credCopyTimer = null;
    }
    ensureCredentialsBackdrop();
    renderCredentialsModal();
  }

  function copyCredentialsToClipboard() {
    if (!state.credData) return;
    const c = state.credData;
    const origin =
      globalScope.location && globalScope.location.origin ? globalScope.location.origin : "";
    const fullUrl =
      /^https?:\/\//i.test(c.portal_login_url) || !origin
        ? c.portal_login_url
        : `${origin}${c.portal_login_url.startsWith("/") ? "" : "/"}${c.portal_login_url}`;
    const text = [
      "USeP College of Engineering — Student Portal Credentials",
      `Student ID: ${c.student_id}`,
      `Email: ${c.email}`,
      `Portal URL: ${fullUrl}`,
      `Temporary Password: ${c.temporary_password}`,
      "",
      "Note: Password change is required on first sign-in.",
    ].join("\n");

    const markCopied = () => {
      state.credCopied = true;
      toast("Credentials copied to clipboard.", "success");
      renderCredentialsModal();
      if (state.credCopyTimer) clearTimeout(state.credCopyTimer);
      state.credCopyTimer = setTimeout(() => {
        state.credCopyTimer = null;
        if (state.credData) {
          state.credCopied = false;
          renderCredentialsModal();
        }
      }, 2500);
    };

    const nav = globalScope.navigator;
    if (nav && nav.clipboard && typeof nav.clipboard.writeText === "function") {
      nav.clipboard.writeText(text).then(markCopied).catch(() => {
        fallbackCopyText(text, markCopied);
      });
    } else {
      fallbackCopyText(text, markCopied);
    }
  }

  function fallbackCopyText(text, onSuccess) {
    const doc = getDoc();
    if (!doc || !doc.body) return;
    const ta = doc.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "readonly");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    ta.style.opacity = "0";
    doc.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = Boolean(doc.execCommand("copy"));
    } catch (_) {
      ok = false;
    }
    ta.value = "";
    if (ta.parentNode) ta.parentNode.removeChild(ta);
    if (ok && typeof onSuccess === "function") {
      onSuccess();
    } else {
      toast("Unable to copy automatically. Please reveal and copy the password manually.", "warning");
    }
  }

  function closeCredentialsModal() {
    if (state.credCopyTimer) {
      clearTimeout(state.credCopyTimer);
      state.credCopyTimer = null;
    }
    const doc = getDoc();
    if (doc) {
      const pwEl = doc.getElementById("smCredTempPasswordField");
      if (pwEl) pwEl.value = "";
    }
    if (state.credModalEl) {
      state.credModalEl.innerHTML = "";
      if (state.credModalEl.parentNode) {
        state.credModalEl.parentNode.removeChild(state.credModalEl);
      }
    }
    if (state.credData) {
      state.credData.temporary_password = "";
      state.credData.email = "";
      state.credData.student_id = "";
      state.credData.full_name = "";
      state.credData.portal_login_url = "";
    }
    state.credModalEl = null;
    state.credData = null;
    state.credPasswordVisible = false;
    state.credCopied = false;
    unlockBodyScrollIfNoneOpen();
    unbindGlobalListenersIfNoneOpen();
  }

  /* ==========================================================================
     Record / Edit Leave of Absence (LOA) Modal (Portal-mounted on document.body)
     ========================================================================== */
  function createDefaultLoaDraft(editRec) {
    if (editRec && typeof editRec === "object") {
      return {
        duration_type: editRec.duration_type === "1_school_year" ? "1_school_year" : "1_semester",
        academic_year: String(editRec.academic_year || "").trim(),
        semester: String(editRec.semester || "1st Semester").trim() || "1st Semester",
        is_cross_ay: Boolean(editRec.is_cross_ay),
        loa_status: editRec.loa_status === "Pending LOA" ? "Pending LOA" : "Approved LOA",
        reference_no: String(editRec.reference_no || ""),
        approval_date: String(editRec.approval_date || ""),
        return_term: String(editRec.return_term || ""),
        category: String(editRec.category || ""),
        remarks: String(editRec.remarks || ""),
      };
    }
    const defaultAy =
      (state.filters && state.filters.academic_year) ||
      (Array.isArray(state.filtersOptions && state.filtersOptions.academic_years) && state.filtersOptions.academic_years[0]) ||
      "2025-2026";
    return {
      duration_type: "1_semester",
      academic_year: String(defaultAy || "2025-2026").trim(),
      semester: "1st Semester",
      is_cross_ay: false,
      loa_status: "Approved LOA",
      reference_no: "",
      approval_date: "",
      return_term: "",
      category: "",
      remarks: "",
    };
  }

  function buildLoaPreviewText(draft) {
    if (!draft) return "";
    const ay = String(draft.academic_year || "").trim() || "YYYY-YYYY";
    const isApproved = draft.loa_status === "Approved LOA";
    const dedNote = isApproved ? "deducted from residency" : "NOT deducted while Pending LOA";

    if (draft.duration_type === "1_school_year") {
      if (draft.is_cross_ay) {
        const nextAy = deriveNextAcademicYear(ay) || "YYYY+1";
        return `Links 2nd Semester ${ay} + 1st Semester ${nextAy} (${isApproved ? "-1.0 yr / 2 sems" : "0.0 yr"} ${dedNote}).`;
      }
      return `Links 1st Semester ${ay} + 2nd Semester ${ay} (${isApproved ? "-1.0 yr / 2 sems" : "0.0 yr"} ${dedNote}).`;
    }

    const sem = String(draft.semester || "1st Semester");
    if (sem === "Midyear Term") {
      return `Midyear Term ${ay} is supplemental — 0.0 yr residency deduction.`;
    }
    return `Covers ${sem} ${ay} (${isApproved ? "-0.5 yr / 1 sem" : "0.0 yr"} ${dedNote}).`;
  }

  function syncLoaDraftFromDom() {
    const doc = getDoc();
    if (!doc) return;
    if (!state.loaDraft) state.loaDraft = createDefaultLoaDraft(state.loaEditRecord);
    const d = state.loaDraft;
    const textMap = {
      smLoaAcademicYear: "academic_year",
      smLoaSemester: "semester",
      smLoaStatus: "loa_status",
      smLoaReferenceNo: "reference_no",
      smLoaApprovalDate: "approval_date",
      smLoaReturnTerm: "return_term",
      smLoaCategory: "category",
      smLoaRemarks: "remarks",
    };
    Object.keys(textMap).forEach((id) => {
      const el = doc.getElementById(id);
      if (el) d[textMap[id]] = el.value != null ? String(el.value) : "";
    });
    const crossEl = doc.getElementById("smLoaCrossAy");
    if (crossEl) {
      d.is_cross_ay = Boolean(crossEl.checked);
    }
  }

  function updateLoaPreviewDom() {
    const doc = getDoc();
    if (!doc) return;
    const el = doc.getElementById("smLoaDurationPreview");
    if (el) {
      el.textContent = buildLoaPreviewText(state.loaDraft);
    }
  }

  function clearLoaConflictState() {
    state.loaConflicts = [];
    state.loaConflictMessage = "";
  }

  function ensureLoaBackdrop() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
    if (state.loaModalEl && state.loaModalEl.parentNode) return state.loaModalEl;

    const existing = doc.getElementById(LOA_BACKDROP_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }

    const backdrop = doc.createElement("div");
    backdrop.id = LOA_BACKDROP_ID;
    backdrop.className = "sm-loa-modal-overlay";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "smLoaModalTitle");

    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        closeLoaModal();
        return;
      }
      const btn = findClosest(e && e.target, "[data-sm-loa-action]");
      if (!btn) return;
      const action = btn.getAttribute("data-sm-loa-action");
      if (action === "close") {
        closeLoaModal();
      } else if (action === "duration-1sem") {
        syncLoaDraftFromDom();
        if (state.loaDraft.duration_type !== "1_semester") {
          state.loaDraft.duration_type = "1_semester";
          clearLoaConflictState();
          renderLoaModal();
        }
      } else if (action === "duration-1sy") {
        syncLoaDraftFromDom();
        if (state.loaDraft.duration_type !== "1_school_year") {
          state.loaDraft.duration_type = "1_school_year";
          clearLoaConflictState();
          renderLoaModal();
        }
      } else if (action === "submit") {
        submitLoaForm(false);
      } else if (action === "confirm-conflict") {
        submitLoaForm(true);
      }
    });

    backdrop.addEventListener("input", (e) => {
      const el = e && e.target;
      if (!el || !el.id || !el.id.startsWith("smLoa")) return;
      syncLoaDraftFromDom();
      if (el.id === "smLoaAcademicYear") {
        if (state.loaConflicts.length) {
          clearLoaConflictState();
          const box = backdrop.querySelector(".sm-loa-conflict-box");
          if (box && box.parentNode) box.parentNode.removeChild(box);
          const confBtn = backdrop.querySelector("[data-sm-loa-action='confirm-conflict']");
          if (confBtn && confBtn.parentNode) confBtn.parentNode.removeChild(confBtn);
        }
        updateLoaPreviewDom();
      }
    });

    backdrop.addEventListener("change", (e) => {
      const el = e && e.target;
      if (!el || !el.id) return;
      if (el.id === "smLoaAttachmentInput") {
        const file = el.files && el.files[0] ? el.files[0] : null;
        if (file) {
          const nameLow = String(file.name || "").toLowerCase();
          const hasValidExt = LOA_ALLOWED_ATTACHMENT_EXTS.some((ext) => nameLow.endsWith(ext));
          if (!hasValidExt) {
            state.loaAttachmentFile = null;
            state.loaError = "Invalid supporting document format. Allowed: .pdf, .png, .jpg, .jpeg.";
            el.value = "";
            renderLoaModal();
            return;
          }
          if (file.size > MAX_LOA_ATTACHMENT_BYTES) {
            state.loaAttachmentFile = null;
            state.loaError = "Supporting document exceeds the 5 MB limit.";
            el.value = "";
            renderLoaModal();
            return;
          }
          state.loaAttachmentFile = file;
          state.loaError = "";
          const hint = getDoc() && getDoc().getElementById("smLoaAttachmentHint");
          if (hint) {
            hint.textContent = `Selected: ${file.name} (${Math.max(1, Math.round(file.size / 1024))} KB)`;
          }
        } else {
          state.loaAttachmentFile = null;
        }
        return;
      }
      if (el.id.startsWith("smLoa")) {
        syncLoaDraftFromDom();
        if (el.id === "smLoaSemester" || el.id === "smLoaCrossAy") {
          clearLoaConflictState();
          renderLoaModal();
        } else if (el.id === "smLoaStatus") {
          updateLoaPreviewDom();
        }
      }
    });

    backdrop.addEventListener("submit", (e) => {
      e.preventDefault();
      submitLoaForm(false);
    });

    doc.body.appendChild(backdrop);
    state.loaModalEl = backdrop;
    lockBodyScroll();
    bindGlobalListeners();
    return backdrop;
  }

  function renderLoaModal() {
    const backdrop = state.loaModalEl;
    if (!backdrop) return;

    const tor = state.torData;
    const isEdit = Boolean(state.loaEditRecord && state.loaEditRecord.loa_id);
    const d = state.loaDraft || createDefaultLoaDraft(state.loaEditRecord);
    const is1Sy = d.duration_type === "1_school_year";
    const dis = state.loaSaving ? " disabled" : "";
    const studentName = (tor && (tor.full_name || tor.student_name)) || state.loaStudentId || "Student";
    const existingAttachment = isEdit && state.loaEditRecord.attachment_filename ? String(state.loaEditRecord.attachment_filename) : "";
    const selectedFileName = state.loaAttachmentFile ? state.loaAttachmentFile.name : "";

    const ayOptionsSet = new Set(MANUAL_AY_OPTIONS);
    if (Array.isArray(state.filtersOptions && state.filtersOptions.academic_years)) {
      state.filtersOptions.academic_years.forEach((y) => {
        if (y) ayOptionsSet.add(String(y));
      });
    }
    if (d.academic_year) ayOptionsSet.add(String(d.academic_year));
    const ayDatalist = Array.from(ayOptionsSet)
      .sort()
      .map((y) => `<option value="${esc(y)}"></option>`)
      .join("");

    const semOptionsHtml = [
      `<option value="1st Semester"${d.semester === "1st Semester" ? " selected" : ""}>1st Semester</option>`,
      `<option value="2nd Semester"${d.semester === "2nd Semester" ? " selected" : ""}>2nd Semester</option>`,
      `<option value="Midyear Term"${d.semester === "Midyear Term" ? " selected" : ""}>Midyear Term — Supplemental, 0 residency deduction</option>`,
    ].join("");

    const statusOptionsHtml = LOA_STATUS_OPTIONS.map(
      (s) => `<option value="${esc(s)}"${d.loa_status === s ? " selected" : ""}>${esc(s)}</option>`
    ).join("");

    const catOptionsHtml = [`<option value="">(Optional / Unspecified)</option>`]
      .concat(
        LOA_CATEGORIES.map(
          (c) => `<option value="${esc(c)}"${d.category === c ? " selected" : ""}>${esc(c)}</option>`
        )
      )
      .join("");

    const hasConflicts = Array.isArray(state.loaConflicts) && state.loaConflicts.length > 0;
    const conflictHtml = hasConflicts
      ? `<div class="sm-loa-conflict-box" role="alert">
          <strong>Enrollment / Grade Conflict Detected</strong>
          <p>${esc(state.loaConflictMessage || "Active grades were found in the selected LOA term(s). Review below before confirming.")}</p>
          <ul>
            ${state.loaConflicts.map((c) => {
              const cTerm = c.term_label || [c.semester, c.academic_year].filter(Boolean).join(" ") || "Unknown Term";
              const cCode = c.course_code || "Course";
              const cTitle = c.course_title ? ` — ${c.course_title}` : "";
              const cGrade = c.transmuted_grade != null && c.transmuted_grade !== "" ? ` (Grade: ${fmtGrade(c.transmuted_grade)})` : "";
              const cSrc = c.source_label || (c.is_manual ? "Manual Entry" : "Class Record");
              return `<li><strong>${esc(cTerm)}:</strong> ${esc(cCode)}${esc(cTitle)}${esc(cGrade)} <em>[${esc(cSrc)}]</em></li>`;
            }).join("")}
          </ul>
        </div>`
      : "";

    const durationFieldsHtml = is1Sy
      ? `<div class="sm-manual-field">
          <label class="sm-filter-label" for="smLoaAcademicYear">Academic Year *</label>
          <input id="smLoaAcademicYear" type="text" list="smLoaAyList" class="sm-input" placeholder="e.g. 2024-2025" value="${esc(d.academic_year)}" autocomplete="off"${dis} />
          <datalist id="smLoaAyList">${ayDatalist}</datalist>
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smLoaCrossAy">Cross Academic Year</label>
          <label class="sm-checkbox-row" style="display:flex;align-items:center;gap:8px;padding-top:6px;cursor:pointer;">
            <input id="smLoaCrossAy" type="checkbox"${d.is_cross_ay ? " checked" : ""}${dis} />
            <span>Spans Consecutive Academic Years (Cross-AY)</span>
          </label>
        </div>`
      : `<div class="sm-manual-field">
          <label class="sm-filter-label" for="smLoaAcademicYear">Academic Year *</label>
          <input id="smLoaAcademicYear" type="text" list="smLoaAyList" class="sm-input" placeholder="e.g. 2024-2025" value="${esc(d.academic_year)}" autocomplete="off"${dis} />
          <datalist id="smLoaAyList">${ayDatalist}</datalist>
        </div>
        <div class="sm-manual-field">
          <label class="sm-filter-label" for="smLoaSemester">Semester *</label>
          <select id="smLoaSemester" class="sm-select"${dis}>${semOptionsHtml}</select>
        </div>`;

    const attachHint = selectedFileName
      ? `Selected: ${selectedFileName}`
      : (existingAttachment ? `Current file: ${existingAttachment} (selecting a new file replaces it)` : "Accepted: PDF, PNG, JPG, JPEG (max 5 MB).");

    backdrop.innerHTML = `<div class="sm-loa-modal-card" role="document">
      <div class="sm-loa-modal-head">
        <div>
          <h3 id="smLoaModalTitle" class="sm-modal-title">${isEdit ? "Edit Leave of Absence" : "Record Leave of Absence"}</h3>
          <div class="sm-cell-sub">${esc(studentName)}${state.loaStudentId ? ` (${esc(state.loaStudentId)})` : ""}</div>
        </div>
        <button type="button" class="sm-btn-icon-close" data-sm-loa-action="close" aria-label="Close LOA modal"${dis}>&times;</button>
      </div>

      <form id="smLoaForm" class="sm-loa-modal-body">
        ${state.loaError ? `<div class="sm-manual-error" role="alert">${esc(state.loaError)}</div>` : ""}

        <div class="sm-manual-field">
          <span class="sm-filter-label">Leave Duration</span>
          <div class="sm-loa-seg-group" role="group" aria-label="Leave of Absence duration">
            <button type="button" class="sm-loa-seg-btn${!is1Sy ? " is-active" : ""}" data-sm-loa-action="duration-1sem" aria-pressed="${!is1Sy ? "true" : "false"}"${dis}>1 Semester (-0.5 yr)</button>
            <button type="button" class="sm-loa-seg-btn${is1Sy ? " is-active" : ""}" data-sm-loa-action="duration-1sy" aria-pressed="${is1Sy ? "true" : "false"}"${dis}>1 School Year (-1.0 yr / 2 sems)</button>
          </div>
          <div id="smLoaDurationPreview" class="sm-residency-sub">${esc(buildLoaPreviewText(d))}</div>
        </div>

        <div class="sm-manual-grid">
          ${durationFieldsHtml}
          <div class="sm-manual-field">
            <label class="sm-filter-label" for="smLoaStatus">LOA Status *</label>
            <select id="smLoaStatus" class="sm-select"${dis}>${statusOptionsHtml}</select>
          </div>
          <div class="sm-manual-field">
            <label class="sm-filter-label" for="smLoaReferenceNo">Approval Reference / Memo No.</label>
            <input id="smLoaReferenceNo" type="text" class="sm-input" placeholder="e.g. LOA-2025-0042" value="${esc(d.reference_no)}"${dis} />
          </div>
          <div class="sm-manual-field">
            <label class="sm-filter-label" for="smLoaApprovalDate">Approval Date</label>
            <input id="smLoaApprovalDate" type="date" class="sm-input" value="${esc(d.approval_date)}"${dis} />
          </div>
          <div class="sm-manual-field">
            <label class="sm-filter-label" for="smLoaReturnTerm">Expected Return Term</label>
            <input id="smLoaReturnTerm" type="text" class="sm-input" placeholder="e.g. 1st Semester 2026-2027" value="${esc(d.return_term)}"${dis} />
          </div>
          <div class="sm-manual-field">
            <label class="sm-filter-label" for="smLoaCategory">Category</label>
            <select id="smLoaCategory" class="sm-select"${dis}>${catOptionsHtml}</select>
          </div>
          <div class="sm-manual-field">
            <label class="sm-filter-label" for="smLoaAttachmentInput">Supporting Document (Optional)</label>
            <input id="smLoaAttachmentInput" type="file" class="sm-input" accept=".pdf,.png,.jpg,.jpeg"${dis} />
            <div id="smLoaAttachmentHint" class="sm-cell-sub">${esc(attachHint)}</div>
          </div>
          <div class="sm-manual-field sm-manual-field-full">
            <label class="sm-filter-label" for="smLoaRemarks">Remarks</label>
            <textarea id="smLoaRemarks" rows="2" class="sm-input" placeholder="Optional advising remarks or approval notes..."${dis}>${esc(d.remarks)}</textarea>
          </div>
        </div>

        ${conflictHtml}
      </form>

      <div class="sm-loa-modal-foot">
        <button type="button" class="sm-btn sm-btn-close sm-btn-sm" data-sm-loa-action="close"${dis}>Cancel</button>
        ${hasConflicts ? `<button type="button" class="sm-btn sm-btn-loa sm-btn-sm" data-sm-loa-action="confirm-conflict"${dis}>${state.loaSaving ? "Saving..." : (isEdit ? "Confirm & Update LOA Anyway" : "Confirm & Record LOA Anyway")}</button>` : ""}
        <button type="button" class="sm-btn sm-btn-primary sm-btn-sm" data-sm-loa-action="submit"${dis}>${state.loaSaving ? "Saving..." : (isEdit ? "Save Changes" : "Record LOA")}</button>
      </div>
    </div>`;
  }

  function openLoaModal(loaId) {
    const tor = state.torData;
    const sid = tor && tor.student_id ? String(tor.student_id).trim() : "";
    if (!tor || !tor.can_manage_loa || !sid) return;

    const editRec = loaId ? findLoaRecordById(loaId) : null;
    if (loaId && !editRec) {
      toast("LOA record could not be found.", "warning");
      return;
    }

    hideBasisPopover();
    state.loaStudentId = sid;
    state.loaEditRecord = editRec;
    state.loaSaving = false;
    state.loaError = "";
    state.loaConflicts = [];
    state.loaConflictMessage = "";
    state.loaAttachmentFile = null;
    state.loaDraft = createDefaultLoaDraft(editRec);

    ensureLoaBackdrop();
    renderLoaModal();
  }

  function closeLoaModal() {
    if (state.loaModalEl && state.loaModalEl.parentNode) {
      state.loaModalEl.parentNode.removeChild(state.loaModalEl);
    }
    state.loaModalEl = null;
    state.loaStudentId = "";
    state.loaEditRecord = null;
    state.loaSaving = false;
    state.loaError = "";
    state.loaConflicts = [];
    state.loaConflictMessage = "";
    state.loaDraft = null;
    state.loaAttachmentFile = null;
    unlockBodyScrollIfNoneOpen();
    unbindGlobalListenersIfNoneOpen();
  }

  async function submitLoaForm(confirmConflict) {
    const sid = String(state.loaStudentId || "").trim();
    if (!sid || state.loaSaving) return;

    syncLoaDraftFromDom();
    const d = state.loaDraft || {};
    const ay = String(d.academic_year || "").trim();
    const ayMatch = /^(\d{4})-(\d{4})$/.exec(ay);
    if (!ayMatch || parseInt(ayMatch[2], 10) !== parseInt(ayMatch[1], 10) + 1) {
      state.loaError = "Academic Year must be in consecutive YYYY-YYYY format (e.g. 2024-2025).";
      renderLoaModal();
      return;
    }

    const is1Sy = d.duration_type === "1_school_year";
    const endAy = is1Sy && d.is_cross_ay ? deriveNextAcademicYear(ay) : ay;
    const payload = {
      duration_type: is1Sy ? "1_school_year" : "1_semester",
      academic_year: ay,
      semester: is1Sy ? (d.is_cross_ay ? "2nd Semester" : "1st Semester") : String(d.semester || "1st Semester"),
      is_cross_ay: is1Sy ? Boolean(d.is_cross_ay) : false,
      end_academic_year: is1Sy ? endAy : "",
      loa_status: d.loa_status === "Pending LOA" ? "Pending LOA" : "Approved LOA",
      reference_no: String(d.reference_no || "").trim(),
      approval_date: String(d.approval_date || "").trim(),
      return_term: String(d.return_term || "").trim(),
      category: String(d.category || "").trim(),
      remarks: String(d.remarks || "").trim(),
      confirm_conflict: Boolean(confirmConflict),
    };

    const isEdit = Boolean(state.loaEditRecord && state.loaEditRecord.loa_id);
    const url = isEdit
      ? `/api/student-monitoring/students/${encodeURIComponent(sid)}/loa/${encodeURIComponent(state.loaEditRecord.loa_id)}`
      : `/api/student-monitoring/students/${encodeURIComponent(sid)}/loa`;
    const method = isEdit ? "PUT" : "POST";
    const csrf = getCsrfToken();

    let body;
    const headers = {
      Accept: "application/json",
      "X-CSRF-Token": csrf || "",
      "X-CSRFToken": csrf || "",
    };

    if (state.loaAttachmentFile) {
      const fd = new FormData();
      Object.keys(payload).forEach((k) => {
        fd.append(k, typeof payload[k] === "boolean" ? (payload[k] ? "true" : "false") : String(payload[k]));
      });
      fd.append("attachment", state.loaAttachmentFile);
      body = fd;
    } else {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(payload);
    }

    state.loaSaving = true;
    state.loaError = "";
    renderLoaModal();

    try {
      const res = await fetch(url, {
        method,
        credentials: "same-origin",
        cache: "no-store",
        headers,
        body,
      });
      const data = await res.json().catch(() => null);

      if (res.status === 409 && data && data.requires_confirmation && Array.isArray(data.conflicts)) {
        state.loaSaving = false;
        state.loaConflicts = data.conflicts;
        state.loaConflictMessage = String(data.error || "Active grades exist in the selected LOA term(s).");
        renderLoaModal();
        return;
      }

      if (!res.ok || !data) {
        state.loaSaving = false;
        state.loaError = (data && (data.error || data.message)) || `Failed to save LOA record (HTTP ${res.status})`;
        renderLoaModal();
        return;
      }

      closeLoaModal();
      if (data.tor && typeof data.tor === "object") {
        state.torData = data.tor;
        renderTorModal();
      }
      toast(isEdit ? "Leave of Absence updated." : "Leave of Absence recorded.", "success");
      refresh();
    } catch (err) {
      state.loaSaving = false;
      state.loaError = err && err.message ? err.message : "Network error while saving LOA record.";
      renderLoaModal();
    }
  }

  async function revokeLoaRecord(loaId) {
    const tor = state.torData;
    const sid = tor && tor.student_id ? String(tor.student_id).trim() : "";
    const lid = String(loaId || "").trim();
    if (!tor || !tor.can_manage_loa || !sid || !lid) return;

    const rec = findLoaRecordById(lid);
    const label = rec
      ? (formatLoaCoveredSpan(rec) || [rec.semester, rec.academic_year].filter(Boolean).join(" ") || lid)
      : lid;

    let revokeReason = "";
    if (typeof globalScope.prompt === "function") {
      const entered = globalScope.prompt(
        `Revoke Leave of Absence (${label})?\nResidency calculations will be updated immediately.\n\nOptional revocation reason:`,
        ""
      );
      if (entered === null) return;
      revokeReason = String(entered).trim();
    } else if (typeof globalScope.confirm === "function") {
      if (!globalScope.confirm(`Revoke Leave of Absence (${label})?`)) return;
    }

    const csrf = getCsrfToken();
    try {
      const res = await fetch(
        `/api/student-monitoring/students/${encodeURIComponent(sid)}/loa/${encodeURIComponent(lid)}`,
        {
          method: "DELETE",
          credentials: "same-origin",
          cache: "no-store",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
            "X-CSRF-Token": csrf || "",
            "X-CSRFToken": csrf || "",
          },
          body: JSON.stringify({ revoke_reason: revokeReason }),
        }
      );
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && (data.error || data.message)) || `Failed to revoke LOA (HTTP ${res.status})`);
      }

      if (data.tor && typeof data.tor === "object") {
        state.torData = data.tor;
      }
      renderTorModal();
      toast("Leave of Absence revoked.", "success");
      refresh();
    } catch (err) {
      toast(err && err.message ? err.message : "Unable to revoke Leave of Absence.", "error");
    }
  }

  /* ==========================================================================
     Pre-Export Notice of Scholastic Delinquency Review Modal
     ========================================================================== */
  const NOTICE_EDITABLE_FIELDS = [
    { key: "reference_no", label: "Reference No.", type: "text", placeholder: "e.g. NSD-2025-2026-2024-0001-01" },
    { key: "dean_name", label: "Dean Name", type: "text", placeholder: "Name of Dean" },
    { key: "college_name", label: "College Name", type: "text", placeholder: "College of Engineering" },
    { key: "released_by", label: "Released By", type: "text", placeholder: "Adviser / Program Head Name" },
    { key: "guardian_name", label: "Parent / Guardian Name", type: "text", placeholder: "Optional" },
    { key: "guardian_address", label: "Parent / Guardian Address", type: "text", placeholder: "Optional" },
    { key: "consultation_schedule", label: "Consultation Schedule", type: "text", placeholder: "e.g. Tue/Thu 2:00-4:00 PM" },
    { key: "advising_remarks", label: "Advising Remarks / Notes", type: "textarea", placeholder: "Optional advising instructions or enrollment reminders...", fullWidth: true },
  ];

  function createNoticeDraftFromPreview(preview) {
    const p = preview && typeof preview === "object" ? preview : {};
    return {
      reference_no: String(p.reference_no || ""),
      dean_name: String(p.dean_name || ""),
      college_name: String(p.college_name || "College of Engineering"),
      released_by: String(p.released_by || ""),
      guardian_name: String(p.guardian_name || ""),
      guardian_address: String(p.guardian_address || ""),
      consultation_schedule: String(p.consultation_schedule || ""),
      advising_remarks: String(p.advising_remarks || ""),
    };
  }

  function syncNoticeDraftFromDom() {
    const doc = getDoc();
    if (!doc) return;
    if (!state.noticeDraft) state.noticeDraft = createNoticeDraftFromPreview({});
    NOTICE_EDITABLE_FIELDS.forEach((f) => {
      const el = doc.getElementById(`smNoticeField_${f.key}`);
      if (el) state.noticeDraft[f.key] = el.value != null ? String(el.value) : "";
    });
  }

  function parseContentDispositionFilename(headerVal, fallbackName) {
    const raw = String(headerVal || "");
    if (!raw) return fallbackName;
    const utf8Match = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(raw);
    if (utf8Match && utf8Match[1]) {
      try {
        return decodeURIComponent(utf8Match[1].trim().replace(/^["']|["']$/g, ""));
      } catch (_) {}
    }
    const stdMatch = /filename\s*=\s*(?:"([^"]+)"|'([^']+)'|([^;\s]+))/i.exec(raw);
    const hit = stdMatch && (stdMatch[1] || stdMatch[2] || stdMatch[3]);
    return hit ? String(hit).trim() : fallbackName;
  }

  function triggerBlobDownload(blob, filename) {
    const doc = getDoc();
    if (!doc || !doc.body || !blob) return;
    const urlApi = globalScope.URL || (typeof URL !== "undefined" ? URL : null);
    if (!urlApi || typeof urlApi.createObjectURL !== "function") return;
    const objectUrl = urlApi.createObjectURL(blob);
    const a = doc.createElement("a");
    a.href = objectUrl;
    a.download = filename || "Notice_of_Scholastic_Delinquency.docx";
    a.rel = "noopener";
    doc.body.appendChild(a);
    a.click();
    if (a.parentNode) a.parentNode.removeChild(a);
    if (typeof urlApi.revokeObjectURL === "function") {
      setTimeout(() => {
        try {
          urlApi.revokeObjectURL(objectUrl);
        } catch (_) {}
      }, 1500);
    }
  }

  function ensureNoticeBackdrop() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
    if (state.noticeModalEl && state.noticeModalEl.parentNode) return state.noticeModalEl;

    const existing = doc.getElementById(NOTICE_BACKDROP_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }

    const backdrop = doc.createElement("div");
    backdrop.id = NOTICE_BACKDROP_ID;
    backdrop.className = "sm-modal-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "smNoticeModalTitle");

    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        closeNoticeModal();
        return;
      }
      const closeBtn = findClosest(e && e.target, "[data-sm-notice-action]");
      if (closeBtn && closeBtn.getAttribute("data-sm-notice-action") === "close") {
        closeNoticeModal();
        return;
      }
      const exportBtn = findClosest(e && e.target, "[data-sm-notice-export]");
      if (exportBtn) {
        const fmt = exportBtn.getAttribute("data-sm-notice-export") || "docx";
        exportDelinquencyNotice(fmt);
      }
    });

    backdrop.addEventListener("input", (e) => {
      const el = e && e.target;
      if (el && el.id && el.id.startsWith("smNoticeField_")) {
        syncNoticeDraftFromDom();
      }
    });

    backdrop.addEventListener("change", (e) => {
      const el = e && e.target;
      if (el && el.id && el.id.startsWith("smNoticeField_")) {
        syncNoticeDraftFromDom();
      }
    });

    doc.body.appendChild(backdrop);
    state.noticeModalEl = backdrop;
    lockBodyScroll();
    bindGlobalListeners();
    return backdrop;
  }

  function renderNoticeModal() {
    const backdrop = state.noticeModalEl;
    if (!backdrop) return;

    const data = state.noticeData || {};
    const summary = data.tor_summary && typeof data.tor_summary === "object" ? data.tor_summary : {};
    const preview = data.preview_fields && typeof data.preview_fields === "object" ? data.preview_fields : {};
    const draft = state.noticeDraft || createNoticeDraftFromPreview(preview);
    const notices = Array.isArray(data.notices) ? data.notices : [];
    const sid = String(state.noticeStudentId || preview.student_id || summary.student_id || "");
    const studentName = String(preview.student_name || summary.full_name || summary.student_name || sid || "Student");
    const status = String(preview.delinquency_status || summary.current_delinquency_status || summary.delinquency_status || "Good Standing");
    const isDelinq = data.is_delinquent === true || isStudentDelinquent({ delinquency_status: status, is_delinquent: data.is_delinquent });
    const busy = Boolean(state.noticeLoading || state.noticeExporting);
    const exportDisabled = busy || !isDelinq || !data.preview_fields;

    let bodyHtml = "";
    if (state.noticeLoading && !state.noticeData) {
      bodyHtml = `<div class="sm-state-box">Loading Notice of Scholastic Delinquency preview...</div>`;
    } else if (state.noticeError && !state.noticeData) {
      bodyHtml = `<div class="sm-state-box is-error">
        <strong>Unable to load delinquency notice data.</strong>
        <p>${esc(state.noticeError)}</p>
      </div>`;
    } else {
      const progText = String(preview.program_full_name || preview.program_code || summary.program_name || summary.program_code || "—");
      const yearLbl = formatYearLevel(preview.year_level || summary.current_year_level_label || summary.current_year_level);
      const termText = [preview.semester || summary.semester, preview.academic_year || summary.academic_year].filter(Boolean).join(", ") || "—";
      const subBasesRaw = Array.isArray(preview.delinquency_sub_bases)
        ? preview.delinquency_sub_bases
        : (Array.isArray(summary.delinquency_sub_bases) ? summary.delinquency_sub_bases : []);
      const subBasesLabels = subBasesRaw.map(formatSubBasisLabel).filter(Boolean);
      const advCode = String(preview.advisory_code || summary.advisory_code || "").trim();
      const advLabel = String(preview.advisory_label || summary.advisory_label || DELINQUENCY_ADVISORY_LABELS[advCode] || "").trim();

      const uEnrolled = preview.units_enrolled != null ? preview.units_enrolled : summary.units_enrolled;
      const uEarned = preview.units_earned != null ? preview.units_earned : summary.units_earned;
      const uFailed = preview.units_failed != null ? preview.units_failed : summary.units_failed;
      const uInc = preview.units_inc != null ? preview.units_inc : summary.units_inc;
      const uDropped = preview.units_dropped != null ? preview.units_dropped : summary.units_dropped;
      const failedPctVal = preview.failed_pct != null ? preview.failed_pct : summary.failed_pct;
      const termGwaVal = preview.term_gwa != null ? preview.term_gwa : summary.term_gwa;
      const cgwaVal = preview.cgwa != null ? preview.cgwa : summary.cgwa;
      const failedSummary = String(preview.failed_courses_summary || summary.failed_courses_summary || "").trim() || "None listed";

      const basisListHtml = subBasesLabels.length
        ? `<ul class="sm-notice-basis-list">${subBasesLabels.map((lbl) => `<li>&#9745; ${esc(lbl)}</li>`).join("")}</ul>`
        : `<div class="sm-cell-sub">No specific sub-basis clauses flagged.</div>`;

      const fieldsHtml = NOTICE_EDITABLE_FIELDS.map((f) => {
        const val = draft[f.key] != null ? draft[f.key] : "";
        const dis = busy ? " disabled" : "";
        const fullCls = f.fullWidth ? " sm-policy-field-full" : "";
        if (f.type === "textarea") {
          return `<div class="sm-policy-field${fullCls}">
            <label class="sm-filter-label" for="smNoticeField_${esc(f.key)}">${esc(f.label)}</label>
            <textarea id="smNoticeField_${esc(f.key)}" rows="2" class="sm-input" placeholder="${esc(f.placeholder || "")}"${dis}>${esc(val)}</textarea>
          </div>`;
        }
        return `<div class="sm-policy-field${fullCls}">
          <label class="sm-filter-label" for="smNoticeField_${esc(f.key)}">${esc(f.label)}</label>
          <input id="smNoticeField_${esc(f.key)}" type="text" class="sm-input" value="${esc(val)}" placeholder="${esc(f.placeholder || "")}"${dis} />
        </div>`;
      }).join("");

      const historyHtml = notices.length
        ? `<div class="sm-notice-history-card">
            <h4 class="sm-notice-history-title">Previously Issued Notices (${esc(notices.length)})</h4>
            <div class="sm-notice-history-list">
              ${notices.map((n) => {
                const ref = String(n.reference_no || n.notice_id || "—");
                const st = String(n.delinquency_status || "—");
                const tm = [n.semester, n.academic_year].filter(Boolean).join(" ") || "—";
                const fmt = String(n.export_format || "").trim().toUpperCase();
                const by = formatActorLabel(n.issued_by, n.issued_by_name || n.issued_by_username || "—");
                const at = String(n.issued_at_pst || "").trim();
                const meta = [tm, fmt, by ? `Issued by ${by}` : "", at].filter(Boolean).join(" • ");
                return `<div class="sm-notice-history-item">
                  <div class="sm-notice-history-main">
                    <strong>${esc(ref)}</strong>
                    <span class="${delinquencyPillClass(st)}">${esc(st)}</span>
                  </div>
                  <div class="sm-cell-sub">${esc(meta)}</div>
                </div>`;
              }).join("")}
            </div>
          </div>`
        : "";

      bodyHtml = `
        ${!isDelinq ? `<div class="sm-state-box is-error"><strong>Not eligible for delinquency notice.</strong><p>This student is currently in Good Standing. Notices can only be issued for Warning, Probation, or ${esc(OFFICIAL_DISMISSED_TIER)}.</p></div>` : ""}
        ${state.noticeError ? `<div class="sm-manual-error" role="alert">${esc(state.noticeError)}</div>` : ""}

        <div class="sm-notice-summary-grid">
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Student</span>
            <span class="sm-meta-val">${esc(studentName)} (${esc(sid)})</span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Program</span>
            <span class="sm-meta-val">${esc(progText)}</span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Year Level</span>
            <span class="sm-meta-val">${esc(yearLbl)}</span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Term Evaluated</span>
            <span class="sm-meta-val">${esc(termText)}</span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Official Delinquency Status</span>
            <span class="sm-meta-val"><span class="${delinquencyPillClass(status)}">${esc(status)}</span></span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Failed % / GWA</span>
            <span class="sm-meta-val">${esc(failedPctVal != null ? fmtPct(failedPctVal) : "—")} • Term: ${esc(termGwaVal != null ? fmtNum(termGwaVal, 2) : "N/A")} • CGWA: ${esc(cgwaVal != null ? fmtNum(cgwaVal, 2) : "N/A")}</span>
          </div>
          <div class="sm-meta-box sm-meta-box-wide">
            <span class="sm-meta-lbl">Units Breakdown</span>
            <span class="sm-meta-val">Enrolled: ${esc(fmtUnits(uEnrolled))}u • Earned: ${esc(fmtUnits(uEarned))}u • Failed: ${esc(fmtUnits(uFailed))}u • INC: ${esc(fmtUnits(uInc))}u • DRP: ${esc(fmtUnits(uDropped))}u</span>
          </div>
          <div class="sm-meta-box sm-meta-box-wide">
            <span class="sm-meta-lbl">Failed Courses Summary</span>
            <span class="sm-meta-val">${esc(failedSummary)}</span>
          </div>
        </div>

        <div class="sm-notice-checkbox-preview">
          <div class="sm-meta-lbl">Checked Official Clauses &amp; Advisory</div>
          ${basisListHtml}
          ${advLabel ? `<div class="sm-cell-sub"><strong>Advisory Load / Action:</strong> &#9745; ${esc(advLabel)}</div>` : ""}
        </div>

        <div class="sm-notice-form-grid">
          ${fieldsHtml}
        </div>

        ${historyHtml}
      `;
    }

    const docxBusy = state.noticeExporting && state.noticeExportFmt === "docx";
    const pdfBusy = state.noticeExporting && state.noticeExportFmt === "pdf";

    backdrop.innerHTML = `<div class="sm-modal-dialog sm-notice-modal-dialog" role="document">
      <div class="sm-modal-header">
        <div class="sm-modal-title-wrap">
          <h3 id="smNoticeModalTitle" class="sm-modal-title">Notice of Scholastic Delinquency — ${esc(studentName)}</h3>
          ${sid ? `<span class="sm-meta-badge">${esc(sid)}</span>` : ""}
        </div>
        <div class="sm-modal-actions">
          <button type="button" class="sm-btn-icon-close" data-sm-notice-action="close" aria-label="Close notice modal">&times;</button>
        </div>
      </div>

      <div class="sm-modal-body">
        ${bodyHtml}
      </div>

      <div class="sm-modal-footer">
        <div class="sm-footer-note">Review fields before exporting. Exporting logs an immutable issuance audit record.</div>
        <div class="sm-modal-actions">
          <button type="button" class="sm-btn sm-btn-close sm-btn-sm" data-sm-notice-action="close">Close</button>
          <button type="button" class="sm-btn sm-btn-docx sm-btn-sm" data-sm-notice-export="docx"${exportDisabled ? " disabled" : ""}>${docxBusy ? "Exporting..." : "Export Word (.docx)"}</button>
          <button type="button" class="sm-btn sm-btn-pdf sm-btn-sm" data-sm-notice-export="pdf"${exportDisabled ? " disabled" : ""}>${pdfBusy ? "Exporting..." : "Export PDF (.pdf)"}</button>
        </div>
      </div>
    </div>`;
  }

  async function openNoticeModal(studentId) {
    const sid = String(studentId || "").trim();
    if (!sid) return;
    hideBasisPopover();
    state.noticeStudentId = sid;
    state.noticeLoading = true;
    state.noticeExporting = false;
    state.noticeExportFmt = "";
    state.noticeError = "";
    state.noticeData = null;
    state.noticeDraft = null;
    ensureNoticeBackdrop();
    renderNoticeModal();

    try {
      const res = await fetch(
        `/api/student-monitoring/students/${encodeURIComponent(sid)}/delinquency-notices`,
        {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store",
          headers: { Accept: "application/json" },
        }
      );
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && (data.error || data.message)) || `Failed to load delinquency notice preview (HTTP ${res.status})`);
      }
      state.noticeData = data;
      state.noticeDraft = createNoticeDraftFromPreview(data.preview_fields || {});
    } catch (err) {
      state.noticeError = err && err.message ? err.message : "Unable to load delinquency notice preview.";
    } finally {
      state.noticeLoading = false;
      renderNoticeModal();
    }
  }

  async function exportDelinquencyNotice(format) {
    const sid = String(state.noticeStudentId || "").trim();
    const fmt = String(format || "docx").trim().toLowerCase() === "pdf" ? "pdf" : "docx";
    if (!sid || state.noticeExporting) return;

    syncNoticeDraftFromDom();
    const draft = Object.assign({}, state.noticeDraft || {});
    const csrf = getCsrfToken();

    state.noticeExporting = true;
    state.noticeExportFmt = fmt;
    state.noticeError = "";
    renderNoticeModal();

    try {
      const res = await fetch(
        `/api/student-monitoring/students/${encodeURIComponent(sid)}/delinquency-notices/export`,
        {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": csrf || "",
            "X-CSRFToken": csrf || "",
          },
          body: JSON.stringify(Object.assign({}, draft, { format: fmt })),
        }
      );

      if (!res.ok) {
        const errData = await res.json().catch(() => null);
        throw new Error((errData && (errData.error || errData.message)) || `Failed to export notice (HTTP ${res.status})`);
      }

      const safeId = sid.replace(/[^A-Za-z0-9_-]+/g, "_");
      const dispHeader = res.headers && typeof res.headers.get === "function" ? res.headers.get("Content-Disposition") : "";
      const refHeader = res.headers && typeof res.headers.get === "function" ? res.headers.get("X-Reference-No") : "";
      const filename = parseContentDispositionFilename(dispHeader, `Notice_of_Scholastic_Delinquency_${safeId}.${fmt}`);
      const blob = await res.blob();
      triggerBlobDownload(blob, filename);

      const refDisplay = refHeader || draft.reference_no || filename;
      toast(`Notice exported (${fmt.toUpperCase()}) • Ref: ${refDisplay}`, "success");

      // Refresh notice history inside the modal, plus underlying TOR & directory counts
      try {
        const histRes = await fetch(
          `/api/student-monitoring/students/${encodeURIComponent(sid)}/delinquency-notices`,
          {
            method: "GET",
            credentials: "same-origin",
            cache: "no-store",
            headers: { Accept: "application/json" },
          }
        );
        const histData = await histRes.json().catch(() => null);
        if (histRes.ok && histData) {
          state.noticeData = histData;
          if (histData.preview_fields && histData.preview_fields.reference_no && state.noticeDraft) {
            state.noticeDraft.reference_no = String(histData.preview_fields.reference_no);
          }
        }
      } catch (_) {}

      if (state.torModalEl && state.torData && String(state.torData.student_id || "") === sid) {
        try {
          const torRes = await fetch(
            `/api/student-monitoring/students/${encodeURIComponent(sid)}/tor`,
            {
              method: "GET",
              credentials: "same-origin",
              cache: "no-store",
              headers: { Accept: "application/json" },
            }
          );
          const torJson = await torRes.json().catch(() => null);
          if (torRes.ok && torJson) {
            state.torData = torJson;
            renderTorModal();
          }
        } catch (_) {}
      }

      refresh();
    } catch (err) {
      state.noticeError = err && err.message ? err.message : "Unable to export Notice of Scholastic Delinquency.";
      toast(state.noticeError, "error");
    } finally {
      state.noticeExporting = false;
      state.noticeExportFmt = "";
      renderNoticeModal();
    }
  }

  function closeNoticeModal() {
    if (state.noticeModalEl && state.noticeModalEl.parentNode) {
      state.noticeModalEl.parentNode.removeChild(state.noticeModalEl);
    }
    state.noticeModalEl = null;
    state.noticeStudentId = "";
    state.noticeLoading = false;
    state.noticeExporting = false;
    state.noticeExportFmt = "";
    state.noticeError = "";
    state.noticeData = null;
    state.noticeDraft = null;
    unlockBodyScrollIfNoneOpen();
    unbindGlobalListenersIfNoneOpen();
  }

  /* ==========================================================================
     Plan of Study Handoff
     ========================================================================== */
  async function handoffToPlanOfStudy(handoffOrStudentId) {
    let handoff = null;
    if (typeof handoffOrStudentId === "string") {
      const sid = handoffOrStudentId.trim();
      if (!sid) return;
      try {
        const res = await fetch(`/api/student-monitoring/students/${encodeURIComponent(sid)}/tor`, {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store",
          headers: { Accept: "application/json" },
        });
        const data = await res.json().catch(() => null);
        if (!res.ok || !data || !data.plan_of_study_handoff) {
          throw new Error((data && data.error) || "No Plan of Study handoff data available for this student.");
        }
        handoff = data.plan_of_study_handoff;
      } catch (err) {
        toast(err && err.message ? err.message : "Failed to prepare Plan of Study handoff.", "error");
        return;
      }
    } else if (handoffOrStudentId && typeof handoffOrStudentId === "object") {
      handoff = handoffOrStudentId;
    }

    if (!handoff) {
      toast("No Plan of Study handoff data available.", "warning");
      return;
    }

    closeTorModal();

    if (typeof globalScope.switchRibbon === "function") {
      globalScope.switchRibbon("ribbon-curriculum", "tab-curriculum");
    }

    if (
      globalScope.PlanOfStudyManager &&
      typeof globalScope.PlanOfStudyManager.prefillFromStudentMonitoring === "function"
    ) {
      await globalScope.PlanOfStudyManager.prefillFromStudentMonitoring(handoff);
    } else {
      toast("Plan of Study Manager is not loaded yet.", "warning");
    }
  }

  /* ==========================================================================
     Delinquency Policy Modal (Portal-mounted on document.body)
     ========================================================================== */
  const POLICY_FIELDS = [
    { key: "policy_name", label: "Policy Name", type: "text", fullWidth: true },
    { key: "policy_reference", label: "Policy Reference / Handbook Citation", type: "text", fullWidth: true },
    { key: "warning_min_failed_pct", label: "Warning Min Failed %", type: "number", step: "0.5", min: "0.1", max: "100" },
    { key: "warning_min_failed_units", label: "Warning Min Failed Units", type: "number", step: "0.5", min: "0", max: "30" },
    { key: "probation_min_failed_pct", label: "Probation Min Failed %", type: "number", step: "0.5", min: "0.1", max: "100" },
    { key: "probation_consecutive_warnings", label: "Probation Consecutive Warnings", type: "number", step: "1", min: "1", max: "10" },
    { key: "dismissal_min_failed_pct", label: "Dismissal Min Failed %", type: "number", step: "0.5", min: "0.1", max: "100" },
    { key: "dismissal_max_subject_repeats", label: "Dismissal Max Subject Repeats", type: "number", step: "1", min: "2", max: "10" },
    { key: "dismissal_consecutive_probations", label: "Dismissal Consecutive Probations", type: "number", step: "1", min: "1", max: "10" },
    { key: "residency_alert_years", label: "Residency Alert Threshold (Years)", type: "number", step: "0.5", min: "0.5", max: "12" },
    { key: "max_residency_years", label: "Max Residency Limit (Years)", type: "number", step: "0.5", min: "1", max: "12" },
    { key: "max_cumulative_loa_years", label: "Max Cumulative LOA Allowance (Years)", type: "number", step: "0.5", min: "0", max: "4", defaultValue: 1.0 },
  ];

  function ensurePolicyBackdrop() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
    if (state.policyModalEl && state.policyModalEl.parentNode) return state.policyModalEl;

    const existing = doc.getElementById(POLICY_BACKDROP_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }

    const backdrop = doc.createElement("div");
    backdrop.id = POLICY_BACKDROP_ID;
    backdrop.className = "sm-modal-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "smPolicyModalTitle");

    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        closePolicyModal();
        return;
      }
      const btn = e.target && e.target.closest ? e.target.closest("[data-sm-policy-action]") : null;
      if (!btn) return;
      const action = btn.getAttribute("data-sm-policy-action");
      if (action === "close") {
        closePolicyModal();
      } else if (action === "save") {
        savePolicyFromModal();
      }
    });

    backdrop.addEventListener("submit", (e) => {
      e.preventDefault();
      savePolicyFromModal();
    });

    doc.body.appendChild(backdrop);
    state.policyModalEl = backdrop;
    lockBodyScroll();
    bindGlobalListeners();
    return backdrop;
  }

  function renderPolicyModal() {
    const backdrop = state.policyModalEl;
    if (!backdrop) return;

    const canEdit = Boolean(state.policyCanEdit);
    const title = canEdit ? "Configure Delinquency Policy" : "View Delinquency Policy";
    const p = state.policyForm || {};

    let bodyHtml = "";
    if (state.policyLoading) {
      bodyHtml = `<div class="sm-state-box">Loading delinquency policy settings...</div>`;
    } else {
      const fieldsHtml = POLICY_FIELDS.map((field) => {
        const val = p[field.key] != null ? p[field.key] : (field.defaultValue != null ? field.defaultValue : "");
        const disabledAttr = !canEdit || state.policySaving ? " disabled" : "";
        const fullCls = field.fullWidth ? " sm-policy-field-full" : "";
        const numAttrs =
          field.type === "number"
            ? ` step="${esc(field.step || "1")}" min="${esc(field.min || "0")}" max="${esc(field.max || "100")}"`
            : "";
        return `<div class="sm-policy-field${fullCls}">
          <label class="sm-filter-label" for="smPolicy_${esc(field.key)}">${esc(field.label)}</label>
          <input id="smPolicy_${esc(field.key)}" name="${esc(field.key)}" type="${esc(field.type)}" class="sm-input" value="${esc(val)}"${numAttrs}${disabledAttr} />
        </div>`;
      }).join("");

      const metaNote =
        p.updated_at || p.updated_by
          ? `<div class="sm-cell-sub">Last updated: ${esc(p.updated_at || "Default")} by ${esc(p.updated_by || "system_default")}</div>`
          : "";

      bodyHtml = `
        ${!canEdit ? `<div class="sm-state-box sm-policy-readonly-note">Read-only view. Only Program Heads, QA Heads, Associate Deans, Deans, and Admins can edit delinquency policy thresholds.</div>` : ""}
        ${state.policyError ? `<div class="sm-state-box is-error">${esc(state.policyError)}</div>` : ""}
        <form id="smPolicyForm" class="sm-policy-grid">
          ${fieldsHtml}
        </form>
        ${metaNote}
      `;
    }

    backdrop.innerHTML = `<div class="sm-modal-dialog sm-modal-dialog-sm" role="document">
      <div class="sm-modal-header">
        <div class="sm-modal-title-wrap">
          <h3 id="smPolicyModalTitle" class="sm-modal-title">${esc(title)}</h3>
        </div>
        <div class="sm-modal-actions">
          <button type="button" class="sm-btn-icon-close" data-sm-policy-action="close" aria-label="Close policy modal">&times;</button>
        </div>
      </div>

      <div class="sm-modal-body">
        ${bodyHtml}
      </div>

      <div class="sm-modal-footer">
        <div class="sm-footer-note">Changes immediately recalculate standing and delinquency tiers on refresh.</div>
        <div class="sm-modal-actions">
          <button type="button" class="sm-btn sm-btn-close sm-btn-sm" data-sm-policy-action="close">Close</button>
          ${canEdit ? `<button type="button" class="sm-btn sm-btn-primary sm-btn-sm" data-sm-policy-action="save"${state.policySaving || state.policyLoading ? " disabled" : ""}>${state.policySaving ? "Saving..." : "Save Policy"}</button>` : ""}
        </div>
      </div>
    </div>`;
  }

  async function openPolicyModal() {
    hideBasisPopover();
    state.policyLoading = true;
    state.policySaving = false;
    state.policyError = "";
    state.policyCanEdit = state.canEditPolicy;
    state.policyForm = state.policy ? Object.assign({}, state.policy) : {};
    ensurePolicyBackdrop();
    renderPolicyModal();

    try {
      const res = await fetch("/api/student-monitoring/policy", {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && (data.error || data.message)) || `Failed to load policy (HTTP ${res.status})`);
      }
      state.policy = data.policy && typeof data.policy === "object" ? data.policy : state.policy;
      state.policyForm = Object.assign({}, state.policy || {});
      state.policyCanEdit = Boolean(data.can_edit_policy);
      state.canEditPolicy = state.policyCanEdit;
    } catch (err) {
      state.policyError = err && err.message ? err.message : "Unable to load policy configuration.";
    } finally {
      state.policyLoading = false;
      renderPolicyModal();
    }
  }

  async function savePolicyFromModal() {
    if (!state.policyCanEdit || state.policySaving) return;
    const doc = getDoc();
    if (!doc) return;

    const payload = {};
    POLICY_FIELDS.forEach((field) => {
      const el = doc.getElementById(`smPolicy_${field.key}`);
      if (!el) return;
      if (field.type === "number") {
        payload[field.key] = el.value === "" ? NaN : Number(el.value);
      } else {
        payload[field.key] = String(el.value || "").trim();
      }
    });

    state.policyForm = Object.assign({}, state.policyForm || {}, payload);
    state.policySaving = true;
    state.policyError = "";
    renderPolicyModal();

    try {
      const headers = {
        "Content-Type": "application/json",
        Accept: "application/json",
      };
      const csrf = getCsrfToken();
      if (csrf) headers["X-CSRF-Token"] = csrf;

      const res = await fetch("/api/student-monitoring/policy", {
        method: "PUT",
        credentials: "same-origin",
        headers,
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && (data.error || data.message)) || `Failed to save policy (HTTP ${res.status})`);
      }

      state.policy = data.policy && typeof data.policy === "object" ? data.policy : payload;
      toast("Delinquency policy updated successfully.", "success");
      closePolicyModal();
      await refresh();
    } catch (err) {
      state.policyError = err && err.message ? err.message : "Unable to save delinquency policy.";
      state.policySaving = false;
      renderPolicyModal();
    }
  }

  function closePolicyModal() {
    if (state.policyModalEl && state.policyModalEl.parentNode) {
      state.policyModalEl.parentNode.removeChild(state.policyModalEl);
    }
    state.policyModalEl = null;
    state.policyLoading = false;
    state.policySaving = false;
    state.policyError = "";
    state.policyForm = null;
    unlockBodyScrollIfNoneOpen();
    unbindGlobalListenersIfNoneOpen();
  }

  /* ==========================================================================
     Public Init & API
     ========================================================================== */
  function init() {
    const doc = getDoc();
    if (!doc || !doc.getElementById(ROOT_ID)) return;
    ensureStudentMgmtStyles();
    bindRootEvents();
    if (!state.initialized) {
      state.initialized = true;
      refresh();
    } else if (!state.directory && !state.loading) {
      refresh();
    } else {
      renderRoot();
    }
  }

  const api = {
    init,
    refresh,
    openTorModal,
    closeTorModal,
    openPolicyModal,
    closePolicyModal,
    openNoticeModal,
    closeNoticeModal,
    openLoaModal,
    closeLoaModal,
    openAddStudentModal,
    openEditStudentModal,
    closeStudentModal,
    closeCredentialsModal,
    handoffToPlanOfStudy,
    exportTor,
    exportSummaryXlsx,
    exportSummaryPdf,
    expandAllCohorts,
    collapseAllCohorts,
    parseStudentIdCohort,
    formatYearLevel,
    isStudentDelinquent,
    showBasisPopover,
    hideBasisPopover,
  };

  if (typeof window !== "undefined") {
    window.StudentMonitoring = api;
  }
  if (globalScope && typeof globalScope === "object") {
    globalScope.StudentMonitoring = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
