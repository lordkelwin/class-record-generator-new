/**
 * USeP College of Engineering — Institutional IGA & CDIO Syllabus 3.0 Dashboards
 * Pure SVG charts + strict RBAC-scoped views + interactive drilldowns.
 * Compatible with browser <script> and Node.js CommonJS / vm test harnesses.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.IgaCdioDashboards = api;
  }
  if (root && typeof root === "object") {
    root.IgaCdioDashboards = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const state = {
    activeView: "class",
    selectedProgram: "ALL",
    cdioSectionFilter: "ALL",
    igaSearchQuery: "",
    cdioSearchQuery: "",
    data: null,
    cache: {},
    loading: false,
    error: null
  };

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

  function escJsArg(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/\\/g, "\\\\")
      .replace(/'/g, "\\'")
      .replace(/"/g, '\\"');
  }

  function num(value, fallback) {
    const n = Number(value);
    return Number.isFinite(n) ? n : (fallback !== undefined ? fallback : 0);
  }

  function clampPct(value) {
    const n = num(value, 0);
    if (n < 0) return 0;
    if (n > 100) return 100;
    return n;
  }

  function fmtPct(value, digits) {
    const d = digits !== undefined ? digits : 1;
    return num(value, 0).toFixed(d) + "%";
  }

  function truncate(text, maxLen) {
    const s = String(text || "");
    if (s.length <= maxLen) return s;
    return s.slice(0, Math.max(1, maxLen - 1)) + "…";
  }

  function normalizeStatus(status, hasData, actual, target) {
    const raw = String(status || "").trim().toLowerCase();
    if (raw === "no data" || raw === "no_data" || !hasData) {
      return { key: "no-data", label: "No Data" };
    }
    if (raw === "met") {
      return { key: "met", label: "Met" };
    }
    if (raw === "not met" || raw === "not_met" || raw === "below target") {
      return { key: "not-met", label: "Not Met" };
    }
    return num(actual, 0) >= num(target, 50)
      ? { key: "met", label: "Met" }
      : { key: "not-met", label: "Not Met" };
  }

  function statusColor(statusKey) {
    if (statusKey === "met") return "var(--usep-success, #15803d)";
    if (statusKey === "not-met") return "var(--usep-danger-bright, #dc2626)";
    return "var(--usep-slate-400, #94a3b8)";
  }

  /**
   * Strict RBAC resolution:
   * - 'faculty': no program dropdown, restricted to handled courses only
   * - 'program': no switchable dropdown, locked to assigned program
   * - 'college': interactive program dropdown + reset button
   */
  function resolveRbacMode(rbac) {
    const r = rbac || {};
    const tier = String(r.scope_tier || "").trim().toLowerCase();
    const canSelect = Boolean(r.can_select_program);
    const lockedProg = r.locked_program ? String(r.locked_program).trim() : "";

    if (tier === "faculty") return "faculty";
    if (tier === "program") return "program";
    if (tier === "college" && canSelect) return "college";
    if (!canSelect && lockedProg) return "program";
    if (!canSelect && !lockedProg) return "faculty";
    return canSelect ? "college" : "faculty";
  }

  function renderRbacScopeBar(rbac, panelKind) {
    const r = rbac || {};
    const mode = resolveRbacMode(r);
    const isIga = panelKind === "iga";
    const title = isIga
      ? "Institutional Graduate Attributes (IGA) Dashboard"
      : "CDIO Syllabus 3.0 Attainment Dashboard";
    const subtitle = isIga
      ? "Aggregated attainment across USeP Institutional Graduate Attributes (IGA1–IGA5) and I-E-D progression."
      : "Aggregated attainment across CDIO Syllabus 3.0 Sections (1–4), Standards (1.1–4.8), and I-T-U progression.";

    const roleBadge = r.role_badge || r.role || (mode === "college" ? "College Oversight" : mode === "program" ? "Program Head" : "Faculty");
    const scopeLabel = r.scope_label || "";
    const selectedProg = String(r.selected_program || state.selectedProgram || "ALL");

    let rightControlHtml = "";
    let scopePillHtml = "";

    if (mode === "faculty") {
      scopePillHtml = '<span class="rbac-scope-pill faculty faculty-scope-badge">🔒 Scope: Your Handled Courses Only</span>';
      rightControlHtml = [
        '<div class="rbac-scope-controls">',
        '  <span class="rbac-scope-pill faculty faculty-scope-badge">🔒 Scope: Your Handled Courses Only</span>',
        `  <button type="button" class="rbac-refresh-btn" onclick="window.IgaCdioDashboards.loadData('${escJsArg(selectedProg)}', true)">🔄 Refresh</button>`,
        "</div>"
      ].join("\n");
    } else if (mode === "program") {
      const lockedCode = String(r.locked_program || r.selected_program || "Assigned Program");
      scopePillHtml = `<span class="rbac-scope-pill program program-locked-badge">🏛️ Program Head Scope: Locked to ${escHtml(lockedCode)}</span>`;
      rightControlHtml = [
        '<div class="rbac-scope-controls">',
        `  <span class="rbac-scope-pill program program-locked-badge">🏛️ Program Head Scope: Locked to ${escHtml(lockedCode)}</span>`,
        `  <button type="button" class="rbac-refresh-btn" onclick="window.IgaCdioDashboards.loadData('${escJsArg(lockedCode)}', true)">🔄 Refresh</button>`,
        "</div>"
      ].join("\n");
    } else {
      const selectId = isIga ? "igaDashProgramSelect" : "cdioDashProgramSelect";
      const programs = Array.isArray(r.available_programs) && r.available_programs.length
        ? r.available_programs
        : [{ code: "ALL", label: "All College Programs" }];
      const optionsHtml = programs.map(function (opt) {
        const code = String(opt && opt.code !== undefined ? opt.code : "ALL");
        const label = String(opt && opt.label !== undefined ? opt.label : code);
        const sel = code === selectedProg ? " selected" : "";
        return `<option value="${escHtml(code)}"${sel}>${escHtml(label)}</option>`;
      }).join("");

      scopePillHtml = `<span class="rbac-scope-pill college">🌐 ${escHtml(scopeLabel || "College-Wide Program Filter")}</span>`;
      rightControlHtml = [
        '<div class="rbac-scope-controls">',
        '  <div class="rbac-program-control">',
        `    <label class="rbac-program-label" for="${selectId}">Program Scope:</label>`,
        `    <select id="${selectId}" class="rbac-program-select" onchange="window.IgaCdioDashboards.onProgramChange(this.value)">${optionsHtml}</select>`,
        '    <button type="button" class="rbac-reset-btn" onclick="window.IgaCdioDashboards.onProgramChange(\'ALL\')" title="Reset to All College Programs">All College Programs</button>',
        "  </div>",
        `  <button type="button" class="rbac-refresh-btn" onclick="window.IgaCdioDashboards.loadData('${escJsArg(selectedProg)}', true)">🔄 Refresh</button>`,
        "</div>"
      ].join("\n");
    }

    return [
      '<div class="rbac-scope-bar">',
      '  <div class="rbac-scope-meta">',
      '    <div class="rbac-scope-title-row">',
      `      <h2 class="rbac-scope-title">${escHtml(title)}</h2>`,
      `      <span class="rbac-role-chip">${escHtml(roleBadge)}</span>`,
      `      ${scopePillHtml}`,
      "    </div>",
      `    <div class="rbac-scope-subtitle">${escHtml(subtitle)}${r.full_name ? " · Signed in as " + escHtml(r.full_name) : ""}</div>`,
      "  </div>",
      `  ${rightControlHtml}`,
      "</div>"
    ].join("\n");
  }

  function renderLevelPills(counts, prefixClass, labelsMap) {
    const obj = counts || {};
    const keys = Object.keys(labelsMap);
    const items = keys.map(function (k) {
      const c = num(obj[k], 0);
      if (c <= 0) return "";
      return `<span class="${prefixClass} ${prefixClass}-${k}" title="${escHtml(labelsMap[k])}">${escHtml(k)}: ${c}</span>`;
    }).filter(Boolean);
    if (!items.length) {
      return '<span class="status-pill no-data">No level tags</span>';
    }
    return `<span class="pills-cluster">${items.join("")}</span>`;
  }

  function renderIedArrayPills(levels) {
    const arr = Array.isArray(levels) ? levels : [];
    const labels = { I: "Introduce", E: "Emphasize", D: "Demonstrate" };
    if (!arr.length) return '<span class="status-pill no-data">—</span>';
    const pills = arr.map(function (lvl) {
      const k = String(lvl || "").trim().toUpperCase();
      if (!labels[k]) return `<span class="ied-pill">${escHtml(k)}</span>`;
      return `<span class="ied-pill ied-${k}" title="${escHtml(labels[k])}">${escHtml(k)}</span>`;
    });
    return `<span class="pills-cluster">${pills.join("")}</span>`;
  }

  /**
   * Pure SVG Pentagonal / N-Axis Spider Radar Chart.
   * axes: [{ code, label, actual, target, avgScore, status, courseCount, studentCount }]
   */
  function buildSvgRadarChart(axes, options) {
    const list = Array.isArray(axes) ? axes : [];
    const opts = options || {};
    const width = num(opts.width, 430);
    const height = num(opts.height, 330);
    const cx = width / 2;
    const cy = height / 2 + 4;
    const maxR = num(opts.radius, 100);
    const n = list.length;

    if (n < 3) {
      return [
        `<svg class="iga-radar-svg" viewBox="0 0 ${width} ${height}" width="100%" role="img" aria-label="${escHtml(opts.ariaLabel || "Radar Chart")}">`,
        `  <rect x="0" y="0" width="${width}" height="${height}" fill="var(--usep-surface, #ffffff)" rx="10" />`,
        `  <text x="${cx}" y="${cy}" text-anchor="middle" fill="var(--usep-muted, #64748b)" font-size="13" font-weight="600">At least 3 axes required for radar chart</text>`,
        "</svg>"
      ].join("\n");
    }

    function pointAt(index, pct) {
      const angle = -Math.PI / 2 + (2 * Math.PI * index) / n;
      const r = (clampPct(pct) / 100) * maxR;
      return {
        x: cx + r * Math.cos(angle),
        y: cy + r * Math.sin(angle),
        cos: Math.cos(angle),
        sin: Math.sin(angle)
      };
    }

    const rings = [25, 50, 75, 100].map(function (pct) {
      const pts = list.map(function (_, i) {
        const p = pointAt(i, pct);
        return p.x.toFixed(1) + "," + p.y.toFixed(1);
      }).join(" ");
      const isFifty = pct === 50;
      const labelY = (cy - (pct / 100) * maxR - 3).toFixed(1);
      return [
        `<polygon points="${pts}" fill="none" stroke="${isFifty ? "var(--usep-border, #cbd5e1)" : "var(--usep-border-subtle, #e2e8f0)"}" stroke-width="${isFifty ? "1.3" : "1"}" />`,
        `<text x="${(cx + 4).toFixed(1)}" y="${labelY}" fill="var(--usep-muted, #64748b)" font-size="9.5" font-weight="600">${pct}%</text>`
      ].join("");
    }).join("\n");

    const spokes = list.map(function (_, i) {
      const p = pointAt(i, 100);
      return `<line x1="${cx}" y1="${cy}" x2="${p.x.toFixed(1)}" y2="${p.y.toFixed(1)}" stroke="var(--usep-border-subtle, #e2e8f0)" stroke-width="1" />`;
    }).join("\n");

    const targetPoints = list.map(function (ax, i) {
      const p = pointAt(i, ax.target !== undefined ? ax.target : 50);
      return p.x.toFixed(1) + "," + p.y.toFixed(1);
    }).join(" ");

    const actualPoints = list.map(function (ax, i) {
      const p = pointAt(i, ax.actual);
      return p.x.toFixed(1) + "," + p.y.toFixed(1);
    }).join(" ");

    const targetDots = list.map(function (ax, i) {
      const targetVal = num(ax.target !== undefined ? ax.target : 50, 50);
      const p = pointAt(i, targetVal);
      return `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3" fill="var(--usep-warning, #d97706)" stroke="var(--usep-surface, #ffffff)" stroke-width="1"><title>${escHtml(ax.code)} Target Threshold: ${targetVal.toFixed(1)}%</title></circle>`;
    }).join("\n");

    const actualDots = list.map(function (ax, i) {
      const actualVal = clampPct(ax.actual);
      const targetVal = num(ax.target !== undefined ? ax.target : 50, 50);
      const avgVal = num(ax.avgScore, 0);
      const p = pointAt(i, actualVal);
      const tip = `${ax.code} (${ax.label}): Attainment ${actualVal.toFixed(1)}% vs Target ${targetVal.toFixed(1)}% · Mean Score ${avgVal.toFixed(1)}% (${num(ax.courseCount, 0)} courses, ${num(ax.studentCount, 0)} students)`;
      return `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4.6" fill="var(--usep-primary, #2563eb)" stroke="var(--usep-surface, #ffffff)" stroke-width="1.6"><title>${escHtml(tip)}</title></circle>`;
    }).join("\n");

    const labels = list.map(function (ax, i) {
      const p = pointAt(i, 122);
      let anchor = "middle";
      if (p.cos > 0.28) anchor = "start";
      else if (p.cos < -0.28) anchor = "end";
      const valLabel = ax.hasData === false ? "No Data" : fmtPct(ax.actual, 1);
      const dyOffset = p.sin > 0.75 ? 8 : (p.sin < -0.75 ? -6 : 0);
      return [
        `<text x="${p.x.toFixed(1)}" y="${(p.y + dyOffset).toFixed(1)}" text-anchor="${anchor}" font-family="Inter, sans-serif" font-size="11" font-weight="700" fill="var(--usep-text, #0f172a)">`,
        `  <tspan x="${p.x.toFixed(1)}" dy="0">${escHtml(ax.code)} (${escHtml(valLabel)})</tspan>`,
        `  <tspan x="${p.x.toFixed(1)}" dy="13" font-size="9.5" font-weight="600" fill="var(--usep-text-secondary, #475569)">${escHtml(truncate(ax.label, 22))}</tspan>`,
        "  <title>" + escHtml(`${ax.code}: ${ax.label} — ${valLabel}`) + "</title>",
        "</text>"
      ].join("");
    }).join("\n");

    return [
      `<svg class="iga-radar-svg" viewBox="0 0 ${width} ${height}" width="100%" role="img" aria-label="${escHtml(opts.ariaLabel || "Radar Attainment Chart")}">`,
      `  <g class="radar-grid">${rings}${spokes}</g>`,
      `  <polygon class="radar-target-polygon" points="${targetPoints}" fill="rgba(217, 119, 6, 0.10)" stroke="var(--usep-warning, #d97706)" stroke-width="2" stroke-dasharray="5,4" />`,
      `  <polygon class="radar-actual-polygon" points="${actualPoints}" fill="rgba(59, 130, 246, 0.24)" stroke="var(--usep-primary, #2563eb)" stroke-width="2.5" />`,
      `  <g class="radar-dots">${targetDots}${actualDots}</g>`,
      `  <g class="radar-labels">${labels}</g>`,
      "</svg>"
    ].join("\n");
  }

  /**
   * Pure SVG Horizontal Target-Threshold Bar Chart.
   * items: [{ code, label, actual, target, avgScore, status, hasData, courseCount, studentCount }]
   */
  function buildThresholdBarChartSvg(items, options) {
    const list = Array.isArray(items) ? items : [];
    const opts = options || {};
    const targetPct = clampPct(opts.targetPct !== undefined ? opts.targetPct : 50);
    const width = num(opts.width, 540);
    const padLeft = 158;
    const padRight = 68;
    const padTop = 34;
    const padBottom = 26;
    const rowH = 30;
    const barH = 16;
    const plotW = width - padLeft - padRight;

    if (!list.length) {
      return [
        `<svg class="iga-bar-svg" viewBox="0 0 ${width} 120" width="100%" role="img" aria-label="${escHtml(opts.ariaLabel || "Threshold Bar Chart")}">`,
        `  <text x="${width / 2}" y="64" text-anchor="middle" fill="var(--usep-muted, #64748b)" font-size="12" font-weight="600">No items match the current filter.</text>`,
        "</svg>"
      ].join("\n");
    }

    const height = padTop + list.length * rowH + padBottom;
    const plotBottom = height - padBottom;
    const thresholdX = padLeft + (targetPct / 100) * plotW;

    const gridTicks = [0, 25, 50, 75, 100].map(function (pct) {
      const gx = padLeft + (pct / 100) * plotW;
      return [
        `<line x1="${gx.toFixed(1)}" y1="${padTop - 6}" x2="${gx.toFixed(1)}" y2="${plotBottom}" stroke="var(--usep-border-subtle, #e2e8f0)" stroke-width="1" />`,
        `<text x="${gx.toFixed(1)}" y="${plotBottom + 15}" text-anchor="middle" fill="var(--usep-muted, #64748b)" font-size="9.5" font-weight="600">${pct}%</text>`
      ].join("");
    }).join("\n");

    const rows = list.map(function (item, idx) {
      const yCenter = padTop + idx * rowH + rowH / 2;
      const barY = yCenter - barH / 2;
      const itemTarget = clampPct(item.target !== undefined ? item.target : targetPct);
      const hasData = item.hasData !== undefined ? Boolean(item.hasData) : String(item.status || "").toLowerCase() !== "no data";
      const st = normalizeStatus(item.status, hasData, item.actual, itemTarget);
      const fill = statusColor(st.key);
      const actualVal = hasData ? clampPct(item.actual) : 0;
      const barW = Math.max(hasData && actualVal > 0 ? 3 : 0, (actualVal / 100) * plotW);
      const valText = st.key === "no-data" ? "No Data" : fmtPct(actualVal, 1);
      const tip = `${item.code} — ${item.label}: Attainment ${valText} (Target ${itemTarget.toFixed(0)}%) · Mean Score ${num(item.avgScore, 0).toFixed(1)}% · Status: ${st.label}`;

      return [
        '<g class="threshold-bar-row">',
        `  <title>${escHtml(tip)}</title>`,
        `  <text x="${padLeft - 10}" y="${(yCenter + 4).toFixed(1)}" text-anchor="end" font-size="11" font-weight="700" fill="var(--usep-text, #0f172a)">${escHtml(truncate(item.code + " " + (item.label || ""), 22))}</text>`,
        `  <rect x="${padLeft}" y="${barY.toFixed(1)}" width="${plotW}" height="${barH}" rx="4" fill="var(--usep-surface-subtle, #f1f5f9)" />`,
        `  <rect x="${padLeft}" y="${barY.toFixed(1)}" width="${barW.toFixed(1)}" height="${barH}" rx="4" fill="${fill}" />`,
        `  <text x="${padLeft + plotW + 8}" y="${(yCenter + 4).toFixed(1)}" text-anchor="start" font-size="10.5" font-weight="700" fill="${st.key === "no-data" ? "var(--usep-muted, #64748b)" : fill}">${escHtml(valText)}</text>`,
        "</g>"
      ].join("\n");
    }).join("\n");

    const thresholdLine = [
      `<line class="threshold-line" data-threshold-line="true" x1="${thresholdX.toFixed(1)}" y1="${padTop - 10}" x2="${thresholdX.toFixed(1)}" y2="${plotBottom + 2}" stroke="var(--usep-warning, #d97706)" stroke-width="2" stroke-dasharray="5,4" />`,
      `<rect x="${(thresholdX - 36).toFixed(1)}" y="4" width="72" height="18" rx="9" fill="var(--usep-warning-bg, #fef3c7)" stroke="var(--usep-warning-border, #fde68a)" />`,
      `<text x="${thresholdX.toFixed(1)}" y="16" text-anchor="middle" fill="var(--usep-warning-dark, #92400e)" font-size="9.5" font-weight="800">Target ${targetPct.toFixed(0)}%</text>`
    ].join("\n");

    return [
      `<svg class="iga-bar-svg" viewBox="0 0 ${width} ${height}" width="100%" role="img" aria-label="${escHtml(opts.ariaLabel || "Target Threshold Bar Chart")}">`,
      `  <g class="bar-grid">${gridTicks}</g>`,
      `  <g class="bar-rows">${rows}</g>`,
      `  <g class="bar-threshold-marker">${thresholdLine}</g>`,
      "</svg>"
    ].join("\n");
  }

  function renderEmptyGuidance(rbac, kind) {
    const mode = resolveRbacMode(rbac);
    const progHint = mode === "college"
      ? "Try selecting another program from the Program Scope dropdown above, or ensure courses have approved syllabi and recorded student scores."
      : "Approve a course syllabus in Step 1, verify CLO-to-IGA / CDIO mappings, and record student assessment scores in Step 4 Class Record.";
    return [
      '<div class="iga-cdio-empty-state">',
      `  <h4>No Evaluated ${kind === "iga" ? "IGA" : "CDIO"} Assessment Data Yet</h4>`,
      `  <p>${escHtml(progHint)}</p>`,
      "</div>"
    ].join("\n");
  }

  function renderIgaPanel(data) {
    if (data && typeof data === "object") {
      state.data = data;
      if (data.rbac && data.rbac.selected_program) {
        state.selectedProgram = String(data.rbac.selected_program);
      }
    }
    const payload = data || state.data || {};
    const rbac = payload.rbac || {};
    const iga = payload.iga_dashboard || {};
    const kpis = iga.kpis || {};
    const domains = Array.isArray(iga.domains) ? iga.domains : [];
    const contributions = Array.isArray(iga.course_contributions) ? iga.course_contributions : [];

    const targetPct = num(kpis.target_pct, 50);
    const overallAttainment = num(kpis.overall_attainment_pct, 0);
    const overallAvgScore = num(kpis.overall_avg_score, 0);
    const metCount = num(kpis.met_count, 0);
    const totalDomains = num(kpis.total_domains, domains.length || 5);
    const coursesEvaluated = num(kpis.courses_evaluated, 0);
    const studentsEvaluated = num(kpis.students_evaluated, 0);

    const hasAnyEvalData = coursesEvaluated > 0 && studentsEvaluated > 0;

    const kpiHtml = [
      '<div class="kpi-grid-4">',
      '  <div class="iga-cdio-kpi-card kpi-maroon">',
      '    <div class="iga-cdio-kpi-label">Overall IGA Attainment</div>',
      `    <div class="iga-cdio-kpi-value">${fmtPct(overallAttainment, 1)}</div>`,
      `    <div class="iga-cdio-kpi-sub">Target threshold: <strong>${fmtPct(targetPct, 0)}</strong></div>`,
      "  </div>",
      '  <div class="iga-cdio-kpi-card kpi-success">',
      '    <div class="iga-cdio-kpi-label">IGA Domains Met</div>',
      `    <div class="iga-cdio-kpi-value">${metCount} / ${totalDomains}</div>`,
      `    <div class="iga-cdio-kpi-sub">Domains meeting &ge; ${fmtPct(targetPct, 0)} class attainment</div>`,
      "  </div>",
      '  <div class="iga-cdio-kpi-card kpi-navy">',
      '    <div class="iga-cdio-kpi-label">Overall Mean Score</div>',
      `    <div class="iga-cdio-kpi-value">${fmtPct(overallAvgScore, 1)}</div>`,
      '    <div class="iga-cdio-kpi-sub">Base-50 weighted CLO-to-IGA score</div>',
      "  </div>",
      '  <div class="iga-cdio-kpi-card kpi-teal">',
      '    <div class="iga-cdio-kpi-label">Evaluated Scope</div>',
      `    <div class="iga-cdio-kpi-value">${coursesEvaluated} <span style="font-size:0.9rem;font-weight:600;color:var(--usep-muted, #64748b);">courses</span></div>`,
      `    <div class="iga-cdio-kpi-sub"><strong>${studentsEvaluated}</strong> student evaluations</div>`,
      "  </div>",
      "</div>"
    ].join("\n");

    const chartAxes = domains.map(function (d) {
      const cCount = num(d.course_count, 0);
      const sCount = num(d.student_count, 0);
      const hasD = cCount > 0 && sCount > 0 && String(d.status || "").toLowerCase() !== "no data";
      return {
        code: d.code || "IGA",
        label: d.short_label || d.title || d.code || "",
        actual: hasD ? num(d.attainment_rate_pct, 0) : 0,
        target: num(d.target_pct !== undefined ? d.target_pct : targetPct, targetPct),
        avgScore: num(d.avg_score, 0),
        status: d.status || (hasD ? "Met" : "No Data"),
        hasData: hasD,
        courseCount: cCount,
        studentCount: sCount
      };
    });

    const radarSvg = buildSvgRadarChart(chartAxes, {
      ariaLabel: "IGA Attainment Pentagonal Radar Chart"
    });
    const barSvg = buildThresholdBarChartSvg(chartAxes, {
      targetPct: targetPct,
      ariaLabel: "IGA Target-Threshold Attainment Bar Chart"
    });

    const chartsHtml = [
      '<div class="chart-grid-2">',
      '  <div class="chart-card">',
      '    <div class="chart-card-header">',
      "      <div>",
      '        <h3 class="chart-card-title">IGA Attainment Radar (IGA1–IGA5)</h3>',
      '        <p class="chart-card-subtitle">Actual class attainment polygon vs institutional target threshold</p>',
      "      </div>",
      `      <span class="chart-target-chip">Target: ${fmtPct(targetPct, 0)}</span>`,
      "    </div>",
      `    <div class="chart-svg-wrap">${radarSvg}</div>`,
      '    <div class="chart-legend">',
      '      <span class="chart-legend-item"><span class="chart-legend-swatch" style="background:rgba(59,130,246,0.32);border:2px solid var(--usep-primary, #2563eb);"></span> Actual Attainment %</span>',
      '      <span class="chart-legend-item"><span class="chart-legend-line"></span> Target Threshold %</span>',
      "    </div>",
      "  </div>",
      '  <div class="chart-card">',
      '    <div class="chart-card-header">',
      "      <div>",
      '        <h3 class="chart-card-title">IGA Target-Threshold Comparison</h3>',
      '        <p class="chart-card-subtitle">Green = Met target · Red = Below target · Gray = No Data</p>',
      "      </div>",
      `      <span class="chart-target-chip">Line: ${fmtPct(targetPct, 0)}</span>`,
      "    </div>",
      `    <div class="chart-svg-wrap">${barSvg}</div>`,
      '    <div class="chart-legend">',
      '      <span class="chart-legend-item"><span class="chart-legend-swatch" style="background:var(--usep-success, #15803d);"></span> Met</span>',
      '      <span class="chart-legend-item"><span class="chart-legend-swatch" style="background:var(--usep-danger-bright, #dc2626);"></span> Not Met</span>',
      '      <span class="chart-legend-item"><span class="chart-legend-swatch" style="background:var(--usep-slate-400, #94a3b8);"></span> No Data</span>',
      "    </div>",
      "  </div>",
      "</div>"
    ].join("\n");

    const domainCardsHtml = domains.length ? [
      '<div class="iga-domain-grid">',
      domains.map(function (d) {
        const dTarget = num(d.target_pct !== undefined ? d.target_pct : targetPct, targetPct);
        const hasD = num(d.course_count, 0) > 0 && num(d.student_count, 0) > 0 && String(d.status || "").toLowerCase() !== "no data";
        const st = normalizeStatus(d.status, hasD, d.attainment_rate_pct, dTarget);
        const att = hasD ? clampPct(d.attainment_rate_pct) : 0;
        const iedHtml = renderLevelPills(d.ied_counts, "ied-pill", {
          I: "Introduce",
          E: "Emphasize",
          D: "Demonstrate"
        });
        return [
          '<div class="iga-domain-card">',
          '  <div class="domain-card-top">',
          `    <span class="domain-code-tag">${escHtml(d.code)}</span>`,
          `    <span class="status-pill ${st.key}">${escHtml(st.label)}</span>`,
          "  </div>",
          `  <div class="domain-card-title" title="${escHtml(d.title || "")}">${escHtml(d.short_label || d.title || d.code)}</div>`,
          '  <div class="domain-metrics-row">',
          `    <span class="domain-attainment-big">${st.key === "no-data" ? "—" : fmtPct(att, 1)}</span>`,
          `    <span class="domain-avg-score">Mean: ${st.key === "no-data" ? "—" : fmtPct(d.avg_score, 1)}</span>`,
          "  </div>",
          '  <div class="iga-cdio-progress-track">',
          `    <div class="iga-cdio-progress-fill ${st.key}" style="width:${att.toFixed(1)}%;"></div>`,
          `    <div class="iga-cdio-target-marker" style="left:${clampPct(dTarget).toFixed(1)}%;" title="Target ${dTarget.toFixed(0)}%"></div>`,
          "  </div>",
          '  <div class="domain-meta-footer">',
          `    <span>${num(d.course_count, 0)} courses · ${num(d.student_count, 0)} students</span>`,
          `    ${iedHtml}`,
          "  </div>",
          "</div>"
        ].join("\n");
      }).join("\n"),
      "</div>"
    ].join("\n") : "";

    const contribRowsHtml = renderIgaContributionsRows(contributions, targetPct, state.igaSearchQuery);

    const contribSectionHtml = [
      '<div class="iga-cdio-section-card">',
      '  <div class="iga-cdio-section-hdr">',
      '    <div>',
      '      <h3>Course-by-Course IGA Contribution</h3>',
      '      <div style="font-size:0.75rem;color:var(--usep-muted, #64748b);">Shows each course’s I-E-D alignment, per-IGA mean score, and overall attainment rate.</div>',
      "    </div>",
      `    <input id="igaContribSearchInput" type="search" class="iga-cdio-search-input" value="${escHtml(state.igaSearchQuery)}" placeholder="Filter course, program, instructor…" oninput="window.IgaCdioDashboards.filterContributions('iga', this.value)" />`,
      "  </div>",
      '  <div class="iga-cdio-table-wrap">',
      '    <table class="iga-cdio-table">',
      "      <thead><tr>",
      "        <th>Course</th><th>Section</th><th>Program</th><th>Instructor</th><th>Students</th><th>I-E-D</th><th>IGA Scores</th><th>Attainment %</th><th>Action</th>",
      "      </tr></thead>",
      `      <tbody id="igaContribTableBody">${contribRowsHtml}</tbody>`,
      "    </table>",
      "  </div>",
      "</div>"
    ].join("\n");

    const html = [
      renderRbacScopeBar(rbac, "iga"),
      kpiHtml,
      !hasAnyEvalData ? renderEmptyGuidance(rbac, "iga") : "",
      chartsHtml,
      domainCardsHtml,
      contribSectionHtml
    ].filter(Boolean).join("\n");

    const doc = getDoc();
    if (doc) {
      const container = doc.getElementById("dashPanelIga");
      if (container) container.innerHTML = html;
    }
    return html;
  }

  function renderIgaContributionsRows(contributions, targetPct, query) {
    const q = String(query || "").trim().toLowerCase();
    const filtered = (Array.isArray(contributions) ? contributions : []).filter(function (c) {
      if (!q) return true;
      const hay = [c.course_code, c.course_title, c.section, c.program_code, c.instructor].join(" ").toLowerCase();
      return hay.includes(q);
    });
    if (!filtered.length) {
      return '<tr><td colspan="9" style="text-align:center;color:var(--usep-muted, #64748b);padding:18px;">No matching course contributions found.</td></tr>';
    }
    return filtered.map(function (c) {
      const scores = c.iga_scores || {};
      const keys = Object.keys(scores).sort();
      const scoreChips = keys.length ? keys.map(function (k) {
        const val = num(scores[k], 0);
        const cls = val >= 75 ? "met" : "not-met";
        return `<span class="score-mini-chip ${cls}">${escHtml(k)}: ${val.toFixed(1)}%</span>`;
      }).join(" ") : '<span style="color:var(--usep-muted, #64748b);">—</span>';
      const att = num(c.avg_attainment_pct, 0);
      const attCls = att >= num(targetPct, 50) ? "met" : "not-met";
      return [
        "<tr>",
        `  <td><strong>${escHtml(c.course_code)}</strong><div style="font-size:0.73rem;color:var(--usep-muted, #64748b);">${escHtml(c.course_title || "")}</div></td>`,
        `  <td>${escHtml(c.section || "—")}</td>`,
        `  <td><span class="score-mini-chip">${escHtml(c.program_code || "—")}</span></td>`,
        `  <td>${escHtml(c.instructor || "—")}</td>`,
        `  <td>${num(c.student_count, 0)}</td>`,
        `  <td>${renderIedArrayPills(c.ied_levels)}</td>`,
        `  <td><div style="display:flex;flex-wrap:wrap;gap:4px;">${scoreChips}</div></td>`,
        `  <td><span class="status-pill ${attCls}">${fmtPct(att, 1)}</span></td>`,
        `  <td><button type="button" class="inspect-report-btn" onclick="window.IgaCdioDashboards.inspectCourseReport('${escJsArg(c.course_id)}')">Inspect Report &rarr;</button></td>`,
        "</tr>"
      ].join("\n");
    }).join("\n");
  }

  function renderCdioPanel(data) {
    if (data && typeof data === "object") {
      state.data = data;
      if (data.rbac && data.rbac.selected_program) {
        state.selectedProgram = String(data.rbac.selected_program);
      }
    }
    const payload = data || state.data || {};
    const rbac = payload.rbac || {};
    const cdio = payload.cdio_dashboard || {};
    const kpis = cdio.kpis || {};
    const sections = Array.isArray(cdio.sections) ? cdio.sections : [];
    const standards = Array.isArray(cdio.standards) ? cdio.standards : [];
    const contributions = Array.isArray(cdio.course_contributions) ? cdio.course_contributions : [];

    const targetPct = num(kpis.target_pct, 50);
    const overallAttainment = num(kpis.overall_attainment_pct, 0);
    const overallAvgScore = num(kpis.overall_avg_score, 0);
    const metStandards = num(kpis.met_standards_count, 0);
    const mappedStandards = num(kpis.mapped_standards_count, standards.length || 0);
    const coursesEvaluated = num(kpis.courses_evaluated, 0);
    const studentsEvaluated = num(kpis.students_evaluated, 0);
    const hasAnyEvalData = coursesEvaluated > 0 && studentsEvaluated > 0;

    const activeSec = String(state.cdioSectionFilter || "ALL");

    const kpiHtml = [
      '<div class="kpi-grid-4">',
      '  <div class="iga-cdio-kpi-card kpi-maroon">',
      '    <div class="iga-cdio-kpi-label">Overall CDIO Attainment</div>',
      `    <div class="iga-cdio-kpi-value">${fmtPct(overallAttainment, 1)}</div>`,
      `    <div class="iga-cdio-kpi-sub">Target threshold: <strong>${fmtPct(targetPct, 0)}</strong></div>`,
      "  </div>",
      '  <div class="iga-cdio-kpi-card kpi-success">',
      '    <div class="iga-cdio-kpi-label">CDIO Standards Met</div>',
      `    <div class="iga-cdio-kpi-value">${metStandards} / ${mappedStandards}</div>`,
      `    <div class="iga-cdio-kpi-sub">Mapped standards &ge; ${fmtPct(targetPct, 0)} attainment</div>`,
      "  </div>",
      '  <div class="iga-cdio-kpi-card kpi-navy">',
      '    <div class="iga-cdio-kpi-label">Overall Mean Score</div>',
      `    <div class="iga-cdio-kpi-value">${fmtPct(overallAvgScore, 1)}</div>`,
      '    <div class="iga-cdio-kpi-sub">Base-50 weighted CDIO Syllabus 3.0</div>',
      "  </div>",
      '  <div class="iga-cdio-kpi-card kpi-teal">',
      '    <div class="iga-cdio-kpi-label">Evaluated Scope</div>',
      `    <div class="iga-cdio-kpi-value">${coursesEvaluated} <span style="font-size:0.9rem;font-weight:600;color:var(--usep-muted, #64748b);">courses</span></div>`,
      `    <div class="iga-cdio-kpi-sub"><strong>${studentsEvaluated}</strong> student evaluations</div>`,
      "  </div>",
      "</div>"
    ].join("\n");

    const sectionAxes = sections.map(function (s) {
      const cCount = num(s.course_count, 0);
      const sCount = num(s.student_count, 0);
      const hasD = cCount > 0 && sCount > 0 && String(s.status || "").toLowerCase() !== "no data";
      return {
        code: "Sec " + (s.section_id || ""),
        label: s.short_title || s.title || ("Section " + s.section_id),
        actual: hasD ? num(s.attainment_rate_pct, 0) : 0,
        target: num(s.target_pct !== undefined ? s.target_pct : targetPct, targetPct),
        avgScore: num(s.avg_score, 0),
        status: s.status || (hasD ? "Met" : "No Data"),
        hasData: hasD,
        courseCount: cCount,
        studentCount: sCount
      };
    });

    const filteredStandards = standards.filter(function (st) {
      return activeSec === "ALL" || String(st.section_id || "") === activeSec;
    });

    const barItems = filteredStandards.map(function (st) {
      const cCount = num(st.course_count, 0);
      const sCount = num(st.student_count, 0);
      const hasD = cCount > 0 && sCount > 0 && String(st.status || "").toLowerCase() !== "no data";
      return {
        code: st.code || "",
        label: st.title || "",
        actual: hasD ? num(st.attainment_rate_pct, 0) : 0,
        target: num(st.target_pct !== undefined ? st.target_pct : targetPct, targetPct),
        avgScore: num(st.avg_score, 0),
        status: st.status || (hasD ? "Met" : "No Data"),
        hasData: hasD,
        courseCount: cCount,
        studentCount: sCount
      };
    });

    const radarSvg = buildSvgRadarChart(sectionAxes, {
      ariaLabel: "CDIO Sections 1-4 Radar Attainment Chart"
    });
    const barSvg = buildThresholdBarChartSvg(barItems, {
      targetPct: targetPct,
      ariaLabel: "CDIO Standards Target-Threshold Bar Chart"
    });

    const filterBtnsHtml = ["ALL", "1", "2", "3", "4"].map(function (secKey) {
      const lbl = secKey === "ALL" ? "All Sections" : ("Sec " + secKey);
      const cls = activeSec === secKey ? "cdio-filter-pill active" : "cdio-filter-pill";
      return `<button type="button" class="${cls}" onclick="window.IgaCdioDashboards.filterCdioStandardsBySection('${secKey}')">${lbl}</button>`;
    }).join("");

    const chartsHtml = [
      '<div class="chart-grid-2">',
      '  <div class="chart-card">',
      '    <div class="chart-card-header">',
      "      <div>",
      '        <h3 class="chart-card-title">CDIO Sections Radar (Sections 1–4)</h3>',
      '        <p class="chart-card-subtitle">4-pillar CDIO Syllabus 3.0 actual attainment vs target polygon</p>',
      "      </div>",
      `      <span class="chart-target-chip">Target: ${fmtPct(targetPct, 0)}</span>`,
      "    </div>",
      `    <div class="chart-svg-wrap">${radarSvg}</div>`,
      '    <div class="chart-legend">',
      '      <span class="chart-legend-item"><span class="chart-legend-swatch" style="background:rgba(59,130,246,0.32);border:2px solid var(--usep-primary, #2563eb);"></span> Actual Attainment %</span>',
      '      <span class="chart-legend-item"><span class="chart-legend-line"></span> Target Threshold %</span>',
      "    </div>",
      "  </div>",
      '  <div class="chart-card">',
      '    <div class="chart-card-header">',
      "      <div>",
      '        <h3 class="chart-card-title">CDIO Standards Threshold Chart</h3>',
      '        <p class="chart-card-subtitle">Filter by CDIO Section to inspect individual standard attainment</p>',
      "      </div>",
      `      <div class="cdio-section-filter-bar">${filterBtnsHtml}</div>`,
      "    </div>",
      `    <div class="chart-svg-wrap">${barSvg}</div>`,
      '    <div class="chart-legend">',
      '      <span class="chart-legend-item"><span class="chart-legend-swatch" style="background:var(--usep-success, #15803d);"></span> Met</span>',
      '      <span class="chart-legend-item"><span class="chart-legend-swatch" style="background:var(--usep-danger-bright, #dc2626);"></span> Not Met</span>',
      '      <span class="chart-legend-item"><span class="chart-legend-swatch" style="background:var(--usep-slate-400, #94a3b8);"></span> No Data</span>',
      "    </div>",
      "  </div>",
      "</div>"
    ].join("\n");

    const sectionCardsHtml = sections.length ? [
      '<div class="cdio-section-grid">',
      sections.map(function (s) {
        const sId = String(s.section_id || "");
        const sTarget = num(s.target_pct !== undefined ? s.target_pct : targetPct, targetPct);
        const hasD = num(s.course_count, 0) > 0 && num(s.student_count, 0) > 0 && String(s.status || "").toLowerCase() !== "no data";
        const st = normalizeStatus(s.status, hasD, s.attainment_rate_pct, sTarget);
        const att = hasD ? clampPct(s.attainment_rate_pct) : 0;
        const ituHtml = renderLevelPills(s.itu_counts, "itu-pill", {
          I: "Introduce",
          T: "Teach",
          U: "Utilize"
        });
        const selectedCls = activeSec === sId ? " is-selected" : "";
        return [
          `<div class="cdio-section-card is-clickable${selectedCls}" onclick="window.IgaCdioDashboards.filterCdioStandardsBySection('${escJsArg(activeSec === sId ? "ALL" : sId)}')" title="Click to filter standards by Section ${escHtml(sId)}">`,
          '  <div class="domain-card-top">',
          `    <span class="domain-code-tag">Section ${escHtml(sId)}</span>`,
          `    <span class="status-pill ${st.key}">${escHtml(st.label)}</span>`,
          "  </div>",
          `  <div class="domain-card-title">${escHtml(s.short_title || s.title || ("Section " + sId))}</div>`,
          '  <div class="domain-metrics-row">',
          `    <span class="domain-attainment-big">${st.key === "no-data" ? "—" : fmtPct(att, 1)}</span>`,
          `    <span class="domain-avg-score">Mean: ${st.key === "no-data" ? "—" : fmtPct(s.avg_score, 1)}</span>`,
          "  </div>",
          '  <div class="iga-cdio-progress-track">',
          `    <div class="iga-cdio-progress-fill ${st.key}" style="width:${att.toFixed(1)}%;"></div>`,
          `    <div class="iga-cdio-target-marker" style="left:${clampPct(sTarget).toFixed(1)}%;"></div>`,
          "  </div>",
          '  <div class="domain-meta-footer">',
          `    <span>${num(s.course_count, 0)} courses · ${num(s.student_count, 0)} students</span>`,
          `    ${ituHtml}`,
          "  </div>",
          "</div>"
        ].join("\n");
      }).join("\n"),
      "</div>"
    ].join("\n") : "";

    const standardsRowsHtml = filteredStandards.length ? filteredStandards.map(function (stObj) {
      const sTarget = num(stObj.target_pct !== undefined ? stObj.target_pct : targetPct, targetPct);
      const hasD = num(stObj.course_count, 0) > 0 && num(stObj.student_count, 0) > 0 && String(stObj.status || "").toLowerCase() !== "no data";
      const st = normalizeStatus(stObj.status, hasD, stObj.attainment_rate_pct, sTarget);
      const ituHtml = renderLevelPills(stObj.itu_counts, "itu-pill", { I: "Introduce", T: "Teach", U: "Utilize" });
      const iedHtml = renderLevelPills(stObj.ied_counts, "ied-pill", { I: "Introduce", E: "Emphasize", D: "Demonstrate" });
      return [
        "<tr>",
        `  <td><strong>${escHtml(stObj.code)}</strong></td>`,
        `  <td>Sec ${escHtml(stObj.section_id)}</td>`,
        `  <td>${escHtml(stObj.title)}</td>`,
        `  <td>${ituHtml}</td>`,
        `  <td>${iedHtml}</td>`,
        `  <td>${num(stObj.course_count, 0)} / ${num(stObj.student_count, 0)}</td>`,
        `  <td>${st.key === "no-data" ? "—" : fmtPct(stObj.avg_score, 1)}</td>`,
        `  <td>${st.key === "no-data" ? "—" : fmtPct(stObj.attainment_rate_pct, 1)}</td>`,
        `  <td><span class="status-pill ${st.key}">${escHtml(st.label)}</span></td>`,
        "</tr>"
      ].join("\n");
    }).join("\n") : '<tr><td colspan="9" style="text-align:center;color:var(--usep-muted, #64748b);padding:16px;">No CDIO standards in this section.</td></tr>';

    const standardsTableHtml = [
      '<div class="iga-cdio-section-card">',
      '  <div class="iga-cdio-section-hdr">',
      "    <div>",
      `      <h3>CDIO Syllabus 3.0 Standards Breakdown ${activeSec === "ALL" ? "(All Sections)" : "(Section " + escHtml(activeSec) + ")"}</h3>`,
      '      <div style="font-size:0.75rem;color:var(--usep-muted, #64748b);">Shows I-T-U (Introduce / Teach / Utilize) and I-E-D levels alongside mean scores and attainment rates.</div>',
      "    </div>",
      `    <div class="cdio-section-filter-bar">${filterBtnsHtml}</div>`,
      "  </div>",
      '  <div class="iga-cdio-table-wrap">',
      '    <table class="iga-cdio-table">',
      "      <thead><tr>",
      "        <th>Code</th><th>Section</th><th>Standard Title</th><th>I-T-U</th><th>I-E-D</th><th>Courses / Students</th><th>Mean Score</th><th>Attainment %</th><th>Status</th>",
      "      </tr></thead>",
      `      <tbody>${standardsRowsHtml}</tbody>`,
      "    </table>",
      "  </div>",
      "</div>"
    ].join("\n");

    const contribRowsHtml = renderCdioContributionsRows(contributions, targetPct, state.cdioSearchQuery);

    const contribSectionHtml = [
      '<div class="iga-cdio-section-card">',
      '  <div class="iga-cdio-section-hdr">',
      "    <div>",
      '      <h3>Course-by-Course CDIO Contribution</h3>',
      '      <div style="font-size:0.75rem;color:var(--usep-muted, #64748b);">Per-course CDIO codes, Section 1–4 scores, and direct drilldown to course quantification report.</div>',
      "    </div>",
      `    <input id="cdioContribSearchInput" type="search" class="iga-cdio-search-input" value="${escHtml(state.cdioSearchQuery)}" placeholder="Filter course, CDIO code, instructor…" oninput="window.IgaCdioDashboards.filterContributions('cdio', this.value)" />`,
      "  </div>",
      '  <div class="iga-cdio-table-wrap">',
      '    <table class="iga-cdio-table">',
      "      <thead><tr>",
      "        <th>Course</th><th>Section</th><th>Program</th><th>Instructor</th><th>Students</th><th>CDIO Codes</th><th>Section Scores</th><th>Mean / Attainment</th><th>Action</th>",
      "      </tr></thead>",
      `      <tbody id="cdioContribTableBody">${contribRowsHtml}</tbody>`,
      "    </table>",
      "  </div>",
      "</div>"
    ].join("\n");

    const html = [
      renderRbacScopeBar(rbac, "cdio"),
      kpiHtml,
      !hasAnyEvalData ? renderEmptyGuidance(rbac, "cdio") : "",
      chartsHtml,
      sectionCardsHtml,
      standardsTableHtml,
      contribSectionHtml
    ].filter(Boolean).join("\n");

    const doc = getDoc();
    if (doc) {
      const container = doc.getElementById("dashPanelCdio");
      if (container) container.innerHTML = html;
    }
    return html;
  }

  function renderCdioContributionsRows(contributions, targetPct, query) {
    const q = String(query || "").trim().toLowerCase();
    const filtered = (Array.isArray(contributions) ? contributions : []).filter(function (c) {
      if (!q) return true;
      const codes = Array.isArray(c.cdio_codes) ? c.cdio_codes.join(" ") : "";
      const hay = [c.course_code, c.course_title, c.section, c.program_code, c.instructor, codes].join(" ").toLowerCase();
      return hay.includes(q);
    });
    if (!filtered.length) {
      return '<tr><td colspan="9" style="text-align:center;color:var(--usep-muted, #64748b);padding:18px;">No matching course contributions found.</td></tr>';
    }
    return filtered.map(function (c) {
      const codes = Array.isArray(c.cdio_codes) ? c.cdio_codes : [];
      const codeChips = codes.length
        ? codes.map(function (cd) { return `<span class="score-mini-chip">${escHtml(cd)}</span>`; }).join(" ")
        : '<span style="color:var(--usep-muted, #64748b);">—</span>';
      const secScores = c.section_scores || {};
      const secKeys = Object.keys(secScores).sort();
      const secChips = secKeys.length ? secKeys.map(function (k) {
        const val = num(secScores[k], 0);
        const cls = val >= 75 ? "met" : "not-met";
        return `<span class="score-mini-chip ${cls}">S${escHtml(k)}: ${val.toFixed(1)}%</span>`;
      }).join(" ") : '<span style="color:var(--usep-muted, #64748b);">—</span>';
      const att = num(c.avg_attainment_pct, 0);
      const mean = num(c.avg_score, 0);
      const attCls = att >= num(targetPct, 50) ? "met" : "not-met";
      return [
        "<tr>",
        `  <td><strong>${escHtml(c.course_code)}</strong><div style="font-size:0.73rem;color:var(--usep-muted, #64748b);">${escHtml(c.course_title || "")}</div></td>`,
        `  <td>${escHtml(c.section || "—")}</td>`,
        `  <td><span class="score-mini-chip">${escHtml(c.program_code || "—")}</span></td>`,
        `  <td>${escHtml(c.instructor || "—")}</td>`,
        `  <td>${num(c.student_count, 0)}</td>`,
        `  <td><div style="display:flex;flex-wrap:wrap;gap:4px;">${codeChips}</div></td>`,
        `  <td><div style="display:flex;flex-wrap:wrap;gap:4px;">${secChips}</div></td>`,
        `  <td><strong>${fmtPct(mean, 1)}</strong> · <span class="status-pill ${attCls}">${fmtPct(att, 1)}</span></td>`,
        `  <td><button type="button" class="inspect-report-btn" onclick="window.IgaCdioDashboards.inspectCourseReport('${escJsArg(c.course_id)}')">Inspect Report &rarr;</button></td>`,
        "</tr>"
      ].join("\n");
    }).join("\n");
  }

  function renderLoading(view) {
    const doc = getDoc();
    if (!doc) return;
    const html = '<div class="iga-cdio-loading">Loading institutional ' + (view === "cdio" ? "CDIO Syllabus 3.0" : "IGA") + " analytics…</div>";
    const elIga = doc.getElementById("dashPanelIga");
    const elCdio = doc.getElementById("dashPanelCdio");
    if (view === "iga" && elIga && !state.data) elIga.innerHTML = html;
    if (view === "cdio" && elCdio && !state.data) elCdio.innerHTML = html;
  }

  function renderError(message, progCode) {
    const doc = getDoc();
    if (!doc) return;
    const html = [
      '<div class="iga-cdio-empty-state is-error" style="border-color:var(--usep-danger-border, #fecaca);background:var(--usep-danger-bg, #fef2f2);">',
      '  <h4 style="color:var(--usep-danger-dark, #991b1b);">Unable to Load IGA / CDIO Dashboard</h4>',
      `  <p style="color:var(--usep-danger-dark, #7f1d1d);">${escHtml(message || "Request failed.")}</p>`,
      `  <div style="margin-top:12px;"><button type="button" class="rbac-refresh-btn" onclick="window.IgaCdioDashboards.loadData('${escJsArg(progCode || "ALL")}', true)">🔄 Retry</button></div>`,
      "</div>"
    ].join("\n");
    const elIga = doc.getElementById("dashPanelIga");
    const elCdio = doc.getElementById("dashPanelCdio");
    if (elIga) elIga.innerHTML = html;
    if (elCdio) elCdio.innerHTML = html;
  }

  async function loadData(programCode, forceRefresh) {
    const prog = (programCode !== undefined && programCode !== null && String(programCode).trim() !== "")
      ? String(programCode).trim()
      : (state.selectedProgram || "ALL");

    if (!forceRefresh && state.cache[prog]) {
      state.data = state.cache[prog];
      renderIgaPanel(state.data);
      renderCdioPanel(state.data);
      return state.data;
    }

    if (typeof fetch !== "function") {
      return state.data;
    }

    state.loading = true;
    state.error = null;
    renderLoading(state.activeView);

    try {
      const resp = await fetch("/api/dashboard/iga-cdio?program=" + encodeURIComponent(prog), {
        credentials: "same-origin"
      });
      if (!resp.ok) {
        let errMsg = "HTTP " + resp.status;
        try {
          const errJson = await resp.json();
          if (errJson && errJson.error) errMsg = errJson.error;
        } catch (_) {}
        throw new Error(errMsg);
      }
      const data = await resp.json();
      state.data = data;
      const effectiveProg = (data && data.rbac && data.rbac.selected_program)
        ? String(data.rbac.selected_program)
        : prog;
      state.selectedProgram = effectiveProg;
      state.cache[effectiveProg] = data;
      state.cache[prog] = data;
      renderIgaPanel(data);
      renderCdioPanel(data);
      return data;
    } catch (err) {
      state.error = err && err.message ? err.message : String(err);
      renderError(state.error, prog);
      return null;
    } finally {
      state.loading = false;
    }
  }

  function onActivate(view) {
    state.activeView = view || "class";
    if (view !== "iga" && view !== "cdio") return;
    if (state.data) {
      if (view === "iga") renderIgaPanel(state.data);
      else renderCdioPanel(state.data);
    } else {
      loadData(state.selectedProgram || "ALL", false);
    }
  }

  function onProgramChange(programCode) {
    const nextProg = (programCode !== undefined && programCode !== null && String(programCode).trim() !== "")
      ? String(programCode).trim()
      : "ALL";
    state.selectedProgram = nextProg;
    return loadData(nextProg, true);
  }

  function filterCdioStandardsBySection(sectionId) {
    state.cdioSectionFilter = sectionId || "ALL";
    if (state.data) {
      renderCdioPanel(state.data);
    }
  }

  function filterContributions(kind, query) {
    const q = String(query || "");
    const doc = getDoc();
    if (kind === "iga") {
      state.igaSearchQuery = q;
      if (doc && state.data && state.data.iga_dashboard) {
        const tbody = doc.getElementById("igaContribTableBody");
        if (tbody) {
          const targetPct = num((state.data.iga_dashboard.kpis || {}).target_pct, 50);
          tbody.innerHTML = renderIgaContributionsRows(state.data.iga_dashboard.course_contributions, targetPct, q);
          return;
        }
      }
      if (state.data) renderIgaPanel(state.data);
    } else {
      state.cdioSearchQuery = q;
      if (doc && state.data && state.data.cdio_dashboard) {
        const tbody = doc.getElementById("cdioContribTableBody");
        if (tbody) {
          const targetPct = num((state.data.cdio_dashboard.kpis || {}).target_pct, 50);
          tbody.innerHTML = renderCdioContributionsRows(state.data.cdio_dashboard.course_contributions, targetPct, q);
          return;
        }
      }
      if (state.data) renderCdioPanel(state.data);
    }
  }

  function closeCourseReportModal() {
    const doc = getDoc();
    if (!doc) return;
    const existing = doc.getElementById("igaCdioCourseReportModal");
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }
  }

  async function openCourseReportModal(courseId) {
    const doc = getDoc();
    if (!doc || !doc.body || typeof fetch !== "function") return;
    closeCourseReportModal();

    const backdrop = doc.createElement("div");
    backdrop.id = "igaCdioCourseReportModal";
    backdrop.className = "iga-cdio-modal-backdrop";
    backdrop.innerHTML = [
      '<div class="iga-cdio-modal-dialog">',
      '  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">',
      '    <h3 style="margin:0;color:var(--usep-text, #0f172a);">Course CDIO &amp; IGA Quantification Report</h3>',
      '    <button type="button" class="rbac-reset-btn" onclick="window.IgaCdioDashboards.closeCourseReportModal()">✕ Close</button>',
      "  </div>",
      '  <div class="iga-cdio-loading">Loading course report…</div>',
      "</div>"
    ].join("\n");
    doc.body.appendChild(backdrop);

    try {
      const resp = await fetch("/api/courses/" + encodeURIComponent(courseId) + "/cdio-iga-report", {
        credentials: "same-origin"
      });
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const report = await resp.json();
      const summary = report.summary || {};
      const igaRows = (Array.isArray(report.iga_results) ? report.iga_results : []).map(function (r) {
        const st = normalizeStatus(r.status, num(r.student_count, 0) > 0, r.attainment_rate_pct, r.target_class_pass_pct);
        return `<tr><td><strong>${escHtml(r.code)}</strong></td><td>${escHtml(r.title || r.short_label || "")}</td><td>${fmtPct(r.avg_score, 1)}</td><td>${fmtPct(r.attainment_rate_pct, 1)}</td><td><span class="status-pill ${st.key}">${escHtml(st.label)}</span></td></tr>`;
      }).join("");
      const cdioRows = (Array.isArray(report.cdio_results) ? report.cdio_results : []).map(function (r) {
        const st = normalizeStatus(r.status, num(r.student_count, 0) > 0, r.attainment_rate_pct, r.target_class_pass_pct);
        return `<tr><td><strong>${escHtml(r.code)}</strong></td><td>${escHtml(r.title || "")}</td><td>${fmtPct(r.avg_score, 1)}</td><td>${fmtPct(r.attainment_rate_pct, 1)}</td><td><span class="status-pill ${st.key}">${escHtml(st.label)}</span></td></tr>`;
      }).join("");

      const dialog = backdrop.querySelector(".iga-cdio-modal-dialog");
      if (dialog) {
        dialog.innerHTML = [
          '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:14px;border-bottom:1px solid var(--usep-border-subtle, #e2e8f0);padding-bottom:10px;">',
          "  <div>",
          `    <h3 style="margin:0;color:var(--usep-text, #0f172a);">${escHtml(report.course_code || courseId)} — ${escHtml(report.course_title || "")}</h3>`,
          `    <div style="font-size:0.78rem;color:var(--usep-muted, #64748b);">Section: ${escHtml(report.section || "—")} · Program: ${escHtml(report.program_code || "—")} · Students: ${num(summary.student_count, 0)}</div>`,
          "  </div>",
          '  <button type="button" class="rbac-reset-btn" onclick="window.IgaCdioDashboards.closeCourseReportModal()">✕ Close</button>',
          "</div>",
          '<div class="kpi-grid-4" style="margin-bottom:14px;">',
          `  <div class="iga-cdio-kpi-card kpi-maroon"><div class="iga-cdio-kpi-label">IGA Mean Attainment</div><div class="iga-cdio-kpi-value">${fmtPct(summary.iga_avg_attainment_pct, 1)}</div></div>`,
          `  <div class="iga-cdio-kpi-card kpi-success"><div class="iga-cdio-kpi-label">IGAs Met</div><div class="iga-cdio-kpi-value">${num(summary.iga_met_count, 0)} / ${num(summary.iga_mapped_count, 0)}</div></div>`,
          `  <div class="iga-cdio-kpi-card kpi-navy"><div class="iga-cdio-kpi-label">CDIO Mean Attainment</div><div class="iga-cdio-kpi-value">${fmtPct(summary.cdio_avg_attainment_pct, 1)}</div></div>`,
          `  <div class="iga-cdio-kpi-card kpi-teal"><div class="iga-cdio-kpi-label">CDIO Met</div><div class="iga-cdio-kpi-value">${num(summary.cdio_met_count, 0)} / ${num(summary.cdio_mapped_count, 0)}</div></div>`,
          "</div>",
          '<h4 style="margin:0 0 6px;color:var(--usep-text, #0f172a);">IGA Results</h4>',
          `<div class="iga-cdio-table-wrap" style="margin-bottom:14px;"><table class="iga-cdio-table"><thead><tr><th>Code</th><th>Attribute</th><th>Mean Score</th><th>Attainment</th><th>Status</th></tr></thead><tbody>${igaRows || '<tr><td colspan="5" style="text-align:center;color:var(--usep-muted, #64748b);">No IGA mappings</td></tr>'}</tbody></table></div>`,
          '<h4 style="margin:0 0 6px;color:var(--usep-text, #0f172a);">CDIO Standards Results</h4>',
          `<div class="iga-cdio-table-wrap"><table class="iga-cdio-table"><thead><tr><th>Code</th><th>Standard</th><th>Mean Score</th><th>Attainment</th><th>Status</th></tr></thead><tbody>${cdioRows || '<tr><td colspan="5" style="text-align:center;color:var(--usep-muted, #64748b);">No CDIO mappings</td></tr>'}</tbody></table></div>`
        ].join("\n");
      }
    } catch (err) {
      const dialog = backdrop.querySelector(".iga-cdio-modal-dialog");
      if (dialog) {
        dialog.innerHTML = [
          '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">',
          '  <h3 style="margin:0;color:var(--usep-danger-dark, #991b1b);">Unable to Load Course Report</h3>',
          '  <button type="button" class="rbac-reset-btn" onclick="window.IgaCdioDashboards.closeCourseReportModal()">✕ Close</button>',
          "</div>",
          `<p style="color:var(--usep-muted, #64748b);">${escHtml(err && err.message ? err.message : String(err))}</p>`
        ].join("\n");
      }
    }
  }

  async function inspectCourseReport(courseId) {
    if (!courseId) return;
    const doc = getDoc();
    const hasCourseInWorkspace = Boolean(
      root &&
      Array.isArray(root.allCoursesList) &&
      root.allCoursesList.some(function (c) { return c && c.course_id === courseId; })
    );

    if (hasCourseInWorkspace && typeof root.loadCourse === "function" && typeof root.switchRibbon === "function") {
      try {
        if (root.currentCourseId !== courseId) {
          await root.loadCourse(courseId);
        }
        root.switchRibbon("ribbon-syllabus", "tab-cdio-iga-report");
        const reportPanel = doc && doc.getElementById("tab-cdio-iga-report");
        if (reportPanel && reportPanel.classList && reportPanel.classList.contains("active")) {
          return;
        }
      } catch (_) {}
    }

    return openCourseReportModal(courseId);
  }

  function getState() {
    return Object.assign({}, state);
  }

  return {
    onActivate: onActivate,
    loadData: loadData,
    renderIgaPanel: renderIgaPanel,
    renderCdioPanel: renderCdioPanel,
    onProgramChange: onProgramChange,
    buildSvgRadarChart: buildSvgRadarChart,
    buildThresholdBarChartSvg: buildThresholdBarChartSvg,
    filterCdioStandardsBySection: filterCdioStandardsBySection,
    filterContributions: filterContributions,
    inspectCourseReport: inspectCourseReport,
    openCourseReportModal: openCourseReportModal,
    closeCourseReportModal: closeCourseReportModal,
    resolveRbacMode: resolveRbacMode,
    getState: getState
  };
});
