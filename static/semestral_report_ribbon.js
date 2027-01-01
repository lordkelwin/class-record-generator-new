(function (global) {
  "use strict";

  var TRANSMUTED_BRACKETS = [
    "1.00", "1.25", "1.50", "1.75", "2.00",
    "2.25", "2.50", "2.75", "3.00", "5.00",
    "INC", "DRP"
  ];

  var PROGRAM_SECTION_META = [
    { id: "executive_overview", label: "Executive Overview" },
    { id: "clo_performance", label: "CLO Performance" },
    { id: "pgo_pi_evaluation", label: "PGO & PI Evaluation" },
    { id: "systemic_risks", label: "Systemic Risks" },
    { id: "longitudinal_cqi", label: "Longitudinal CQI" },
    { id: "data_transparency", label: "Data Transparency" }
  ];

  var COURSE_SECTION_META = [
    { id: "context", label: "Context & Readiness" },
    { id: "grade_summary", label: "Grade Summary" },
    { id: "clo_analysis", label: "CLO Analysis" },
    { id: "pgo_pi_contribution", label: "PGO / PI Contribution" },
    { id: "root_cause", label: "Root Cause & Evidence" },
    { id: "longitudinal_cqi", label: "Longitudinal CQI" }
  ];

  var PRIORITY_OPTIONS = [
    "Critical / Immediate",
    "High",
    "Moderate / Enhancement"
  ];

  var STATUS_OPTIONS = [
    "Planned",
    "In Progress",
    "Completed",
    "Deferred"
  ];

  // Strict light-palette colors for offscreen white-paper PDF/DOCX chart PNGs
  var PRINT_CHART_PALETTE = {
    bg: "#FFFFFF",
    surface: "#F8FAFC",
    grid: "#E2E8F0",
    axis: "#CBD5E1",
    text: "#0F172A",
    muted: "#475569",
    navy: "#1E3A8A",
    blue: "#2563EB",
    emerald: "#059669",
    amber: "#D97706",
    crimson: "#DC2626",
    gray: "#94A3B8"
  };

  var _state = {
    options: null,
    lastReport: null,
    modalEl: null,
    activeTab: "overview",
    expandedCourses: {},
    courseFilters: {
      search: "",
      yearLevel: "ALL",
      status: "ALL"
    },
    actionFilters: {
      priority: "ALL",
      level: "ALL",
      owner: "ALL",
      status: "ALL",
      sort: "priority"
    },
    editing: null, // { type: 'program'|'course'|'action'|'action_new', ... }
    regenDialogOpen: false,
    busyMessage: "",
    statusToast: null, // { kind: 'ok'|'err', text: '' }
    toastTimer: null,
    keydownBound: false,
    navListenersBound: false,
    stylesInjected: false,
    isBodyScrollLocked: false,
    previousBodyOverflow: null
  };

  function escapeHtml(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  var esc = escapeHtml;

  function getCsrfToken() {
    try {
      if (typeof document !== "undefined" && typeof document.querySelector === "function") {
        var meta = document.querySelector('meta[name="csrf-token"]');
        if (meta && typeof meta.getAttribute === "function") {
          var mc = meta.getAttribute("content");
          if (mc) return String(mc).trim();
        }
        var hidden = document.querySelector('input[name="csrf_token"], input[name="_csrf_token"]');
        if (hidden && hidden.value) {
          return String(hidden.value).trim();
        }
      }
      if (global && global.CSRF_TOKEN) {
        return String(global.CSRF_TOKEN).trim();
      }
      if (typeof document !== "undefined" && typeof document.cookie === "string" && document.cookie) {
        var m = document.cookie.match(/(?:^|;\s*)(?:csrf_token|XSRF-TOKEN)=([^;]+)/);
        if (m && m[1]) {
          return decodeURIComponent(m[1]).trim();
        }
      }
    } catch (e) {}
    return "";
  }

  function buildAuthHeaders(extra) {
    var headers = {};
    if (extra) {
      Object.keys(extra).forEach(function (k) {
        headers[k] = extra[k];
      });
    }
    var token = getCsrfToken();
    if (token) {
      headers["X-CSRF-Token"] = token;
    }
    return headers;
  }

  function toNum(v, fallback) {
    var n = Number(v);
    return isFinite(n) ? n : (fallback === undefined ? null : fallback);
  }

  function fmtPct(v, digits) {
    var n = toNum(v, null);
    if (n == null) return "—";
    return n.toFixed(digits === undefined ? 1 : digits) + "%";
  }

  function fmtPst(ts) {
    var s = String(ts == null ? "" : ts).trim();
    if (!s) return "";
    return /PST$/i.test(s) ? s : (s + " PST");
  }

  function shortLabel(text, maxLen) {
    var s = String(text == null ? "" : text).trim();
    if (!maxLen || s.length <= maxLen) return s;
    return s.slice(0, Math.max(1, maxLen - 1)) + "…";
  }

  function nl2brParagraphs(text) {
    var raw = String(text == null ? "" : text).trim();
    if (!raw) {
      return '<p class="srr-empty-note">No descriptive narrative recorded yet for this section.</p>';
    }
    var parts = raw.split(/\n{2,}/);
    return parts.map(function (p) {
      var escaped = escapeHtml(p.trim()).replace(/\n/g, "<br>");
      return "<p>" + escaped + "</p>";
    }).join("");
  }

  function safeArray(val) {
    return Array.isArray(val) ? val : [];
  }

  function safeObj(val) {
    return val && typeof val === "object" && !Array.isArray(val) ? val : {};
  }

  function getNarrativeMeta(report) {
    var r = report || {};
    var nm = safeObj(r.narrative_meta);
    var synthesisMode = String(nm.synthesis_mode || r.synthesis_mode || "Deterministic Analytical Summary");
    var revisionStatus = String(nm.revision_status || "draft").toLowerCase();
    return {
      narrative_key: nm.narrative_key || r.narrative_key || "",
      synthesis_mode: synthesisMode,
      synthesis_note: nm.synthesis_note || "",
      has_manual_edits: Boolean(nm.has_manual_edits),
      manual_edited_sections: safeArray(nm.manual_edited_sections),
      manual_edited_action_ids: safeArray(nm.manual_edited_action_ids),
      revision_status: revisionStatus === "finalized" ? "finalized" : "draft",
      edited_by_name: nm.edited_by_name || "",
      edited_by_role: nm.edited_by_role || "",
      updated_at_pst: nm.updated_at_pst || "",
      finalized_at_pst: nm.finalized_at_pst || "",
      can_edit_narrative: nm.can_edit_narrative === true
    };
  }

  function isAiMode(mode) {
    return String(mode || "").toLowerCase().indexOf("ai-enhanced") >= 0 ||
      String(mode || "").toLowerCase().indexOf("ai enhanced") >= 0;
  }

  function priorityKey(priority) {
    var low = String(priority || "").toLowerCase();
    if (low.indexOf("critical") >= 0 || low.indexOf("immediate") >= 0) return "critical";
    if (low.indexOf("high") >= 0) return "high";
    return "moderate";
  }

  function priorityRank(priority) {
    var k = priorityKey(priority);
    if (k === "critical") return 0;
    if (k === "high") return 1;
    return 2;
  }

  function statusRank(status) {
    var low = String(status || "").toLowerCase();
    if (low.indexOf("progress") >= 0) return 0;
    if (low.indexOf("plan") >= 0) return 1;
    if (low.indexOf("defer") >= 0) return 2;
    if (low.indexOf("complete") >= 0) return 3;
    return 4;
  }

  function courseStatusKey(course) {
    var raw = String((course && (course.readiness_status || course.status || "")) || "").toLowerCase();
    var gm = safeObj(course && course.grade_summary_metrics);
    var clos = safeArray(course && course.clo_items);
    if (raw.indexOf("critical") >= 0 || raw.indexOf("not met") >= 0) return "critical";
    if (raw.indexOf("needs") >= 0 || raw.indexOf("attention") >= 0 || raw.indexOf("develop") >= 0 || raw.indexOf("near") >= 0 || raw.indexOf("partial") >= 0) return "needs_attention";
    if (raw.indexOf("pending") >= 0 || raw.indexOf("incomplete") >= 0 || raw.indexOf("unassessed") >= 0) return "pending";
    if (raw.indexOf("met") >= 0 || raw.indexOf("complete") >= 0 || raw.indexOf("ready") >= 0) {
      var anyMissed = clos.some(function (c) {
        return String(c.status || "").toLowerCase().indexOf("not met") >= 0;
      });
      return anyMissed ? "needs_attention" : "target_met";
    }
    var passRate = toNum(gm.pass_rate_pct, null);
    if (passRate == null && !clos.length) return "pending";
    var hasNotMet = clos.some(function (c) { return String(c.status || "").toLowerCase().indexOf("not met") >= 0; });
    if (hasNotMet) return "critical";
    var hasNear = clos.some(function (c) {
      var cs = String(c.status || "").toLowerCase();
      return cs.indexOf("near") >= 0 || cs.indexOf("develop") >= 0;
    });
    if (hasNear) return "needs_attention";
    var hasScored = clos.some(function (c) { return toNum(c.actual_pct, null) != null; });
    return hasScored ? "target_met" : "pending";
  }

  function courseStatusLabel(key) {
    if (key === "critical") return "Critical";
    if (key === "needs_attention") return "Needs Attention";
    if (key === "target_met") return "Target Met";
    return "Pending";
  }

  function injectFallbackStyles() {
    if (_state.stylesInjected || typeof document === "undefined") return;
    if (document.getElementById("srr-inline-base-styles")) {
      _state.stylesInjected = true;
      return;
    }
    var style = document.createElement("style");
    style.id = "srr-inline-base-styles";
    style.textContent = [
      ".semestral-report-ribbon{display:flex;flex-wrap:wrap;align-items:flex-end;gap:12px;padding:14px 18px;margin-bottom:16px;border-radius:12px;border:1px solid var(--usep-border,#cbd5e1);background:var(--usep-surface-subtle,#f8fafc);color:var(--usep-text,#0f172a);box-shadow:var(--usep-shadow-sm,0 2px 8px rgba(15,23,42,.06));}",
      ".srr-ribbon-head{display:flex;flex-direction:column;gap:2px;margin-right:auto;min-width:210px;}",
      ".srr-ribbon-title{font-size:14px;font-weight:700;color:var(--usep-info-dark,#1e3a8a);display:flex;align-items:center;gap:6px;}",
      ".srr-ribbon-sub{font-size:11.5px;color:var(--usep-muted,#475569);}",
      ".srr-field{display:flex;flex-direction:column;gap:4px;min-width:136px;}",
      ".srr-field label{font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:var(--usep-muted,#475569);}",
      ".srr-select,.srr-input,.srr-textarea{padding:7px 10px;border-radius:8px;border:1px solid var(--usep-input-border,var(--usep-border,#cbd5e1));background:var(--usep-input-bg,var(--usep-surface,#ffffff));color:var(--usep-text,#0f172a);font-size:12.5px;font-family:inherit;}",
      ".srr-textarea{width:100%;min-height:110px;line-height:1.5;resize:vertical;box-sizing:border-box;}",
      ".srr-btn{padding:7px 12px;border-radius:8px;border:1px solid transparent;font-size:12px;font-weight:600;cursor:pointer;display:inline-flex;align-items:center;gap:5px;white-space:nowrap;transition:filter .15s ease,background .15s ease;}",
      ".srr-btn:hover:not(:disabled){filter:brightness(1.06);}",
      ".srr-btn:disabled{opacity:.58;cursor:not-allowed;}",
      ".srr-btn-sm{padding:4px 9px;font-size:11.5px;border-radius:6px;}",
      ".srr-btn-primary{background:var(--usep-primary,#1e3a8a);color:var(--usep-white,#ffffff);}",
      ".srr-btn-secondary{background:var(--usep-surface-subtle,#f1f5f9);color:var(--usep-text,#0f172a);border-color:var(--usep-border,#cbd5e1);}",
      ".srr-btn-pdf{background:var(--usep-danger,#b91c1c);color:var(--usep-white,#ffffff);}",
      ".srr-btn-docx{background:var(--usep-primary,#1d4ed8);color:var(--usep-white,#ffffff);}",
      ".srr-btn-xlsx{background:var(--usep-success,#047857);color:var(--usep-white,#ffffff);}",
      ".srr-btn-refresh{background:var(--usep-teal,#0f766e);color:var(--usep-white,#ffffff);}",
      ".srr-btn-danger{background:var(--usep-danger-bg,#fee2e2);color:var(--usep-danger-dark,#991b1b);border-color:var(--usep-danger-border,#fecaca);}",
      ".srr-btn-warn{background:var(--usep-warning-bg,#fef3c7);color:var(--usep-warning-dark,#92400e);border-color:var(--usep-warning-border,#fde68a);}",
      ".srr-btn-close{background:var(--usep-surface-subtle,#e2e8f0);color:var(--usep-text,#0f172a);border-color:var(--usep-border,#cbd5e1);}",
      ".srr-btn-icon-close{width:32px;height:32px;padding:0;justify-content:center;font-size:19px;line-height:1;background:var(--usep-surface-subtle,#e2e8f0);color:var(--usep-text,#0f172a);border:1px solid var(--usep-border,#cbd5e1);border-radius:8px;}",
      ".srr-body-scroll-lock{overflow:hidden !important;}",
      ".srr-modal-backdrop{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;padding:12px;z-index:10050;overflow:hidden;background:rgba(15,23,42,.62);backdrop-filter:blur(3px);}",
      ".srr-modal-dialog{width:min(1240px,96vw);max-height:90vh;max-height:90dvh;display:flex;flex-direction:column;border-radius:14px;background:var(--usep-surface,#ffffff);color:var(--usep-text,#0f172a);border:1px solid var(--usep-border,#cbd5e1);box-shadow:var(--usep-shadow-modal,0 24px 64px rgba(15,23,42,.35));overflow:hidden;position:relative;}",
      ".srr-modal-header{flex-shrink:0;padding:12px 18px;border-bottom:1px solid var(--usep-border-subtle,#e2e8f0);background:var(--usep-surface-subtle,#f8fafc);display:flex;flex-wrap:wrap;align-items:flex-start;gap:10px;justify-content:space-between;}",
      ".srr-modal-title-wrap{display:flex;flex-direction:column;gap:6px;min-width:220px;flex:1 1 320px;}",
      ".srr-modal-title{margin:0;font-size:16px;font-weight:800;line-height:1.25;color:var(--usep-text,#0f172a);}",
      ".srr-modal-meta-badges{display:flex;flex-wrap:wrap;gap:6px;align-items:center;}",
      ".srr-meta-badge{display:inline-flex;align-items:center;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;background:var(--usep-bg,#f1f5f9);color:var(--usep-text-secondary,#1e293b);border:1px solid var(--usep-border,#cbd5e1);white-space:nowrap;}",
      ".srr-meta-badge-muted{color:var(--usep-muted,#475569);}",
      ".srr-freshness-badge{display:inline-flex;align-items:center;gap:4px;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700;background:var(--usep-success-bg,#dcfce7);color:var(--usep-success-dark,#166534);border:1px solid var(--usep-success-border,#86efac);white-space:nowrap;}",
      ".srr-mode-badge{display:inline-flex;align-items:center;gap:4px;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700;white-space:nowrap;border:1px solid var(--usep-border,#cbd5e1);}",
      ".srr-mode-badge--ai{background:var(--usep-info-bg,#eff6ff);color:var(--usep-info-dark,#1e3a8a);border-color:var(--usep-info-border,#bfdbfe);}",
      ".srr-mode-badge--det{background:var(--usep-surface,#f1f5f9);color:var(--usep-text-secondary,#334155);border-color:var(--usep-border,#cbd5e1);}",
      ".srr-rev-badge{display:inline-flex;align-items:center;gap:4px;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700;background:var(--usep-warning-bg,#fef3c7);color:var(--usep-warning-dark,#92400e);border:1px solid var(--usep-warning-border,#fde68a);white-space:nowrap;}",
      ".srr-rev-badge--finalized{background:var(--usep-success-bg,#dcfce7);color:var(--usep-success-dark,#166534);border-color:var(--usep-success-border,#86efac);}",
      ".srr-modal-actions{display:flex;flex-wrap:wrap;gap:6px;align-items:center;justify-content:flex-end;flex:1 1 auto;}",
      ".srr-tabs-bar{flex-shrink:0;display:flex;flex-wrap:wrap;gap:4px;padding:8px 18px 0;border-bottom:1px solid var(--usep-border-subtle,#e2e8f0);background:var(--usep-surface-subtle,#f8fafc);overflow-x:auto;}",
      ".srr-tab-btn{padding:8px 13px;border:1px solid transparent;border-bottom:2px solid transparent;border-radius:8px 8px 0 0;background:transparent;color:var(--usep-muted,#475569);font-size:12px;font-weight:700;cursor:pointer;white-space:nowrap;}",
      ".srr-tab-btn:hover{color:var(--usep-text,#0f172a);background:var(--usep-bg,#f1f5f9);}",
      ".srr-tab-btn.active{color:var(--usep-info-dark,#1e3a8a);background:var(--usep-surface,#ffffff);border-color:var(--usep-border-subtle,#e2e8f0);border-bottom-color:var(--usep-primary,#1d4ed8);}",
      ".srr-modal-body{flex:1 1 auto;min-height:0;overflow-y:auto;overflow-x:auto;-webkit-overflow-scrolling:touch;overscroll-behavior:contain;padding:16px 18px;display:flex;flex-direction:column;gap:14px;outline:none;background:var(--usep-surface,#ffffff);color:var(--usep-text,#0f172a);}",
      ".srr-modal-footer{flex-shrink:0;padding:10px 18px;border-top:1px solid var(--usep-border-subtle,#e2e8f0);background:var(--usep-surface-subtle,#f8fafc);display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;}",
      ".srr-footer-note{font-size:11.5px;color:var(--usep-muted,#64748b);}",
      ".srr-toast{padding:8px 12px;border-radius:8px;font-size:12px;font-weight:600;border:1px solid var(--usep-success-border,#bbf7d0);background:var(--usep-success-bg,#dcfce7);color:var(--usep-success-dark,#166534);}",
      ".srr-toast--err{border-color:var(--usep-danger-border,#fecaca);background:var(--usep-danger-bg,#fee2e2);color:var(--usep-danger-dark,#991b1b);}",
      ".srr-kpi-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;}",
      ".srr-kpi-card{padding:11px 13px;border-radius:10px;border:1px solid var(--usep-border-subtle,#e2e8f0);background:var(--usep-surface-subtle,#f8fafc);}",
      ".srr-kpi-label{font-size:10.5px;font-weight:700;color:var(--usep-muted,#64748b);text-transform:uppercase;letter-spacing:.03em;}",
      ".srr-kpi-value{font-size:19px;font-weight:800;color:var(--usep-info-dark,#1e3a8a);margin-top:3px;}",
      ".srr-kpi-sub{font-size:11px;color:var(--usep-text-secondary,#475569);margin-top:2px;}",
      ".srr-svg-chart-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px;}",
      ".srr-chart-card{border:1px solid var(--usep-border-subtle,#e2e8f0);border-radius:10px;padding:12px;background:var(--usep-surface-subtle,#f8fafc);display:flex;flex-direction:column;gap:8px;}",
      ".srr-chart-title{margin:0;font-size:12.5px;font-weight:700;color:var(--usep-text,#0f172a);}",
      ".srr-chart-legend{display:flex;flex-wrap:wrap;gap:10px;font-size:10.5px;color:var(--usep-muted,#475569);}",
      ".srr-legend-dot{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:4px;vertical-align:middle;}",
      ".srr-svg-chart{width:100%;height:auto;display:block;}",
      ".srr-section{border:1px solid var(--usep-border-subtle,#e2e8f0);border-radius:10px;padding:14px;background:var(--usep-surface,#ffffff);}",
      ".srr-section h4{margin:0 0 10px 0;font-size:13.5px;font-weight:700;color:var(--usep-info-dark,#1e3a8a);border-left:4px solid var(--usep-primary,#1e3a8a);padding-left:8px;}",
      ".srr-sec-copy{font-size:12.5px;line-height:1.65;color:var(--usep-text-secondary,#334155);}",
      ".srr-sec-copy-mb{margin-bottom:8px;}",
      ".srr-grid-2{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;}",
      ".srr-outline-nav{display:flex;flex-wrap:wrap;gap:6px;align-items:center;}",
      ".srr-outline-pill{padding:5px 10px;border-radius:999px;border:1px solid var(--usep-border,#cbd5e1);background:var(--usep-surface-subtle,#f8fafc);color:var(--usep-text-secondary,#334155);font-size:11.5px;font-weight:600;cursor:pointer;}",
      ".srr-outline-pill:hover{border-color:var(--usep-primary,#1d4ed8);color:var(--usep-info-dark,#1e3a8a);}",
      ".srr-prose-section{border:1px solid var(--usep-border-subtle,#e2e8f0);border-radius:10px;padding:14px;background:var(--usep-surface,#ffffff);display:flex;flex-direction:column;gap:8px;}",
      ".srr-prose-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;}",
      ".srr-prose-head h4{margin:0;font-size:13.5px;font-weight:700;color:var(--usep-info-dark,#1e3a8a);}",
      ".srr-prose-body{font-size:12.5px;line-height:1.65;color:var(--usep-text-secondary,#334155);}",
      ".srr-prose-body p{margin:0 0 8px 0;}",
      ".srr-prose-body p:last-child{margin-bottom:0;}",
      ".srr-filter-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:10px 12px;border:1px solid var(--usep-border-subtle,#e2e8f0);border-radius:10px;background:var(--usep-surface-subtle,#f8fafc);}",
      ".srr-status-pills{display:flex;flex-wrap:wrap;gap:5px;align-items:center;}",
      ".srr-filter-pill{padding:4px 10px;border-radius:999px;border:1px solid var(--usep-border,#cbd5e1);background:var(--usep-surface,#ffffff);color:var(--usep-text-secondary,#334155);font-size:11.5px;font-weight:600;cursor:pointer;}",
      ".srr-filter-pill.active{background:var(--usep-primary,#1e3a8a);color:var(--usep-white,#ffffff);border-color:var(--usep-primary,#1e3a8a);}",
      ".srr-course-accordion{border:1px solid var(--usep-border-subtle,#e2e8f0);border-radius:10px;overflow:hidden;background:var(--usep-surface,#ffffff);}",
      ".srr-course-acc-header{width:100%;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:11px 14px;border:none;background:var(--usep-surface-subtle,#f8fafc);color:var(--usep-text,#0f172a);cursor:pointer;text-align:left;font-family:inherit;}",
      ".srr-course-acc-header:hover{background:var(--usep-bg,#f1f5f9);}",
      ".srr-course-acc-title{display:flex;flex-direction:column;gap:2px;min-width:180px;}",
      ".srr-course-acc-body{padding:14px;border-top:1px solid var(--usep-border-subtle,#e2e8f0);display:flex;flex-direction:column;gap:12px;}",
      ".srr-action-card{border:1px solid var(--usep-border-subtle,#e2e8f0);border-radius:10px;padding:13px;background:var(--usep-surface,#ffffff);display:flex;flex-direction:column;gap:10px;}",
      ".srr-action-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;}",
      ".srr-action-grid-7{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:9px;}",
      ".srr-action-field{padding:8px 10px;border-radius:8px;border:1px solid var(--usep-border-subtle,#e2e8f0);background:var(--usep-surface-subtle,#f8fafc);font-size:12px;line-height:1.5;color:var(--usep-text,#0f172a);}",
      ".srr-action-field-label{display:block;font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.03em;color:var(--usep-muted,#64748b);margin-bottom:3px;}",
      ".srr-priority-badge{display:inline-flex;align-items:center;padding:2px 8px;border-radius:999px;font-size:10.5px;font-weight:700;white-space:nowrap;border:1px solid transparent;}",
      ".srr-priority-badge--critical{background:var(--usep-danger-bg,#fee2e2);color:var(--usep-danger-dark,#991b1b);border-color:var(--usep-danger-border,#fecaca);}",
      ".srr-priority-badge--high{background:var(--usep-warning-bg,#fef3c7);color:var(--usep-warning-dark,#92400e);border-color:var(--usep-warning-border,#fde68a);}",
      ".srr-priority-badge--moderate{background:var(--usep-info-bg,#eff6ff);color:var(--usep-info-dark,#1e3a8a);border-color:var(--usep-info-border,#bfdbfe);}",
      ".srr-status-badge{display:inline-flex;align-items:center;padding:2px 8px;border-radius:999px;font-size:10.5px;font-weight:700;background:var(--usep-surface-subtle,#f1f5f9);color:var(--usep-text-secondary,#334155);border:1px solid var(--usep-border,#cbd5e1);white-space:nowrap;}",
      ".srr-edit-box{border:1px dashed var(--usep-primary,#1d4ed8);border-radius:10px;padding:12px;background:var(--usep-info-bg,#eff6ff);display:flex;flex-direction:column;gap:8px;}",
      ".srr-edit-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px;}",
      ".srr-edit-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:flex-end;}",
      ".srr-regen-backdrop{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(15,23,42,.58);z-index:20;}",
      ".srr-regen-dialog{width:min(480px,95%);border-radius:12px;padding:18px;background:var(--usep-surface,#ffffff);color:var(--usep-text,#0f172a);border:1px solid var(--usep-border,#cbd5e1);box-shadow:var(--usep-shadow-lg,0 12px 28px rgba(15,23,42,.25));display:flex;flex-direction:column;gap:12px;}",
      ".srr-table-wrap{overflow-x:auto;border:1px solid var(--usep-border-subtle,#e2e8f0);border-radius:8px;-webkit-overflow-scrolling:touch;}",
      ".srr-table-wrap-mt{margin-top:8px;}",
      ".srr-table{width:100%;border-collapse:collapse;font-size:12px;color:var(--usep-text,#0f172a);}",
      ".srr-table-wide{min-width:760px;}",
      ".srr-table th{background:var(--usep-navy-royal,#1e3a8a);color:var(--usep-white,#ffffff);font-weight:600;text-align:left;padding:7px 9px;white-space:nowrap;}",
      ".srr-table td{padding:7px 9px;border-top:1px solid var(--usep-border-subtle,#e2e8f0);vertical-align:top;}",
      ".srr-cell-center{text-align:center !important;}",
      ".srr-cell-bold{font-weight:700;}",
      ".srr-gap-val{color:var(--usep-danger,#dc2626);font-weight:700;}",
      ".srr-empty-note{font-size:12px;color:var(--usep-muted,#64748b);margin:4px 0;}",
      ".srr-empty-cell{text-align:center !important;padding:18px !important;color:var(--usep-muted,#64748b);}",
      ".srr-sub-meta{font-size:10.5px;color:var(--usep-muted,#64748b);}",
      ".srr-pending-pill{display:inline-block;padding:2px 7px;border-radius:999px;font-size:10.5px;font-weight:700;background:var(--usep-warning-bg,#fef3c7);color:var(--usep-warning-dark,#92400e);border:1px solid var(--usep-warning-border,#fcd34d);white-space:nowrap;}",
      ".srr-ok-pill{display:inline-block;padding:2px 7px;border-radius:999px;font-size:10.5px;font-weight:700;background:var(--usep-success-bg,#dcfce7);color:var(--usep-success-dark,#166534);border:1px solid var(--usep-success-border,#86efac);white-space:nowrap;}",
      ".srr-danger-pill{display:inline-block;padding:2px 7px;border-radius:999px;font-size:10.5px;font-weight:700;background:var(--usep-danger-bg,#fee2e2);color:var(--usep-danger-dark,#991b1b);border:1px solid var(--usep-danger-border,#fecaca);white-space:nowrap;}",
      ".srr-muted-pill{display:inline-block;padding:2px 7px;border-radius:999px;font-size:10.5px;font-weight:600;background:var(--usep-surface-subtle,#f1f5f9);color:var(--usep-muted,#475569);border:1px solid var(--usep-border,#cbd5e1);white-space:nowrap;}",
      ".srr-standing-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:10px;margin-top:10px;}",
      ".srr-standing-card{padding:10px 12px;border-radius:9px;border:1px solid var(--usep-border-subtle,#e2e8f0);background:var(--usep-surface-subtle,#f8fafc);}",
      ".srr-standing-label{font-size:10.5px;font-weight:700;color:var(--usep-muted,#64748b);text-transform:uppercase;letter-spacing:.03em;}",
      ".srr-standing-value{font-size:19px;font-weight:800;color:var(--usep-info-dark,#1e3a8a);margin-top:2px;}",
      ".srr-standing-card.is-warning .srr-standing-value{color:var(--usep-gold-dark,#b45309);}",
      ".srr-standing-card.is-probation .srr-standing-value{color:var(--usep-danger-dark,#991b1b);}",
      ".srr-standing-card.is-dismissal .srr-standing-value{color:var(--usep-danger,#b91c1c);}",
      ".srr-standing-card.is-good .srr-standing-value{color:var(--usep-success,#047857);}",
      "@media (max-width:600px){.srr-modal-backdrop{padding:6px;}.srr-modal-dialog{width:100vw;max-height:94dvh;border-radius:10px;}.srr-modal-header,.srr-modal-body,.srr-modal-footer{padding:10px 12px;}.srr-tabs-bar{padding:6px 10px 0;}.srr-modal-actions{justify-content:flex-start;}.srr-svg-chart-grid,.srr-action-grid-7{grid-template-columns:1fr;}}"
    ].join("\n");
    document.head.appendChild(style);
    _state.stylesInjected = true;
  }

  function statusPill(text) {
    var t = String(text == null ? "" : text).trim();
    var low = t.toLowerCase();
    if (!t) return '<span class="srr-pending-pill">Pending Submission</span>';
    if (
      low.indexOf("critical") >= 0 ||
      low.indexOf("not met") >= 0 ||
      low.indexOf("missed") >= 0
    ) {
      return '<span class="srr-danger-pill">' + escapeHtml(t) + "</span>";
    }
    if (
      low.indexOf("pending") >= 0 ||
      low.indexOf("not yet") >= 0 ||
      low.indexOf("below 80") >= 0 ||
      low.indexOf("missing") >= 0 ||
      low.indexOf("unmapped") >= 0 ||
      low.indexOf("unassessed") >= 0 ||
      low.indexOf("near") >= 0 ||
      low.indexOf("develop") >= 0
    ) {
      return '<span class="srr-pending-pill">' + escapeHtml(t) + "</span>";
    }
    if (
      low.indexOf("approved") >= 0 ||
      low.indexOf("recorded") >= 0 ||
      low.indexOf("met (") >= 0 ||
      low === "met" ||
      low.indexOf("target met") >= 0 ||
      low.indexOf("complete") >= 0 ||
      low.indexOf("ready") >= 0 ||
      low.indexOf("submitted") >= 0 ||
      /\d+\/\d+/.test(t)
    ) {
      return '<span class="srr-ok-pill">' + escapeHtml(t) + "</span>";
    }
    return '<span class="srr-muted-pill">' + escapeHtml(t) + "</span>";
  }

  function getSelectedFilters() {
    var ayEl = document.getElementById("srrAcademicYearSelect");
    var semEl = document.getElementById("srrSemesterSelect");
    var progEl = document.getElementById("srrProgramSelect");
    var opts = _state.options || {};
    return {
      academic_year: ayEl ? ayEl.value : (opts.default_academic_year || "2026-2027"),
      semester: semEl ? semEl.value : (opts.default_semester || "1st Semester"),
      program: progEl ? progEl.value : (opts.default_program || "ALL")
    };
  }

  function getReportFilters(report) {
    var f = getSelectedFilters();
    var r = report || _state.lastReport || {};
    return {
      program: r.program_code || f.program || "ALL",
      academic_year: r.academic_year || f.academic_year || "2026-2027",
      semester: r.semester || f.semester || "1st Semester"
    };
  }

  function buildExportUrl(format, filters, exportScope) {
    var f = filters || getSelectedFilters();
    var params = new URLSearchParams({
      format: String(format || "pdf").toLowerCase(),
      program: f.program || "ALL",
      academic_year: f.academic_year || "2026-2027",
      semester: f.semester || "1st Semester",
      export_scope: exportScope || "full",
      _ts: String(Date.now())
    });
    return "/api/reports/semestral-program/export?" + params.toString();
  }

  function triggerGetDownload(url) {
    var a = document.createElement("a");
    a.href = url;
    a.download = "";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }

  function extractFilenameFromDisposition(headerVal, fallbackName) {
    var s = String(headerVal || "");
    var mUtf = s.match(/filename\*=UTF-8''([^;\n]+)/i);
    if (mUtf && mUtf[1]) {
      try { return decodeURIComponent(mUtf[1]).replace(/["']/g, ""); } catch (e) {}
    }
    var m = s.match(/filename="?([^";\n]+)"?/i);
    if (m && m[1]) return m[1].trim();
    return fallbackName;
  }

  function showToast(kind, text) {
    _state.statusToast = { kind: kind || "ok", text: String(text || "") };
    if (_state.toastTimer) {
      clearTimeout(_state.toastTimer);
      _state.toastTimer = null;
    }
    updateToastBanner();
    _state.toastTimer = setTimeout(function () {
      _state.statusToast = null;
      updateToastBanner();
    }, 5000);
  }

  function updateToastBanner() {
    if (!_state.modalEl || typeof _state.modalEl.querySelector !== "function") return;
    var host = _state.modalEl.querySelector("[data-srr-toast-host]");
    if (!host) return;
    if (!_state.statusToast || !_state.statusToast.text) {
      host.innerHTML = "";
      return;
    }
    var cls = _state.statusToast.kind === "err" ? "srr-toast srr-toast--err" : "srr-toast";
    host.innerHTML = '<div class="' + cls + '" role="status">' + escapeHtml(_state.statusToast.text) + "</div>";
  }

  // ---------------------------------------------------------------------------
  // Chart Data Normalization (shared by inline SVG and light-palette Canvas PNG)
  // ---------------------------------------------------------------------------
  function getPgoChartItems(report) {
    var evalData = safeObj(report && report.pgo_pi_evaluation);
    var pgos = safeArray(evalData.pgos);
    return pgos.slice(0, 16).map(function (p, idx) {
      var code = String(p.pgo_code || p.code || p.id || ("PGO " + (idx + 1)));
      var target = toNum(p.target_pct != null ? p.target_pct : p.target, 75);
      var status = String(p.status || "");
      var low = status.toLowerCase();
      var actual = toNum(
        p.attainment_pct != null ? p.attainment_pct : (p.avg_attainment_pct != null ? p.avg_attainment_pct : p.actual_pct),
        null
      );
      var unmapped = actual == null || low.indexOf("unmapped") >= 0 || low.indexOf("pending") >= 0 || low.indexOf("unassessed") >= 0;
      var cat = "pending";
      if (!unmapped) {
        if (low.indexOf("not met") >= 0 || actual < target - 10) cat = "not_met";
        else if (low.indexOf("met") >= 0 && actual >= target) cat = "met";
        else if (actual >= target) cat = "met";
        else cat = "developing";
      }
      return {
        label: shortLabel(code, 10),
        actual: unmapped ? null : Math.max(0, Math.min(100, actual)),
        target: Math.max(0, Math.min(100, target || 75)),
        statusText: status || (unmapped ? "Unmapped / Pending" : ""),
        unmapped: unmapped,
        category: cat
      };
    });
  }

  function getCourseCloStackedItems(report) {
    var desc = safeObj(report && report.descriptive_report);
    var perCourse = safeArray(desc.per_course);
    if (perCourse.length) {
      return perCourse.slice(0, 12).map(function (c) {
        var met = 0, dev = 0, notMet = 0, pending = 0;
        var clos = safeArray(c.clo_items);
        clos.forEach(function (item) {
          var s = String(item.status || "").toLowerCase();
          var act = toNum(item.actual_pct, null);
          if (act == null || s.indexOf("pending") >= 0 || s.indexOf("unscored") >= 0 || s.indexOf("unassessed") >= 0) {
            pending++;
          } else if (s.indexOf("not met") >= 0 || s.indexOf("missed") >= 0) {
            notMet++;
          } else if (s.indexOf("near") >= 0 || s.indexOf("develop") >= 0) {
            dev++;
          } else {
            met++;
          }
        });
        var label = String(c.course_code || "Course") + (c.section ? " (" + c.section + ")" : "");
        return {
          label: shortLabel(label, 18),
          met: met,
          developing: dev,
          not_met: notMet,
          pending: pending,
          total: met + dev + notMet + pending
        };
      });
    }
    var rows = safeArray(report && report.course_rows);
    return rows.slice(0, 12).map(function (r) {
      var st = String(r.clo_status || "").toLowerCase();
      var label = String(r.course_code || "Course") + (r.section ? " (" + r.section + ")" : "");
      var isPending = st.indexOf("pending") >= 0 || !st;
      return {
        label: shortLabel(label, 18),
        met: isPending ? 0 : (st.indexOf("met") >= 0 ? 1 : 0),
        developing: 0,
        not_met: (!isPending && st.indexOf("miss") >= 0) ? 1 : 0,
        pending: isPending ? 1 : 0,
        total: 1
      };
    });
  }

  function getCoverageChartItems(report) {
    var r = report || {};
    var s1 = safeObj(r.curriculum_syllabus_compliance);
    var s2 = safeObj(r.student_acknowledgment);
    var s3 = safeObj(r.class_record_outcomes);
    var s5 = safeObj(r.clo_assessment_rollups);
    var s7 = safeObj(r.evidence_and_cqi);
    var offered = Math.max(0, toNum(s1.offered_courses, 0) || safeArray(r.course_rows).length);
    var pct = function (num, den) {
      if (!den) return 0;
      return Math.max(0, Math.min(100, (num / den) * 100));
    };
    var regOverall = safeObj(safeObj(r.data_completeness_register).overall);
    var cqiDen = (toNum(s7.cqi_plans_submitted, 0) + toNum(s7.cqi_plans_pending, 0)) || offered;
    var cloScored = toNum(s5.met_clos, 0) + toNum(s5.missed_clos, 0);
    var cloTotal = toNum(s5.total_clos, 0);

    return [
      { label: "Syllabi", pct: regOverall.syllabus_pct != null ? toNum(regOverall.syllabus_pct, 0) : pct(toNum(s1.approved_count, 0), offered) },
      { label: "MID-07 ≥80%", pct: regOverall.mid07_pct != null ? toNum(regOverall.mid07_pct, 0) : pct(toNum(s2.met_80_count, 0), toNum(s2.total_courses, 0) || offered) },
      { label: "Class Rec", pct: regOverall.class_record_pct != null ? toNum(regOverall.class_record_pct, 0) : pct(toNum(s3.recorded_courses, 0), offered) },
      { label: "CLO Report", pct: regOverall.clo_report_pct != null ? toNum(regOverall.clo_report_pct, 0) : pct(cloScored, cloTotal) },
      { label: "FA/SA Evid", pct: regOverall.fa_sa_evidence_pct != null ? toNum(regOverall.fa_sa_evidence_pct, 0) : toNum(s7.upload_completion_pct, 0) },
      { label: "CQI Plans", pct: regOverall.cqi_plan_pct != null ? toNum(regOverall.cqi_plan_pct, 0) : pct(toNum(s7.cqi_plans_submitted, 0), cqiDen) }
    ];
  }

  // ---------------------------------------------------------------------------
  // Theme-Reactive Inline SVG Charts (Zero external CDN)
  // ---------------------------------------------------------------------------
  function renderPgoAttainmentSvg(report) {
    var items = getPgoChartItems(report);
    if (!items.length) {
      return '<div class="srr-chart-card"><h5 class="srr-chart-title">PGO Attainment vs. Target</h5><div class="srr-empty-note">No PGO evaluation rows available for this term.</div></div>';
    }
    var W = 520, H = 240, padL = 42, padR = 16, padT = 20, padB = 46;
    var plotW = W - padL - padR;
    var plotH = H - padT - padB;
    var step = plotW / items.length;
    var barW = Math.min(34, Math.max(12, step * 0.62));
    var targetVal = items[0].target || 75;
    var targetY = padT + plotH * (1 - targetVal / 100);

    var gridLines = [0, 25, 50, 75, 100].map(function (v) {
      var y = padT + plotH * (1 - v / 100);
      return '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) + '" stroke="var(--usep-chart-grid,#e2e8f0)" stroke-width="1"/>' +
        '<text x="' + (padL - 6) + '" y="' + (y + 3.5).toFixed(1) + '" text-anchor="end" font-size="9.5" fill="var(--usep-chart-label,#64748b)">' + v + "%</text>";
    }).join("");

    var bars = items.map(function (it, i) {
      var cx = padL + step * i + step / 2;
      var x = cx - barW / 2;
      if (it.unmapped) {
        var my = padT + plotH - 14;
        return '<rect x="' + x.toFixed(1) + '" y="' + my.toFixed(1) + '" width="' + barW.toFixed(1) + '" height="14" rx="3" fill="var(--usep-slate-400,#94a3b8)" fill-opacity="0.45" stroke="var(--usep-slate-400,#94a3b8)" stroke-dasharray="3 2"/>' +
          '<text x="' + cx.toFixed(1) + '" y="' + (my - 4).toFixed(1) + '" text-anchor="middle" font-size="8.5" fill="var(--usep-chart-label,#64748b)">N/A</text>' +
          '<text x="' + cx.toFixed(1) + '" y="' + (H - 22) + '" text-anchor="middle" font-size="9" fill="var(--usep-chart-label,#64748b)">' + escapeHtml(it.label) + "</text>" +
          '<title>' + escapeHtml(it.label + ": " + (it.statusText || "Unmapped / Pending")) + "</title>";
      }
      var h = Math.max(2, plotH * (it.actual / 100));
      var y = padT + plotH - h;
      var fill = it.category === "met"
        ? "var(--usep-success-bright,#16a34a)"
        : (it.category === "not_met" ? "var(--usep-danger-bright,#dc2626)" : "var(--usep-warning-bright,#f59e0b)");
      return '<rect x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + barW.toFixed(1) + '" height="' + h.toFixed(1) + '" rx="3" fill="' + fill + '"/>' +
        '<text x="' + cx.toFixed(1) + '" y="' + (y - 4).toFixed(1) + '" text-anchor="middle" font-size="8.5" font-weight="700" fill="var(--usep-text,#0f172a)">' + it.actual.toFixed(0) + "%</text>" +
        '<text x="' + cx.toFixed(1) + '" y="' + (H - 22) + '" text-anchor="middle" font-size="9" fill="var(--usep-chart-label,#64748b)">' + escapeHtml(it.label) + "</text>" +
        '<title>' + escapeHtml(it.label + ": " + it.actual.toFixed(1) + "% (Target " + it.target.toFixed(0) + "%)") + "</title>";
    }).join("");

    var targetLine = '<line x1="' + padL + '" y1="' + targetY.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + targetY.toFixed(1) + '" stroke="var(--usep-primary,#1d4ed8)" stroke-width="1.5" stroke-dasharray="5 4"/>' +
      '<text x="' + (W - padR) + '" y="' + (targetY - 4).toFixed(1) + '" text-anchor="end" font-size="9" font-weight="700" fill="var(--usep-primary,#1d4ed8)">Target ' + targetVal.toFixed(0) + "%</text>";

    return [
      '<div class="srr-chart-card">',
      '  <h5 class="srr-chart-title">PGO Attainment vs. Target</h5>',
      '  <svg class="srr-svg-chart" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="PGO Attainment vs Target bar chart">' + gridLines + bars + targetLine + "</svg>",
      '  <div class="srr-chart-legend">',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-success-bright,#16a34a)"></span>Met</span>',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-warning-bright,#f59e0b)"></span>Developing</span>',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-danger-bright,#dc2626)"></span>Not Met</span>',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-slate-400,#94a3b8)"></span>Unmapped / Pending</span>',
      "  </div>",
      "</div>"
    ].join("");
  }

  function renderCourseCloStackedSvg(report) {
    var items = getCourseCloStackedItems(report);
    if (!items.length) {
      return '<div class="srr-chart-card"><h5 class="srr-chart-title">Per-Course CLO Status Breakdown</h5><div class="srr-empty-note">No course CLO records available.</div></div>';
    }
    var W = 520, rowH = 22, padL = 128, padR = 26, padT = 14, padB = 22;
    var H = Math.max(180, padT + padB + items.length * rowH);
    var plotW = W - padL - padR;

    var rowsSvg = items.map(function (it, idx) {
      var y = padT + idx * rowH;
      var total = Math.max(1, it.total);
      var xCur = padL;
      var segs = [
        { val: it.met, color: "var(--usep-success-bright,#16a34a)", name: "Met" },
        { val: it.developing, color: "var(--usep-warning-bright,#f59e0b)", name: "Developing" },
        { val: it.not_met, color: "var(--usep-danger-bright,#dc2626)", name: "Not Met" },
        { val: it.pending, color: "var(--usep-slate-400,#94a3b8)", name: "Pending" }
      ];
      var rectSvg = segs.map(function (s) {
        if (!s.val) return "";
        var w = (s.val / total) * plotW;
        var out = '<rect x="' + xCur.toFixed(1) + '" y="' + (y + 3) + '" width="' + Math.max(1.5, w).toFixed(1) + '" height="' + (rowH - 8) + '" fill="' + s.color + '">' +
          "<title>" + escapeHtml(it.label + " — " + s.name + ": " + s.val) + "</title></rect>";
        xCur += w;
        return out;
      }).join("");
      return '<text x="' + (padL - 8) + '" y="' + (y + rowH - 8) + '" text-anchor="end" font-size="9.5" fill="var(--usep-chart-label,#475569)">' + escapeHtml(it.label) + "</text>" +
        rectSvg +
        '<text x="' + (W - padR + 4) + '" y="' + (y + rowH - 8) + '" text-anchor="start" font-size="8.5" fill="var(--usep-chart-label,#64748b)">' + it.total + "</text>";
    }).join("");

    return [
      '<div class="srr-chart-card">',
      '  <h5 class="srr-chart-title">Per-Course CLO Met / Developing / Not Met / Pending</h5>',
      '  <svg class="srr-svg-chart" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Per-course CLO stacked horizontal bar chart">' + rowsSvg + "</svg>",
      '  <div class="srr-chart-legend">',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-success-bright,#16a34a)"></span>Met</span>',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-warning-bright,#f59e0b)"></span>Developing</span>',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-danger-bright,#dc2626)"></span>Not Met</span>',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-slate-400,#94a3b8)"></span>Pending</span>',
      "  </div>",
      "</div>"
    ].join("");
  }

  function renderDataCoverageSvg(report) {
    var items = getCoverageChartItems(report);
    var W = 520, H = 220, padL = 42, padR = 16, padT = 20, padB = 42;
    var plotW = W - padL - padR;
    var plotH = H - padT - padB;
    var step = plotW / Math.max(1, items.length);
    var barW = Math.min(46, Math.max(20, step * 0.58));

    var grid = [0, 25, 50, 75, 100].map(function (v) {
      var y = padT + plotH * (1 - v / 100);
      return '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) + '" stroke="var(--usep-chart-grid,#e2e8f0)" stroke-width="1"/>' +
        '<text x="' + (padL - 6) + '" y="' + (y + 3.5).toFixed(1) + '" text-anchor="end" font-size="9.5" fill="var(--usep-chart-label,#64748b)">' + v + "%</text>";
    }).join("");

    var bars = items.map(function (it, i) {
      var cx = padL + step * i + step / 2;
      var x = cx - barW / 2;
      var val = Math.max(0, Math.min(100, toNum(it.pct, 0)));
      var h = Math.max(2, plotH * (val / 100));
      var y = padT + plotH - h;
      var fill = val >= 80
        ? "var(--usep-success-bright,#16a34a)"
        : (val >= 50 ? "var(--usep-primary,#2563eb)" : "var(--usep-warning-bright,#f59e0b)");
      return '<rect x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + barW.toFixed(1) + '" height="' + h.toFixed(1) + '" rx="3" fill="' + fill + '"/>' +
        '<text x="' + cx.toFixed(1) + '" y="' + (y - 4).toFixed(1) + '" text-anchor="middle" font-size="9" font-weight="700" fill="var(--usep-text,#0f172a)">' + val.toFixed(0) + "%</text>" +
        '<text x="' + cx.toFixed(1) + '" y="' + (H - 18) + '" text-anchor="middle" font-size="9.2" fill="var(--usep-chart-label,#64748b)">' + escapeHtml(it.label) + "</text>";
    }).join("");

    return [
      '<div class="srr-chart-card">',
      '  <h5 class="srr-chart-title">Data Coverage &amp; Submission Readiness</h5>',
      '  <svg class="srr-svg-chart" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Data coverage and submission readiness bar chart">' + grid + bars + "</svg>",
      '  <div class="srr-chart-legend">',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-success-bright,#16a34a)"></span>&ge;80% Ready</span>',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-primary,#2563eb)"></span>50–79% In Progress</span>',
      '    <span><span class="srr-legend-dot" style="background:var(--usep-warning-bright,#f59e0b)"></span>&lt;50% Needs Follow-Up</span>',
      "  </div>",
      "</div>"
    ].join("");
  }

  // ---------------------------------------------------------------------------
  // Light-Palette High-DPI Offscreen Canvas PNG Renderer (for PDF & DOCX POST)
  // ---------------------------------------------------------------------------
  function makeLightCanvas(w, h) {
    if (typeof document === "undefined" || typeof document.createElement !== "function") return null;
    var canvas = document.createElement("canvas");
    if (!canvas || typeof canvas.getContext !== "function") return null;
    canvas.width = w;
    canvas.height = h;
    var ctx = canvas.getContext("2d");
    if (!ctx) return null;
    ctx.fillStyle = PRINT_CHART_PALETTE.bg;
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = PRINT_CHART_PALETTE.axis;
    ctx.lineWidth = 1;
    ctx.strokeRect(0.5, 0.5, w - 1, h - 1);
    return { canvas: canvas, ctx: ctx };
  }

  function renderPgoCanvasPng(report) {
    var pair = makeLightCanvas(1100, 480);
    if (!pair) return null;
    var ctx = pair.ctx, W = 1100, H = 480;
    var items = getPgoChartItems(report);
    var P = PRINT_CHART_PALETTE;

    ctx.fillStyle = P.navy;
    ctx.font = "bold 20px Arial, sans-serif";
    ctx.fillText("PGO Attainment vs. Target (%)", 44, 40);

    var padL = 74, padR = 36, padT = 72, padB = 96;
    var plotW = W - padL - padR, plotH = H - padT - padB;

    [0, 25, 50, 75, 100].forEach(function (v) {
      var y = padT + plotH * (1 - v / 100);
      ctx.strokeStyle = P.grid;
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.fillStyle = P.muted;
      ctx.font = "12px Arial, sans-serif";
      ctx.textAlign = "right";
      ctx.fillText(v + "%", padL - 10, y + 4);
    });
    ctx.textAlign = "left";

    if (!items.length) {
      ctx.fillStyle = P.muted;
      ctx.font = "15px Arial, sans-serif";
      ctx.fillText("No PGO evaluation records available for the selected term.", padL + 20, padT + plotH / 2);
    } else {
      var step = plotW / items.length;
      var barW = Math.min(64, Math.max(20, step * 0.6));
      var targetVal = items[0].target || 75;
      items.forEach(function (it, i) {
        var cx = padL + step * i + step / 2;
        var x = cx - barW / 2;
        if (it.unmapped) {
          ctx.fillStyle = "#CBD5E1";
          ctx.fillRect(x, padT + plotH - 22, barW, 22);
          ctx.strokeStyle = P.gray;
          ctx.strokeRect(x, padT + plotH - 22, barW, 22);
          ctx.fillStyle = P.muted;
          ctx.font = "bold 11px Arial, sans-serif";
          ctx.textAlign = "center";
          ctx.fillText("N/A", cx, padT + plotH - 28);
        } else {
          var bh = Math.max(4, plotH * (it.actual / 100));
          var y = padT + plotH - bh;
          ctx.fillStyle = it.category === "met" ? P.emerald : (it.category === "not_met" ? P.crimson : P.amber);
          ctx.fillRect(x, y, barW, bh);
          ctx.fillStyle = P.text;
          ctx.font = "bold 12px Arial, sans-serif";
          ctx.textAlign = "center";
          ctx.fillText(it.actual.toFixed(1) + "%", cx, y - 6);
        }
        ctx.fillStyle = P.text;
        ctx.font = "12px Arial, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(it.label, cx, padT + plotH + 22);
      });

      var ty = padT + plotH * (1 - targetVal / 100);
      ctx.save();
      ctx.setLineDash([8, 6]);
      ctx.strokeStyle = P.navy;
      ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(padL, ty); ctx.lineTo(W - padR, ty); ctx.stroke();
      ctx.restore();
      ctx.fillStyle = P.navy;
      ctx.font = "bold 12px Arial, sans-serif";
      ctx.textAlign = "right";
      ctx.fillText("Target " + targetVal.toFixed(0) + "%", W - padR, ty - 7);
    }

    // Legend
    var leg = [
      { c: P.emerald, t: "Met" },
      { c: P.amber, t: "Developing" },
      { c: P.crimson, t: "Not Met" },
      { c: P.gray, t: "Unmapped / Pending" }
    ];
    var lx = padL;
    ctx.textAlign = "left";
    ctx.font = "12px Arial, sans-serif";
    leg.forEach(function (l) {
      ctx.fillStyle = l.c;
      ctx.fillRect(lx, H - 36, 14, 14);
      ctx.fillStyle = P.muted;
      ctx.fillText(l.t, lx + 20, H - 24);
      lx += 145;
    });

    return pair.canvas.toDataURL("image/png", 1.0);
  }

  function renderCourseCloCanvasPng(report) {
    var pair = makeLightCanvas(1100, 480);
    if (!pair) return null;
    var ctx = pair.ctx, W = 1100, H = 480;
    var items = getCourseCloStackedItems(report);
    var P = PRINT_CHART_PALETTE;

    ctx.fillStyle = P.navy;
    ctx.font = "bold 20px Arial, sans-serif";
    ctx.fillText("Per-Course CLO Attainment Breakdown", 44, 40);

    var padL = 220, padR = 54, padT = 68, padB = 62;
    var plotW = W - padL - padR, plotH = H - padT - padB;

    if (!items.length) {
      ctx.fillStyle = P.muted;
      ctx.font = "15px Arial, sans-serif";
      ctx.fillText("No per-course CLO records available for the selected term.", padL, padT + plotH / 2);
    } else {
      var rowH = Math.min(34, plotH / items.length);
      var barH = Math.max(12, rowH - 10);
      items.forEach(function (it, idx) {
        var y = padT + idx * rowH;
        ctx.fillStyle = P.text;
        ctx.font = "12px Arial, sans-serif";
        ctx.textAlign = "right";
        ctx.fillText(it.label, padL - 12, y + barH - 2);
        var total = Math.max(1, it.total);
        var xc = padL;
        [
          { v: it.met, c: P.emerald },
          { v: it.developing, c: P.amber },
          { v: it.not_met, c: P.crimson },
          { v: it.pending, c: P.gray }
        ].forEach(function (seg) {
          if (!seg.v) return;
          var sw = (seg.v / total) * plotW;
          ctx.fillStyle = seg.c;
          ctx.fillRect(xc, y, sw, barH);
          xc += sw;
        });
        ctx.fillStyle = P.muted;
        ctx.font = "11px Arial, sans-serif";
        ctx.textAlign = "left";
        ctx.fillText(String(it.total), W - padR + 8, y + barH - 2);
      });
    }

    var leg = [
      { c: P.emerald, t: "Met" },
      { c: P.amber, t: "Developing" },
      { c: P.crimson, t: "Not Met" },
      { c: P.gray, t: "Pending" }
    ];
    var lx = padL;
    ctx.textAlign = "left";
    ctx.font = "12px Arial, sans-serif";
    leg.forEach(function (l) {
      ctx.fillStyle = l.c;
      ctx.fillRect(lx, H - 36, 14, 14);
      ctx.fillStyle = P.muted;
      ctx.fillText(l.t, lx + 20, H - 24);
      lx += 130;
    });

    return pair.canvas.toDataURL("image/png", 1.0);
  }

  function renderDataCoverageCanvasPng(report) {
    var pair = makeLightCanvas(1100, 480);
    if (!pair) return null;
    var ctx = pair.ctx, W = 1100, H = 480;
    var items = getCoverageChartItems(report);
    var P = PRINT_CHART_PALETTE;

    ctx.fillStyle = P.navy;
    ctx.font = "bold 20px Arial, sans-serif";
    ctx.fillText("Data Coverage & Submission Readiness (%)", 44, 40);

    var padL = 74, padR = 36, padT = 72, padB = 82;
    var plotW = W - padL - padR, plotH = H - padT - padB;

    [0, 25, 50, 75, 100].forEach(function (v) {
      var y = padT + plotH * (1 - v / 100);
      ctx.strokeStyle = P.grid;
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.fillStyle = P.muted;
      ctx.font = "12px Arial, sans-serif";
      ctx.textAlign = "right";
      ctx.fillText(v + "%", padL - 10, y + 4);
    });

    var step = plotW / Math.max(1, items.length);
    var barW = Math.min(82, step * 0.56);
    items.forEach(function (it, i) {
      var cx = padL + step * i + step / 2;
      var x = cx - barW / 2;
      var val = Math.max(0, Math.min(100, toNum(it.pct, 0)));
      var bh = Math.max(4, plotH * (val / 100));
      var y = padT + plotH - bh;
      ctx.fillStyle = val >= 80 ? P.emerald : (val >= 50 ? P.blue : P.amber);
      ctx.fillRect(x, y, barW, bh);
      ctx.fillStyle = P.text;
      ctx.font = "bold 13px Arial, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(val.toFixed(1) + "%", cx, y - 8);
      ctx.fillStyle = P.text;
      ctx.font = "13px Arial, sans-serif";
      ctx.fillText(it.label, cx, padT + plotH + 26);
    });

    return pair.canvas.toDataURL("image/png", 1.0);
  }

  function renderChartsToDataUrls(report) {
    var out = {};
    try {
      var pgo = renderPgoCanvasPng(report);
      if (pgo) out.pgo_attainment = pgo;
      var clo = renderCourseCloCanvasPng(report);
      if (clo) out.course_clo_stacked = clo;
      var cov = renderDataCoverageCanvasPng(report);
      if (cov) out.data_coverage = cov;
    } catch (e) {}
    return out;
  }

  function exportReportWithCharts(format, report, triggerBtn) {
    var fmt = String(format || "pdf").toLowerCase();
    var f = getReportFilters(report);
    var fallbackUrl = buildExportUrl(fmt, f, "full");
    var chartImages = renderChartsToDataUrls(report || _state.lastReport || {});
    var origText = triggerBtn ? triggerBtn.textContent : "";
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.textContent = "Exporting…";
    }
    return fetch("/api/reports/semestral-program/export", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        program_code: f.program,
        academic_year: f.academic_year,
        semester: f.semester,
        format: fmt,
        export_scope: "full",
        chart_images: chartImages
      })
    })
      .then(function (res) {
        if (!res.ok) {
          throw new Error("HTTP " + res.status);
        }
        var disp = (res.headers && typeof res.headers.get === "function")
          ? res.headers.get("Content-Disposition")
          : "";
        return res.blob().then(function (blob) {
          var fallbackName = "semestral_report_" + f.program + "." + fmt;
          var filename = extractFilenameFromDisposition(disp, fallbackName);
          var urlApi = global.URL || window.URL;
          var objUrl = urlApi.createObjectURL(blob);
          var a = document.createElement("a");
          a.href = objUrl;
          a.download = filename;
          document.body.appendChild(a);
          a.click();
          document.body.removeChild(a);
          setTimeout(function () {
            try { urlApi.revokeObjectURL(objUrl); } catch (e) {}
          }, 1500);
          showToast("ok", "Exported " + fmt.toUpperCase() + " successfully.");
        });
      })
      .catch(function () {
        triggerGetDownload(fallbackUrl);
        showToast("ok", "Downloading " + fmt.toUpperCase() + " via fallback export…");
      })
      .finally(function () {
        if (triggerBtn) {
          triggerBtn.disabled = false;
          triggerBtn.textContent = origText;
        }
      });
  }

  function exportReport(format, filters, exportScope) {
    var fmt = String(format || "pdf").toLowerCase();
    var scope = exportScope || "full";
    if (fmt === "xlsx-action-plan") {
      fmt = "xlsx";
      scope = "action_plan";
    } else if (fmt === "xlsx-full") {
      fmt = "xlsx";
      scope = "full";
    }
    var f = filters || getReportFilters(_state.lastReport);
    if ((fmt === "pdf" || fmt === "docx") && scope === "full" && _state.lastReport && typeof global.Blob !== "undefined") {
      return exportReportWithCharts(fmt, _state.lastReport, null);
    }
    triggerGetDownload(buildExportUrl(fmt, f, scope));
    return Promise.resolve();
  }

  // ---------------------------------------------------------------------------
  // Tab 1: Executive Overview & Visuals
  // ---------------------------------------------------------------------------
  function renderTabOverview(report) {
    var r = report || {};
    var s1 = safeObj(r.curriculum_syllabus_compliance);
    var s2 = safeObj(r.student_acknowledgment);
    var s3 = safeObj(r.class_record_outcomes);
    var s4 = safeObj(r.attendance_summary);
    var s5 = safeObj(r.clo_assessment_rollups);
    var s6 = safeObj(r.cdio_iga_rollups);
    var s7 = safeObj(r.evidence_and_cqi);
    var s8 = safeObj(r.student_standing_rollup);
    var mid02 = safeObj(s1.mid02_summary);
    var tb = safeObj(s3.transmuted_breakdown);
    var cdio = safeObj(s6.cdio);
    var iga = safeObj(s6.iga);
    var weakClos = safeArray(s5.recurring_weak_clos);
    var pgoEval = safeObj(r.pgo_pi_evaluation);
    var pgoSummary = safeObj(pgoEval.coverage_summary);
    var pgoAvg = toNum(pgoSummary.avg_attainment_pct != null ? pgoSummary.avg_attainment_pct : pgoEval.avg_attainment_pct, null);
    var ap = safeObj(r.action_plan);
    var apCounts = safeObj(ap.counts_by_priority);
    var critCnt = toNum(apCounts["Critical / Immediate"] != null ? apCounts["Critical / Immediate"] : apCounts.critical, 0);
    var highCnt = toNum(apCounts.High != null ? apCounts.High : apCounts.high, 0);
    var modCnt = toNum(apCounts["Moderate / Enhancement"] != null ? apCounts["Moderate / Enhancement"] : apCounts.moderate, 0);
    var enrolled = toNum(s3.total_enrolled, 0);
    var passed = toNum(s3.passed, 0);
    var passRate = enrolled > 0 ? ((passed / enrolled) * 100).toFixed(1) + "%" : "—";
    var regOverall = safeObj(safeObj(r.data_completeness_register).overall);
    var dataCovLabel = regOverall.overall_readiness_pct != null
      ? fmtPct(regOverall.overall_readiness_pct, 1)
      : fmtPct(s7.upload_completion_pct, 1);
    var approvedLoaCount = toNum(s8.approved_loa_count != null ? s8.approved_loa_count : s8.on_loa, 0);

    var kpiHtml = [
      '<div class="srr-kpi-strip">',
      '  <div class="srr-kpi-card"><div class="srr-kpi-label">Offered Courses</div><div class="srr-kpi-value">' + escapeHtml(s1.offered_courses || 0) + '</div><div class="srr-kpi-sub">Approved: ' + escapeHtml(s1.approved_count || 0) + " (" + escapeHtml(Number(s1.approved_pct || 0).toFixed(1)) + "%)</div></div>",
      '  <div class="srr-kpi-card"><div class="srr-kpi-label">Finalized Data Coverage</div><div class="srr-kpi-value">' + escapeHtml(dataCovLabel) + '</div><div class="srr-kpi-sub">Class Rec: ' + escapeHtml(s3.recorded_courses || 0) + "/" + escapeHtml(s1.offered_courses || 0) + " • Uploads: " + escapeHtml(Number(s7.upload_completion_pct || 0).toFixed(0)) + "%</div></div>",
      '  <div class="srr-kpi-card"><div class="srr-kpi-label">Avg CLO Attainment</div><div class="srr-kpi-value">' + escapeHtml(fmtPct(s5.avg_attainment_pct, 1)) + '</div><div class="srr-kpi-sub">Met: ' + escapeHtml(s5.met_clos || 0) + " / Missed: " + escapeHtml(s5.missed_clos || 0) + "</div></div>",
      '  <div class="srr-kpi-card"><div class="srr-kpi-label">Avg PGO Attainment</div><div class="srr-kpi-value">' + escapeHtml(fmtPct(pgoAvg, 1)) + '</div><div class="srr-kpi-sub">Mapped PGOs: ' + escapeHtml(safeArray(pgoEval.pgos).length - safeArray(pgoEval.unmapped_pgos).length) + " / " + escapeHtml(safeArray(pgoEval.pgos).length || 0) + "</div></div>",
      '  <div class="srr-kpi-card"><div class="srr-kpi-label">Pass Rate</div><div class="srr-kpi-value">' + escapeHtml(passRate) + '</div><div class="srr-kpi-sub">Enrolled: ' + escapeHtml(enrolled) + " | Pass: " + escapeHtml(passed) + " | Fail: " + escapeHtml(s3.failed || 0) + "</div></div>",
      '  <div class="srr-kpi-card"><div class="srr-kpi-label">Action Items</div><div class="srr-kpi-value">' + escapeHtml(critCnt + highCnt + modCnt) + '</div><div class="srr-kpi-sub">Crit: ' + escapeHtml(critCnt) + " • High: " + escapeHtml(highCnt) + " • Mod: " + escapeHtml(modCnt) + "</div></div>",
      "</div>"
    ].join("");

    var chartsHtml = [
      '<div class="srr-svg-chart-grid">',
      renderPgoAttainmentSvg(r),
      renderCourseCloStackedSvg(r),
      renderDataCoverageSvg(r),
      "</div>"
    ].join("");

    var scEntries = Object.keys(safeObj(s1.status_counts)).sort().map(function (k) {
      return escapeHtml(k.replace(/_/g, " ")) + ": <strong>" + escapeHtml(s1.status_counts[k]) + "</strong>";
    }).join(" &bull; ");
    var sec1 = '<div class="srr-section"><h4>1. Curriculum &amp; Syllabus Compliance</h4><div class="srr-sec-copy">' +
      "<strong>Avg Review Turnaround:</strong> " + (s1.avg_review_turnaround_days != null ? escapeHtml(s1.avg_review_turnaround_days + " days") : "N/A") +
      " &nbsp;|&nbsp; <strong>FM-USeP-MID-02:</strong> " + escapeHtml(mid02.completed_count || 0) + " completed / " + escapeHtml(mid02.pending_count || 0) + " pending" +
      (scEntries ? "<br><strong>Workflow Breakdown:</strong> " + scEntries : "") +
      "</div></div>";

    var sec2 = '<div class="srr-section"><h4>2. Student Acknowledgment (FM-USeP-MID-07)</h4><div class="srr-sec-copy">' +
      "<strong>Status:</strong> " + statusPill(s2.status) +
      " &nbsp;|&nbsp; <strong>Met &ge;80% Threshold:</strong> " + escapeHtml(s2.met_80_count || 0) + " of " + escapeHtml(s2.total_courses || 0) +
      " courses &nbsp;|&nbsp; <strong>Average Rate:</strong> " + escapeHtml(Number(s2.avg_pct || 0).toFixed(1)) + "%</div></div>";

    var bracketHeaders = TRANSMUTED_BRACKETS.map(function (b) { return '<th class="srr-cell-center">' + escapeHtml(b) + "</th>"; }).join("");
    var bracketCells = TRANSMUTED_BRACKETS.map(function (b) { return '<td class="srr-cell-center srr-cell-bold">' + escapeHtml(tb[b] || 0) + "</td>"; }).join("");
    var sec3 = '<div class="srr-section"><h4>3. Class Record Grade Outcomes (12-Bracket Transmuted)</h4>' +
      '<div class="srr-sec-copy srr-sec-copy-mb"><strong>Status:</strong> ' + statusPill(s3.status) +
      " &nbsp;|&nbsp; <strong>Avg AFG (Rounded):</strong> " + (s3.avg_afg_rounded != null ? escapeHtml(Number(s3.avg_afg_rounded).toFixed(2)) : "N/A") +
      " &nbsp;|&nbsp; <strong>Recorded/Pending Courses:</strong> " + escapeHtml(s3.recorded_courses || 0) + "/" + escapeHtml(s3.pending_courses || 0) + "</div>" +
      '<div class="srr-table-wrap"><table class="srr-table srr-table-wide"><thead><tr>' + bracketHeaders + "</tr></thead><tbody><tr>" + bracketCells + "</tr></tbody></table></div></div>";

    var sec4 = '<div class="srr-section"><h4>4. Attendance Summary</h4><div class="srr-sec-copy">' +
      "<strong>Status:</strong> " + statusPill(s4.status) +
      " &nbsp;|&nbsp; <strong>Recorded Courses:</strong> " + escapeHtml(s4.recorded_courses || 0) +
      " &nbsp;|&nbsp; <strong>Sessions:</strong> " + escapeHtml(s4.total_sessions || 0) +
      " &nbsp;|&nbsp; <strong>Avg Attendance:</strong> " + (s4.avg_attendance_pct != null ? escapeHtml(Number(s4.avg_attendance_pct).toFixed(1) + "%") : "N/A") + "<br>" +
      "Present: <strong>" + escapeHtml(s4.present || 0) + "</strong> &bull; Tardy: <strong>" + escapeHtml(s4.tardy || 0) +
      "</strong> &bull; Absent: <strong>" + escapeHtml(s4.absent || 0) + "</strong> &bull; No Class: <strong>" + escapeHtml(s4.no_class || 0) +
      "</strong> &bull; Make-Up Class: <strong>" + escapeHtml(s4.make_up_class || 0) + "</strong></div></div>";

    var weakTableHtml = weakClos.length
      ? '<div class="srr-table-wrap srr-table-wrap-mt"><table class="srr-table srr-table-wide"><thead><tr><th>Course</th><th>CLO</th><th>Pass %</th><th>Target %</th><th>Gap %</th><th>Weakest Assessment / Description</th></tr></thead><tbody>' +
        weakClos.slice(0, 10).map(function (w) {
          return "<tr><td>" + escapeHtml(w.course_code + (w.section ? " (" + w.section + ")" : "")) + "</td><td><strong>" + escapeHtml(w.co_id) + "</strong></td><td>" + escapeHtml(Number(w.pass_pct || 0).toFixed(1)) + "%</td><td>" + escapeHtml(Number(w.target_class_pass_pct || 75).toFixed(1)) + '%</td><td class="srr-gap-val">' + escapeHtml(Number(w.gap_pct || 0).toFixed(1)) + "%</td><td>" + escapeHtml(w.weakest_sa_label || w.description || "") + "</td></tr>";
        }).join("") +
        "</tbody></table></div>"
      : '<div class="srr-empty-note">No recurring missed CLOs recorded for the selected term.</div>';
    var sec5 = '<div class="srr-section"><h4>5. CLO Assessment Rollups</h4><div class="srr-sec-copy">' +
      "<strong>Status:</strong> " + statusPill(s5.status) +
      " &nbsp;|&nbsp; <strong>Total CLOs:</strong> " + escapeHtml(s5.total_clos || 0) +
      " &nbsp;|&nbsp; <strong>Met:</strong> " + escapeHtml(s5.met_clos || 0) +
      " &nbsp;|&nbsp; <strong>Missed:</strong> " + escapeHtml(s5.missed_clos || 0) +
      " &nbsp;|&nbsp; <strong>Unscored:</strong> " + escapeHtml(s5.unscored_clos || 0) +
      "</div>" + weakTableHtml + "</div>";

    var sec6 = '<div class="srr-section"><h4>6. CDIO Syllabus 3.0 &amp; USeP IGA Rollups</h4><div class="srr-grid-2 srr-sec-copy">' +
      "<div><strong>CDIO 3.0:</strong> " + escapeHtml(cdio.mapped_count || 0) + " standards mapped &bull; " + escapeHtml(cdio.met_count || 0) + " met &bull; Avg: <strong>" + (cdio.avg_attainment_pct != null ? escapeHtml(Number(cdio.avg_attainment_pct).toFixed(1) + "%") : "N/A") + "</strong></div>" +
      "<div><strong>USeP IGA:</strong> " + escapeHtml(iga.mapped_count || 0) + " domains mapped &bull; " + escapeHtml(iga.met_count || 0) + " met &bull; Avg: <strong>" + (iga.avg_attainment_pct != null ? escapeHtml(Number(iga.avg_attainment_pct).toFixed(1) + "%") : "N/A") + "</strong></div>" +
      "</div></div>";

    var revText = Object.keys(safeObj(s7.cqi_revisit_statuses)).map(function (k) {
      return escapeHtml(k.replace(/_/g, " ")) + ": <strong>" + escapeHtml(s7.cqi_revisit_statuses[k]) + "</strong>";
    }).join(" &bull; ");
    var sec7 = '<div class="srr-section"><h4>7. Evidence Uploads &amp; CQI Plans</h4><div class="srr-sec-copy">' +
      "<strong>Uploads:</strong> " + statusPill(s7.uploads_status) + " " + escapeHtml(s7.upload_slots_completed || 0) + "/" + escapeHtml(s7.upload_slots_total || 0) + " slots (" + escapeHtml(Number(s7.upload_completion_pct || 0).toFixed(1)) + "%, " + escapeHtml(s7.total_uploaded_files || 0) + " files)<br>" +
      "<strong>CQI Plans:</strong> " + statusPill(s7.cqi_status) + " Submitted: <strong>" + escapeHtml(s7.cqi_plans_submitted || 0) + "</strong> &bull; Pending: <strong>" + escapeHtml(s7.cqi_plans_pending || 0) + "</strong>" +
      (revText ? "<br><strong>Revisit Statuses:</strong> " + revText : "") +
      "</div></div>";

    var s8Status = s8.status || "Live (Includes Class Records & Manual TOR Entries)";
    var standingCards = [
      { label: "Total Students", value: s8.total_students || 0, cls: "" },
      { label: "Regular", value: s8.regular || 0, cls: "is-good" },
      { label: "Irregular", value: s8.irregular || 0, cls: "is-warning" },
      { label: "Good Standing", value: s8.good_standing || 0, cls: "is-good" },
      { label: "Warning", value: s8.warning || 0, cls: "is-warning" },
      { label: "Probation", value: s8.probation || 0, cls: "is-probation" },
      { label: "Dismissal / Advisement", value: s8.dismissal || 0, cls: "is-dismissal" },
      { label: "Residency Alerts", value: s8.residency_alert || 0, cls: "is-warning" },
      { label: "Approved LOA", value: approvedLoaCount, cls: "" }
    ];
    var standingGridHtml = standingCards.map(function (c) {
      return '<div class="srr-standing-card ' + c.cls + '"><div class="srr-standing-label">' + escapeHtml(c.label) + '</div><div class="srr-standing-value">' + escapeHtml(c.value) + "</div></div>";
    }).join("");
    var sec8Note = s8.includes_manual_grades === false
      ? "Derived from live Class Records."
      : "Includes live Class Records &amp; Manual / External TOR Entries.";
    var sec8 = '<div class="srr-section"><h4>8. Student Academic Standing &amp; Delinquency Rollup</h4>' +
      '<div class="srr-sec-copy"><strong>Status:</strong> ' + statusPill(s8Status) + " &nbsp;|&nbsp; " + sec8Note + "</div>" +
      '<div class="srr-standing-grid">' + standingGridHtml + "</div></div>";

    return kpiHtml + chartsHtml + sec1 + sec2 + sec3 + sec4 + sec5 + sec6 + sec7 + sec8;
  }

  // ---------------------------------------------------------------------------
  // Tab 2: Per-Program Descriptive Report
  // ---------------------------------------------------------------------------
  function getProgramSections(report) {
    var desc = safeObj(report && report.descriptive_report);
    var arr = safeArray(desc.per_program);
    if (arr.length) return arr;
    return PROGRAM_SECTION_META.map(function (m) {
      return { id: m.id, title: m.label, content: "", is_edited: false };
    });
  }

  function renderPgoPiTable(report) {
    var ev = safeObj(report && report.pgo_pi_evaluation);
    var pgos = safeArray(ev.pgos);
    var pis = safeArray(ev.pis);
    if (!pgos.length && !pis.length) {
      return '<div class="srr-section"><h4>PGO &amp; PI Evaluation Matrix</h4><div class="srr-empty-note">No PGO/PI evaluation rows generated yet for this scope.</div></div>';
    }
    var pgoRows = pgos.map(function (p) {
      var code = p.pgo_code || p.code || p.id || "—";
      var actual = toNum(p.attainment_pct != null ? p.attainment_pct : p.avg_attainment_pct, null);
      var target = toNum(p.target_pct != null ? p.target_pct : p.target, 75);
      var gap = actual != null ? (actual - target) : null;
      var contrib = p.contributing_courses_count != null ? p.contributing_courses_count : safeArray(p.contributing_courses).length;
      var st = p.status || (contrib === 0 ? "Unmapped / No Offered Courses" : (actual == null ? "Pending Submission / Unassessed" : ""));
      return "<tr>" +
        "<td><strong>" + escapeHtml(code) + "</strong></td>" +
        "<td>" + escapeHtml(p.title || p.description || p.statement || "") + "</td>" +
        '<td class="srr-cell-center">' + escapeHtml(contrib) + "</td>" +
        '<td class="srr-cell-center">' + escapeHtml(fmtPct(actual, 1)) + "</td>" +
        '<td class="srr-cell-center">' + escapeHtml(fmtPct(target, 0)) + "</td>" +
        '<td class="srr-cell-center ' + (gap != null && gap < 0 ? "srr-gap-val" : "") + '">' + (gap != null ? escapeHtml((gap >= 0 ? "+" : "") + gap.toFixed(1) + "%") : "—") + "</td>" +
        "<td>" + statusPill(st) + "</td>" +
        "<td>" + escapeHtml(p.strongest_course || "—") + " / " + escapeHtml(p.weakest_course || "—") + "</td>" +
        "</tr>";
    }).join("");

    var piHtml = "";
    if (pis.length) {
      var piRows = pis.map(function (pi) {
        var actual = toNum(pi.attainment_pct != null ? pi.attainment_pct : pi.avg_attainment_pct, null);
        var target = toNum(pi.target_pct != null ? pi.target_pct : pi.target, 75);
        var contrib = pi.contributing_courses_count != null ? pi.contributing_courses_count : safeArray(pi.contributing_courses).length;
        var st = pi.status || (contrib === 0 ? "Unmapped / No Offered Courses" : (actual == null ? "Pending Submission / Unassessed" : ""));
        return "<tr>" +
          "<td><strong>" + escapeHtml(pi.pi_code || pi.code || pi.id || "—") + "</strong></td>" +
          "<td>" + escapeHtml(pi.pgo_code || pi.parent_pgo || "—") + "</td>" +
          "<td>" + escapeHtml(pi.description || pi.statement || "") + "</td>" +
          '<td class="srr-cell-center">' + escapeHtml(contrib) + "</td>" +
          '<td class="srr-cell-center">' + escapeHtml(fmtPct(actual, 1)) + "</td>" +
          '<td class="srr-cell-center">' + escapeHtml(fmtPct(target, 0)) + "</td>" +
          "<td>" + statusPill(st) + "</td>" +
          "</tr>";
      }).join("");
      piHtml = '<h4 style="margin-top:14px;">Performance Indicator (PI) Evaluation (' + escapeHtml(pis.length) + ")</h4>" +
        '<div class="srr-table-wrap"><table class="srr-table srr-table-wide srr-pgo-table"><thead><tr><th>PI</th><th>PGO</th><th>Description</th><th class="srr-cell-center">Courses</th><th class="srr-cell-center">Actual</th><th class="srr-cell-center">Target</th><th>Status</th></tr></thead><tbody>' +
        piRows + "</tbody></table></div>";
    }

    return '<div class="srr-section"><h4>PGO-by-PGO Evaluation (' + escapeHtml(pgos.length) + ")</h4>" +
      '<div class="srr-table-wrap"><table class="srr-table srr-table-wide srr-pgo-table"><thead><tr><th>PGO</th><th>Description</th><th class="srr-cell-center">Courses</th><th class="srr-cell-center">Actual</th><th class="srr-cell-center">Target</th><th class="srr-cell-center">Gap</th><th>Status</th><th>Strongest / Weakest</th></tr></thead><tbody>' +
      (pgoRows || '<tr><td colspan="8" class="srr-empty-cell">No PGO rows available.</td></tr>') +
      "</tbody></table></div>" + piHtml + "</div>";
  }

  function renderTabProgram(report) {
    var meta = getNarrativeMeta(report);
    var sections = getProgramSections(report);
    var outline = '<div class="srr-outline-nav"><span class="srr-sub-meta">Jump to section:</span>' +
      sections.map(function (s) {
        return '<button type="button" class="srr-outline-pill" data-srr-jump="srr-prog-sec-' + escapeHtml(s.id) + '">' + escapeHtml(s.title || s.id) + "</button>";
      }).join("") + "</div>";

    var blocks = sections.map(function (s) {
      var sid = String(s.id || "");
      var isEditing = _state.editing && _state.editing.type === "program" && _state.editing.sectionId === sid;
      var editBtn = meta.can_edit_narrative && !isEditing
        ? '<button type="button" class="srr-btn srr-btn-secondary srr-btn-sm" data-srr-edit-prog="' + escapeHtml(sid) + '">Edit Section</button>'
        : "";
      var editedBadge = s.is_edited ? '<span class="srr-rev-badge">Edited</span>' : "";
      var bodyHtml = isEditing
        ? '<div class="srr-edit-box">' +
          '<label class="srr-action-field-label" for="srrEditProgTextarea">Editing: ' + escapeHtml(s.title || sid) + "</label>" +
          '<textarea id="srrEditProgTextarea" class="srr-textarea">' + escapeHtml(s.content || "") + "</textarea>" +
          '<div class="srr-edit-actions">' +
          '<button type="button" class="srr-btn srr-btn-secondary srr-btn-sm" data-srr-cancel-edit="1">Cancel</button>' +
          '<button type="button" class="srr-btn srr-btn-primary srr-btn-sm" data-srr-save-prog="' + escapeHtml(sid) + '">Save Section</button>' +
          "</div></div>"
        : '<div class="srr-prose-body">' + nl2brParagraphs(s.content) + "</div>";

      return '<div class="srr-prose-section" id="srr-prog-sec-' + escapeHtml(sid) + '">' +
        '<div class="srr-prose-head"><h4>' + escapeHtml(s.title || sid) + " " + editedBadge + "</h4>" + editBtn + "</div>" +
        bodyHtml + "</div>";
    }).join("");

    return outline + blocks + renderPgoPiTable(report);
  }

  // ---------------------------------------------------------------------------
  // Tab 3: Per-Course Descriptive Reports
  // ---------------------------------------------------------------------------
  function getCourseReports(report) {
    return safeArray(safeObj(report && report.descriptive_report).per_course);
  }

  function renderTabCourses(report) {
    var meta = getNarrativeMeta(report);
    var allCourses = getCourseReports(report);
    if (!allCourses.length) {
      return '<div class="srr-section"><h4>Per-Course Descriptive Reports</h4><div class="srr-empty-note">No per-course descriptive reports available for the selected term.</div></div>';
    }

    var yearsMap = {};
    allCourses.forEach(function (c) {
      var y = String(c.year_level || "").trim();
      if (y) yearsMap[y] = true;
    });
    var yearOpts = ['<option value="ALL">All Year Levels</option>'].concat(
      Object.keys(yearsMap).sort().map(function (y) {
        var sel = _state.courseFilters.yearLevel === y ? " selected" : "";
        return '<option value="' + escapeHtml(y) + '"' + sel + ">" + escapeHtml(y) + "</option>";
      })
    ).join("");

    var statusFilters = [
      { key: "ALL", label: "All" },
      { key: "critical", label: "Critical" },
      { key: "needs_attention", label: "Needs Attention" },
      { key: "target_met", label: "Target Met" },
      { key: "pending", label: "Pending" }
    ];
    var statusPills = statusFilters.map(function (sf) {
      var active = _state.courseFilters.status === sf.key ? " active" : "";
      return '<button type="button" class="srr-filter-pill' + active + '" data-srr-course-status="' + sf.key + '">' + escapeHtml(sf.label) + "</button>";
    }).join("");

    var searchQ = String(_state.courseFilters.search || "").trim().toLowerCase();
    var filtered = allCourses.filter(function (c) {
      if (_state.courseFilters.yearLevel !== "ALL" && String(c.year_level || "") !== _state.courseFilters.yearLevel) {
        return false;
      }
      var sk = courseStatusKey(c);
      if (_state.courseFilters.status !== "ALL" && sk !== _state.courseFilters.status) {
        return false;
      }
      if (searchQ) {
        var hay = [c.course_code, c.course_title, c.instructor, c.section].join(" ").toLowerCase();
        if (hay.indexOf(searchQ) < 0) return false;
      }
      return true;
    });

    var filterBar = '<div class="srr-filter-bar">' +
      '<input type="search" id="srrCourseSearch" class="srr-input" placeholder="Search code, title, instructor…" value="' + escapeHtml(_state.courseFilters.search) + '" style="flex:1 1 200px;">' +
      '<select id="srrCourseYearFilter" class="srr-select" aria-label="Filter by Year Level">' + yearOpts + "</select>" +
      '<div class="srr-status-pills">' + statusPills + "</div>" +
      '<button type="button" class="srr-btn srr-btn-secondary srr-btn-sm" data-srr-expand-all="1">Expand All</button>' +
      '<button type="button" class="srr-btn srr-btn-secondary srr-btn-sm" data-srr-collapse-all="1">Collapse All</button>' +
      "</div>";

    var cards = filtered.length
      ? filtered.map(function (c) {
          var ckey = String(c.course_id || (c.course_code + "__" + (c.section || "")));
          var isOpen = Boolean(_state.expandedCourses[ckey]);
          var sk = courseStatusKey(c);
          var badgeHtml = sk === "critical"
            ? '<span class="srr-danger-pill">' + escapeHtml(courseStatusLabel(sk)) + "</span>"
            : (sk === "needs_attention"
              ? '<span class="srr-pending-pill">' + escapeHtml(courseStatusLabel(sk)) + "</span>"
              : (sk === "target_met"
                ? '<span class="srr-ok-pill">' + escapeHtml(courseStatusLabel(sk)) + "</span>"
                : '<span class="srr-muted-pill">' + escapeHtml(courseStatusLabel(sk)) + "</span>"));

          var header = '<button type="button" class="srr-course-acc-header" data-srr-toggle-course="' + escapeHtml(ckey) + '" aria-expanded="' + (isOpen ? "true" : "false") + '">' +
            '<div class="srr-course-acc-title">' +
            '<strong>' + escapeHtml(c.course_code || "Course") + (c.section ? " (" + escapeHtml(c.section) + ")" : "") + " — " + escapeHtml(c.course_title || "") + "</strong>" +
            '<span class="srr-sub-meta">' + escapeHtml(c.instructor || "Unassigned") + (c.year_level ? " • " + escapeHtml(c.year_level) : "") + " • Enrolled: " + escapeHtml(c.enrolled || 0) + "</span>" +
            "</div>" +
            '<div class="srr-modal-meta-badges">' +
            '<span class="srr-meta-badge srr-meta-badge-muted">' + escapeHtml(c.data_coverage_label || "Live") + "</span>" +
            badgeHtml +
            '<span class="srr-sub-meta">' + (isOpen ? "▲" : "▼") + "</span>" +
            "</div></button>";

          if (!isOpen) {
            return '<div class="srr-course-accordion">' + header + "</div>";
          }

          var rawSubs = Array.isArray(c.subsections) ? c.subsections : [];
          var subsById = {};
          rawSubs.forEach(function (s) { if (s && s.id) subsById[s.id] = s; });
          var orderedSubs = rawSubs.length ? rawSubs : COURSE_SECTION_META.map(function (m) {
            return subsById[m.id] || { id: m.id, title: m.label, content: "", is_edited: false };
          });

          var subsHtml = orderedSubs.map(function (sub) {
            var sid = String(sub.id || "");
            var isEd = _state.editing && _state.editing.type === "course" && _state.editing.courseKey === ckey && _state.editing.sectionId === sid;
            var editBtn = meta.can_edit_narrative && !isEd
              ? '<button type="button" class="srr-btn srr-btn-secondary srr-btn-sm" data-srr-edit-course="' + escapeHtml(ckey) + '" data-srr-edit-sub="' + escapeHtml(sid) + '">Edit Narrative</button>'
              : "";
            var editedTag = sub.is_edited ? ' <span class="srr-rev-badge">Edited</span>' : "";
            var body = isEd
              ? '<div class="srr-edit-box">' +
                '<textarea id="srrEditCourseTextarea" class="srr-textarea">' + escapeHtml(sub.content || "") + "</textarea>" +
                '<div class="srr-edit-actions">' +
                '<button type="button" class="srr-btn srr-btn-secondary srr-btn-sm" data-srr-cancel-edit="1">Cancel</button>' +
                '<button type="button" class="srr-btn srr-btn-primary srr-btn-sm" data-srr-save-course="' + escapeHtml(ckey) + '" data-srr-save-sub="' + escapeHtml(sid) + '">Save Narrative</button>' +
                "</div></div>"
              : '<div class="srr-prose-body">' + nl2brParagraphs(sub.content) + "</div>";
            return '<div class="srr-prose-section"><div class="srr-prose-head"><h4>' + escapeHtml(sub.title || sid) + editedTag + "</h4>" + editBtn + "</div>" + body + "</div>";
          }).join("");

          var cloItems = safeArray(c.clo_items);
          var cloTable = cloItems.length
            ? '<div class="srr-table-wrap"><table class="srr-table srr-table-wide srr-clo-mini-table"><thead><tr><th>CLO</th><th>Statement</th><th>Aligned Tags</th><th class="srr-cell-center">Target</th><th class="srr-cell-center">Actual</th><th class="srr-cell-center">Gap</th><th>Status</th><th>FA/SA Evidence</th></tr></thead><tbody>' +
              cloItems.map(function (cl) {
                var act = toNum(cl.actual_pct, null);
                var tgt = toNum(cl.target_pct, 75);
                var gap = cl.gap_pct != null ? toNum(cl.gap_pct, null) : (act != null ? act - tgt : null);
                var tags = cl.aligned_tags || [cl.pi_tags, cl.pgo_tags, cl.iga_tags, cl.cdio_tags].filter(Boolean).join(" • ") || "—";
                var evid = cl.evidence_summary || (cl.uploaded_evidence != null ? (cl.uploaded_evidence + " uploaded") : "—");
                return "<tr>" +
                  "<td><strong>" + escapeHtml(cl.co_id || cl.id || "—") + "</strong></td>" +
                  "<td>" + escapeHtml(cl.statement || cl.description || "") + "</td>" +
                  "<td>" + escapeHtml(Array.isArray(tags) ? tags.join(", ") : tags) + "</td>" +
                  '<td class="srr-cell-center">' + escapeHtml(fmtPct(tgt, 0)) + "</td>" +
                  '<td class="srr-cell-center">' + escapeHtml(fmtPct(act, 1)) + "</td>" +
                  '<td class="srr-cell-center ' + (gap != null && gap < 0 ? "srr-gap-val" : "") + '">' + (gap != null ? escapeHtml((gap >= 0 ? "+" : "") + gap.toFixed(1) + "%") : "—") + "</td>" +
                  "<td>" + statusPill(cl.status) + "</td>" +
                  "<td>" + escapeHtml(evid) + "</td></tr>";
              }).join("") +
              "</tbody></table></div>"
            : '<div class="srr-empty-note">No CLO-level rows recorded for this course.</div>';

          var evSummary = safeObj(c.evidence_summary || c.fa_sa_evidence);
          var evStrip = '<div class="srr-sec-copy"><strong>FA/SA Evidence:</strong> ' +
            "Uploaded: <strong>" + escapeHtml(evSummary.uploaded_count != null ? evSummary.uploaded_count : (c.uploaded_evidence_count || 0)) + "</strong>" +
            " &bull; Missing: <strong>" + escapeHtml(evSummary.missing_count != null ? evSummary.missing_count : (c.missing_evidence_count || 0)) + "</strong>" +
            (evSummary.note ? " &bull; " + escapeHtml(evSummary.note) : "") + "</div>";

          return '<div class="srr-course-accordion">' + header + '<div class="srr-course-acc-body">' + evStrip + cloTable + subsHtml + "</div></div>";
        }).join("")
      : '<div class="srr-empty-note">No courses matched the current search and filters.</div>';

    return filterBar + '<div class="srr-sub-meta">Showing ' + escapeHtml(filtered.length) + " of " + escapeHtml(allCourses.length) + " courses</div>" + cards;
  }

  // ---------------------------------------------------------------------------
  // Tab 4: Action Plan (Program & Course) — 7-Field Cards + CRUD
  // ---------------------------------------------------------------------------
  function getAllActionItems(report) {
    var ap = safeObj(report && report.action_plan);
    var items = safeArray(ap.all_items);
    if (!items.length) {
      items = safeArray(ap.program_items).concat(safeArray(ap.course_items));
    }
    return items.filter(function (it) { return it && !it.deleted; });
  }

  function renderActionEditorForm(item, isNew) {
    var it = item || {};
    var prioOpts = PRIORITY_OPTIONS.map(function (p) {
      return '<option value="' + escapeHtml(p) + '"' + (it.priority === p ? " selected" : "") + ">" + escapeHtml(p) + "</option>";
    }).join("");
    var statOpts = STATUS_OPTIONS.map(function (s) {
      return '<option value="' + escapeHtml(s) + '"' + ((it.status || "Planned") === s ? " selected" : "") + ">" + escapeHtml(s) + "</option>";
    }).join("");
    var lvl = String(it.level || "program").toLowerCase() === "course" ? "course" : "program";

    return [
      '<div class="srr-edit-box">',
      '  <strong>' + (isNew ? "Add New Action Plan Item" : ("Edit Action Item: " + escapeHtml(it.outcome_ref || it.item_id || ""))) + "</strong>",
      '  <div class="srr-edit-grid">',
      '    <div><label class="srr-action-field-label">Level</label><select id="srrApLevel" class="srr-select" style="width:100%;"><option value="program"' + (lvl === "program" ? " selected" : "") + '>Program</option><option value="course"' + (lvl === "course" ? " selected" : "") + ">Course</option></select></div>",
      '    <div><label class="srr-action-field-label">Priority</label><select id="srrApPriority" class="srr-select" style="width:100%;">' + prioOpts + "</select></div>",
      '    <div><label class="srr-action-field-label">Status</label><select id="srrApStatus" class="srr-select" style="width:100%;">' + statOpts + "</select></div>",
      '    <div><label class="srr-action-field-label">Course Code (optional)</label><input id="srrApCourseCode" class="srr-input" style="width:100%;" value="' + escapeHtml(it.course_code || "") + '"></div>',
      '    <div><label class="srr-action-field-label">Outcome / CLO / PGO Ref</label><input id="srrApOutcomeRef" class="srr-input" style="width:100%;" value="' + escapeHtml(it.outcome_ref || "") + '"></div>',
      '    <div><label class="srr-action-field-label">Responsible Owner</label><input id="srrApOwner" class="srr-input" style="width:100%;" value="' + escapeHtml(it.responsible_owner || "") + '"></div>',
      '    <div><label class="srr-action-field-label">Timeline / Milestone</label><input id="srrApTimeline" class="srr-input" style="width:100%;" value="' + escapeHtml(it.timeline || "") + '"></div>',
      '    <div><label class="srr-action-field-label">Target Metric &amp; Success Indicator</label><input id="srrApTargetMetric" class="srr-input" style="width:100%;" value="' + escapeHtml(it.target_metric || "") + '"></div>',
      "  </div>",
      '  <div><label class="srr-action-field-label">Gap &amp; Evidence Citation</label><textarea id="srrApGap" class="srr-textarea" style="min-height:64px;">' + escapeHtml(it.gap_evidence || "") + "</textarea></div>",
      '  <div><label class="srr-action-field-label">Specific Concrete Actions</label><textarea id="srrApActions" class="srr-textarea" style="min-height:70px;">' + escapeHtml(it.specific_actions || "") + "</textarea></div>",
      '  <div class="srr-edit-grid">',
      '    <div><label class="srr-action-field-label">Required Resources / Artifacts</label><input id="srrApResources" class="srr-input" style="width:100%;" value="' + escapeHtml(it.required_resources || "") + '"></div>',
      '    <div><label class="srr-action-field-label">Verification &amp; Follow-Up Method</label><input id="srrApVerification" class="srr-input" style="width:100%;" value="' + escapeHtml(it.verification_method || "") + '"></div>',
      "  </div>",
      '  <div class="srr-edit-actions">',
      '    <button type="button" class="srr-btn srr-btn-secondary srr-btn-sm" data-srr-cancel-edit="1">Cancel</button>',
      '    <button type="button" class="srr-btn srr-btn-primary srr-btn-sm" data-srr-save-action="' + escapeHtml(isNew ? "__NEW__" : (it.item_id || "")) + '">Save Action Item</button>',
      "  </div>",
      "</div>"
    ].join("");
  }

  function renderTabActionPlan(report) {
    var meta = getNarrativeMeta(report);
    var allItems = getAllActionItems(report);

    var counts = { critical: 0, high: 0, moderate: 0, planned: 0, in_progress: 0, completed: 0, deferred: 0 };
    var ownerMap = {};
    allItems.forEach(function (it) {
      counts[priorityKey(it.priority)]++;
      var st = String(it.status || "Planned").toLowerCase();
      if (st.indexOf("progress") >= 0) counts.in_progress++;
      else if (st.indexOf("complete") >= 0) counts.completed++;
      else if (st.indexOf("defer") >= 0) counts.deferred++;
      else counts.planned++;
      var ow = String(it.responsible_owner || "").trim();
      if (ow) ownerMap[ow] = true;
    });

    var summaryStrip = '<div class="srr-kpi-strip">' +
      '<div class="srr-kpi-card"><div class="srr-kpi-label">Total Actions</div><div class="srr-kpi-value">' + escapeHtml(allItems.length) + '</div><div class="srr-kpi-sub">Planned: ' + escapeHtml(counts.planned) + " • Active: " + escapeHtml(counts.in_progress) + "</div></div>" +
      '<div class="srr-kpi-card"><div class="srr-kpi-label">Critical / Immediate</div><div class="srr-kpi-value">' + escapeHtml(counts.critical) + '</div><div class="srr-kpi-sub">Priority 1</div></div>' +
      '<div class="srr-kpi-card"><div class="srr-kpi-label">High Priority</div><div class="srr-kpi-value">' + escapeHtml(counts.high) + '</div><div class="srr-kpi-sub">Priority 2</div></div>' +
      '<div class="srr-kpi-card"><div class="srr-kpi-label">Moderate</div><div class="srr-kpi-value">' + escapeHtml(counts.moderate) + '</div><div class="srr-kpi-sub">Enhancement</div></div>' +
      '<div class="srr-kpi-card"><div class="srr-kpi-label">Completed</div><div class="srr-kpi-value">' + escapeHtml(counts.completed) + '</div><div class="srr-kpi-sub">Deferred: ' + escapeHtml(counts.deferred) + "</div></div>" +
      "</div>";

    var ownerOpts = ['<option value="ALL">All Owners</option>'].concat(
      Object.keys(ownerMap).sort().map(function (o) {
        return '<option value="' + escapeHtml(o) + '"' + (_state.actionFilters.owner === o ? " selected" : "") + ">" + escapeHtml(o) + "</option>";
      })
    ).join("");

    var f = _state.actionFilters;
    var addBtn = meta.can_edit_narrative
      ? '<button type="button" class="srr-btn srr-btn-primary srr-btn-sm" data-srr-add-action="1">+ Add Action Item</button>'
      : "";
    var filterBar = '<div class="srr-filter-bar">' +
      '<select id="srrApFilterPriority" class="srr-select" aria-label="Filter by Priority"><option value="ALL"' + (f.priority === "ALL" ? " selected" : "") + '>All Priorities</option><option value="critical"' + (f.priority === "critical" ? " selected" : "") + '>Critical</option><option value="high"' + (f.priority === "high" ? " selected" : "") + '>High</option><option value="moderate"' + (f.priority === "moderate" ? " selected" : "") + '>Moderate</option></select>' +
      '<select id="srrApFilterLevel" class="srr-select" aria-label="Filter by Level"><option value="ALL"' + (f.level === "ALL" ? " selected" : "") + '>All Levels</option><option value="program"' + (f.level === "program" ? " selected" : "") + '>Program</option><option value="course"' + (f.level === "course" ? " selected" : "") + '>Course</option></select>' +
      '<select id="srrApFilterOwner" class="srr-select" aria-label="Filter by Owner">' + ownerOpts + "</select>" +
      '<select id="srrApFilterStatus" class="srr-select" aria-label="Filter by Status"><option value="ALL"' + (f.status === "ALL" ? " selected" : "") + '>All Statuses</option>' +
      STATUS_OPTIONS.map(function (s) {
        return '<option value="' + escapeHtml(s) + '"' + (f.status === s ? " selected" : "") + ">" + escapeHtml(s) + "</option>";
      }).join("") + "</select>" +
      '<select id="srrApSort" class="srr-select" aria-label="Sort Action Items">' +
      '<option value="priority"' + (f.sort === "priority" ? " selected" : "") + '>Sort: Priority</option>' +
      '<option value="status"' + (f.sort === "status" ? " selected" : "") + '>Sort: Status</option>' +
      '<option value="course"' + (f.sort === "course" ? " selected" : "") + '>Sort: Course Code</option>' +
      '<option value="timeline"' + (f.sort === "timeline" ? " selected" : "") + '>Sort: Timeline</option>' +
      '<option value="owner"' + (f.sort === "owner" ? " selected" : "") + '>Sort: Owner</option>' +
      "</select>" + addBtn + "</div>";

    var newFormHtml = (_state.editing && _state.editing.type === "action_new")
      ? renderActionEditorForm({ level: "program", priority: "High", status: "Planned" }, true)
      : "";

    var filtered = allItems.filter(function (it) {
      if (f.priority !== "ALL" && priorityKey(it.priority) !== f.priority) return false;
      if (f.level !== "ALL" && String(it.level || "program").toLowerCase() !== f.level) return false;
      if (f.owner !== "ALL" && String(it.responsible_owner || "") !== f.owner) return false;
      if (f.status !== "ALL" && String(it.status || "Planned") !== f.status) return false;
      return true;
    }).sort(function (a, b) {
      if (f.sort === "status") return statusRank(a.status) - statusRank(b.status);
      if (f.sort === "course") return String(a.course_code || "ZZZ").localeCompare(String(b.course_code || "ZZZ"));
      if (f.sort === "timeline") return String(a.timeline || "").localeCompare(String(b.timeline || ""));
      if (f.sort === "owner") return String(a.responsible_owner || "").localeCompare(String(b.responsible_owner || ""));
      return priorityRank(a.priority) - priorityRank(b.priority);
    });

    var cardsHtml = filtered.length
      ? filtered.map(function (it) {
          var itemId = String(it.item_id || "");
          if (_state.editing && _state.editing.type === "action" && _state.editing.itemId === itemId) {
            return renderActionEditorForm(it, false);
          }
          var pk = priorityKey(it.priority);
          var prioBadge = '<span class="srr-priority-badge srr-priority-badge--' + pk + '">' + escapeHtml(it.priority || "Moderate / Enhancement") + "</span>";
          var lvlBadge = '<span class="srr-meta-badge">' + escapeHtml(String(it.level || "program").toUpperCase()) + "</span>";
          var courseRef = it.course_code ? '<span class="srr-meta-badge srr-meta-badge-muted">' + escapeHtml(it.course_code + (it.section ? " (" + it.section + ")" : "")) + "</span>" : "";
          var editedBadge = it.is_edited ? '<span class="srr-rev-badge">Edited</span>' : "";
          var quickControls = meta.can_edit_narrative
            ? '<select class="srr-select srr-btn-sm" data-srr-action-status="' + escapeHtml(itemId) + '" aria-label="Change status">' +
              STATUS_OPTIONS.map(function (st) {
                return '<option value="' + escapeHtml(st) + '"' + ((it.status || "Planned") === st ? " selected" : "") + ">" + escapeHtml(st) + "</option>";
              }).join("") + "</select>" +
              '<button type="button" class="srr-btn srr-btn-secondary srr-btn-sm" data-srr-edit-action="' + escapeHtml(itemId) + '">Edit</button>' +
              '<button type="button" class="srr-btn srr-btn-danger srr-btn-sm" data-srr-delete-action="' + escapeHtml(itemId) + '">Delete</button>'
            : '<span class="srr-status-badge">' + escapeHtml(it.status || "Planned") + "</span>";

          return '<div class="srr-action-card">' +
            '<div class="srr-action-head">' +
            '<div class="srr-modal-meta-badges">' + prioBadge + lvlBadge + courseRef + '<strong>' + escapeHtml(it.outcome_ref || "General") + "</strong>" + editedBadge + "</div>" +
            '<div class="srr-modal-meta-badges">' + quickControls + "</div></div>" +
            '<div class="srr-action-grid-7">' +
            '<div class="srr-action-field"><span class="srr-action-field-label">1. Gap &amp; Evidence Citation</span>' + escapeHtml(it.gap_evidence || "—") + "</div>" +
            '<div class="srr-action-field"><span class="srr-action-field-label">2. Specific Concrete Actions</span>' + escapeHtml(it.specific_actions || "—") + "</div>" +
            '<div class="srr-action-field"><span class="srr-action-field-label">3. Target Metric &amp; Success Indicator</span>' + escapeHtml(it.target_metric || "—") + "</div>" +
            '<div class="srr-action-field"><span class="srr-action-field-label">4. Responsible Owner</span>' + escapeHtml(it.responsible_owner || "—") + "</div>" +
            '<div class="srr-action-field"><span class="srr-action-field-label">5. Timeline / Milestone</span>' + escapeHtml(it.timeline || "—") + "</div>" +
            '<div class="srr-action-field"><span class="srr-action-field-label">6. Required Resources / Artifacts</span>' + escapeHtml(it.required_resources || "—") + "</div>" +
            '<div class="srr-action-field"><span class="srr-action-field-label">7. Verification &amp; Follow-Up Method</span>' + escapeHtml(it.verification_method || "—") + "</div>" +
            "</div></div>";
        }).join("")
      : '<div class="srr-empty-note">No action plan items match the current filters.</div>';

    return summaryStrip + filterBar + newFormHtml + cardsHtml;
  }

  // ---------------------------------------------------------------------------
  // Tab 5: Data Completeness & Pending Register
  // ---------------------------------------------------------------------------
  function renderTabCompleteness(report) {
    var r = report || {};
    var reg = safeObj(r.data_completeness_register);
    var rows = safeArray(reg.rows);
    if (!rows.length) {
      rows = safeArray(r.course_rows).map(function (cr) {
        return {
          course_code: cr.course_code,
          section: cr.section,
          instructor: cr.instructor,
          syllabus: cr.syllabus_status_label || cr.syllabus_status,
          mid02: cr.mid02_status,
          mid07: cr.mid07_status,
          class_record: cr.class_record_status,
          attendance: cr.attendance_status,
          clo_report: cr.clo_status,
          fa_sa_evidence: cr.uploads_status,
          cqi_plan: cr.cqi_status,
          readiness_status: cr.readiness_status || "",
          missing_items: safeArray(cr.missing_items)
        };
      });
    }
    var overall = safeObj(reg.overall);
    var s1 = safeObj(r.curriculum_syllabus_compliance);
    var overallStrip = '<div class="srr-kpi-strip">' +
      '<div class="srr-kpi-card"><div class="srr-kpi-label">Syllabus Ready</div><div class="srr-kpi-value">' + escapeHtml(overall.syllabus_label || ((s1.approved_count || 0) + " of " + (s1.offered_courses || rows.length))) + "</div></div>" +
      '<div class="srr-kpi-card"><div class="srr-kpi-label">MID-07 &ge;80%</div><div class="srr-kpi-value">' + escapeHtml(overall.mid07_label || ((safeObj(r.student_acknowledgment).met_80_count || 0) + " of " + rows.length)) + "</div></div>" +
      '<div class="srr-kpi-card"><div class="srr-kpi-label">Class Records</div><div class="srr-kpi-value">' + escapeHtml(overall.class_record_label || ((safeObj(r.class_record_outcomes).recorded_courses || 0) + " of " + rows.length)) + "</div></div>" +
      '<div class="srr-kpi-card"><div class="srr-kpi-label">CQI Plans</div><div class="srr-kpi-value">' + escapeHtml(overall.cqi_plan_label || ((safeObj(r.evidence_and_cqi).cqi_plans_submitted || 0) + " of " + rows.length)) + "</div></div>" +
      "</div>";

    var tblRows = rows.length
      ? rows.map(function (rw) {
          var miss = Array.isArray(rw.missing_items) ? rw.missing_items.join(", ") : String(rw.missing_items || "");
          return "<tr>" +
            "<td><strong>" + escapeHtml(rw.course_code || "—") + "</strong>" + (rw.section ? '<br><span class="srr-sub-meta">' + escapeHtml(rw.section) + "</span>" : "") + "</td>" +
            "<td>" + escapeHtml(rw.instructor || "Unassigned") + "</td>" +
            "<td>" + statusPill(rw.syllabus) + "</td>" +
            "<td>" + statusPill(rw.mid02) + "</td>" +
            "<td>" + statusPill(rw.mid07) + "</td>" +
            "<td>" + statusPill(rw.class_record) + "</td>" +
            "<td>" + statusPill(rw.attendance) + "</td>" +
            "<td>" + statusPill(rw.clo_report) + "</td>" +
            "<td>" + statusPill(rw.fa_sa_evidence) + "</td>" +
            "<td>" + statusPill(rw.cqi_plan) + "</td>" +
            "<td>" + escapeHtml(miss || "None") + "</td></tr>";
        }).join("")
      : '<tr><td colspan="11" class="srr-empty-cell">No offered courses matched the selected Program, Academic Year, and Semester.</td></tr>';

    var ev = safeObj(r.pgo_pi_evaluation);
    var unPgos = safeArray(ev.unmapped_pgos);
    var unPis = safeArray(ev.unmapped_pis);
    var unmappedHtml = '<div class="srr-section"><h4>Missing / Unmapped PGOs &amp; PIs</h4><div class="srr-grid-2 srr-sec-copy">' +
      "<div><strong>Unmapped / Unassessed PGOs (" + escapeHtml(unPgos.length) + "):</strong><br>" +
      (unPgos.length ? unPgos.map(function (x) { return '<span class="srr-pending-pill" style="margin:2px;">' + escapeHtml(typeof x === "string" ? x : (x.pgo_code || x.code || x.id || JSON.stringify(x))) + "</span>"; }).join(" ") : "None flagged.") +
      "</div>" +
      "<div><strong>Unmapped / Unassessed PIs (" + escapeHtml(unPis.length) + "):</strong><br>" +
      (unPis.length ? unPis.map(function (x) { return '<span class="srr-pending-pill" style="margin:2px;">' + escapeHtml(typeof x === "string" ? x : (x.pi_code || x.code || x.id || JSON.stringify(x))) + "</span>"; }).join(" ") : "None flagged.") +
      "</div></div></div>";

    return overallStrip +
      '<div class="srr-section"><h4>Per-Course Submission &amp; Readiness Register (' + escapeHtml(rows.length) + " Courses)</h4>" +
      '<div class="srr-table-wrap"><table class="srr-table srr-table-wide srr-completeness-table">' +
      "<thead><tr><th>Course / Sec</th><th>Instructor</th><th>Syllabus</th><th>MID-02</th><th>MID-07</th><th>Class Record</th><th>Attendance</th><th>CLO Report</th><th>FA/SA Evidence</th><th>CQI Plan</th><th>Missing Items</th></tr></thead>" +
      "<tbody>" + tblRows + "</tbody></table></div></div>" + unmappedHtml;
  }

  function renderActiveTabHtml(report) {
    if (_state.activeTab === "program") return renderTabProgram(report);
    if (_state.activeTab === "courses") return renderTabCourses(report);
    if (_state.activeTab === "action_plan") return renderTabActionPlan(report);
    if (_state.activeTab === "completeness") return renderTabCompleteness(report);
    return renderTabOverview(report);
  }

  function renderRegenDialogHtml(meta) {
    if (!_state.regenDialogOpen) return "";
    if (meta.has_manual_edits) {
      return [
        '<div class="srr-regen-backdrop" data-srr-regen-backdrop="1">',
        '  <div class="srr-regen-dialog" role="alertdialog" aria-modal="true" aria-labelledby="srrRegenTitle">',
        '    <h4 id="srrRegenTitle" style="margin:0;">Regenerate from Latest Data</h4>',
        '    <p class="srr-sec-copy" style="margin:0;">Manual narrative edits or action plan overrides exist for this report. Choose how to handle them during regeneration:</p>',
        '    <div class="srr-edit-actions">',
        '      <button type="button" class="srr-btn srr-btn-secondary" data-srr-regen-cancel="1">Cancel</button>',
        '      <button type="button" class="srr-btn srr-btn-warn" data-srr-regen-mode="replace_all">Replace All</button>',
        '      <button type="button" class="srr-btn srr-btn-primary" data-srr-regen-mode="preserve_edits">Preserve Edits</button>',
        "    </div>",
        "  </div>",
        "</div>"
      ].join("");
    }
    return [
      '<div class="srr-regen-backdrop" data-srr-regen-backdrop="1">',
      '  <div class="srr-regen-dialog" role="alertdialog" aria-modal="true" aria-labelledby="srrRegenTitle">',
      '    <h4 id="srrRegenTitle" style="margin:0;">Regenerate from Latest Data</h4>',
      '    <p class="srr-sec-copy" style="margin:0;">Re-consolidate live OBE data and regenerate the descriptive narrative and 7-field Action Plan (with AI synthesis when available)?</p>',
      '    <div class="srr-edit-actions">',
      '      <button type="button" class="srr-btn srr-btn-secondary" data-srr-regen-cancel="1">Cancel</button>',
      '      <button type="button" class="srr-btn srr-btn-primary" data-srr-regen-mode="replace_all">Regenerate Now</button>',
      "    </div>",
      "  </div>",
      "</div>"
    ].join("");
  }

  // ---------------------------------------------------------------------------
  // Persistence Helpers (PUT /narrative, POST /narrative/regenerate)
  // ---------------------------------------------------------------------------
  function putNarrative(payload, successMsg) {
    var report = _state.lastReport || {};
    var f = getReportFilters(report);
    var body = Object.assign({
      program_code: f.program,
      academic_year: f.academic_year,
      semester: f.semester
    }, payload || {});
    return fetch("/api/reports/semestral-program/narrative", {
      method: "PUT",
      credentials: "same-origin",
      cache: "no-store",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(body)
    })
      .then(function (res) {
        return res.json().then(function (data) {
          if (!res.ok) {
            throw new Error((data && data.error) || ("HTTP " + res.status));
          }
          return data;
        });
      })
      .then(function (updated) {
        _state.editing = null;
        showModal(updated);
        if (successMsg) showToast("ok", successMsg);
        return updated;
      })
      .catch(function (err) {
        showToast("err", "Save failed: " + (err.message || err));
        return null;
      });
  }

  function postRegenerate(mode) {
    var report = _state.lastReport || {};
    var f = getReportFilters(report);
    _state.regenDialogOpen = false;
    return fetch("/api/reports/semestral-program/narrative/regenerate", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: buildAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        program_code: f.program,
        academic_year: f.academic_year,
        semester: f.semester,
        mode: mode || "preserve_edits",
        include_ai: true
      })
    })
      .then(function (res) {
        return res.json().then(function (data) {
          if (!res.ok) {
            throw new Error((data && data.error) || ("HTTP " + res.status));
          }
          return data;
        });
      })
      .then(function (updated) {
        _state.editing = null;
        showModal(updated);
        showToast("ok", mode === "preserve_edits"
          ? "Regenerated from latest data (manual edits preserved)."
          : "Regenerated fresh report from latest data.");
        return updated;
      })
      .catch(function (err) {
        showToast("err", "Regenerate failed: " + (err.message || err));
        refreshModalContent();
        return null;
      });
  }

  function lockBodyScroll() {
    if (typeof document === "undefined" || !document.body) return;
    if (!_state.isBodyScrollLocked) {
      _state.previousBodyOverflow = (document.body.style && typeof document.body.style.overflow !== "undefined")
        ? document.body.style.overflow
        : "";
      _state.isBodyScrollLocked = true;
    }
    if (document.body.style) {
      document.body.style.overflow = "hidden";
    }
    if (document.body.classList && typeof document.body.classList.add === "function") {
      document.body.classList.add("srr-body-scroll-lock");
    }
  }

  function unlockBodyScroll() {
    if (typeof document === "undefined" || !document.body) return;
    if (_state.isBodyScrollLocked) {
      if (document.body.style) {
        document.body.style.overflow = _state.previousBodyOverflow != null ? _state.previousBodyOverflow : "";
      }
      _state.previousBodyOverflow = null;
      _state.isBodyScrollLocked = false;
    }
    if (document.body.classList && typeof document.body.classList.remove === "function") {
      document.body.classList.remove("srr-body-scroll-lock");
    }
  }

  function findAttrTarget(node, attr) {
    if (!node) return null;
    if (typeof node.closest === "function") {
      return node.closest("[" + attr + "]");
    }
    var cur = node;
    while (cur && cur.nodeType !== 9) {
      if (typeof cur.getAttribute === "function" && cur.getAttribute(attr) != null) {
        return cur;
      }
      cur = cur.parentNode;
    }
    return null;
  }

  function closeModal() {
    if (_state.modalEl && _state.modalEl.parentNode) {
      _state.modalEl.parentNode.removeChild(_state.modalEl);
    }
    if (typeof document !== "undefined" && typeof document.getElementById === "function") {
      var stray = document.getElementById("srrModalBackdrop");
      if (stray && stray.parentNode) {
        stray.parentNode.removeChild(stray);
      }
    }
    _state.modalEl = null;
    _state.editing = null;
    _state.regenDialogOpen = false;
    unlockBodyScroll();
  }

  function buildModalInnerHtml(report) {
    var programLabel = report.program_label || report.program_code || "ALL";
    var ayLabel = report.academic_year ? "A.Y. " + report.academic_year : "A.Y. —";
    var semLabel = report.semester || "Term";
    var scopePart = report.scope_label || report.scope || "OBE Scope";
    var dataAsOf = fmtPst(report.data_as_of_pst || report.generated_at_pst || "");
    var freshnessBadge = dataAsOf
      ? '<span class="srr-freshness-badge">Data As Of: ' + escapeHtml(dataAsOf) + "</span>"
      : "";
    var meta = getNarrativeMeta(report);
    var aiFlag = isAiMode(meta.synthesis_mode);
    var modeBadge = '<span class="srr-mode-badge ' + (aiFlag ? "srr-mode-badge--ai" : "srr-mode-badge--det") + '" title="' + escapeHtml(meta.synthesis_note || "") + '">' +
      escapeHtml(aiFlag ? "AI-Enhanced Synthesis" : "Deterministic Analytical Summary") + "</span>";
    var revText = meta.revision_status === "finalized" ? "Finalized" : "Draft";
    if (meta.edited_by_name && meta.updated_at_pst) {
      revText += " • Edited by " + meta.edited_by_name + " at " + fmtPst(meta.updated_at_pst);
    } else if (meta.has_manual_edits && meta.updated_at_pst) {
      revText += " • Edited " + fmtPst(meta.updated_at_pst);
    }
    var revBadge = '<span class="srr-rev-badge' + (meta.revision_status === "finalized" ? " srr-rev-badge--finalized" : "") + '">' + escapeHtml(revText) + "</span>";

    var editActions = meta.can_edit_narrative
      ? '<button type="button" class="srr-btn srr-btn-warn" data-srr-regen="1">Regenerate from Latest Data</button>' +
        '<button type="button" class="srr-btn srr-btn-secondary" data-srr-save-status="draft">Save Draft</button>' +
        '<button type="button" class="srr-btn srr-btn-primary" data-srr-save-status="finalized">Mark Finalized</button>'
      : "";

    var tabs = [
      { id: "overview", label: "Executive Overview & Visuals" },
      { id: "program", label: "Per-Program Descriptive Report" },
      { id: "courses", label: "Per-Course Descriptive Reports" },
      { id: "action_plan", label: "Action Plan (Program & Course)" },
      { id: "completeness", label: "Data Completeness & Pending Register" }
    ];
    var tabsHtml = tabs.map(function (t) {
      var active = _state.activeTab === t.id ? " active" : "";
      return '<button type="button" role="tab" aria-selected="' + (_state.activeTab === t.id ? "true" : "false") + '" class="srr-tab-btn' + active + '" data-srr-tab="' + t.id + '">' + escapeHtml(t.label) + "</button>";
    }).join("");

    var footerFreshness = dataAsOf ? (" • Data As Of: " + escapeHtml(dataAsOf)) : "";

    return [
      '<div id="srrPreviewModal" class="srr-modal-dialog">',
      '  <div class="srr-modal-header">',
      '    <div class="srr-modal-title-wrap">',
      '      <h3 id="srrModalTitle" class="srr-modal-title">Semestral Report — ' + escapeHtml(programLabel) + "</h3>",
      '      <div class="srr-modal-meta-badges">',
      '        <span class="srr-meta-badge">' + escapeHtml(ayLabel) + "</span>",
      '        <span class="srr-meta-badge">' + escapeHtml(semLabel) + "</span>",
      '        <span class="srr-meta-badge">' + escapeHtml(programLabel) + "</span>",
      '        <span class="srr-meta-badge srr-meta-badge-muted">' + escapeHtml(scopePart) + "</span>",
      "        " + freshnessBadge,
      "        " + modeBadge,
      "        " + revBadge,
      "      </div>",
      "    </div>",
      '    <div class="srr-modal-actions">',
      '      <button type="button" class="srr-btn srr-btn-refresh" data-srr-refresh="1">↻ Refresh Latest Data</button>',
      editActions,
      '      <button type="button" class="srr-btn srr-btn-pdf" data-srr-export="pdf">Export Full Report PDF</button>',
      '      <button type="button" class="srr-btn srr-btn-docx" data-srr-export="docx">Export Word (.docx)</button>',
      '      <button type="button" class="srr-btn srr-btn-xlsx" data-srr-export="xlsx-action-plan">Export Action Plan (.xlsx)</button>',
      '      <button type="button" class="srr-btn srr-btn-xlsx" data-srr-export="xlsx-full">Export Full Workbook (.xlsx)</button>',
      '      <button type="button" class="srr-btn srr-btn-icon-close" data-srr-close="1" aria-label="Close Semestral Report">&times;</button>',
      "    </div>",
      "  </div>",
      '  <div class="srr-tabs-bar" role="tablist" aria-label="Semestral Report Sections">' + tabsHtml + "</div>",
      '  <div class="srr-modal-body" tabindex="0">',
      '    <div data-srr-toast-host="1"></div>',
      renderActiveTabHtml(report),
      "  </div>",
      '  <div class="srr-modal-footer">',
      '    <span class="srr-footer-note">Live OBE consolidation snapshot' + footerFreshness + " • Scrollable preview</span>",
      '    <button type="button" class="srr-btn srr-btn-close" data-srr-close="1">Close</button>',
      "  </div>",
      renderRegenDialogHtml(meta),
      "</div>"
    ].join("");
  }

  function refreshModalContent() {
    if (!_state.modalEl || !_state.lastReport) return;
    _state.modalEl.innerHTML = buildModalInnerHtml(_state.lastReport);
    updateToastBanner();
  }

  function bindModalEvents(backdrop) {
    backdrop.addEventListener("click", function (ev) {
      var report = _state.lastReport || {};
      if (ev.target === backdrop) {
        closeModal();
        return;
      }
      var closeTarget = findAttrTarget(ev.target, "data-srr-close");
      if (closeTarget && closeTarget.getAttribute("data-srr-close") === "1") {
        closeModal();
        return;
      }
      var tabTarget = findAttrTarget(ev.target, "data-srr-tab");
      if (tabTarget) {
        _state.activeTab = tabTarget.getAttribute("data-srr-tab") || "overview";
        _state.editing = null;
        refreshModalContent();
        return;
      }
      var jumpTarget = findAttrTarget(ev.target, "data-srr-jump");
      if (jumpTarget && typeof document.getElementById === "function") {
        var el = document.getElementById(jumpTarget.getAttribute("data-srr-jump"));
        if (el && typeof el.scrollIntoView === "function") {
          el.scrollIntoView({ behavior: "smooth", block: "start" });
        }
        return;
      }
      var refreshTarget = findAttrTarget(ev.target, "data-srr-refresh");
      if (refreshTarget && refreshTarget.getAttribute("data-srr-refresh") === "1") {
        if (refreshTarget.disabled) return;
        var origRefreshText = refreshTarget.textContent;
        refreshTarget.disabled = true;
        refreshTarget.textContent = "Refreshing…";
        var rf = getReportFilters(report);
        var rParams = new URLSearchParams({
          program: rf.program,
          academic_year: rf.academic_year,
          semester: rf.semester,
          _ts: String(Date.now())
        });
        fetch("/api/reports/semestral-program?" + rParams.toString(), {
          credentials: "same-origin",
          cache: "no-store"
        })
          .then(function (res) {
            return res.json().then(function (body) {
              if (!res.ok) throw new Error((body && body.error) || ("HTTP " + res.status));
              return body;
            });
          })
          .then(function (freshReport) {
            showModal(freshReport);
            showToast("ok", "Refreshed from latest live data.");
          })
          .catch(function (err) {
            refreshTarget.disabled = false;
            refreshTarget.textContent = origRefreshText || "↻ Refresh Latest Data";
            showToast("err", "Unable to refresh: " + (err.message || err));
          });
        return;
      }
      var exportTarget = findAttrTarget(ev.target, "data-srr-export");
      if (exportTarget) {
        var expFmt = exportTarget.getAttribute("data-srr-export");
        var f = getReportFilters(report);
        if (expFmt === "pdf" || expFmt === "docx") {
          exportReportWithCharts(expFmt, report, exportTarget);
        } else if (expFmt === "xlsx-action-plan") {
          triggerGetDownload(buildExportUrl("xlsx", f, "action_plan"));
        } else if (expFmt === "xlsx-full" || expFmt === "xlsx") {
          triggerGetDownload(buildExportUrl("xlsx", f, "full"));
        }
        return;
      }
      var regenOpen = findAttrTarget(ev.target, "data-srr-regen");
      if (regenOpen) {
        _state.regenDialogOpen = true;
        refreshModalContent();
        return;
      }
      var regenCancel = findAttrTarget(ev.target, "data-srr-regen-cancel");
      if (regenCancel) {
        _state.regenDialogOpen = false;
        refreshModalContent();
        return;
      }
      var regenMode = findAttrTarget(ev.target, "data-srr-regen-mode");
      if (regenMode) {
        postRegenerate(regenMode.getAttribute("data-srr-regen-mode") || "preserve_edits");
        return;
      }
      var saveRev = findAttrTarget(ev.target, "data-srr-save-status");
      if (saveRev) {
        var targetStatus = saveRev.getAttribute("data-srr-save-status") || "draft";
        putNarrative(
          { revision_status: targetStatus },
          targetStatus === "finalized" ? "Report marked as Finalized." : "Draft saved."
        );
        return;
      }
      var cancelEdit = findAttrTarget(ev.target, "data-srr-cancel-edit");
      if (cancelEdit) {
        _state.editing = null;
        refreshModalContent();
        return;
      }
      var editProg = findAttrTarget(ev.target, "data-srr-edit-prog");
      if (editProg) {
        _state.editing = { type: "program", sectionId: editProg.getAttribute("data-srr-edit-prog") };
        refreshModalContent();
        return;
      }
      var saveProg = findAttrTarget(ev.target, "data-srr-save-prog");
      if (saveProg) {
        var psid = saveProg.getAttribute("data-srr-save-prog");
        var pta = document.getElementById("srrEditProgTextarea");
        var pOv = {};
        pOv[psid] = pta ? pta.value : "";
        putNarrative(
          { per_program_overrides: pOv, manual_edited_sections: ["program:" + psid] },
          "Program section saved."
        );
        return;
      }
      var toggleCourse = findAttrTarget(ev.target, "data-srr-toggle-course");
      if (toggleCourse) {
        var ck = toggleCourse.getAttribute("data-srr-toggle-course");
        _state.expandedCourses[ck] = !_state.expandedCourses[ck];
        refreshModalContent();
        return;
      }
      if (findAttrTarget(ev.target, "data-srr-expand-all")) {
        getCourseReports(report).forEach(function (c) {
          var k = String(c.course_id || (c.course_code + "__" + (c.section || "")));
          _state.expandedCourses[k] = true;
        });
        refreshModalContent();
        return;
      }
      if (findAttrTarget(ev.target, "data-srr-collapse-all")) {
        _state.expandedCourses = {};
        refreshModalContent();
        return;
      }
      var courseStatusBtn = findAttrTarget(ev.target, "data-srr-course-status");
      if (courseStatusBtn) {
        _state.courseFilters.status = courseStatusBtn.getAttribute("data-srr-course-status") || "ALL";
        refreshModalContent();
        return;
      }
      var editCourse = findAttrTarget(ev.target, "data-srr-edit-course");
      if (editCourse) {
        _state.editing = {
          type: "course",
          courseKey: editCourse.getAttribute("data-srr-edit-course"),
          sectionId: editCourse.getAttribute("data-srr-edit-sub")
        };
        refreshModalContent();
        return;
      }
      var saveCourse = findAttrTarget(ev.target, "data-srr-save-course");
      if (saveCourse) {
        var ckey = saveCourse.getAttribute("data-srr-save-course");
        var csub = saveCourse.getAttribute("data-srr-save-sub");
        var cta = document.getElementById("srrEditCourseTextarea");
        var cOv = {};
        cOv[ckey] = {};
        cOv[ckey][csub] = cta ? cta.value : "";
        putNarrative(
          { per_course_overrides: cOv, manual_edited_sections: ["course:" + ckey + ":" + csub] },
          "Course narrative saved."
        );
        return;
      }
      if (findAttrTarget(ev.target, "data-srr-add-action")) {
        _state.editing = { type: "action_new" };
        refreshModalContent();
        return;
      }
      var editAction = findAttrTarget(ev.target, "data-srr-edit-action");
      if (editAction) {
        _state.editing = { type: "action", itemId: editAction.getAttribute("data-srr-edit-action") };
        refreshModalContent();
        return;
      }
      var delAction = findAttrTarget(ev.target, "data-srr-delete-action");
      if (delAction) {
        var delId = delAction.getAttribute("data-srr-delete-action");
        var dOv = {};
        dOv[delId] = { item_id: delId, deleted: true };
        putNarrative({ action_plan_overrides: dOv, manual_edited_action_ids: [delId] }, "Action item removed.");
        return;
      }
      var saveAction = findAttrTarget(ev.target, "data-srr-save-action");
      if (saveAction) {
        var aid = saveAction.getAttribute("data-srr-save-action");
        var isNew = aid === "__NEW__";
        var finalId = isNew ? ("custom_" + Date.now()) : aid;
        var val = function (id) {
          var el = document.getElementById(id);
          return el ? String(el.value || "").trim() : "";
        };
        var itemObj = {
          item_id: finalId,
          level: val("srrApLevel") || "program",
          priority: val("srrApPriority") || "High",
          status: val("srrApStatus") || "Planned",
          course_code: val("srrApCourseCode"),
          outcome_ref: val("srrApOutcomeRef"),
          responsible_owner: val("srrApOwner"),
          timeline: val("srrApTimeline"),
          target_metric: val("srrApTargetMetric"),
          gap_evidence: val("srrApGap"),
          specific_actions: val("srrApActions"),
          required_resources: val("srrApResources"),
          verification_method: val("srrApVerification"),
          is_custom: isNew ? true : undefined,
          is_edited: true
        };
        var aOv = {};
        aOv[finalId] = itemObj;
        putNarrative(
          { action_plan_overrides: aOv, manual_edited_action_ids: [finalId] },
          isNew ? "Action item added." : "Action item updated."
        );
      }
    });

    backdrop.addEventListener("change", function (ev) {
      var target = ev.target;
      if (!target) return;
      if (target.id === "srrCourseYearFilter") {
        _state.courseFilters.yearLevel = target.value || "ALL";
        refreshModalContent();
        return;
      }
      if (target.id === "srrApFilterPriority") {
        _state.actionFilters.priority = target.value || "ALL";
        refreshModalContent();
        return;
      }
      if (target.id === "srrApFilterLevel") {
        _state.actionFilters.level = target.value || "ALL";
        refreshModalContent();
        return;
      }
      if (target.id === "srrApFilterOwner") {
        _state.actionFilters.owner = target.value || "ALL";
        refreshModalContent();
        return;
      }
      if (target.id === "srrApFilterStatus") {
        _state.actionFilters.status = target.value || "ALL";
        refreshModalContent();
        return;
      }
      if (target.id === "srrApSort") {
        _state.actionFilters.sort = target.value || "priority";
        refreshModalContent();
        return;
      }
      var statusSel = findAttrTarget(target, "data-srr-action-status");
      if (statusSel) {
        var id = statusSel.getAttribute("data-srr-action-status");
        var stOv = {};
        stOv[id] = { item_id: id, status: statusSel.value, is_edited: true };
        putNarrative(
          { action_plan_overrides: stOv, manual_edited_action_ids: [id] },
          "Action item status updated."
        );
      }
    });

    backdrop.addEventListener("input", function (ev) {
      var target = ev.target;
      if (!target || target.id !== "srrCourseSearch") return;
      var caret = typeof target.selectionStart === "number" ? target.selectionStart : null;
      _state.courseFilters.search = target.value || "";
      refreshModalContent();
      var nextInput = typeof document.getElementById === "function" ? document.getElementById("srrCourseSearch") : null;
      if (nextInput && typeof nextInput.focus === "function") {
        try {
          nextInput.focus();
          if (caret != null && typeof nextInput.setSelectionRange === "function") {
            nextInput.setSelectionRange(caret, caret);
          }
        } catch (e) {}
      }
    });
  }

  function showModal(report) {
    report = report || {};
    injectFallbackStyles();
    closeModal();
    _state.lastReport = report;

    var backdrop = document.createElement("div");
    backdrop.id = "srrModalBackdrop";
    backdrop.className = "srr-modal-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "srrModalTitle");
    backdrop.innerHTML = buildModalInnerHtml(report);

    bindModalEvents(backdrop);

    if (!_state.keydownBound && typeof document.addEventListener === "function") {
      document.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape" && _state.modalEl) {
          if (_state.regenDialogOpen) {
            _state.regenDialogOpen = false;
            refreshModalContent();
          } else {
            closeModal();
          }
        }
      });
      _state.keydownBound = true;
    }

    if (!_state.navListenersBound && global && typeof global.addEventListener === "function") {
      global.addEventListener("popstate", function () {
        if (_state.modalEl) closeModal();
      });
      global.addEventListener("hashchange", function () {
        if (_state.modalEl) closeModal();
      });
      _state.navListenersBound = true;
    }

    document.body.appendChild(backdrop);
    _state.modalEl = backdrop;
    lockBodyScroll();

    if (typeof backdrop.querySelector === "function") {
      var bodyEl = backdrop.querySelector(".srr-modal-body");
      if (bodyEl && typeof bodyEl.focus === "function") {
        try { bodyEl.focus({ preventScroll: true }); } catch (e) {
          try { bodyEl.focus(); } catch (e2) {}
        }
      }
    }
  }

  function openPreview(overrideFilters, forceLive) {
    var f = overrideFilters || getSelectedFilters();
    var btn = document.getElementById("srrGenerateBtn");
    var refreshBtn = document.getElementById("srrRefreshLiveBtn");
    var origText = btn ? btn.textContent : "";
    var origRefresh = refreshBtn ? refreshBtn.textContent : "";
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Loading…";
    }
    if (refreshBtn && forceLive) {
      refreshBtn.disabled = true;
      refreshBtn.textContent = "Refreshing…";
    }
    var params = new URLSearchParams({
      program: f.program || "ALL",
      academic_year: f.academic_year || "2026-2027",
      semester: f.semester || "1st Semester",
      _ts: String(Date.now())
    });
    if (forceLive) {
      params.set("force_refresh", "1");
    }
    return fetch("/api/reports/semestral-program?" + params.toString(), {
      credentials: "same-origin",
      cache: "no-store"
    })
      .then(function (res) {
        return res.json().then(function (body) {
          if (!res.ok) {
            throw new Error((body && body.error) || ("HTTP " + res.status));
          }
          return body;
        });
      })
      .then(function (report) {
        showModal(report);
        return report;
      })
      .catch(function (err) {
        if (global.alert) {
          global.alert("Unable to generate Semestral Program Report: " + (err.message || err));
        }
        return null;
      })
      .finally(function () {
        if (btn) {
          btn.disabled = false;
          btn.textContent = origText || "Open Full Report";
        }
        if (refreshBtn) {
          refreshBtn.disabled = false;
          refreshBtn.textContent = origRefresh || "↻ Refresh Live Data";
        }
      });
  }

  function renderRibbon(container, opts) {
    injectFallbackStyles();
    var ayOptions = (opts.academic_years || ["2026-2027"]).map(function (y) {
      var sel = y === opts.default_academic_year ? " selected" : "";
      return '<option value="' + escapeHtml(y) + '"' + sel + ">A.Y. " + escapeHtml(y) + "</option>";
    }).join("");
    var semOptions = (opts.semesters || ["1st Semester", "2nd Semester", "Midyear Term"]).map(function (s) {
      var sel = s === opts.default_semester ? " selected" : "";
      return '<option value="' + escapeHtml(s) + '"' + sel + ">" + escapeHtml(s) + "</option>";
    }).join("");
    var programs = Array.isArray(opts.programs) ? opts.programs : [];
    var progOptions = programs.length
      ? programs.map(function (p) {
          var sel = p.code === opts.default_program ? " selected" : "";
          return '<option value="' + escapeHtml(p.code) + '"' + sel + ">" + escapeHtml(p.label || p.code) + "</option>";
        }).join("")
      : '<option value="">No Programs Available</option>';
    var lockProg = programs.length <= 1 ? " disabled" : "";

    container.classList.add("semestral-report-ribbon");
    container.innerHTML = [
      '<div class="srr-ribbon-head">',
      '  <div class="srr-ribbon-title">Semestral Report per Program</div>',
      '  <div class="srr-ribbon-sub">' + escapeHtml(opts.scope_label || "Cross-source OBE consolidation") + " &bull; Live narrative &amp; action plan</div>",
      "</div>",
      '<div class="srr-field"><label for="srrProgramSelect">Program</label><select id="srrProgramSelect" class="srr-select"' + lockProg + ">" + progOptions + "</select></div>",
      '<div class="srr-field"><label for="srrAcademicYearSelect">Academic Year</label><select id="srrAcademicYearSelect" class="srr-select">' + ayOptions + "</select></div>",
      '<div class="srr-field"><label for="srrSemesterSelect">Semester</label><select id="srrSemesterSelect" class="srr-select">' + semOptions + "</select></div>",
      '<button type="button" id="srrRefreshLiveBtn" class="srr-btn srr-btn-refresh">↻ Refresh Live Data</button>',
      '<button type="button" id="srrGenerateBtn" class="srr-btn srr-btn-primary">Open Full Report</button>'
    ].join("");

    ["srrAcademicYearSelect", "srrSemesterSelect", "srrProgramSelect"].forEach(function (selId) {
      var selEl = document.getElementById(selId);
      if (selEl) {
        selEl.addEventListener("change", function () {
          _state.lastReport = null;
        });
      }
    });

    var refreshBtn = document.getElementById("srrRefreshLiveBtn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", function () {
        _state.lastReport = null;
        openPreview(null, true);
      });
      if (!programs.length) refreshBtn.disabled = true;
    }

    var btn = document.getElementById("srrGenerateBtn");
    if (btn) {
      btn.addEventListener("click", function () { openPreview(); });
      if (!programs.length) btn.disabled = true;
    }
  }

  function init(targetSelector) {
    var container = typeof targetSelector === "string"
      ? document.querySelector(targetSelector)
      : (targetSelector || document.getElementById("semestralReportRibbon"));
    if (!container) return Promise.resolve(null);

    return fetch("/api/reports/semestral-program/options", {
      credentials: "same-origin",
      cache: "no-store"
    })
      .then(function (res) {
        if (res.status === 401 || res.status === 403) {
          container.style.display = "none";
          return null;
        }
        if (!res.ok) return null;
        return res.json();
      })
      .then(function (opts) {
        if (!opts) return null;
        _state.options = opts;
        container.style.display = "";
        renderRibbon(container, opts);
        return opts;
      })
      .catch(function () {
        return null;
      });
  }

  var api = {
    init: init,
    openPreview: openPreview,
    exportReport: exportReport,
    closeModal: closeModal,
    showModal: showModal,
    renderChartsToDataUrls: renderChartsToDataUrls
  };

  global.SemestralReportRibbon = api;

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", function () { init(); });
    } else {
      init();
    }
  }
})(typeof window !== "undefined" ? window : this);
