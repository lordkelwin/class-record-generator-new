/**
 * USeP College of Engineering — Grade Outcomes KPI & Transmuted Distribution Charts
 * Self-contained HTML KPI cards + interactive SVG bar chart (no external CDN).
 * Adapts automatically to Light Mode and Night Mode ([data-theme="dark"]).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.GradeOutcomesUI = api;
  }
  if (root && typeof root === "object") {
    root.GradeOutcomesUI = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const BRACKETS = [
    "1.00", "1.25", "1.50", "1.75", "2.00",
    "2.25", "2.50", "2.75", "3.00", "5.00",
    "INC", "DRP"
  ];

  const PASSED_BRACKETS = new Set([
    "1.00", "1.25", "1.50", "1.75", "2.00",
    "2.25", "2.50", "2.75", "3.00"
  ]);

  const dashboardState = {
    program: "",
    courseId: "",
    highlightedCourseId: "",
    highlightedCourseLabel: "",
    highlightedCourseMeta: null,
    scopeMode: "",
    _lastGlobalCourseId: "",
    inFlightKey: null,
    lastData: null
  };

  const renderedTargets = [];
  const boundScopeMounts = typeof WeakSet === "function" ? new WeakSet() : null;
  let themeObserverAttached = false;
  let stylesInjected = false;
  let uidCounter = 0;

  function getDoc() {
    if (typeof document !== "undefined" && document) return document;
    if (root && root.document) return root.document;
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

  function roundAfgHalfUp(afg) {
    const num = Number(afg);
    if (!Number.isFinite(num)) return 0;
    return Math.round(Math.round(num * 1e6) / 1e6);
  }

  function lookupUsepGrade(afg) {
    const rounded = roundAfgHalfUp(afg);
    if (rounded < 50) return "UW";
    if (rounded < 75) return 5.00;
    if (rounded < 77) return 3.00;
    if (rounded < 80) return 2.75;
    if (rounded < 83) return 2.50;
    if (rounded < 86) return 2.25;
    if (rounded < 89) return 2.00;
    if (rounded < 92) return 1.75;
    if (rounded < 95) return 1.50;
    if (rounded < 98) return 1.25;
    return 1.00;
  }

  function _matchSpecialToken(raw) {
    if (raw === null || raw === undefined) return "";
    const s = String(raw).trim().toUpperCase();
    if (!s) return "";
    if (s === "AUTO") return "AUTO";
    if (s === "INC" || s === "INCOMPLETE") return "INC";
    if (s === "DRP" || s === "DROPPED" || s === "DROP") return "DRP";
    return "";
  }

  function normalizeSpecialStatus(st) {
    if (!st || typeof st !== "object") return "";
    const fields = [st.grade_status, st.status, st.remarks, st.remark, st.transmuted_grade];
    for (let i = 0; i < fields.length; i++) {
      const matched = _matchSpecialToken(fields[i]);
      if (matched === "AUTO") return "";
      if (matched === "INC" || matched === "DRP") return matched;
    }
    return "";
  }

  function bracketGroup(bracket) {
    if (bracket === "INC") return "incomplete";
    if (bracket === "DRP") return "dropped";
    if (bracket === "5.00") return "failed";
    return "passed";
  }

  function _normalizeNumericBracket(gradeVal) {
    if (gradeVal === null || gradeVal === undefined || gradeVal === "") return "5.00";
    if (typeof gradeVal === "string") {
      const upper = gradeVal.trim().toUpperCase();
      if (upper === "INC" || upper === "INCOMPLETE") return "INC";
      if (upper === "DRP" || upper === "DROPPED" || upper === "DROP") return "DRP";
      if (upper === "UW") return "5.00";
    }
    const n = Number(gradeVal);
    if (!Number.isFinite(n)) return "5.00";
    if (n > 3.00) return "5.00";
    const fmt = n.toFixed(2);
    if (PASSED_BRACKETS.has(fmt)) return fmt;
    // Snap to nearest USeP passing bracket if a non-standard decimal was stored
    const passingNums = [1.00, 1.25, 1.50, 1.75, 2.00, 2.25, 2.50, 2.75, 3.00];
    let best = "3.00";
    let bestDiff = Infinity;
    for (let i = 0; i < passingNums.length; i++) {
      const diff = Math.abs(n - passingNums[i]);
      if (diff < bestDiff) {
        bestDiff = diff;
        best = passingNums[i].toFixed(2);
      }
    }
    return best;
  }

  function _roundPct(count, total) {
    if (!total || total <= 0) return 0;
    return Math.round((count / total) * 1000) / 10;
  }

  function computeFromClassRecord(blueprint, studentResults) {
    const bp = blueprint && typeof blueprint === "object" ? blueprint : {};
    const meta = (bp.metadata && typeof bp.metadata === "object") ? bp.metadata : {};
    const courseId = String(bp.course_id || bp.id || meta.course_id || _getGlobalCourseId() || "").trim();
    const courseCode = String(meta.course_code || "").trim();
    const courseTitle = String(meta.course_title || "").trim();
    const section = String(meta.section || "").trim();

    const students = Array.isArray(bp.students) ? bp.students : [];
    const results = Array.isArray(studentResults) ? studentResults : [];
    const total = students.length || results.length;

    const counts = {};
    const studentsByBracket = {};
    BRACKETS.forEach(function (b) {
      counts[b] = 0;
      studentsByBracket[b] = [];
    });

    let passedCount = 0;
    let failedCount = 0;
    let droppedCount = 0;
    let incompleteCount = 0;

    for (let i = 0; i < total; i++) {
      const st = students[i] || {};
      const sr = results[i] || null;

      const studentId = String(st.student_id || (sr && sr.student_id) || "").trim();
      const fallbackName = [st.last_name, st.first_name].filter(Boolean).join(", ");
      const studentName = String(st.name || st.full_name || fallbackName || (sr && (sr.name || sr.full_name)) || "").trim();

      let afgVal = null;
      if (sr && sr.afg !== undefined && sr.afg !== null && Number.isFinite(Number(sr.afg))) {
        afgVal = Math.round(Number(sr.afg) * 100) / 100;
      } else if (st.afg !== undefined && st.afg !== null && st.afg !== "" && Number.isFinite(Number(st.afg))) {
        afgVal = Math.round(Number(st.afg) * 100) / 100;
      }

      let afgRoundedVal = null;
      if (sr && sr.afg_rounded !== undefined && sr.afg_rounded !== null && Number.isFinite(Number(sr.afg_rounded))) {
        afgRoundedVal = Math.round(Number(sr.afg_rounded));
      } else if (sr && sr.afgRounded !== undefined && sr.afgRounded !== null && Number.isFinite(Number(sr.afgRounded))) {
        afgRoundedVal = Math.round(Number(sr.afgRounded));
      } else if (st.afg_rounded !== undefined && st.afg_rounded !== null && st.afg_rounded !== "" && Number.isFinite(Number(st.afg_rounded))) {
        afgRoundedVal = Math.round(Number(st.afg_rounded));
      } else if (afgVal !== null) {
        afgRoundedVal = roundAfgHalfUp(afgVal);
      }

      let special = normalizeSpecialStatus(st);
      if (!special && sr) {
        special = normalizeSpecialStatus(sr);
      }

      let bracket = "5.00";
      if (special === "INC") {
        bracket = "INC";
      } else if (special === "DRP") {
        bracket = "DRP";
      } else {
        let transmuted = null;
        if (sr && sr.afg !== undefined && sr.afg !== null && Number.isFinite(Number(sr.afg))) {
          transmuted = lookupUsepGrade(roundAfgHalfUp(sr.afg));
        } else if (sr && sr.afg_rounded !== undefined && sr.afg_rounded !== null && Number.isFinite(Number(sr.afg_rounded))) {
          transmuted = lookupUsepGrade(sr.afg_rounded);
        } else if (sr && sr.afgRounded !== undefined && sr.afgRounded !== null && Number.isFinite(Number(sr.afgRounded))) {
          transmuted = lookupUsepGrade(sr.afgRounded);
        } else if (sr && sr.finGrade !== undefined && sr.finGrade !== null && sr.finGrade !== "") {
          transmuted = sr.finGrade;
        } else if (sr && sr.transmuted_grade !== undefined && sr.transmuted_grade !== null && sr.transmuted_grade !== "") {
          transmuted = sr.transmuted_grade;
        } else if (st.afg !== undefined && st.afg !== null && st.afg !== "" && Number.isFinite(Number(st.afg))) {
          transmuted = lookupUsepGrade(roundAfgHalfUp(st.afg));
        } else if (st.afg_rounded !== undefined && st.afg_rounded !== null && st.afg_rounded !== "" && Number.isFinite(Number(st.afg_rounded))) {
          transmuted = lookupUsepGrade(st.afg_rounded);
        } else if (st.transmuted_grade !== undefined && st.transmuted_grade !== null && st.transmuted_grade !== "") {
          transmuted = st.transmuted_grade;
        } else {
          transmuted = 5.00;
        }
        bracket = _normalizeNumericBracket(transmuted);
      }

      const group = bracketGroup(bracket);
      if (group === "incomplete") {
        incompleteCount++;
      } else if (group === "dropped") {
        droppedCount++;
      } else if (group === "passed") {
        passedCount++;
      } else {
        failedCount++;
      }
      counts[bracket] = (counts[bracket] || 0) + 1;

      const remark = group === "passed"
        ? "Passed"
        : (group === "failed" ? "Failed" : (group === "incomplete" ? "Incomplete" : "Dropped"));

      studentsByBracket[bracket].push({
        student_id: studentId,
        name: studentName,
        course_id: courseId,
        course_code: courseCode,
        course_title: courseTitle,
        section: section,
        afg: afgVal,
        afg_rounded: afgRoundedVal,
        transmuted_grade: bracket,
        remark: remark,
        outcome_category: group
      });
    }

    BRACKETS.forEach(function (b) {
      studentsByBracket[b].sort(function (a, c) {
        const na = String(a.name || "").toLowerCase();
        const nc = String(c.name || "").toLowerCase();
        if (na < nc) return -1;
        if (na > nc) return 1;
        const ia = String(a.student_id || "");
        const ic = String(c.student_id || "");
        if (ia < ic) return -1;
        if (ia > ic) return 1;
        return 0;
      });
    });

    const distribution = BRACKETS.map(function (b) {
      return {
        bracket: b,
        count: counts[b],
        pct: _roundPct(counts[b], total),
        group: bracketGroup(b)
      };
    });

    return {
      total_students: total,
      passed: { count: passedCount, pct: _roundPct(passedCount, total) },
      failed: { count: failedCount, pct: _roundPct(failedCount, total) },
      dropped: { count: droppedCount, pct: _roundPct(droppedCount, total) },
      incomplete: { count: incompleteCount, pct: _roundPct(incompleteCount, total) },
      distribution: distribution,
      students_by_bracket: studentsByBracket
    };
  }

  function isDarkTheme(opts) {
    if (opts && typeof opts.theme === "string") {
      return opts.theme.trim().toLowerCase() === "dark";
    }
    const doc = getDoc();
    if (!doc || !doc.documentElement) return false;
    const html = doc.documentElement;
    const attr = (typeof html.getAttribute === "function" ? html.getAttribute("data-theme") : "") ||
      (html.dataset && html.dataset.theme) || "";
    return String(attr).trim().toLowerCase() === "dark";
  }

  function getThemePalette(dark) {
    if (dark) {
      return {
        mode: "dark",
        text: "#f8fafc",
        textSecondary: "#cbd5e1",
        muted: "#94a3b8",
        surface: "#1e293b",
        surfaceSubtle: "#162032",
        border: "#334155",
        gridline: "rgba(148, 163, 184, 0.16)",
        axisLine: "#475569",
        zeroBar: "rgba(148, 163, 184, 0.14)",
        hoverBg: "rgba(148, 163, 184, 0.10)",
        countLabel: "#e2e8f0",
        countZero: "#64748b",
        groups: {
          passed: { top: "#34d399", bottom: "#0d9488", stroke: "#6ee7b7", text: "#6ee7b7" },
          failed: { top: "#fb7185", bottom: "#e11d48", stroke: "#fda4af", text: "#fda4af" },
          incomplete: { top: "#fbbf24", bottom: "#d97706", stroke: "#fde68a", text: "#fde68a" },
          dropped: { top: "#94a3b8", bottom: "#475569", stroke: "#cbd5e1", text: "#cbd5e1" }
        }
      };
    }
    return {
      mode: "light",
      text: "#0f172a",
      textSecondary: "#334155",
      muted: "#64748b",
      surface: "#ffffff",
      surfaceSubtle: "#f8fafc",
      border: "#e2e8f0",
      gridline: "#e2e8f0",
      axisLine: "#cbd5e1",
      zeroBar: "#e2e8f0",
      hoverBg: "rgba(15, 23, 42, 0.04)",
      countLabel: "#0f172a",
      countZero: "#94a3b8",
      groups: {
        passed: { top: "#10b981", bottom: "#0f766e", stroke: "#059669", text: "#047857" },
        failed: { top: "#f43f5e", bottom: "#be123c", stroke: "#dc2626", text: "#b91c1c" },
        incomplete: { top: "#f59e0b", bottom: "#b45309", stroke: "#d97706", text: "#b45309" },
        dropped: { top: "#64748b", bottom: "#334155", stroke: "#475569", text: "#334155" }
      }
    };
  }

  function injectStylesOnce() {
    if (stylesInjected) return;
    const doc = getDoc();
    if (!doc || !doc.head || typeof doc.createElement !== "function") return;
    if (doc.getElementById && doc.getElementById("usepGradeOutcomesStyles")) {
      stylesInjected = true;
      return;
    }
    const style = doc.createElement("style");
    style.id = "usepGradeOutcomesStyles";
    style.textContent = [
      ".go-wrap { display: flex; flex-direction: column; gap: 14px; color: var(--usep-text, #0f172a); }",
      ".go-head { display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 10px; }",
      ".go-title { margin: 0; font-size: 1.02rem; font-weight: 800; color: var(--usep-text, #0f172a); display: flex; align-items: center; gap: 8px; }",
      ".go-subtitle { font-size: 0.78rem; color: var(--usep-muted, #64748b); margin-top: 2px; }",
      ".go-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }",
      ".go-kpi { background: var(--usep-surface-subtle, #f8fafc); border: 1px solid var(--usep-border-subtle, #e2e8f0); border-left-width: 4px; border-radius: var(--usep-radius-md, 10px); padding: 11px 13px; display: flex; flex-direction: column; gap: 3px; transition: transform 150ms ease, box-shadow 150ms ease; }",
      ".go-kpi:hover { transform: translateY(-1px); box-shadow: var(--usep-shadow-sm, 0 1px 3px rgba(15,23,42,0.08)); }",
      ".go-kpi--total { border-left-color: var(--usep-primary, #1d4ed8); }",
      ".go-kpi--passed { border-left-color: var(--usep-success, #059669); }",
      ".go-kpi--failed { border-left-color: var(--usep-danger, #dc2626); }",
      ".go-kpi--dropped { border-left-color: var(--usep-slate-500, #64748b); }",
      ".go-kpi--incomplete { border-left-color: var(--usep-warning, #d97706); }",
      ".go-kpi-label { font-size: 0.71rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.04em; color: var(--usep-muted, #64748b); }",
      ".go-kpi-row { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }",
      ".go-kpi-val { font-size: 1.45rem; font-weight: 800; color: var(--usep-text, #0f172a); font-variant-numeric: tabular-nums; line-height: 1.15; }",
      ".go-kpi-pct { font-size: 0.78rem; font-weight: 700; padding: 2px 7px; border-radius: 999px; font-variant-numeric: tabular-nums; }",
      ".go-kpi--passed .go-kpi-pct { background: var(--usep-success-bg, #dcfce7); color: var(--usep-success-dark, #166534); }",
      ".go-kpi--failed .go-kpi-pct { background: var(--usep-danger-bg, #fee2e2); color: var(--usep-danger-dark, #991b1b); }",
      ".go-kpi--dropped .go-kpi-pct { background: var(--usep-slate-200, #e2e8f0); color: var(--usep-text-secondary, #334155); }",
      ".go-kpi--incomplete .go-kpi-pct { background: var(--usep-warning-bg, #fef3c7); color: var(--usep-warning-dark, #92400e); }",
      ".go-kpi-sub { font-size: 0.72rem; color: var(--usep-muted, #64748b); }",
      ".go-chart-box { position: relative; background: var(--usep-surface-subtle, #f8fafc); border: 1px solid var(--usep-border-subtle, #e2e8f0); border-radius: var(--usep-radius-md, 10px); padding: 12px 14px 10px; }",
      ".go-chart-top { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 6px; }",
      ".go-chart-title-group { display: flex; align-items: baseline; flex-wrap: wrap; gap: 8px; }",
      ".go-chart-title { font-size: 0.82rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.03em; color: var(--usep-text-secondary, #334155); }",
      ".go-chart-caption { font-size: 0.74rem; font-weight: 600; color: var(--usep-muted, #64748b); }",
      "html[data-theme=\"dark\"] .go-chart-caption { color: #94a3b8; }",
      ".go-legend { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; font-size: 0.73rem; font-weight: 700; color: var(--usep-text-secondary, #334155); }",
      ".go-legend-item { display: inline-flex; align-items: center; gap: 5px; }",
      ".go-legend-dot { width: 10px; height: 10px; border-radius: 3px; display: inline-block; }",
      ".go-svg-wrap { position: relative; width: 100%; overflow-x: auto; }",
      ".go-svg { display: block; width: 100%; min-width: 560px; height: auto; user-select: none; }",
      ".go-bar-col { transition: transform 140ms ease, filter 140ms ease; }",
      ".go-bar-rect { transition: transform 140ms ease, filter 140ms ease; }",
      ".go-bar-hit { cursor: pointer; transition: fill 120ms ease, stroke 120ms ease; outline: none; }",
      ".go-bar-hit:hover, .go-bar-hit:focus { stroke: var(--usep-primary, #1d4ed8); stroke-width: 1.5; }",
      ".go-bar-hit:focus-visible { outline: 2px solid var(--usep-primary, #1d4ed8); outline-offset: 2px; }",
      ".go-bar-col:hover .go-bar-rect, .go-bar-hit:focus ~ .go-bar-rect { filter: brightness(1.08) drop-shadow(0 3px 6px rgba(15, 23, 42, 0.22)); transform: translateY(-2px); }",
      "html[data-theme=\"dark\"] .go-bar-hit:hover, html[data-theme=\"dark\"] .go-bar-hit:focus { stroke: #60a5fa; }",
      "html[data-theme=\"dark\"] .go-bar-hit:focus-visible { outline-color: #60a5fa; }",
      "html[data-theme=\"dark\"] .go-bar-col:hover .go-bar-rect, html[data-theme=\"dark\"] .go-bar-hit:focus ~ .go-bar-rect { filter: brightness(1.12) drop-shadow(0 3px 8px rgba(56, 189, 248, 0.28)); }",
      ".go-svg-tooltip { position: absolute; pointer-events: none; z-index: 25; background: var(--usep-slate-900, #0f172a); color: #f8fafc; border: 1px solid var(--usep-border-strong, #475569); border-radius: 7px; padding: 6px 10px; font-size: 0.76rem; font-weight: 700; white-space: nowrap; box-shadow: 0 8px 20px rgba(2, 6, 23, 0.28); opacity: 0; transform: translate(-50%, -100%); transition: opacity 100ms ease; }",
      "html[data-theme=\"dark\"] .go-svg-tooltip { background: #020617; color: #f8fafc; border-color: #475569; }",
      ".go-empty-note { text-align: center; padding: 14px; font-size: 0.82rem; color: var(--usep-muted, #64748b); }",
      ".badge-inc { background: var(--usep-warning-bg, #fef3c7); color: var(--usep-warning-dark, #92400e); border: 1px solid var(--usep-warning-border, #fde68a); }",
      ".badge-drp { background: var(--usep-slate-200, #e2e8f0); color: var(--usep-text-secondary, #334155); border: 1px solid var(--usep-border, #cbd5e1); }",
      ".go-scope-bar { display: flex; align-items: stretch; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding: 11px 14px; border-radius: var(--usep-radius-md, 10px); border: 1px solid var(--usep-border-subtle, #e2e8f0); border-left-width: 4px; }",
      ".go-scope-bar--single { background: linear-gradient(135deg, var(--usep-primary-50, #eff6ff) 0%, var(--usep-surface-subtle, #f8fafc) 100%); border-color: var(--usep-info-border, #bfdbfe); border-left-color: var(--usep-primary, #1d4ed8); }",
      ".go-scope-bar--aggregate { background: linear-gradient(135deg, var(--usep-teal-bg, #f0fdfa) 0%, var(--usep-surface-subtle, #f8fafc) 100%); border-color: var(--usep-teal-border, #99f6e4); border-left-color: var(--usep-teal, #0f766e); }",
      "html[data-theme=\"dark\"] .go-scope-bar--single { background: linear-gradient(135deg, rgba(37, 99, 235, 0.16) 0%, rgba(15, 23, 42, 0.72) 100%); border-color: rgba(96, 165, 250, 0.36); border-left-color: #60a5fa; }",
      "html[data-theme=\"dark\"] .go-scope-bar--aggregate { background: linear-gradient(135deg, rgba(20, 184, 166, 0.14) 0%, rgba(15, 23, 42, 0.72) 100%); border-color: rgba(94, 234, 212, 0.32); border-left-color: #2dd4bf; }",
      ".go-scope-info { display: flex; flex-direction: column; gap: 4px; min-width: 220px; flex: 1 1 280px; justify-content: center; }",
      ".go-scope-title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }",
      ".go-scope-pill { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 800; letter-spacing: 0.01em; }",
      ".go-scope-bar--single .go-scope-pill { background: var(--usep-primary, #1d4ed8); color: #ffffff; }",
      ".go-scope-bar--aggregate .go-scope-pill { background: var(--usep-teal, #0f766e); color: #ffffff; }",
      "html[data-theme=\"dark\"] .go-scope-bar--single .go-scope-pill { background: #2563eb; color: #f8fafc; }",
      "html[data-theme=\"dark\"] .go-scope-bar--aggregate .go-scope-pill { background: #0d9488; color: #f8fafc; }",
      ".go-scope-section-tag { display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px; font-size: 0.72rem; font-weight: 700; background: var(--usep-surface, #ffffff); color: var(--usep-text-secondary, #334155); border: 1px solid var(--usep-border, #cbd5e1); }",
      "html[data-theme=\"dark\"] .go-scope-section-tag { background: #1e293b; color: #e2e8f0; border-color: #475569; }",
      ".go-scope-helper { font-size: 0.77rem; font-weight: 600; color: var(--usep-text-secondary, #334155); }",
      "html[data-theme=\"dark\"] .go-scope-helper { color: #cbd5e1; }",
      ".go-scope-toggle { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 4px; padding: 4px; border-radius: 9px; background: var(--usep-surface, #ffffff); border: 1px solid var(--usep-border, #cbd5e1); align-self: center; }",
      "html[data-theme=\"dark\"] .go-scope-toggle { background: #0f172a; border-color: #334155; }",
      ".go-scope-toggle-btn { appearance: none; border: 1px solid transparent; background: transparent; color: var(--usep-text-secondary, #334155); font-family: inherit; font-size: 0.76rem; font-weight: 700; padding: 6px 11px; border-radius: 6px; cursor: pointer; display: inline-flex; align-items: center; gap: 5px; transition: background 140ms ease, color 140ms ease, border-color 140ms ease; }",
      ".go-scope-toggle-btn:hover { background: var(--usep-surface-subtle, #f1f5f9); color: var(--usep-text, #0f172a); }",
      ".go-scope-toggle-btn.is-active { background: var(--usep-primary, #1d4ed8); color: #ffffff; border-color: var(--usep-primary, #1d4ed8); box-shadow: 0 1px 2px rgba(15, 23, 42, 0.14); }",
      ".go-scope-toggle-btn[data-go-scope=\"aggregate\"].is-active { background: var(--usep-teal, #0f766e); border-color: var(--usep-teal, #0f766e); }",
      "html[data-theme=\"dark\"] .go-scope-toggle-btn { color: #cbd5e1; }",
      "html[data-theme=\"dark\"] .go-scope-toggle-btn:hover { background: #1e293b; color: #f8fafc; }",
      "html[data-theme=\"dark\"] .go-scope-toggle-btn.is-active { background: #2563eb; color: #ffffff; border-color: #3b82f6; }",
      "html[data-theme=\"dark\"] .go-scope-toggle-btn[data-go-scope=\"aggregate\"].is-active { background: #0d9488; color: #ffffff; border-color: #14b8a6; }",
      ".go-modal-backdrop { position: fixed; inset: 0; z-index: var(--usep-z-modal, 1000); background: rgba(15, 23, 42, 0.56); backdrop-filter: blur(2px); display: none; align-items: center; justify-content: center; padding: 18px; }",
      ".go-modal-backdrop.is-open { display: flex; }",
      ".go-modal-dialog { width: min(860px, 100%); max-height: 86vh; display: flex; flex-direction: column; background: var(--usep-surface, #ffffff); color: var(--usep-text, #0f172a); border: 1px solid var(--usep-border, #cbd5e1); border-radius: var(--usep-radius-lg, 14px); box-shadow: var(--usep-shadow-modal, 0 24px 56px -12px rgba(15, 23, 42, 0.32)); overflow: hidden; }",
      "html[data-theme=\"dark\"] .go-modal-dialog { background: var(--usep-surface, #1e293b); color: var(--usep-text, #f8fafc); border-color: var(--usep-border, #334155); }",
      ".go-modal-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 16px 20px 14px; border-bottom: 1px solid var(--usep-border-subtle, #e2e8f0); background: var(--usep-surface-subtle, #f8fafc); }",
      "html[data-theme=\"dark\"] .go-modal-header { background: #162032; border-bottom-color: #334155; }",
      ".go-modal-title-wrap { display: flex; flex-direction: column; gap: 7px; min-width: 0; }",
      ".go-modal-title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 9px; }",
      ".go-modal-title { margin: 0; font-size: 1.05rem; font-weight: 800; color: var(--usep-text, #0f172a); line-height: 1.25; }",
      "html[data-theme=\"dark\"] .go-modal-title { color: #f8fafc; }",
      ".go-modal-status { display: inline-flex; align-items: center; padding: 3px 10px; border-radius: 999px; font-size: 0.74rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.03em; }",
      ".go-modal-status--passed { background: var(--usep-success-bg, #dcfce7); color: var(--usep-success-dark, #166534); border: 1px solid var(--usep-success-border, #bbf7d0); }",
      ".go-modal-status--failed { background: var(--usep-danger-bg, #fee2e2); color: var(--usep-danger-dark, #991b1b); border: 1px solid var(--usep-danger-border, #fecaca); }",
      ".go-modal-status--incomplete { background: var(--usep-warning-bg, #fef3c7); color: var(--usep-warning-dark, #92400e); border: 1px solid var(--usep-warning-border, #fde68a); }",
      ".go-modal-status--dropped { background: var(--usep-slate-200, #e2e8f0); color: var(--usep-text-secondary, #334155); border: 1px solid var(--usep-border, #cbd5e1); }",
      "html[data-theme=\"dark\"] .go-modal-status--passed { background: rgba(16, 185, 129, 0.18); color: #6ee7b7; border-color: rgba(52, 211, 153, 0.36); }",
      "html[data-theme=\"dark\"] .go-modal-status--failed { background: rgba(244, 63, 94, 0.18); color: #fda4af; border-color: rgba(251, 113, 133, 0.36); }",
      "html[data-theme=\"dark\"] .go-modal-status--incomplete { background: rgba(245, 158, 11, 0.18); color: #fde68a; border-color: rgba(251, 191, 36, 0.35); }",
      "html[data-theme=\"dark\"] .go-modal-status--dropped { background: rgba(148, 163, 184, 0.18); color: #cbd5e1; border-color: rgba(148, 163, 184, 0.32); }",
      ".go-modal-meta-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }",
      ".go-modal-scope-badge { display: inline-flex; align-items: center; padding: 2px 9px; border-radius: 6px; font-size: 0.75rem; font-weight: 700; background: var(--usep-primary-50, #eff6ff); color: var(--usep-primary, #1d4ed8); border: 1px solid var(--usep-info-border, #bfdbfe); }",
      "html[data-theme=\"dark\"] .go-modal-scope-badge { background: rgba(59, 130, 246, 0.18); color: #93c5fd; border-color: rgba(96, 165, 250, 0.36); }",
      ".go-modal-scope-sub { font-size: 0.76rem; color: var(--usep-muted, #64748b); font-weight: 600; }",
      "html[data-theme=\"dark\"] .go-modal-scope-sub { color: #94a3b8; }",
      ".go-modal-close { appearance: none; border: 1px solid var(--usep-border, #cbd5e1); background: var(--usep-surface, #ffffff); color: var(--usep-text-secondary, #334155); border-radius: 8px; width: 32px; height: 32px; font-size: 1.15rem; font-weight: 700; line-height: 1; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; transition: background 120ms ease, color 120ms ease; }",
      ".go-modal-close:hover { background: var(--usep-slate-100, #f1f5f9); color: var(--usep-text, #0f172a); }",
      "html[data-theme=\"dark\"] .go-modal-close { background: #1e293b; border-color: #475569; color: #cbd5e1; }",
      "html[data-theme=\"dark\"] .go-modal-close:hover { background: #334155; color: #f8fafc; }",
      ".go-modal-body { padding: 14px 20px; overflow-y: auto; flex: 1 1 auto; }",
      ".go-modal-table-wrap { width: 100%; overflow-x: auto; border: 1px solid var(--usep-border-subtle, #e2e8f0); border-radius: 10px; }",
      "html[data-theme=\"dark\"] .go-modal-table-wrap { border-color: #334155; }",
      ".go-modal-table { width: 100%; border-collapse: collapse; font-size: 0.83rem; text-align: left; }",
      ".go-modal-table thead th { position: sticky; top: 0; background: var(--usep-surface-subtle, #f8fafc); color: var(--usep-text-secondary, #334155); font-size: 0.73rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.03em; padding: 10px 12px; border-bottom: 1px solid var(--usep-border, #cbd5e1); white-space: nowrap; }",
      "html[data-theme=\"dark\"] .go-modal-table thead th { background: #162032; color: #cbd5e1; border-bottom-color: #334155; }",
      ".go-modal-table tbody td { padding: 9px 12px; border-bottom: 1px solid var(--usep-border-subtle, #e2e8f0); color: var(--usep-text, #0f172a); vertical-align: middle; }",
      ".go-modal-table tbody tr:last-child td { border-bottom: none; }",
      ".go-modal-table tbody tr:hover { background: var(--usep-surface-subtle, #f8fafc); }",
      "html[data-theme=\"dark\"] .go-modal-table tbody td { border-bottom-color: #283548; color: #e2e8f0; }",
      "html[data-theme=\"dark\"] .go-modal-table tbody tr:hover { background: rgba(51, 65, 85, 0.35); }",
      ".go-modal-table th.go-num, .go-modal-table td.go-num { text-align: right; font-variant-numeric: tabular-nums; }",
      ".go-grade-pill { display: inline-flex; align-items: center; gap: 4px; padding: 3px 9px; border-radius: 999px; font-size: 0.75rem; font-weight: 800; white-space: nowrap; }",
      ".go-grade-pill--passed { background: var(--usep-success-bg, #dcfce7); color: var(--usep-success-dark, #166534); }",
      ".go-grade-pill--failed { background: var(--usep-danger-bg, #fee2e2); color: var(--usep-danger-dark, #991b1b); }",
      ".go-grade-pill--incomplete { background: var(--usep-warning-bg, #fef3c7); color: var(--usep-warning-dark, #92400e); }",
      ".go-grade-pill--dropped { background: var(--usep-slate-200, #e2e8f0); color: var(--usep-text-secondary, #334155); }",
      "html[data-theme=\"dark\"] .go-grade-pill--passed { background: rgba(16, 185, 129, 0.18); color: #6ee7b7; }",
      "html[data-theme=\"dark\"] .go-grade-pill--failed { background: rgba(244, 63, 94, 0.18); color: #fda4af; }",
      "html[data-theme=\"dark\"] .go-grade-pill--incomplete { background: rgba(245, 158, 11, 0.18); color: #fde68a; }",
      "html[data-theme=\"dark\"] .go-grade-pill--dropped { background: rgba(148, 163, 184, 0.18); color: #cbd5e1; }",
      ".go-modal-empty { text-align: center; padding: 30px 18px; border-radius: 10px; border: 1px dashed var(--usep-border, #cbd5e1); background: var(--usep-surface-subtle, #f8fafc); color: var(--usep-muted, #64748b); font-size: 0.88rem; }",
      "html[data-theme=\"dark\"] .go-modal-empty { background: #162032; border-color: #334155; color: #94a3b8; }",
      ".go-modal-footer { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 20px; border-top: 1px solid var(--usep-border-subtle, #e2e8f0); background: var(--usep-surface-subtle, #f8fafc); }",
      "html[data-theme=\"dark\"] .go-modal-footer { background: #162032; border-top-color: #334155; }",
      ".go-modal-footer-hint { font-size: 0.75rem; color: var(--usep-muted, #64748b); }",
      "html[data-theme=\"dark\"] .go-modal-footer-hint { color: #94a3b8; }",
      ".go-modal-close-btn { appearance: none; border: 1px solid var(--usep-border, #cbd5e1); background: var(--usep-surface, #ffffff); color: var(--usep-text, #0f172a); border-radius: 7px; padding: 6px 14px; font-family: inherit; font-size: 0.8rem; font-weight: 700; cursor: pointer; }",
      ".go-modal-close-btn:hover { background: var(--usep-slate-100, #f1f5f9); }",
      "html[data-theme=\"dark\"] .go-modal-close-btn { background: #1e293b; border-color: #475569; color: #f8fafc; }",
      "html[data-theme=\"dark\"] .go-modal-close-btn:hover { background: #334155; }"
    ].join("\n");
    doc.head.appendChild(style);
    stylesInjected = true;
  }

  function _normalizeInputData(raw) {
    const src = raw && typeof raw === "object" ? raw : {};
    const summary = (src.summary && typeof src.summary === "object") ? src.summary : src;
    const total = Number(summary.total_students) || 0;
    const normStat = function (val) {
      const obj = val && typeof val === "object" ? val : {};
      const c = Number(obj.count) || 0;
      const p = (obj.pct !== undefined && obj.pct !== null) ? Number(obj.pct) : _roundPct(c, total);
      return { count: c, pct: Number.isFinite(p) ? p : 0 };
    };
    const distMap = {};
    const rawDist = Array.isArray(src.distribution) ? src.distribution : [];
    rawDist.forEach(function (d) {
      if (!d || d.bracket === undefined || d.bracket === null) return;
      distMap[String(d.bracket)] = {
        bracket: String(d.bracket),
        count: Number(d.count) || 0,
        pct: (d.pct !== undefined && d.pct !== null) ? Number(d.pct) : _roundPct(Number(d.count) || 0, total),
        group: d.group || bracketGroup(String(d.bracket))
      };
    });
    const distribution = BRACKETS.map(function (b) {
      return distMap[b] || { bracket: b, count: 0, pct: 0, group: bracketGroup(b) };
    });

    const rawRoster = (src.students_by_bracket && typeof src.students_by_bracket === "object")
      ? src.students_by_bracket
      : {};
    const studentsByBracket = {};
    BRACKETS.forEach(function (b) {
      const list = Array.isArray(rawRoster[b]) ? rawRoster[b] : [];
      studentsByBracket[b] = list.map(function (st) {
        const item = st && typeof st === "object" ? st : {};
        const tg = item.transmuted_grade ? String(item.transmuted_grade) : b;
        const grp = item.outcome_category || bracketGroup(b);
        const rem = item.remark || (grp === "passed"
          ? "Passed"
          : (grp === "failed" ? "Failed" : (grp === "incomplete" ? "Incomplete" : "Dropped")));
        return {
          student_id: String(item.student_id || "").trim(),
          name: String(item.name || item.full_name || "").trim(),
          course_id: String(item.course_id || "").trim(),
          course_code: String(item.course_code || "").trim(),
          course_title: String(item.course_title || "").trim(),
          section: String(item.section || "").trim(),
          afg: (item.afg !== undefined && item.afg !== null && item.afg !== "" && Number.isFinite(Number(item.afg)))
            ? Number(item.afg)
            : null,
          afg_rounded: (item.afg_rounded !== undefined && item.afg_rounded !== null && item.afg_rounded !== "" && Number.isFinite(Number(item.afg_rounded)))
            ? Number(item.afg_rounded)
            : null,
          transmuted_grade: tg,
          remark: rem,
          outcome_category: grp
        };
      });
    });

    return {
      total_students: total,
      passed: normStat(summary.passed),
      failed: normStat(summary.failed),
      dropped: normStat(summary.dropped),
      incomplete: normStat(summary.incomplete),
      distribution: distribution,
      students_by_bracket: studentsByBracket
    };
  }

  function _computeNiceYAxis(maxVal) {
    const m = Math.max(0, Number(maxVal) || 0);
    if (m <= 5) return { yMax: 5, step: 1 };
    const roughStep = Math.ceil(m / 5);
    const mag = Math.pow(10, Math.floor(Math.log10(roughStep)));
    const norm = roughStep / mag;
    let niceNorm = 10;
    if (norm <= 1) niceNorm = 1;
    else if (norm <= 2) niceNorm = 2;
    else if (norm <= 5) niceNorm = 5;
    const step = Math.max(1, niceNorm * mag);
    const yMax = Math.ceil(m / step) * step;
    return { yMax: yMax || 5, step: step };
  }

  function buildBarChartSvg(data, opts) {
    const norm = _normalizeInputData(data);
    const dark = isDarkTheme(opts);
    const pal = getThemePalette(dark);
    const uid = "go" + (++uidCounter);

    const W = 880;
    const H = 290;
    const padL = 48;
    const padR = 20;
    const padT = 32;
    const padB = 48;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const maxCount = norm.distribution.reduce(function (mx, d) {
      return Math.max(mx, d.count);
    }, 0);
    const yInfo = _computeNiceYAxis(maxCount);
    const yMax = yInfo.yMax;
    const step = yInfo.step;

    const defs = [
      `<linearGradient id="${uid}_passed" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${pal.groups.passed.top}"/><stop offset="100%" stop-color="${pal.groups.passed.bottom}"/></linearGradient>`,
      `<linearGradient id="${uid}_failed" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${pal.groups.failed.top}"/><stop offset="100%" stop-color="${pal.groups.failed.bottom}"/></linearGradient>`,
      `<linearGradient id="${uid}_incomplete" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${pal.groups.incomplete.top}"/><stop offset="100%" stop-color="${pal.groups.incomplete.bottom}"/></linearGradient>`,
      `<linearGradient id="${uid}_dropped" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${pal.groups.dropped.top}"/><stop offset="100%" stop-color="${pal.groups.dropped.bottom}"/></linearGradient>`
    ].join("");

    let gridSvg = "";
    for (let v = 0; v <= yMax; v += step) {
      const y = padT + plotH - (v / yMax) * plotH;
      const isBaseline = v === 0;
      gridSvg += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="${isBaseline ? pal.axisLine : pal.gridline}" stroke-width="${isBaseline ? 1.5 : 1}" ${isBaseline ? "" : 'stroke-dasharray="3,3"'}/>`;
      gridSvg += `<text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="11" font-weight="700" fill="${pal.muted}">${v}</text>`;
    }

    const colW = plotW / norm.distribution.length;
    const barW = Math.min(40, Math.max(20, colW * 0.62));
    let barsSvg = "";

    norm.distribution.forEach(function (d, idx) {
      const cx = padL + colW * (idx + 0.5);
      const bx = cx - barW / 2;
      const rawH = yMax > 0 ? (d.count / yMax) * plotH : 0;
      const barH = d.count > 0 ? Math.max(6, rawH) : 3;
      const by = padT + plotH - barH;
      const grp = d.group || bracketGroup(d.bracket);
      const gPal = pal.groups[grp] || pal.groups.passed;
      const fillRef = d.count > 0 ? `url(#${uid}_${grp})` : pal.zeroBar;
      const countFill = d.count > 0 ? pal.countLabel : pal.countZero;
      const labelY = Math.max(14, by - 7);
      const stuWord = d.count === 1 ? "student" : "students";
      const tooltipText = `${d.bracket} | ${d.count} ${stuWord} (${d.pct.toFixed(1)}%)`;

      const isSpecial = d.bracket === "INC" || d.bracket === "DRP" || d.bracket === "5.00";
      const xLabelColor = isSpecial ? gPal.text : pal.textSecondary;

      barsSvg += `
        <g class="go-bar-col">
          <rect x="${(padL + colW * idx + 2).toFixed(1)}" y="${padT}" width="${(colW - 4).toFixed(1)}" height="${plotH}" rx="6" fill="transparent"
            class="go-bar-hit" role="button" tabindex="0"
            aria-label="View students with Transmuted Grade ${escHtml(d.bracket)} (${d.count} ${stuWord})"
            data-bracket="${escHtml(d.bracket)}" data-count="${d.count}" data-pct="${d.pct.toFixed(1)}" data-group="${escHtml(grp)}"
            data-cx="${cx.toFixed(1)}" data-top="${by.toFixed(1)}">
            <title>${escHtml(tooltipText)}</title>
          </rect>
          <rect class="go-bar-rect" x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${barW.toFixed(1)}" height="${barH.toFixed(1)}" rx="${d.count > 0 ? 5 : 2}"
            fill="${fillRef}" ${d.count > 0 ? `stroke="${gPal.stroke}" stroke-width="0.8"` : ""} style="pointer-events:none;"/>
          <text x="${cx.toFixed(1)}" y="${labelY.toFixed(1)}" text-anchor="middle" font-size="11.5" font-weight="800" fill="${countFill}" style="pointer-events:none;">${d.count}</text>
          <text x="${cx.toFixed(1)}" y="${(padT + plotH + 20).toFixed(1)}" text-anchor="middle" font-size="11.5" font-weight="800" fill="${xLabelColor}" style="pointer-events:none;">${escHtml(d.bracket)}</text>
        </g>
      `;
    });

    const axisYTitle = `<text x="14" y="${(padT + plotH / 2).toFixed(1)}" text-anchor="middle" font-size="10.5" font-weight="700" fill="${pal.muted}" transform="rotate(-90 14 ${(padT + plotH / 2).toFixed(1)})">Students</text>`;
    const axisXTitle = `<text x="${(padL + plotW / 2).toFixed(1)}" y="${H - 6}" text-anchor="middle" font-size="11" font-weight="700" fill="${pal.muted}">Transmuted Grade Bracket (USeP Scale)</text>`;

    return `<svg class="go-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Transmuted Grade Breakdown Bar Graph" data-theme-mode="${pal.mode}">
      <defs>${defs}</defs>
      ${gridSvg}
      ${axisYTitle}
      ${axisXTitle}
      ${barsSvg}
    </svg>`;
  }

  let activeModalTriggerEl = null;
  let modalKeyListenerAttached = false;

  function _remarkForGroup(group) {
    if (group === "passed") return "Passed";
    if (group === "failed") return "Failed";
    if (group === "incomplete") return "Incomplete";
    if (group === "dropped") return "Dropped";
    return "Evaluated";
  }

  function _ensureModalHost() {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function" || typeof doc.createElement !== "function") {
      return null;
    }
    let modalEl = doc.getElementById("goBracketStudentsModal");
    if (!modalEl) {
      modalEl = doc.createElement("div");
      modalEl.id = "goBracketStudentsModal";
      modalEl.className = "go-modal-backdrop";
      modalEl.style = modalEl.style || {};
      modalEl.style.display = "none";
      if (typeof modalEl.setAttribute === "function") {
        modalEl.setAttribute("role", "dialog");
        modalEl.setAttribute("aria-modal", "true");
        modalEl.setAttribute("aria-labelledby", "goBracketModalTitle");
        modalEl.setAttribute("aria-hidden", "true");
      }
      if (doc.body && typeof doc.body.appendChild === "function") {
        doc.body.appendChild(modalEl);
      }
    }
    if (!modalEl._goBackdropBound && typeof modalEl.addEventListener === "function") {
      modalEl._goBackdropBound = true;
      modalEl.addEventListener("click", function (ev) {
        if (!ev) return;
        const target = ev.target;
        if (target === modalEl) {
          closeBracketStudentsModal();
          return;
        }
        if (target) {
          let closeBtn = null;
          if (typeof target.closest === "function") {
            closeBtn = target.closest("[data-go-modal-close]");
          } else if (typeof target.getAttribute === "function" && target.getAttribute("data-go-modal-close")) {
            closeBtn = target;
          }
          if (closeBtn) {
            closeBracketStudentsModal();
          }
        }
      });
    }
    if (!modalKeyListenerAttached && typeof doc.addEventListener === "function") {
      modalKeyListenerAttached = true;
      doc.addEventListener("keydown", function (ev) {
        if (!ev || ev.key !== "Escape") return;
        const currentModal = doc.getElementById("goBracketStudentsModal");
        if (!currentModal) return;
        const isOpen = (currentModal.classList && typeof currentModal.classList.contains === "function" && currentModal.classList.contains("is-open")) ||
          (currentModal.style && currentModal.style.display && currentModal.style.display !== "none");
        if (isOpen) {
          closeBracketStudentsModal();
        }
      });
    }
    return modalEl;
  }

  function closeBracketStudentsModal() {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return false;
    const modalEl = doc.getElementById("goBracketStudentsModal");
    if (!modalEl) return false;
    if (modalEl.classList && typeof modalEl.classList.remove === "function") {
      modalEl.classList.remove("is-open");
    }
    modalEl.style = modalEl.style || {};
    modalEl.style.display = "none";
    if (typeof modalEl.setAttribute === "function") {
      modalEl.setAttribute("aria-hidden", "true");
    }
    if (activeModalTriggerEl && typeof activeModalTriggerEl.focus === "function") {
      try { activeModalTriggerEl.focus(); } catch (_) {}
    }
    activeModalTriggerEl = null;
    return true;
  }

  function openBracketStudentsModal(bracket, studentsList, contextOpts) {
    injectStylesOnce();
    const modalEl = _ensureModalHost();
    if (!modalEl) return null;

    const b = String(bracket || "").trim() || "5.00";
    const list = Array.isArray(studentsList) ? studentsList : [];
    const ctx = contextOpts && typeof contextOpts === "object" ? contextOpts : {};
    const group = bracketGroup(b);
    const remarkLabel = _remarkForGroup(group);
    const count = list.length;
    const stuWord = count === 1 ? "student" : "students";

    let scopeBadgeText = String(ctx.scopeLabel || ctx.scopeText || "").trim();
    if (!scopeBadgeText) {
      if (ctx.scopeKind === "aggregate") {
        scopeBadgeText = "Program / All Courses Aggregate";
      } else if (ctx.courseLabel) {
        scopeBadgeText = `Highlighted Course: ${ctx.courseLabel}`;
      } else {
        scopeBadgeText = "Selected Course Scope";
      }
    }
    const scopeSubtitle = String(ctx.scopeSubtitle || "").trim();

    const uniqueCourseKeys = new Set();
    list.forEach(function (s) {
      if (!s || typeof s !== "object") return;
      const ck = [s.course_id || "", s.course_code || "", s.section || ""].join("|");
      if (ck !== "||") uniqueCourseKeys.add(ck);
    });
    const showCourseColumn = Boolean(
      ctx.showCourseColumn === true ||
      ctx.scopeKind === "aggregate" ||
      uniqueCourseKeys.size > 1
    );

    const rowsHtml = list.map(function (st) {
      const s = st && typeof st === "object" ? st : {};
      const sid = String(s.student_id || "").trim() || "—";
      const fullName = String(s.name || s.full_name || "").trim() || "Unnamed Student";
      const courseParts = [];
      if (s.course_code) courseParts.push(String(s.course_code));
      if (s.section) courseParts.push(`(${String(s.section)})`);
      const courseDisplay = courseParts.join(" ") || String(s.course_title || s.course_id || "").trim() || "—";

      const hasAfg = s.afg !== undefined && s.afg !== null && s.afg !== "" && Number.isFinite(Number(s.afg));
      const afgDisplay = hasAfg ? Number(s.afg).toFixed(2) : "—";
      const hasRounded = s.afg_rounded !== undefined && s.afg_rounded !== null && s.afg_rounded !== "" && Number.isFinite(Number(s.afg_rounded));
      const afgRoundedDisplay = hasRounded ? String(s.afg_rounded) : "—";

      const tg = String(s.transmuted_grade || b);
      const stGroup = s.outcome_category || bracketGroup(tg);
      const stRemark = String(s.remark || _remarkForGroup(stGroup));

      return `
        <tr>
          <td>${escHtml(sid)}</td>
          <td><strong>${escHtml(fullName)}</strong></td>
          ${showCourseColumn ? `<td>${escHtml(courseDisplay)}</td>` : ""}
          <td class="go-num">${escHtml(afgDisplay)}</td>
          <td class="go-num">${escHtml(afgRoundedDisplay)}</td>
          <td><span class="go-grade-pill go-grade-pill--${escHtml(stGroup)}">${escHtml(tg)} · ${escHtml(stRemark)}</span></td>
        </tr>
      `;
    }).join("");

    const bodyContentHtml = count > 0
      ? `
        <div class="go-modal-table-wrap">
          <table class="go-modal-table">
            <thead>
              <tr>
                <th>Student ID</th>
                <th>Full Name</th>
                ${showCourseColumn ? "<th>Course / Section</th>" : ""}
                <th class="go-num">AFG</th>
                <th class="go-num">AFG (Final, Rounded)</th>
                <th>Transmuted Grade / Remark</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      `
      : `<div class="go-modal-empty">No students currently fall in the <strong>${escHtml(b)}</strong> transmuted grade bracket.</div>`;

    const titleText = `Students with Transmuted Grade: ${b} (${count} ${stuWord})`;
    modalEl.innerHTML = `
      <div class="go-modal-dialog" role="document">
        <div class="go-modal-header">
          <div class="go-modal-title-wrap">
            <div class="go-modal-title-row">
              <h3 class="go-modal-title" id="goBracketModalTitle">${escHtml(titleText)}</h3>
              <span class="go-modal-status go-modal-status--${escHtml(group)}">${escHtml(remarkLabel)}</span>
            </div>
            <div class="go-modal-meta-row">
              <span class="go-modal-scope-badge">${escHtml(scopeBadgeText)}</span>
              ${scopeSubtitle ? `<span class="go-modal-scope-sub">${escHtml(scopeSubtitle)}</span>` : ""}
            </div>
          </div>
          <button type="button" class="go-modal-close" data-go-modal-close="1" aria-label="Close modal">&times;</button>
        </div>
        <div class="go-modal-body">
          ${bodyContentHtml}
        </div>
        <div class="go-modal-footer">
          <span class="go-modal-footer-hint">Press Esc or click outside to close</span>
          <button type="button" class="go-modal-close-btn" data-go-modal-close="1">Close</button>
        </div>
      </div>
    `;

    if (typeof modalEl.querySelectorAll === "function") {
      const closeBtns = modalEl.querySelectorAll("[data-go-modal-close]");
      closeBtns.forEach(function (btn) {
        if (typeof btn.addEventListener === "function") {
          btn.addEventListener("click", function () {
            closeBracketStudentsModal();
          });
        }
      });
    }

    if (modalEl.classList && typeof modalEl.classList.add === "function") {
      modalEl.classList.add("is-open");
    }
    modalEl.style = modalEl.style || {};
    modalEl.style.display = "flex";
    if (typeof modalEl.setAttribute === "function") {
      modalEl.setAttribute("aria-hidden", "false");
    }
    return modalEl;
  }

  function _attachBarInteractionHandlers(containerEl, norm, options, pal) {
    if (!containerEl || typeof containerEl.querySelectorAll !== "function") return;
    const svg = containerEl.querySelector("svg.go-svg");
    const tip = containerEl.querySelector(".go-svg-tooltip");
    const svgWrap = containerEl.querySelector(".go-svg-wrap");

    const hits = containerEl.querySelectorAll(".go-bar-hit");
    const rosterMap = (norm && norm.students_by_bracket && typeof norm.students_by_bracket === "object")
      ? norm.students_by_bracket
      : {};
    let drilldownCtx = options && options.drilldownContext ? options.drilldownContext : null;
    if (!drilldownCtx && options && options.scopeBanner) {
      const sb = options.scopeBanner;
      drilldownCtx = sb.isSingleCourse
        ? {
            scopeKind: "single",
            scopeLabel: (sb.isHighlightedActive ? "Highlighted Course: " : "Selected Course: ") +
              (sb.courseDisplayLabel || "Course") + (sb.courseSection ? ` (${sb.courseSection})` : ""),
            showCourseColumn: false
          }
        : {
            scopeKind: "aggregate",
            scopeLabel: "Program / All Courses Aggregate",
            showCourseColumn: true
          };
    }

    hits.forEach(function (hit) {
      const showTip = function () {
        if (!svg || !tip || !svgWrap) return;
        const bracket = hit.getAttribute("data-bracket") || "";
        const count = Number(hit.getAttribute("data-count")) || 0;
        const pct = Number(hit.getAttribute("data-pct")) || 0;
        const stuWord = count === 1 ? "student" : "students";
        tip.textContent = `${bracket} | ${count} ${stuWord} (${pct.toFixed(1)}%)`;
        hit.setAttribute("fill", pal.hoverBg);

        const rectSvg = typeof svg.getBoundingClientRect === "function" ? svg.getBoundingClientRect() : null;
        const rectWrap = typeof svgWrap.getBoundingClientRect === "function" ? svgWrap.getBoundingClientRect() : null;
        const rectHit = typeof hit.getBoundingClientRect === "function" ? hit.getBoundingClientRect() : null;
        if (rectSvg && rectWrap && rectHit && rectSvg.width > 0) {
          const left = (rectHit.left - rectWrap.left) + (rectHit.width / 2);
          const topVal = Math.max(24, Number(hit.getAttribute("data-top")) || 40);
          const scaleY = rectSvg.height / 290;
          const topPx = (rectSvg.top - rectWrap.top) + (topVal * scaleY) - 6;
          tip.style.left = `${Math.round(left)}px`;
          tip.style.top = `${Math.round(Math.max(28, topPx))}px`;
        } else {
          tip.style.left = "50%";
          tip.style.top = "28px";
        }
        tip.style.opacity = "1";
      };
      const hideTip = function () {
        if (!tip) return;
        hit.setAttribute("fill", "transparent");
        tip.style.opacity = "0";
      };
      const openDrilldown = function () {
        const bracket = hit.getAttribute("data-bracket") || "";
        const studentsList = Array.isArray(rosterMap[bracket]) ? rosterMap[bracket] : [];
        activeModalTriggerEl = hit;
        openBracketStudentsModal(bracket, studentsList, drilldownCtx || {});
      };
      if (typeof hit.addEventListener === "function") {
        hit.addEventListener("mouseenter", showTip);
        hit.addEventListener("focus", showTip);
        hit.addEventListener("mouseleave", hideTip);
        hit.addEventListener("blur", hideTip);
        hit.addEventListener("click", openDrilldown);
        hit.addEventListener("keydown", function (ev) {
          if (!ev) return;
          if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
            if (typeof ev.preventDefault === "function") ev.preventDefault();
            openDrilldown();
          }
        });
      }
    });
  }

  function _rememberRenderTarget(containerEl, data, opts) {
    if (!containerEl || typeof containerEl !== "object") return;
    for (let i = 0; i < renderedTargets.length; i++) {
      if (renderedTargets[i].el === containerEl) {
        renderedTargets[i].data = data;
        renderedTargets[i].opts = opts;
        return;
      }
    }
    renderedTargets.push({ el: containerEl, data: data, opts: opts });
  }

  function _rerenderAllForTheme() {
    for (let i = renderedTargets.length - 1; i >= 0; i--) {
      const item = renderedTargets[i];
      if (!item || !item.el) {
        renderedTargets.splice(i, 1);
        continue;
      }
      if (typeof item.el.isConnected === "boolean" && !item.el.isConnected) {
        renderedTargets.splice(i, 1);
        continue;
      }
      renderSummaryAndBarChart(item.el, item.data, item.opts);
    }
  }

  function ensureThemeListeners() {
    if (themeObserverAttached) return;
    themeObserverAttached = true;
    const win = typeof window !== "undefined" ? window : root;
    if (win && typeof win.addEventListener === "function") {
      win.addEventListener("usep:themechange", function () {
        _rerenderAllForTheme();
      });
    }
    const doc = getDoc();
    if (doc && doc.documentElement && typeof MutationObserver === "function") {
      try {
        const obs = new MutationObserver(function (mutations) {
          for (let i = 0; i < mutations.length; i++) {
            if (mutations[i].attributeName === "data-theme") {
              _rerenderAllForTheme();
              break;
            }
          }
        });
        obs.observe(doc.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
      } catch (_) {}
    }
  }

  function renderSummaryAndBarChart(containerEl, data, opts) {
    injectStylesOnce();
    ensureThemeListeners();

    const options = opts && typeof opts === "object" ? opts : {};
    const norm = _normalizeInputData(data);
    const dark = isDarkTheme(options);
    const pal = getThemePalette(dark);
    const svgHtml = buildBarChartSvg(norm, options);

    const headerHtml = options.showHeader ? `
      <div class="go-head">
        <div>
          <h3 class="go-title">${escHtml(options.title || "Grade Outcomes & Transmuted Distribution")}</h3>
          ${options.subtitle ? `<div class="go-subtitle">${escHtml(options.subtitle)}</div>` : ""}
        </div>
        ${options.badgeText ? `<span class="badge badge-sa">${escHtml(options.badgeText)}</span>` : ""}
      </div>
    ` : "";

    const kpiHtml = `
      <div class="go-kpi-grid">
        <div class="go-kpi go-kpi--total">
          <div class="go-kpi-label">Total Enrolled</div>
          <div class="go-kpi-row">
            <span class="go-kpi-val">${norm.total_students}</span>
          </div>
          <div class="go-kpi-sub">All active roster records</div>
        </div>
        <div class="go-kpi go-kpi--passed">
          <div class="go-kpi-label">Passed (1.00–3.00)</div>
          <div class="go-kpi-row">
            <span class="go-kpi-val">${norm.passed.count}</span>
            <span class="go-kpi-pct">${norm.passed.pct.toFixed(1)}%</span>
          </div>
          <div class="go-kpi-sub">Passing transmuted grades</div>
        </div>
        <div class="go-kpi go-kpi--failed">
          <div class="go-kpi-label">Failed (5.00)</div>
          <div class="go-kpi-row">
            <span class="go-kpi-val">${norm.failed.count}</span>
            <span class="go-kpi-pct">${norm.failed.pct.toFixed(1)}%</span>
          </div>
          <div class="go-kpi-sub">Below passing threshold</div>
        </div>
        <div class="go-kpi go-kpi--dropped">
          <div class="go-kpi-label">Dropped (DRP)</div>
          <div class="go-kpi-row">
            <span class="go-kpi-val">${norm.dropped.count}</span>
            <span class="go-kpi-pct">${norm.dropped.pct.toFixed(1)}%</span>
          </div>
          <div class="go-kpi-sub">Officially dropped</div>
        </div>
        <div class="go-kpi go-kpi--incomplete">
          <div class="go-kpi-label">Incomplete (INC)</div>
          <div class="go-kpi-row">
            <span class="go-kpi-val">${norm.incomplete.count}</span>
            <span class="go-kpi-pct">${norm.incomplete.pct.toFixed(1)}%</span>
          </div>
          <div class="go-kpi-sub">Pending completion</div>
        </div>
      </div>
    `;

    const legendHtml = `
      <div class="go-legend">
        <span class="go-legend-item"><span class="go-legend-dot" style="background:${pal.groups.passed.top};"></span>Passed (1.00–3.00)</span>
        <span class="go-legend-item"><span class="go-legend-dot" style="background:${pal.groups.failed.top};"></span>Failed (5.00)</span>
        <span class="go-legend-item"><span class="go-legend-dot" style="background:${pal.groups.incomplete.top};"></span>Incomplete (INC)</span>
        <span class="go-legend-item"><span class="go-legend-dot" style="background:${pal.groups.dropped.top};"></span>Dropped (DRP)</span>
      </div>
    `;

    const emptyNotice = norm.total_students === 0
      ? `<div class="go-empty-note">${escHtml(options.emptyMessage || "No enrolled student grade outcomes available for the current selection.")}</div>`
      : "";

    const scopeBannerHtml = _buildScopeBannerHtml(options.scopeBanner);

    const html = `
      <div class="go-wrap" data-go-theme="${pal.mode}">
        ${headerHtml}
        ${scopeBannerHtml}
        ${kpiHtml}
        <div class="go-chart-box">
          <div class="go-chart-top">
            <div class="go-chart-title-group">
              <div class="go-chart-title">Transmuted Grade Breakdown</div>
              <div class="go-chart-caption">Click any bar to view matching students</div>
            </div>
            ${legendHtml}
          </div>
          <div class="go-svg-wrap">
            <div class="go-svg-tooltip" role="status" aria-live="polite"></div>
            ${svgHtml}
          </div>
          ${emptyNotice}
        </div>
      </div>
    `;

    if (containerEl) {
      containerEl.innerHTML = html;
      _attachBarInteractionHandlers(containerEl, norm, options, pal);
      if (!options.theme) {
        _rememberRenderTarget(containerEl, norm, options);
      }
    }
    return html;
  }

  function renderClassRecordPanel(blueprint, studentResults) {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return null;
    const panel = doc.getElementById("crGradeOutcomesPanel");
    if (!panel) return null;

    const computed = computeFromClassRecord(blueprint, studentResults);
    const meta = (blueprint && blueprint.metadata) ? blueprint.metadata : {};
    const courseLabel = [meta.course_code, meta.section].filter(Boolean).join(" · ");
    const fullCourseDesc = meta.course_code
      ? (meta.course_title ? `${meta.course_code} – ${meta.course_title}` : meta.course_code) + (meta.section ? ` (${meta.section})` : "")
      : "Live Class Record";
    renderSummaryAndBarChart(panel, computed, {
      showHeader: true,
      title: "Class Record Grade Outcomes & Transmuted Distribution",
      subtitle: "Live breakdown from Consolidated Class Record scores and INC / DRP status tags.",
      badgeText: courseLabel || "Live Class Record",
      emptyMessage: "Add or import students to view the live transmuted grade distribution.",
      drilldownContext: {
        scopeKind: "class_record",
        scopeLabel: `Highlighted Course: ${fullCourseDesc}`,
        scopeSubtitle: "Live Consolidated Class Record",
        courseLabel: fullCourseDesc,
        showCourseColumn: false
      }
    });
    return computed;
  }

  function _getGlobalCourseId() {
    if (!root || typeof root !== "object") return "";
    const candidates = [root.currentCourseId, root.selectedCourseId, root.activeCourseId];
    for (let i = 0; i < candidates.length; i++) {
      const val = String(candidates[i] || "").trim();
      if (val) return val;
    }
    return "";
  }

  function _resolveHighlightedCourseId(options) {
    const opts = options && typeof options === "object" ? options : {};
    if (opts.highlighted_course_id !== undefined) {
      return String(opts.highlighted_course_id || "").trim();
    }
    if (opts.highlightedCourseId !== undefined) {
      return String(opts.highlightedCourseId || "").trim();
    }
    const globalCid = _getGlobalCourseId();
    if (globalCid && (!dashboardState.highlightedCourseId || globalCid !== dashboardState._lastGlobalCourseId)) {
      dashboardState._lastGlobalCourseId = globalCid;
      return globalCid;
    }
    if (dashboardState.highlightedCourseId) {
      return dashboardState.highlightedCourseId;
    }
    return globalCid;
  }

  function _normalizeCourseMeta(meta, fallbackId) {
    const m = meta && typeof meta === "object" ? meta : {};
    const code = String(m.course_code || m.code || "").trim();
    const title = String(m.course_title || m.title || "").trim();
    const section = String(m.section || "").trim();
    const rawLabel = String(m.label || "").trim();
    let display = "";
    if (code && title) {
      display = `${code} – ${title}`;
    } else if (code) {
      display = code;
    } else if (rawLabel) {
      display = rawLabel;
    } else {
      display = String(fallbackId || "").trim();
    }
    return {
      course_id: String(m.course_id || m.id || fallbackId || "").trim(),
      course_code: code,
      course_title: title,
      section: section,
      short_code: code || rawLabel || String(fallbackId || "").trim(),
      display_label: display
    };
  }

  function _findCourseMeta(courseId, options, json) {
    const cid = String(courseId || "").trim();
    if (!cid) return _normalizeCourseMeta(null, "");

    const opts = options && typeof options === "object" ? options : {};
    const optMeta = opts.highlightedCourseMeta || opts.highlighted_course_meta;
    if (cid === dashboardState.highlightedCourseId || cid === _resolveHighlightedCourseId(opts)) {
      if (optMeta && typeof optMeta === "object") {
        return _normalizeCourseMeta(optMeta, cid);
      }
      const optLabel = String(opts.highlightedCourseLabel || opts.highlighted_course_label || "").trim();
      if (optLabel) {
        return _normalizeCourseMeta({ label: optLabel }, cid);
      }
    }

    if (json && typeof json === "object") {
      const avail = Array.isArray(json.available_courses) ? json.available_courses : [];
      for (let i = 0; i < avail.length; i++) {
        if (String(avail[i].id || avail[i].course_id || "") === cid) {
          return _normalizeCourseMeta(avail[i], cid);
        }
      }
      const bd = Array.isArray(json.courses_breakdown) ? json.courses_breakdown : [];
      for (let i = 0; i < bd.length; i++) {
        if (String(bd[i].course_id || bd[i].id || "") === cid) {
          return _normalizeCourseMeta(bd[i], cid);
        }
      }
      const sc = json.scope && typeof json.scope === "object" ? json.scope : {};
      if (sc.is_single_course && (sc.course_code || sc.course_title)) {
        return _normalizeCourseMeta(sc, cid);
      }
    }

    if (cid === dashboardState.highlightedCourseId && dashboardState.highlightedCourseMeta) {
      return _normalizeCourseMeta(dashboardState.highlightedCourseMeta, cid);
    }

    if (cid === dashboardState.highlightedCourseId && dashboardState.highlightedCourseLabel) {
      return _normalizeCourseMeta({ label: dashboardState.highlightedCourseLabel }, cid);
    }

    const globalMeta = root && root.blueprint && root.blueprint.metadata;
    if (globalMeta && typeof globalMeta === "object" && String(root.currentCourseId || "") === cid) {
      return _normalizeCourseMeta(globalMeta, cid);
    }

    return _normalizeCourseMeta(null, cid);
  }

  function _buildScopeBannerHtml(banner) {
    if (!banner || typeof banner !== "object") return "";
    const isSingle = Boolean(banner.isSingleCourse);
    const hasHighlightedToggle = Boolean(banner.showToggle && banner.highlightedCourseId);
    const hlCode = banner.highlightedShortCode || banner.highlightedCourseId || "Course";

    const pillText = isSingle
      ? (banner.isHighlightedActive
        ? `📌 Highlighted Course: ${banner.courseDisplayLabel}`
        : `📌 Selected Course: ${banner.courseDisplayLabel}`)
      : "🌐 Program / All Courses Aggregate";

    const helperText = isSingle
      ? "Showing outcome metrics for the selected single course only."
      : `Aggregated across ${banner.courseCount} ${banner.courseCount === 1 ? "course" : "courses"}${banner.programLabel ? ` (${banner.programLabel})` : ""}.`;

    const sectionTag = isSingle && banner.courseSection
      ? `<span class="go-scope-section-tag">Section: ${escHtml(banner.courseSection)}</span>`
      : "";

    const toggleHtml = hasHighlightedToggle ? `
      <div class="go-scope-toggle" role="group" aria-label="Grade outcomes scope toggle">
        <button type="button" class="go-scope-toggle-btn ${banner.isHighlightedActive ? "is-active" : ""}" data-go-scope="highlighted" aria-pressed="${banner.isHighlightedActive ? "true" : "false"}">📌 Highlighted Course (${escHtml(hlCode)})</button>
        <button type="button" class="go-scope-toggle-btn ${!isSingle ? "is-active" : ""}" data-go-scope="aggregate" aria-pressed="${!isSingle ? "true" : "false"}">🌐 Program / All Courses Aggregate</button>
      </div>
    ` : "";

    return `
      <div class="go-scope-bar ${isSingle ? "go-scope-bar--single" : "go-scope-bar--aggregate"}" data-go-scope-mode="${isSingle ? "single" : "aggregate"}">
        <div class="go-scope-info">
          <div class="go-scope-title-row">
            <span class="go-scope-pill">${escHtml(pillText)}</span>
            ${sectionTag}
          </div>
          <div class="go-scope-helper">${escHtml(helperText)}</div>
        </div>
        ${toggleHtml}
      </div>
    `;
  }

  function setHighlightedCourse(courseId, meta) {
    const cid = String(courseId || "").trim();
    dashboardState.highlightedCourseId = cid;
    dashboardState._lastGlobalCourseId = _getGlobalCourseId();

    let normMeta = null;
    if (cid) {
      if (meta && typeof meta === "object") {
        normMeta = _normalizeCourseMeta(meta, cid);
      } else if (typeof meta === "string" && meta.trim()) {
        normMeta = _normalizeCourseMeta({ label: meta.trim() }, cid);
      } else {
        const bpMeta = root && root.blueprint && root.blueprint.metadata;
        if (bpMeta && typeof bpMeta === "object") {
          normMeta = _normalizeCourseMeta(bpMeta, cid);
        } else {
          normMeta = _normalizeCourseMeta(null, cid);
        }
      }
      dashboardState.highlightedCourseMeta = normMeta;
      dashboardState.highlightedCourseLabel = normMeta.display_label;
      dashboardState.scopeMode = "highlighted";
      dashboardState.courseId = cid;
    } else {
      dashboardState.highlightedCourseMeta = null;
      dashboardState.highlightedCourseLabel = "";
      dashboardState.scopeMode = "aggregate";
      dashboardState.courseId = "";
    }

    if (meta && typeof meta === "object" && meta.autoLoad === true) {
      loadDashboardWidget({
        highlightedCourseId: cid,
        highlightedCourseMeta: normMeta,
        preferHighlighted: Boolean(cid),
        scopeMode: cid ? "highlighted" : "aggregate"
      });
    }

    return {
      highlightedCourseId: dashboardState.highlightedCourseId,
      highlightedCourseLabel: dashboardState.highlightedCourseLabel,
      scopeMode: dashboardState.scopeMode,
      courseId: dashboardState.courseId
    };
  }

  function _bindMountScopeEvents(mountEl) {
    if (!mountEl || typeof mountEl.addEventListener !== "function") return;
    if (boundScopeMounts && boundScopeMounts.has(mountEl)) return;
    if (mountEl._goScopeBound) return;
    if (boundScopeMounts) boundScopeMounts.add(mountEl);
    mountEl._goScopeBound = true;

    mountEl.addEventListener("click", function (ev) {
      const target = ev && ev.target;
      if (!target) return;
      let btn = null;
      if (typeof target.closest === "function") {
        btn = target.closest("[data-go-scope]");
      } else if (typeof target.getAttribute === "function" && target.getAttribute("data-go-scope")) {
        btn = target;
      }
      if (!btn || typeof btn.getAttribute !== "function") return;
      const mode = String(btn.getAttribute("data-go-scope") || "").trim();
      if (mode === "highlighted" && dashboardState.highlightedCourseId) {
        loadDashboardWidget({
          scopeMode: "highlighted",
          course_id: dashboardState.highlightedCourseId,
          preferHighlighted: true
        });
      } else if (mode === "aggregate") {
        loadDashboardWidget({
          scopeMode: "aggregate",
          course_id: ""
        });
      }
    });
  }

  function _bindDashboardFilterEvents() {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return;
    const progSel = doc.getElementById("dashGradeProgramFilter");
    const courseSel = doc.getElementById("dashGradeCourseFilter");

    if (progSel && !progSel._goBound && (!progSel.dataset || progSel.dataset.goBound !== "1")) {
      if (progSel.dataset) progSel.dataset.goBound = "1";
      progSel._goBound = true;
      if (typeof progSel.addEventListener === "function") {
        progSel.addEventListener("change", function () {
          const nextProg = progSel.value || "";
          if (dashboardState.scopeMode === "highlighted" && dashboardState.highlightedCourseId) {
            loadDashboardWidget({
              program: nextProg,
              highlightedCourseId: dashboardState.highlightedCourseId,
              preferHighlighted: true
            });
          } else {
            loadDashboardWidget({ program: nextProg, course_id: "", scopeMode: "aggregate" });
          }
        });
      }
    }
    if (courseSel && !courseSel._goBound && (!courseSel.dataset || courseSel.dataset.goBound !== "1")) {
      if (courseSel.dataset) courseSel.dataset.goBound = "1";
      courseSel._goBound = true;
      if (typeof courseSel.addEventListener === "function") {
        courseSel.addEventListener("change", function () {
          const val = String(courseSel.value || "");
          if (!val) {
            loadDashboardWidget({ course_id: "", scopeMode: "aggregate" });
          } else {
            loadDashboardWidget({
              course_id: val,
              scopeMode: val === dashboardState.highlightedCourseId ? "highlighted" : "single"
            });
          }
        });
      }
    }
  }

  async function loadDashboardWidget(opts) {
    const doc = getDoc();
    if (!doc || typeof doc.getElementById !== "function") return null;

    const mountEl = doc.getElementById("dashGradeOutcomesMount");
    if (!mountEl) return null;

    _bindDashboardFilterEvents();
    _bindMountScopeEvents(mountEl);

    const options = opts && typeof opts === "object" ? opts : {};
    if (options.program !== undefined) {
      dashboardState.program = String(options.program || "");
    }

    const prevHighlightedId = dashboardState.highlightedCourseId;
    const resolvedHighlight = _resolveHighlightedCourseId(options);
    dashboardState.highlightedCourseId = resolvedHighlight;
    if (resolvedHighlight && (options.highlightedCourseMeta || options.highlighted_course_meta || options.highlightedCourseLabel || options.highlighted_course_label)) {
      const hm = _findCourseMeta(resolvedHighlight, options, null);
      dashboardState.highlightedCourseMeta = hm;
      dashboardState.highlightedCourseLabel = hm.display_label;
    } else if (!resolvedHighlight) {
      dashboardState.highlightedCourseMeta = null;
      dashboardState.highlightedCourseLabel = "";
    } else if (resolvedHighlight !== prevHighlightedId) {
      const hm = _findCourseMeta(resolvedHighlight, options, null);
      dashboardState.highlightedCourseMeta = hm;
      dashboardState.highlightedCourseLabel = hm.display_label;
    }

    const hasExplicitCourseOpt = options.course_id !== undefined || options.courseId !== undefined;
    if (options.scopeMode === "aggregate") {
      dashboardState.scopeMode = "aggregate";
      dashboardState.courseId = hasExplicitCourseOpt
        ? String((options.course_id !== undefined ? options.course_id : options.courseId) || "").trim()
        : "";
    } else if (options.preferHighlighted === true || options.scopeMode === "highlighted") {
      if (resolvedHighlight) {
        dashboardState.scopeMode = "highlighted";
        dashboardState.courseId = resolvedHighlight;
      } else {
        dashboardState.scopeMode = "aggregate";
        dashboardState.courseId = "";
      }
    } else if (hasExplicitCourseOpt) {
      const explicitCid = String((options.course_id !== undefined ? options.course_id : options.courseId) || "").trim();
      dashboardState.courseId = explicitCid;
      if (!explicitCid) {
        dashboardState.scopeMode = "aggregate";
      } else if (resolvedHighlight && explicitCid === resolvedHighlight) {
        dashboardState.scopeMode = "highlighted";
      } else {
        dashboardState.scopeMode = "single";
      }
    } else if (resolvedHighlight && dashboardState.scopeMode !== "aggregate") {
      dashboardState.scopeMode = "highlighted";
      dashboardState.courseId = resolvedHighlight;
    } else if (!resolvedHighlight && !dashboardState.courseId) {
      dashboardState.scopeMode = "aggregate";
    }

    const params = new URLSearchParams();
    if (dashboardState.program) params.set("program", dashboardState.program);
    if (dashboardState.courseId) params.set("course_id", dashboardState.courseId);
    const qs = params.toString();
    const url = "/api/dashboard/grade-outcomes" + (qs ? "?" + qs : "");

    if (dashboardState.inFlightKey === url) {
      return dashboardState.lastData;
    }
    dashboardState.inFlightKey = url;

    if (!dashboardState.lastData) {
      mountEl.innerHTML = '<div class="go-empty-note">Loading grade outcomes distribution...</div>';
    }

    try {
      const fetchFn = (typeof fetch === "function") ? fetch : (root && root.fetch);
      if (typeof fetchFn !== "function") {
        throw new Error("Fetch API unavailable");
      }
      const resp = await fetchFn(url, { credentials: "same-origin" });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      const json = await resp.json();
      if (!json || json.success === false) {
        throw new Error((json && json.error) || "Failed to load grade outcomes");
      }

      const courses = Array.isArray(json.available_courses) ? json.available_courses : null;
      if (courses && dashboardState.courseId) {
        const hasCurrent = courses.some(function (c) { return String(c.id || c.course_id || "") === dashboardState.courseId; });
        if (!hasCurrent) {
          dashboardState.courseId = "";
          dashboardState.scopeMode = "aggregate";
          if (courses.length > 0 && !options._fallbackAttempted) {
            dashboardState.inFlightKey = null;
            return await loadDashboardWidget(Object.assign({}, options, {
              course_id: "",
              scopeMode: "aggregate",
              _fallbackAttempted: true
            }));
          }
        }
      }

      dashboardState.lastData = json;
      const scope = json.scope || {};

      const progWrap = doc.getElementById("dashGradeProgramFilterWrap");
      const progSel = doc.getElementById("dashGradeProgramFilter");
      if (progWrap && progWrap.style) {
        progWrap.style.display = scope.can_select_program ? "inline-flex" : "none";
      }
      if (progSel && scope.can_select_program) {
        const programs = Array.isArray(json.available_programs) ? json.available_programs : [];
        const selectedProg = scope.selected_program !== undefined && scope.selected_program !== null
          ? String(scope.selected_program)
          : dashboardState.program;
        dashboardState.program = selectedProg;
        progSel.innerHTML = `<option value="">All Programs</option>` + programs.map(function (p) {
          const code = String(p.code || "");
          const label = String(p.label || code);
          return `<option value="${escHtml(code)}">${escHtml(label)}</option>`;
        }).join("");
        progSel.value = selectedProg;
      } else if (!scope.can_select_program) {
        dashboardState.program = scope.locked_program ? String(scope.locked_program) : "";
      }

      const availList = courses || [];
      const courseSel = doc.getElementById("dashGradeCourseFilter");
      if (courseSel) {
        courseSel.innerHTML = `<option value="">All Scoped Courses (${availList.length})</option>` + availList.map(function (c) {
          const cid = String(c.id || c.course_id || "");
          const labelParts = [c.course_code || cid];
          if (c.section) labelParts.push(`(${c.section})`);
          if (c.course_title) labelParts.push(`— ${c.course_title}`);
          return `<option value="${escHtml(cid)}">${escHtml(labelParts.join(" "))}</option>`;
        }).join("");
        courseSel.value = dashboardState.courseId;
      }

      const highlightInScope = Boolean(
        dashboardState.highlightedCourseId &&
        (!courses || courses.some(function (c) {
          return String(c.id || c.course_id || "") === dashboardState.highlightedCourseId;
        }))
      );

      const hlMeta = highlightInScope ? _findCourseMeta(dashboardState.highlightedCourseId, options, json) : null;
      if (hlMeta) {
        dashboardState.highlightedCourseMeta = hlMeta;
        dashboardState.highlightedCourseLabel = hlMeta.display_label;
      }

      const isSingleCourse = Boolean(dashboardState.courseId);
      const activeMeta = isSingleCourse ? _findCourseMeta(dashboardState.courseId, options, json) : null;
      const isHighlightedActive = Boolean(
        isSingleCourse &&
        dashboardState.highlightedCourseId &&
        dashboardState.courseId === dashboardState.highlightedCourseId
      );

      const summaryObj = json.summary && typeof json.summary === "object" ? json.summary : {};
      const aggCourseCount = Number.isFinite(Number(summaryObj.courses_count))
        ? Number(summaryObj.courses_count)
        : (Array.isArray(json.courses_breakdown) && json.courses_breakdown.length > 0
          ? json.courses_breakdown.length
          : availList.length);

      const scopeBadge = doc.getElementById("dashGradeScopeBadge");
      if (scopeBadge) {
        const modeTag = isSingleCourse
          ? `📌 ${activeMeta.short_code}${activeMeta.section ? ` (${activeMeta.section})` : ""}`
          : `🌐 Aggregate (${aggCourseCount} ${aggCourseCount === 1 ? "course" : "courses"})`;
        const badgeLabel = [scope.role_badge, modeTag].filter(Boolean).join(" · ") || scope.scope_label || "Scoped View";
        scopeBadge.textContent = badgeLabel;
      }

      const scopeBanner = {
        isSingleCourse: isSingleCourse,
        isHighlightedActive: isHighlightedActive,
        showToggle: highlightInScope,
        highlightedCourseId: highlightInScope ? dashboardState.highlightedCourseId : "",
        highlightedShortCode: hlMeta ? hlMeta.short_code : "",
        courseDisplayLabel: activeMeta ? activeMeta.display_label : "",
        courseSection: activeMeta ? activeMeta.section : "",
        courseCount: aggCourseCount,
        programLabel: scope.scope_label || (dashboardState.program && dashboardState.program !== "ALL" ? dashboardState.program : "")
      };

      const drilldownContext = isSingleCourse
        ? {
            scopeKind: "single",
            scopeLabel: isHighlightedActive
              ? `Highlighted Course: ${activeMeta.display_label}${activeMeta.section ? ` (${activeMeta.section})` : ""}`
              : `Selected Course: ${activeMeta.display_label}${activeMeta.section ? ` (${activeMeta.section})` : ""}`,
            scopeSubtitle: scope.scope_label || scope.role_badge || "",
            courseLabel: activeMeta.display_label,
            showCourseColumn: false
          }
        : {
            scopeKind: "aggregate",
            scopeLabel: "Program / All Courses Aggregate",
            scopeSubtitle: `Aggregated across ${aggCourseCount} ${aggCourseCount === 1 ? "course" : "courses"}${scopeBanner.programLabel ? ` (${scopeBanner.programLabel})` : ""}`,
            showCourseColumn: true
          };

      renderSummaryAndBarChart(mountEl, json, {
        showHeader: false,
        scopeBanner: scopeBanner,
        drilldownContext: drilldownContext,
        emptyMessage: "No student grade records matched the selected scope filters."
      });
      return json;
    } catch (err) {
      mountEl.innerHTML = `<div class="go-empty-note" style="color:var(--usep-danger, #b91c1c);">Unable to load grade outcomes analytics (${escHtml(err && err.message ? err.message : "Error")}).</div>`;
      return null;
    } finally {
      if (dashboardState.inFlightKey === url) {
        dashboardState.inFlightKey = null;
      }
    }
  }

  return {
    BRACKETS: BRACKETS,
    roundAfgHalfUp: roundAfgHalfUp,
    lookupUsepGrade: lookupUsepGrade,
    normalizeSpecialStatus: normalizeSpecialStatus,
    computeFromClassRecord: computeFromClassRecord,
    isDarkTheme: isDarkTheme,
    getThemePalette: getThemePalette,
    buildBarChartSvg: buildBarChartSvg,
    renderSummaryAndBarChart: renderSummaryAndBarChart,
    renderClassRecordPanel: renderClassRecordPanel,
    openBracketStudentsModal: openBracketStudentsModal,
    closeBracketStudentsModal: closeBracketStudentsModal,
    setHighlightedCourse: setHighlightedCourse,
    getDashboardState: function () {
      return Object.assign({}, dashboardState);
    },
    _resolveHighlightedCourseId: _resolveHighlightedCourseId,
    loadDashboardWidget: loadDashboardWidget
  };
});
