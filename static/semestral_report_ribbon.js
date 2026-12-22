(function (global) {
  "use strict";

  var TRANSMUTED_BRACKETS = [
    "1.00", "1.25", "1.50", "1.75", "2.00",
    "2.25", "2.50", "2.75", "3.00", "5.00",
    "INC", "DRP"
  ];

  var _state = {
    options: null,
    lastReport: null,
    modalEl: null,
    keydownBound: false,
    stylesInjected: false
  };

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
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
      ".semestral-report-ribbon{display:flex;flex-wrap:wrap;align-items:flex-end;gap:12px;padding:14px 18px;margin-bottom:16px;border-radius:12px;border:1px solid #cbd5e1;background:linear-gradient(135deg,#f8fafc 0%,#eff6ff 100%);color:#0f172a;box-shadow:0 2px 8px rgba(15,23,42,.06);}",
      "[data-theme='dark'] .semestral-report-ribbon{background:linear-gradient(135deg,#111827 0%,#1e293b 100%);border-color:#334155;color:#f1f5f9;}",
      ".srr-ribbon-head{display:flex;flex-direction:column;gap:2px;margin-right:auto;min-width:210px;}",
      ".srr-ribbon-title{font-size:14px;font-weight:700;color:#1e3a8a;display:flex;align-items:center;gap:6px;}",
      "[data-theme='dark'] .srr-ribbon-title{color:#93c5fd;}",
      ".srr-ribbon-sub{font-size:11.5px;color:#475569;}",
      "[data-theme='dark'] .srr-ribbon-sub{color:#94a3b8;}",
      ".srr-field{display:flex;flex-direction:column;gap:4px;min-width:140px;}",
      ".srr-field label{font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:#475569;}",
      "[data-theme='dark'] .srr-field label{color:#cbd5e1;}",
      ".srr-select{padding:7px 10px;border-radius:8px;border:1px solid #cbd5e1;background:#ffffff;color:#0f172a;font-size:12.5px;font-weight:500;}",
      "[data-theme='dark'] .srr-select{background:#0f172a;border-color:#475569;color:#f8fafc;}",
      ".srr-btn{padding:8px 14px;border-radius:8px;border:1px solid transparent;font-size:12.5px;font-weight:600;cursor:pointer;display:inline-flex;align-items:center;gap:6px;white-space:nowrap;transition:filter .15s ease,transform .1s ease;}",
      ".srr-btn:hover{filter:brightness(1.06);}",
      ".srr-btn:disabled{opacity:.6;cursor:not-allowed;}",
      ".srr-btn-primary{background:#1e3a8a;color:#ffffff;}",
      "[data-theme='dark'] .srr-btn-primary{background:#2563eb;color:#ffffff;}",
      ".srr-btn-pdf{background:#b91c1c;color:#ffffff;}",
      ".srr-btn-docx{background:#1d4ed8;color:#ffffff;}",
      ".srr-btn-xlsx{background:#047857;color:#ffffff;}",
      ".srr-btn-close{background:#e2e8f0;color:#0f172a;}",
      "[data-theme='dark'] .srr-btn-close{background:#334155;color:#f8fafc;}",
      ".srr-modal-backdrop{position:fixed;inset:0;z-index:10050;background:rgba(15,23,42,.62);display:flex;align-items:center;justify-content:center;padding:18px;backdrop-filter:blur(2px);}",
      ".srr-modal{width:min(1220px,100%);max-height:92vh;display:flex;flex-direction:column;border-radius:14px;background:#ffffff;color:#0f172a;border:1px solid #cbd5e1;box-shadow:0 24px 64px rgba(15,23,42,.35);overflow:hidden;}",
      "[data-theme='dark'] .srr-modal{background:#0f172a;color:#f1f5f9;border-color:#334155;}",
      ".srr-modal-header{padding:16px 20px;border-bottom:1px solid #e2e8f0;background:#f8fafc;display:flex;flex-wrap:wrap;align-items:center;gap:12px;justify-content:space-between;}",
      "[data-theme='dark'] .srr-modal-header{background:#1e293b;border-bottom-color:#334155;}",
      ".srr-modal-body{padding:18px 20px;overflow-y:auto;display:flex;flex-direction:column;gap:16px;}",
      ".srr-kpi-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;}",
      ".srr-kpi-card{padding:12px 14px;border-radius:10px;border:1px solid #e2e8f0;background:#f8fafc;}",
      "[data-theme='dark'] .srr-kpi-card{background:#1e293b;border-color:#334155;}",
      ".srr-kpi-label{font-size:11px;font-weight:600;color:#64748b;text-transform:uppercase;letter-spacing:.03em;}",
      "[data-theme='dark'] .srr-kpi-label{color:#94a3b8;}",
      ".srr-kpi-value{font-size:20px;font-weight:800;color:#1e3a8a;margin-top:3px;}",
      "[data-theme='dark'] .srr-kpi-value{color:#60a5fa;}",
      ".srr-kpi-sub{font-size:11px;color:#475569;margin-top:2px;}",
      "[data-theme='dark'] .srr-kpi-sub{color:#cbd5e1;}",
      ".srr-section{border:1px solid #e2e8f0;border-radius:10px;padding:14px;background:#ffffff;}",
      "[data-theme='dark'] .srr-section{background:#111827;border-color:#334155;}",
      ".srr-section h4{margin:0 0 10px 0;font-size:13.5px;font-weight:700;color:#1e3a8a;border-left:4px solid #1e3a8a;padding-left:8px;}",
      "[data-theme='dark'] .srr-section h4{color:#93c5fd;border-left-color:#3b82f6;}",
      ".srr-grid-2{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px;}",
      ".srr-table-wrap{overflow-x:auto;border:1px solid #e2e8f0;border-radius:8px;}",
      "[data-theme='dark'] .srr-table-wrap{border-color:#334155;}",
      ".srr-table{width:100%;border-collapse:collapse;font-size:12px;}",
      ".srr-table th{background:#1e3a8a;color:#ffffff;font-weight:600;text-align:left;padding:7px 9px;white-space:nowrap;}",
      "[data-theme='dark'] .srr-table th{background:#1e293b;color:#e2e8f0;border-bottom:1px solid #334155;}",
      ".srr-table td{padding:7px 9px;border-top:1px solid #e2e8f0;vertical-align:top;}",
      "[data-theme='dark'] .srr-table td{border-top-color:#1e293b;}",
      ".srr-pending-pill{display:inline-block;padding:2px 7px;border-radius:999px;font-size:10.5px;font-weight:700;background:#fef3c7;color:#92400e;border:1px solid #fcd34d;white-space:nowrap;}",
      "[data-theme='dark'] .srr-pending-pill{background:rgba(245,158,11,.18);color:#fcd34d;border-color:rgba(251,191,36,.4);}",
      ".srr-ok-pill{display:inline-block;padding:2px 7px;border-radius:999px;font-size:10.5px;font-weight:700;background:#dcfce7;color:#166534;border:1px solid #86efac;white-space:nowrap;}",
      "[data-theme='dark'] .srr-ok-pill{background:rgba(16,185,129,.18);color:#6ee7b7;border-color:rgba(52,211,153,.4);}",
      ".srr-muted-pill{display:inline-block;padding:2px 7px;border-radius:999px;font-size:10.5px;font-weight:600;background:#f1f5f9;color:#475569;border:1px solid #cbd5e1;white-space:nowrap;}",
      "[data-theme='dark'] .srr-muted-pill{background:#1e293b;color:#cbd5e1;border-color:#475569;}"
    ].join("\n");
    document.head.appendChild(style);
    _state.stylesInjected = true;
  }

  function statusPill(text) {
    var t = String(text == null ? "" : text).trim();
    var low = t.toLowerCase();
    if (!t) return '<span class="srr-pending-pill">Pending Submission</span>';
    if (
      low.indexOf("pending") >= 0 ||
      low.indexOf("not yet") >= 0 ||
      low.indexOf("below 80") >= 0 ||
      low.indexOf("missing") >= 0
    ) {
      return '<span class="srr-pending-pill">' + esc(t) + "</span>";
    }
    if (
      low.indexOf("approved") >= 0 ||
      low.indexOf("recorded") >= 0 ||
      low.indexOf("met (") >= 0 ||
      low.indexOf("submitted") >= 0 ||
      /\d+\/\d+/.test(t)
    ) {
      return '<span class="srr-ok-pill">' + esc(t) + "</span>";
    }
    return '<span class="srr-muted-pill">' + esc(t) + "</span>";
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

  function buildExportUrl(format, filters) {
    var f = filters || getSelectedFilters();
    var params = new URLSearchParams({
      format: String(format || "pdf").toLowerCase(),
      program: f.program || "ALL",
      academic_year: f.academic_year || "2026-2027",
      semester: f.semester || "1st Semester"
    });
    return "/api/reports/semestral-program/export?" + params.toString();
  }

  function exportReport(format, filters) {
    var fmt = String(format || "pdf").toLowerCase();
    var f = filters || (_state.lastReport ? {
      program: _state.lastReport.program_code,
      academic_year: _state.lastReport.academic_year,
      semester: _state.lastReport.semester
    } : getSelectedFilters());
    var url = buildExportUrl(fmt, f);
    var a = document.createElement("a");
    a.href = url;
    a.download = "";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }

  function closeModal() {
    if (_state.modalEl && _state.modalEl.parentNode) {
      _state.modalEl.parentNode.removeChild(_state.modalEl);
    }
    _state.modalEl = null;
  }

  function renderReportHtml(report) {
    var s1 = report.curriculum_syllabus_compliance || {};
    var s2 = report.student_acknowledgment || {};
    var s3 = report.class_record_outcomes || {};
    var s4 = report.attendance_summary || {};
    var s5 = report.clo_assessment_rollups || {};
    var s6 = report.cdio_iga_rollups || {};
    var s7 = report.evidence_and_cqi || {};
    var mid02 = s1.mid02_summary || {};
    var tb = s3.transmuted_breakdown || {};
    var cdio = s6.cdio || {};
    var iga = s6.iga || {};
    var rows = Array.isArray(report.course_rows) ? report.course_rows : [];
    var weakClos = Array.isArray(s5.recurring_weak_clos) ? s5.recurring_weak_clos : [];

    var kpiHtml = [
      '<div class="srr-kpi-strip">',
      '<div class="srr-kpi-card"><div class="srr-kpi-label">Offered Courses</div><div class="srr-kpi-value">' + esc(s1.offered_courses || 0) + '</div><div class="srr-kpi-sub">Approved: ' + esc(s1.approved_count || 0) + " (" + esc(Number(s1.approved_pct || 0).toFixed(1)) + "%)</div></div>",
      '<div class="srr-kpi-card"><div class="srr-kpi-label">MID-07 &ge;80%</div><div class="srr-kpi-value">' + esc(s2.met_80_count || 0) + "/" + esc(s2.total_courses || 0) + '</div><div class="srr-kpi-sub">Avg Rate: ' + esc(Number(s2.avg_pct || 0).toFixed(1)) + "%</div></div>",
      '<div class="srr-kpi-card"><div class="srr-kpi-label">Enrolled Students</div><div class="srr-kpi-value">' + esc(s3.total_enrolled || 0) + '</div><div class="srr-kpi-sub">Pass: ' + esc(s3.passed || 0) + " | Fail: " + esc(s3.failed || 0) + " | INC/DRP: " + esc((s3.inc || 0) + (s3.drp || 0)) + "</div></div>",
      '<div class="srr-kpi-card"><div class="srr-kpi-label">CLO Attainment</div><div class="srr-kpi-value">' + (s5.avg_attainment_pct != null ? esc(Number(s5.avg_attainment_pct).toFixed(1) + "%") : "—") + '</div><div class="srr-kpi-sub">Met: ' + esc(s5.met_clos || 0) + " / Missed: " + esc(s5.missed_clos || 0) + "</div></div>",
      '<div class="srr-kpi-card"><div class="srr-kpi-label">Evidence Uploads</div><div class="srr-kpi-value">' + esc(Number(s7.upload_completion_pct || 0).toFixed(1)) + '%</div><div class="srr-kpi-sub">' + esc(s7.upload_slots_completed || 0) + "/" + esc(s7.upload_slots_total || 0) + " slots (" + esc(s7.total_uploaded_files || 0) + " files)</div></div>",
      '<div class="srr-kpi-card"><div class="srr-kpi-label">CQI Plans</div><div class="srr-kpi-value">' + esc(s7.cqi_plans_submitted || 0) + '</div><div class="srr-kpi-sub">Pending: ' + esc(s7.cqi_plans_pending || 0) + "</div></div>",
      "</div>"
    ].join("");

    // Section 1: Syllabus compliance
    var scEntries = Object.keys(s1.status_counts || {}).sort().map(function (k) {
      return esc(k.replace(/_/g, " ")) + ": <strong>" + esc(s1.status_counts[k]) + "</strong>";
    }).join(" &bull; ");
    var sec1 = [
      '<div class="srr-section"><h4>1. Curriculum &amp; Syllabus Compliance</h4>',
      '<div style="font-size:12.5px;line-height:1.6;">',
      "<strong>Avg Review Turnaround:</strong> " + (s1.avg_review_turnaround_days != null ? esc(s1.avg_review_turnaround_days + " days") : "N/A") +
      " &nbsp;|&nbsp; <strong>FM-USeP-MID-02:</strong> " + esc(mid02.completed_count || 0) + " completed / " + esc(mid02.pending_count || 0) + " pending" +
      (scEntries ? "<br><strong>Workflow Breakdown:</strong> " + scEntries : ""),
      "</div></div>"
    ].join("");

    // Section 2: Student Ack
    var sec2 = [
      '<div class="srr-section"><h4>2. Student Acknowledgment (FM-USeP-MID-07)</h4>',
      '<div style="font-size:12.5px;line-height:1.6;">',
      "<strong>Status:</strong> " + statusPill(s2.status) +
      " &nbsp;|&nbsp; <strong>Met &ge;80% Threshold:</strong> " + esc(s2.met_80_count || 0) + " of " + esc(s2.total_courses || 0) +
      " courses &nbsp;|&nbsp; <strong>Average Rate:</strong> " + esc(Number(s2.avg_pct || 0).toFixed(1)) + "%",
      "</div></div>"
    ].join("");

    // Section 3: Transmuted Grade Outcomes
    var bracketHeaders = TRANSMUTED_BRACKETS.map(function (b) { return "<th style='text-align:center;'>" + esc(b) + "</th>"; }).join("");
    var bracketCells = TRANSMUTED_BRACKETS.map(function (b) { return "<td style='text-align:center;font-weight:700;'>" + esc(tb[b] || 0) + "</td>"; }).join("");
    var sec3 = [
      '<div class="srr-section"><h4>3. Class Record Grade Outcomes (12-Bracket Transmuted)</h4>',
      '<div style="font-size:12.5px;margin-bottom:8px;">',
      "<strong>Status:</strong> " + statusPill(s3.status) +
      " &nbsp;|&nbsp; <strong>Avg AFG (Rounded):</strong> " + (s3.avg_afg_rounded != null ? esc(Number(s3.avg_afg_rounded).toFixed(2)) : "N/A") +
      " &nbsp;|&nbsp; <strong>Recorded/Pending Courses:</strong> " + esc(s3.recorded_courses || 0) + "/" + esc(s3.pending_courses || 0),
      "</div>",
      '<div class="srr-table-wrap"><table class="srr-table"><thead><tr>' + bracketHeaders + "</tr></thead><tbody><tr>" + bracketCells + "</tr></tbody></table></div>",
      "</div>"
    ].join("");

    // Section 4: Attendance Summary
    var sec4 = [
      '<div class="srr-section"><h4>4. Attendance Summary</h4>',
      '<div style="font-size:12.5px;line-height:1.7;">',
      "<strong>Status:</strong> " + statusPill(s4.status) +
      " &nbsp;|&nbsp; <strong>Recorded Courses:</strong> " + esc(s4.recorded_courses || 0) +
      " &nbsp;|&nbsp; <strong>Sessions:</strong> " + esc(s4.total_sessions || 0) +
      " &nbsp;|&nbsp; <strong>Avg Attendance:</strong> " + (s4.avg_attendance_pct != null ? esc(Number(s4.avg_attendance_pct).toFixed(1) + "%") : "N/A") + "<br>",
      "Present: <strong>" + esc(s4.present || 0) + "</strong> &bull; Tardy: <strong>" + esc(s4.tardy || 0) + "</strong> &bull; Absent: <strong>" + esc(s4.absent || 0) + "</strong> &bull; No Class: <strong>" + esc(s4.no_class || 0) + "</strong> &bull; Make-Up Class: <strong>" + esc(s4.make_up_class || 0) + "</strong>",
      "</div></div>"
    ].join("");

    // Section 5: CLO Rollups
    var weakTableHtml = weakClos.length
      ? '<div class="srr-table-wrap" style="margin-top:8px;"><table class="srr-table"><thead><tr><th>Course</th><th>CLO</th><th>Pass %</th><th>Target %</th><th>Gap %</th><th>Weakest Assessment / Description</th></tr></thead><tbody>' +
        weakClos.slice(0, 10).map(function (w) {
          return "<tr><td>" + esc(w.course_code + (w.section ? " (" + w.section + ")" : "")) + "</td><td><strong>" + esc(w.co_id) + "</strong></td><td>" + esc(Number(w.pass_pct || 0).toFixed(1)) + "%</td><td>" + esc(Number(w.target_class_pass_pct || 75).toFixed(1)) + "%</td><td style='color:#dc2626;font-weight:700;'>" + esc(Number(w.gap_pct || 0).toFixed(1)) + "%</td><td>" + esc(w.weakest_sa_label || w.description || "") + "</td></tr>";
        }).join("") +
        "</tbody></table></div>"
      : '<div style="font-size:12px;color:#64748b;margin-top:4px;">No recurring missed CLOs recorded for the selected term.</div>';
    var sec5 = [
      '<div class="srr-section"><h4>5. CLO Assessment Rollups</h4>',
      '<div style="font-size:12.5px;">',
      "<strong>Status:</strong> " + statusPill(s5.status) +
      " &nbsp;|&nbsp; <strong>Total CLOs:</strong> " + esc(s5.total_clos || 0) +
      " &nbsp;|&nbsp; <strong>Met:</strong> " + esc(s5.met_clos || 0) +
      " &nbsp;|&nbsp; <strong>Missed:</strong> " + esc(s5.missed_clos || 0) +
      " &nbsp;|&nbsp; <strong>Unscored:</strong> " + esc(s5.unscored_clos || 0) +
      "</div>" + weakTableHtml + "</div>"
    ].join("");

    // Section 6: CDIO & IGA Rollups
    var sec6 = [
      '<div class="srr-section"><h4>6. CDIO Syllabus 3.0 &amp; USeP IGA Rollups</h4>',
      '<div class="srr-grid-2">',
      '<div><strong>CDIO 3.0:</strong> ' + esc(cdio.mapped_count || 0) + " standards mapped &bull; " + esc(cdio.met_count || 0) + " met &bull; Avg: <strong>" + (cdio.avg_attainment_pct != null ? esc(Number(cdio.avg_attainment_pct).toFixed(1) + "%") : "N/A") + "</strong></div>",
      '<div><strong>USeP IGA:</strong> ' + esc(iga.mapped_count || 0) + " domains mapped &bull; " + esc(iga.met_count || 0) + " met &bull; Avg: <strong>" + (iga.avg_attainment_pct != null ? esc(Number(iga.avg_attainment_pct).toFixed(1) + "%") : "N/A") + "</strong></div>",
      "</div></div>"
    ].join("");

    // Section 7: Evidence & CQI
    var revText = Object.keys(s7.cqi_revisit_statuses || {}).map(function (k) {
      return esc(k.replace(/_/g, " ")) + ": <strong>" + esc(s7.cqi_revisit_statuses[k]) + "</strong>";
    }).join(" &bull; ");
    var sec7 = [
      '<div class="srr-section"><h4>7. Evidence Uploads &amp; CQI Plans</h4>',
      '<div style="font-size:12.5px;line-height:1.7;">',
      "<strong>Uploads:</strong> " + statusPill(s7.uploads_status) + " " + esc(s7.upload_slots_completed || 0) + "/" + esc(s7.upload_slots_total || 0) + " slots (" + esc(Number(s7.upload_completion_pct || 0).toFixed(1)) + "%, " + esc(s7.total_uploaded_files || 0) + " files)<br>",
      "<strong>CQI Plans:</strong> " + statusPill(s7.cqi_status) + " Submitted: <strong>" + esc(s7.cqi_plans_submitted || 0) + "</strong> &bull; Pending: <strong>" + esc(s7.cqi_plans_pending || 0) + "</strong>" +
      (revText ? "<br><strong>Revisit Statuses:</strong> " + revText : ""),
      "</div></div>"
    ].join("");

    // Per-course table
    var courseRowsHtml = rows.length
      ? rows.map(function (r) {
          return "<tr>" +
            "<td><strong>" + esc(r.course_code) + "</strong>" + (r.section ? "<br><span style='font-size:10.5px;opacity:.8;'>" + esc(r.section) + "</span>" : "") + "</td>" +
            "<td>" + esc(r.instructor || "Unassigned") + "</td>" +
            "<td>" + statusPill(r.syllabus_status_label || r.syllabus_status) + "</td>" +
            "<td>" + statusPill(r.mid02_status) + "</td>" +
            "<td>" + statusPill(r.mid07_status) + "</td>" +
            "<td>" + statusPill(r.class_record_status) + "</td>" +
            "<td>" + statusPill(r.attendance_status) + "</td>" +
            "<td>" + statusPill(r.clo_status) + "</td>" +
            "<td>" + statusPill(r.uploads_status) + "</td>" +
            "<td>" + statusPill(r.cqi_status) + "</td>" +
            "</tr>";
        }).join("")
      : '<tr><td colspan="10" style="text-align:center;padding:18px;color:#64748b;">No offered courses matched the selected Program, Academic Year, and Semester.</td></tr>';

    var courseTbl = [
      '<div class="srr-section"><h4>Per-Course Consolidated Status Matrix (' + esc(rows.length) + " Courses)</h4>",
      '<div class="srr-table-wrap"><table class="srr-table">',
      "<thead><tr><th>Course / Sec</th><th>Instructor</th><th>Syllabus</th><th>MID-02</th><th>MID-07</th><th>Class Record</th><th>Attendance</th><th>CLO</th><th>Uploads</th><th>CQI</th></tr></thead>",
      "<tbody>" + courseRowsHtml + "</tbody></table></div></div>"
    ].join("");

    return kpiHtml + sec1 + sec2 + sec3 + sec4 + sec5 + sec6 + sec7 + courseTbl;
  }

  function showModal(report) {
    injectFallbackStyles();
    closeModal();
    _state.lastReport = report;

    var backdrop = document.createElement("div");
    backdrop.className = "srr-modal-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-label", "Semestral Report per Program Preview");

    backdrop.innerHTML = [
      '<div class="srr-modal">',
      '  <div class="srr-modal-header">',
      '    <div>',
      '      <div style="font-size:16px;font-weight:800;color:inherit;">📊 Semestral Report — ' + esc(report.program_label || report.program_code || "ALL") + "</div>",
      '      <div style="font-size:12px;opacity:.8;margin-top:2px;">' + esc(report.semester || "") + " &bull; A.Y. " + esc(report.academic_year || "") + " &bull; " + esc(report.scope_label || report.scope || "") + " &bull; Generated: " + esc(report.generated_at_pst || "") + "</div>",
      '    </div>',
      '    <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">',
      '      <button type="button" class="srr-btn srr-btn-pdf" data-srr-export="pdf">Export PDF</button>',
      '      <button type="button" class="srr-btn srr-btn-docx" data-srr-export="docx">Export Word (.docx)</button>',
      '      <button type="button" class="srr-btn srr-btn-xlsx" data-srr-export="xlsx">Export Excel (.xlsx)</button>',
      '      <button type="button" class="srr-btn srr-btn-close" data-srr-close="1">Close</button>',
      '    </div>',
      '  </div>',
      '  <div class="srr-modal-body">' + renderReportHtml(report) + "</div>",
      "</div>"
    ].join("");

    backdrop.addEventListener("click", function (ev) {
      if (ev.target === backdrop || ev.target.getAttribute("data-srr-close") === "1") {
        closeModal();
        return;
      }
      var expFmt = ev.target.getAttribute("data-srr-export");
      if (expFmt) {
        exportReport(expFmt, {
          program: report.program_code,
          academic_year: report.academic_year,
          semester: report.semester
        });
      }
    });

    if (!_state.keydownBound) {
      document.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape" && _state.modalEl) {
          closeModal();
        }
      });
      _state.keydownBound = true;
    }

    document.body.appendChild(backdrop);
    _state.modalEl = backdrop;
  }

  function openPreview(overrideFilters) {
    var f = overrideFilters || getSelectedFilters();
    var btn = document.getElementById("srrGenerateBtn");
    var origText = btn ? btn.textContent : "";
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Generating…";
    }
    var params = new URLSearchParams({
      program: f.program || "ALL",
      academic_year: f.academic_year || "2026-2027",
      semester: f.semester || "1st Semester"
    });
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
          btn.textContent = origText || "📊 Generate Semestral Program Report";
        }
      });
  }

  function renderRibbon(container, opts) {
    injectFallbackStyles();
    var ayOptions = (opts.academic_years || ["2026-2027"]).map(function (y) {
      var sel = y === opts.default_academic_year ? " selected" : "";
      return '<option value="' + esc(y) + '"' + sel + ">A.Y. " + esc(y) + "</option>";
    }).join("");
    var semOptions = (opts.semesters || ["1st Semester", "2nd Semester", "Midyear Term"]).map(function (s) {
      var sel = s === opts.default_semester ? " selected" : "";
      return '<option value="' + esc(s) + '"' + sel + ">" + esc(s) + "</option>";
    }).join("");
    var programs = Array.isArray(opts.programs) ? opts.programs : [];
    var progOptions = programs.length
      ? programs.map(function (p) {
          var sel = p.code === opts.default_program ? " selected" : "";
          return '<option value="' + esc(p.code) + '"' + sel + ">" + esc(p.label || p.code) + "</option>";
        }).join("")
      : '<option value="">No Programs Available</option>';
    var lockProg = programs.length <= 1 ? " disabled" : "";

    container.classList.add("semestral-report-ribbon");
    container.innerHTML = [
      '<div class="srr-ribbon-head">',
      '  <div class="srr-ribbon-title">📊 Semestral Report per Program</div>',
      '  <div class="srr-ribbon-sub">' + esc(opts.scope_label || "Cross-source OBE consolidation") + " &bull; Read-only live snapshot</div>",
      "</div>",
      '<div class="srr-field"><label for="srrAcademicYearSelect">Academic Year</label><select id="srrAcademicYearSelect" class="srr-select">' + ayOptions + "</select></div>",
      '<div class="srr-field"><label for="srrSemesterSelect">Semester</label><select id="srrSemesterSelect" class="srr-select">' + semOptions + "</select></div>",
      '<div class="srr-field"><label for="srrProgramSelect">Degree Program</label><select id="srrProgramSelect" class="srr-select"' + lockProg + ">" + progOptions + "</select></div>",
      '<button type="button" id="srrGenerateBtn" class="srr-btn srr-btn-primary">📊 Generate Semestral Program Report</button>'
    ].join("");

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
    exportReport: exportReport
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
