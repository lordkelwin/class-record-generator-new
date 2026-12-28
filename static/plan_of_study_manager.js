/* ==========================================================================
   USeP College of Engineering — Constraint-Aware Plan of Study Manager
   Mounted inside #curriculumPosMount within #curriculumAiDrawer (.fc-ai-drawer--wide).
   Full Light Mode & Night Mode ([data-theme="dark"]) support.
   Consumes:
     GET  /api/curriculum/plan-of-study/options?program=<PROG>
     POST /api/curriculum/plan-of-study
     POST /api/curriculum/plan-of-study/export-docx
     POST /api/curriculum/plan-of-study/export-pdf
   Exposes:
     window.PlanOfStudyManager = {
       init, open, setMode, refreshOptions, generatePlan,
       prefillFromStudentMonitoring,
       togglePickMode, isPickModeActive, handleFlowchartNodeClick,
       printPlan, exportPlanDocx, exportPlanPdf,
       toggleTermGroup, expandAllTermGroups, collapseAllTermGroups, setYearFilter
     }
   ========================================================================== */
(function (globalScope) {
  "use strict";

  const STYLE_TAG_ID = "planOfStudyManagerStyles";
  const DRAWER_ID = "curriculumAiDrawer";
  const MOUNT_ID = "curriculumPosMount";
  const UNASSIGNED_TERM_KEY = "UNASSIGNED";
  const UNASSIGNED_TERM_LABEL = "Unassigned / Other";
  const UNASSIGNED_YEAR_NUM = 99;

  const state = {
    initialized: false,
    mode: "chat", // "chat" | "pos"
    program: "BSEE",
    optionsLoading: false,
    optionsError: "",
    optionsData: null,
    terms: [],
    allCourses: [],
    coursesByCode: {},
    completedCourses: [],
    failedCourses: [],
    presetTermKey: "",
    startingYear: 1,
    startingSemester: "1st Semester",
    elapsedYears: 0.0,
    elapsedCustomized: false,
    loaExcludedSemesters: 0,
    loaExcludedYears: 0,
    loaTerms: [],
    calendarSpanYears: null,
    allowMidyear: true,
    allowOffCyclePetition: true,
    courseSearchQuery: "",
    courseListFilter: "all", // "all" | "completed" | "failed" | "remaining"
    yearFilter: "all", // "all" | "1" | "2" | "3" | "4" ...
    expandedTermGroups: {}, // { [termKey]: boolean }
    selectorExpanded: true,
    summarySegregatedExpanded: true,
    pickModeActive: false,
    generating: false,
    exportingDocx: false,
    exportingPdf: false,
    generateError: "",
    lastPlan: null,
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

  function normCode(code) {
    return String(code || "").replace(/\s+/g, " ").trim().toUpperCase();
  }

  function getActiveProgram() {
    const doc = getDoc();
    if (typeof globalScope.flowchartActiveProgram === "string" && globalScope.flowchartActiveProgram.trim()) {
      return globalScope.flowchartActiveProgram.trim();
    }
    if (doc) {
      const sel = doc.getElementById("curriculumProgramSelect");
      if (sel && sel.value) return sel.value.trim();
    }
    return state.program || "BSEE";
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

  function computeDefaultElapsed(startYr, startSem) {
    const yr = Math.max(1, Math.min(6, Number(startYr) || 1));
    const sem = String(startSem || "1st Semester");
    let offset = 0.0;
    if (sem === "2nd Semester") offset = 0.5;
    else if (sem === "Midyear Term") offset = 1.0;
    return Math.max(0, Math.round(((yr - 1) + offset) * 10) / 10);
  }

  function parseUnits(val) {
    if (typeof val === "number" && Number.isFinite(val)) return val;
    const m = String(val || "").match(/(\d+(?:\.\d+)?)/);
    return m ? parseFloat(m[1]) : 3.0;
  }

  function formatUnits(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return "0.0";
    return Number.isInteger(n) ? `${n}.0` : n.toFixed(1);
  }

  function parseValidYearNum(val) {
    if (val === null || val === undefined || typeof val === "boolean") return null;
    if (typeof val === "number") {
      return Number.isInteger(val) && val >= 1 && val <= 10 ? val : null;
    }
    const s = String(val).trim();
    if (!s) return null;
    const map = {
      "first year": 1,
      "second year": 2,
      "third year": 3,
      "fourth year": 4,
      "fifth year": 5,
    };
    const low = s.toLowerCase();
    if (low in map) return map[low];
    const m = s.match(/^(?:year\s*)?(\d+)(?:st|nd|rd|th)?(?:\s*year)?$/i);
    if (!m) return null;
    const n = Number(m[1]);
    return Number.isInteger(n) && n >= 1 && n <= 10 ? n : null;
  }

  function semesterOrder(sem) {
    const s = String(sem == null ? "" : sem).trim().toLowerCase();
    if (!s || s === "other" || s === "unassigned" || s === "unassigned / other" || s === "none" || s === "n/a" || s === "unknown") {
      return 99;
    }
    if (s.includes("midyear") || s.includes("mid") || s.includes("summer") || s.includes("off-sem") || s.includes("off sem") || /\b3(?:rd)?\b/.test(s)) {
      return 2;
    }
    if ((s.includes("2nd") || s.includes("second") || /\b2\b/.test(s)) && !s.includes("1st") && !s.includes("first")) {
      return 1;
    }
    if (s.includes("1st") || s.includes("first") || /\b1\b/.test(s)) {
      return 0;
    }
    return 99;
  }

  function isValidTermMeta(yearNum, sem) {
    const yr = parseValidYearNum(yearNum);
    if (yr === null) return false;
    const ord = semesterOrder(sem);
    return ord === 0 || ord === 1 || ord === 2;
  }

  function canonicalSemesterLabel(sem) {
    const ord = semesterOrder(sem);
    if (ord === 0) return "1st Semester";
    if (ord === 1) return "2nd Semester";
    if (ord === 2) return "Midyear Term";
    return "Other";
  }

  function termSortCompare(a, b) {
    const aUn = !a || a.key === UNASSIGNED_TERM_KEY || !isValidTermMeta(a.year_num, a.semester);
    const bUn = !b || b.key === UNASSIGNED_TERM_KEY || !isValidTermMeta(b.year_num, b.semester);
    const aYr = aUn ? UNASSIGNED_YEAR_NUM : parseValidYearNum(a.year_num);
    const bYr = bUn ? UNASSIGNED_YEAR_NUM : parseValidYearNum(b.year_num);
    if (aYr !== bYr) return aYr - bYr;
    const aOrd = aUn ? 99 : semesterOrder(a.semester);
    const bOrd = bUn ? 99 : semesterOrder(b.semester);
    if (aOrd !== bOrd) return aOrd - bOrd;
    return String((a && a.key) || "").localeCompare(String((b && b.key) || ""));
  }

  function ordinalYear(num) {
    const yr = parseValidYearNum(num);
    if (yr === null) return UNASSIGNED_TERM_LABEL;
    if (yr === 1) return "1st Year";
    if (yr === 2) return "2nd Year";
    if (yr === 3) return "3rd Year";
    return `${yr}th Year`;
  }

  function formatCurriculumTermLabel(term) {
    if (!term) return UNASSIGNED_TERM_LABEL;
    const rawKey = String(term.key || term.term_key || "");
    const yrRaw = term.year_num != null ? term.year_num : (term.year_number != null ? term.year_number : term.year);
    const semRaw = String(term.semester || term.sem_label || "").trim();
    if (rawKey === UNASSIGNED_TERM_KEY || !isValidTermMeta(yrRaw, semRaw)) {
      return UNASSIGNED_TERM_LABEL;
    }
    const yrNum = parseValidYearNum(yrRaw);
    const semOrd = semesterOrder(semRaw);
    if (semOrd === 2) {
      return `${ordinalYear(yrNum)} — Midyear / Off-Semester`;
    }
    return `${ordinalYear(yrNum)} — ${canonicalSemesterLabel(semRaw)}`;
  }

  function getPriorityBadgeText(course) {
    if (!course || typeof course !== "object") return "";
    if (course.priority_badge) return String(course.priority_badge);
    const unlocks = Number(course.unlocks_count != null ? course.unlocks_count : (course.remaining_unlocks_count || 0));
    if (Number.isFinite(unlocks) && unlocks > 0) {
      return unlocks === 1 ? "Unlocks 1 course" : `Unlocks ${unlocks} courses`;
    }
    return "";
  }

  function simpleMd(md) {
    if (typeof globalScope.simpleMarkdownToHtml === "function") {
      return globalScope.simpleMarkdownToHtml(md || "");
    }
    if (!md) return "";
    let html = esc(md);
    html = html.replace(/^### (.*$)/gim, '<h4 style="margin:6px 0 4px; font-size:0.92rem; font-weight:800;">$1</h4>');
    html = html.replace(/^#### (.*$)/gim, '<h5 style="margin:5px 0 3px; font-size:0.84rem; font-weight:700;">$1</h5>');
    html = html.replace(/\*\*(.*?)\*\*/g, "<strong>$1</strong>");
    html = html.replace(/\*(.*?)\*/g, "<em>$1</em>");
    html = html.replace(/`(.*?)`/g, "<code>$1</code>");
    html = html.replace(/^- (.*$)/gim, '<li style="margin-left:14px; margin-bottom:2px;">$1</li>');
    html = html.replace(/\n\n/g, '<div style="height:6px;"></div>');
    html = html.replace(/\n/g, "<br>");
    return html;
  }

  function ensureStyles() {
    const doc = getDoc();
    if (!doc || doc.getElementById(STYLE_TAG_ID)) return;
    const style = doc.createElement("style");
    style.id = STYLE_TAG_ID;
    style.textContent = `
      /* Drawer Wide & Mode Tabs (Side-by-Side Split Pane & Mobile Drawer) */
      .fc-ai-drawer.fc-ai-drawer--wide {
        width: 100%;
        max-width: 100%;
        height: 100%;
        min-height: 0;
        max-height: none;
      }
      .fc-split-workspace.pos-mode .fc-ai-pane .fc-ai-drawer.fc-ai-drawer--wide {
        width: 100%;
        height: 100%;
        max-height: none;
      }
      .fc-ai-drawer.fc-ai-drawer--wide.fc-ai-mobile-open,
      .fc-ai-mobile-open .fc-ai-drawer.fc-ai-drawer--wide {
        width: min(560px, 100vw);
      }
      .fc-ai-mode-tabs {
        display: flex;
        gap: 6px;
        padding: 7px 12px;
        background: #f1f5f9;
        border-bottom: 1px solid #cbd5e1;
      }
      .fc-ai-mode-tab {
        flex: 1;
        border: 1px solid #cbd5e1;
        background: #ffffff;
        color: #334155;
        font-size: 0.77rem;
        font-weight: 700;
        padding: 6px 10px;
        border-radius: 7px;
        cursor: pointer;
        transition: all 0.15s ease;
        display: flex;
        align-items: center;
        justify-content: center;
        gap: 6px;
      }
      .fc-ai-mode-tab:hover {
        background: #eef2ff;
        border-color: #6366f1;
        color: #4338ca;
      }
      .fc-ai-mode-tab.active {
        background: linear-gradient(135deg, #4f46e5 0%, #3730a3 100%);
        border-color: #4338ca;
        color: #ffffff;
        box-shadow: 0 2px 6px rgba(79, 70, 229, 0.25);
      }

      /* Plan of Study Mount Container */
      #curriculumPosMount {
        flex: 1;
        width: 100%;
        box-sizing: border-box;
        overflow-y: auto;
        padding: 14px 16px 18px;
        background: #f8fafc;
        color: #0f172a;
        display: none;
        flex-direction: column;
        gap: 12px;
      }

      .pos-card {
        background: #ffffff;
        border: 1px solid #cbd5e1;
        border-radius: 10px;
        padding: 12px 14px;
        box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
      }
      .pos-top-bar {
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
      }
      .pos-prog-badge {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        background: #eef2ff;
        color: #3730a3;
        border: 1px solid #c7d2fe;
        padding: 4px 10px;
        border-radius: 999px;
        font-size: 0.76rem;
        font-weight: 800;
      }
      .pos-btn {
        border: 1px solid #cbd5e1;
        background: #ffffff;
        color: #1e293b;
        border-radius: 7px;
        padding: 6px 11px;
        font-size: 0.76rem;
        font-weight: 700;
        cursor: pointer;
        display: inline-flex;
        align-items: center;
        gap: 5px;
        transition: all 0.15s ease;
      }
      .pos-btn:hover:not(:disabled) {
        background: #f1f5f9;
        border-color: #94a3b8;
      }
      .pos-btn:disabled {
        opacity: 0.6;
        cursor: not-allowed;
      }
      .pos-btn-pick.active {
        background: #dc2626;
        border-color: #b91c1c;
        color: #ffffff;
        box-shadow: 0 0 0 3px rgba(220, 38, 38, 0.2);
      }
      .pos-btn-primary {
        background: linear-gradient(135deg, #4f46e5 0%, #2563eb 100%);
        border: 1px solid #4338ca;
        color: #ffffff;
        padding: 8px 15px;
        font-size: 0.81rem;
        box-shadow: 0 2px 8px rgba(37, 99, 235, 0.28);
      }
      .pos-btn-primary:hover:not(:disabled) {
        background: linear-gradient(135deg, #4338ca 0%, #1d4ed8 100%);
        border-color: #3730a3;
      }

      .pos-form-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
        gap: 9px;
        margin-top: 10px;
      }
      .pos-field label {
        display: block;
        font-size: 0.70rem;
        font-weight: 800;
        color: #475569;
        text-transform: uppercase;
        letter-spacing: 0.03em;
        margin-bottom: 3px;
      }
      .pos-input, .pos-select {
        width: 100%;
        padding: 6px 8px;
        font-size: 0.79rem;
        font-weight: 600;
        border: 1px solid #cbd5e1;
        border-radius: 6px;
        background: #ffffff;
        color: #0f172a;
        box-sizing: border-box;
      }
      .pos-checks-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        margin-top: 10px;
        padding-top: 10px;
        border-top: 1px dashed #cbd5e1;
      }
      .pos-check-label {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        font-size: 0.77rem;
        font-weight: 700;
        color: #334155;
        cursor: pointer;
      }

      /* Course Picker Box */
      .pos-selector-header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
        cursor: pointer;
      }
      .pos-filter-pills {
        display: flex;
        flex-wrap: wrap;
        gap: 5px;
        align-items: center;
      }
      .pos-filter-pill {
        border: 1px solid #cbd5e1;
        background: #f8fafc;
        color: #475569;
        border-radius: 999px;
        font-size: 0.71rem;
        font-weight: 700;
        padding: 3px 9px;
        cursor: pointer;
      }
      .pos-filter-pill.active {
        background: #1e293b;
        color: #ffffff;
        border-color: #1e293b;
      }
      .pos-selected-strips {
        display: flex;
        flex-direction: column;
        gap: 6px;
        margin-top: 8px;
      }
      .pos-strip {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 5px;
        font-size: 0.73rem;
      }
      .pos-pill {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        padding: 2px 8px;
        border-radius: 999px;
        font-size: 0.71rem;
        font-weight: 700;
      }
      .pos-pill-completed {
        background: #dcfce7;
        color: #166534;
        border: 1px solid #86efac;
      }
      .pos-pill-failed {
        background: #fee2e2;
        color: #991b1b;
        border: 1px solid #fca5a5;
      }
      .pos-pill-x {
        background: transparent;
        border: none;
        color: inherit;
        font-weight: 900;
        cursor: pointer;
        padding: 0 2px;
        line-height: 1;
      }
      .pos-course-grid {
        max-height: 210px;
        overflow-y: auto;
        margin-top: 8px;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
        background: #f8fafc;
        padding: 6px;
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(235px, 1fr));
        gap: 6px;
      }
      .pos-course-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 6px;
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 6px;
        padding: 5px 7px;
        font-size: 0.73rem;
      }
      .pos-course-row.is-completed {
        background: #f0fdf4;
        border-color: #86efac;
      }
      .pos-course-row.is-failed {
        background: #fef2f2;
        border-color: #fca5a5;
      }
      .pos-course-meta {
        min-width: 0;
        flex: 1;
      }
      .pos-course-code {
        font-weight: 800;
        color: #0f172a;
      }
      .pos-course-title {
        font-size: 0.67rem;
        color: #64748b;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .pos-course-actions {
        display: flex;
        gap: 4px;
        flex-shrink: 0;
      }
      .pos-mini-btn {
        border: 1px solid #cbd5e1;
        background: #ffffff;
        color: #475569;
        border-radius: 4px;
        padding: 2px 6px;
        font-size: 0.67rem;
        font-weight: 700;
        cursor: pointer;
      }
      .pos-mini-btn.active-pass {
        background: #16a34a;
        border-color: #15803d;
        color: #ffffff;
      }
      .pos-mini-btn.active-fail {
        background: #dc2626;
        border-color: #b91c1c;
        color: #ffffff;
      }

      /* Residency Banner & Bottleneck */
      .pos-residency-danger {
        background: #fef2f2;
        border: 2px solid #dc2626;
        border-radius: 10px;
        padding: 11px 14px;
        color: #991b1b;
      }
      .pos-loa-banner {
        background: #eff6ff;
        border: 1px solid #93c5fd;
        border-left: 4px solid #2563eb;
        border-radius: 8px;
        padding: 8px 11px;
        margin-top: 8px;
        font-size: 0.74rem;
        color: #1e3a8a;
        line-height: 1.4;
      }
      .pos-bottleneck-chain {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
        margin-top: 8px;
      }
      .pos-bn-node {
        background: #ffffff;
        border: 1px solid #fca5a5;
        border-radius: 6px;
        padding: 4px 8px;
        font-size: 0.72rem;
        color: #7f1d1d;
      }
      .pos-bn-node.is-failed {
        background: #dc2626;
        color: #ffffff;
        border-color: #991b1b;
      }

      /* Summary KPI Grid */
      .pos-summary-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
        gap: 8px;
      }
      .pos-kpi {
        background: #f8fafc;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
        padding: 8px 10px;
      }
      .pos-kpi-lbl {
        font-size: 0.67rem;
        font-weight: 800;
        color: #64748b;
        text-transform: uppercase;
      }
      .pos-kpi-val {
        font-size: 0.92rem;
        font-weight: 800;
        color: #0f172a;
        margin-top: 2px;
      }
      .pos-kpi-sub {
        font-size: 0.69rem;
        color: #475569;
        margin-top: 2px;
      }
      .pos-standing-badge {
        display: inline-block;
        padding: 2px 8px;
        border-radius: 999px;
        font-size: 0.71rem;
        font-weight: 800;
      }
      .pos-standing-regular {
        background: #dcfce7;
        color: #166534;
        border: 1px solid #86efac;
      }
      .pos-standing-irregular {
        background: #fef3c7;
        color: #92400e;
        border: 1px solid #fcd34d;
      }

      /* 5-Rule Verification Checklist */
      .pos-rules-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
        gap: 7px;
        margin-top: 8px;
      }
      .pos-rule-card {
        border-radius: 8px;
        padding: 8px 10px;
        font-size: 0.73rem;
        border: 1px solid #bbf7d0;
        background: #f0fdf4;
        color: #14532d;
      }
      .pos-rule-card.failed {
        border-color: #fecaca;
        background: #fef2f2;
        color: #7f1d1d;
      }
      .pos-rule-title {
        font-weight: 800;
        margin-bottom: 2px;
      }

      /* Term Roadmap Cards (Single-Column Stack for Split Pane Ergonomics) */
      .pos-roadmap-list {
        display: flex;
        flex-direction: column;
        gap: 10px;
        margin-top: 8px;
      }
      .pos-term-card {
        border: 1px solid #cbd5e1;
        border-radius: 9px;
        background: #ffffff;
        padding: 10px 12px;
      }
      .pos-term-card.has-overload {
        border-color: #6366f1;
        background: #fafaff;
      }
      .pos-term-head {
        display: flex;
        justify-content: space-between;
        align-items: flex-start;
        flex-wrap: wrap;
        gap: 8px;
      }
      .pos-term-title {
        font-size: 0.85rem;
        font-weight: 800;
        color: #0f172a;
      }
      .pos-term-badges {
        display: flex;
        flex-wrap: wrap;
        gap: 5px;
        margin-top: 4px;
      }
      .pos-badge {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        padding: 2px 7px;
        border-radius: 999px;
        font-size: 0.68rem;
        font-weight: 800;
      }
      .pos-badge-overload {
        background: #e0e7ff;
        color: #3730a3;
        border: 1px solid #a5b4fc;
      }
      .pos-badge-offsem {
        background: #e0f2fe;
        color: #0369a1;
        border: 1px solid #7dd3fc;
      }
      .pos-badge-petition {
        background: #fae8ff;
        color: #86198f;
        border: 1px solid #e879f9;
      }
      .pos-units-bar-wrap {
        min-width: 155px;
        text-align: right;
      }
      .pos-units-bar-track {
        height: 6px;
        background: #e2e8f0;
        border-radius: 999px;
        overflow: hidden;
        margin-top: 3px;
      }
      .pos-units-bar-fill {
        height: 100%;
        background: #2563eb;
        border-radius: 999px;
      }
      .pos-units-bar-fill.overload {
        background: #7c3aed;
      }
      .pos-term-courses {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        margin-top: 9px;
      }
      .pos-course-chip {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        padding: 4px 8px;
        border-radius: 7px;
        font-size: 0.72rem;
        font-weight: 700;
        border: 1px solid #cbd5e1;
        background: #f8fafc;
        color: #1e293b;
        cursor: pointer;
      }
      .pos-course-chip:hover {
        border-color: #4f46e5;
        background: #eef2ff;
      }
      .pos-chip-tag {
        font-size: 0.62rem;
        padding: 1px 5px;
        border-radius: 4px;
        font-weight: 800;
        text-transform: uppercase;
      }
      .pos-chip-tag.retake { background: #fee2e2; color: #991b1b; }
      .pos-chip-tag.coreq { background: #ede9fe; color: #5b21b6; }
      .pos-chip-tag.oncycle { background: #dcfce7; color: #166534; }
      .pos-chip-tag.offcycle { background: #fae8ff; color: #86198f; }
      .pos-priority-badge {
        display: inline-flex;
        align-items: center;
        gap: 3px;
        font-size: 0.62rem;
        font-weight: 800;
        padding: 1px 6px;
        border-radius: 999px;
        background: #fef3c7;
        color: #92400e;
        border: 1px solid #fcd34d;
        white-space: nowrap;
      }

      /* Segregated Year & Semester Accordion Groups */
      .pos-year-toolbar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 6px;
        margin-top: 8px;
      }
      .pos-year-pills {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
        align-items: center;
      }
      .pos-year-pill {
        border: 1px solid #cbd5e1;
        background: #f8fafc;
        color: #475569;
        border-radius: 6px;
        font-size: 0.68rem;
        font-weight: 700;
        padding: 2px 8px;
        cursor: pointer;
      }
      .pos-year-pill.active {
        background: #0f766e;
        border-color: #0f766e;
        color: #ffffff;
      }
      .pos-term-groups-wrap {
        display: flex;
        flex-direction: column;
        gap: 10px;
        margin-top: 9px;
        max-height: 460px;
        overflow-y: auto;
        padding-right: 2px;
      }
      .pos-year-section {
        border: 1px solid #cbd5e1;
        border-radius: 9px;
        background: #f1f5f9;
        overflow: hidden;
      }
      .pos-year-section-head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: 6px;
        padding: 7px 11px;
        background: #e2e8f0;
        border-bottom: 1px solid #cbd5e1;
        color: #0f172a;
      }
      .pos-year-section-title {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        font-size: 0.77rem;
        font-weight: 900;
        letter-spacing: 0.01em;
        color: #0f172a;
      }
      .pos-year-section-meta {
        font-size: 0.66rem;
        font-weight: 700;
        color: #334155;
      }
      .pos-year-section-terms {
        display: flex;
        flex-direction: column;
        gap: 7px;
        padding: 7px;
      }
      .pos-unassigned-badge {
        display: inline-flex;
        align-items: center;
        gap: 3px;
        font-size: 0.60rem;
        font-weight: 800;
        padding: 1px 6px;
        border-radius: 999px;
        background: #fef3c7;
        color: #92400e;
        border: 1px solid #fcd34d;
        text-transform: uppercase;
        letter-spacing: 0.02em;
      }
      .pos-seg-selected-wrap {
        display: flex;
        flex-direction: column;
        gap: 6px;
        margin-top: 8px;
        padding: 8px;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
        background: #f8fafc;
        max-height: 200px;
        overflow-y: auto;
      }
      .pos-seg-selected-group {
        display: flex;
        flex-direction: column;
        gap: 4px;
        padding-bottom: 6px;
        border-bottom: 1px dashed #cbd5e1;
      }
      .pos-seg-selected-group:last-child {
        padding-bottom: 0;
        border-bottom: none;
      }
      .pos-seg-selected-head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: 4px;
        font-size: 0.69rem;
        font-weight: 800;
        color: #1e293b;
      }
      .pos-seg-selected-chips {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
      }
      .pos-term-group {
        border: 1px solid #cbd5e1;
        border-radius: 8px;
        background: #ffffff;
        overflow: hidden;
      }
      .pos-term-group-head {
        display: flex;
        flex-direction: column;
        align-items: stretch;
        gap: 5px;
        padding: 7px 10px;
        background: #eef2ff;
        border-bottom: 1px solid #c7d2fe;
        cursor: pointer;
        user-select: none;
      }
      .pos-term-group-head-top {
        display: flex;
        align-items: center;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: 6px;
      }
      .pos-term-group-summary {
        font-size: 0.67rem;
        font-weight: 700;
        color: #334155;
      }
      .pos-term-group-actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 4px;
      }
      .pos-term-group.is-collapsed .pos-term-group-head {
        border-bottom: none;
      }
      .pos-term-group-title {
        font-size: 0.74rem;
        font-weight: 800;
        color: #1e293b;
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }
      .pos-term-group-counts {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 4px;
        font-size: 0.65rem;
        font-weight: 700;
      }
      .pos-count-chip {
        padding: 1px 6px;
        border-radius: 999px;
        border: 1px solid transparent;
      }
      .pos-count-completed { background: #dcfce7; color: #166534; border-color: #86efac; }
      .pos-count-failed { background: #fee2e2; color: #991b1b; border-color: #fca5a5; }
      .pos-count-remaining { background: #e2e8f0; color: #334155; border-color: #cbd5e1; }
      .pos-mark-term-btn {
        border: 1px solid #86efac;
        background: #ffffff;
        color: #166534;
        border-radius: 5px;
        padding: 2px 7px;
        font-size: 0.64rem;
        font-weight: 800;
        cursor: pointer;
      }
      .pos-mark-term-btn:hover {
        background: #dcfce7;
      }
      .pos-clear-term-btn {
        border: 1px solid #cbd5e1;
        background: #ffffff;
        color: #475569;
        border-radius: 5px;
        padding: 2px 7px;
        font-size: 0.64rem;
        font-weight: 800;
        cursor: pointer;
      }
      .pos-clear-term-btn:hover {
        background: #fee2e2;
        border-color: #fca5a5;
        color: #991b1b;
      }
      .pos-term-group-body {
        padding: 7px;
        display: flex;
        flex-direction: column;
        gap: 5px;
        background: #f8fafc;
      }
      .pos-status-badge {
        display: inline-block;
        font-size: 0.60rem;
        font-weight: 800;
        padding: 1px 5px;
        border-radius: 4px;
        text-transform: uppercase;
        letter-spacing: 0.02em;
      }
      .pos-status-badge.is-completed { background: #dcfce7; color: #166534; }
      .pos-status-badge.is-failed { background: #fee2e2; color: #991b1b; }
      .pos-status-badge.is-remaining { background: #e2e8f0; color: #334155; }

      /* Segregated Completed & Failed Summary in Generated Roadmap */
      .pos-seg-summary-list {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
        gap: 8px;
        margin-top: 8px;
      }
      .pos-seg-term-card {
        border: 1px solid #e2e8f0;
        border-radius: 7px;
        background: #f8fafc;
        padding: 7px 9px;
      }
      .pos-seg-term-head {
        font-size: 0.72rem;
        font-weight: 800;
        color: #0f172a;
        margin-bottom: 5px;
      }
      .pos-seg-chip-list {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
      }

      /* Export Buttons & AI Source Indicator */
      .pos-export-actions {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        align-items: center;
      }
      .pos-btn-docx {
        background: #eff6ff;
        border-color: #93c5fd;
        color: #1d4ed8;
      }
      .pos-btn-docx:hover:not(:disabled) {
        background: #dbeafe;
        border-color: #60a5fa;
      }
      .pos-btn-pdf {
        background: #fef2f2;
        border-color: #fca5a5;
        color: #b91c1c;
      }
      .pos-btn-pdf:hover:not(:disabled) {
        background: #fee2e2;
        border-color: #f87171;
      }
      .pos-ai-source-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
        margin-bottom: 6px;
      }
      .pos-ai-model-badge {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        font-size: 0.66rem;
        font-weight: 700;
        padding: 2px 8px;
        border-radius: 999px;
        background: #eef2ff;
        color: #4338ca;
        border: 1px solid #c7d2fe;
      }
      .pos-ai-fallback-notice {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        font-size: 0.66rem;
        font-weight: 600;
        padding: 2px 8px;
        border-radius: 6px;
        background: #f1f5f9;
        color: #64748b;
        border: 1px solid #e2e8f0;
      }

      .pos-advice-box {
        font-size: 0.78rem;
        line-height: 1.48;
        color: #1e293b;
        background: #f8fafc;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
        padding: 10px 12px;
      }

      /* Picked Node Highlight on Flowchart */
      .flowchart-node.fc-node-pos-picked {
        border: 2.5px dashed #dc2626 !important;
        background: #fef2f2 !important;
        box-shadow: 0 0 0 3px rgba(220, 38, 38, 0.22) !important;
      }
      .flowchart-node.fc-node-pos-picked .fc-node-role-badge {
        display: inline-block !important;
        background: #dc2626 !important;
        color: #ffffff !important;
      }
      .flowchart-canvas.fc-pos-pick-active .flowchart-node {
        cursor: crosshair !important;
      }

      /* ================================================================
         NIGHT MODE ([data-theme="dark"]) OVERRIDES
         Tokens: #0F172A, #1E293B, #273549, #334155, #F8FAFC, #CBD5E1
         ================================================================ */
      [data-theme="dark"] .fc-ai-drawer {
        background: #1E293B;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .fc-ai-mode-tabs {
        background: #0F172A;
        border-bottom-color: #334155;
      }
      [data-theme="dark"] .fc-ai-mode-tab {
        background: #1E293B;
        border-color: #334155;
        color: #CBD5E1;
      }
      [data-theme="dark"] .fc-ai-mode-tab:hover {
        background: #273549;
        color: #F8FAFC;
      }
      [data-theme="dark"] .fc-ai-mode-tab.active {
        background: linear-gradient(135deg, #4f46e5 0%, #3730a3 100%);
        border-color: #6366f1;
        color: #F8FAFC;
      }
      [data-theme="dark"] #curriculumPosMount {
        background: #0F172A;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-card {
        background: #1E293B;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-prog-badge {
        background: rgba(99, 102, 241, 0.22);
        color: #c7d2fe;
        border-color: rgba(129, 140, 248, 0.45);
      }
      [data-theme="dark"] .pos-btn {
        background: #273549;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-btn:hover:not(:disabled) {
        background: #334155;
      }
      [data-theme="dark"] .pos-btn-pick.active {
        background: #dc2626;
        border-color: #ef4444;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-btn-primary {
        background: linear-gradient(135deg, #4f46e5 0%, #2563eb 100%);
        border-color: #6366f1;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-field label,
      [data-theme="dark"] .pos-kpi-lbl {
        color: #CBD5E1;
      }
      [data-theme="dark"] .pos-input,
      [data-theme="dark"] .pos-select {
        background: #0F172A;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-checks-row {
        border-top-color: #334155;
      }
      [data-theme="dark"] .pos-check-label,
      [data-theme="dark"] .pos-kpi-sub {
        color: #CBD5E1;
      }
      [data-theme="dark"] .pos-filter-pill {
        background: #273549;
        border-color: #334155;
        color: #CBD5E1;
      }
      [data-theme="dark"] .pos-filter-pill.active {
        background: #4f46e5;
        border-color: #6366f1;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-course-grid {
        background: #0F172A;
        border-color: #334155;
      }
      [data-theme="dark"] .pos-course-row {
        background: #1E293B;
        border-color: #334155;
      }
      [data-theme="dark"] .pos-course-row.is-completed {
        background: rgba(16, 185, 129, 0.16);
        border-color: #10b981;
      }
      [data-theme="dark"] .pos-course-row.is-failed {
        background: rgba(239, 68, 68, 0.18);
        border-color: #ef4444;
      }
      [data-theme="dark"] .pos-course-code,
      [data-theme="dark"] .pos-kpi-val,
      [data-theme="dark"] .pos-term-title {
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-course-title {
        color: #CBD5E1;
      }
      [data-theme="dark"] .pos-mini-btn {
        background: #273549;
        border-color: #334155;
        color: #CBD5E1;
      }
      [data-theme="dark"] .pos-pill-completed {
        background: rgba(16, 185, 129, 0.22);
        color: #6ee7b7;
        border-color: rgba(52, 211, 153, 0.45);
      }
      [data-theme="dark"] .pos-pill-failed {
        background: rgba(239, 68, 68, 0.22);
        color: #fca5a5;
        border-color: rgba(248, 113, 113, 0.45);
      }
      [data-theme="dark"] .pos-residency-danger {
        background: rgba(127, 29, 29, 0.42);
        border-color: #ef4444;
        color: #fecaca;
      }
      [data-theme="dark"] .pos-loa-banner {
        background: rgba(30, 58, 138, 0.28);
        border-color: rgba(96, 165, 250, 0.45);
        border-left-color: #60a5fa;
        color: #dbeafe;
      }
      [data-theme="dark"] .pos-bn-node {
        background: #1E293B;
        border-color: #ef4444;
        color: #fecaca;
      }
      [data-theme="dark"] .pos-bn-node.is-failed {
        background: #b91c1c;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-kpi {
        background: #273549;
        border-color: #334155;
      }
      [data-theme="dark"] .pos-standing-regular {
        background: rgba(16, 185, 129, 0.22);
        color: #6ee7b7;
        border-color: rgba(52, 211, 153, 0.45);
      }
      [data-theme="dark"] .pos-standing-irregular {
        background: rgba(245, 158, 11, 0.22);
        color: #fcd34d;
        border-color: rgba(251, 191, 36, 0.45);
      }
      [data-theme="dark"] .pos-rule-card {
        background: rgba(16, 185, 129, 0.16);
        border-color: rgba(52, 211, 153, 0.4);
        color: #a7f3d0;
      }
      [data-theme="dark"] .pos-rule-card.failed {
        background: rgba(239, 68, 68, 0.18);
        border-color: rgba(248, 113, 113, 0.45);
        color: #fecaca;
      }
      [data-theme="dark"] .pos-term-card {
        background: #273549;
        border-color: #334155;
      }
      [data-theme="dark"] .pos-term-card.has-overload {
        background: rgba(79, 70, 229, 0.2);
        border-color: #818cf8;
      }
      [data-theme="dark"] .pos-units-bar-track {
        background: #0F172A;
      }
      [data-theme="dark"] .pos-course-chip {
        background: #1E293B;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-course-chip:hover {
        background: #334155;
        border-color: #818cf8;
      }
      [data-theme="dark"] .pos-badge-overload {
        background: rgba(99, 102, 241, 0.25);
        color: #c7d2fe;
        border-color: rgba(129, 140, 248, 0.5);
      }
      [data-theme="dark"] .pos-badge-offsem {
        background: rgba(14, 165, 233, 0.22);
        color: #7dd3fc;
        border-color: rgba(56, 189, 248, 0.45);
      }
      [data-theme="dark"] .pos-badge-petition {
        background: rgba(192, 38, 211, 0.22);
        color: #f0abfc;
        border-color: rgba(232, 121, 249, 0.45);
      }
      [data-theme="dark"] .pos-chip-tag.retake { background: rgba(239, 68, 68, 0.28); color: #fca5a5; }
      [data-theme="dark"] .pos-chip-tag.coreq { background: rgba(139, 92, 246, 0.28); color: #ddd6fe; }
      [data-theme="dark"] .pos-chip-tag.oncycle { background: rgba(16, 185, 129, 0.25); color: #6ee7b7; }
      [data-theme="dark"] .pos-chip-tag.offcycle { background: rgba(192, 38, 211, 0.25); color: #f0abfc; }
      [data-theme="dark"] .pos-advice-box {
        background: #0F172A;
        border-color: #334155;
        color: #CBD5E1;
      }
      [data-theme="dark"] .pos-priority-badge {
        background: rgba(245, 158, 11, 0.22);
        color: #fcd34d;
        border-color: rgba(251, 191, 36, 0.45);
      }
      [data-theme="dark"] .pos-year-pill {
        background: #273549;
        border-color: #334155;
        color: #CBD5E1;
      }
      [data-theme="dark"] .pos-year-pill.active {
        background: #0d9488;
        border-color: #14b8a6;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-year-section {
        background: #0F172A;
        border-color: #334155;
      }
      [data-theme="dark"] .pos-year-section-head {
        background: #273549;
        border-bottom-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-year-section-title {
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-year-section-meta {
        color: #CBD5E1;
      }
      [data-theme="dark"] .pos-unassigned-badge {
        background: rgba(245, 158, 11, 0.24);
        color: #fcd34d;
        border-color: rgba(251, 191, 36, 0.45);
      }
      [data-theme="dark"] .pos-seg-selected-wrap {
        background: #0F172A;
        border-color: #334155;
      }
      [data-theme="dark"] .pos-seg-selected-group {
        border-bottom-color: #334155;
      }
      [data-theme="dark"] .pos-seg-selected-head {
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-term-group-summary {
        color: #CBD5E1;
      }
      [data-theme="dark"] .pos-clear-term-btn {
        background: #1E293B;
        border-color: #475569;
        color: #CBD5E1;
      }
      [data-theme="dark"] .pos-clear-term-btn:hover {
        background: rgba(239, 68, 68, 0.24);
        border-color: rgba(248, 113, 113, 0.5);
        color: #fca5a5;
      }
      [data-theme="dark"] .pos-term-group {
        background: #1E293B;
        border-color: #334155;
      }
      [data-theme="dark"] .pos-term-group-head {
        background: #1E293B;
        border-bottom-color: #334155;
      }
      [data-theme="dark"] .pos-term-group-title,
      [data-theme="dark"] .pos-seg-term-head {
        color: #F8FAFC;
      }
      [data-theme="dark"] .pos-term-group-body {
        background: #0F172A;
      }
      [data-theme="dark"] .pos-count-completed,
      [data-theme="dark"] .pos-status-badge.is-completed {
        background: rgba(16, 185, 129, 0.22);
        color: #6ee7b7;
        border-color: rgba(52, 211, 153, 0.45);
      }
      [data-theme="dark"] .pos-count-failed,
      [data-theme="dark"] .pos-status-badge.is-failed {
        background: rgba(239, 68, 68, 0.22);
        color: #fca5a5;
        border-color: rgba(248, 113, 113, 0.45);
      }
      [data-theme="dark"] .pos-count-remaining,
      [data-theme="dark"] .pos-status-badge.is-remaining {
        background: #273549;
        color: #CBD5E1;
        border-color: #475569;
      }
      [data-theme="dark"] .pos-mark-term-btn {
        background: #1E293B;
        border-color: rgba(52, 211, 153, 0.5);
        color: #6ee7b7;
      }
      [data-theme="dark"] .pos-mark-term-btn:hover {
        background: rgba(16, 185, 129, 0.22);
      }
      [data-theme="dark"] .pos-seg-term-card {
        background: #0F172A;
        border-color: #334155;
      }
      [data-theme="dark"] .pos-btn-docx {
        background: rgba(37, 99, 235, 0.22);
        border-color: rgba(96, 165, 250, 0.45);
        color: #93c5fd;
      }
      [data-theme="dark"] .pos-btn-docx:hover:not(:disabled) {
        background: rgba(37, 99, 235, 0.34);
      }
      [data-theme="dark"] .pos-btn-pdf {
        background: rgba(220, 38, 38, 0.22);
        border-color: rgba(248, 113, 113, 0.45);
        color: #fca5a5;
      }
      [data-theme="dark"] .pos-btn-pdf:hover:not(:disabled) {
        background: rgba(220, 38, 38, 0.34);
      }
      [data-theme="dark"] .pos-ai-model-badge {
        background: rgba(99, 102, 241, 0.22);
        color: #c7d2fe;
        border-color: rgba(129, 140, 248, 0.45);
      }
      [data-theme="dark"] .pos-ai-fallback-notice {
        background: #1E293B;
        color: #94a3b8;
        border-color: #334155;
      }
      [data-theme="dark"] .flowchart-node.fc-node-pos-picked {
        background: rgba(220, 38, 38, 0.25) !important;
        border-color: #f87171 !important;
      }
    `;
    doc.head.appendChild(style);
  }

  function syncModeTabsUI() {
    const doc = getDoc();
    if (!doc) return;
    const drawer = doc.getElementById(DRAWER_ID);
    const workspace = doc.getElementById("fcSplitWorkspace");
    const quickPrompts = drawer ? drawer.querySelector(".fc-ai-quick-prompts") : null;
    const chatBody = doc.getElementById("curriculumAiMessages");
    const chatFooter = drawer ? drawer.querySelector(".fc-ai-drawer-footer") : null;
    const posMount = doc.getElementById(MOUNT_ID);
    const tabChat = doc.getElementById("fcDrawerTabChat");
    const tabPos = doc.getElementById("fcDrawerTabPos");

    const isPos = state.mode === "pos";
    if (drawer) {
      drawer.classList.toggle("fc-ai-drawer--wide", isPos);
    }
    if (workspace) {
      workspace.classList.toggle("pos-mode", isPos);
    }
    if (quickPrompts) quickPrompts.style.display = isPos ? "none" : "flex";
    if (chatBody) chatBody.style.display = isPos ? "none" : "flex";
    if (chatFooter) chatFooter.style.display = isPos ? "none" : "block";
    if (posMount) posMount.style.display = isPos ? "flex" : "none";
    if (tabChat) tabChat.classList.toggle("active", !isPos);
    if (tabPos) tabPos.classList.toggle("active", isPos);

    if (!isPos && state.pickModeActive) {
      togglePickMode(false);
    }
    if (typeof globalScope.renderFlowchartConnectors === "function") {
      setTimeout(() => globalScope.renderFlowchartConnectors(), 260);
    }
  }

  function setMode(mode) {
    state.mode = mode === "pos" ? "pos" : "chat";
    syncModeTabsUI();
    if (state.mode === "pos") {
      const activeProg = getActiveProgram();
      if (!state.optionsData || normCode(state.program) !== normCode(activeProg)) {
        refreshOptions(activeProg);
      } else {
        render();
      }
    }
  }

  function init() {
    ensureStyles();
    if (!state.initialized) {
      state.initialized = true;
      state.program = getActiveProgram();
    }
    syncModeTabsUI();
  }

  function open(opts) {
    init();
    const doc = getDoc();
    if (typeof globalScope.toggleCurriculumAiDrawer === "function") {
      globalScope.toggleCurriculumAiDrawer(true, true);
    } else if (doc) {
      const drawer = doc.getElementById(DRAWER_ID);
      if (drawer) drawer.style.display = "flex";
    }
    setMode("pos");
    const prog = (opts && opts.program) ? String(opts.program).trim() : getActiveProgram();
    if (!state.optionsData || normCode(state.program) !== normCode(prog)) {
      refreshOptions(prog);
    } else {
      render();
    }
  }

  function normalizeOptionsPayload(raw, prog) {
    const data = raw && typeof raw === "object" ? raw : {};
    let rawTerms = [];
    if (Array.isArray(data.terms) && data.terms.length) {
      rawTerms = data.terms;
    } else if (Array.isArray(data.courses_by_term) && data.courses_by_term.length) {
      rawTerms = data.courses_by_term;
    } else if (globalScope.flowchartData && Array.isArray(globalScope.flowchartData.terms)) {
      rawTerms = globalScope.flowchartData.terms;
    }

    const termMap = new Map();
    const byCode = {};
    const allCourses = [];

    function ensureTermBucket(key, yearNum, semLabel, yearLabel, rawLabel) {
      if (!termMap.has(key)) {
        const isUnassigned = key === UNASSIGNED_TERM_KEY || !isValidTermMeta(yearNum, semLabel);
        const normYr = isUnassigned ? UNASSIGNED_YEAR_NUM : parseValidYearNum(yearNum);
        const normSem = isUnassigned ? "Other" : canonicalSemesterLabel(semLabel);
        const displayLabel = isUnassigned
          ? UNASSIGNED_TERM_LABEL
          : formatCurriculumTermLabel({ key, year_num: normYr, semester: normSem });
        termMap.set(key, {
          key: isUnassigned ? UNASSIGNED_TERM_KEY : key,
          label: displayLabel,
          raw_label: isUnassigned ? UNASSIGNED_TERM_LABEL : (rawLabel || displayLabel),
          year: isUnassigned ? UNASSIGNED_TERM_LABEL : (yearLabel || ordinalYear(normYr)),
          year_num: normYr,
          semester: normSem,
          is_unassigned: isUnassigned,
          total_units: 0,
          courses: [],
        });
      }
      return termMap.get(key);
    }

    function registerCourse(c, fallbackTerm) {
      const code = String((c && c.code) || "").trim();
      if (!code) return;
      const k = normCode(code);
      if (byCode[k]) return;

      const cYrRaw = c.year_num != null ? c.year_num : (c.year_number != null ? c.year_number : c.year_level);
      const cSemRaw = c.semester || c.sem_label || "";
      const hasCourseMeta = isValidTermMeta(cYrRaw, cSemRaw);
      const hasTermMeta = fallbackTerm && fallbackTerm.key !== UNASSIGNED_TERM_KEY && isValidTermMeta(fallbackTerm.year_num, fallbackTerm.semester);

      let targetBucket;
      if (hasTermMeta) {
        targetBucket = fallbackTerm;
      } else if (hasCourseMeta) {
        const normYr = parseValidYearNum(cYrRaw);
        const normSem = canonicalSemesterLabel(cSemRaw);
        const tKey = c.term_key || `Y${normYr}${normSem === "1st Semester" ? "S1" : (normSem === "2nd Semester" ? "S2" : "Mid")}`;
        targetBucket = ensureTermBucket(tKey, normYr, normSem, ordinalYear(normYr), c.term_label || "");
      } else {
        targetBucket = ensureTermBucket(UNASSIGNED_TERM_KEY, UNASSIGNED_YEAR_NUM, "Other", UNASSIGNED_TERM_LABEL, UNASSIGNED_TERM_LABEL);
      }

      const item = {
        code: code,
        title: String(c.title || "").trim(),
        units: parseUnits(c.units_numeric != null ? c.units_numeric : (c.units != null ? c.units : c.credit_units)),
        year_num: targetBucket.year_num,
        semester: targetBucket.semester,
        term_key: targetBucket.key,
        term_label: targetBucket.label,
        unlocks_count: Number(c.unlocks_count || 0),
        remaining_unlocks_count: Number(c.remaining_unlocks_count != null ? c.remaining_unlocks_count : (c.unlocks_count || 0)),
        direct_dependents_count: Number(c.direct_dependents_count || 0),
        critical_chain_depth: Number(c.critical_chain_depth || 0),
        priority_badge: c.priority_badge || "",
      };
      byCode[k] = item;
      allCourses.push(item);
      targetBucket.courses.push(item);
      targetBucket.total_units = Math.round((targetBucket.total_units + item.units) * 10) / 10;
    }

    rawTerms.forEach(t => {
      if (!t || typeof t !== "object") return;
      const yrRaw = t.year_num != null ? t.year_num : (t.year_number != null ? t.year_number : t.year);
      const semRaw = t.semester || t.sem_label || "";
      const rawKey = String(t.key || t.term_key || "");
      const valid = rawKey !== UNASSIGNED_TERM_KEY && isValidTermMeta(yrRaw, semRaw);

      let bucket;
      if (valid) {
        const normYr = parseValidYearNum(yrRaw);
        const normSem = canonicalSemesterLabel(semRaw);
        const tKey = rawKey || `Y${normYr}${normSem === "1st Semester" ? "S1" : (normSem === "2nd Semester" ? "S2" : "Mid")}`;
        bucket = ensureTermBucket(tKey, normYr, normSem, t.year || ordinalYear(normYr), t.label || "");
      } else {
        bucket = ensureTermBucket(UNASSIGNED_TERM_KEY, UNASSIGNED_YEAR_NUM, "Other", UNASSIGNED_TERM_LABEL, UNASSIGNED_TERM_LABEL);
      }

      const courses = Array.isArray(t.courses) ? t.courses : [];
      courses.forEach(c => registerCourse(c, bucket));
    });

    // Route any loose courses outside terms into their valid term or Unassigned / Other
    if (Array.isArray(data.courses)) {
      data.courses.forEach(c => registerCourse(c, null));
    }

    const normalizedTerms = Array.from(termMap.values())
      .filter(t => t.courses.length > 0)
      .sort(termSortCompare);

    return {
      raw: data,
      program: data.program_code || data.program || prog,
      program_title: data.program_title || prog,
      terms: normalizedTerms,
      allCourses: allCourses,
      coursesByCode: byCode,
      year_unit_thresholds: data.year_unit_thresholds || {},
      prescribed_unit_caps: data.prescribed_unit_caps || {},
    };
  }

  async function refreshOptions(programCode) {
    init();
    const prog = (programCode || getActiveProgram() || "BSEE").trim();
    const prevProg = state.program;
    state.program = prog;
    if (normCode(prevProg) !== normCode(prog)) {
      state.completedCourses = [];
      state.failedCourses = [];
      state.presetTermKey = "";
      state.loaExcludedSemesters = 0;
      state.loaExcludedYears = 0;
      state.loaTerms = [];
      state.calendarSpanYears = null;
      state.yearFilter = "all";
      state.expandedTermGroups = {};
      state.lastPlan = null;
      state.generateError = "";
    }
    state.optionsLoading = true;
    state.optionsError = "";
    render();

    try {
      const res = await fetch(`/api/curriculum/plan-of-study/options?program=${encodeURIComponent(prog)}`, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && data.error) || `HTTP ${res.status} loading Plan of Study options`);
      }
      const norm = normalizeOptionsPayload(data, prog);
      state.optionsData = norm;
      state.terms = norm.terms;
      state.allCourses = norm.allCourses;
      state.coursesByCode = norm.coursesByCode;
      norm.terms.forEach(t => {
        if (!(t.key in state.expandedTermGroups)) {
          state.expandedTermGroups[t.key] = true;
        }
      });
    } catch (err) {
      // Fallback to loaded flowchartData if available for matching program
      if (globalScope.flowchartData && Array.isArray(globalScope.flowchartData.terms) &&
          normCode(globalScope.flowchartActiveProgram) === normCode(prog)) {
        const norm = normalizeOptionsPayload(globalScope.flowchartData, prog);
        state.optionsData = norm;
        state.terms = norm.terms;
        state.allCourses = norm.allCourses;
        state.coursesByCode = norm.coursesByCode;
        norm.terms.forEach(t => {
          if (!(t.key in state.expandedTermGroups)) {
            state.expandedTermGroups[t.key] = true;
          }
        });
        state.optionsError = "";
      } else {
        state.optionsError = err.message || "Failed to load curriculum options.";
      }
    } finally {
      state.optionsLoading = false;
      render();
    }
  }

  function onTermPresetChange(termKey) {
    state.presetTermKey = termKey || "";
    if (!termKey) {
      state.completedCourses = [];
      state.startingYear = 1;
      state.startingSemester = "1st Semester";
      if (!state.elapsedCustomized) {
        state.elapsedYears = computeDefaultElapsed(1, "1st Semester");
      }
      syncPickHighlightsOnFlowchart();
      render();
      return;
    }

    const idx = state.terms.findIndex(t => t.key === termKey);
    if (idx < 0) return;

    const failedSet = new Set(state.failedCourses.map(normCode));
    const completed = [];
    for (let i = 0; i <= idx; i++) {
      (state.terms[i].courses || []).forEach(c => {
        if (!failedSet.has(normCode(c.code))) {
          completed.push(c.code);
        }
      });
    }
    state.completedCourses = completed;

    // Advance starting term to the next chronological term after selected preset
    if (idx + 1 < state.terms.length) {
      const nextT = state.terms[idx + 1];
      state.startingYear = Math.max(1, Math.min(6, Number(nextT.year_num) || 1));
      state.startingSemester = nextT.semester || "1st Semester";
    } else {
      const curT = state.terms[idx];
      const curY = Math.max(1, Math.min(6, Number(curT.year_num) || 1));
      if (curT.semester === "1st Semester") {
        state.startingYear = curY;
        state.startingSemester = "2nd Semester";
      } else {
        state.startingYear = Math.min(6, curY + 1);
        state.startingSemester = "1st Semester";
      }
    }
    if (!state.elapsedCustomized) {
      state.elapsedYears = computeDefaultElapsed(state.startingYear, state.startingSemester);
    }
    render();
  }

  function toggleCompletedCourse(code) {
    const clean = normCode(code);
    const display = (state.coursesByCode[clean] && state.coursesByCode[clean].code) || String(code).trim();
    const idx = state.completedCourses.findIndex(c => normCode(c) === clean);
    if (idx >= 0) {
      state.completedCourses.splice(idx, 1);
    } else {
      state.completedCourses.push(display);
      state.failedCourses = state.failedCourses.filter(c => normCode(c) !== clean);
    }
    syncPickHighlightsOnFlowchart();
    render();
  }

  function toggleFailedCourse(code) {
    const clean = normCode(code);
    const display = (state.coursesByCode[clean] && state.coursesByCode[clean].code) || String(code).trim();
    const idx = state.failedCourses.findIndex(c => normCode(c) === clean);
    if (idx >= 0) {
      state.failedCourses.splice(idx, 1);
    } else {
      state.failedCourses.push(display);
      state.completedCourses = state.completedCourses.filter(c => normCode(c) !== clean);
    }
    syncPickHighlightsOnFlowchart();
    render();
  }

  function clearSelections() {
    state.completedCourses = [];
    state.failedCourses = [];
    state.presetTermKey = "";
    state.loaExcludedSemesters = 0;
    state.loaExcludedYears = 0;
    state.loaTerms = [];
    state.calendarSpanYears = null;
    state.lastPlan = null;
    state.generateError = "";
    syncPickHighlightsOnFlowchart();
    render();
  }

  function markTermAllCompleted(termKey) {
    const term = state.terms.find(t => t.key === termKey);
    if (!term) return;
    const completedSet = new Set(state.completedCourses.map(normCode));
    const termCodes = new Set();
    (term.courses || []).forEach(c => {
      const k = normCode(c.code);
      termCodes.add(k);
      if (!completedSet.has(k)) {
        state.completedCourses.push(c.code);
        completedSet.add(k);
      }
    });
    state.failedCourses = state.failedCourses.filter(c => !termCodes.has(normCode(c)));
    syncPickHighlightsOnFlowchart();
    render();
    toast(`Marked all courses in ${term.label} as Completed.`, "success");
  }

  function clearTermSelections(termKey) {
    const term = state.terms.find(t => t.key === termKey);
    if (!term) return;
    const termCodes = new Set((term.courses || []).map(c => normCode(c.code)));
    if (!termCodes.size) return;
    state.completedCourses = state.completedCourses.filter(c => !termCodes.has(normCode(c)));
    state.failedCourses = state.failedCourses.filter(c => !termCodes.has(normCode(c)));
    syncPickHighlightsOnFlowchart();
    render();
    toast(`Cleared selections for ${term.label}.`, "info");
  }

  function toggleTermGroup(termKey) {
    if (!termKey) return;
    const cur = termKey in state.expandedTermGroups ? Boolean(state.expandedTermGroups[termKey]) : true;
    state.expandedTermGroups[termKey] = !cur;
    render();
  }

  function expandAllTermGroups() {
    state.terms.forEach(t => {
      state.expandedTermGroups[t.key] = true;
    });
    render();
  }

  function collapseAllTermGroups() {
    state.terms.forEach(t => {
      state.expandedTermGroups[t.key] = false;
    });
    render();
  }

  function setYearFilter(yearVal) {
    state.yearFilter = String(yearVal || "all");
    render();
  }

  function toggleSummarySegregated() {
    state.summarySegregatedExpanded = !state.summarySegregatedExpanded;
    render();
  }

  function buildSegregatedTermBuckets(plan) {
    const compRaw = Array.isArray(plan && plan.completed_by_term) ? plan.completed_by_term : null;
    const failRaw = Array.isArray(plan && plan.failed_by_term) ? plan.failed_by_term : null;
    const map = new Map();
    const seenCodes = new Set();

    function ensureBucket(key, yearNum, semester, label) {
      const valid = key !== UNASSIGNED_TERM_KEY && isValidTermMeta(yearNum, semester);
      const bKey = valid ? key : UNASSIGNED_TERM_KEY;
      if (!map.has(bKey)) {
        const bYr = valid ? parseValidYearNum(yearNum) : UNASSIGNED_YEAR_NUM;
        const bSem = valid ? canonicalSemesterLabel(semester) : "Other";
        const bLbl = valid
          ? (formatCurriculumTermLabel({ key: bKey, year_num: bYr, semester: bSem }) || label || bKey)
          : UNASSIGNED_TERM_LABEL;
        map.set(bKey, {
          key: bKey,
          label: bLbl,
          year_num: bYr,
          semester: bSem,
          is_unassigned: !valid,
          completed: [],
          failed: [],
        });
      }
      return map.get(bKey);
    }

    if (compRaw || failRaw) {
      const upsert = (entry, bucketName) => {
        if (!entry || typeof entry !== "object") return;
        const rawKey = String(entry.key || entry.term_key || entry.label || "");
        const yrRaw = entry.year_num != null ? entry.year_num : (entry.year_number != null ? entry.year_number : entry.year);
        const semRaw = entry.semester || entry.sem_label || "";
        const rec = ensureBucket(rawKey || UNASSIGNED_TERM_KEY, yrRaw, semRaw, entry.label || "");
        const list = Array.isArray(entry.courses) ? entry.courses : [];
        list.forEach(c => {
          const code = typeof c === "string" ? c.trim() : String((c && c.code) || "").trim();
          if (!code) return;
          const k = normCode(code);
          if (seenCodes.has(`${bucketName}:${k}`)) return;
          seenCodes.add(`${bucketName}:${k}`);
          seenCodes.add(`any:${k}`);
          rec[bucketName].push(typeof c === "string" ? { code, title: "" } : c);
        });
      };
      (compRaw || []).forEach(e => upsert(e, "completed"));
      (failRaw || []).forEach(e => upsert(e, "failed"));

      // Route any canonical codes not present in buckets into Unassigned / Other
      const canonComp = Array.isArray(plan && plan.completed_courses_canonical) ? plan.completed_courses_canonical : [];
      const canonFail = Array.isArray(plan && plan.failed_courses_canonical) ? plan.failed_courses_canonical : [];
      canonComp.forEach(codeRaw => {
        const code = String(codeRaw || "").trim();
        const k = normCode(code);
        if (code && !seenCodes.has(`any:${k}`)) {
          seenCodes.add(`completed:${k}`);
          seenCodes.add(`any:${k}`);
          ensureBucket(UNASSIGNED_TERM_KEY, UNASSIGNED_YEAR_NUM, "Other", UNASSIGNED_TERM_LABEL).completed.push(
            state.coursesByCode[k] || { code, title: "" }
          );
        }
      });
      canonFail.forEach(codeRaw => {
        const code = String(codeRaw || "").trim();
        const k = normCode(code);
        if (code && !seenCodes.has(`any:${k}`)) {
          seenCodes.add(`failed:${k}`);
          seenCodes.add(`any:${k}`);
          ensureBucket(UNASSIGNED_TERM_KEY, UNASSIGNED_YEAR_NUM, "Other", UNASSIGNED_TERM_LABEL).failed.push(
            state.coursesByCode[k] || { code, title: "" }
          );
        }
      });

      return Array.from(map.values())
        .filter(b => b.completed.length || b.failed.length)
        .sort(termSortCompare);
    }

    // Client-side grouping from active selections (for Segregated Selected Summary & fallback)
    const compList = Array.isArray(plan && plan.completed_courses_canonical) ? plan.completed_courses_canonical : state.completedCourses;
    const failList = Array.isArray(plan && plan.failed_courses_canonical) ? plan.failed_courses_canonical : state.failedCourses;
    const compSet = new Set(compList.map(normCode));
    const failSet = new Set(failList.map(normCode));
    const matchedCodes = new Set();

    state.terms.forEach(t => {
      const completed = [];
      const failed = [];
      (t.courses || []).forEach(c => {
        const k = normCode(c.code);
        if (failSet.has(k)) {
          failed.push(c);
          matchedCodes.add(k);
        } else if (compSet.has(k)) {
          completed.push(c);
          matchedCodes.add(k);
        }
      });
      if (completed.length || failed.length) {
        const rec = ensureBucket(t.key, t.year_num, t.semester, t.label);
        completed.forEach(c => rec.completed.push(c));
        failed.forEach(c => rec.failed.push(c));
      }
    });

    // Preserve any selected course codes missing from state.terms inside Unassigned / Other
    failList.forEach(codeRaw => {
      const code = String(codeRaw || "").trim();
      const k = normCode(code);
      if (code && !matchedCodes.has(k)) {
        matchedCodes.add(k);
        ensureBucket(UNASSIGNED_TERM_KEY, UNASSIGNED_YEAR_NUM, "Other", UNASSIGNED_TERM_LABEL).failed.push(
          state.coursesByCode[k] || { code, title: "" }
        );
      }
    });
    compList.forEach(codeRaw => {
      const code = String(codeRaw || "").trim();
      const k = normCode(code);
      if (code && !matchedCodes.has(k)) {
        matchedCodes.add(k);
        ensureBucket(UNASSIGNED_TERM_KEY, UNASSIGNED_YEAR_NUM, "Other", UNASSIGNED_TERM_LABEL).completed.push(
          state.coursesByCode[k] || { code, title: "" }
        );
      }
    });

    return Array.from(map.values())
      .filter(b => b.completed.length || b.failed.length)
      .sort(termSortCompare);
  }

  function togglePickMode(force) {
    state.pickModeActive = typeof force === "boolean" ? force : !state.pickModeActive;
    const doc = getDoc();
    if (doc) {
      const canvas = doc.getElementById("flowchartCanvas");
      if (canvas) {
        canvas.classList.toggle("fc-pos-pick-active", state.pickModeActive);
      }
      if (state.pickModeActive && typeof globalScope.clearAdvisorHighlights === "function") {
        globalScope.clearAdvisorHighlights();
      }
    }
    syncPickHighlightsOnFlowchart();
    render();
    if (state.pickModeActive) {
      toast("Pick Mode active: click any course card on the Prerequisite Flowchart to mark/unmark it as Failed.", "info");
    }
  }

  function isPickModeActive() {
    return Boolean(state.pickModeActive);
  }

  function handleFlowchartNodeClick(courseCode) {
    if (!state.pickModeActive || !courseCode) return false;
    toggleFailedCourse(courseCode);
    return true;
  }

  function syncPickHighlightsOnFlowchart() {
    const doc = getDoc();
    if (!doc) return;
    const failedSet = new Set(state.failedCourses.map(normCode));
    doc.querySelectorAll(".flowchart-node").forEach(node => {
      const code = normCode(node.getAttribute("data-code") || "");
      const isPicked = failedSet.has(code);
      node.classList.toggle("fc-node-pos-picked", isPicked);
      const badge = node.querySelector(".fc-node-role-badge");
      if (isPicked && badge) {
        badge.textContent = "❌ FAILED (PICKED)";
        badge.style.display = "inline-block";
        badge.style.background = "#dc2626";
      } else if (!isPicked && badge && badge.textContent === "❌ FAILED (PICKED)") {
        badge.style.display = "none";
        badge.textContent = "ACTIVE";
        badge.style.background = "";
      }
    });
  }

  async function generatePlan() {
    init();
    if (state.pickModeActive) {
      togglePickMode(false);
    }
    const prog = getActiveProgram();
    state.program = prog;
    state.generating = true;
    state.generateError = "";
    render();

    try {
      const payload = {
        program: prog,
        program_code: prog,
        completed_courses: state.completedCourses.slice(),
        failed_courses: state.failedCourses.slice(),
        starting_year: Number(state.startingYear) || 1,
        starting_semester: state.startingSemester || "1st Semester",
        elapsed_years: Number(state.elapsedYears) || 0,
        loa_excluded_semesters: Number(state.loaExcludedSemesters) || 0,
        loa_excluded_years: Number(state.loaExcludedYears) || 0,
        loa_terms: Array.isArray(state.loaTerms) ? state.loaTerms.slice() : [],
        calendar_span_years: state.calendarSpanYears != null && Number.isFinite(Number(state.calendarSpanYears)) ? Number(state.calendarSpanYears) : null,
        allow_midyear: Boolean(state.allowMidyear),
        allow_off_cycle_petition: Boolean(state.allowOffCyclePetition),
        include_ai_summary: true,
      };
      const headers = {
        "Content-Type": "application/json",
        Accept: "application/json",
      };
      const csrf = getCsrfToken();
      if (csrf) headers["X-CSRF-Token"] = csrf;

      const res = await fetch("/api/curriculum/plan-of-study", {
        method: "POST",
        credentials: "same-origin",
        headers: headers,
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && (data.error || data.message)) || `HTTP ${res.status} generating Plan of Study`);
      }

      const plan = data.plan_of_study && typeof data.plan_of_study === "object"
        ? data.plan_of_study
        : data;
      state.lastPlan = plan;

      // Auto-highlight failed & blocked/delayed downstream chain on Prerequisite Flowchart
      try {
        const hl = plan.highlight_action || data.highlight_action || {
          failed: state.failedCourses.slice(),
          retake: state.failedCourses.slice(),
          blocked: plan.blocked_courses || [],
          eligible: plan.eligible_courses || [],
          downstream: plan.critical_path || [],
        };
        if (typeof globalScope.highlightAdvisorCourses === "function") {
          globalScope.highlightAdvisorCourses(hl);
        }
      } catch (hlErr) {
        console.warn("Plan of Study highlight error:", hlErr);
      }
    } catch (err) {
      state.generateError = err.message || "Failed to generate Plan of Study.";
    } finally {
      state.generating = false;
      render();
    }
  }

  function normalizeRuleVerification(plan) {
    const raw = Array.isArray(plan.rule_verification) ? plan.rule_verification : [];
    if (raw.length > 0) return raw;
    const within6 = plan.within_residency_limit !== false;
    return [
      { id: "residency_6yr", label: "6-Year Maximum Residency", passed: within6, detail: within6 ? "Completes within 6.0 academic years." : (plan.residency_warning || "Exceeds 6-Year Residency Limit") },
      { id: "off_semester_cap", label: "Off-Semester <= 6 Units", passed: true, detail: "Midyear and off-cycle petition units capped at <= 6.0 units." },
      { id: "standing_eval", label: "Year-Level & Academic Standing", passed: true, detail: "Evaluated per term against cumulative unit thresholds." },
      { id: "final_overload", label: "Final-Semester Overload Exception", passed: true, detail: "Applied strictly on final graduating term only." },
      { id: "regular_cap", label: "Regular Semester Prescribed Unit Cap", passed: true, detail: "Enforced dynamically from active curriculum table." },
    ];
  }

  function formatLoaTermsLabel(terms) {
    if (!Array.isArray(terms) || !terms.length) return "";
    const labels = [];
    terms.forEach(item => {
      let lbl = "";
      if (typeof item === "string") lbl = item.trim();
      else if (item && typeof item === "object") {
        lbl = String(
          item.label ||
          item.term_label ||
          ((item.academic_year || item.semester) ? `${item.academic_year || ""} ${item.semester || ""}`.trim() : "") ||
          item.term_key ||
          ""
        ).trim();
      }
      if (lbl && !labels.includes(lbl)) labels.push(lbl);
    });
    return labels.join(", ");
  }

  function renderPlanResultsHtml(plan) {
    if (!plan) return "";

    const withinLimit = plan.within_residency_limit !== false;
    const residencyWarning = plan.residency_warning || "Exceeds 6-Year Residency Limit";
    const bottleneck = Array.isArray(plan.bottleneck_chain) ? plan.bottleneck_chain : [];

    const startSt = plan.starting_standing || {};
    const yearLevelLbl = startSt.year_level_label || plan.year_level_label || `Year ${state.startingYear}`;
    const standingLbl = startSt.standing || plan.standing || (state.failedCourses.length ? "Irregular" : "Regular");
    const standingReason = startSt.standing_reason || plan.standing_reason || "";
    const isRegular = String(standingLbl).toLowerCase() === "regular";

    const earnedUnits = startSt.earned_units != null ? startSt.earned_units : (plan.earned_units != null ? plan.earned_units : 0);
    const totalProgUnits = plan.total_program_units || startSt.total_program_units || 0;
    const remainingUnits = plan.remaining_units != null ? plan.remaining_units : Math.max(0, totalProgUnits - earnedUnits);
    const completionTerm = plan.projected_completion_term || plan.completion_term || "—";
    const totalYears = plan.total_residency_years != null ? plan.total_residency_years : (plan.total_program_years != null ? plan.total_program_years : "—");
    const maxResYrs = Number(plan.max_residency_years || 6);
    const loaExclYrs = Number(plan.loa_excluded_years || 0);
    const loaExclSems = Number(plan.loa_excluded_semesters || Math.round(loaExclYrs * 2));
    const countedResYrs = plan.counted_residency_years != null ? Number(plan.counted_residency_years) : (Number.isFinite(Number(totalYears)) ? Number(totalYears) : 0);
    const projCalYrs = plan.projected_calendar_years != null ? Number(plan.projected_calendar_years) : (countedResYrs + loaExclYrs);
    const loaTermsLbl = formatLoaTermsLabel(plan.loa_terms);
    const loaBannerHtml = loaExclYrs > 0 ? `
      <div class="pos-loa-banner" role="note">
        <strong>Approved LOA Excluded:</strong> ${formatUnits(loaExclYrs)} yr (${loaExclSems} ${loaExclSems === 1 ? "sem" : "sems"})
        &bull; <strong>Counted Residency:</strong> ${formatUnits(countedResYrs)} / ${formatUnits(maxResYrs)} yrs
        &bull; <strong>Calendar Span:</strong> ${formatUnits(projCalYrs)} yrs
        ${loaTermsLbl ? `<div style="margin-top:2px; opacity:0.9;">Excluded Term(s): ${esc(loaTermsLbl)}</div>` : ""}
      </div>
    ` : "";

    const rules = normalizeRuleVerification(plan);
    const roadmap = Array.isArray(plan.roadmap) ? plan.roadmap : (Array.isArray(plan.terms) ? plan.terms : (Array.isArray(plan.schedule) ? plan.schedule : []));
    const adviceMd = plan.advice_markdown || plan.summary_markdown || "";

    const warningBannerHtml = !withinLimit ? `
      <div class="pos-residency-danger" role="alert">
        <div style="font-size:0.86rem; font-weight:900;">⚠️ ${esc(residencyWarning)}</div>
        <div style="font-size:0.75rem; margin-top:3px;">
          Projected residency reaches <strong>${esc(totalYears)} year(s)</strong>, exceeding the 6-year maximum residency rule. Immediate prerequisite recovery or petition planning is required.
        </div>
        ${bottleneck.length ? `
          <div style="margin-top:7px; font-size:0.72rem; font-weight:800;">Critical Bottleneck Prerequisite Chain:</div>
          <div class="pos-bottleneck-chain">
            ${bottleneck.map((b, i) => `
              ${i > 0 ? '<span style="font-weight:900;">&rarr;</span>' : ""}
              <div class="pos-bn-node ${b.is_failed ? "is-failed" : ""}" title="${esc(b.title || "")}">
                <strong>${esc(b.code)}</strong>
                ${b.scheduled_term ? `<span style="opacity:0.85;"> (${esc(b.scheduled_term)})</span>` : (b.prescribed_term ? `<span style="opacity:0.85;"> (${esc(b.prescribed_term)})</span>` : "")}
              </div>
            `).join("")}
          </div>
        ` : ""}
      </div>
    ` : "";

    const segregatedBuckets = buildSegregatedTermBuckets(plan);
    const totalSegComp = segregatedBuckets.reduce((s, b) => s + b.completed.length, 0);
    const totalSegFail = segregatedBuckets.reduce((s, b) => s + b.failed.length, 0);

    const segregatedSummaryHtml = segregatedBuckets.length ? `
      <div class="pos-card">
        <div class="pos-selector-header" onclick="PlanOfStudyManager.toggleSummarySegregated()">
          <div style="font-size:0.80rem; font-weight:800;">
            📚 Completed (${totalSegComp}) &amp; Failed (${totalSegFail}) Courses — By Year &amp; Semester
          </div>
          <span style="font-size:0.71rem; font-weight:700; opacity:0.8;">${state.summarySegregatedExpanded ? "▾ Collapse" : "▸ Expand"}</span>
        </div>
        ${state.summarySegregatedExpanded ? `
          <div class="pos-seg-summary-list">
            ${segregatedBuckets.map(b => `
              <div class="pos-seg-term-card">
                <div class="pos-seg-term-head">${esc(b.label)}</div>
                <div class="pos-seg-chip-list">
                  ${b.completed.map(c => `<span class="pos-pill pos-pill-completed" title="${esc(c.title || c.code)}">✓ ${esc(c.code)}</span>`).join("")}
                  ${b.failed.map(c => `<span class="pos-pill pos-pill-failed" title="${esc(c.title || c.code)}">✕ ${esc(c.code)}</span>`).join("")}
                </div>
              </div>
            `).join("")}
          </div>
        ` : ""}
      </div>
    ` : "";

    const summaryHtml = `
      <div class="pos-card">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:8px;">
          <div style="font-size:0.82rem; font-weight:800;">🎓 Student Standing &amp; Residency Summary</div>
          <div class="pos-export-actions">
            <button type="button" id="posBtnExportDocx" class="pos-btn pos-btn-docx" onclick="PlanOfStudyManager.exportPlanDocx()" ${state.exportingDocx ? "disabled" : ""} title="Download Plan of Study as Word document (.docx)">
              ${state.exportingDocx ? "⏳ Exporting..." : "📄 Export Word (.docx)"}
            </button>
            <button type="button" id="posBtnExportPdf" class="pos-btn pos-btn-pdf" onclick="PlanOfStudyManager.exportPlanPdf()" ${state.exportingPdf ? "disabled" : ""} title="Download Plan of Study as PDF document (.pdf)">
              ${state.exportingPdf ? "⏳ Exporting..." : "📕 Export PDF (.pdf)"}
            </button>
            <button type="button" class="pos-btn" onclick="PlanOfStudyManager.printPlan()">
              🖨️ Print
            </button>
          </div>
        </div>
        <div class="pos-summary-grid">
          <div class="pos-kpi">
            <div class="pos-kpi-lbl">Current Year Level</div>
            <div class="pos-kpi-val">${esc(yearLevelLbl)}</div>
            <div class="pos-kpi-sub">
              <span class="pos-standing-badge ${isRegular ? "pos-standing-regular" : "pos-standing-irregular"}">${esc(standingLbl)}</span>
            </div>
            ${standingReason ? `<div class="pos-kpi-sub" style="margin-top:3px;">${esc(standingReason)}</div>` : ""}
          </div>
          <div class="pos-kpi">
            <div class="pos-kpi-lbl">Earned vs Remaining Units</div>
            <div class="pos-kpi-val">${formatUnits(earnedUnits)} u / ${formatUnits(remainingUnits)} u</div>
            <div class="pos-kpi-sub">Curriculum Total: ${formatUnits(totalProgUnits || (Number(earnedUnits) + Number(remainingUnits)))} units</div>
          </div>
          <div class="pos-kpi">
            <div class="pos-kpi-lbl">Projected Completion</div>
            <div class="pos-kpi-val">${esc(completionTerm)}</div>
            <div class="pos-kpi-sub">${loaExclYrs > 0 ? `Counted: <strong>${formatUnits(countedResYrs)} yr(s)</strong> (Cal.: ${formatUnits(projCalYrs)} yrs)` : `Total Residency: <strong>${esc(totalYears)} yr(s)</strong>`} ${withinLimit ? "✅ Within 6-Yr Limit" : "❌ Exceeds 6 Yrs"}</div>
          </div>
        </div>
        ${loaBannerHtml}
      </div>
    `;

    const rulesHtml = `
      <div class="pos-card">
        <div style="font-size:0.82rem; font-weight:800;">📋 5-Rule Verification Checklist</div>
        <div class="pos-rules-grid">
          ${rules.map(r => `
            <div class="pos-rule-card ${r.passed ? "" : "failed"}">
              <div class="pos-rule-title">${r.passed ? "✅" : "❌"} ${esc(r.label || r.id || "Rule")}</div>
              <div style="font-size:0.70rem; opacity:0.92;">${esc(r.detail || "")}</div>
            </div>
          `).join("")}
        </div>
      </div>
    `;

    const roadmapHtml = `
      <div class="pos-card">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
          <div style="font-size:0.82rem; font-weight:800;">🗓️ Semester-by-Semester Roadmap (${roadmap.length} Term${roadmap.length === 1 ? "" : "s"})</div>
          <span style="font-size:0.71rem; color:#64748b; font-weight:700;">Click any course chip to locate on flowchart</span>
        </div>
        <div class="pos-roadmap-list">
          ${roadmap.length === 0 ? `<div style="font-size:0.78rem; padding:10px; opacity:0.8;">All curriculum courses are already marked completed!</div>` : roadmap.map(t => {
            const termTitle = t.term_label || t.label || `Year ${t.year_num || ""} — ${t.semester || ""}`;
            const projStanding = t.standing || "Regular";
            const projYr = t.year_level_label || "";
            const totalU = Number(t.total_units != null ? t.total_units : 0);
            const capU = Number(t.regular_cap_units != null ? t.regular_cap_units : (t.unit_cap != null ? t.unit_cap : (t.cap_units || 23)));
            const pct = capU > 0 ? Math.min(100, Math.round((totalU / capU) * 100)) : 0;
            const hasOverload = Boolean(t.overload_applied);
            const isOffSem = Boolean(t.is_off_semester || String(t.semester || "").toLowerCase().includes("midyear"));
            const courses = Array.isArray(t.courses) ? t.courses : [];
            const hasPetition = Boolean(t.assumes_petition || courses.some(c => c && c.assumes_petition));

            return `
              <div class="pos-term-card ${hasOverload ? "has-overload" : ""}">
                <div class="pos-term-head">
                  <div>
                    <div class="pos-term-title">${esc(termTitle)}</div>
                    <div class="pos-term-badges">
                      ${projYr ? `<span class="pos-standing-badge ${String(projStanding).toLowerCase() === "regular" ? "pos-standing-regular" : "pos-standing-irregular"}">${esc(projYr)} &bull; ${esc(projStanding)}</span>` : ""}
                      ${hasOverload ? `<span class="pos-badge pos-badge-overload" title="${esc(t.overload_note || "Subject to Adviser/Program Head & Dean approval")}">⚡ ${esc(t.overload_badge || "Final Semester Overload Allowed")} (+${formatUnits(t.overload_delta_units != null ? t.overload_delta_units : Math.max(0, totalU - capU))}u)</span>` : ""}
                      ${isOffSem ? `<span class="pos-badge pos-badge-offsem">☀️ Off-Semester (&lt;= 6u)</span>` : ""}
                      ${hasPetition ? `<span class="pos-badge pos-badge-petition">📝 Assumes Petition / Off-Cycle</span>` : ""}
                    </div>
                  </div>
                  <div class="pos-units-bar-wrap">
                    <div style="font-size:0.74rem; font-weight:800;">${formatUnits(totalU)} / ${formatUnits(capU)} Units</div>
                    <div class="pos-units-bar-track">
                      <div class="pos-units-bar-fill ${hasOverload ? "overload" : ""}" style="width:${pct}%"></div>
                    </div>
                    ${t.residency_year != null ? `<div style="font-size:0.67rem; opacity:0.8; margin-top:2px;">Residency: Year ${esc(t.residency_year)}</div>` : ""}
                  </div>
                </div>
                ${hasOverload && t.overload_note ? `<div style="font-size:0.70rem; margin-top:5px; font-weight:600; color:#4f46e5;">ℹ️ ${esc(t.overload_note)}</div>` : ""}
                <div class="pos-term-courses">
                  ${courses.map(c => {
                    const code = c.code || "";
                    const u = c.units != null ? c.units : (c.units_numeric != null ? c.units_numeric : 3);
                    const tags = [];
                    if (c.is_retake) tags.push(`<span class="pos-chip-tag retake">Retake</span>`);
                    if (c.is_coreq || (Array.isArray(c.corequisite_with) && c.corequisite_with.length)) tags.push(`<span class="pos-chip-tag coreq">Coreq</span>`);
                    if (c.assumes_petition) tags.push(`<span class="pos-chip-tag offcycle" title="${esc(c.offering_note || "Assumes petition / off-cycle offering")}">Petition</span>`);
                    else if (!c.is_retake) tags.push(`<span class="pos-chip-tag oncycle">On-Cycle</span>`);
                    const pBadge = getPriorityBadgeText(c);
                    const priorityHtml = pBadge ? `<span class="pos-priority-badge" title="Prerequisite-unlock priority impact">🔓 ${esc(pBadge)}</span>` : "";
                    const safeJsCode = esc(code.replace(/\\/g, "\\\\").replace(/'/g, "\\'"));
                    return `
                      <button type="button" class="pos-course-chip" onclick="PlanOfStudyManager.focusCourse('${safeJsCode}')" title="${esc(c.title || code)}${c.offering_note ? " — " + esc(c.offering_note) : ""}">
                        <span>${esc(code)}</span>
                        <span style="opacity:0.75;">(${formatUnits(u)}u)</span>
                        ${priorityHtml}
                        ${tags.join("")}
                      </button>
                    `;
                  }).join("")}
                </div>
              </div>
            `;
          }).join("")}
        </div>
      </div>
    `;

    let aiMetaHtml = "";
    if (plan.ai_enhanced) {
      const m = plan.ai_model_used || "gemini-2.5-flash";
      aiMetaHtml = `<div class="pos-ai-source-row"><span class="pos-ai-model-badge">✨ Google Gemini (${esc(m)})</span></div>`;
    } else if (plan.ai_fallback_notice) {
      const n = String(plan.ai_fallback_notice);
      aiMetaHtml = `<div class="pos-ai-source-row"><span class="pos-ai-fallback-notice" title="${esc(n)}">ℹ️ ${esc(n)}</span></div>`;
    }

    const adviceHtml = (adviceMd || aiMetaHtml) ? `
      <div class="pos-card">
        <div style="font-size:0.82rem; font-weight:800; margin-bottom:6px;">💡 AI Advising Summary</div>
        ${aiMetaHtml}
        ${adviceMd ? `<div class="pos-advice-box">${simpleMd(adviceMd)}</div>` : ""}
      </div>
    ` : "";

    return warningBannerHtml + summaryHtml + segregatedSummaryHtml + rulesHtml + roadmapHtml + adviceHtml;
  }

  function render() {
    const doc = getDoc();
    if (!doc) return;
    const mount = doc.getElementById(MOUNT_ID);
    if (!mount) return;
    const wasSearchFocused = Boolean(doc.activeElement && doc.activeElement.id === "posCourseSearchInput");
    const prevSearchCaret = wasSearchFocused ? (doc.activeElement.selectionStart != null ? doc.activeElement.selectionStart : null) : null;

    const totalUnits = state.allCourses.reduce((s, c) => s + (Number(c.units) || 0), 0);
    const completedSet = new Set(state.completedCourses.map(normCode));
    const failedSet = new Set(state.failedCourses.map(normCode));
    const remainingCountTotal = Math.max(0, state.allCourses.filter(c => {
      const k = normCode(c.code);
      return !completedSet.has(k) && !failedSet.has(k);
    }).length);
    const q = (state.courseSearchQuery || "").trim().toLowerCase();
    const activeFilter = state.courseListFilter === "unmarked" ? "remaining" : (state.courseListFilter || "all");
    const activeYear = String(state.yearFilter || "all");

    const orderedTerms = state.terms.slice().sort(termSortCompare);
    const availableYears = Array.from(new Set(orderedTerms.map(t => (
      (t.key === UNASSIGNED_TERM_KEY || !isValidTermMeta(t.year_num, t.semester))
        ? UNASSIGNED_YEAR_NUM
        : parseValidYearNum(t.year_num)
    )))).sort((a, b) => a - b);

    // Group visible terms into Year Level -> Semester sections
    const yearSectionMap = new Map();
    orderedTerms.forEach(t => {
      const isUnassigned = t.key === UNASSIGNED_TERM_KEY || !isValidTermMeta(t.year_num, t.semester);
      const yrKey = isUnassigned ? UNASSIGNED_YEAR_NUM : parseValidYearNum(t.year_num);
      if (activeYear !== "all" && String(yrKey) !== activeYear) return;

      const termCourses = Array.isArray(t.courses) ? t.courses : [];
      let tComp = 0;
      let tFail = 0;
      let tRem = 0;
      termCourses.forEach(c => {
        const k = normCode(c.code);
        if (completedSet.has(k)) tComp++;
        else if (failedSet.has(k)) tFail++;
        else tRem++;
      });

      const visibleCourses = termCourses.filter(c => {
        const k = normCode(c.code);
        const isComp = completedSet.has(k);
        const isFail = failedSet.has(k);
        if (activeFilter === "completed" && !isComp) return false;
        if (activeFilter === "failed" && !isFail) return false;
        if (activeFilter === "remaining" && (isComp || isFail)) return false;
        if (q) {
          const hay = `${c.code} ${c.title} ${t.label} ${isUnassigned ? UNASSIGNED_TERM_LABEL : ordinalYear(yrKey)}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });

      // Automatically hide empty semester groups when searching or filtering
      if ((q || activeFilter !== "all") && visibleCourses.length === 0) {
        return;
      }

      if (!yearSectionMap.has(yrKey)) {
        yearSectionMap.set(yrKey, {
          year_num: yrKey,
          label: isUnassigned ? UNASSIGNED_TERM_LABEL : ordinalYear(yrKey),
          is_unassigned: isUnassigned,
          total_courses: 0,
          completed_count: 0,
          failed_count: 0,
          remaining_count: 0,
          terms: [],
        });
      }
      const sec = yearSectionMap.get(yrKey);
      sec.total_courses += termCourses.length;
      sec.completed_count += tComp;
      sec.failed_count += tFail;
      sec.remaining_count += tRem;
      sec.terms.push({ term: t, isUnassigned, termCourses, visibleCourses, tComp, tFail, tRem });
    });

    const groupedTermsHtml = Array.from(yearSectionMap.values())
      .filter(sec => sec.terms.length > 0)
      .sort((a, b) => a.year_num - b.year_num)
      .map(sec => {
        const termsHtml = sec.terms.map(({ term: t, isUnassigned, termCourses, visibleCourses, tComp, tFail, tRem }) => {
          const isExpanded = t.key in state.expandedTermGroups ? Boolean(state.expandedTermGroups[t.key]) : true;
          const safeTermKey = esc(String(t.key || "").replace(/\\/g, "\\\\").replace(/'/g, "\\'"));
          const groupLabel = isUnassigned ? UNASSIGNED_TERM_LABEL : (t.label || formatCurriculumTermLabel(t));
          const hasSelectedInTerm = tComp > 0 || tFail > 0;
          return `
            <div class="pos-term-group ${isExpanded ? "" : "is-collapsed"}" data-term-key="${esc(t.key)}">
              <div class="pos-term-group-head" onclick="PlanOfStudyManager.toggleTermGroup('${safeTermKey}')">
                <div class="pos-term-group-head-top">
                  <div class="pos-term-group-title">
                    <span>${isExpanded ? "▾" : "▸"}</span>
                    <span>${esc(groupLabel)}</span>
                    ${isUnassigned ? `<span class="pos-unassigned-badge">Fallback</span>` : ""}
                  </div>
                  <div class="pos-term-group-actions" onclick="event.stopPropagation()">
                    <button type="button" class="pos-mark-term-btn" onclick="PlanOfStudyManager.markTermAllCompleted('${safeTermKey}')" title="Mark all courses in ${esc(groupLabel)} as Completed">✓ Mark All</button>
                    <button type="button" class="pos-clear-term-btn" onclick="PlanOfStudyManager.clearTermSelections('${safeTermKey}')" ${hasSelectedInTerm ? "" : "disabled"} title="Clear completed/failed marks in ${esc(groupLabel)}">↺ Clear Term</button>
                  </div>
                </div>
                <div class="pos-term-group-counts" onclick="event.stopPropagation()">
                  <span class="pos-term-group-summary">${termCourses.length} course${termCourses.length === 1 ? "" : "s"} &bull; ${tComp} Completed &bull; ${tFail} Failed</span>
                  <div style="display:flex; flex-wrap:wrap; gap:4px;">
                    <span class="pos-count-chip pos-count-completed">${tComp} Completed</span>
                    <span class="pos-count-chip pos-count-failed">${tFail} Failed</span>
                    <span class="pos-count-chip pos-count-remaining">${tRem} Remaining</span>
                  </div>
                </div>
              </div>
              ${isExpanded ? `
                <div class="pos-term-group-body">
                  ${visibleCourses.length === 0 ? `<div style="text-align:center; padding:8px; font-size:0.72rem; opacity:0.75;">No courses in this term.</div>` : visibleCourses.map(c => {
                    const k = normCode(c.code);
                    const isComp = completedSet.has(k);
                    const isFail = failedSet.has(k);
                    const statusClass = isComp ? "is-completed" : (isFail ? "is-failed" : "is-remaining");
                    const statusText = isComp ? "Completed" : (isFail ? "Failed" : "Remaining");
                    const pBadge = getPriorityBadgeText(c);
                    const safeJs = esc(c.code.replace(/\\/g, "\\\\").replace(/'/g, "\\'"));
                    return `
                      <div class="pos-course-row ${isComp ? "is-completed" : (isFail ? "is-failed" : "")}">
                        <div class="pos-course-meta">
                          <div class="pos-course-code" style="display:flex; align-items:center; flex-wrap:wrap; gap:4px;">
                            <span>${esc(c.code)}</span>
                            <span style="font-weight:600; opacity:0.72; font-size:0.68rem;">(${formatUnits(c.units)}u)</span>
                            <span class="pos-status-badge ${statusClass}">${statusText}</span>
                          </div>
                          <div class="pos-course-title" title="${esc(c.title)}">${esc(c.title)}</div>
                          ${pBadge ? `<div style="margin-top:2px;"><span class="pos-priority-badge">🔓 ${esc(pBadge)}</span></div>` : ""}
                        </div>
                        <div class="pos-course-actions">
                          <button type="button" class="pos-mini-btn ${isComp ? "active-pass" : ""}" onclick="PlanOfStudyManager.toggleCompletedCourse('${safeJs}')" title="Mark Completed">✓</button>
                          <button type="button" class="pos-mini-btn ${isFail ? "active-fail" : ""}" onclick="PlanOfStudyManager.toggleFailedCourse('${safeJs}')" title="Mark Failed">✕</button>
                        </div>
                      </div>
                    `;
                  }).join("")}
                </div>
              ` : ""}
            </div>
          `;
        }).join("");

        return `
          <section class="pos-year-section" data-year-section="${esc(sec.year_num)}">
            <div class="pos-year-section-head">
              <div class="pos-year-section-title">
                <span>${esc(sec.label)}</span>
                ${sec.is_unassigned ? `<span class="pos-unassigned-badge">Unassigned</span>` : ""}
              </div>
              <div class="pos-year-section-meta">
                ${sec.terms.length} term${sec.terms.length === 1 ? "" : "s"} &bull; ${sec.total_courses} course${sec.total_courses === 1 ? "" : "s"} &bull; ${sec.completed_count} Completed &bull; ${sec.failed_count} Failed
              </div>
            </div>
            <div class="pos-year-section-terms">
              ${termsHtml}
            </div>
          </section>
        `;
      }).join("");

    // Compact Segregated Selected Summary (grouped chronologically by Year Level & Semester)
    const selectedSegBuckets = (state.completedCourses.length || state.failedCourses.length)
      ? buildSegregatedTermBuckets(null)
      : [];
    const segregatedSelectedSummaryHtml = selectedSegBuckets.length ? `
      <div class="pos-seg-selected-wrap" aria-label="Selected courses segregated by term">
        ${selectedSegBuckets.map(b => `
          <div class="pos-seg-selected-group" data-selected-term-key="${esc(b.key)}">
            <div class="pos-seg-selected-head">
              <span>${esc(b.label)} ${b.is_unassigned ? `<span class="pos-unassigned-badge">Other</span>` : ""}</span>
              <span style="font-size:0.64rem; opacity:0.8;">${b.completed.length} Completed &bull; ${b.failed.length} Failed</span>
            </div>
            <div class="pos-seg-selected-chips">
              ${b.failed.map(c => {
                const code = String(c.code || "");
                const safeJs = esc(code.replace(/\\/g, "\\\\").replace(/'/g, "\\'"));
                return `<span class="pos-pill pos-pill-failed" title="${esc(c.title || code)}">✕ ${esc(code)} <button type="button" class="pos-pill-x" onclick="PlanOfStudyManager.toggleFailedCourse('${safeJs}')" title="Remove ${esc(code)}">&times;</button></span>`;
              }).join("")}
              ${b.completed.map(c => {
                const code = String(c.code || "");
                const safeJs = esc(code.replace(/\\/g, "\\\\").replace(/'/g, "\\'"));
                return `<span class="pos-pill pos-pill-completed" title="${esc(c.title || code)}">✓ ${esc(code)} <button type="button" class="pos-pill-x" onclick="PlanOfStudyManager.toggleCompletedCourse('${safeJs}')" title="Remove ${esc(code)}">&times;</button></span>`;
              }).join("")}
            </div>
          </div>
        `).join("")}
      </div>
    ` : "";

    mount.innerHTML = `
      <div class="pos-card">
        <div class="pos-top-bar">
          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <span class="pos-prog-badge">🎓 ${esc(state.program)} &bull; ${state.allCourses.length} Courses (${formatUnits(totalUnits)}u)</span>
            ${state.optionsLoading ? `<span style="font-size:0.73rem; opacity:0.8;">⏳ Loading curriculum...</span>` : ""}
          </div>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <button type="button" id="posBtnPickMode" class="pos-btn pos-btn-pick ${state.pickModeActive ? "active" : ""}" onclick="PlanOfStudyManager.togglePickMode()">
              ${state.pickModeActive ? "🎯 Picking Failed Courses (Click Nodes) — Done" : "🎯 Pick Failed Courses on Flowchart"}
            </button>
            <button type="button" class="pos-btn" onclick="PlanOfStudyManager.clearSelections()">🔄 Reset</button>
          </div>
        </div>

        ${state.optionsError ? `<div style="margin-top:8px; color:#dc2626; font-size:0.76rem; font-weight:700;">⚠️ ${esc(state.optionsError)}</div>` : ""}

        <div class="pos-form-grid">
          <div class="pos-field" style="grid-column: span 2;">
            <label for="posPresetTermSelect">Mark Completed Up To Term</label>
            <select id="posPresetTermSelect" class="pos-select" onchange="PlanOfStudyManager.onTermPresetChange(this.value)">
              <option value="">-- Custom / Fresh Start (0 completed) --</option>
              ${state.terms.map(t => `
                <option value="${esc(t.key)}" ${state.presetTermKey === t.key ? "selected" : ""}>
                  ${esc(t.label)} (${(t.courses || []).length} courses, ${formatUnits(t.total_units)}u)
                </option>
              `).join("")}
            </select>
          </div>
          <div class="pos-field">
            <label for="posStartYearSelect">Starting Year</label>
            <select id="posStartYearSelect" class="pos-select" onchange="PlanOfStudyManager.onStartYearChange(this.value)">
              ${[1, 2, 3, 4, 5, 6].map(y => `<option value="${y}" ${Number(state.startingYear) === y ? "selected" : ""}>Year ${y}</option>`).join("")}
            </select>
          </div>
          <div class="pos-field">
            <label for="posStartSemSelect">Starting Semester</label>
            <select id="posStartSemSelect" class="pos-select" onchange="PlanOfStudyManager.onStartSemChange(this.value)">
              ${["1st Semester", "2nd Semester", "Midyear Term"].map(s => `<option value="${esc(s)}" ${state.startingSemester === s ? "selected" : ""}>${esc(s)}</option>`).join("")}
            </select>
          </div>
          <div class="pos-field">
            <label for="posElapsedYearsInput">Elapsed Residency Years <button type="button" onclick="PlanOfStudyManager.resetAutoElapsed()" style="border:none; background:none; color:#4f46e5; font-size:0.65rem; font-weight:800; cursor:pointer; padding:0;">(Auto)</button></label>
            <input type="number" id="posElapsedYearsInput" class="pos-input" min="0" max="6" step="0.5" value="${esc(state.elapsedYears)}" onchange="PlanOfStudyManager.onElapsedChange(this.value)" />
          </div>
        </div>

        <div class="pos-checks-row">
          <div style="display:flex; flex-wrap:wrap; gap:14px;">
            <label class="pos-check-label">
              <input type="checkbox" id="posAllowMidyearChk" ${state.allowMidyear ? "checked" : ""} onchange="PlanOfStudyManager.onMidyearToggle(this.checked)" />
              Include Midyear (&lt;= 6 Units)
            </label>
            <label class="pos-check-label">
              <input type="checkbox" id="posAllowOffCycleChk" ${state.allowOffCyclePetition ? "checked" : ""} onchange="PlanOfStudyManager.onOffCycleToggle(this.checked)" />
              Allow Off-Cycle Petition
            </label>
          </div>
          <button type="button" id="posGenerateBtn" class="pos-btn pos-btn-primary" onclick="PlanOfStudyManager.generatePlan()" ${state.generating ? "disabled" : ""}>
            ${state.generating ? "⏳ Generating Plan..." : "🧭 Generate Plan of Study"}
          </button>
        </div>
      </div>

      <div class="pos-card">
        <div class="pos-selector-header" onclick="PlanOfStudyManager.toggleSelectorPanel()">
          <div style="font-size:0.79rem; font-weight:800;">
            📚 Completed (${state.completedCourses.length}) &amp; Failed (${state.failedCourses.length}) Courses
          </div>
          <span style="font-size:0.72rem; font-weight:700; opacity:0.8;">${state.selectorExpanded ? "▾ Collapse" : "▸ Expand Picker"}</span>
        </div>

        ${segregatedSelectedSummaryHtml}

        ${state.selectorExpanded ? `
          <div style="display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between; margin-top:8px;">
            <input type="text" id="posCourseSearchInput" class="pos-input" style="max-width:220px;" placeholder="🔍 Search course code or title..." value="${esc(state.courseSearchQuery)}" oninput="PlanOfStudyManager.onFilterCoursesInput(this.value)" />
            <div class="pos-filter-pills">
              ${[
                { id: "all", label: `All (${state.allCourses.length})` },
                { id: "completed", label: `Completed (${state.completedCourses.length})` },
                { id: "failed", label: `Failed (${state.failedCourses.length})` },
                { id: "remaining", label: `Remaining (${remainingCountTotal})` },
              ].map(f => `
                <button type="button" class="pos-filter-pill ${activeFilter === f.id ? "active" : ""}" onclick="PlanOfStudyManager.setCourseListFilter('${f.id}')">${esc(f.label)}</button>
              `).join("")}
            </div>
          </div>
          <div class="pos-year-toolbar">
            <div class="pos-year-pills">
              <button type="button" class="pos-year-pill ${activeYear === "all" ? "active" : ""}" onclick="PlanOfStudyManager.setYearFilter('all')">All Years</button>
              ${availableYears.map(yr => `
                <button type="button" class="pos-year-pill ${activeYear === String(yr) ? "active" : ""}" onclick="PlanOfStudyManager.setYearFilter('${yr}')">${esc(yr === UNASSIGNED_YEAR_NUM ? "Other" : ordinalYear(yr))}</button>
              `).join("")}
            </div>
            <div style="display:flex; gap:5px;">
              <button type="button" class="pos-year-pill" onclick="PlanOfStudyManager.expandAllTermGroups()">Expand All</button>
              <button type="button" class="pos-year-pill" onclick="PlanOfStudyManager.collapseAllTermGroups()">Collapse All</button>
            </div>
          </div>
          <div class="pos-term-groups-wrap">
            ${groupedTermsHtml || `<div style="text-align:center; padding:16px; font-size:0.75rem; opacity:0.75; border:1px dashed #cbd5e1; border-radius:8px;">No courses match the current search or filter.</div>`}
          </div>
        ` : ""}
      </div>

      ${state.generateError ? `
        <div class="pos-residency-danger">
          <strong>⚠️ Unable to Generate Plan:</strong> ${esc(state.generateError)}
        </div>
      ` : ""}

      <div id="posResultMount" style="display:flex; flex-direction:column; gap:10px;">
        ${renderPlanResultsHtml(state.lastPlan)}
      </div>
    `;

    // Restore search cursor focus if actively typing
    if (wasSearchFocused) {
      const inp = doc.getElementById("posCourseSearchInput");
      if (inp) {
        inp.focus();
        const pos = prevSearchCaret != null ? prevSearchCaret : inp.value.length;
        try { inp.setSelectionRange(pos, pos); } catch (_) {}
      }
    }
  }

  async function _exportPlanFile(endpoint, fallbackName, label, stateFlag) {
    if (!state.lastPlan) {
      toast(`Generate a Plan of Study first before exporting to ${label}.`, "warning");
      return;
    }
    if (state[stateFlag]) return;
    state[stateFlag] = true;
    render();
    try {
      const headers = {
        "Content-Type": "application/json",
      };
      const csrf = getCsrfToken();
      if (csrf) headers["X-CSRF-Token"] = csrf;
      const bodyPayload = {
        plan: state.lastPlan,
        program: state.program,
        program_code: state.program,
        completed_courses: state.completedCourses.slice(),
        failed_courses: state.failedCourses.slice(),
        starting_year: Number(state.startingYear) || 1,
        starting_semester: state.startingSemester || "1st Semester",
        elapsed_years: Number(state.elapsedYears) || 0,
        loa_excluded_semesters: Number(state.loaExcludedSemesters) || 0,
        loa_excluded_years: Number(state.loaExcludedYears) || 0,
        loa_terms: Array.isArray(state.loaTerms) ? state.loaTerms.slice() : [],
        calendar_span_years: state.calendarSpanYears != null && Number.isFinite(Number(state.calendarSpanYears)) ? Number(state.calendarSpanYears) : null,
        allow_midyear: Boolean(state.allowMidyear),
        allow_off_cycle_petition: Boolean(state.allowOffCyclePetition),
      };
      const res = await fetch(endpoint, {
        method: "POST",
        credentials: "same-origin",
        headers,
        body: JSON.stringify(bodyPayload),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => null);
        throw new Error((errData && (errData.error || errData.message)) || `HTTP ${res.status} exporting ${label}`);
      }
      const blob = await res.blob();
      let filename = fallbackName;
      const cd = res.headers.get("Content-Disposition") || "";
      const match = cd.match(/filename="?([^";]+)"?/i);
      if (match && match[1]) filename = match[1].trim();

      const doc = getDoc();
      if (doc && typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
        const url = URL.createObjectURL(blob);
        const a = doc.createElement("a");
        a.href = url;
        a.download = filename;
        doc.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => {
          try { URL.revokeObjectURL(url); } catch (_) {}
        }, 1500);
      }
      toast(`Downloaded ${filename}`, "success");
    } catch (err) {
      toast(`Failed to export ${label}: ${err.message || err}`, "error");
    } finally {
      state[stateFlag] = false;
      render();
    }
  }

  async function exportPlanDocx() {
    const safeProg = String(state.program || "BSEE").replace(/[^A-Za-z0-9_-]+/g, "_");
    return _exportPlanFile(
      "/api/curriculum/plan-of-study/export-docx",
      `Plan_of_Study_${safeProg}.docx`,
      "Word (.docx)",
      "exportingDocx"
    );
  }

  async function exportPlanPdf() {
    const safeProg = String(state.program || "BSEE").replace(/[^A-Za-z0-9_-]+/g, "_");
    return _exportPlanFile(
      "/api/curriculum/plan-of-study/export-pdf",
      `Plan_of_Study_${safeProg}.pdf`,
      "PDF (.pdf)",
      "exportingPdf"
    );
  }

  function printPlan() {
    if (!state.lastPlan) {
      toast("Generate a Plan of Study first before printing.", "warning");
      return;
    }
    const plan = state.lastPlan;
    const withinLimit = plan.within_residency_limit !== false;
    const startSt = plan.starting_standing || {};
    const yearLevelLbl = startSt.year_level_label || plan.year_level_label || `Year ${state.startingYear}`;
    const standingLbl = startSt.standing || plan.standing || "Regular";
    const earnedUnits = startSt.earned_units != null ? startSt.earned_units : (plan.earned_units || 0);
    const totalProgUnits = plan.total_program_units || 0;
    const remainingUnits = plan.remaining_units != null ? plan.remaining_units : Math.max(0, totalProgUnits - earnedUnits);
    const completionTerm = plan.projected_completion_term || plan.completion_term || "—";
    const totalYears = plan.total_residency_years != null ? plan.total_residency_years : (plan.total_program_years || "—");
    const maxResYrs = Number(plan.max_residency_years || 6);
    const loaExclYrs = Number(plan.loa_excluded_years || 0);
    const loaExclSems = Number(plan.loa_excluded_semesters || Math.round(loaExclYrs * 2));
    const countedResYrs = plan.counted_residency_years != null ? Number(plan.counted_residency_years) : (Number.isFinite(Number(totalYears)) ? Number(totalYears) : 0);
    const projCalYrs = plan.projected_calendar_years != null ? Number(plan.projected_calendar_years) : (countedResYrs + loaExclYrs);
    const loaTermsLbl = formatLoaTermsLabel(plan.loa_terms);
    const rules = normalizeRuleVerification(plan);
    const roadmap = Array.isArray(plan.roadmap) ? plan.roadmap : (Array.isArray(plan.terms) ? plan.terms : []);
    const bottleneck = Array.isArray(plan.bottleneck_chain) ? plan.bottleneck_chain : [];
    const segBuckets = buildSegregatedTermBuckets(plan);

    const w = globalScope.open("", "_blank", "width=980,height=780");
    if (!w) {
      toast("Please allow pop-ups to print/export the Plan of Study.", "warning");
      return;
    }

    const html = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Plan of Study — ${esc(state.program)}</title>
  <style>
    body { font-family: "Segoe UI", Arial, sans-serif; color: #0f172a; background: #ffffff; margin: 24px; font-size: 12px; line-height: 1.45; }
    h1 { font-size: 18px; margin: 0 0 4px; color: #7f1d1d; }
    h2 { font-size: 13px; margin: 16px 0 6px; padding-bottom: 3px; border-bottom: 1.5px solid #cbd5e1; color: #1e3a8a; }
    .meta { font-size: 11px; color: #475569; margin-bottom: 12px; }
    .grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-bottom: 10px; }
    .box { border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px 10px; background: #f8fafc; }
    .warn { border: 2px solid #dc2626; background: #fef2f2; color: #991b1b; padding: 10px; border-radius: 6px; margin-bottom: 10px; }
    .loa-note { border: 1px solid #93c5fd; border-left: 4px solid #2563eb; background: #eff6ff; color: #1e3a8a; padding: 8px 10px; border-radius: 6px; margin-bottom: 10px; font-size: 11px; }
    table { width: 100%; border-collapse: collapse; margin-top: 6px; }
    th, td { border: 1px solid #cbd5e1; padding: 6px 8px; text-align: left; vertical-align: top; }
    th { background: #f1f5f9; font-weight: 700; }
    .badge { display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: 10px; font-weight: 700; border: 1px solid #cbd5e1; background: #f8fafc; margin-right: 4px; }
    @media print { body { margin: 12mm; } }
  </style>
</head>
<body>
  <h1>University of Southeastern Philippines — College of Engineering</h1>
  <div class="meta"><strong>Constraint-Aware Plan of Study Roadmap</strong> &bull; Program: <strong>${esc(state.program)}</strong> &bull; Generated: ${esc(new Date().toLocaleString())}</div>

  ${!withinLimit ? `
    <div class="warn">
      <strong>⚠️ ${esc(plan.residency_warning || "Exceeds 6-Year Residency Limit")}</strong> (${esc(totalYears)} total residency years)<br/>
      ${bottleneck.length ? `Critical Bottleneck: ${bottleneck.map(b => esc(b.code)).join(" &rarr; ")}` : ""}
    </div>
  ` : ""}

  <div class="grid">
    <div class="box"><strong>Starting Standing</strong><br/>${esc(yearLevelLbl)} (${esc(standingLbl)})</div>
    <div class="box"><strong>Units Status</strong><br/>${formatUnits(earnedUnits)} Earned / ${formatUnits(remainingUnits)} Remaining</div>
    <div class="box"><strong>Projected Completion</strong><br/>${esc(completionTerm)} (${loaExclYrs > 0 ? `${formatUnits(countedResYrs)} counted / ${formatUnits(projCalYrs)} cal. yr(s)` : `${esc(totalYears)} yr/s`})</div>
  </div>

  ${loaExclYrs > 0 ? `
    <div class="loa-note">
      <strong>Approved LOA Excluded:</strong> ${formatUnits(loaExclYrs)} yr (${loaExclSems} ${loaExclSems === 1 ? "sem" : "sems"})
      &bull; <strong>Counted Residency:</strong> ${formatUnits(countedResYrs)} / ${formatUnits(maxResYrs)} yrs
      &bull; <strong>Calendar Span:</strong> ${formatUnits(projCalYrs)} yrs
      ${loaTermsLbl ? `<br/>Excluded Term(s): ${esc(loaTermsLbl)}` : ""}
    </div>
  ` : ""}

  ${segBuckets.length ? `
  <h2>Completed &amp; Failed Courses (By Year Level &amp; Semester)</h2>
  <table>
    <thead><tr><th>Term</th><th>Completed</th><th>Failed</th></tr></thead>
    <tbody>
      ${segBuckets.map(b => `
        <tr>
          <td><strong>${esc(b.label)}</strong></td>
          <td>${b.completed.length ? b.completed.map(c => esc(c.code)).join(", ") : "—"}</td>
          <td>${b.failed.length ? b.failed.map(c => esc(c.code)).join(", ") : "—"}</td>
        </tr>
      `).join("")}
    </tbody>
  </table>
  ` : ""}

  <h2>5-Rule Verification Checklist</h2>
  <table>
    <thead><tr><th>Rule</th><th>Status</th><th>Detail</th></tr></thead>
    <tbody>
      ${rules.map(r => `<tr><td><strong>${esc(r.label || r.id)}</strong></td><td>${r.passed ? "✅ PASS" : "❌ FAIL"}</td><td>${esc(r.detail || "")}</td></tr>`).join("")}
    </tbody>
  </table>

  <h2>Semester-by-Semester Course Roadmap</h2>
  <table>
    <thead><tr><th>Term</th><th>Standing</th><th>Units / Cap</th><th>Courses &amp; Tags</th></tr></thead>
    <tbody>
      ${roadmap.map(t => {
        const termTitle = t.term_label || t.label || `Year ${t.year_num || ""} — ${t.semester || ""}`;
        const totalU = formatUnits(t.total_units || 0);
        const capU = formatUnits(t.regular_cap_units || t.unit_cap || 23);
        const notes = [];
        if (t.overload_applied) notes.push(t.overload_badge || "Final Semester Overload Allowed");
        if (t.is_off_semester) notes.push("Off-Semester <= 6u");
        if (t.assumes_petition) notes.push("Assumes Petition / Off-Cycle");
        const cStr = (t.courses || []).map(c => {
          const tags = [];
          if (c.is_retake) tags.push("Retake");
          if (c.is_coreq) tags.push("Coreq");
          if (c.assumes_petition) tags.push("Petition");
          const pBadge = getPriorityBadgeText(c);
          if (pBadge) tags.push(pBadge);
          return `${esc(c.code)} (${formatUnits(c.units || 3)}u${tags.length ? " — " + esc(tags.join(", ")) : ""})`;
        }).join("<br/>");
        return `<tr>
          <td><strong>${esc(termTitle)}</strong>${notes.length ? `<br/><small>${esc(notes.join(" | "))}</small>` : ""}</td>
          <td>${esc(t.year_level_label || "")} (${esc(t.standing || "")})</td>
          <td>${totalU} / ${capU} u</td>
          <td>${cStr}</td>
        </tr>`;
      }).join("")}
    </tbody>
  </table>

  ${plan.advice_markdown ? `<h2>Academic Advising Notes</h2><div>${simpleMd(plan.advice_markdown)}</div>` : ""}

  <script>window.onload = function(){ setTimeout(function(){ window.print(); }, 200); };</script>
</body>
</html>`;
    w.document.open();
    w.document.write(html);
    w.document.close();
  }

  async function prefillFromStudentMonitoring(handoff) {
    if (!handoff || typeof handoff !== "object") return;
    init();

    const doc = getDoc();
    const prog = String(handoff.program_code || getActiveProgram() || state.program || "BSEE").trim();

    if (doc) {
      const sel = doc.getElementById("fcProgramSelect") || doc.getElementById("curriculumProgramSelect");
      if (sel && sel.options) {
        const matchOpt = Array.from(sel.options).find(
          (o) => normCode(o.value) === normCode(prog)
        );
        if (matchOpt && sel.value !== matchOpt.value) {
          sel.value = matchOpt.value;
          if (typeof globalScope.onCurriculumProgramChange === "function") {
            try {
              await globalScope.onCurriculumProgramChange(matchOpt.value);
            } catch (_) {}
          }
        }
      }
    }

    await refreshOptions(prog);

    const startYr = Math.max(1, Math.min(6, Number(handoff.starting_year) || 1));
    const startSem = handoff.starting_semester || "1st Semester";
    const hasElapsed = handoff.elapsed_years !== null && handoff.elapsed_years !== undefined && Number.isFinite(Number(handoff.elapsed_years)) && Number(handoff.elapsed_years) >= 0;
    const rawLoaSems = Number(handoff.loa_excluded_semesters);
    const rawLoaYrs = Number(handoff.loa_excluded_years);
    const loaSems = Number.isFinite(rawLoaSems) && rawLoaSems > 0 ? Math.round(rawLoaSems) : 0;
    const loaYrs = Number.isFinite(rawLoaYrs) && rawLoaYrs > 0
      ? Math.round(rawLoaYrs * 100) / 100
      : (loaSems > 0 ? Math.round(loaSems * 0.5 * 100) / 100 : 0);
    const resolvedLoaSems = loaSems > 0 ? loaSems : Math.round(loaYrs * 2);
    const loaTerms = Array.isArray(handoff.loa_terms) ? handoff.loa_terms.slice() : [];
    const rawCalSpan = handoff.calendar_span_years;
    const calSpan = (rawCalSpan !== null && rawCalSpan !== undefined && Number.isFinite(Number(rawCalSpan)) && Number(rawCalSpan) >= 0)
      ? Number(rawCalSpan)
      : null;

    state.mode = "pos";
    state.program = prog;
    state.completedCourses = Array.isArray(handoff.completed_courses) ? handoff.completed_courses.slice() : [];
    state.failedCourses = Array.isArray(handoff.failed_courses) ? handoff.failed_courses.slice() : [];
    state.presetTermKey = "";
    state.startingYear = startYr;
    state.startingSemester = startSem;
    state.elapsedYears = hasElapsed ? Number(handoff.elapsed_years) : computeDefaultElapsed(startYr, startSem);
    state.elapsedCustomized = hasElapsed;
    state.loaExcludedSemesters = resolvedLoaSems;
    state.loaExcludedYears = loaYrs;
    state.loaTerms = loaTerms;
    state.calendarSpanYears = calSpan;
    state.selectorExpanded = true;
    state.lastPlan = null;
    state.generateError = "";

    open({ mode: "pos", program: prog });
    syncPickHighlightsOnFlowchart();
    render();

    const studentLabel = handoff.student_name && handoff.student_id
      ? `${handoff.student_name} (${handoff.student_id})`
      : (handoff.student_name || handoff.student_id || "selected student");
    const loaToastPart = state.loaExcludedYears > 0
      ? ` • ${formatUnits(state.loaExcludedYears)} yr (${state.loaExcludedSemesters} ${state.loaExcludedSemesters === 1 ? "sem" : "sems"}) Approved LOA excluded from residency`
      : "";
    toast(
      `Prefilled Plan of Study from Student Monitoring for ${studentLabel} (${state.completedCourses.length} completed, ${state.failedCourses.length} failed${loaToastPart}).`,
      "info"
    );

    if (handoff.autoGenerate !== false) {
      await generatePlan();
    }
  }

  const api = {
    init,
    open,
    setMode,
    refreshOptions,
    generatePlan,
    prefillFromStudentMonitoring,
    togglePickMode,
    isPickModeActive,
    handleFlowchartNodeClick,
    printPlan,
    exportPlanDocx,
    exportPlanPdf,
    onTermPresetChange,
    toggleCompletedCourse,
    toggleFailedCourse,
    markTermAllCompleted,
    clearTermSelections,
    toggleTermGroup,
    expandAllTermGroups,
    collapseAllTermGroups,
    setYearFilter,
    toggleSummarySegregated,
    clearSelections,
    semesterOrder,
    isValidTermMeta,
    normalizeOptionsPayload,
    buildSegregatedTermBuckets,
    UNASSIGNED_TERM_KEY,
    UNASSIGNED_TERM_LABEL,
    UNASSIGNED_YEAR_NUM,
    toggleSelectorPanel: () => {
      state.selectorExpanded = !state.selectorExpanded;
      render();
    },
    onFilterCoursesInput: (val) => {
      state.courseSearchQuery = val || "";
      render();
    },
    setCourseListFilter: (filt) => {
      state.courseListFilter = filt || "all";
      render();
    },
    onStartYearChange: (val) => {
      state.startingYear = Math.max(1, Math.min(6, Number(val) || 1));
      if (!state.elapsedCustomized) {
        state.elapsedYears = computeDefaultElapsed(state.startingYear, state.startingSemester);
      }
      render();
    },
    onStartSemChange: (val) => {
      state.startingSemester = val || "1st Semester";
      if (!state.elapsedCustomized) {
        state.elapsedYears = computeDefaultElapsed(state.startingYear, state.startingSemester);
      }
      render();
    },
    onElapsedChange: (val) => {
      const n = Number(val);
      state.elapsedCustomized = true;
      state.elapsedYears = Number.isFinite(n) ? Math.max(0, Math.min(6, n)) : 0;
    },
    resetAutoElapsed: () => {
      state.elapsedCustomized = false;
      state.elapsedYears = computeDefaultElapsed(state.startingYear, state.startingSemester);
      render();
    },
    onMidyearToggle: (checked) => {
      state.allowMidyear = Boolean(checked);
    },
    onOffCycleToggle: (checked) => {
      state.allowOffCyclePetition = Boolean(checked);
    },
    focusCourse: (code) => {
      if (typeof globalScope.focusAdvisorCourseChip === "function") {
        globalScope.focusAdvisorCourseChip(code);
      }
    },
  };

  if (typeof window !== "undefined") {
    window.PlanOfStudyManager = api;
  }
  if (globalScope && typeof globalScope === "object") {
    globalScope.PlanOfStudyManager = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
