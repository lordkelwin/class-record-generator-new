/* ==========================================================================
   USeP CoE — Curriculum Flowchart CDIO Syllabus 3.0 Mapping & Coverage Matrix
   Consumes enriched payload from GET /api/curriculum/flowchart?program=<PROG>
   ========================================================================== */
(function (globalScope) {
  "use strict";

  const CANONICAL_CDIO_CATALOG = {
    sections: [
      {
        section_id: "1",
        title: "Disciplinary Knowledge and Reasoning",
        standards: [
          { code: "1.1", title: "Knowledge of Underlying Mathematics and Sciences" },
          { code: "1.2", title: "Core Engineering Fundamental Knowledge" },
          { code: "1.3", title: "Advanced Engineering Fundamental Knowledge, Methods and Tools" }
        ]
      },
      {
        section_id: "2",
        title: "Personal and Professional Skills and Attributes",
        standards: [
          { code: "2.1", title: "Analytical Reasoning and Problem Solving" },
          { code: "2.2", title: "Experimentation, Investigation and Knowledge Discovery" },
          { code: "2.3", title: "System Thinking" },
          { code: "2.4", title: "Attitudes, Thought and Learning" },
          { code: "2.5", title: "Ethics, Equity and Other Responsibilities" }
        ]
      },
      {
        section_id: "3",
        title: "Interpersonal Skills: Teamwork and Communication",
        standards: [
          { code: "3.1", title: "Teamwork" },
          { code: "3.2", title: "Communications" },
          { code: "3.3", title: "Communications in Foreign Languages" }
        ]
      },
      {
        section_id: "4",
        title: "Conceiving, Designing, Implementing, and Operating Systems",
        standards: [
          { code: "4.1", title: "External, Societal and Environmental Context" },
          { code: "4.2", title: "Enterprise and Business Context" },
          { code: "4.3", title: "Conceiving, Systems Engineering and Management" },
          { code: "4.4", title: "Designing" },
          { code: "4.5", title: "Implementing" },
          { code: "4.6", title: "Operating" },
          { code: "4.7", title: "Leading Engineering Endeavors" },
          { code: "4.8", title: "Engineering Entrepreneurship" }
        ]
      }
    ]
  };

  const state = {
    data: null,
    coursesByCode: {},
    selectedSection: "",
    selectedStandard: "",
    overlayEnabled: false,
    matrixExpanded: false
  };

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

  function normCode(code) {
    return String(code || "").replace(/\s+/g, " ").trim().toUpperCase();
  }

  function getCatalog() {
    const cat = state.data && state.data.cdio_catalog;
    if (cat && Array.isArray(cat.sections) && cat.sections.length) {
      return cat;
    }
    return CANONICAL_CDIO_CATALOG;
  }

  function getCourseMappings(course) {
    if (!course) return [];
    return Array.isArray(course.cdio_mappings) ? course.cdio_mappings : [];
  }

  function isFilterActive() {
    return Boolean(state.selectedSection || state.selectedStandard);
  }

  function onDataLoaded(data) {
    state.data = data || null;
    state.coursesByCode = {};
    const courses = (data && Array.isArray(data.courses)) ? data.courses : [];
    courses.forEach(c => {
      if (c && c.code) {
        state.coursesByCode[normCode(c.code)] = c;
      }
    });

    populateSectionDropdown();
    populateStandardDropdown(state.selectedSection);
    renderCoveragePanel();
    refreshOverlayBadges();
    if (isFilterActive()) {
      applyFilter();
    }
  }

  function populateSectionDropdown() {
    if (typeof document === "undefined") return;
    const sel = document.getElementById("curriculumCdioSectionSelect");
    if (!sel) return;
    const cat = getCatalog();
    const prev = state.selectedSection || "";
    let html = '<option value="">All CDIO Sections (1–4)</option>';
    (cat.sections || []).forEach(sec => {
      const sid = String(sec.section_id || "");
      const title = String(sec.title || `Section ${sid}`);
      const shortTitle = title.length > 28 ? title.slice(0, 28) + "…" : title;
      html += `<option value="${esc(sid)}">${esc(sid)}. ${esc(shortTitle)}</option>`;
    });
    sel.innerHTML = html;
    sel.value = prev;
  }

  function populateStandardDropdown(sectionId) {
    if (typeof document === "undefined") return;
    const sel = document.getElementById("curriculumCdioStandardSelect");
    if (!sel) return;
    const cat = getCatalog();
    const prev = state.selectedStandard || "";
    let html = '<option value="">All CDIO Standards</option>';
    let stillValid = false;
    (cat.sections || []).forEach(sec => {
      if (sectionId && String(sec.section_id) !== String(sectionId)) return;
      (sec.standards || []).forEach(st => {
        const code = String(st.code || "");
        if (code === prev) stillValid = true;
        const t = String(st.title || "");
        const label = `${code} — ${t.length > 32 ? t.slice(0, 32) + "…" : t}`;
        html += `<option value="${esc(code)}">${esc(label)}</option>`;
      });
    });
    sel.innerHTML = html;
    if (stillValid) {
      sel.value = prev;
    } else {
      state.selectedStandard = "";
      sel.value = "";
    }
  }

  function onSectionChange(sectionId) {
    state.selectedSection = String(sectionId || "").trim();
    populateStandardDropdown(state.selectedSection);
    if (isFilterActive()) {
      applyFilter();
    } else {
      clearFilter();
    }
    renderCoveragePanel();
  }

  function onStandardChange(stdCode) {
    state.selectedStandard = String(stdCode || "").trim();
    if (state.selectedStandard && !state.selectedSection) {
      const secFromCode = state.selectedStandard.split(".")[0];
      const secSel = typeof document !== "undefined" ? document.getElementById("curriculumCdioSectionSelect") : null;
      if (secSel && secFromCode) {
        state.selectedSection = secFromCode;
        secSel.value = secFromCode;
        populateStandardDropdown(secFromCode);
        const stdSel = document.getElementById("curriculumCdioStandardSelect");
        if (stdSel) stdSel.value = state.selectedStandard;
      }
    }
    if (isFilterActive()) {
      applyFilter();
    } else {
      clearFilter();
    }
    renderCoveragePanel();
  }

  function pickBestItu(mappings) {
    let best = "I";
    for (let i = 0; i < mappings.length; i++) {
      const itu = String(mappings[i].itu || "I").trim().toUpperCase();
      if (itu === "U") return "U";
      if (itu === "T") best = "T";
    }
    return best;
  }

  function applyFilter() {
    if (typeof document === "undefined") return;
    if (!isFilterActive()) {
      clearFilter();
      return;
    }

    if (typeof globalScope.clearCourseSelectionAndPrerequisites === "function") {
      globalScope.clearCourseSelectionAndPrerequisites();
    }
    if (typeof globalScope.clearPgoPiFilter === "function" && (globalScope.flowchartActivePgo || globalScope.flowchartActivePi)) {
      globalScope.clearPgoPiFilter({ fromCdio: true });
    }

    let countI = 0;
    let countT = 0;
    let countU = 0;
    let matchedCount = 0;

    document.querySelectorAll(".flowchart-node").forEach(node => {
      const code = normCode(node.getAttribute("data-code"));
      const course = state.coursesByCode[code] || (globalScope.flowchartCoursesMap && globalScope.flowchartCoursesMap[code]);
      const roleBadge = node.querySelector(".fc-node-role-badge");
      const iedBadge = node.querySelector(".fc-ied-pill");

      node.classList.remove(
        "fc-ied-i", "fc-ied-e", "fc-ied-d",
        "fc-node-dimmed", "fc-node-active",
        "fc-node-prereq", "fc-node-prereq-transitive",
        "fc-node-coreq", "fc-node-postreq"
      );
      if (iedBadge) iedBadge.style.display = "none";
      if (roleBadge) {
        roleBadge.style.display = "none";
        roleBadge.className = "fc-node-role-badge";
      }

      const mappings = getCourseMappings(course);
      const matched = mappings.filter(m => {
        if (state.selectedStandard) {
          return String(m.code || "").trim() === state.selectedStandard;
        }
        if (state.selectedSection) {
          return String(m.section_id || "").trim() === state.selectedSection || String(m.code || "").startsWith(state.selectedSection + ".");
        }
        return true;
      });

      if (!matched.length) {
        node.classList.add("fc-node-dimmed");
        return;
      }

      matchedCount++;
      const bestItu = pickBestItu(matched);
      if (bestItu === "U") countU++;
      else if (bestItu === "T") countT++;
      else countI++;

      if (bestItu === "U") {
        node.classList.add("fc-ied-d");
        if (roleBadge) {
          roleBadge.className = "fc-node-role-badge ied-d";
          roleBadge.textContent = "[U] UTILIZE";
          roleBadge.style.display = "inline-block";
        }
      } else if (bestItu === "T") {
        node.classList.add("fc-ied-e");
        if (roleBadge) {
          roleBadge.className = "fc-node-role-badge ied-e";
          roleBadge.textContent = "[T] TEACH";
          roleBadge.style.display = "inline-block";
        }
      } else {
        node.classList.add("fc-ied-i");
        if (roleBadge) {
          roleBadge.className = "fc-node-role-badge ied-i";
          roleBadge.textContent = "[I] INTRODUCE";
          roleBadge.style.display = "inline-block";
        }
      }
    });

    document.querySelectorAll(".fc-edge-path").forEach(path => {
      path.classList.remove("highlighted-pre", "highlighted-coreq", "highlighted-post");
      const type = path.getAttribute("data-type");
      if (typeof globalScope.applyEdgeModeVisibility === "function") {
        globalScope.applyEdgeModeVisibility(path, type);
      }
      path.classList.add("dimmed");
    });

    const statusBadge = document.getElementById("fcAlignmentStatusChip");
    if (statusBadge) {
      const filterLabel = state.selectedStandard
        ? `CDIO ${state.selectedStandard}`
        : `CDIO Section ${state.selectedSection}`;
      statusBadge.innerHTML = `<strong>${esc(filterLabel)}</strong>: ${matchedCount} courses (<span style="color:var(--usep-info, #0284c7); font-weight:700;">${countI} [I]</span>, <span style="color:var(--usep-teal, #0f766e); font-weight:700;">${countT} [T]</span>, <span style="color:var(--cdio-purple-fg, #6d28d9); font-weight:700;">${countU} [U]</span>)`;
    }
  }

  function reapplyFilter() {
    if (isFilterActive()) {
      applyFilter();
    }
  }

  function resetSelectionOnly() {
    state.selectedSection = "";
    state.selectedStandard = "";
    if (typeof document !== "undefined") {
      const secSel = document.getElementById("curriculumCdioSectionSelect");
      if (secSel) secSel.value = "";
      populateStandardDropdown("");
    }
    renderCoveragePanel();
  }

  function clearFilter(opts) {
    const options = opts || {};
    resetSelectionOnly();

    if (options.resetOverlay && state.overlayEnabled) {
      state.overlayEnabled = false;
      refreshOverlayBadges();
    }

    if (typeof document === "undefined") return;

    if (!options.fromPgo) {
      const statusBadge = document.getElementById("fcAlignmentStatusChip");
      if (statusBadge) {
        statusBadge.textContent = "Showing All Courses";
      }

      document.querySelectorAll(".flowchart-node").forEach(node => {
        node.classList.remove(
          "fc-ied-i", "fc-ied-e", "fc-ied-d",
          "fc-node-dimmed", "fc-node-active",
          "fc-node-prereq", "fc-node-prereq-transitive",
          "fc-node-coreq", "fc-node-postreq"
        );
        const iedBadge = node.querySelector(".fc-ied-pill");
        if (iedBadge) {
          iedBadge.className = "fc-ied-pill";
          iedBadge.style.display = "none";
        }
        const roleBadge = node.querySelector(".fc-node-role-badge");
        if (roleBadge) {
          roleBadge.textContent = "ACTIVE";
          roleBadge.className = "fc-node-role-badge";
          roleBadge.style.display = "none";
        }
      });

      document.querySelectorAll(".fc-edge-path").forEach(path => {
        path.classList.remove("dimmed", "highlighted-pre", "highlighted-coreq", "highlighted-post");
        const type = path.getAttribute("data-type");
        path.setAttribute("marker-end", type === "prerequisite" ? "url(#arrow-prereq)" : "url(#arrow-coreq)");
        if (typeof globalScope.applyEdgeModeVisibility === "function") {
          globalScope.applyEdgeModeVisibility(path, type);
        }
      });
    }
  }

  function toggleOverlay() {
    state.overlayEnabled = !state.overlayEnabled;
    refreshOverlayBadges();
    if (typeof globalScope.renderFlowchartConnectors === "function") {
      setTimeout(() => globalScope.renderFlowchartConnectors(), 40);
    }
  }

  function refreshOverlayBadges() {
    if (typeof document === "undefined") return;
    const btn = document.getElementById("btnCurriculumCdioOverlayToggle");
    if (btn) {
      btn.textContent = state.overlayEnabled ? "🧩 CDIO Badges: On" : "🧩 CDIO Badges: Off";
      btn.classList.toggle("btn-primary", state.overlayEnabled);
      btn.classList.toggle("btn-outline-primary", !state.overlayEnabled);
    }

    document.querySelectorAll(".flowchart-node").forEach(node => {
      const slot = node.querySelector(".fc-cdio-overlay-pills");
      if (!slot) return;
      if (!state.overlayEnabled) {
        slot.style.display = "none";
        slot.innerHTML = "";
        return;
      }

      const code = normCode(node.getAttribute("data-code"));
      const course = state.coursesByCode[code] || (globalScope.flowchartCoursesMap && globalScope.flowchartCoursesMap[code]);
      const mappings = getCourseMappings(course);
      if (!mappings.length) {
        slot.style.display = "none";
        slot.innerHTML = "";
        return;
      }

      const top = mappings.slice(0, 4);
      const extra = mappings.length - top.length;
      const pillsHtml = top.map(m => {
        const itu = String(m.itu || "I").trim().toUpperCase().charAt(0);
        const ied = String(m.ied || "I").trim().toUpperCase().charAt(0);
        const bg = itu === "U" ? "var(--cdio-purple-bg, #ede9fe)" : (itu === "T" ? "var(--usep-teal-bg, #ccfbf1)" : "var(--usep-info-bg, #e0f2fe)");
        const fg = itu === "U" ? "var(--cdio-purple-fg, #5b21b6)" : (itu === "T" ? "var(--usep-teal, #115e59)" : "var(--usep-info-dark, #0369a1)");
        return `<span class="itu-pill itu-${esc(itu)}" title="CDIO ${esc(m.code)}: ${esc(m.title || "")} (${esc(m.itu_label || itu)} / IED ${esc(ied)})" style="display:inline-block; padding:1px 5px; border-radius:4px; font-size:0.64rem; font-weight:800; background:${bg}; color:${fg}; margin:1px 2px 1px 0;">${esc(m.code)} ${esc(itu)}·${esc(ied)}</span>`;
      }).join("") + (extra > 0 ? `<span style="font-size:0.64rem; font-weight:700; color:var(--usep-muted, #64748b);">+${extra}</span>` : "");

      slot.innerHTML = pillsHtml;
      slot.style.display = "flex";
      slot.style.flexWrap = "wrap";
      slot.style.gap = "2px";
      slot.style.marginTop = "4px";
    });
  }

  function toggleMatrixPanel() {
    state.matrixExpanded = !state.matrixExpanded;
    renderCoveragePanel();
  }

  function selectSectionChip(sectionId) {
    const next = (state.selectedSection === String(sectionId) && !state.selectedStandard) ? "" : String(sectionId);
    const sel = typeof document !== "undefined" ? document.getElementById("curriculumCdioSectionSelect") : null;
    if (sel) sel.value = next;
    state.selectedStandard = "";
    onSectionChange(next);
  }

  function renderCoveragePanel() {
    if (typeof document === "undefined") return;
    const panel = document.getElementById("fcCdioCoveragePanel");
    if (!panel) return;

    const matrix = state.data && state.data.cdio_coverage_matrix;
    const cat = getCatalog();
    if (!state.data || (!matrix && !(state.data.courses || []).some(c => (c.cdio_mappings || []).length))) {
      panel.style.display = "none";
      panel.innerHTML = "";
      return;
    }

    panel.style.display = "block";
    const bySection = (matrix && Array.isArray(matrix.by_section)) ? matrix.by_section : [];
    const byTerm = (matrix && Array.isArray(matrix.by_term)) ? matrix.by_term : [];
    const totalMapped = matrix && matrix.total_mapped_courses != null
      ? matrix.total_mapped_courses
      : (state.data.courses || []).filter(c => (c.cdio_mappings || []).length > 0).length;

    const chipsHtml = (cat.sections || []).map(sec => {
      const sid = String(sec.section_id || "");
      const secStats = bySection.find(s => String(s.section_id) === sid) || {};
      const courseCnt = secStats.course_count != null
        ? secStats.course_count
        : (state.data.courses || []).filter(c => (c.cdio_sections || []).map(String).includes(sid)).length;
      const isSelected = state.selectedSection === sid;
      return `
        <button type="button" onclick="window.CurriculumCdioMap.selectSectionChip('${esc(sid)}')"
          style="border:1.5px solid ${isSelected ? "var(--usep-teal, #0f766e)" : "var(--usep-border, #cbd5e1)"}; background:${isSelected ? "var(--usep-teal-bg, #f0fdfa)" : "var(--usep-surface-subtle, #f8fafc)"}; color:var(--usep-text, #0f172a); border-radius:8px; padding:5px 10px; font-size:0.76rem; font-weight:700; cursor:pointer; display:inline-flex; align-items:center; gap:6px;">
          <span style="background:#0f766e; color:#fff; border-radius:4px; padding:1px 5px; font-size:0.68rem;">Sec ${esc(sid)}</span>
          <span>${esc(sec.title)}</span>
          <span style="color:var(--usep-teal, #0f766e); font-weight:800;">(${courseCnt})</span>
        </button>
      `;
    }).join("");

    let matrixTableHtml = "";
    if (state.matrixExpanded && byTerm.length) {
      const rowsHtml = byTerm.map(t => {
        const sc = t.section_counts || {};
        const ic = t.itu_counts || {};
        return `
          <tr>
            <td style="font-weight:700; white-space:nowrap;">${esc(t.label || `${t.year || ""} ${t.semester || ""}`)}</td>
            <td style="text-align:center;">${Number(sc["1"] || 0)}</td>
            <td style="text-align:center;">${Number(sc["2"] || 0)}</td>
            <td style="text-align:center;">${Number(sc["3"] || 0)}</td>
            <td style="text-align:center;">${Number(sc["4"] || 0)}</td>
            <td style="text-align:center;"><span class="itu-pill itu-I" style="background:var(--usep-info-bg, #e0f2fe); color:var(--usep-info-dark, #0369a1); padding:1px 6px; border-radius:4px; font-weight:700; font-size:0.72rem;">I: ${Number(ic.I || 0)}</span></td>
            <td style="text-align:center;"><span class="itu-pill itu-T" style="background:var(--usep-teal-bg, #ccfbf1); color:var(--usep-teal, #115e59); padding:1px 6px; border-radius:4px; font-weight:700; font-size:0.72rem;">T: ${Number(ic.T || 0)}</span></td>
            <td style="text-align:center;"><span class="itu-pill itu-U" style="background:var(--cdio-purple-bg, #ede9fe); color:var(--cdio-purple-fg, #5b21b6); padding:1px 6px; border-radius:4px; font-weight:700; font-size:0.72rem;">U: ${Number(ic.U || 0)}</span></td>
          </tr>
        `;
      }).join("");

      matrixTableHtml = `
        <div style="margin-top:10px; overflow-x:auto; border-top:1px solid var(--usep-border-subtle, #e2e8f0); padding-top:10px;">
          <table style="width:100%; font-size:0.78rem; border-collapse:collapse;">
            <thead>
              <tr style="background:var(--usep-surface-subtle, #f8fafc); color:var(--usep-text-secondary, #334155);">
                <th style="text-align:left; padding:6px 8px;">Year &amp; Semester</th>
                <th style="text-align:center; padding:6px 8px;">Sec 1</th>
                <th style="text-align:center; padding:6px 8px;">Sec 2</th>
                <th style="text-align:center; padding:6px 8px;">Sec 3</th>
                <th style="text-align:center; padding:6px 8px;">Sec 4</th>
                <th style="text-align:center; padding:6px 8px;">Introduce (I)</th>
                <th style="text-align:center; padding:6px 8px;">Teach (T)</th>
                <th style="text-align:center; padding:6px 8px;">Utilize (U)</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      `;
    }

    panel.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
        <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
          <span style="font-size:0.82rem; font-weight:800; color:var(--usep-teal, #0f766e);">🧩 CDIO Syllabus 3.0 Coverage</span>
          <span class="badge" style="background:var(--usep-teal-bg, #f0fdfa); color:var(--usep-teal, #0f766e); border:1px solid var(--usep-teal-border, #99f6e4); font-weight:700; font-size:0.72rem;">${totalMapped} Mapped Courses</span>
          <span style="font-size:0.74rem; color:var(--usep-muted, #64748b);">Click a Section chip to spotlight courses on the flowchart</span>
        </div>
        <div style="display:flex; align-items:center; gap:6px;">
          ${isFilterActive() ? `<button type="button" class="btn btn-outline-secondary btn-xs" onclick="window.CurriculumCdioMap.clearFilter()">✕ Clear CDIO Filter</button>` : ""}
          ${byTerm.length ? `<button type="button" class="btn btn-light btn-xs" onclick="window.CurriculumCdioMap.toggleMatrixPanel()" style="font-weight:700;">${state.matrixExpanded ? "▴ Hide Term Matrix" : "▾ View Term Coverage Matrix"}</button>` : ""}
        </div>
      </div>
      <div style="display:flex; flex-wrap:wrap; gap:6px; margin-top:8px;">
        ${chipsHtml}
      </div>
      ${matrixTableHtml}
    `;
  }

  function renderModalCdioSection(course) {
    if (typeof document === "undefined") return;
    const secEl = document.getElementById("modalCdioSection");
    const container = document.getElementById("modalCdioContainer");
    if (!secEl || !container) return;

    const mappings = getCourseMappings(course);
    if (!mappings.length) {
      secEl.style.display = "none";
      container.innerHTML = "";
      return;
    }

    secEl.style.display = "block";
    const rowsHtml = mappings.map(m => {
      const itu = String(m.itu || "I").trim().toUpperCase().charAt(0);
      const ied = String(m.ied || "I").trim().toUpperCase().charAt(0);
      const ituBg = itu === "U" ? "var(--cdio-purple-bg, #ede9fe)" : (itu === "T" ? "var(--usep-teal-bg, #ccfbf1)" : "var(--usep-info-bg, #e0f2fe)");
      const ituFg = itu === "U" ? "var(--cdio-purple-fg, #5b21b6)" : (itu === "T" ? "var(--usep-teal, #115e59)" : "var(--usep-info-dark, #0369a1)");
      const iedClass = ied === "D" ? "ied-badge-d" : (ied === "E" ? "ied-badge-e" : "ied-badge-i");
      const skillsText = Array.isArray(m.skills) && m.skills.length
        ? m.skills.map(s => `<code>${esc(s)}</code>`).join(", ")
        : "—";
      return `
        <tr>
          <td style="font-weight:800; white-space:nowrap;">${esc(m.code)}</td>
          <td>
            <div style="font-weight:700; color:var(--usep-text, #0f172a);">${esc(m.title || "")}</div>
            <div style="font-size:0.72rem; color:var(--usep-muted, #64748b);">Sec ${esc(m.section_id || "")}: ${esc(m.section_title || "")}</div>
          </td>
          <td style="font-size:0.76rem;">${skillsText}</td>
          <td style="text-align:center;">
            <span class="itu-pill itu-${esc(itu)}" style="background:${ituBg}; color:${ituFg}; padding:2px 7px; border-radius:4px; font-weight:800; font-size:0.72rem;">${esc(itu)} · ${esc(m.itu_label || itu)}</span>
          </td>
          <td style="text-align:center;"><span class="${iedClass}">[${esc(ied)}]</span></td>
        </tr>
      `;
    }).join("");

    container.innerHTML = `
      <table class="course-pi-table">
        <thead>
          <tr>
            <th style="width:10%;">Code</th>
            <th style="width:42%;">CDIO Syllabus 3.0 Standard</th>
            <th style="width:20%;">Skills</th>
            <th style="width:18%; text-align:center;">I / T / U</th>
            <th style="width:10%; text-align:center;">IED</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    `;
  }

  const api = {
    onDataLoaded,
    onSectionChange,
    onStandardChange,
    applyFilter,
    reapplyFilter,
    resetSelectionOnly,
    clearFilter,
    toggleOverlay,
    refreshOverlayBadges,
    toggleMatrixPanel,
    selectSectionChip,
    renderCoveragePanel,
    renderModalCdioSection,
    isFilterActive
  };

  globalScope.CurriculumCdioMap = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
