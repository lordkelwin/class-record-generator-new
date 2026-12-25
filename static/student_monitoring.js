/* ==========================================================================
   USeP College of Engineering — Student Monitoring & Unofficial TOR Module
   Mounts inside #studentMonitoringRoot.
   Modals portal-mounted on document.body with body scroll lock & reliable cleanup.
   Relies on .sm-* semantic classes from static/theme_and_shell.css (Light & Dark).
   Consumes:
     GET /api/student-monitoring/directory?search=&program=&year_level=&academic_year=&semester=&standing=&delinquency=
     GET /api/student-monitoring/students/<id>/tor
     GET /api/student-monitoring/students/<id>/export?format=pdf|docx
     GET /api/student-monitoring/export-summary?format=xlsx&...
     GET /api/student-monitoring/policy
     PUT /api/student-monitoring/policy
   Exposes:
     window.StudentMonitoring = {
       init, refresh, openTorModal, closeTorModal,
       openPolicyModal, closePolicyModal, handoffToPlanOfStudy,
       exportTor, exportSummaryXlsx
     }
   ========================================================================== */
(function (globalScope) {
  "use strict";

  const ROOT_ID = "studentMonitoringRoot";
  const TOR_BACKDROP_ID = "smTorModalBackdrop";
  const POLICY_BACKDROP_ID = "smPolicyModalBackdrop";
  const BODY_LOCK_CLASS = "sm-body-scroll-lock";
  const UNOFFICIAL_BANNER_TEXT =
    "UNOFFICIAL TRANSCRIPT — FOR INTERNAL ACADEMIC MONITORING ONLY (NOT FOR OFFICIAL REGISTRAR ISSUANCE)";

  const DEFAULT_FILTERS = {
    search: "",
    program: "",
    year_level: "",
    academic_year: "",
    semester: "",
    standing: "",
    delinquency: "",
    residency_alert: false,
  };

  const state = {
    initialized: false,
    loading: false,
    error: "",
    directory: null,
    students: [],
    kpis: {},
    filtersOptions: {},
    policy: null,
    scope: "",
    scopeLabel: "",
    canExportSummary: false,
    canEditPolicy: false,
    generatedAtPst: "",
    filters: Object.assign({}, DEFAULT_FILTERS),
    searchTimer: null,
    rootDelegated: false,

    // Modal tracking
    torModalEl: null,
    torData: null,
    torLoading: false,
    torError: "",
    torExpandedClos: {}, // { [rowKey]: boolean }

    policyModalEl: null,
    policyLoading: false,
    policySaving: false,
    policyError: "",
    policyCanEdit: false,
    policyForm: null,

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

  function standingPillClass(standing) {
    const s = String(standing || "").trim().toLowerCase();
    if (s === "regular") return "sm-pill is-regular";
    if (s.includes("irregular")) return "sm-pill is-irregular";
    return "sm-pill is-neutral";
  }

  function delinquencyPillClass(tier) {
    const s = String(tier || "").trim().toLowerCase();
    if (s.includes("dismissal") || s.includes("advisement")) return "sm-pill is-dismissal";
    if (s.includes("probation")) return "sm-pill is-probation";
    if (s.includes("warning")) return "sm-pill is-warning";
    if (s.includes("good")) return "sm-pill is-good";
    return "sm-pill is-neutral";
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
    return Boolean(state.torModalEl || state.policyModalEl);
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
    if (state.policyModalEl) {
      e.preventDefault();
      closePolicyModal();
    } else if (state.torModalEl) {
      e.preventDefault();
      closeTorModal();
    }
  }

  function handleGlobalNavigation() {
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
      state.kpis = data.kpis && typeof data.kpis === "object" ? data.kpis : {};
      state.filtersOptions = data.filters_options && typeof data.filters_options === "object" ? data.filters_options : {};
      state.policy = data.policy && typeof data.policy === "object" ? data.policy : state.policy;
      state.scope = String(data.scope || "");
      state.scopeLabel = String(data.scope_label || data.scope || "Monitoring Scope");
      state.canExportSummary = Boolean(data.can_export_summary);
      state.canEditPolicy = Boolean(data.can_edit_policy);
      state.generatedAtPst = String(data.generated_at_pst || "");
    } catch (err) {
      state.error = err && err.message ? err.message : "Unable to load student monitoring directory.";
    } finally {
      state.loading = false;
      renderRoot();
    }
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
      const target = "Dismissal / Under Advisement";
      state.filters.delinquency = state.filters.delinquency === target ? "" : target;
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
      { key: "total", label: "Total Monitored", value: total || 0, active: !f.standing && !f.delinquency && !f.residency_alert, tone: "" },
      { key: "regular", label: "Regular", value: k.regular || 0, active: f.standing === "Regular", tone: "is-regular" },
      { key: "irregular", label: "Irregular", value: k.irregular || 0, active: f.standing === "Irregular", tone: "is-irregular" },
      { key: "good_standing", label: "Good Standing", value: k.good_standing || 0, active: f.delinquency === "Good Standing", tone: "is-good" },
      { key: "warning", label: "Warning", value: k.warning || 0, active: f.delinquency === "Warning", tone: "is-warning" },
      { key: "probation", label: "Probation", value: k.probation || 0, active: f.delinquency === "Probation", tone: "is-probation" },
      { key: "dismissal", label: "Dismissal / Under Advisement", value: k.dismissal || 0, active: f.delinquency === "Dismissal / Under Advisement", tone: "is-dismissal" },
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
    const yearLevels = opts.year_levels || ["1", "2", "3", "4", "5", "6"];
    const academicYears = opts.academic_years || [];
    const semesters = opts.semesters || ["1st Semester", "2nd Semester", "Midyear Term"];
    const standings = opts.standings || ["Regular", "Irregular"];
    const delinquencyTiers = opts.delinquency_tiers || [
      "Good Standing",
      "Warning",
      "Probation",
      "Dismissal / Under Advisement",
    ];

    return `<div class="sm-filter-bar">
      <div class="sm-filter-field sm-filter-search">
        <label class="sm-filter-label" for="smSearchInput">Search Student</label>
        <input type="search" id="smSearchInput" class="sm-input" placeholder="Student ID or Full Name..." value="${esc(f.search)}" data-sm-filter="search" autocomplete="off" />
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
      <div class="sm-filter-actions">
        <button type="button" class="sm-btn sm-btn-secondary" data-sm-action="clear-filters">Clear Filters</button>
      </div>
    </div>`;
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

    const rows = getFilteredDisplayStudents();
    if (!rows.length) {
      return `<div class="sm-state-box">
        <strong>No matching students found.</strong>
        <p>Try adjusting or clearing your search and filter criteria.</p>
      </div>`;
    }

    const maxRes = (state.policy && Number(state.policy.max_residency_years)) || 6;

    const bodyRows = rows
      .map((st, idx) => {
        const sid = String(st.student_id || "");
        const fullName = String(st.full_name || st.student_name || sid || "—");
        const prog = String(st.program_code || st.program || "—");
        const yearLbl = st.current_year_level_label || (st.current_year_level ? `Year ${st.current_year_level}` : (st.year_level ? `Year ${st.year_level}` : "—"));
        const standing = String(st.current_standing || st.standing || "Regular");
        const reasons = Array.isArray(st.standing_reasons) ? st.standing_reasons : [];
        const reasonPreview = reasons.length ? reasons.slice(0, 2).join(" • ") + (reasons.length > 2 ? ` (+${reasons.length - 2} more)` : "") : "";
        const delinq = String(st.current_delinquency_status || st.delinquency_status || st.delinquency || "Good Standing");
        const basis = String(st.delinquency_basis || "No delinquency rules triggered under current policy.");
        const residencyYears = st.residency_years != null ? Number(st.residency_years) : null;
        const residencyLabel = st.residency_label || (residencyYears != null ? `Year ${Math.max(1, Math.ceil(residencyYears))} of ${maxRes}` : "—");
        const resAlert = Boolean(st.residency_alert);
        const earned = st.total_units_earned != null ? st.total_units_earned : st.units_earned;
        const required = st.curriculum_required_units != null ? st.curriculum_required_units : st.required_units;
        const unitsText = required ? `${fmtUnits(earned)} / ${fmtUnits(required)}` : fmtUnits(earned);
        const cgwaText = st.cgwa != null ? fmtNum(st.cgwa, 2) : "—";
        const showPos = isIrregularOrDelinquent(st);
        const tipId = `smBasisTip_${idx}`;

        return `<tr>
          <td class="sm-cell-nowrap"><strong>${esc(sid)}</strong></td>
          <td>${esc(fullName)}</td>
          <td>
            <div class="sm-cell-main">${esc(prog)}</div>
            <div class="sm-cell-sub">${esc(yearLbl)}</div>
          </td>
          <td>
            <span class="${standingPillClass(standing)}">${esc(standing)}</span>
            ${reasonPreview ? `<div class="sm-cell-sub sm-reason-preview" title="${esc(reasons.join("\n"))}">${esc(reasonPreview)}</div>` : ""}
          </td>
          <td>
            <div class="sm-delinq-cell">
              <span class="${delinquencyPillClass(delinq)}">${esc(delinq)}</span>
              <span class="sm-basis-tip" tabindex="0" role="button" aria-describedby="${esc(tipId)}" aria-label="View calculation basis">
                <span class="sm-basis-icon" aria-hidden="true">?</span>
                <span class="sm-basis-tip-bubble" id="${esc(tipId)}" role="tooltip">
                  <strong>Calculation Basis</strong><br />${esc(basis)}
                </span>
              </span>
            </div>
          </td>
          <td class="sm-cell-nowrap">
            <div class="sm-cell-main">${esc(residencyLabel)}</div>
            ${resAlert ? `<span class="sm-pill is-residency">Residency Alert</span>` : ""}
          </td>
          <td class="sm-cell-nowrap">${esc(unitsText)}</td>
          <td class="sm-cell-nowrap"><strong>${esc(cgwaText)}</strong></td>
          <td class="sm-cell-nowrap">
            <div class="sm-row-actions">
              <button type="button" class="sm-btn sm-btn-primary sm-btn-sm" data-sm-action="view-tor" data-sm-student-id="${esc(sid)}">View TOR</button>
              ${showPos ? `<button type="button" class="sm-btn sm-btn-pos sm-btn-sm" data-sm-action="handoff-pos" data-sm-student-id="${esc(sid)}">Plan of Study</button>` : ""}
            </div>
          </td>
        </tr>`;
      })
      .join("");

    return `<div class="sm-table-wrap">
      <table class="sm-table">
        <thead>
          <tr>
            <th>Student ID</th>
            <th>Full Name</th>
            <th>Program / Year</th>
            <th>Standing</th>
            <th>Delinquency Status</th>
            <th>Residency</th>
            <th>Units Earned / Req</th>
            <th>CGWA</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>${bodyRows}</tbody>
      </table>
    </div>`;
  }

  function renderRoot() {
    const doc = getDoc();
    if (!doc) return;
    const root = doc.getElementById(ROOT_ID);
    if (!root) return;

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
          <button type="button" class="sm-btn sm-btn-secondary" data-sm-action="refresh"${state.loading ? " disabled" : ""}>Refresh</button>
          <button type="button" class="sm-btn sm-btn-secondary" data-sm-action="open-policy">${esc(policyLabel)}</button>
          ${state.canExportSummary ? `<button type="button" class="sm-btn sm-btn-xlsx" data-sm-action="export-summary">Export Summary (.xlsx)</button>` : ""}
        </div>
      </div>

      ${renderKpiStrip()}
      ${renderFilterBar()}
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
    if (action === "refresh") {
      refresh();
    } else if (action === "open-policy") {
      openPolicyModal();
    } else if (action === "export-summary") {
      exportSummaryXlsx();
    } else if (action === "clear-filters") {
      clearFilters();
    } else if (action === "kpi-filter") {
      toggleKpiFilter(target.getAttribute("data-sm-kpi") || "");
    } else if (action === "view-tor") {
      openTorModal(target.getAttribute("data-sm-student-id") || "");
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

  function bindRootEvents() {
    if (state.rootDelegated) return;
    const doc = getDoc();
    if (!doc) return;
    const root = doc.getElementById(ROOT_ID);
    if (!root) return;
    root.addEventListener("click", handleRootClick);
    root.addEventListener("change", handleRootChange);
    root.addEventListener("input", handleRootInput);
    state.rootDelegated = true;
  }

  /* ==========================================================================
     Unofficial TOR Modal (Portal-mounted on document.body)
     ========================================================================== */
  function ensureTorBackdrop() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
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
      if (!btn) return;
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

    return `<div class="sm-delta-bar">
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

  function renderTorTermCard(term, tIdx) {
    const label = term.term_label || `${term.semester || ""} ${term.academic_year || ""}`.trim() || `Term ${tIdx + 1}`;
    const enrollments = Array.isArray(term.enrollments) ? term.enrollments : [];
    const pendingInc = Array.isArray(term.pending_inc_courses) ? term.pending_inc_courses : [];

    const rowsHtml = enrollments
      .map((enr, eIdx) => {
        const rowKey = `${tIdx}_${eIdx}_${enr.course_id || enr.course_code || ""}`;
        const cloPerf = enr.clo_performance && typeof enr.clo_performance === "object" ? enr.clo_performance : {};
        const hasClo = Boolean(cloPerf.has_clo_mapping && Array.isArray(cloPerf.clos) && cloPerf.clos.length);
        const expanded = Boolean(state.torExpandedClos[rowKey]);
        const cloSummary = cloPerf.summary_label || cloPerf.fallback_message || "No CLO mapping recorded yet";
        const gated = Boolean(enr.survey_gated);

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
          <td class="sm-cell-nowrap"><span class="${remarksPillClass(enr.remarks, gated)}">${esc(enr.remarks || "—")}</span></td>
          <td class="sm-cell-nowrap"><span class="sm-cell-sub">${esc(enr.record_status || "—")}</span></td>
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

    return `<section class="sm-term-card">
      <div class="sm-term-head">
        <div>
          <h4 class="sm-term-title">${esc(label)}</h4>
        </div>
        <div class="sm-term-badges">
          ${standingBadge}
          ${delinqBadge}
        </div>
      </div>

      ${tIdx > 0 && term.previous_term_comparison ? renderDeltaBar(term.previous_term_comparison) : ""}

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
              <th>Remarks</th>
              <th>Record Status</th>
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

  function renderTorModal() {
    const backdrop = state.torModalEl;
    if (!backdrop) return;

    const tor = state.torData;
    const sid = (tor && tor.student_id) || "";
    const fullName = (tor && (tor.full_name || tor.student_name)) || "Unofficial TOR";
    const canHandoff = Boolean(tor && isIrregularOrDelinquent(tor));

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
      const residencyLabel = tor.residency_label || (tor.residency_years != null ? `Year ${Math.max(1, Math.ceil(Number(tor.residency_years)))} of ${maxRes}` : "—");
      const earned = tor.total_units_earned != null ? tor.total_units_earned : 0;
      const required = tor.curriculum_required_units != null ? tor.curriculum_required_units : 0;
      const terms = Array.isArray(tor.terms) ? tor.terms : [];

      bodyHtml = `
        <div class="sm-unofficial-banner" role="note">${esc(UNOFFICIAL_BANNER_TEXT)}</div>

        <div class="sm-student-header-grid">
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Student ID</span>
            <span class="sm-meta-val">${esc(sid || "—")}</span>
          </div>
          <div class="sm-meta-box">
            <span class="sm-meta-lbl">Full Name</span>
            <span class="sm-meta-val">${esc(fullName)}</span>
          </div>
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
            <span class="sm-meta-val">${esc(tor.current_year_level_label || (tor.current_year_level ? `Year ${tor.current_year_level}` : "—"))}</span>
          </div>
          <div class="sm-meta-box sm-meta-box-wide">
            <span class="sm-meta-lbl">Current Standing</span>
            <div class="sm-meta-val">
              <span class="${standingPillClass(standing)}">${esc(standing)}</span>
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

        <div class="sm-terms-list">
          ${terms.length ? terms.map((t, i) => renderTorTermCard(t, i)).join("") : `<div class="sm-state-box">No chronological term enrollments found for this student.</div>`}
        </div>
      `;
    }

    backdrop.innerHTML = `<div class="sm-modal-dialog" role="document">
      <div class="sm-modal-header">
        <div class="sm-modal-title-wrap">
          <h3 id="smTorModalTitle" class="sm-modal-title">Unofficial Transcript of Records — ${esc(fullName)}</h3>
          ${sid ? `<span class="sm-meta-badge">${esc(sid)}</span>` : ""}
        </div>
        <div class="sm-modal-actions">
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
    state.torLoading = true;
    state.torError = "";
    state.torData = null;
    state.torExpandedClos = {};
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
    } catch (err) {
      state.torError = err && err.message ? err.message : "Unable to load student TOR record.";
    } finally {
      state.torLoading = false;
      renderTorModal();
    }
  }

  function closeTorModal() {
    if (state.torModalEl && state.torModalEl.parentNode) {
      state.torModalEl.parentNode.removeChild(state.torModalEl);
    }
    state.torModalEl = null;
    state.torData = null;
    state.torLoading = false;
    state.torError = "";
    state.torExpandedClos = {};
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
        const val = p[field.key] != null ? p[field.key] : "";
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
    handoffToPlanOfStudy,
    exportTor,
    exportSummaryXlsx,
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
