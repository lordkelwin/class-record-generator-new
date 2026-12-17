/* ==========================================================================
   USeP CoE — Step 10: Course-Level CDIO Syllabus 3.0 & USeP IGA Report
   Consumes:
     GET /api/courses/<course_id>/cdio-iga-report
     GET /api/courses/<course_id>/export-cdio-iga-report?format=xlsx|csv
   ========================================================================== */
(function (globalScope) {
  "use strict";

  const CANONICAL_IGAS = [
    { code: "IGA1", short_label: "Critical Thinking", title: "Critical & Analytical Thinking" },
    { code: "IGA2", short_label: "Communication", title: "Effective Communication" },
    { code: "IGA3", short_label: "Problem Solving", title: "Engineering Problem Solving & Innovation" },
    { code: "IGA4", short_label: "Ethics & Society", title: "Ethical, Social & Environmental Responsibility" },
    { code: "IGA5", short_label: "Lifelong Learning", title: "Lifelong Learning & Leadership" }
  ];

  const CANONICAL_CDIO_SECTIONS = {
    "1": "Disciplinary Knowledge and Reasoning",
    "2": "Personal and Professional Skills and Attributes",
    "3": "Interpersonal Skills: Teamwork and Communication",
    "4": "Conceiving, Designing, Implementing, and Operating Systems"
  };

  const CANONICAL_CDIO_STANDARDS = [
    { code: "1.1", section_id: "1", title: "Knowledge of Underlying Mathematics and Sciences" },
    { code: "1.2", section_id: "1", title: "Core Engineering Fundamental Knowledge" },
    { code: "1.3", section_id: "1", title: "Advanced Engineering Fundamental Knowledge, Methods and Tools" },
    { code: "2.1", section_id: "2", title: "Analytical Reasoning and Problem Solving" },
    { code: "2.2", section_id: "2", title: "Experimentation, Investigation and Knowledge Discovery" },
    { code: "2.3", section_id: "2", title: "System Thinking" },
    { code: "2.4", section_id: "2", title: "Attitudes, Thought and Learning" },
    { code: "2.5", section_id: "2", title: "Ethics, Equity and Other Responsibilities" },
    { code: "3.1", section_id: "3", title: "Teamwork" },
    { code: "3.2", section_id: "3", title: "Communications" },
    { code: "3.3", section_id: "3", title: "Communications in Foreign Languages" },
    { code: "4.1", section_id: "4", title: "External, Societal and Environmental Context" },
    { code: "4.2", section_id: "4", title: "Enterprise and Business Context" },
    { code: "4.3", section_id: "4", title: "Conceiving, Systems Engineering and Management" },
    { code: "4.4", section_id: "4", title: "Designing" },
    { code: "4.5", section_id: "4", title: "Implementing" },
    { code: "4.6", section_id: "4", title: "Operating" },
    { code: "4.7", section_id: "4", title: "Leading Engineering Endeavors" },
    { code: "4.8", section_id: "4", title: "Engineering Entrepreneurship" }
  ];

  const state = {
    courseId: null,
    reportData: null,
    loading: false,
    error: null,
    cdioSectionFilter: "ALL",
    cdioMappedOnly: false,
    studentSearchQuery: ""
  };
  let activeRequestSeq = 0;

  function esc(val) {
    if (typeof globalScope.escapeHtml === "function") {
      return globalScope.escapeHtml(val);
    }
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function num(val, fallback) {
    const n = Number(val);
    return Number.isFinite(n) ? n : (fallback !== undefined ? fallback : 0);
  }

  function fmtPct(val) {
    if (val === null || val === undefined || val === "" || !Number.isFinite(Number(val))) return "—";
    return Number(val).toFixed(1) + "%";
  }

  function fmtScore(val) {
    if (val === null || val === undefined || val === "" || !Number.isFinite(Number(val))) return "—";
    return Number(val).toFixed(2);
  }

  function renderIedBadges(levels) {
    const list = Array.isArray(levels) ? levels.filter(Boolean) : [];
    if (!list.length) return '<span style="color:var(--usep-muted, #94a3b8); font-size:0.74rem;">—</span>';
    return list.map(lv => {
      const clean = String(lv).trim().toUpperCase().charAt(0);
      const cls = (clean === "I" || clean === "E" || clean === "D") ? `ied-${clean}` : "";
      const bg = clean === "D" ? "var(--usep-success-bg, #dcfce7)" : clean === "E" ? "var(--usep-warning-bg, #fef3c7)" : "var(--usep-info-bg, #dbeafe)";
      const fg = clean === "D" ? "var(--usep-success-dark, #166534)" : clean === "E" ? "var(--usep-warning-dark, #92400e)" : "var(--usep-info-dark, #1e40af)";
      return `<span class="ied-pill ${cls}" style="display:inline-block; padding:1px 6px; border-radius:4px; font-size:0.70rem; font-weight:800; background:${bg}; color:${fg}; margin-right:3px;">${esc(clean)}</span>`;
    }).join("");
  }

  function renderItuBadges(levels) {
    const list = Array.isArray(levels) ? levels.filter(Boolean) : [];
    if (!list.length) return '<span style="color:var(--usep-muted, #94a3b8); font-size:0.74rem;">—</span>';
    const names = { I: "Introduce", T: "Teach", U: "Utilize" };
    return list.map(lv => {
      const clean = String(lv).trim().toUpperCase().charAt(0);
      const cls = (clean === "I" || clean === "T" || clean === "U") ? `itu-${clean}` : "";
      const bg = clean === "U" ? "var(--cdio-purple-bg, #ede9fe)" : clean === "T" ? "var(--usep-teal-bg, #ccfbf1)" : "var(--usep-info-bg, #e0f2fe)";
      const fg = clean === "U" ? "var(--cdio-purple-fg, #5b21b6)" : clean === "T" ? "var(--usep-teal, #115e59)" : "var(--usep-info-dark, #0369a1)";
      return `<span class="itu-pill ${cls}" title="${esc(names[clean] || clean)}" style="display:inline-block; padding:1px 6px; border-radius:4px; font-size:0.70rem; font-weight:800; background:${bg}; color:${fg}; margin-right:3px;">${esc(clean)}</span>`;
    }).join("");
  }

  function renderStatusBadge(status, isMapped) {
    if (!isMapped) {
      return '<span class="status-pill no-data" style="display:inline-block; padding:2px 8px; border-radius:999px; font-size:0.72rem; font-weight:700; background:var(--usep-surface-subtle, #f1f5f9); color:var(--usep-muted, #64748b);">Unmapped</span>';
    }
    const s = String(status || "").trim().toLowerCase();
    if (s === "met") {
      return '<span class="status-pill met" style="display:inline-block; padding:2px 8px; border-radius:999px; font-size:0.72rem; font-weight:700; background:var(--usep-success-bg, #dcfce7); color:var(--usep-success-dark, #166534);">✔ Met</span>';
    }
    if (s === "no data" || s === "pending") {
      return '<span class="status-pill no-data" style="display:inline-block; padding:2px 8px; border-radius:999px; font-size:0.72rem; font-weight:700; background:var(--usep-surface-subtle, #f1f5f9); color:var(--usep-muted, #64748b);">No Data</span>';
    }
    return '<span class="status-pill not-met" style="display:inline-block; padding:2px 8px; border-radius:999px; font-size:0.72rem; font-weight:700; background:var(--usep-danger-bg, #fee2e2); color:var(--usep-danger-dark, #991b1b);">⚠ Action Needed</span>';
  }

  function renderAttainmentBar(actualPct, targetPct, isMapped, status) {
    if (!isMapped || actualPct === null || actualPct === undefined || !Number.isFinite(Number(actualPct))) {
      return '<span style="font-size:0.75rem; color:var(--usep-muted, #94a3b8);">No scores</span>';
    }
    const val = Math.max(0, Math.min(100, Number(actualPct)));
    const tgt = Math.max(0, Math.min(100, Number(targetPct || 50)));
    const isMet = String(status || "").toLowerCase() === "met" || val >= tgt;
    const fill = isMet ? "var(--usep-success, #15803d)" : "var(--usep-danger-bright, #dc2626)";
    return `
      <div style="min-width:130px;">
        <div style="display:flex; justify-content:space-between; font-size:0.72rem; font-weight:700; margin-bottom:2px;">
          <span style="color:${fill};">${val.toFixed(1)}%</span>
          <span style="color:var(--usep-muted, #64748b);">Target ${tgt.toFixed(0)}%</span>
        </div>
        <div style="position:relative; height:8px; background:var(--usep-border-subtle, #e2e8f0); border-radius:4px; overflow:hidden;">
          <div style="width:${val}%; height:100%; background:${fill}; border-radius:4px;"></div>
          <div style="position:absolute; left:${tgt}%; top:0; bottom:0; width:2px; background:var(--usep-text, #0f172a); opacity:0.65;" title="Target ${tgt}%"></div>
        </div>
      </div>
    `;
  }

  function buildMergedIgas(igaResults) {
    const byCode = {};
    (Array.isArray(igaResults) ? igaResults : []).forEach(r => {
      if (r && r.code) byCode[String(r.code).trim().toUpperCase()] = r;
    });
    const out = CANONICAL_IGAS.map(base => {
      const hit = byCode[base.code];
      if (hit) return Object.assign({}, base, hit);
      return Object.assign({}, base, {
        description: "",
        aligned_clos: [],
        ied_levels: [],
        target_score_pct: 75.0,
        target_class_pass_pct: 50.0,
        avg_score: null,
        attainment_rate_pct: null,
        students_met: 0,
        student_count: 0,
        status: "Unmapped",
        evidence_files: [],
        missing_assessments: [],
        evidence_status: "No file uploaded yet"
      });
    });
    Object.keys(byCode).forEach(code => {
      if (!CANONICAL_IGAS.some(b => b.code === code)) {
        out.push(byCode[code]);
      }
    });
    return out;
  }

  function buildMergedCdioStandards(cdioResults) {
    const byCode = {};
    (Array.isArray(cdioResults) ? cdioResults : []).forEach(r => {
      if (r && r.code) byCode[String(r.code).trim()] = r;
    });
    const out = CANONICAL_CDIO_STANDARDS.map(base => {
      const hit = byCode[base.code];
      if (hit) return Object.assign({}, base, hit);
      return Object.assign({}, base, {
        section_title: CANONICAL_CDIO_SECTIONS[base.section_id] || "",
        skills: [],
        aligned_clos: [],
        ied_levels: [],
        itu_levels: [],
        target_score_pct: 75.0,
        target_class_pass_pct: 50.0,
        avg_score: null,
        attainment_rate_pct: null,
        students_met: 0,
        student_count: 0,
        status: "Unmapped",
        evidence_files: [],
        missing_assessments: [],
        evidence_status: "No file uploaded yet"
      });
    });
    Object.keys(byCode).forEach(code => {
      if (!CANONICAL_CDIO_STANDARDS.some(b => b.code === code)) {
        out.push(byCode[code]);
      }
    });
    return out;
  }

  function computeMeanScore(rows) {
    const valid = (Array.isArray(rows) ? rows : [])
      .filter(r => Array.isArray(r.aligned_clos) && r.aligned_clos.length > 0 && r.avg_score !== null && r.avg_score !== undefined && Number.isFinite(Number(r.avg_score)));
    if (!valid.length) return null;
    const total = valid.reduce((acc, r) => acc + Number(r.avg_score), 0);
    return total / valid.length;
  }

  function renderEvidenceCell(evidenceFiles, missingAssessments, courseId) {
    const files = Array.isArray(evidenceFiles) ? evidenceFiles : [];
    const missing = Array.isArray(missingAssessments) ? missingAssessments : [];
    const cid = courseId || state.courseId || globalScope.currentCourseId || "";
    if (!files.length) {
      return '<span class="evidence-empty-pill" style="display:inline-block; padding:2px 8px; border-radius:999px; font-size:0.70rem; font-weight:700; background:var(--usep-surface-subtle, #f1f5f9); color:var(--usep-muted, #64748b); border:1px solid var(--usep-border, #cbd5e1); white-space:nowrap;">No file uploaded yet</span>';
    }
    const chips = files.map(f => {
      const uid = f.upload_id || "";
      const href = f.download_url || (cid && uid ? `/api/courses/${encodeURIComponent(cid)}/assessment-uploads/${encodeURIComponent(uid)}/file` : "#");
      const aType = String(f.assessment_type || "").toUpperCase();
      const code = [aType, f.item_id || f.assessment_code].filter(Boolean).join(" ");
      const fname = String(f.filename || "Attachment");
      const shortName = fname.length > 20 ? fname.slice(0, 17) + "..." : fname;
      const label = code ? `${code}: ${shortName}` : shortName;
      const isFa = aType === "FA";
      const bg = isFa ? "var(--usep-info-bg, #eff6ff)" : "var(--usep-success-bg, #dcfce7)";
      const fg = isFa ? "var(--usep-info-dark, #1e3a8a)" : "var(--usep-success-dark, #166534)";
      const br = isFa ? "var(--usep-info-border, #bfdbfe)" : "var(--usep-success-border, #bbf7d0)";
      const tip = [fname, f.uploaded_at_display, f.context_snippet].filter(Boolean).join(" — ");
      return `<a href="${esc(href)}" target="_blank" rel="noopener" title="${esc(tip)}" style="display:inline-flex; align-items:center; gap:3px; padding:2px 7px; border-radius:999px; font-size:0.68rem; font-weight:700; text-decoration:none; background:${bg}; color:${fg}; border:1px solid ${br}; margin:1px 2px 1px 0;">📎 ${esc(label)}</a>`;
    });
    if (missing.length > 0) {
      chips.push(`<span style="display:inline-block; font-size:0.68rem; color:var(--usep-muted, #64748b); font-weight:600; margin-left:2px;" title="${esc(missing.join(", "))}">+${missing.length} pending</span>`);
    }
    return `<div style="display:flex; flex-wrap:wrap; align-items:center; gap:2px; min-width:140px;">${chips.join("")}</div>`;
  }

  function getContainer() {
    if (typeof document === "undefined") return null;
    return document.getElementById("cdioIgaReportTabContent");
  }

  function reset() {
    activeRequestSeq += 1;
    state.courseId = null;
    state.reportData = null;
    state.loading = false;
    state.error = null;
    state.cdioSectionFilter = "ALL";
    state.cdioMappedOnly = false;
    state.studentSearchQuery = "";
    const container = getContainer();
    if (container) {
      container.innerHTML = `
        <div class="card" style="padding:28px; text-align:center; color:var(--usep-muted, #64748b);">
          Select a course and open Step 10 to compute CDIO &amp; IGA attainment metrics.
        </div>`;
    }
  }

  async function loadAndRender(courseId, forceRefresh) {
    const cid = courseId || globalScope.currentCourseId;
    const container = getContainer();
    if (!container) return;

    if (!cid) {
      container.innerHTML = `
        <div class="card" style="padding:28px; text-align:center; color:var(--usep-muted, #64748b);">
          Please select or create a course first to view the Step 10 CDIO &amp; IGA Assessment Report.
        </div>`;
      return;
    }

    if (!forceRefresh && state.courseId === cid && state.reportData && !state.loading) {
      renderReport(state.reportData);
      return;
    }

    const reqSeq = ++activeRequestSeq;
    state.courseId = cid;
    state.loading = true;
    state.error = null;
    container.innerHTML = `
      <div class="card" style="padding:36px; text-align:center; color:var(--usep-text-secondary, #475569);">
        <div style="font-size:1.4rem; margin-bottom:8px;">⏳</div>
        <strong>Computing CDIO Syllabus 3.0 &amp; USeP IGA Attainment Report...</strong>
        <div style="font-size:0.8rem; color:var(--usep-muted, #64748b); margin-top:4px;">Correlating CLOs, Class Record scores, PGO-PI crosswalks, and I/T/U &amp; I/E/D levels.</div>
      </div>`;

    try {
      if (typeof globalScope.flushPendingCourseChangesBeforeAction === "function") {
        try {
          await globalScope.flushPendingCourseChangesBeforeAction();
        } catch (flushErr) {
          console.warn("Flush before CDIO/IGA report warning:", flushErr);
        }
      }

      const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/cdio-iga-report`);
      const data = await res.json();
      if (reqSeq !== activeRequestSeq) return;
      if (globalScope.currentCourseId && globalScope.currentCourseId !== cid) return;
      if (!res.ok) {
        throw new Error((data && data.error) || `HTTP ${res.status}`);
      }
      state.reportData = data;
      state.loading = false;
      renderReport(data);
    } catch (err) {
      if (reqSeq !== activeRequestSeq) return;
      if (globalScope.currentCourseId && globalScope.currentCourseId !== cid) return;
      state.loading = false;
      state.error = err && err.message ? err.message : String(err);
      container.innerHTML = `
        <div class="card" style="padding:24px; border:1.5px solid var(--usep-danger-border, #fecaca); background:var(--usep-danger-bg, #fef2f2); color:var(--usep-danger-dark, #991b1b);">
          <h3 style="margin:0 0 6px;">Failed to Load CDIO &amp; IGA Report</h3>
          <p style="margin:0 0 12px; font-size:0.85rem;">${esc(state.error)}</p>
          <button type="button" class="btn btn-primary btn-sm" onclick="window.CdioIgaReport.loadAndRender('${esc(cid)}', true)">🔄 Retry</button>
        </div>`;
    }
  }

  function renderReport(data) {
    const container = getContainer();
    if (!container || !data) return;
    state.reportData = data;

    const summary = data.summary || {};
    const igaRows = buildMergedIgas(data.iga_results);
    const cdioSections = Array.isArray(data.cdio_sections) ? data.cdio_sections : [];
    const cdioRows = buildMergedCdioStandards(data.cdio_results);
    const studentRows = Array.isArray(data.student_rows) ? data.student_rows : [];
    const gapFeed = Array.isArray(data.cqi_gap_feed) ? data.cqi_gap_feed : [];

    const mappedIgas = igaRows.filter(r => Array.isArray(r.aligned_clos) && r.aligned_clos.length > 0);
    const mappedCdios = cdioRows.filter(r => Array.isArray(r.aligned_clos) && r.aligned_clos.length > 0);

    const igaMeanScore = computeMeanScore(mappedIgas);
    const cdioMeanScore = computeMeanScore(mappedCdios);

    const igaMappedCount = summary.iga_mapped_count != null ? num(summary.iga_mapped_count) : mappedIgas.length;
    const igaMetCount = summary.iga_met_count != null ? num(summary.iga_met_count) : mappedIgas.filter(r => String(r.status).toLowerCase() === "met").length;
    const cdioMappedCount = summary.cdio_mapped_count != null ? num(summary.cdio_mapped_count) : mappedCdios.length;
    const cdioMetCount = summary.cdio_met_count != null ? num(summary.cdio_met_count) : mappedCdios.filter(r => String(r.status).toLowerCase() === "met").length;

    const cid = data.course_id || state.courseId || globalScope.currentCourseId || "";
    const evSummary = data.evidence_summary || {};
    const evTotal = num(evSummary.total_slots, 0);
    const evUploaded = num(evSummary.uploaded_slots, 0);
    const evFiles = num(evSummary.total_files, 0);
    const evPct = Number.isFinite(Number(evSummary.completion_pct))
      ? Number(evSummary.completion_pct)
      : (evTotal > 0 ? (evUploaded / evTotal) * 100 : 0);
    const evidenceCoverageText = evTotal > 0
      ? `📎 Evidence: ${evUploaded}/${evTotal} slots (${evPct.toFixed(0)}%) · ${evFiles} file${evFiles === 1 ? "" : "s"}`
      : `📎 Evidence: ${evFiles} file${evFiles === 1 ? "" : "s"} uploaded`;

    const headerMeta = [
      data.program_code ? `Program: ${data.program_code}` : "",
      data.section ? `Section: ${data.section}` : "",
      data.semester_ay || "",
      `${num(summary.student_count, studentRows.length)} Students`,
      `${num(summary.clo_count, 0)} CLOs`
    ].filter(Boolean).join(" · ");

    const filteredCdioRows = cdioRows.filter(r => {
      if (state.cdioSectionFilter !== "ALL" && String(r.section_id) !== String(state.cdioSectionFilter)) {
        return false;
      }
      if (state.cdioMappedOnly && (!Array.isArray(r.aligned_clos) || r.aligned_clos.length === 0)) {
        return false;
      }
      return true;
    });

    const sectionCardsHtml = [1, 2, 3, 4].map(sid => {
      const sec = cdioSections.find(s => String(s.section_id) === String(sid)) || {
        section_id: String(sid),
        title: CANONICAL_CDIO_SECTIONS[String(sid)] || `Section ${sid}`,
        avg_score: null,
        attainment_rate_pct: null,
        mapped_standards_count: 0,
        met_standards_count: 0,
        status: "No Data"
      };
      const isSelected = String(state.cdioSectionFilter) === String(sid);
      const isMet = String(sec.status || "").toLowerCase() === "met";
      const hasMapped = num(sec.mapped_standards_count, 0) > 0;
      const borderCol = isSelected ? "var(--usep-teal, #0f766e)" : (hasMapped ? (isMet ? "var(--usep-success-border, #86efac)" : "var(--usep-danger-border, #fecaca)") : "var(--usep-border-subtle, #e2e8f0)");
      return `
        <div class="cdio-section-card" onclick="window.CdioIgaReport.setCdioSectionFilter('${sid}')"
          style="cursor:pointer; padding:12px 14px; border-radius:10px; border:1.5px solid ${borderCol}; background:${isSelected ? "var(--usep-teal-bg, #f0fdfa)" : "var(--usep-surface, #ffffff)"}; transition:all 0.15s ease;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; margin-bottom:4px;">
            <span style="font-size:0.72rem; font-weight:800; color:var(--usep-teal, #0f766e); text-transform:uppercase;">Section ${sid}</span>
            ${renderStatusBadge(sec.status, hasMapped)}
          </div>
          <div style="font-size:0.84rem; font-weight:700; color:var(--usep-text, #0f172a); margin-bottom:6px; line-height:1.3;">${esc(sec.title)}</div>
          <div style="display:flex; justify-content:space-between; align-items:baseline; font-size:0.78rem; color:var(--usep-text-secondary, #475569);">
            <span>Mean: <strong>${fmtScore(sec.avg_score)}</strong> · Attain: <strong>${fmtPct(sec.attainment_rate_pct)}</strong></span>
            <span><strong>${num(sec.met_standards_count)}/${num(sec.mapped_standards_count)}</strong> Met</span>
          </div>
        </div>
      `;
    }).join("");

    const igaTableRowsHtml = igaRows.map(r => {
      const isMapped = Array.isArray(r.aligned_clos) && r.aligned_clos.length > 0;
      const closText = isMapped
        ? r.aligned_clos.map(c => `<span class="badge badge-co" style="margin-right:3px;">${esc(c)}</span>`).join("")
        : '<span style="color:var(--usep-muted, #94a3b8); font-size:0.75rem; font-style:italic;">Unmapped in Syllabus</span>';
      const studentsText = isMapped && num(r.student_count) > 0
        ? `${num(r.students_met)} / ${num(r.student_count)}`
        : "—";
      return `
        <tr style="${isMapped ? "" : "background:var(--usep-surface-subtle, #f8fafc); color:var(--usep-muted, #64748b);"}">
          <td style="font-weight:800; white-space:nowrap;">${esc(r.code)}</td>
          <td>
            <div style="font-weight:700; color:${isMapped ? "var(--usep-text, #0f172a)" : "var(--usep-muted, #64748b)"};">${esc(r.title || r.short_label || r.code)}</div>
            ${r.description ? `<div style="font-size:0.73rem; color:var(--usep-muted, #64748b);">${esc(r.description)}</div>` : ""}
          </td>
          <td>${closText}</td>
          <td style="text-align:center;">${renderIedBadges(r.ied_levels)}</td>
          <td style="text-align:center; font-weight:700;">${isMapped ? fmtScore(r.avg_score) : "—"}</td>
          <td>${renderAttainmentBar(r.attainment_rate_pct, r.target_class_pass_pct, isMapped, r.status)}</td>
          <td style="text-align:center; font-weight:600;">${studentsText}</td>
          <td>${renderEvidenceCell(r.evidence_files, r.missing_assessments, cid)}</td>
          <td style="text-align:center;">${renderStatusBadge(r.status, isMapped)}</td>
        </tr>
      `;
    }).join("");

    const cdioTableRowsHtml = filteredCdioRows.map(r => {
      const isMapped = Array.isArray(r.aligned_clos) && r.aligned_clos.length > 0;
      const skillsList = Array.isArray(r.skills) && r.skills.length
        ? r.skills.map(s => `<code style="font-size:0.72rem; background:var(--usep-surface-subtle, #f1f5f9); color:var(--usep-text, #0f172a); border:1px solid var(--usep-border-subtle, #e2e8f0); padding:1px 5px; border-radius:4px; margin-right:3px;">${esc(s)}</code>`).join("")
        : '<span style="color:var(--usep-muted, #94a3b8); font-size:0.74rem;">—</span>';
      const closText = isMapped
        ? r.aligned_clos.map(c => `<span class="badge badge-co" style="margin-right:3px;">${esc(c)}</span>`).join("")
        : '<span style="color:var(--usep-muted, #94a3b8); font-size:0.74rem; font-style:italic;">Unmapped</span>';
      const cdioStatusBadge = !isMapped
        ? renderStatusBadge("Unmapped", false)
        : (String(r.status || "").toLowerCase() === "met"
            ? '<span class="status-pill met" style="display:inline-block; padding:2px 8px; border-radius:999px; font-size:0.72rem; font-weight:700; background:var(--usep-success-bg, #dcfce7); color:var(--usep-success-dark, #166534);">✔ Met</span>'
            : (String(r.status || "").toLowerCase() === "no data"
                ? renderStatusBadge("No Data", true)
                : '<span class="status-pill not-met" style="display:inline-block; padding:2px 8px; border-radius:999px; font-size:0.72rem; font-weight:700; background:var(--usep-danger-bg, #fee2e2); color:var(--usep-danger-dark, #991b1b);">⚠ Gap</span>'));
      return `
        <tr style="${isMapped ? "" : "background:var(--usep-surface-subtle, #f8fafc); color:var(--usep-muted, #64748b);"}">
          <td style="font-weight:800; white-space:nowrap;">${esc(r.code)}</td>
          <td style="font-size:0.76rem; white-space:nowrap;">Sec ${esc(r.section_id)}</td>
          <td>
            <div style="font-weight:700; color:${isMapped ? "var(--usep-text, #0f172a)" : "var(--usep-muted, #64748b)"};">${esc(r.title)}</div>
          </td>
          <td>${skillsList}</td>
          <td>${closText}</td>
          <td style="text-align:center; white-space:nowrap;">${renderItuBadges(r.itu_levels)} ${renderIedBadges(r.ied_levels)}</td>
          <td style="text-align:center; font-weight:700;">${isMapped ? fmtScore(r.avg_score) : "—"}</td>
          <td>${renderAttainmentBar(r.attainment_rate_pct, r.target_class_pass_pct, isMapped, r.status)}</td>
          <td>${renderEvidenceCell(r.evidence_files, r.missing_assessments, cid)}</td>
          <td style="text-align:center;">${cdioStatusBadge}</td>
        </tr>
      `;
    }).join("");

    const gapFeedHtml = gapFeed.length
      ? gapFeed.map(g => `
          <div style="padding:10px 12px; border-radius:8px; border:1px solid var(--usep-danger-border, #fecaca); background:var(--usep-warning-bg, #fff7ed); margin-bottom:8px; display:flex; justify-content:space-between; align-items:flex-start; gap:12px; flex-wrap:wrap;">
            <div style="flex:1; min-width:240px;">
              <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-bottom:3px;">
                <span class="badge" style="background:${g.framework === "CDIO" ? "#0f766e" : "#1d4ed8"}; color:#fff; font-weight:700; font-size:0.7rem;">${esc(g.framework)}</span>
                <strong style="color:var(--usep-text, #0f172a);">${esc(g.code)} — ${esc(g.title)}</strong>
                ${(g.aligned_clos || []).map(c => `<span class="badge badge-co">${esc(c)}</span>`).join("")}
              </div>
              <div style="font-size:0.79rem; color:var(--usep-text-secondary, #475569);">${esc(g.recommendation || "")}</div>
            </div>
            <div style="text-align:right; font-size:0.78rem; white-space:nowrap;">
              <div style="color:var(--usep-danger-dark, #b91c1c); font-weight:800;">${fmtPct(g.attainment_rate_pct)} vs ${fmtPct(g.target_pct)}</div>
              <div style="color:var(--usep-warning-dark, #9a3412); font-weight:700;">Gap: -${num(g.gap_pct).toFixed(1)}%</div>
            </div>
          </div>
        `).join("")
      : `<div style="padding:14px; border-radius:8px; background:var(--usep-success-bg, #f0fdf4); border:1px solid var(--usep-success-border, #bbf7d0); color:var(--usep-success-dark, #166534); font-size:0.84rem; font-weight:600;">
           ✔ All mapped IGA and CDIO outcomes meet or exceed their target class attainment thresholds. You can still review or synthesize Step 11 CQI enhancements anytime.
         </div>`;

    // Student breakdown columns (union of keys across student_rows + mapped items)
    const cloKeys = collectKeys(studentRows, "clo_grades");
    const igaKeys = collectKeys(studentRows, "iga_scores", mappedIgas.map(x => x.code));
    const cdioKeys = collectKeys(studentRows, "cdio_scores", mappedCdios.map(x => x.code));

    const studentTableHtml = buildStudentBreakdownHtml(studentRows, cloKeys, igaKeys, cdioKeys);

    container.innerHTML = `
      <!-- Top Header Bar -->
      <div class="card" style="background:linear-gradient(135deg, #0f172a 0%, #1e3a8a 60%, #0f766e 100%); color:#ffffff; border-radius:12px; margin-bottom:16px;">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px;">
          <div>
            <div style="font-size:0.74rem; text-transform:uppercase; letter-spacing:0.06em; color:#bfdbfe; font-weight:700;">Step 10 · Outcomes-Based Quantification</div>
            <h2 style="margin:2px 0 4px; color:#ffffff; font-size:1.2rem;">
              🧩 CDIO Syllabus 3.0 &amp; USeP IGA Report — ${esc(data.course_code || "")} ${data.course_title ? "· " + esc(data.course_title) : ""}
            </h2>
            <div style="display:flex; align-items:center; flex-wrap:wrap; gap:8px;">
              <span style="font-size:0.80rem; color:#e2e8f0;">${esc(headerMeta)}</span>
              <span id="cdioIgaEvidenceCoveragePill" class="badge" style="background:rgba(255,255,255,0.16); color:#f8fafc; border:1px solid rgba(255,255,255,0.3); font-size:0.72rem; font-weight:700; padding:2px 9px; border-radius:999px;">${esc(evidenceCoverageText)}</span>
            </div>
          </div>
          <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center;">
            <button type="button" class="btn btn-light btn-sm" onclick="window.CdioIgaReport.loadAndRender('${esc(data.course_id || state.courseId)}', true)" style="font-weight:700;">
              🔄 Refresh
            </button>
            <button type="button" class="btn btn-success btn-sm" onclick="window.CdioIgaReport.exportReport('xlsx')" style="background:#15803d; border-color:#166534; font-weight:700;">
              📊 Export Excel (.xlsx)
            </button>
            <button type="button" class="btn btn-light btn-sm" onclick="window.CdioIgaReport.exportReport('csv')" style="font-weight:700;">
              📄 Export CSV (.csv)
            </button>
            <button type="button" class="btn btn-warning btn-sm" onclick="window.CdioIgaReport.feedGapsToCqi()" style="font-weight:700; color:#0f172a;">
              ➡️ Feed Gaps to CQI Plan (Step 11)
            </button>
          </div>
        </div>
      </div>

      <!-- 4 KPI Cards -->
      <div class="kpi-grid-4" style="display:grid; grid-template-columns:repeat(auto-fit, minmax(210px, 1fr)); gap:14px; margin-bottom:16px;">
        <div class="card iga-cdio-kpi-card" style="margin:0; border-left:4px solid var(--usep-primary, #1d4ed8);">
          <div style="font-size:0.74rem; font-weight:700; text-transform:uppercase; color:var(--usep-muted, #64748b);">IGA Mean Score &amp; Attainment</div>
          <div style="font-size:1.5rem; font-weight:800; color:var(--usep-text, #0f172a); margin:4px 0;">${fmtPct(summary.iga_avg_attainment_pct)}</div>
          <div style="font-size:0.78rem; color:var(--usep-text-secondary, #475569);">Mean Base-50 Score: <strong>${fmtScore(igaMeanScore)}</strong></div>
        </div>
        <div class="card iga-cdio-kpi-card" style="margin:0; border-left:4px solid var(--usep-success, #15803d);">
          <div style="font-size:0.74rem; font-weight:700; text-transform:uppercase; color:var(--usep-muted, #64748b);">IGA Targets Met</div>
          <div style="font-size:1.5rem; font-weight:800; color:var(--usep-success, #15803d); margin:4px 0;">${igaMetCount} / ${igaMappedCount}</div>
          <div style="font-size:0.78rem; color:var(--usep-text-secondary, #475569);">Mapped out of 5 USeP IGAs</div>
        </div>
        <div class="card iga-cdio-kpi-card" style="margin:0; border-left:4px solid var(--usep-teal, #0f766e);">
          <div style="font-size:0.74rem; font-weight:700; text-transform:uppercase; color:var(--usep-muted, #64748b);">CDIO Mean Score &amp; Attainment</div>
          <div style="font-size:1.5rem; font-weight:800; color:var(--usep-text, #0f172a); margin:4px 0;">${fmtPct(summary.cdio_avg_attainment_pct)}</div>
          <div style="font-size:0.78rem; color:var(--usep-text-secondary, #475569);">Mean Base-50 Score: <strong>${fmtScore(cdioMeanScore)}</strong></div>
        </div>
        <div class="card iga-cdio-kpi-card" style="margin:0; border-left:4px solid #7c3aed;">
          <div style="font-size:0.74rem; font-weight:700; text-transform:uppercase; color:var(--usep-muted, #64748b);">CDIO Standards Met</div>
          <div style="font-size:1.5rem; font-weight:800; color:var(--cdio-purple-fg, #5b21b6); margin:4px 0;">${cdioMetCount} / ${cdioMappedCount}</div>
          <div style="font-size:0.78rem; color:var(--usep-text-secondary, #475569);">Mapped CDIO Syllabus 3.0 standards</div>
        </div>
      </div>

      <!-- IGA Quantification Table -->
      <div class="card" style="margin-bottom:16px;">
        <div class="card-header" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
          <div>
            <h2 style="margin:0 0 2px;">🎓 USeP Institutional Graduate Attributes (IGA1–IGA5) Quantification</h2>
            <div style="font-size:0.78rem; color:var(--usep-text-secondary, #475569);">Direct attainment aggregated from aligned Course Learning Outcomes (Base-50 class record scores &amp; I-E-D levels).</div>
          </div>
          <span class="badge badge-co">${igaMappedCount} / 5 IGAs Mapped</span>
        </div>
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr>
                <th>IGA</th>
                <th>Attribute Title</th>
                <th>Aligned CLOs</th>
                <th style="text-align:center;">I-E-D</th>
                <th style="text-align:center;">Mean Score</th>
                <th>Target % vs Actual Attainment %</th>
                <th style="text-align:center;">Students Met</th>
                <th>Assessment Evidence</th>
                <th style="text-align:center;">Status</th>
              </tr>
            </thead>
            <tbody>${igaTableRowsHtml}</tbody>
          </table>
        </div>
      </div>

      <!-- CDIO Syllabus 3.0 Quantification Panel -->
      <div class="card" style="margin-bottom:16px;">
        <div class="card-header" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
          <div>
            <h2 style="margin:0 0 2px;">🧩 CDIO Syllabus 3.0 Quantification (Sections 1–4 &amp; Standards 1.1–4.8)</h2>
            <div style="font-size:0.78rem; color:var(--usep-text-secondary, #475569);">Click a Section card to filter standards below. Badges show I/T/U (Introduce / Teach / Utilize) &amp; I-E-D levels.</div>
          </div>
          <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
            <label style="display:inline-flex; align-items:center; gap:5px; font-size:0.78rem; font-weight:600; color:var(--usep-text-secondary, #334155); cursor:pointer;">
              <input type="checkbox" ${state.cdioMappedOnly ? "checked" : ""} onchange="window.CdioIgaReport.setCdioMappedOnly(this.checked)" />
              Mapped Standards Only
            </label>
            ${state.cdioSectionFilter !== "ALL"
              ? `<button type="button" class="btn btn-light btn-xs" onclick="window.CdioIgaReport.setCdioSectionFilter('ALL')">Show All Sections</button>`
              : ""}
          </div>
        </div>
        <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:12px; margin-bottom:16px;">
          ${sectionCardsHtml}
        </div>
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr>
                <th>Code</th>
                <th>Section</th>
                <th>CDIO Standard</th>
                <th>Specific Skills</th>
                <th>Aligned CLOs</th>
                <th style="text-align:center;">I/T/U &amp; I/E/D</th>
                <th style="text-align:center;">Mean Score</th>
                <th>Attainment % vs Target %</th>
                <th>Assessment Evidence</th>
                <th style="text-align:center;">Status</th>
              </tr>
            </thead>
            <tbody>${cdioTableRowsHtml || '<tr><td colspan="10" style="text-align:center; color:var(--usep-muted, #64748b); padding:16px;">No CDIO standards match the active filter.</td></tr>'}</tbody>
          </table>
        </div>
      </div>

      <!-- CQI Gap Feed Card -->
      <div class="card" style="margin-bottom:16px; border-left:4px solid var(--usep-warning, #d97706);">
        <div class="card-header" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
          <div>
            <h2 style="margin:0 0 2px;">🔄 CQI Gap Feed (IGA &amp; CDIO Action Items)</h2>
            <div style="font-size:0.78rem; color:var(--usep-text-secondary, #475569);">Automatically feeds unattained IGA and CDIO Syllabus 3.0 outcomes into Step 11 CQI synthesis.</div>
          </div>
          <button type="button" class="btn btn-primary btn-sm" onclick="window.CdioIgaReport.feedGapsToCqi()" style="font-weight:700;">
            ➡️ Open Step 11: CQI Plan &amp; Synthesize
          </button>
        </div>
        <div>${gapFeedHtml}</div>
      </div>

      <!-- Searchable Student-Level Breakdown Table -->
      <div class="card">
        <div class="card-header" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
          <div>
            <h2 style="margin:0 0 2px;">👩‍🎓 Student-Level (ID #) IGA &amp; CDIO Breakdown</h2>
            <div style="font-size:0.78rem; color:var(--usep-text-secondary, #475569);">Search by student ID # or name to inspect per-CLO, per-IGA, and per-CDIO scores.</div>
          </div>
          <div style="display:flex; align-items:center; gap:8px;">
            <input type="text" id="cdioIgaStudentSearchInput" value="${esc(state.studentSearchQuery)}"
              placeholder="🔍 Search ID # or student name..."
              oninput="window.CdioIgaReport.filterStudents(this.value)"
              style="padding:6px 10px; background:var(--usep-surface, #ffffff); color:var(--usep-text, #0f172a); border:1px solid var(--usep-border, #cbd5e1); border-radius:6px; font-size:0.82rem; width:230px;" />
            <span id="cdioIgaStudentCountChip" class="badge badge-sa">${studentRows.length} Students</span>
          </div>
        </div>
        <div id="cdioIgaStudentBreakdownWrap" style="overflow-x:auto;">
          ${studentTableHtml}
        </div>
      </div>
    `;
  }

  function collectKeys(studentRows, field, preferredOrder) {
    const seen = new Set();
    const out = [];
    (Array.isArray(preferredOrder) ? preferredOrder : []).forEach(k => {
      const key = String(k || "").trim();
      if (key && !seen.has(key)) {
        seen.add(key);
        out.push(key);
      }
    });
    (Array.isArray(studentRows) ? studentRows : []).forEach(row => {
      const obj = row && row[field];
      if (obj && typeof obj === "object") {
        Object.keys(obj).forEach(k => {
          const key = String(k || "").trim();
          if (key && !seen.has(key)) {
            seen.add(key);
            out.push(key);
          }
        });
      }
    });
    return out;
  }

  function buildStudentBreakdownHtml(studentRows, cloKeys, igaKeys, cdioKeys) {
    if (!studentRows.length) {
      return '<div style="padding:20px; text-align:center; color:var(--usep-muted, #64748b); font-size:0.85rem;">No student class record entries found for this course.</div>';
    }
    const q = (state.studentSearchQuery || "").trim().toLowerCase();
    const filtered = q
      ? studentRows.filter(r =>
          String(r.student_id || "").toLowerCase().includes(q) ||
          String(r.student_name || "").toLowerCase().includes(q)
        )
      : studentRows;

    const colHeaders = [
      "<th>#</th>",
      "<th>ID #</th>",
      "<th>Student Name</th>",
      ...cloKeys.map(k => `<th style="text-align:center; background:var(--usep-info-bg, #eff6ff); color:var(--usep-info-dark, #1e3a8a);">${esc(k)}</th>`),
      ...igaKeys.map(k => `<th style="text-align:center; background:var(--usep-success-bg, #f0fdf4); color:var(--usep-success-dark, #166534);">${esc(k)}</th>`),
      ...cdioKeys.map(k => `<th style="text-align:center; background:var(--usep-teal-bg, #f0fdfa); color:var(--usep-teal, #0f766e);">CDIO ${esc(k)}</th>`),
      `<th style="text-align:center; background:var(--usep-warning-bg, #fef3c7); color:var(--usep-warning-dark, #92400e);">IGA Avg</th>`,
      `<th style="text-align:center; background:var(--cdio-purple-bg, #ede9fe); color:var(--cdio-purple-fg, #5b21b6);">CDIO Avg</th>`
    ].join("");

    const bodyRows = filtered.length
      ? filtered.map((r, idx) => `
          <tr>
            <td>${idx + 1}</td>
            <td style="font-family:monospace; font-weight:700; white-space:nowrap;">${esc(r.student_id || "—")}</td>
            <td style="font-weight:600; white-space:nowrap;">${esc(r.student_name || "—")}</td>
            ${cloKeys.map(k => `<td style="text-align:center;">${fmtScore(r.clo_grades && r.clo_grades[k])}</td>`).join("")}
            ${igaKeys.map(k => `<td style="text-align:center;">${fmtScore(r.iga_scores && r.iga_scores[k])}</td>`).join("")}
            ${cdioKeys.map(k => `<td style="text-align:center;">${fmtScore(r.cdio_scores && r.cdio_scores[k])}</td>`).join("")}
            <td style="text-align:center; font-weight:800;">${fmtScore(r.iga_avg)}</td>
            <td style="text-align:center; font-weight:800;">${fmtScore(r.cdio_avg)}</td>
          </tr>
        `).join("")
      : `<tr><td colspan="${5 + cloKeys.length + igaKeys.length + cdioKeys.length}" style="text-align:center; color:var(--usep-muted, #64748b); padding:16px;">No students match "${esc(state.studentSearchQuery)}".</td></tr>`;

    return `
      <table>
        <thead><tr>${colHeaders}</tr></thead>
        <tbody>${bodyRows}</tbody>
      </table>
    `;
  }

  function filterStudents(query) {
    state.studentSearchQuery = String(query || "");
    const data = state.reportData;
    if (!data) return;
    const studentRows = Array.isArray(data.student_rows) ? data.student_rows : [];
    const mappedIgas = buildMergedIgas(data.iga_results).filter(r => Array.isArray(r.aligned_clos) && r.aligned_clos.length > 0);
    const mappedCdios = buildMergedCdioStandards(data.cdio_results).filter(r => Array.isArray(r.aligned_clos) && r.aligned_clos.length > 0);
    const cloKeys = collectKeys(studentRows, "clo_grades");
    const igaKeys = collectKeys(studentRows, "iga_scores", mappedIgas.map(x => x.code));
    const cdioKeys = collectKeys(studentRows, "cdio_scores", mappedCdios.map(x => x.code));

    const wrap = typeof document !== "undefined" ? document.getElementById("cdioIgaStudentBreakdownWrap") : null;
    if (wrap) {
      wrap.innerHTML = buildStudentBreakdownHtml(studentRows, cloKeys, igaKeys, cdioKeys);
    }
    const chip = typeof document !== "undefined" ? document.getElementById("cdioIgaStudentCountChip") : null;
    if (chip) {
      const q = state.studentSearchQuery.trim().toLowerCase();
      const count = q
        ? studentRows.filter(r =>
            String(r.student_id || "").toLowerCase().includes(q) ||
            String(r.student_name || "").toLowerCase().includes(q)
          ).length
        : studentRows.length;
      chip.textContent = `${count} / ${studentRows.length} Students`;
    }
  }

  function setCdioSectionFilter(sectionId) {
    const next = String(sectionId || "ALL");
    state.cdioSectionFilter = (state.cdioSectionFilter === next && next !== "ALL") ? "ALL" : next;
    if (state.reportData) renderReport(state.reportData);
  }

  function setCdioMappedOnly(checked) {
    state.cdioMappedOnly = Boolean(checked);
    if (state.reportData) renderReport(state.reportData);
  }

  async function exportReport(format) {
    const cid = state.courseId || globalScope.currentCourseId;
    if (!cid) {
      if (typeof globalScope.showToast === "function") {
        globalScope.showToast("Please select a course first.", "warning");
      }
      return;
    }
    if (typeof globalScope.flushPendingCourseChangesBeforeAction === "function") {
      try { await globalScope.flushPendingCourseChangesBeforeAction(); } catch (_) {}
    }
    const fmt = (String(format || "xlsx").toLowerCase() === "csv") ? "csv" : "xlsx";
    const url = `/api/courses/${encodeURIComponent(cid)}/export-cdio-iga-report?format=${fmt}`;
    if (typeof globalScope.open === "function") {
      globalScope.open(url, "_blank");
    }
  }

  async function feedGapsToCqi() {
    if (typeof globalScope.switchSyllabusStep === "function") {
      globalScope.switchSyllabusStep("tab-cqi");
    }
    if (typeof globalScope.synthesizeCourseCqiPlan === "function") {
      await globalScope.synthesizeCourseCqiPlan(false);
    }
  }

  const api = {
    loadAndRender,
    renderReport,
    reset,
    filterStudents,
    setCdioSectionFilter,
    setCdioMappedOnly,
    exportReport,
    feedGapsToCqi
  };

  globalScope.CdioIgaReport = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
