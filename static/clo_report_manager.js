/* ==========================================================================
   USeP CoE — Step 9: CLO Report Auto-Sync, Persistence, Narratives & Workflow
   + Requests for Approval: CLO Reports Portal View
   Consumes:
     GET  /api/courses/<course_id>/clo-report(?force_sync=1)
     POST /api/courses/<course_id>/clo-report/sync
     PUT  /api/courses/<course_id>/clo-report
     POST /api/courses/<course_id>/clo-report/submit
     POST /api/courses/<course_id>/clo-report/review
     GET  /api/workflow/clo-reports
   ========================================================================== */
(function (globalScope) {
  "use strict";

  const STATUS_META = {
    draft: {
      label: "Draft",
      bg: "var(--usep-surface-subtle, #f1f5f9)",
      color: "var(--usep-text-secondary, #334155)",
      border: "var(--usep-border, #cbd5e1)"
    },
    for_program_head: {
      label: "Pending Program Head Review",
      bg: "var(--usep-warning-bg, #fef3c7)",
      color: "var(--usep-warning-dark, #92400e)",
      border: "var(--usep-warning-border, #fde68a)"
    },
    for_associate_dean: {
      label: "Pending Associate Dean Review",
      bg: "var(--usep-info-bg, #eff6ff)",
      color: "var(--usep-info-dark, #1e3a8a)",
      border: "var(--usep-info-border, #bfdbfe)"
    },
    approved: {
      label: "Approved",
      bg: "var(--usep-success-bg, #dcfce7)",
      color: "var(--usep-success-dark, #166534)",
      border: "var(--usep-success-border, #bbf7d0)"
    },
    returned: {
      label: "Returned for Revision",
      bg: "var(--usep-danger-bg, #fee2e2)",
      color: "var(--usep-danger-dark, #991b1b)",
      border: "var(--usep-danger-border, #fecaca)"
    }
  };

  const ACTION_PLAN_FIELDS = [
    {
      key: "observed_result_evidence",
      label: "1. Observed Result & Evidence",
      rows: 2,
      placeholder: "Exact CLO attainment %, target %, gap %, student counts, weakest FA/SA item scores, and uploaded evidence context..."
    },
    {
      key: "concrete_actions",
      label: "2. Concrete Actions",
      rows: 3,
      placeholder: "Step-by-step instructional, assessment-design, lab, tutorial, scaffolding, or prerequisite interventions..."
    },
    {
      key: "target_metric",
      label: "3. Target Metric",
      rows: 2,
      placeholder: "Quantified next-offering target (e.g. Raise CLO2 attainment from 45.0% to >= 75.0% on Exam 1 & Quiz 3)"
    },
    {
      key: "responsible_person",
      label: "4. Responsible Person",
      rows: 1,
      placeholder: "e.g. Course Instructor / Program Head"
    },
    {
      key: "timeline",
      label: "5. Timeline",
      rows: 1,
      placeholder: "e.g. Next Offering (Weeks 1–8; Mid-Semester Check-In)"
    },
    {
      key: "required_resources",
      label: "6. Required Resources",
      rows: 2,
      placeholder: "Linked FA/SA instruments, handouts, tools, rubrics, or lab resources..."
    },
    {
      key: "verification_method",
      label: "7. Verification Method (incl. 1-Year CQI Revisit)",
      rows: 2,
      placeholder: "How implementation will be measured, including 1-Year CQI Revisit comparison..."
    }
  ];

  function ensureActionPlanStyles() {
    if (typeof document === "undefined" || !document.head || typeof document.createElement !== "function") return;
    if (document.getElementById("cloActionPlanStyles")) return;
    const style = document.createElement("style");
    style.id = "cloActionPlanStyles";
    style.textContent = `
      .clo-ap-section { margin-top: 16px; border-top: 1px solid var(--usep-border-subtle, #e2e8f0); padding-top: 14px; }
      .clo-ap-heading { font-size: 0.9rem; font-weight: 800; color: var(--usep-text, #0f172a); margin: 0 0 2px; }
      .clo-ap-sub { font-size: 0.75rem; color: var(--usep-text-secondary, #475569); margin: 0 0 12px; }
      .clo-ap-card { border: 1px solid var(--usep-border, #cbd5e1); border-radius: 10px; background: var(--usep-surface, #ffffff); margin-bottom: 12px; overflow: hidden; }
      .clo-ap-card--failed { border-color: var(--usep-danger-border, #fecaca); }
      .clo-ap-card--attained { border-color: var(--usep-success-border, #bbf7d0); }
      .clo-ap-card-head { padding: 9px 12px; background: var(--usep-surface-subtle, #f8fafc); border-bottom: 1px solid var(--usep-border-subtle, #e2e8f0); display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 6px; }
      .clo-ap-card--failed .clo-ap-card-head { background: var(--usep-danger-bg, #fee2e2); border-bottom-color: var(--usep-danger-border, #fecaca); }
      .clo-ap-card--attained .clo-ap-card-head { background: var(--usep-success-bg, #dcfce7); border-bottom-color: var(--usep-success-border, #bbf7d0); }
      .clo-ap-grid { padding: 12px; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
      .clo-ap-field--wide { grid-column: 1 / -1; }
      .clo-ap-label { display: block; font-size: 0.71rem; font-weight: 700; color: var(--usep-text, #0f172a); margin-bottom: 3px; }
      .clo-ap-input { width: 100%; font-size: 0.77rem; line-height: 1.38; padding: 6px 8px; border-radius: 6px; border: 1px solid var(--usep-border, #cbd5e1); background: var(--usep-surface-subtle, #f8fafc); color: var(--usep-text, #0f172a); resize: vertical; box-sizing: border-box; }
      .clo-ap-input:focus { outline: none; border-color: var(--usep-primary, #1e3a8a); box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.18); }
      .clo-ap-tag { display: inline-block; font-size: 0.64rem; font-weight: 700; padding: 2px 7px; border-radius: 999px; background: var(--usep-info-bg, #eff6ff); color: var(--usep-info-dark, #1e3a8a); border: 1px solid var(--usep-info-border, #bfdbfe); }
      @media (max-width: 760px) { .clo-ap-grid { grid-template-columns: 1fr; } }
      @media screen {
        [data-theme="dark"] .clo-ap-card { background: #111827; border-color: #334155; }
        [data-theme="dark"] .clo-ap-card--failed { border-color: rgba(251, 113, 133, 0.45); }
        [data-theme="dark"] .clo-ap-card--attained { border-color: rgba(52, 211, 153, 0.4); }
        [data-theme="dark"] .clo-ap-card-head { background: #1e293b; border-bottom-color: #334155; color: #f8fafc; }
        [data-theme="dark"] .clo-ap-card--failed .clo-ap-card-head { background: rgba(244, 63, 94, 0.16); border-bottom-color: rgba(251, 113, 133, 0.35); }
        [data-theme="dark"] .clo-ap-card--attained .clo-ap-card-head { background: rgba(16, 185, 129, 0.16); border-bottom-color: rgba(52, 211, 153, 0.35); }
        [data-theme="dark"] .clo-ap-heading, [data-theme="dark"] .clo-ap-label { color: #f1f5f9; }
        [data-theme="dark"] .clo-ap-sub { color: #cbd5e1; }
        [data-theme="dark"] .clo-ap-input { background: #0f172a; border-color: #334155; color: #f8fafc; }
        [data-theme="dark"] .clo-ap-input::placeholder { color: #64748b; }
        [data-theme="dark"] .clo-ap-input:focus { border-color: #38bdf8; box-shadow: 0 0 0 2px rgba(56, 189, 248, 0.22); }
        [data-theme="dark"] .clo-ap-tag { background: rgba(56, 189, 248, 0.14); color: #7dd3fc; border-color: rgba(56, 189, 248, 0.35); }
      }
    `;
    document.head.appendChild(style);
  }

  const state = {
    courseId: null,
    workflow: null,
    syncedOutcomes: [],
    syncedAssessments: [],
    cloMetrics: null,
    evidenceIndex: null,
    generationSource: "",
    approvedSyllabus: null,
    saveTimer: null,
    scoreRefreshTimer: null,
    dirty: false,
    saving: false,
    loading: false,
    loadSeq: 0,
    lastSavedAt: null,
    lastError: null,
    portal: {
      filter: "action",
      statusFilter: "all",
      searchQuery: "",
      pendingActionForMe: [],
      mySubmittedCloReports: [],
      institutionalCloReports: [],
      pendingCount: 0,
      loading: false,
      loadedOnce: false
    }
  };

  function esc(val) {
    if (typeof globalScope.escapeHtml === "function") {
      return globalScope.escapeHtml(val);
    }
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtTime(isoStr) {
    if (!isoStr) return "";
    if (typeof globalScope.formatWorkflowTimestamp === "function") {
      return globalScope.formatWorkflowTimestamp(isoStr);
    }
    return String(isoStr);
  }

  function toast(msg, type) {
    if (typeof globalScope.showLiveToast === "function") {
      globalScope.showLiveToast(msg, type || "info");
    } else if (typeof globalScope.showToast === "function") {
      globalScope.showToast(msg, type || "info");
    }
  }

  function getUserSignatureData() {
    const u = globalScope.CURRENT_USER || globalScope.currentUser || {};
    return u.signature_data || "";
  }

  function getStatusMeta(statusKey) {
    const key = String(statusKey || "draft").trim().toLowerCase();
    return STATUS_META[key] || {
      label: key || "Draft",
      bg: "var(--usep-surface-subtle, #f1f5f9)",
      color: "var(--usep-text-secondary, #334155)",
      border: "var(--usep-border, #cbd5e1)"
    };
  }

  function isSyllabusApproved() {
    if (typeof globalScope.isSyllabusWorkflowApproved === "function") {
      return Boolean(globalScope.isSyllabusWorkflowApproved(globalScope.currentWorkflow));
    }
    return Boolean(globalScope.currentWorkflow && globalScope.currentWorkflow.status === "approved");
  }

  function ensureCloReportData() {
    const bp = globalScope.blueprint;
    if (!bp) return {
      remarks_by_clo: {},
      actions_needed_by_clo: {},
      action_taken_by_clo: {},
      action_plans_by_clo: {},
      general_remarks: "",
      target_overrides: {},
      auto_generated_by_clo: {},
      manual_general_remarks: false,
      generation_source: ""
    };
    if (!bp.clo_report || typeof bp.clo_report !== "object") {
      bp.clo_report = {};
    }
    const r = bp.clo_report;
    if (!r.remarks_by_clo || typeof r.remarks_by_clo !== "object") {
      r.remarks_by_clo = {};
    }
    if (!r.actions_needed_by_clo || typeof r.actions_needed_by_clo !== "object") {
      r.actions_needed_by_clo = {};
    }
    if (!r.action_taken_by_clo || typeof r.action_taken_by_clo !== "object") {
      r.action_taken_by_clo = {};
    }
    if (!r.action_plans_by_clo || typeof r.action_plans_by_clo !== "object") {
      r.action_plans_by_clo = {};
    }
    if (r.per_clo && typeof r.per_clo === "object") {
      Object.keys(r.per_clo).forEach((coId) => {
        const entry = r.per_clo[coId] || {};
        if (r.remarks_by_clo[coId] === undefined && entry.remarks !== undefined) {
          r.remarks_by_clo[coId] = entry.remarks;
        }
        if (r.actions_needed_by_clo[coId] === undefined && entry.actions_needed !== undefined) {
          r.actions_needed_by_clo[coId] = entry.actions_needed;
        }
        if (r.action_taken_by_clo[coId] === undefined && entry.action_taken !== undefined) {
          r.action_taken_by_clo[coId] = entry.action_taken;
        }
      });
    }
    if (typeof r.general_remarks !== "string") {
      r.general_remarks = typeof r.overall_remarks === "string" ? r.overall_remarks : "";
    }
    if (!r.target_overrides || typeof r.target_overrides !== "object") {
      r.target_overrides = {};
    }
    if (!r.auto_generated_by_clo || typeof r.auto_generated_by_clo !== "object") {
      r.auto_generated_by_clo = {};
    }
    if (typeof r.manual_general_remarks !== "boolean") {
      r.manual_general_remarks = Boolean(r.manual_general_remarks);
    }
    if (typeof r.generation_source !== "string") {
      r.generation_source = "";
    }
    return r;
  }

  function getSaveStatusDisplay() {
    if (state.saving) {
      return {
        text: "Saving...",
        bg: "var(--usep-warning-bg, #fef3c7)",
        color: "var(--usep-warning-dark, #92400e)",
        border: "var(--usep-warning-border, #fde68a)"
      };
    }
    if (state.lastError) {
      return {
        text: state.lastError,
        bg: "var(--usep-danger-bg, #fee2e2)",
        color: "var(--usep-danger-dark, #991b1b)",
        border: "var(--usep-danger-border, #fecaca)"
      };
    }
    if (state.dirty) {
      return {
        text: "Unsaved changes...",
        bg: "var(--usep-warning-bg, #fef3c7)",
        color: "var(--usep-warning-dark, #92400e)",
        border: "var(--usep-warning-border, #fde68a)"
      };
    }
    const ts = state.lastSavedAt ? ` (${fmtTime(state.lastSavedAt)})` : "";
    return {
      text: `All changes saved${ts}`,
      bg: "var(--usep-success-bg, #dcfce7)",
      color: "var(--usep-success-dark, #166534)",
      border: "var(--usep-success-border, #bbf7d0)"
    };
  }

  function updateSaveStatusBadge() {
    const badge = document.getElementById("cloReportSaveStatusBadge");
    if (!badge) return;
    const s = getSaveStatusDisplay();
    badge.textContent = s.text;
    badge.style.background = s.bg;
    badge.style.color = s.color;
    badge.style.borderColor = s.border;
  }

  function applyLockState() {
    const syllabusApproved = isSyllabusApproved();
    const isCloLocked = Boolean(state.workflow && state.workflow.is_locked);
    const isCrLocked = Boolean(globalScope.currentClassRecordWorkflow && globalScope.currentClassRecordWorkflow.is_locked);
    const shouldLockEdits = !syllabusApproved || isCloLocked || isCrLocked;

    const narrativesCard = document.getElementById("cloReportNarrativesCard");
    if (narrativesCard) {
      narrativesCard.querySelectorAll("input, textarea, select").forEach((el) => {
        el.disabled = shouldLockEdits;
        el.readOnly = shouldLockEdits;
      });
    }

    const capHead = document.getElementById("capPlanHead");
    const capBody = document.getElementById("capPlanBody");
    const capCard = capBody ? capBody.closest(".card") : null;
    if (capCard) {
      capCard.querySelectorAll("input, textarea, select, button").forEach((el) => {
        if (el.dataset && el.dataset.cloAlwaysEnabled === "1") return;
        el.disabled = shouldLockEdits;
      });
    }
    if (capHead) {
      capHead.querySelectorAll("button").forEach((el) => {
        el.disabled = shouldLockEdits;
      });
    }
  }

  function renderWorkflowBar() {
    const container = document.getElementById("cloReportWorkflowCard");
    if (!container) return;

    const wf = state.workflow || {};
    const statusKey = String(wf.status || "draft").toLowerCase();
    const meta = getStatusMeta(statusKey);
    const isLocked = Boolean(wf.is_locked);
    const canSubmit = wf.can_submit !== undefined
      ? Boolean(wf.can_submit)
      : (!isLocked && isSyllabusApproved());
    const targetReviewer = wf.target_reviewer_label
      || (wf.is_owner_program_head ? "Associate Dean" : "Program Head");
    const routingNote = wf.is_owner_program_head
      ? "Program Head Course Owner — Routes directly to Associate Dean (bypasses self-approval)"
      : "Standard Faculty Routing — Routes to Program Head for review";

    const bp = globalScope.blueprint || {};
    const cloReport = ensureCloReportData();
    const outcomesCount = (state.syncedOutcomes && state.syncedOutcomes.length)
      || ((bp.course_outcomes || []).length);
    const saCount = (state.syncedAssessments && state.syncedAssessments.length)
      || (((bp.metadata && bp.metadata.course_assessment_plan) || []).length);
    const lastSyncTs = cloReport.last_synced_at || (state.approvedSyllabus && state.approvedSyllabus.approved_at) || "";
    const saveInfo = getSaveStatusDisplay();

    const sigs = Array.isArray(wf.signatures) ? wf.signatures : [];
    const timelineItems = [];
    if (wf.submitted_at) {
      timelineItems.push(`<span>📤 <strong>Submitted:</strong> ${esc(fmtTime(wf.submitted_at))}</span>`);
    }
    if (wf.approved_at) {
      timelineItems.push(`<span>✅ <strong>Approved:</strong> ${esc(fmtTime(wf.approved_at))}${wf.approved_by_name ? ` by ${esc(wf.approved_by_name)}` : ""}</span>`);
    }
    sigs.forEach((s) => {
      if (s && s.signed_at) {
        timelineItems.push(`<span>✍️ <strong>${esc(s.label || s.role || "Signed")}:</strong> ${esc(s.full_name || "")} (${esc(fmtTime(s.signed_at))})</span>`);
      }
    });

    const returnBoxHtml = (statusKey === "returned" && wf.return_remarks)
      ? `<div style="margin-top:10px; padding:10px 12px; border-radius:8px; background:var(--usep-danger-bg, #fee2e2); border:1px solid var(--usep-danger-border, #fecaca); color:var(--usep-danger-dark, #991b1b); font-size:0.82rem;">
          <strong>↩️ Returned for Revision:</strong> ${esc(wf.return_remarks)}
        </div>`
      : "";

    const lockNoticeHtml = isLocked
      ? `<div style="margin-top:10px; padding:8px 12px; border-radius:8px; background:var(--usep-info-bg, #eff6ff); border:1px solid var(--usep-info-border, #bfdbfe); color:var(--usep-info-dark, #1e3a8a); font-size:0.79rem; font-weight:600;">
          🔒 CLO Report is currently <strong>${esc(wf.status_label || meta.label)}</strong>. Editing is locked during review/approval; exports remain available.
        </div>`
      : "";

    container.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:12px;">
        <div style="flex:1 1 360px;">
          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <span style="font-size:0.96rem; font-weight:800; color:var(--usep-text, #0f172a);">CLO Report Status &amp; Submission</span>
            <span id="cloReportStatusPill" class="badge" style="background:${meta.bg}; color:${meta.color}; border:1px solid ${meta.border}; font-weight:800; font-size:0.75rem; padding:3px 10px; border-radius:999px;">
              ${esc(wf.status_label || meta.label)}
            </span>
            <span id="cloReportSaveStatusBadge" class="badge" style="background:${saveInfo.bg}; color:${saveInfo.color}; border:1px solid ${saveInfo.border}; font-weight:700; font-size:0.72rem; padding:3px 9px; border-radius:999px;">
              ${esc(saveInfo.text)}
            </span>
          </div>
          <div style="margin-top:6px; display:flex; flex-wrap:wrap; gap:12px; font-size:0.78rem; color:var(--usep-text-secondary, #475569);">
            <span title="${esc(routingNote)}">🎯 <strong>Target Reviewer:</strong> <span style="color:var(--usep-text, #0f172a); font-weight:700;">${esc(targetReviewer)}</span></span>
            <span>🔗 <strong>Approved Syllabus Sync:</strong> ${outcomesCount} CLO(s) &bull; ${saCount} SA component(s)${lastSyncTs ? ` &bull; ${esc(fmtTime(lastSyncTs))}` : ""}</span>
          </div>
          ${timelineItems.length > 0 ? `
            <div style="margin-top:6px; display:flex; flex-wrap:wrap; gap:12px; font-size:0.74rem; color:var(--usep-muted, #64748b);">
              ${timelineItems.join("")}
            </div>
          ` : ""}
        </div>

        <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center;">
          <button type="button" id="btnSaveCloReport" class="btn btn-light btn-sm"
                  style="font-weight:700; border:1px solid var(--usep-border, #cbd5e1); background:var(--usep-surface-elevated, #ffffff); color:var(--usep-text, #0f172a);"
                  onclick="CloReportManager.saveNow({ manual: true })" ${isLocked ? "disabled" : ""}>
            💾 Save CLO Report
          </button>
          <button type="button" id="btnSyncCloReport" class="btn btn-outline-primary btn-sm"
                  style="font-weight:700;"
                  onclick="CloReportManager.syncFromApprovedSyllabus()" ${isLocked ? "disabled" : ""}>
            🔄 Sync Approved Syllabus
          </button>
          <button type="button" id="btnSubmitCloReport" class="btn btn-primary btn-sm"
                  style="font-weight:700;"
                  onclick="CloReportManager.openSubmitModal()" ${canSubmit ? "" : "disabled"}>
            📤 Submit CLO Report
          </button>
        </div>
      </div>
      ${returnBoxHtml}
      ${lockNoticeHtml}
    `;

    applyLockState();
  }

  function getMetricForClo(coId) {
    const metrics = state.cloMetrics;
    if (!metrics || !coId) return null;
    if (Array.isArray(metrics)) {
      return metrics.find((m) => m && String(m.co_id || "").toUpperCase() === String(coId).toUpperCase()) || null;
    }
    if (typeof metrics === "object") {
      return metrics[coId] || metrics[String(coId).toUpperCase()] || null;
    }
    return null;
  }

  function computeCloAchievementMap() {
    const map = {};
    const bp = globalScope.blueprint || {};
    const cache = globalScope.gradebookCache;
    const outcomes = bp.course_outcomes || [];
    const nStudents = Math.max(1, (bp.students || []).length);

    outcomes.forEach((co) => {
      const targetPct = parseFloat(co.target_class_pass_pct) || 50.0;
      let passCount = null;
      if (cache && cache.cloFinalPassCounts && cache.cloFinalPassCounts[co.co_id] !== undefined) {
        passCount = Number(cache.cloFinalPassCounts[co.co_id]) || 0;
      }
      let achPct = passCount !== null ? (passCount / nStudents) * 100.0 : null;
      let passed = achPct !== null ? achPct >= targetPct : null;

      if (achPct === null) {
        const m = getMetricForClo(co.co_id);
        if (m && m.scored_students > 0 && m.pass_pct !== undefined && m.pass_pct !== null) {
          achPct = Number(m.pass_pct);
          const mTarget = m.target_class_pass_pct !== undefined ? Number(m.target_class_pass_pct) : targetPct;
          passed = m.attained !== undefined ? Boolean(m.attained) : (achPct >= mTarget);
        }
      }

      map[co.co_id] = {
        achPct,
        targetPct,
        passed
      };
    });
    return map;
  }

  function formatGenerationSourceInfo(report) {
    const rawSource = String(state.generationSource || (report && report.generation_source) || "").trim().toLowerCase();
    const hasAutoEntries = Boolean(
      report && report.auto_generated_by_clo && Object.values(report.auto_generated_by_clo).some(Boolean)
    );
    const hasAnyNarrative = Boolean(
      report && (
        (report.general_remarks && report.general_remarks.trim()) ||
        Object.values(report.remarks_by_clo || {}).some((v) => String(v || "").trim()) ||
        Object.values(report.actions_needed_by_clo || {}).some((v) => String(v || "").trim()) ||
        Object.values(report.action_taken_by_clo || {}).some((v) => String(v || "").trim())
      )
    );

    if (!rawSource && !hasAutoEntries && !hasAnyNarrative) {
      return { html: "" };
    }

    const isAi = rawSource.includes("ai") || rawSource.includes("gemini");
    const badgeLabel = isAi ? "✨ AI-Assisted" : "📊 Data-Driven";
    const badgeStyle = isAi
      ? "background:var(--usep-info-bg, #eff6ff); color:var(--usep-info-dark, #1e3a8a); border:1px solid var(--usep-info-border, #bfdbfe);"
      : "background:var(--usep-surface-subtle, #f1f5f9); color:var(--usep-text-secondary, #334155); border:1px solid var(--usep-border, #cbd5e1);";

    const tsRaw = (report && (report.narratives_updated_at || report.last_synced_at || report.updated_at)) || "";
    const tsFmt = tsRaw ? fmtTime(tsRaw) : "";
    const tsHtml = tsFmt
      ? `<span style="font-size:0.72rem; color:var(--usep-muted, #64748b); font-weight:600;">Updated ${esc(tsFmt)}</span>`
      : "";

    return {
      html: `<span class="badge" style="${badgeStyle} font-weight:700; font-size:0.72rem; padding:3px 9px; border-radius:999px;">${esc(badgeLabel)}</span>${tsHtml}`
    };
  }

  function getCloAutoPillMeta(coId, report, remarkVal, actionVal, actionTakenVal) {
    const flag = report && report.auto_generated_by_clo ? report.auto_generated_by_clo[coId] : undefined;
    if (flag === true) {
      return {
        visible: true,
        label: "✨ Auto-Generated",
        style: "background:var(--usep-info-bg, #eff6ff); color:var(--usep-info-dark, #1e3a8a); border:1px solid var(--usep-info-border, #bfdbfe);"
      };
    }
    if (flag === false && (String(remarkVal || "").trim() || String(actionVal || "").trim() || String(actionTakenVal || "").trim())) {
      return {
        visible: true,
        label: "✏️ Faculty Edited",
        style: "background:var(--usep-warning-bg, #fef3c7); color:var(--usep-warning-dark, #92400e); border:1px solid var(--usep-warning-border, #fde68a);"
      };
    }
    return { visible: false, label: "", style: "" };
  }

  function isCloFailedStandard(coId, metric, ach) {
    const hasScores = Boolean((metric && metric.has_scores) || (ach && ach.achPct !== null && ach.achPct !== undefined));
    if (!hasScores) return false;
    const isAttained = (metric && metric.has_scores) ? Boolean(metric.attained) : Boolean(ach && ach.passed);
    return !isAttained;
  }

  function buildDeterministicActionTakenFallback(co, metric, ach) {
    const coId = (co && co.co_id) || (metric && metric.co_id) || "CLO";
    const rawDesc = String((co && co.description) || (metric && metric.description) || coId).replace(/\s+/g, " ").trim();
    const descShort = rawDesc.length <= 85 ? rawDesc : rawDesc.slice(0, 82).trimEnd() + "...";
    const passPct = metric && metric.pass_pct !== undefined ? Number(metric.pass_pct) : (ach && ach.achPct !== null ? Number(ach.achPct) : 0);
    const targetPct = metric && metric.target_class_pass_pct !== undefined ? Number(metric.target_class_pass_pct) : (ach ? Number(ach.targetPct || 50) : 50);
    const weakestLabel = (metric && metric.weakest_sa_label) || "aligned summative assessments";
    if (metric && metric.has_scores) {
      const wAvg = Number(metric.weighted_avg_pct || 0).toFixed(2);
      const failed = Number(metric.failed_count || 0);
      const total = Number(metric.total_students || 0);
      const tgtScore = Number(metric.target_score_pct || 75).toFixed(0);
      return (
        `Conducted targeted remediation and guided problem-solving drills for ${coId} (${descShort}) ` +
        `after ${passPct.toFixed(1)}% attainment fell below the ${targetPct.toFixed(0)}% target ` +
        `(Weighted Average: ${wAvg}%; ${failed}/${total} student(s) below ${tgtScore}% Base-50); ` +
        `reviewed annotated exemplars and deployed practice exercises targeting ${weakestLabel}.`
      );
    }
    return (
      `Conducted targeted remediation and guided problem-solving drills for ${coId} (${descShort}) ` +
      `after ${passPct.toFixed(1)}% attainment fell below the ${targetPct.toFixed(0)}% target; ` +
      `reviewed annotated exemplars and deployed targeted practice exercises.`
    );
  }

  function formatActionPlanText(plan) {
    if (!plan || typeof plan !== "object") return String(plan || "").trim();
    return ACTION_PLAN_FIELDS
      .map((f) => {
        const val = String(plan[f.key] || "").trim();
        return val ? `${f.label.replace(/^\d+\.\s*/, "")}: ${val}` : "";
      })
      .filter(Boolean)
      .join("\n");
  }

  function buildDeterministicActionPlanFallback(co, metric, ach) {
    const bp = globalScope.blueprint || {};
    const meta = bp.metadata || {};
    const courseCode = String(meta.course_code || "").trim();
    const instructor = String(meta.faculty_name || "").trim();
    const coId = (co && co.co_id) || (metric && metric.co_id) || "CLO";
    const rawDesc = String((co && co.description) || (metric && metric.description) || coId).replace(/\s+/g, " ").trim();
    const descShort = rawDesc.length <= 105 ? rawDesc : rawDesc.slice(0, 102).trimEnd() + "...";
    const hasScores = Boolean((metric && metric.has_scores) || (ach && ach.achPct !== null && ach.achPct !== undefined));
    const passPct = metric && metric.pass_pct !== undefined ? Number(metric.pass_pct) : (ach && ach.achPct !== null ? Number(ach.achPct) : 0);
    const tgtClass = metric && metric.target_class_pass_pct !== undefined ? Number(metric.target_class_pass_pct) : (ach ? Number(ach.targetPct || 50) : 50);
    const tgtScore = metric && metric.target_score_pct !== undefined ? Number(metric.target_score_pct) : 75;
    const gapPct = hasScores ? (metric && metric.gap_pct !== undefined ? Number(metric.gap_pct) : Math.round((tgtClass - passPct) * 10) / 10) : 0;
    const passed = metric ? Number(metric.passed_count || 0) : 0;
    const failed = metric ? Number(metric.failed_count || 0) : 0;
    const total = metric ? Number(metric.total_students || 0) : ((bp.students || []).length);
    const isAttained = (metric && metric.has_scores) ? Boolean(metric.attained) : Boolean(ach && ach.passed);
    const weakestLabel = (metric && metric.weakest_sa_label) || "aligned summative assessments";
    const cdioTags = (metric && Array.isArray(metric.cdio_tags)) ? metric.cdio_tags : [];
    const igaTags = (metric && Array.isArray(metric.iga_tags)) ? metric.iga_tags : [];
    const tagsBits = [];
    if (metric && metric.pgo_code) tagsBits.push(`PGO: ${metric.pgo_code}`);
    if (cdioTags.length) tagsBits.push(`CDIO: ${cdioTags.slice(0, 4).join(", ")}`);
    if (igaTags.length) tagsBits.push(`IGA: ${igaTags.slice(0, 4).join(", ")}`);
    const tagStr = tagsBits.length ? ` [${tagsBits.join(" | ")}]` : "";
    const resp = instructor ? `Course Instructor (${instructor}) / Program Head` : "Course Instructor / Program Head";
    const { uploadedFiles, missingAssessments } = getEvidenceForClo(coId);
    const upNote = uploadedFiles.length ? ` Uploaded evidence: ${uploadedFiles.slice(0, 3).map((u) => u.filename || u.item_id || "file").join("; ")}.` : "";
    const missNote = missingAssessments.length ? ` Pending upload(s): ${missingAssessments.slice(0, 3).map((m) => m.label || m.item_id || m).join(", ")}.` : "";

    if (!hasScores) {
      return {
        observed_result_evidence: `${courseCode || "Course"} — ${coId} (${descShort})${tagStr}: Pending score encoding (${total} student(s); target >= ${tgtClass.toFixed(1)}% at >= ${tgtScore.toFixed(0)}% Base-50; gap: 0.0%).${upNote}${missNote}`,
        concrete_actions: `Encode student scores in Step 4 (Class Record) aligned to ${coId} (${weakestLabel}), verify TOS/rubric alignment, and prepare formative practice drills.${missNote}`,
        target_metric: `Establish baseline and achieve >= ${tgtClass.toFixed(1)}% ${coId} attainment (>= ${tgtScore.toFixed(0)}% Base-50) on ${weakestLabel}`,
        responsible_person: resp,
        timeline: "Current Term (Weeks 1–16; Before Final Grade Submission)",
        required_resources: `Step 4 Class Record, aligned FA/SA instruments (${weakestLabel}), TOS matrix, and analytic rubrics.`,
        verification_method: `Verify live ${coId} pass rate in Step 4/FM-USeP-MID-10 after score encoding for the 1-Year CQI Revisit comparison.`
      };
    }

    if (!isAttained) {
      const goal = Math.min(95, Math.max(tgtClass, passPct + 20)).toFixed(1);
      return {
        observed_result_evidence: `${courseCode || "Course"} — ${coId} NOT ATTAINED (${descShort})${tagStr}: ${passPct.toFixed(1)}% (${passed}/${total}) vs ${tgtClass.toFixed(1)}% target (gap: ${gapPct.toFixed(1)}%; ${failed} failing). Weakest component: ${weakestLabel}.${upNote}${missNote}`,
        concrete_actions: `1) Run diagnostic prerequisite recap for ${coId}. 2) Deliver guided worked examples, lab/tutorial consultation for ${failed} below-target student(s), and 1–2 formative checkpoints prior to ${weakestLabel}. 3) Calibrate TOS & rubrics.${missNote}`,
        target_metric: `Raise ${coId} attainment from ${passPct.toFixed(1)}% to >= ${goal}% (closing ${gapPct.toFixed(1)}% gap vs ${tgtClass.toFixed(1)}% target) on ${weakestLabel}`,
        responsible_person: resp,
        timeline: "Next Offering (Weeks 1–4 Diagnostic, Weeks 5–8 Mid-Semester Check-In, Week 16 Audit)",
        required_resources: `Linked FA/SA instruments (${weakestLabel}), remediation worksheets, annotated exemplars, and scoring rubrics.`,
        verification_method: `Compare next-offering ${coId} pass rate and ${weakestLabel} scores against ${passPct.toFixed(1)}% baseline via FM-USeP-MID-10, Exit Survey, and 1-Year CQI Revisit.`
      };
    }

    const stretch = Math.min(100, Math.max(passPct + 5, tgtClass + 10)).toFixed(1);
    return {
      observed_result_evidence: `${courseCode || "Course"} — ${coId} ATTAINED (${descShort})${tagStr}: ${passPct.toFixed(1)}% (${passed}/${total}) vs ${tgtClass.toFixed(1)}% target (gap: ${gapPct.toFixed(1)}%; ${failed} below threshold). Lowest component: ${weakestLabel}.${upNote}${missNote}`,
      concrete_actions: `Sustain rubric-aligned instruction for ${coId}; provide targeted review before ${weakestLabel} for ${failed} student(s) below threshold and integrate enrichment case studies.${missNote}`,
      target_metric: `Sustain ${coId} >= ${tgtClass.toFixed(1)}% and lift attainment from ${passPct.toFixed(1)}% to >= ${stretch}% on ${weakestLabel}`,
      responsible_person: resp,
      timeline: "Next Offering (Weeks 1–8 Formative Calibration; Week 16 Evaluation & 1-Year CQI Revisit)",
      required_resources: `Current FA/SA instruments (${weakestLabel}), enrichment case studies, exemplar outputs, and rubrics.`,
      verification_method: `Track ${coId} stability in next offering's FM-USeP-MID-10 and Exit Survey during the 1-Year CQI Revisit against the ${passPct.toFixed(1)}% baseline.`
    };
  }

  function ensureCloActionPlanEntry(co, metric, ach, report) {
    const coId = (co && co.co_id) || "";
    if (!coId) return {};
    if (!report.action_plans_by_clo || typeof report.action_plans_by_clo !== "object") {
      report.action_plans_by_clo = {};
    }
    const existing = (report.action_plans_by_clo[coId] && typeof report.action_plans_by_clo[coId] === "object")
      ? report.action_plans_by_clo[coId]
      : null;
    const isManual = report.auto_generated_by_clo && report.auto_generated_by_clo[coId] === false;
    const hasAnyExisting = Boolean(existing && ACTION_PLAN_FIELDS.some((f) => String(existing[f.key] || "").trim()));
    if (isManual && hasAnyExisting) {
      const normalized = {};
      ACTION_PLAN_FIELDS.forEach((f) => {
        normalized[f.key] = String(existing[f.key] || "");
      });
      report.action_plans_by_clo[coId] = normalized;
      return normalized;
    }
    const fallback = buildDeterministicActionPlanFallback(co, metric, ach);
    const merged = {};
    ACTION_PLAN_FIELDS.forEach((f) => {
      const val = existing && existing[f.key] !== undefined && String(existing[f.key]).trim()
        ? String(existing[f.key])
        : fallback[f.key];
      merged[f.key] = val;
    });
    report.action_plans_by_clo[coId] = merged;
    return merged;
  }

  function renderActionPlansSection(outcomes, report, achMap) {
    if (typeof document === "undefined" || typeof document.createElement !== "function") return;
    ensureActionPlanStyles();
    const card = document.getElementById("cloReportNarrativesCard");
    if (!card) return;
    let container = document.getElementById("cloReportActionPlansContainer");
    if (!container) {
      container = document.createElement("div");
      container.id = "cloReportActionPlansContainer";
      container.className = "clo-ap-section";
      if (typeof card.appendChild === "function") {
        card.appendChild(container);
      } else {
        return;
      }
    }

    if (!outcomes || outcomes.length === 0) {
      container.innerHTML = "";
      return;
    }

    const cardsHtml = outcomes.map((co) => {
      const coId = co.co_id || "";
      const metric = getMetricForClo(coId);
      const ach = achMap ? achMap[coId] : null;
      const isFailed = isCloFailedStandard(coId, metric, ach);
      const hasScores = Boolean((metric && metric.has_scores) || (ach && ach.achPct !== null && ach.achPct !== undefined));
      const isAttained = hasScores && !isFailed;
      const cardMod = isFailed ? "clo-ap-card--failed" : (isAttained ? "clo-ap-card--attained" : "");
      const plan = ensureCloActionPlanEntry(co, metric, ach, report);

      const gapTxt = (hasScores && metric && metric.gap_pct !== undefined)
        ? ` • Gap: ${Number(metric.gap_pct).toFixed(1)}%`
        : "";
      const statusBadge = hasScores
        ? `<span class="badge" style="background:${isFailed ? "var(--usep-danger-bg, #fee2e2)" : "var(--usep-success-bg, #dcfce7)"}; color:${isFailed ? "var(--usep-danger-dark, #991b1b)" : "var(--usep-success-dark, #166534)"}; border:1px solid ${isFailed ? "var(--usep-danger-border, #fecaca)" : "var(--usep-success-border, #bbf7d0)"}; font-size:0.68rem; font-weight:800; padding:2px 8px; border-radius:999px;">${(ach && ach.achPct !== null ? ach.achPct.toFixed(1) : Number(metric.pass_pct || 0).toFixed(1))}% (${isFailed ? "NOT ATTAINED" : "ATTAINED"})${esc(gapTxt)}</span>`
        : `<span class="badge" style="background:var(--usep-surface-subtle, #f1f5f9); color:var(--usep-muted, #64748b); border:1px solid var(--usep-border, #cbd5e1); font-size:0.68rem; font-weight:700; padding:2px 8px; border-radius:999px;">Pending scores</span>`;

      const tagBadges = [];
      if (metric && metric.pgo_code) tagBadges.push(`<span class="clo-ap-tag">PGO: ${esc(metric.pgo_code)}</span>`);
      if (metric && Array.isArray(metric.cdio_tags) && metric.cdio_tags.length) {
        tagBadges.push(`<span class="clo-ap-tag">CDIO: ${esc(metric.cdio_tags.slice(0, 4).join(", "))}</span>`);
      }
      if (metric && Array.isArray(metric.iga_tags) && metric.iga_tags.length) {
        tagBadges.push(`<span class="clo-ap-tag">IGA: ${esc(metric.iga_tags.slice(0, 4).join(", "))}</span>`);
      }

      const fieldsHtml = ACTION_PLAN_FIELDS.map((f) => {
        const isWide = f.key === "observed_result_evidence" || f.key === "concrete_actions" || f.key === "verification_method";
        const val = plan[f.key] || "";
        return `
          <div class="${isWide ? "clo-ap-field--wide" : ""}">
            <label class="clo-ap-label">${esc(f.label)}</label>
            <textarea rows="${f.rows}"
                      class="clo-ap-input"
                      data-clo-action-plan="${esc(coId)}"
                      data-ap-field="${esc(f.key)}"
                      placeholder="${esc(f.placeholder)}"
                      oninput="CloReportManager.updateCloActionPlanField('${esc(coId)}', '${esc(f.key)}', this.value)"
                      onchange="CloReportManager.updateCloActionPlanField('${esc(coId)}', '${esc(f.key)}', this.value)">${esc(val)}</textarea>
          </div>
        `;
      }).join("");

      return `
        <div class="clo-ap-card ${cardMod}" data-clo-ap-card="${esc(coId)}">
          <div class="clo-ap-card-head">
            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
              <strong style="font-size:0.86rem; color:var(--usep-text, #0f172a);">${esc(coId)} — Structured Action Plan</strong>
              ${statusBadge}
            </div>
            <div style="display:flex; align-items:center; gap:5px; flex-wrap:wrap;">
              ${tagBadges.join("")}
            </div>
          </div>
          <div class="clo-ap-grid">${fieldsHtml}</div>
        </div>
      `;
    }).join("");

    container.innerHTML = `
      <div class="clo-ap-heading">Structured 7-Field CQI Action Plans (Per CLO)</div>
      <div class="clo-ap-sub">
        Data-grounded evidence, concrete interventions, quantified targets, ownership, timeline, resources, and 1-Year CQI Revisit verification. Auto-saved on edit and exported in the CLO Report PDF.
      </div>
      ${cardsHtml}
    `;
  }

  function getEvidenceForClo(coId) {
    const key = String(coId || "").trim();
    const metric = getMetricForClo(key);
    const mEv = metric && metric.evidence && typeof metric.evidence === "object" ? metric.evidence : null;
    const byClo = state.evidenceIndex && state.evidenceIndex.by_clo ? state.evidenceIndex.by_clo : null;
    const rawIdx = byClo ? (byClo[key] || byClo[key.toUpperCase()] || null) : null;
    const idxFiles = Array.isArray(rawIdx)
      ? rawIdx
      : (rawIdx && Array.isArray(rawIdx.files) ? rawIdx.files : []);
    const uploadedFiles = Array.isArray(mEv && mEv.uploaded_files)
      ? mEv.uploaded_files
      : idxFiles;
    const missingAssessments = Array.isArray(mEv && mEv.missing_assessments)
      ? mEv.missing_assessments
      : (rawIdx && Array.isArray(rawIdx.missing_items) ? rawIdx.missing_items : []);
    const statusLabel = (mEv && mEv.status_label) || (uploadedFiles.length > 0 ? "Evidenced" : "No file uploaded yet");
    return { uploadedFiles, missingAssessments, statusLabel };
  }

  function buildCloEvidenceChipsHtml(coId) {
    const cid = state.courseId || globalScope.currentCourseId || "";
    const { uploadedFiles, missingAssessments } = getEvidenceForClo(coId);
    if (!uploadedFiles.length) {
      return `<span class="badge" style="background:var(--usep-surface-subtle, #f1f5f9); color:var(--usep-muted, #64748b); border:1px solid var(--usep-border, #cbd5e1); font-size:0.65rem; font-weight:700; padding:2px 7px; border-radius:999px;">No file uploaded yet</span>`;
    }
    const chips = uploadedFiles.map((f) => {
      const uid = f.upload_id || "";
      const href = f.download_url || (cid && uid ? `/api/courses/${encodeURIComponent(cid)}/assessment-uploads/${encodeURIComponent(uid)}/file` : "#");
      const aType = String(f.assessment_type || "").toUpperCase();
      const codePart = [aType, f.item_id || f.assessment_code].filter(Boolean).join(" ");
      const fname = String(f.filename || "Attachment");
      const shortName = fname.length > 22 ? fname.slice(0, 19) + "..." : fname;
      const label = codePart ? `${codePart}: ${shortName}` : shortName;
      const isFa = aType === "FA";
      const bg = isFa ? "var(--usep-info-bg, #eff6ff)" : "var(--usep-success-bg, #dcfce7)";
      const fg = isFa ? "var(--usep-info-dark, #1e3a8a)" : "var(--usep-success-dark, #166534)";
      const br = isFa ? "var(--usep-info-border, #bfdbfe)" : "var(--usep-success-border, #bbf7d0)";
      const tip = [fname, f.uploaded_at_display, f.context_snippet].filter(Boolean).join(" — ");
      return `<a href="${esc(href)}" target="_blank" rel="noopener" title="${esc(tip)}" style="display:inline-flex; align-items:center; gap:3px; padding:2px 7px; border-radius:999px; font-size:0.65rem; font-weight:700; text-decoration:none; background:${bg}; color:${fg}; border:1px solid ${br};">📎 ${esc(label)}</a>`;
    });
    if (missingAssessments.length > 0) {
      chips.push(`<span title="${esc(missingAssessments.map(m => m.item_id || m.title || m).join(", "))}" style="font-size:0.64rem; color:var(--usep-muted, #64748b); font-weight:600;">+${missingAssessments.length} pending</span>`);
    }
    return chips.join("");
  }

  function enhanceCoToolTableWithEvidence(outcomes) {
    if (typeof document === "undefined") return;
    const coToolEl = document.getElementById("coToolBody");
    if (!coToolEl) return;
    const rows = coToolEl.querySelectorAll("tr");
    rows.forEach((tr, idx) => {
      const tds = tr.querySelectorAll("td");
      if (tds.length < 2) return;
      const targetTd = tds[1];
      targetTd.querySelectorAll("[data-clo-co-tool-evidence]").forEach((el) => el.remove());

      const firstText = (tds[0].textContent || "").trim();
      const co = (outcomes || []).find((o) => String(o.co_id || "").trim().toUpperCase() === firstText.toUpperCase())
        || (outcomes || [])[idx];
      if (!co || !co.co_id) return;

      const wrap = document.createElement("div");
      wrap.setAttribute("data-clo-co-tool-evidence", co.co_id);
      wrap.style.cssText = "margin-top:5px; display:flex; flex-wrap:wrap; gap:4px; align-items:center;";
      wrap.innerHTML = `<span style="font-size:0.66rem; font-weight:700; color:var(--usep-muted, #64748b);">Evidence:</span> ${buildCloEvidenceChipsHtml(co.co_id)}`;
      targetTd.appendChild(wrap);
    });
  }

  function enhanceCoToolTableWithActionTaken(outcomes, report, achMap) {
    if (typeof document === "undefined") return;
    const coToolEl = document.getElementById("coToolBody");
    if (!coToolEl) return;
    const rows = coToolEl.querySelectorAll("tr");
    rows.forEach((tr, idx) => {
      const tds = tr.querySelectorAll("td");
      if (!tds.length) return;
      const lastTd = tds[tds.length - 1];
      lastTd.querySelectorAll("[data-clo-action-preview]").forEach((el) => el.remove());

      const firstText = (tds[0].textContent || "").trim();
      const co = (outcomes || []).find((o) => String(o.co_id || "").trim().toUpperCase() === firstText.toUpperCase())
        || (outcomes || [])[idx];
      if (!co || !co.co_id) return;
      const coId = co.co_id;
      const metric = getMetricForClo(coId);
      const ach = achMap ? achMap[coId] : null;
      if (!isCloFailedStandard(coId, metric, ach)) return;

      const rawAction = String(
        (report.action_taken_by_clo && report.action_taken_by_clo[coId])
        || (report.actions_needed_by_clo && report.actions_needed_by_clo[coId])
        || ""
      ).trim();
      if (!rawAction) return;
      const preview = rawAction.length <= 140 ? rawAction : rawAction.slice(0, 137).trimEnd() + "...";
      const box = document.createElement("div");
      box.setAttribute("data-clo-action-preview", coId);
      box.style.cssText = "margin-top:4px; text-align:left; font-size:0.7rem; line-height:1.28; padding:4px 6px; border-radius:6px; background:var(--usep-danger-bg, #fee2e2); color:var(--usep-danger-dark, #991b1b); border:1px solid var(--usep-danger-border, #fecaca);";
      box.innerHTML = `<strong>Action Taken:</strong> ${esc(preview)}`;
      lastTd.appendChild(box);
    });
  }

  function updateCloPillDom(coId, isAuto) {
    if (!coId || typeof document === "undefined") return;
    const report = ensureCloReportData();
    const remarkVal = report.remarks_by_clo[coId] || "";
    const actionVal = report.actions_needed_by_clo[coId] || "";
    const actionTakenVal = (report.action_taken_by_clo && report.action_taken_by_clo[coId]) || "";
    const escapedId = (typeof CSS !== "undefined" && CSS && typeof CSS.escape === "function")
      ? CSS.escape(coId)
      : String(coId).replace(/["\\]/g, "\\$&");
    const pill = document.querySelector(`[data-clo-auto-pill="${escapedId}"]`);
    if (!pill) return;
    const meta = getCloAutoPillMeta(coId, report, remarkVal, actionVal, actionTakenVal);
    if (!meta.visible) {
      pill.style.display = "none";
      pill.textContent = "";
      return;
    }
    pill.style.cssText = `${meta.style} display:inline-block; font-weight:700; font-size:0.66rem; padding:2px 7px; border-radius:999px; margin-top:4px;`;
    pill.textContent = meta.label;
  }

  function renderNarrativeSourceHeader(report) {
    if (typeof document === "undefined") return;
    let slot = document.getElementById("cloReportNarrativeSourceBadge");
    if (!slot) {
      const card = document.getElementById("cloReportNarrativesCard");
      const header = card ? card.querySelector(".card-header") : null;
      if (header) {
        slot = document.createElement("div");
        slot.id = "cloReportNarrativeSourceBadge";
        slot.style.cssText = "display:flex; align-items:center; gap:6px; flex-wrap:wrap;";
        header.appendChild(slot);
      }
    }
    if (!slot) return;
    const info = formatGenerationSourceInfo(report);
    slot.innerHTML = info.html;
  }

  function renderNarratives() {
    const tbody = document.getElementById("cloReportNarrativesBody");
    const overallEl = document.getElementById("cloReportGeneralRemarks");
    if (!tbody && !overallEl) return;

    const bp = globalScope.blueprint || {};
    const outcomes = bp.course_outcomes || [];
    const report = ensureCloReportData();
    const achMap = computeCloAchievementMap();

    renderNarrativeSourceHeader(report);

    const activeEl = typeof document !== "undefined" ? document.activeElement : null;
    if (overallEl && activeEl !== overallEl && overallEl.value !== (report.general_remarks || "")) {
      overallEl.value = report.general_remarks || "";
    }

    if (tbody) {
      if (outcomes.length === 0) {
        tbody.innerHTML = `
          <tr>
            <td colspan="4" style="text-align:center; padding:16px; color:var(--usep-muted, #64748b); font-size:0.82rem;">
              No Course Learning Outcomes found. Click <strong>🔄 Sync Approved Syllabus</strong> to load CLOs.
            </td>
          </tr>
        `;
      } else {
        tbody.innerHTML = outcomes.map((co) => {
          const coId = co.co_id || "";
          const metric = getMetricForClo(coId);
          const ach = achMap[coId];
          const isFailed = isCloFailedStandard(coId, metric, ach);

          const remarkVal = report.remarks_by_clo[coId] || "";
          const actionVal = report.actions_needed_by_clo[coId] || "";
          if (isFailed && !String(report.action_taken_by_clo[coId] || "").trim() && report.auto_generated_by_clo[coId] !== false) {
            report.action_taken_by_clo[coId] = buildDeterministicActionTakenFallback(co, metric, ach);
          }
          const hasExplicitActionTaken = Object.prototype.hasOwnProperty.call(report.action_taken_by_clo, coId);
          const actionTakenVal = hasExplicitActionTaken
            ? (report.action_taken_by_clo[coId] || "")
            : (isFailed ? actionVal : "");

          let achBadge = `<span style="font-size:0.72rem; color:var(--usep-muted, #64748b);">Pending scores</span>`;
          if (ach && ach.achPct !== null) {
            const bg = ach.passed ? "var(--usep-success-bg, #dcfce7)" : "var(--usep-danger-bg, #fee2e2)";
            const fg = ach.passed ? "var(--usep-success-dark, #166534)" : "var(--usep-danger-dark, #991b1b)";
            achBadge = `<span class="badge" style="background:${bg}; color:${fg}; font-weight:700; font-size:0.72rem;">${ach.achPct.toFixed(1)}% (${ach.passed ? "PASSED" : "FAILED"})</span>`;
          }
          const pillMeta = getCloAutoPillMeta(coId, report, remarkVal, actionVal, actionTakenVal);
          const pillHtml = pillMeta.visible
            ? `<span data-clo-auto-pill="${esc(coId)}" class="badge" style="${pillMeta.style} display:inline-block; font-weight:700; font-size:0.66rem; padding:2px 7px; border-radius:999px; margin-top:4px;">${esc(pillMeta.label)}</span>`
            : `<span data-clo-auto-pill="${esc(coId)}" class="badge" style="display:none;"></span>`;
          const failedActionPillHtml = isFailed
            ? `<span data-clo-failed-action-pill="${esc(coId)}" class="badge" style="background:var(--usep-danger-bg, #fee2e2); color:var(--usep-danger-dark, #991b1b); border:1px solid var(--usep-danger-border, #fecaca); display:inline-block; font-weight:700; font-size:0.65rem; padding:2px 7px; border-radius:999px; margin-bottom:4px;">Auto-Generated Action Taken (Failed Standard)</span>`
            : "";

          return `
            <tr style="border-bottom:1px solid var(--usep-border-subtle, #e2e8f0);">
              <td style="vertical-align:top; min-width:130px;">
                <div style="font-weight:800; color:var(--usep-text, #0f172a);">${esc(coId)}</div>
                <div style="margin-top:4px;">${achBadge}</div>
                <div>${pillHtml}</div>
                <div data-clo-evidence="${esc(coId)}" style="margin-top:5px; display:flex; flex-wrap:wrap; gap:4px;">${buildCloEvidenceChipsHtml(coId)}</div>
              </td>
              <td style="vertical-align:top; font-size:0.78rem; color:var(--usep-text-secondary, #475569); min-width:190px;">
                ${esc(co.description || "—")}
              </td>
              <td style="vertical-align:top; min-width:220px;">
                <textarea rows="3"
                          data-clo-remark="${esc(coId)}"
                          placeholder="Enter interpretation / remarks for ${esc(coId)}..."
                          oninput="CloReportManager.updateCloRemark('${esc(coId)}', this.value)"
                          onchange="CloReportManager.updateCloRemark('${esc(coId)}', this.value)"
                          style="width:100%; font-size:0.78rem; padding:6px 8px; border-radius:6px; border:1px solid var(--usep-border, #cbd5e1); background:var(--usep-surface-subtle, #f8fafc); color:var(--usep-text, #0f172a); resize:vertical;">${esc(remarkVal)}</textarea>
              </td>
              <td style="vertical-align:top; min-width:240px;">
                <textarea rows="2"
                          data-clo-action="${esc(coId)}"
                          placeholder="Enter actions needed / CQI recommendations for ${esc(coId)}..."
                          oninput="CloReportManager.updateCloActionNeeded('${esc(coId)}', this.value)"
                          onchange="CloReportManager.updateCloActionNeeded('${esc(coId)}', this.value)"
                          style="width:100%; font-size:0.78rem; padding:6px 8px; border-radius:6px; border:1px solid var(--usep-border, #cbd5e1); background:var(--usep-surface-subtle, #f8fafc); color:var(--usep-text, #0f172a); resize:vertical;">${esc(actionVal)}</textarea>
                <div style="margin-top:6px;">
                  <div style="display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:4px; margin-bottom:3px;">
                    <label style="font-size:0.71rem; font-weight:700; color:var(--usep-text, #0f172a); margin:0;">
                      Action Taken (Auto-populated when CLO fails target):
                    </label>
                    ${failedActionPillHtml}
                  </div>
                  <textarea rows="2"
                            data-clo-action-taken="${esc(coId)}"
                            placeholder="Enter Action Taken for ${esc(coId)} (auto-populated when CLO fails target)..."
                            oninput="CloReportManager.updateCloActionTaken('${esc(coId)}', this.value)"
                            onchange="CloReportManager.updateCloActionTaken('${esc(coId)}', this.value)"
                            style="width:100%; font-size:0.78rem; padding:6px 8px; border-radius:6px; border:1px solid ${isFailed ? "var(--usep-danger-border, #fecaca)" : "var(--usep-border, #cbd5e1)"}; background:var(--usep-surface-subtle, #f8fafc); color:var(--usep-text, #0f172a); resize:vertical;">${esc(actionTakenVal)}</textarea>
                </div>
              </td>
            </tr>
          `;
        }).join("");
      }
    }

    renderActionPlansSection(outcomes, report, achMap);
    enhanceCoToolTableWithActionTaken(outcomes, report, achMap);
    enhanceCoToolTableWithEvidence(outcomes);
    applyLockState();
  }

  function updateCloActionPlanField(coId, fieldKey, value) {
    if (!coId || !fieldKey) return;
    const report = ensureCloReportData();
    if (!report.action_plans_by_clo[coId] || typeof report.action_plans_by_clo[coId] !== "object") {
      report.action_plans_by_clo[coId] = {};
    }
    report.action_plans_by_clo[coId][fieldKey] = value;
    report.auto_generated_by_clo[coId] = false;

    if (fieldKey === "concrete_actions") {
      const metric = getMetricForClo(coId);
      const ach = computeCloAchievementMap()[coId];
      const escapedId = (typeof CSS !== "undefined" && CSS && typeof CSS.escape === "function")
        ? CSS.escape(coId)
        : String(coId).replace(/["\\]/g, "\\$&");
      if (isCloFailedStandard(coId, metric, ach)) {
        report.action_taken_by_clo[coId] = value;
        report.actions_needed_by_clo[coId] = value;
        if (typeof document !== "undefined") {
          const atEl = document.querySelector(`[data-clo-action-taken="${escapedId}"]`);
          if (atEl && document.activeElement !== atEl && atEl.value !== value) atEl.value = value;
          const actEl = document.querySelector(`[data-clo-action="${escapedId}"]`);
          if (actEl && document.activeElement !== actEl && actEl.value !== value) actEl.value = value;
        }
      } else {
        report.actions_needed_by_clo[coId] = value;
        if (typeof document !== "undefined") {
          const actEl = document.querySelector(`[data-clo-action="${escapedId}"]`);
          if (actEl && document.activeElement !== actEl && actEl.value !== value) actEl.value = value;
        }
      }
      enhanceCoToolTableWithActionTaken((globalScope.blueprint && globalScope.blueprint.course_outcomes) || [], report, computeCloAchievementMap());
    }

    updateCloPillDom(coId, false);
    scheduleSave();
  }

  function updateCloRemark(coId, value) {
    if (!coId) return;
    const report = ensureCloReportData();
    report.remarks_by_clo[coId] = value;
    report.auto_generated_by_clo[coId] = false;
    updateCloPillDom(coId, false);
    scheduleSave();
  }

  function updateCloActionNeeded(coId, value) {
    if (!coId) return;
    const report = ensureCloReportData();
    report.actions_needed_by_clo[coId] = value;
    if (!report.action_plans_by_clo[coId] || typeof report.action_plans_by_clo[coId] !== "object") {
      report.action_plans_by_clo[coId] = {};
    }
    report.action_plans_by_clo[coId].concrete_actions = value;
    if (typeof document !== "undefined") {
      const escapedId = (typeof CSS !== "undefined" && CSS && typeof CSS.escape === "function")
        ? CSS.escape(coId)
        : String(coId).replace(/["\\]/g, "\\$&");
      const apEl = document.querySelector(`[data-clo-action-plan="${escapedId}"][data-ap-field="concrete_actions"]`);
      if (apEl && document.activeElement !== apEl && apEl.value !== value) apEl.value = value;
    }
    report.auto_generated_by_clo[coId] = false;
    updateCloPillDom(coId, false);
    scheduleSave();
  }

  function updateCloActionTaken(coId, value) {
    if (!coId) return;
    const report = ensureCloReportData();
    report.action_taken_by_clo[coId] = value;
    const metric = getMetricForClo(coId);
    const ach = computeCloAchievementMap()[coId];
    if (isCloFailedStandard(coId, metric, ach)) {
      report.actions_needed_by_clo[coId] = value;
      if (!report.action_plans_by_clo[coId] || typeof report.action_plans_by_clo[coId] !== "object") {
        report.action_plans_by_clo[coId] = {};
      }
      report.action_plans_by_clo[coId].concrete_actions = value;
      if (typeof document !== "undefined") {
        const escapedId = (typeof CSS !== "undefined" && CSS && typeof CSS.escape === "function")
          ? CSS.escape(coId)
          : String(coId).replace(/["\\]/g, "\\$&");
        const actEl = document.querySelector(`[data-clo-action="${escapedId}"]`);
        if (actEl && document.activeElement !== actEl && actEl.value !== value) {
          actEl.value = value;
        }
        const apEl = document.querySelector(`[data-clo-action-plan="${escapedId}"][data-ap-field="concrete_actions"]`);
        if (apEl && document.activeElement !== apEl && apEl.value !== value) {
          apEl.value = value;
        }
      }
    }
    report.auto_generated_by_clo[coId] = false;
    updateCloPillDom(coId, false);
    enhanceCoToolTableWithActionTaken((globalScope.blueprint && globalScope.blueprint.course_outcomes) || [], report, computeCloAchievementMap());
    scheduleSave();
  }

  function updateGeneralRemarks(value) {
    const report = ensureCloReportData();
    report.general_remarks = value;
    report.manual_general_remarks = true;
    scheduleSave();
  }

  function scheduleSave() {
    if (!globalScope.currentCourseId || !globalScope.blueprint) return;
    if (state.workflow && state.workflow.is_locked) return;
    state.dirty = true;
    state.lastError = null;
    updateSaveStatusBadge();
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
    }
    state.saveTimer = setTimeout(() => {
      state.saveTimer = null;
      saveNow();
    }, 500);
  }

  async function saveNow(opts = {}) {
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    const cid = globalScope.currentCourseId;
    const bp = globalScope.blueprint;
    if (!cid || !bp) return false;
    if (state.workflow && state.workflow.is_locked) return false;

    const cap = (bp.metadata && Array.isArray(bp.metadata.course_assessment_plan))
      ? bp.metadata.course_assessment_plan
      : [];
    const cloReport = ensureCloReportData();

    state.saving = true;
    state.lastError = null;
    updateSaveStatusBadge();

    try {
      const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/clo-report`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        keepalive: Boolean(opts.keepalive),
        body: JSON.stringify({
          course_assessment_plan: cap,
          clo_report: cloReport
        })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.success === false) {
        throw new Error(data.error || `Save failed (${res.status})`);
      }
      if (data.clo_report && typeof data.clo_report === "object") {
        bp.clo_report = data.clo_report;
      }
      if (data.clo_report_workflow) {
        state.workflow = data.clo_report_workflow;
      }
      state.dirty = false;
      state.saving = false;
      state.lastSavedAt = (data.clo_report && data.clo_report.updated_at) || new Date().toISOString();
      if (typeof globalScope.invalidateCourseCache === "function") {
        globalScope.invalidateCourseCache(cid);
      }
      updateSaveStatusBadge();
      if (opts.manual) {
        renderWorkflowBar();
        toast("✓ CLO Report saved.", "success");
      }
      return true;
    } catch (err) {
      state.saving = false;
      state.lastError = err.message || "Save failed";
      updateSaveStatusBadge();
      if (opts.manual) {
        toast("⚠ " + state.lastError, "error");
      }
      return false;
    }
  }

  async function flushPendingSave() {
    const hadTimer = Boolean(state.saveTimer);
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    if ((state.dirty || hadTimer) && globalScope.currentCourseId && globalScope.blueprint && !(state.workflow && state.workflow.is_locked)) {
      return await saveNow({ keepalive: true });
    }
    return true;
  }

  async function loadForActiveCourse(options = {}) {
    const cid = options.courseId || globalScope.currentCourseId;
    const forceSync = Boolean(options.forceSync);
    const fromScoreChange = Boolean(options.fromScoreChange);
    if (!cid || !globalScope.blueprint) {
      state.workflow = null;
      state.cloMetrics = null;
      state.evidenceIndex = null;
      state.generationSource = "";
      renderWorkflowBar();
      renderNarratives();
      return null;
    }

    // Preserve local unsaved edits if reloading the same course without forceSync
    if (!forceSync && state.courseId === cid && state.dirty) {
      await flushPendingSave();
    }

    // Ensure pending Class Record score deltas are persisted before fetching fresh narratives
    if (!forceSync && !fromScoreChange && typeof globalScope.flushPendingCourseChangesBeforeAction === "function") {
      try {
        await globalScope.flushPendingCourseChangesBeforeAction();
      } catch (_) {}
    }

    const seq = ++state.loadSeq;
    state.courseId = cid;
    state.loading = true;

    try {
      const qs = forceSync ? "?force_sync=1" : "";
      const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/clo-report${qs}`);
      if (seq !== state.loadSeq || cid !== globalScope.currentCourseId) return null;
      if (!res.ok) {
        renderWorkflowBar();
        renderNarratives();
        return null;
      }
      const data = await res.json();
      if (seq !== state.loadSeq || cid !== globalScope.currentCourseId) return null;

      const bp = globalScope.blueprint;
      if (!bp) return null;
      if (!bp.metadata) bp.metadata = {};

      if (Array.isArray(data.course_assessment_plan) && (data.course_assessment_plan.length > 0 || forceSync)) {
        bp.metadata.course_assessment_plan = data.course_assessment_plan;
      }
      if (data.clo_report && typeof data.clo_report === "object") {
        bp.clo_report = data.clo_report;
      }
      if (forceSync && Array.isArray(data.synced_outcomes) && data.synced_outcomes.length > 0) {
        bp.course_outcomes = data.synced_outcomes;
      }

      state.workflow = data.clo_report_workflow || state.workflow || null;
      state.syncedOutcomes = Array.isArray(data.synced_outcomes) ? data.synced_outcomes : [];
      state.syncedAssessments = Array.isArray(data.synced_assessments) ? data.synced_assessments : [];
      state.cloMetrics = data.clo_metrics !== undefined ? data.clo_metrics : state.cloMetrics;
      state.evidenceIndex = data.evidence_index || data.assessment_evidence || state.evidenceIndex || null;
      state.generationSource = data.generation_source
        || (bp.clo_report && bp.clo_report.generation_source)
        || "";
      state.approvedSyllabus = data.approved_syllabus || null;
      state.dirty = false;
      state.lastError = null;
      state.lastSavedAt = (bp.clo_report && bp.clo_report.updated_at) || state.lastSavedAt;

      ensureCloReportData();
      if (!fromScoreChange && typeof globalScope.renderLiveGradebookAndReports === "function") {
        globalScope.renderLiveGradebookAndReports();
      }
      renderWorkflowBar();
      renderNarratives();
      if (forceSync) {
        toast("✓ CLO Report synced with approved syllabus.", "success");
      }
      return data;
    } catch (err) {
      console.warn("CloReportManager.loadForActiveCourse error:", err);
      renderWorkflowBar();
      renderNarratives();
      return null;
    } finally {
      if (seq === state.loadSeq) {
        state.loading = false;
      }
    }
  }

  async function syncFromApprovedSyllabus() {
    const cid = globalScope.currentCourseId;
    if (!cid || !globalScope.blueprint) {
      toast("Please select an approved course first.", "warning");
      return null;
    }
    if (!isSyllabusApproved()) {
      toast("Course syllabus must be approved before syncing the CLO Report.", "warning");
      return null;
    }
    if (state.workflow && state.workflow.is_locked) {
      toast("CLO Report is locked during review.", "warning");
      return null;
    }

    await flushPendingSave();
    if (typeof globalScope.flushPendingCourseChangesBeforeAction === "function") {
      try {
        await globalScope.flushPendingCourseChangesBeforeAction();
      } catch (_) {}
    }

    const btn = typeof document !== "undefined" ? document.getElementById("btnSyncCloReport") : null;
    const origLabel = btn ? btn.innerHTML : "🔄 Sync Approved Syllabus";
    if (btn) {
      btn.disabled = true;
      btn.textContent = "⏳ Syncing & Generating...";
    }

    const seq = ++state.loadSeq;
    state.courseId = cid;
    state.loading = true;

    try {
      const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/clo-report/sync`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          force_sync: true,
          regenerate_narratives: true,
          use_ai: true
        })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.success === false) {
        throw new Error(data.error || `Sync failed (${res.status})`);
      }
      if (seq !== state.loadSeq || cid !== globalScope.currentCourseId) return null;

      const bp = globalScope.blueprint;
      if (!bp) return null;
      if (!bp.metadata) bp.metadata = {};

      if (Array.isArray(data.course_assessment_plan)) {
        bp.metadata.course_assessment_plan = data.course_assessment_plan;
      }
      if (data.clo_report && typeof data.clo_report === "object") {
        bp.clo_report = data.clo_report;
      }
      if (Array.isArray(data.synced_outcomes) && data.synced_outcomes.length > 0) {
        bp.course_outcomes = data.synced_outcomes;
      }

      state.workflow = data.clo_report_workflow || state.workflow;
      state.syncedOutcomes = Array.isArray(data.synced_outcomes) ? data.synced_outcomes : [];
      state.syncedAssessments = Array.isArray(data.synced_assessments) ? data.synced_assessments : [];
      state.cloMetrics = data.clo_metrics !== undefined ? data.clo_metrics : null;
      state.evidenceIndex = data.evidence_index || data.assessment_evidence || null;
      state.generationSource = data.generation_source
        || (bp.clo_report && bp.clo_report.generation_source)
        || "";
      state.approvedSyllabus = data.approved_syllabus || state.approvedSyllabus;
      state.dirty = false;
      state.lastError = null;
      state.lastSavedAt = (bp.clo_report && bp.clo_report.updated_at) || new Date().toISOString();

      if (typeof globalScope.invalidateCourseCache === "function") {
        globalScope.invalidateCourseCache(cid);
      }

      ensureCloReportData();
      if (typeof globalScope.renderLiveGradebookAndReports === "function") {
        globalScope.renderLiveGradebookAndReports();
      }
      renderWorkflowBar();
      renderNarratives();
      toast("✓ Synced approved syllabus & auto-generated CLO Remarks and Actions Needed", "success");
      return data;
    } catch (err) {
      toast("⚠ " + (err.message || "Failed to sync approved syllabus"), "error");
      return null;
    } finally {
      if (seq === state.loadSeq) {
        state.loading = false;
      }
      const liveBtn = typeof document !== "undefined" ? document.getElementById("btnSyncCloReport") : null;
      if (liveBtn) {
        liveBtn.innerHTML = origLabel;
        liveBtn.disabled = Boolean(state.workflow && state.workflow.is_locked);
      }
    }
  }

  function onClassRecordScoresChanged() {
    const cid = globalScope.currentCourseId;
    if (!cid || !globalScope.blueprint) return;
    if (!isSyllabusApproved()) return;
    if (state.workflow && state.workflow.is_locked) return;

    if (state.scoreRefreshTimer) {
      clearTimeout(state.scoreRefreshTimer);
    }
    state.scoreRefreshTimer = setTimeout(async () => {
      state.scoreRefreshTimer = null;
      const activeCid = globalScope.currentCourseId;
      if (!activeCid || activeCid !== cid || !globalScope.blueprint) return;
      if (state.workflow && state.workflow.is_locked) return;
      if (typeof globalScope.flushPendingCourseChangesBeforeAction === "function") {
        try {
          await globalScope.flushPendingCourseChangesBeforeAction();
        } catch (_) {}
      }
      if (activeCid !== globalScope.currentCourseId) return;
      await loadForActiveCourse({ courseId: activeCid, fromScoreChange: true });
    }, 900);
  }

  function ensureDialogModal() {
    let modal = document.getElementById("cloReportActionModal");
    if (modal) return modal;
    modal = document.createElement("div");
    modal.id = "cloReportActionModal";
    modal.className = "modal-overlay";
    modal.style.cssText = "display:none; position:fixed; inset:0; background:rgba(15,23,42,0.62); z-index:99998; align-items:center; justify-content:center;";
    modal.onclick = (e) => {
      if (e.target === modal) closeActionModal();
    };
    modal.innerHTML = `
      <div class="modal-box" style="background:var(--usep-surface, #ffffff); color:var(--usep-text, #0f172a); border:1px solid var(--usep-border, #cbd5e1); border-radius:14px; width:94%; max-width:520px; overflow:hidden; box-shadow:var(--usep-shadow-modal, 0 24px 48px rgba(0,0,0,0.28)); margin:auto;">
        <div style="padding:14px 18px; background:var(--usep-header-gradient, linear-gradient(135deg, #7f1d1d 0%, #1e3a8a 100%)); color:#ffffff; display:flex; justify-content:space-between; align-items:center;">
          <h3 id="cloModalTitle" style="margin:0; font-size:1rem; font-weight:700; color:#ffffff;">CLO Report Action</h3>
          <button type="button" onclick="CloReportManager.closeActionModal()" style="background:rgba(255,255,255,0.2); border:none; color:#ffffff; font-size:1.2rem; border-radius:6px; width:28px; height:28px; cursor:pointer;">&times;</button>
        </div>
        <div style="padding:16px 18px; display:flex; flex-direction:column; gap:10px;">
          <div id="cloModalDesc" style="font-size:0.83rem; color:var(--usep-text-secondary, #475569);"></div>
          <div>
            <label id="cloModalRemarksLabel" for="cloModalRemarksInput" style="display:block; font-size:0.78rem; font-weight:700; color:var(--usep-text, #0f172a); margin-bottom:4px;">Notes / Remarks</label>
            <textarea id="cloModalRemarksInput" rows="3" style="width:100%; padding:8px 10px; border-radius:8px; border:1px solid var(--usep-border, #cbd5e1); background:var(--usep-surface-subtle, #f8fafc); color:var(--usep-text, #0f172a); font-size:0.83rem;"></textarea>
          </div>
          <div id="cloModalSigPreview" style="display:none; padding:8px 10px; border-radius:8px; background:var(--usep-surface-subtle, #f8fafc); border:1px dashed var(--usep-border, #cbd5e1); font-size:0.75rem; color:var(--usep-text-secondary, #475569);"></div>
          <div id="cloModalError" style="display:none; padding:8px 10px; border-radius:8px; background:var(--usep-danger-bg, #fee2e2); color:var(--usep-danger-dark, #991b1b); font-size:0.78rem; font-weight:600;"></div>
        </div>
        <div style="padding:12px 18px; background:var(--usep-surface-subtle, #f8fafc); border-top:1px solid var(--usep-border-subtle, #e2e8f0); display:flex; justify-content:flex-end; gap:8px;">
          <button type="button" class="btn btn-light btn-sm" onclick="CloReportManager.closeActionModal()">Cancel</button>
          <button type="button" id="cloModalConfirmBtn" class="btn btn-primary btn-sm" style="font-weight:700;">Confirm</button>
        </div>
      </div>
    `;
    document.body.appendChild(modal);
    return modal;
  }

  function closeActionModal() {
    const modal = document.getElementById("cloReportActionModal");
    if (modal) modal.style.display = "none";
  }

  function openSubmitModal() {
    if (!isSyllabusApproved()) {
      toast("Course syllabus must be approved before submitting the CLO Report.", "warning");
      return;
    }
    const wf = state.workflow || {};
    const targetReviewer = wf.target_reviewer_label || (wf.is_owner_program_head ? "Associate Dean" : "Program Head");
    const modal = ensureDialogModal();
    document.getElementById("cloModalTitle").textContent = "📤 Submit CLO Report for Review";
    document.getElementById("cloModalDesc").innerHTML =
      `This will submit the Course Assessment Plan, CLO Evaluation Result, and Remarks to the <strong>${esc(targetReviewer)}</strong> for review and approval.`;
    document.getElementById("cloModalRemarksLabel").textContent = "Submission Notes (Optional)";
    const ta = document.getElementById("cloModalRemarksInput");
    ta.value = "";
    ta.placeholder = "Optional notes for reviewer...";
    const errEl = document.getElementById("cloModalError");
    errEl.style.display = "none";

    const sig = getUserSignatureData();
    const sigWrap = document.getElementById("cloModalSigPreview");
    if (sig) {
      sigWrap.style.display = "block";
      sigWrap.innerHTML = `<div style="margin-bottom:4px; font-weight:700;">Attached E-Signature:</div><img src="${esc(sig)}" alt="Signature" style="max-height:40px; background:#ffffff; padding:3px; border-radius:4px;" />`;
    } else {
      sigWrap.style.display = "none";
    }

    const btn = document.getElementById("cloModalConfirmBtn");
    btn.className = "btn btn-primary btn-sm";
    btn.textContent = "📤 Confirm & Submit";
    btn.disabled = false;
    btn.onclick = async () => {
      btn.disabled = true;
      const ok = await submitCloReport({ notes: ta.value.trim(), signature_data: sig });
      btn.disabled = false;
      if (ok) closeActionModal();
    };
    modal.style.display = "flex";
  }

  async function submitCloReport(opts = {}) {
    const cid = opts.courseId || globalScope.currentCourseId;
    if (!cid) return false;
    await flushPendingSave();

    const notes = opts.notes !== undefined ? String(opts.notes) : "";
    const sigData = opts.signature_data !== undefined ? opts.signature_data : getUserSignatureData();

    try {
      const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/clo-report/submit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ notes, signature_data: sigData })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.success === false) {
        const msg = data.error || `Failed to submit CLO Report (${res.status})`;
        const errEl = document.getElementById("cloModalError");
        if (errEl && document.getElementById("cloReportActionModal")?.style.display === "flex") {
          errEl.textContent = msg;
          errEl.style.display = "block";
        } else {
          toast("⚠ " + msg, "error");
        }
        return false;
      }
      state.workflow = data.clo_report_workflow || data.workflow || state.workflow;
      state.dirty = false;
      if (typeof globalScope.invalidateCourseCache === "function") {
        globalScope.invalidateCourseCache(cid);
      }
      renderWorkflowBar();
      toast(data.message || "✓ CLO Report submitted for review.", "success");
      if (typeof globalScope.loadApprovalRequests === "function") {
        globalScope.loadApprovalRequests(true, true);
      }
      loadPortalReports(true);
      return true;
    } catch (err) {
      toast("⚠ " + (err.message || "Submit failed"), "error");
      return false;
    }
  }

  function reset() {
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    if (state.scoreRefreshTimer) {
      clearTimeout(state.scoreRefreshTimer);
      state.scoreRefreshTimer = null;
    }
    state.courseId = null;
    state.workflow = null;
    state.syncedOutcomes = [];
    state.syncedAssessments = [];
    state.cloMetrics = null;
    state.evidenceIndex = null;
    state.generationSource = "";
    state.approvedSyllabus = null;
    state.dirty = false;
    state.saving = false;
    state.loading = false;
    state.lastSavedAt = null;
    state.lastError = null;
    const wfCard = document.getElementById("cloReportWorkflowCard");
    if (wfCard) wfCard.innerHTML = "";
    const tbody = document.getElementById("cloReportNarrativesBody");
    if (tbody) tbody.innerHTML = "";
    const overallEl = document.getElementById("cloReportGeneralRemarks");
    if (overallEl) overallEl.value = "";
    const apContainer = document.getElementById("cloReportActionPlansContainer");
    if (apContainer) apContainer.innerHTML = "";
    const srcBadge = document.getElementById("cloReportNarrativeSourceBadge");
    if (srcBadge) srcBadge.innerHTML = "";
  }

  function onTab4Rendered() {
    renderWorkflowBar();
    renderNarratives();
  }

  // ==================== PORTAL VIEW: CLO REPORTS IN APPROVALS ====================
  function updatePortalCountersAndBadges() {
    const p = state.portal;
    const setText = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.textContent = String(val);
    };

    const actionCount = p.pendingActionForMe.length;
    const subCount = p.mySubmittedCloReports.length;
    const allItems = p.institutionalCloReports.length > 0 ? p.institutionalCloReports : p.mySubmittedCloReports;

    setText("countCloActionRequired", actionCount);
    setText("countCloMySubmissions", subCount);
    setText("countCloAllReports", p.institutionalCloReports.length);

    const totalForTab = p.institutionalCloReports.length > 0
      ? p.institutionalCloReports.length
      : (actionCount + subCount);
    setText("countPortalCloReports", totalForTab);

    const badge = document.getElementById("portalCloReportsBadge");
    if (badge) {
      const pendingBadgeCount = p.pendingCount || actionCount;
      badge.textContent = String(pendingBadgeCount);
      badge.style.display = pendingBadgeCount > 0 ? "inline-block" : "none";
    }

    // KPI counts
    const pendingItems = allItems.filter((c) => {
      const st = String((c.clo_report_workflow && c.clo_report_workflow.status) || c.clo_report_status || "").toLowerCase();
      return st === "for_program_head" || st === "for_associate_dean";
    });
    const approvedItems = allItems.filter((c) => {
      const st = String((c.clo_report_workflow && c.clo_report_workflow.status) || c.clo_report_status || "").toLowerCase();
      return st === "approved";
    });
    const returnedItems = allItems.filter((c) => {
      const st = String((c.clo_report_workflow && c.clo_report_workflow.status) || c.clo_report_status || "").toLowerCase();
      return st === "returned";
    });

    setText("statTotalCloReports", allItems.length);
    setText("statPendingCloReports", pendingItems.length);
    setText("statApprovedCloReports", approvedItems.length);
    setText("statReturnedCloReports", returnedItems.length);

    if (globalScope.approvalsState) {
      globalScope.approvalsState.pendingCloActionForMe = p.pendingActionForMe;
    }
  }

  async function loadPortalReports(isBackground = false) {
    const p = state.portal;
    p.loading = true;
    try {
      const res = await fetch("/api/workflow/clo-reports");
      if (!res.ok) return;
      const data = await res.json();
      p.pendingActionForMe = Array.isArray(data.pending_action_for_me) ? data.pending_action_for_me : [];
      p.mySubmittedCloReports = Array.isArray(data.my_submitted_clo_reports) ? data.my_submitted_clo_reports : [];
      p.institutionalCloReports = Array.isArray(data.institutional_clo_reports) ? data.institutional_clo_reports : [];
      p.pendingCount = Number(data.pending_count !== undefined ? data.pending_count : p.pendingActionForMe.length) || 0;

      if (!p.loadedOnce && !isBackground) {
        if (p.pendingActionForMe.length > 0) p.filter = "action";
        else if (p.mySubmittedCloReports.length > 0) p.filter = "submissions";
        else if (p.institutionalCloReports.length > 0) p.filter = "all";
        p.loadedOnce = true;
      }

      const btnAll = document.getElementById("btnFilterCloAll");
      if (btnAll) {
        const canViewAll = p.institutionalCloReports.length > 0 || Boolean(globalScope.approvalsState && globalScope.approvalsState.canViewInstitutional);
        btnAll.style.display = canViewAll ? "inline-block" : "none";
      }

      updatePortalCountersAndBadges();
      renderPortalReports();
    } catch (err) {
      console.warn("CloReportManager.loadPortalReports error:", err);
    } finally {
      p.loading = false;
    }
  }

  function switchPortalFilter(filt) {
    state.portal.filter = filt || "action";
    document.getElementById("btnFilterCloAction")?.classList.toggle("active", state.portal.filter === "action");
    document.getElementById("btnFilterCloSubmissions")?.classList.toggle("active", state.portal.filter === "submissions");
    document.getElementById("btnFilterCloAll")?.classList.toggle("active", state.portal.filter === "all");
    renderPortalReports();
  }

  function renderPortalReports() {
    const container = document.getElementById("portalCloReportsListContainer");
    if (!container) return;

    const p = state.portal;
    document.getElementById("btnFilterCloAction")?.classList.toggle("active", p.filter === "action");
    document.getElementById("btnFilterCloSubmissions")?.classList.toggle("active", p.filter === "submissions");
    document.getElementById("btnFilterCloAll")?.classList.toggle("active", p.filter === "all");

    let items = [];
    if (p.filter === "action") items = p.pendingActionForMe;
    else if (p.filter === "submissions") items = p.mySubmittedCloReports;
    else items = p.institutionalCloReports;

    const statusFilt = document.getElementById("cloPortalStatusFilter")?.value || "all";
    const query = (document.getElementById("cloPortalSearchInput")?.value || "").trim().toLowerCase();

    items = (items || []).filter((c) => {
      const wf = c.clo_report_workflow || {};
      const st = String(wf.status || c.clo_report_status || "draft").toLowerCase();
      if (statusFilt !== "all" && st !== statusFilt) return false;
      if (query) {
        const hay = `${c.course_code || ""} ${c.course_title || ""} ${c.section || ""} ${c.faculty_name || ""} ${c.owner || ""} ${c.program_code || ""} ${c.semester_ay || ""}`.toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });

    const summaryEl = document.getElementById("cloPortalSummaryText");
    if (summaryEl) summaryEl.textContent = `Showing ${items.length} CLO Report(s).`;

    if (items.length === 0) {
      container.innerHTML = `
        <div class="card" style="text-align:center; padding:34px 20px; background:var(--usep-surface, #ffffff); border:1px solid var(--usep-border, #cbd5e1); color:var(--usep-muted, #64748b);">
          <div style="font-size:2.2rem; margin-bottom:8px;">${p.filter === "action" ? "🎉" : "📊"}</div>
          <h3 style="margin:0 0 4px; color:var(--usep-text, #1e293b);">
            ${p.filter === "action" ? "No CLO Reports awaiting your review." : (p.filter === "submissions" ? "No submitted CLO Reports found." : "No CLO Reports match the current filters.")}
          </h3>
          <p style="font-size:0.82rem; margin:0;">
            Open an approved course's Step 9 CLO Report to edit remarks and submit it for Program Head / Associate Dean review.
          </p>
        </div>
      `;
      return;
    }

    const canAccessFaculty = !(globalScope.CURRENT_USER && globalScope.CURRENT_USER.can_access_faculty_tools === false);

    container.innerHTML = items.map((c) => {
      const cid = c.id || c.course_id || "";
      const wf = c.clo_report_workflow || {};
      const st = String(wf.status || c.clo_report_status || "draft").toLowerCase();
      const meta = getStatusMeta(st);
      const isOwnerPH = Boolean(wf.is_owner_program_head);
      const targetReviewer = wf.target_reviewer_label || (isOwnerPH ? "Associate Dean" : "Program Head");
      const canReview = Boolean(c.user_can_review !== undefined ? c.user_can_review : wf.can_review);
      const submittedStr = wf.submitted_at ? fmtTime(wf.submitted_at) : "Not yet submitted";
      const approvedStr = wf.approved_at ? fmtTime(wf.approved_at) : "";

      return `
        <div class="card" style="border:1.5px solid ${canReview ? "var(--usep-success-bright, #16a34a)" : "var(--usep-border, #cbd5e1)"}; background:var(--usep-surface, #ffffff); border-radius:10px; padding:16px 18px;">
          <div style="display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:10px; margin-bottom:10px;">
            <div>
              <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                <h3 style="margin:0; font-size:1.05rem; color:var(--usep-text, #0f172a);">${esc(c.course_code || "Course")}: ${esc(c.course_title || "")}</h3>
                <span class="badge" style="background:${meta.bg}; color:${meta.color}; border:1px solid ${meta.border}; font-weight:800; font-size:0.74rem; padding:3px 9px; border-radius:999px;">
                  ${esc(wf.status_label || meta.label)}
                </span>
                ${canReview ? `<span class="badge" style="background:var(--usep-success, #15803d); color:#ffffff; font-weight:800; font-size:0.7rem; padding:3px 8px; border-radius:6px;">✍️ REVIEW REQUIRED</span>` : ""}
              </div>
              <div style="font-size:0.8rem; color:var(--usep-text-secondary, #475569); margin-top:4px;">
                <strong>Section:</strong> ${esc(c.section || "—")} &bull; <strong>Term:</strong> ${esc(c.semester_ay || "—")}
                ${c.program_code ? ` &bull; <strong>Program:</strong> ${esc(c.program_code)}` : ""}
              </div>
            </div>
            <div style="text-align:right; font-size:0.76rem; color:var(--usep-muted, #64748b);">
              <div>
                <strong>Faculty:</strong> <span style="color:var(--usep-text, #0f172a);">${esc(c.faculty_name || c.owner || "—")}</span>
                ${isOwnerPH ? `<span class="badge" style="background:var(--usep-info-bg, #dbeafe); color:var(--usep-info-dark, #1e40af); font-size:0.66rem; margin-left:4px;">Program Head</span>` : ""}
              </div>
              <div><strong>Target Reviewer:</strong> <span style="color:var(--usep-text, #0f172a); font-weight:700;">${esc(targetReviewer)}</span></div>
              <div><strong>Submitted:</strong> ${esc(submittedStr)}</div>
              ${approvedStr ? `<div><strong>Approved:</strong> ${esc(approvedStr)}${wf.approved_by_name ? ` (${esc(wf.approved_by_name)})` : ""}</div>` : ""}
            </div>
          </div>

          ${wf.submission_notes ? `
            <div style="margin-bottom:8px; padding:7px 10px; border-radius:6px; background:var(--usep-surface-subtle, #f8fafc); border:1px solid var(--usep-border-subtle, #e2e8f0); font-size:0.78rem; color:var(--usep-text-secondary, #334155);">
              <strong>Faculty Notes:</strong> "${esc(wf.submission_notes)}"
            </div>
          ` : ""}

          ${wf.return_remarks && st === "returned" ? `
            <div style="margin-bottom:8px; padding:7px 10px; border-radius:6px; background:var(--usep-danger-bg, #fee2e2); border:1px solid var(--usep-danger-border, #fecaca); font-size:0.78rem; color:var(--usep-danger-dark, #991b1b);">
              <strong>Return Remarks:</strong> ${esc(wf.return_remarks)}
            </div>
          ` : ""}

          <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; padding-top:10px; border-top:1px solid var(--usep-border-subtle, #e2e8f0);">
            <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
              ${canAccessFaculty ? `
                <button type="button" class="btn btn-sm btn-outline-primary" style="font-weight:700;" onclick="CloReportManager.openCloReport('${esc(cid)}')">
                  📊 Open CLO Report
                </button>
              ` : `<span style="font-size:0.75rem; color:var(--usep-muted, #64748b); font-style:italic;">Staff Oversight Mode</span>`}
            </div>
            <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
              ${canReview ? `
                <button type="button" class="btn btn-sm btn-success" style="font-weight:700;" onclick="CloReportManager.openReviewModal('${esc(cid)}', 'approve')">
                  ✅ Approve
                </button>
                <button type="button" class="btn btn-sm btn-warning" style="font-weight:700; color:#0f172a;" onclick="CloReportManager.openReviewModal('${esc(cid)}', 'return')">
                  ↩️ Return
                </button>
              ` : ""}
            </div>
          </div>
        </div>
      `;
    }).join("");
  }

  async function openCloReport(courseId) {
    if (!courseId) return;
    if (typeof globalScope.openCourseFromRequest === "function") {
      await globalScope.openCourseFromRequest(courseId, "tab-cloreport");
    } else if (typeof globalScope.loadCourse === "function") {
      await globalScope.loadCourse(courseId);
      if (typeof globalScope.switchTab === "function") globalScope.switchTab("tab-cloreport");
    }
  }

  function openReviewModal(courseId, decision) {
    const isReturn = decision === "return";
    const modal = ensureDialogModal();
    document.getElementById("cloModalTitle").textContent = isReturn ? "↩️ Return CLO Report for Revision" : "✅ Approve CLO Report";
    document.getElementById("cloModalDesc").textContent = isReturn
      ? "Provide clear revision remarks explaining what the faculty needs to update in the CLO Report."
      : "Approve and seal this CLO Report. Optional approval remarks may be included below.";
    document.getElementById("cloModalRemarksLabel").textContent = isReturn
      ? "Revision Remarks (Required)"
      : "Approval Remarks (Optional)";
    const ta = document.getElementById("cloModalRemarksInput");
    ta.value = "";
    ta.placeholder = isReturn ? "Enter required remarks for faculty..." : "Optional approval remarks...";
    const errEl = document.getElementById("cloModalError");
    errEl.style.display = "none";

    const sig = getUserSignatureData();
    const sigWrap = document.getElementById("cloModalSigPreview");
    if (!isReturn && sig) {
      sigWrap.style.display = "block";
      sigWrap.innerHTML = `<div style="margin-bottom:4px; font-weight:700;">Attached E-Signature:</div><img src="${esc(sig)}" alt="Signature" style="max-height:40px; background:#ffffff; padding:3px; border-radius:4px;" />`;
    } else {
      sigWrap.style.display = "none";
    }

    const btn = document.getElementById("cloModalConfirmBtn");
    btn.className = isReturn ? "btn btn-warning btn-sm" : "btn btn-success btn-sm";
    btn.textContent = isReturn ? "↩️ Confirm Return" : "✅ Confirm Approval";
    btn.disabled = false;
    btn.onclick = async () => {
      const remarks = ta.value.trim();
      if (isReturn && !remarks) {
        errEl.textContent = "Remarks are required when returning a CLO Report for revision.";
        errEl.style.display = "block";
        ta.focus();
        return;
      }
      btn.disabled = true;
      const ok = await reviewReport(courseId, decision, remarks, isReturn ? "" : sig);
      btn.disabled = false;
      if (ok) closeActionModal();
    };
    modal.style.display = "flex";
  }

  async function reviewReport(courseId, decision, remarks = "", signatureData = "") {
    if (!courseId) return false;
    if (decision === "return" && !String(remarks || "").trim()) {
      toast("Remarks are required when returning a CLO Report.", "warning");
      return false;
    }
    try {
      const res = await fetch(`/api/courses/${encodeURIComponent(courseId)}/clo-report/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          decision,
          remarks: String(remarks || "").trim(),
          signature_data: signatureData || ""
        })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.success === false) {
        const msg = data.error || `Review action failed (${res.status})`;
        const errEl = document.getElementById("cloModalError");
        if (errEl && document.getElementById("cloReportActionModal")?.style.display === "flex") {
          errEl.textContent = msg;
          errEl.style.display = "block";
        } else {
          toast("⚠ " + msg, "error");
        }
        return false;
      }
      if (typeof globalScope.invalidateCourseCache === "function") {
        globalScope.invalidateCourseCache(courseId);
      }
      if (courseId === globalScope.currentCourseId) {
        state.workflow = data.clo_report_workflow || data.workflow || state.workflow;
        renderWorkflowBar();
      }
      toast(data.message || (decision === "approve" ? "✓ CLO Report approved." : "↩️ CLO Report returned."), "success");
      await loadPortalReports(true);
      if (typeof globalScope.loadApprovalRequests === "function") {
        globalScope.loadApprovalRequests(true, true);
      }
      return true;
    } catch (err) {
      toast("⚠ " + (err.message || "Review failed"), "error");
      return false;
    }
  }

  globalScope.addEventListener("beforeunload", () => {
    if (state.dirty && globalScope.currentCourseId && globalScope.blueprint && !(state.workflow && state.workflow.is_locked)) {
      flushPendingSave();
    }
  });

  globalScope.CloReportManager = {
    loadForActiveCourse,
    scheduleSave,
    flushPendingSave,
    saveNow,
    syncFromApprovedSyllabus,
    onClassRecordScoresChanged,
    submitCloReport,
    openSubmitModal,
    closeActionModal,
    updateCloRemark,
    updateCloActionNeeded,
    updateCloActionTaken,
    updateCloActionPlanField,
    formatActionPlanText,
    updateGeneralRemarks,
    renderWorkflowBar,
    renderNarratives,
    applyLockState,
    onTab4Rendered,
    reset,
    loadPortalReports,
    switchPortalFilter,
    renderPortalReports,
    openCloReport,
    openReviewModal,
    reviewReport,
    getState: () => state
  };
})(window);
