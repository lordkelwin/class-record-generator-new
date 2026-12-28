/* ==========================================================================
   USeP College of Engineering — Data-Storytelling Semester Report Modal
   Self-contained IIFE with zero external chart dependencies.
   Uses theme-reactive inline SVG charts (Light & Dark Mode) and crisp
   white-paper high-DPI PNG serialization for PDF export & Print preview.

   Consumes:
     GET  /api/student-monitoring/students/<sid>/semester-report?term_key=&include_ai=true
     POST /api/student-monitoring/students/<sid>/semester-report/pdf

   Exposes:
     window.SemesterStoryReport = { open, close, refresh, exportPdf, printReport }
   ========================================================================== */
(function (globalScope) {
  "use strict";

  const OVERLAY_ID = "ssrModalOverlay";
  const TOOLTIP_ID = "ssrChartTooltip";
  const BODY_LOCK_CLASS = "ssr-body-scroll-lock";
  const UNOFFICIAL_BANNER =
    "UNOFFICIAL SEMESTER PERFORMANCE REPORT — INTERNAL ACADEMIC MONITORING ONLY (NOT FOR OFFICIAL REGISTRAR ISSUANCE)";
  const SVG_NS = "http://www.w3.org/2000/svg";

  /* --------------------------------------------------------------------------
     Theme Palettes for Inline SVG Charts (Light / White-Paper & Dark Mode)
     -------------------------------------------------------------------------- */
  const PALETTES = {
    light: {
      bg: "#ffffff",
      surface: "#f8fafc",
      border: "#e2e8f0",
      grid: "#e2e8f0",
      axis: "#94a3b8",
      text: "#0f172a",
      textMuted: "#475569",
      textSubtle: "#64748b",
      track: "#f1f5f9",
      passed: "#059669",
      passedSoft: "#d1fae5",
      failed: "#dc2626",
      failedSoft: "#fee2e2",
      inc: "#d97706",
      incSoft: "#fef3c7",
      drp: "#64748b",
      drpSoft: "#e2e8f0",
      survey: "#4f46e5",
      passingLine: "#dc2626",
      termLine: "#7c1d23",
      termAreaTop: "rgba(124, 29, 35, 0.18)",
      termAreaBottom: "rgba(124, 29, 35, 0.01)",
      cgwaLine: "#2563eb",
      loaBandFill: "#fef3c7",
      loaBandStroke: "#d97706",
      loaBandText: "#92400e",
      selectedRing: "#7c1d23",
      selectedFill: "#ffffff",
      cloMet: "#059669",
      cloDev: "#d97706",
      cloNotMet: "#dc2626",
      targetMarker: "#0f172a",
      pointStroke: "#ffffff",
      earned: "#059669",
      donutCenter: "#0f172a",
      donutSub: "#64748b",
    },
    dark: {
      bg: "#0f172a",
      surface: "#1e293b",
      border: "#334155",
      grid: "#334155",
      axis: "#64748b",
      text: "#f1f5f9",
      textMuted: "#cbd5e1",
      textSubtle: "#94a3b8",
      track: "#1e293b",
      passed: "#34d399",
      passedSoft: "rgba(52, 211, 153, 0.18)",
      failed: "#f87171",
      failedSoft: "rgba(248, 113, 113, 0.18)",
      inc: "#fbbf24",
      incSoft: "rgba(251, 191, 36, 0.18)",
      drp: "#94a3b8",
      drpSoft: "rgba(148, 163, 184, 0.18)",
      survey: "#818cf8",
      passingLine: "#fb7185",
      termLine: "#fb7185",
      termAreaTop: "rgba(251, 113, 133, 0.24)",
      termAreaBottom: "rgba(251, 113, 133, 0.01)",
      cgwaLine: "#60a5fa",
      loaBandFill: "rgba(251, 191, 36, 0.12)",
      loaBandStroke: "#fbbf24",
      loaBandText: "#fde68a",
      selectedRing: "#fde047",
      selectedFill: "#0f172a",
      cloMet: "#34d399",
      cloDev: "#fbbf24",
      cloNotMet: "#f87171",
      targetMarker: "#f8fafc",
      pointStroke: "#0f172a",
      earned: "#34d399",
      donutCenter: "#f8fafc",
      donutSub: "#94a3b8",
    },
  };

  const state = {
    isOpen: false,
    overlayEl: null,
    tooltipEl: null,
    studentId: "",
    termKey: "",
    torHint: null,
    report: null,
    loading: false,
    exportingPdf: false,
    error: "",
    themeObserver: null,
    prevBodyOverflow: null,
    bodyLocked: false,
    globalListenersBound: false,
    chartHitData: {
      courses: [],
      unitSlices: [],
      trajectoryPoints: [],
      cloItems: [],
    },
  };

  /* --------------------------------------------------------------------------
     Utilities
     -------------------------------------------------------------------------- */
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

  function isDarkMode() {
    const doc = getDoc();
    if (!doc || !doc.documentElement || typeof doc.documentElement.getAttribute !== "function") {
      return false;
    }
    return doc.documentElement.getAttribute("data-theme") === "dark";
  }

  function getPalette(mode) {
    if (mode === "light") return PALETTES.light;
    if (mode === "dark") return PALETTES.dark;
    return isDarkMode() ? PALETTES.dark : PALETTES.light;
  }

  function numOrNull(v) {
    if (v === null || v === undefined || v === "") return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function fmtNum(v, digits) {
    const n = numOrNull(v);
    if (n === null) return "N/A";
    return n.toFixed(typeof digits === "number" ? digits : 2);
  }

  function fmtUnits(v) {
    const n = numOrNull(v);
    return n === null ? "0.0" : n.toFixed(1);
  }

  function fmtPct(v) {
    const n = numOrNull(v);
    return n === null ? "N/A" : n.toFixed(1) + "%";
  }

  function fmtGrade(v) {
    if (v === null || v === undefined || v === "") return "—";
    const s = String(v).trim();
    if (!s) return "—";
    const n = Number(s);
    if (/^-?\d+(?:\.\d+)?$/.test(s) && Number.isFinite(n)) return n.toFixed(2);
    return s;
  }

  function sanitizeFilename(s) {
    return String(s || "report").replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "") || "report";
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
    a.download = filename || "Semester_Story_Report.pdf";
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

  function truncateLabel(text, maxLen) {
    const s = String(text || "").trim();
    if (s.length <= maxLen) return s;
    return s.slice(0, Math.max(1, maxLen - 1)).trimEnd() + "…";
  }

  function standingPillClass(standing) {
    const s = String(standing || "").trim().toLowerCase();
    if (s === "regular") return "sm-pill is-regular";
    if (s.includes("irregular")) return "sm-pill is-irregular";
    return "sm-pill is-neutral";
  }

  function delinquencyPillClass(tier) {
    const s = String(tier || "").trim().toLowerCase();
    if (s.includes("dismiss") || s.includes("advisement")) return "sm-pill is-dismissal";
    if (s.includes("probation")) return "sm-pill is-probation";
    if (s.includes("warning")) return "sm-pill is-warning";
    if (s.includes("good")) return "sm-pill is-good";
    return "sm-pill is-neutral";
  }

  function outcomeColor(category, pal) {
    const c = String(category || "").trim().toLowerCase();
    if (c === "passed" || c === "pass" || c === "earned") return pal.passed;
    if (c === "failed" || c === "fail") return pal.failed;
    if (c === "inc" || c === "incomplete") return pal.inc;
    if (c === "drp" || c === "dropped") return pal.drp;
    if (c.includes("survey")) return pal.survey;
    return pal.drp;
  }

  function cloColor(status, pal) {
    const s = String(status || "").trim().toLowerCase();
    if (s === "met") return pal.cloMet;
    if (s === "developing") return pal.cloDev;
    if (s.includes("not")) return pal.cloNotMet;
    return pal.drp;
  }

  function formatGwaDelta(delta, priorLabel) {
    const d = numOrNull(delta);
    if (d === null) {
      return { text: "Baseline active term", cls: "is-neutral" };
    }
    const suffix = priorLabel ? " vs " + priorLabel : " vs prior active term";
    if (Math.abs(d) < 0.005) {
      return { text: "0.00 (No change)" + suffix, cls: "is-neutral" };
    }
    // Engine convention: positive delta = improvement (prior_gwa - curr_gwa > 0 on 1.00-5.00 scale)
    if (d > 0) {
      return { text: "▲ +" + d.toFixed(2) + " improved" + suffix, cls: "is-positive" };
    }
    return { text: "▼ " + d.toFixed(2) + " declined" + suffix, cls: "is-negative" };
  }

  /* --------------------------------------------------------------------------
     Scroll Lock, Escape Key & Theme MutationObserver
     -------------------------------------------------------------------------- */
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

  function unlockBodyScroll() {
    const doc = getDoc();
    if (!doc || !doc.body || !state.bodyLocked) return;
    // Keep body locked if StudentMonitoring modal is still visibly open underneath
    const smOpen = doc.getElementById("smTorModalBackdrop") || doc.getElementById("smNoticeModalBackdrop");
    if (smOpen) {
      if (doc.body.classList && typeof doc.body.classList.remove === "function") {
        doc.body.classList.remove(BODY_LOCK_CLASS);
      }
      state.prevBodyOverflow = null;
      state.bodyLocked = false;
      return;
    }
    doc.body.style.overflow = state.prevBodyOverflow != null ? state.prevBodyOverflow : "";
    if (doc.body.classList && typeof doc.body.classList.remove === "function") {
      doc.body.classList.remove(BODY_LOCK_CLASS);
    }
    state.prevBodyOverflow = null;
    state.bodyLocked = false;
  }

  function handleKeydown(e) {
    if (!state.isOpen || !e) return;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close();
    }
  }

  function handleWindowScrollOrResize() {
    hideTooltip();
  }

  function bindGlobalListeners() {
    if (state.globalListenersBound) return;
    const doc = getDoc();
    if (doc && typeof doc.addEventListener === "function") {
      doc.addEventListener("keydown", handleKeydown, true);
    }
    if (typeof globalScope.addEventListener === "function") {
      globalScope.addEventListener("resize", handleWindowScrollOrResize);
    }
    state.globalListenersBound = true;
  }

  function unbindGlobalListeners() {
    if (!state.globalListenersBound) return;
    const doc = getDoc();
    if (doc && typeof doc.removeEventListener === "function") {
      doc.removeEventListener("keydown", handleKeydown, true);
    }
    if (typeof globalScope.removeEventListener === "function") {
      globalScope.removeEventListener("resize", handleWindowScrollOrResize);
    }
    state.globalListenersBound = false;
  }

  function startThemeObserver() {
    stopThemeObserver();
    const doc = getDoc();
    if (!doc || !doc.documentElement || typeof MutationObserver !== "function") return;
    try {
      const observer = new MutationObserver((mutations) => {
        for (let i = 0; i < mutations.length; i += 1) {
          if (mutations[i].attributeName === "data-theme") {
            rerenderChartsOnly();
            break;
          }
        }
      });
      observer.observe(doc.documentElement, {
        attributes: true,
        attributeFilter: ["data-theme"],
      });
      state.themeObserver = observer;
    } catch (_) {}
  }

  function stopThemeObserver() {
    if (state.themeObserver && typeof state.themeObserver.disconnect === "function") {
      try {
        state.themeObserver.disconnect();
      } catch (_) {}
    }
    state.themeObserver = null;
  }

  /* --------------------------------------------------------------------------
     Interactive Floating Tooltip (mounted at document.body)
     -------------------------------------------------------------------------- */
  function ensureTooltipEl() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
    if (state.tooltipEl && state.tooltipEl.parentNode) return state.tooltipEl;
    const existing = doc.getElementById(TOOLTIP_ID);
    if (existing && existing.parentNode) {
      state.tooltipEl = existing;
      return existing;
    }
    const el = doc.createElement("div");
    el.id = TOOLTIP_ID;
    el.className = "ssr-chart-tooltip";
    el.setAttribute("role", "tooltip");
    el.style.position = "fixed";
    el.style.zIndex = "10098";
    el.style.pointerEvents = "none";
    el.style.display = "none";
    doc.body.appendChild(el);
    state.tooltipEl = el;
    return el;
  }

  function showTooltip(html, clientX, clientY) {
    const el = ensureTooltipEl();
    const doc = getDoc();
    if (!el || !doc) return;
    el.innerHTML = html;
    el.style.display = "block";
    const vw = (typeof globalScope.innerWidth === "number" && globalScope.innerWidth > 0)
      ? globalScope.innerWidth
      : ((doc.documentElement && doc.documentElement.clientWidth) || 1280);
    const vh = (typeof globalScope.innerHeight === "number" && globalScope.innerHeight > 0)
      ? globalScope.innerHeight
      : ((doc.documentElement && doc.documentElement.clientHeight) || 720);
    const rect = typeof el.getBoundingClientRect === "function"
      ? el.getBoundingClientRect()
      : { width: 220, height: 90 };
    const pad = 12;
    let left = (Number(clientX) || 0) + 14;
    let top = (Number(clientY) || 0) + 14;
    if (left + rect.width + pad > vw) {
      left = Math.max(pad, (Number(clientX) || 0) - rect.width - 14);
    }
    if (top + rect.height + pad > vh) {
      top = Math.max(pad, (Number(clientY) || 0) - rect.height - 14);
    }
    el.style.left = Math.round(left) + "px";
    el.style.top = Math.round(top) + "px";
  }

  function hideTooltip() {
    if (state.tooltipEl && state.tooltipEl.style) {
      state.tooltipEl.style.display = "none";
    }
  }

  function removeTooltip() {
    if (state.tooltipEl && state.tooltipEl.parentNode) {
      state.tooltipEl.parentNode.removeChild(state.tooltipEl);
    }
    state.tooltipEl = null;
  }

  /* --------------------------------------------------------------------------
     Pure Inline SVG Chart Builders (Theme-Reactive + White-Paper Exportable)
     -------------------------------------------------------------------------- */
  function buildCourseBarSvg(report, pal, interactive) {
    const cp = (report && report.course_performance) || {};
    const courses = Array.isArray(cp.courses) ? cp.courses : [];
    const passingCutoff = numOrNull(cp.passing_cutoff) || 75.0;

    if (interactive) {
      state.chartHitData.courses = courses;
    }

    if (!courses.length) {
      return {
        svg: `<svg xmlns="${SVG_NS}" viewBox="0 0 640 160" width="640" height="160" role="img" aria-label="No course performance data">
          <rect x="0" y="0" width="640" height="160" rx="8" fill="${pal.bg}" />
          <text x="320" y="84" text-anchor="middle" fill="${pal.textSubtle}" font-family="system-ui, -apple-system, sans-serif" font-size="13">No enrolled courses recorded for this term.</text>
        </svg>`,
        width: 640,
        height: 160,
      };
    }

    const width = 680;
    const padL = 132;
    const padR = 112;
    const padT = 38;
    const padB = 38;
    const rowH = 38;
    const barH = 22;
    const plotW = width - padL - padR;
    const plotH = courses.length * rowH;
    const height = Math.max(190, padT + plotH + padB);

    const xOf = (val) => padL + (Math.max(0, Math.min(100, val)) / 100) * plotW;

    const gridTicks = [0, 25, 50, 75, 100];
    const gridSvg = gridTicks
      .map((tick) => {
        const x = xOf(tick);
        const isPass = tick === 75;
        return `<line x1="${x.toFixed(1)}" y1="${padT - 4}" x2="${x.toFixed(1)}" y2="${(padT + plotH).toFixed(1)}" stroke="${isPass ? pal.passingLine : pal.grid}" stroke-width="${isPass ? 1.6 : 1}" stroke-dasharray="${isPass ? "5 3" : "none"}" opacity="${isPass ? 0.9 : 0.75}" />
          <text x="${x.toFixed(1)}" y="${(padT + plotH + 18).toFixed(1)}" text-anchor="middle" fill="${isPass ? pal.passingLine : pal.textSubtle}" font-family="system-ui, -apple-system, sans-serif" font-size="11" font-weight="${isPass ? "700" : "500"}">${tick}%</text>`;
      })
      .join("");

    const passX = xOf(passingCutoff);
    const passLabel = `<text x="${passX.toFixed(1)}" y="${padT - 12}" text-anchor="middle" fill="${pal.passingLine}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="700">Pass ${passingCutoff.toFixed(0)}%</text>`;

    const barsSvg = courses
      .map((c, idx) => {
        const yCenter = padT + idx * rowH + rowH / 2;
        const barY = yCenter - barH / 2;
        const afg = numOrNull(c.afg_rounded != null ? c.afg_rounded : c.afg);
        const color = outcomeColor(c.outcome_category || c.remarks, pal);
        const code = truncateLabel(c.course_code || "COURSE", 14);
        const sub = c.is_manual ? "Manual" : (c.is_finalized === false ? "Provisional" : `${fmtUnits(c.units)}u`);
        const transmuted = fmtGrade(c.transmuted_grade);
        const hitAttrs = interactive
          ? ` class="ssr-svg-hit" data-ssr-tip="course" data-ssr-idx="${idx}" style="cursor:pointer;"`
          : "";

        let barVisual = "";
        let valueLabel = "";
        if (afg !== null) {
          const bw = Math.max(4, xOf(afg) - padL);
          barVisual = `<rect x="${padL}" y="${barY.toFixed(1)}" width="${plotW}" height="${barH}" rx="4" fill="${pal.track}" />
            <rect x="${padL}" y="${barY.toFixed(1)}" width="${bw.toFixed(1)}" height="${barH}" rx="4" fill="${color}" />`;
          valueLabel = `<text x="${(padL + plotW + 8).toFixed(1)}" y="${(yCenter + 4).toFixed(1)}" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="11.5" font-weight="700">${Math.round(afg)}%</text>
            <text x="${(padL + plotW + 46).toFixed(1)}" y="${(yCenter + 4).toFixed(1)}" fill="${pal.textMuted}" font-family="system-ui, -apple-system, sans-serif" font-size="11">(${esc(transmuted)})</text>`;
        } else {
          const remarkTxt = truncateLabel(c.outcome_category || c.remarks || transmuted || "N/A", 12);
          barVisual = `<rect x="${padL}" y="${barY.toFixed(1)}" width="${plotW}" height="${barH}" rx="4" fill="${pal.track}" stroke="${color}" stroke-width="1" stroke-dasharray="4 3" />
            <text x="${(padL + plotW / 2).toFixed(1)}" y="${(yCenter + 4).toFixed(1)}" text-anchor="middle" fill="${color}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="600">${esc(remarkTxt)}</text>`;
          valueLabel = `<text x="${(padL + plotW + 8).toFixed(1)}" y="${(yCenter + 4).toFixed(1)}" fill="${pal.textMuted}" font-family="system-ui, -apple-system, sans-serif" font-size="11">${esc(transmuted)}</text>`;
        }

        return `<g${hitAttrs}>
          <rect x="4" y="${(yCenter - rowH / 2).toFixed(1)}" width="${width - 8}" height="${rowH}" fill="transparent" />
          <text x="${padL - 10}" y="${(yCenter - 1).toFixed(1)}" text-anchor="end" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="11.5" font-weight="700">${esc(code)}</text>
          <text x="${padL - 10}" y="${(yCenter + 12).toFixed(1)}" text-anchor="end" fill="${pal.textSubtle}" font-family="system-ui, -apple-system, sans-serif" font-size="9.5">${esc(sub)}</text>
          ${barVisual}
          ${valueLabel}
        </g>`;
      })
      .join("");

    // Re-draw passing line faintly on top of tracks for crystal visibility
    const passLineTop = `<line x1="${passX.toFixed(1)}" y1="${padT - 2}" x2="${passX.toFixed(1)}" y2="${(padT + plotH).toFixed(1)}" stroke="${pal.passingLine}" stroke-width="1.4" stroke-dasharray="5 3" opacity="0.85" pointer-events="none" />`;

    const svg = `<svg xmlns="${SVG_NS}" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img" aria-label="Course-level AFG performance bar chart">
      <rect x="0" y="0" width="${width}" height="${height}" rx="8" fill="${pal.bg}" />
      <text x="14" y="20" fill="${pal.textMuted}" font-family="system-ui, -apple-system, sans-serif" font-size="11" font-weight="600">Course Code</text>
      <text x="${padL + plotW + 8}" y="20" fill="${pal.textMuted}" font-family="system-ui, -apple-system, sans-serif" font-size="11" font-weight="600">AFG (Grade)</text>
      ${gridSvg}
      ${passLabel}
      ${barsSvg}
      ${passLineTop}
    </svg>`;

    return { svg, width, height };
  }

  function polarToCartesian(cx, cy, r, angleDeg) {
    const rad = ((angleDeg - 90) * Math.PI) / 180.0;
    return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) };
  }

  function describeDonutArc(cx, cy, rOuter, rInner, startAngle, endAngle) {
    const span = endAngle - startAngle;
    if (span >= 359.99) {
      // Full ring drawn as two semicircles
      const mid = startAngle + 180;
      const o1 = polarToCartesian(cx, cy, rOuter, startAngle);
      const o2 = polarToCartesian(cx, cy, rOuter, mid);
      const i1 = polarToCartesian(cx, cy, rInner, startAngle);
      const i2 = polarToCartesian(cx, cy, rInner, mid);
      return [
        `M ${o1.x.toFixed(2)} ${o1.y.toFixed(2)}`,
        `A ${rOuter} ${rOuter} 0 1 1 ${o2.x.toFixed(2)} ${o2.y.toFixed(2)}`,
        `A ${rOuter} ${rOuter} 0 1 1 ${o1.x.toFixed(2)} ${o1.y.toFixed(2)}`,
        `M ${i1.x.toFixed(2)} ${i1.y.toFixed(2)}`,
        `A ${rInner} ${rInner} 0 1 0 ${i2.x.toFixed(2)} ${i2.y.toFixed(2)}`,
        `A ${rInner} ${rInner} 0 1 0 ${i1.x.toFixed(2)} ${i1.y.toFixed(2)}`,
        "Z",
      ].join(" ");
    }
    const largeArc = span > 180 ? 1 : 0;
    const oStart = polarToCartesian(cx, cy, rOuter, startAngle);
    const oEnd = polarToCartesian(cx, cy, rOuter, endAngle);
    const iEnd = polarToCartesian(cx, cy, rInner, endAngle);
    const iStart = polarToCartesian(cx, cy, rInner, startAngle);
    return [
      `M ${oStart.x.toFixed(2)} ${oStart.y.toFixed(2)}`,
      `A ${rOuter} ${rOuter} 0 ${largeArc} 1 ${oEnd.x.toFixed(2)} ${oEnd.y.toFixed(2)}`,
      `L ${iEnd.x.toFixed(2)} ${iEnd.y.toFixed(2)}`,
      `A ${rInner} ${rInner} 0 ${largeArc} 0 ${iStart.x.toFixed(2)} ${iStart.y.toFixed(2)}`,
      "Z",
    ].join(" ");
  }

  function buildUnitSplitDonutSvg(report, pal, interactive) {
    const cp = (report && report.course_performance) || {};
    const split = cp.unit_split || {};
    const earned = Math.max(0, numOrNull(split.earned) || 0);
    const failed = Math.max(0, numOrNull(split.failed) || 0);
    const dropped = Math.max(0, numOrNull(split.dropped) || 0);
    const inc = Math.max(0, numOrNull(split.inc) || 0);
    const computedTotal = earned + failed + dropped + inc;
    const total = Math.max(computedTotal, numOrNull(split.total) || 0);

    const allSlices = [
      { key: "earned", label: "Earned", value: earned, color: pal.earned },
      { key: "failed", label: "Failed", value: failed, color: pal.failed },
      { key: "dropped", label: "Dropped", value: dropped, color: pal.drp },
      { key: "inc", label: "INC", value: inc, color: pal.inc },
    ];
    const activeSlices = allSlices.filter((s) => s.value > 0);

    if (interactive) {
      state.chartHitData.unitSlices = allSlices.map((s) => ({
        label: s.label,
        value: s.value,
        total,
        pct: total > 0 ? (s.value / total) * 100 : 0,
      }));
    }

    const width = 360;
    const height = 250;
    const cx = 108;
    const cy = 126;
    const rOuter = 82;
    const rInner = 52;

    let arcsSvg = "";
    if (computedTotal <= 0) {
      arcsSvg = `<circle cx="${cx}" cy="${cy}" r="${(rOuter + rInner) / 2}" fill="none" stroke="${pal.track}" stroke-width="${rOuter - rInner}" />`;
    } else {
      let curAngle = 0;
      arcsSvg = activeSlices
        .map((s) => {
          const sliceIdx = allSlices.findIndex((x) => x.key === s.key);
          const span = (s.value / computedTotal) * 360;
          const gap = activeSlices.length > 1 ? 1.2 : 0;
          const start = curAngle + gap / 2;
          const end = curAngle + span - gap / 2;
          curAngle += span;
          if (end <= start) return "";
          const d = describeDonutArc(cx, cy, rOuter, rInner, start, end);
          const hitAttrs = interactive
            ? ` class="ssr-svg-hit" data-ssr-tip="unit" data-ssr-idx="${sliceIdx}" style="cursor:pointer;"`
            : "";
          return `<path d="${d}" fill="${s.color}"${hitAttrs} />`;
        })
        .join("");
    }

    const legendSvg = allSlices
      .map((s, idx) => {
        const ly = 72 + idx * 34;
        const pct = total > 0 ? (s.value / total) * 100 : 0;
        const hitAttrs = interactive
          ? ` class="ssr-svg-hit" data-ssr-tip="unit" data-ssr-idx="${idx}" style="cursor:pointer;"`
          : "";
        return `<g${hitAttrs}>
          <rect x="208" y="${ly - 13}" width="142" height="28" rx="4" fill="transparent" />
          <rect x="212" y="${ly - 6}" width="12" height="12" rx="3" fill="${s.color}" opacity="${s.value > 0 ? 1 : 0.35}" />
          <text x="231" y="${ly + 4}" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="12" font-weight="600">${esc(s.label)}</text>
          <text x="344" y="${ly + 4}" text-anchor="end" fill="${pal.textMuted}" font-family="system-ui, -apple-system, sans-serif" font-size="11.5" font-weight="600">${s.value.toFixed(1)}u (${pct.toFixed(0)}%)</text>
        </g>`;
      })
      .join("");

    const svg = `<svg xmlns="${SVG_NS}" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img" aria-label="Unit breakdown donut chart">
      <rect x="0" y="0" width="${width}" height="${height}" rx="8" fill="${pal.bg}" />
      ${arcsSvg}
      <text x="${cx}" y="${cy - 2}" text-anchor="middle" fill="${pal.donutCenter}" font-family="system-ui, -apple-system, sans-serif" font-size="22" font-weight="800">${total.toFixed(1)}</text>
      <text x="${cx}" y="${cy + 16}" text-anchor="middle" fill="${pal.donutSub}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="600">TOTAL UNITS</text>
      ${legendSvg}
    </svg>`;

    return { svg, width, height };
  }

  function buildTrajectorySvg(report, pal, interactive) {
    const traj = (report && report.trajectory) || {};
    const points = Array.isArray(traj.points) ? traj.points : [];

    if (interactive) {
      state.chartHitData.trajectoryPoints = points;
    }

    if (!points.length) {
      return {
        svg: `<svg xmlns="${SVG_NS}" viewBox="0 0 860 180" width="860" height="180" role="img" aria-label="No trajectory data">
          <rect x="0" y="0" width="860" height="180" rx="8" fill="${pal.bg}" />
          <text x="430" y="94" text-anchor="middle" fill="${pal.textSubtle}" font-family="system-ui, -apple-system, sans-serif" font-size="13">No historical term trajectory data available yet.</text>
        </svg>`,
        width: 860,
        height: 180,
      };
    }

    const width = 920;
    const height = 290;
    const padL = 78;
    const padR = 36;
    const padT = 44;
    const padB = 64;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;

    // Inverted Y-axis: 1.00 (BEST) at TOP, 5.00 at BOTTOM
    const yMin = 1.0;
    const yMax = 5.0;
    const yOf = (gwa) => {
      const clamped = Math.max(yMin, Math.min(yMax, gwa));
      return padT + ((clamped - yMin) / (yMax - yMin)) * plotH;
    };
    const xOf = (idx) => {
      if (points.length === 1) return padL + plotW / 2;
      return padL + (idx / (points.length - 1)) * plotW;
    };
    const slotW = points.length === 1 ? Math.min(84, plotW * 0.4) : Math.max(26, Math.min(72, (plotW / Math.max(1, points.length - 1)) * 0.72));

    // Horizontal grid lines & inverted Y-axis labels
    const yTicks = [1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0];
    const gridSvg = yTicks
      .map((val) => {
        const y = yOf(val);
        const isPass = val === 3.0;
        const lbl = val === 1.0 ? "1.00 (Best)" : val === 5.0 ? "5.00 (Fail)" : val.toFixed(2);
        return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${(padL + plotW).toFixed(1)}" y2="${y.toFixed(1)}" stroke="${isPass ? pal.passingLine : pal.grid}" stroke-width="${isPass ? 1.2 : 1}" stroke-dasharray="${isPass ? "5 4" : "none"}" opacity="${isPass ? 0.7 : 0.75}" />
          <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="${isPass ? pal.passingLine : pal.textSubtle}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="${isPass || val === 1.0 || val === 5.0 ? "700" : "500"}">${lbl}</text>`;
      })
      .join("");

    // LOA gap bands (never plot zero!)
    const loaBandsSvg = points
      .map((pt, idx) => {
        if (!pt || !pt.is_loa_term) return "";
        const cx = xOf(idx);
        const bx = Math.max(padL, cx - slotW / 2);
        const bw = Math.min(padL + plotW - bx, slotW);
        const bandLbl = String(pt.loa_status || "").toLowerCase().includes("pending") ? "PENDING LOA" : "LOA";
        return `<g>
          <rect x="${bx.toFixed(1)}" y="${padT}" width="${bw.toFixed(1)}" height="${plotH}" fill="${pal.loaBandFill}" opacity="0.58" />
          <line x1="${bx.toFixed(1)}" y1="${padT}" x2="${bx.toFixed(1)}" y2="${(padT + plotH).toFixed(1)}" stroke="${pal.loaBandStroke}" stroke-width="1" stroke-dasharray="3 3" opacity="0.65" />
          <line x1="${(bx + bw).toFixed(1)}" y1="${padT}" x2="${(bx + bw).toFixed(1)}" y2="${(padT + plotH).toFixed(1)}" stroke="${pal.loaBandStroke}" stroke-width="1" stroke-dasharray="3 3" opacity="0.65" />
          <text x="${cx.toFixed(1)}" y="${(padT + plotH / 2 + 4).toFixed(1)}" text-anchor="middle" fill="${pal.loaBandText}" font-family="system-ui, -apple-system, sans-serif" font-size="10" font-weight="800" transform="rotate(-90 ${cx.toFixed(1)} ${(padT + plotH / 2).toFixed(1)})">${esc(bandLbl)}</text>
        </g>`;
      })
      .join("");

    // Build contiguous segments for Term GWA (skip LOA or null so we NEVER plot 0 or bridge artificially across gaps)
    const termSegments = [];
    let currentSeg = [];
    points.forEach((pt, idx) => {
      const g = !pt.is_loa_term ? numOrNull(pt.term_gwa) : null;
      if (g !== null && g >= 0.5 && g <= 5.5) {
        currentSeg.push({ x: xOf(idx), y: yOf(g), g, idx });
      } else {
        if (currentSeg.length) termSegments.push(currentSeg);
        currentSeg = [];
      }
    });
    if (currentSeg.length) termSegments.push(currentSeg);

    const areaPathsSvg = termSegments
      .filter((seg) => seg.length >= 2)
      .map((seg) => {
        const linePts = seg.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" L ");
        const first = seg[0];
        const last = seg[seg.length - 1];
        const baseY = padT + plotH;
        return `<path d="M ${first.x.toFixed(1)},${baseY.toFixed(1)} L ${linePts} L ${last.x.toFixed(1)},${baseY.toFixed(1)} Z" fill="url(#ssrTermGrad)" />`;
      })
      .join("");

    const termLinesSvg = termSegments
      .filter((seg) => seg.length >= 2)
      .map((seg) => {
        const d = seg.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
        return `<path d="${d}" fill="none" stroke="${pal.termLine}" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round" />`;
      })
      .join("");

    // Running CGWA line (breaks cleanly only on null)
    const cgwaSegments = [];
    let curCgwa = [];
    points.forEach((pt, idx) => {
      const c = !pt.is_loa_term ? numOrNull(pt.cgwa) : null;
      if (c !== null && c >= 0.5 && c <= 5.5) {
        curCgwa.push({ x: xOf(idx), y: yOf(c), c, idx });
      } else {
        if (curCgwa.length) cgwaSegments.push(curCgwa);
        curCgwa = [];
      }
    });
    if (curCgwa.length) cgwaSegments.push(curCgwa);

    const cgwaLinesSvg = cgwaSegments
      .filter((seg) => seg.length >= 2)
      .map((seg) => {
        const d = seg.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
        return `<path d="${d}" fill="none" stroke="${pal.cgwaLine}" stroke-width="2" stroke-dasharray="6 4" stroke-linejoin="round" stroke-linecap="round" />`;
      })
      .join("");

    // X-axis labels + point markers + selected semester ring
    const labelsAndPointsSvg = points
      .map((pt, idx) => {
        const cx = xOf(idx);
        const shortLbl = truncateLabel(pt.short_label || pt.term_label || `T${idx + 1}`, 15);
        const isSel = Boolean(pt.is_selected);
        const g = !pt.is_loa_term ? numOrNull(pt.term_gwa) : null;
        const c = !pt.is_loa_term ? numOrNull(pt.cgwa) : null;
        const hitAttrs = interactive
          ? ` class="ssr-svg-hit" data-ssr-tip="traj" data-ssr-idx="${idx}" style="cursor:pointer;"`
          : "";

        let markerSvg = "";
        if (pt.is_loa_term) {
          markerSvg = `<circle cx="${cx.toFixed(1)}" cy="${(padT + plotH - 8).toFixed(1)}" r="${isSel ? 7 : 4.5}" fill="${pal.loaBandStroke}" stroke="${pal.pointStroke}" stroke-width="1.5" />`;
          if (isSel) {
            markerSvg += `<circle cx="${cx.toFixed(1)}" cy="${(padT + plotH - 8).toFixed(1)}" r="11" fill="none" stroke="${pal.selectedRing}" stroke-width="2" />`;
          }
        } else {
          if (c !== null) {
            const cy = yOf(c);
            markerSvg += `<rect x="${(cx - 3.5).toFixed(1)}" y="${(cy - 3.5).toFixed(1)}" width="7" height="7" rx="1.5" fill="${pal.cgwaLine}" stroke="${pal.pointStroke}" stroke-width="1.2" />`;
          }
          if (g !== null) {
            const gy = yOf(g);
            if (isSel) {
              markerSvg += `<circle cx="${cx.toFixed(1)}" cy="${gy.toFixed(1)}" r="11" fill="none" stroke="${pal.selectedRing}" stroke-width="2.4" opacity="0.92" />`;
              markerSvg += `<circle cx="${cx.toFixed(1)}" cy="${gy.toFixed(1)}" r="6" fill="${pal.termLine}" stroke="${pal.selectedFill}" stroke-width="2" />`;
              markerSvg += `<text x="${cx.toFixed(1)}" y="${Math.max(padT + 12, gy - 16).toFixed(1)}" text-anchor="middle" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="11" font-weight="800">${g.toFixed(2)}</text>`;
            } else {
              markerSvg += `<circle cx="${cx.toFixed(1)}" cy="${gy.toFixed(1)}" r="4.5" fill="${pal.termLine}" stroke="${pal.pointStroke}" stroke-width="1.5" />`;
              markerSvg += `<text x="${cx.toFixed(1)}" y="${Math.max(padT + 10, gy - 10).toFixed(1)}" text-anchor="middle" fill="${pal.textMuted}" font-family="system-ui, -apple-system, sans-serif" font-size="9.5" font-weight="600">${g.toFixed(2)}</text>`;
            }
          }
        }

        const labelY = padT + plotH + 18;
        const rot = points.length > 6 ? ` transform="rotate(-18 ${cx.toFixed(1)} ${labelY.toFixed(1)})"` : "";
        const anchor = points.length > 6 ? "end" : "middle";

        return `<g${hitAttrs}>
          <rect x="${(cx - slotW / 2).toFixed(1)}" y="${padT}" width="${slotW.toFixed(1)}" height="${plotH + 34}" fill="transparent" />
          ${markerSvg}
          <text x="${cx.toFixed(1)}" y="${labelY.toFixed(1)}" text-anchor="${anchor}" fill="${isSel ? pal.text : pal.textSubtle}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="${isSel ? "800" : "500"}"${rot}>${esc(shortLbl)}</text>
        </g>`;
      })
      .join("");

    // Legend + inverted axis cue in top header band
    const legendSvg = `
      <text x="${padL}" y="20" fill="${pal.textMuted}" font-family="system-ui, -apple-system, sans-serif" font-size="11" font-weight="600">↑ Better GWA (1.00 Top • 5.00 Bottom)</text>
      <line x1="${width - 335}" y1="16" x2="${width - 313}" y2="16" stroke="${pal.termLine}" stroke-width="2.6" />
      <circle cx="${width - 324}" cy="16" r="3.5" fill="${pal.termLine}" />
      <text x="${width - 307}" y="20" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="11" font-weight="600">Term GWA</text>
      <line x1="${width - 235}" y1="16" x2="${width - 213}" y2="16" stroke="${pal.cgwaLine}" stroke-width="2" stroke-dasharray="5 3" />
      <text x="${width - 207}" y="20" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="11" font-weight="600">Running CGWA</text>
      <rect x="${width - 115}" y="10" width="12" height="12" rx="2" fill="${pal.loaBandFill}" stroke="${pal.loaBandStroke}" stroke-width="1" />
      <text x="${width - 98}" y="20" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="11" font-weight="600">LOA Gap</text>`;

    const svg = `<svg xmlns="${SVG_NS}" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img" aria-label="Longitudinal GWA trajectory chart with inverted Y-axis">
      <defs>
        <linearGradient id="ssrTermGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${pal.termAreaTop}" />
          <stop offset="100%" stop-color="${pal.termAreaBottom}" />
        </linearGradient>
      </defs>
      <rect x="0" y="0" width="${width}" height="${height}" rx="8" fill="${pal.bg}" />
      ${legendSvg}
      ${gridSvg}
      ${loaBandsSvg}
      ${areaPathsSvg}
      ${cgwaLinesSvg}
      ${termLinesSvg}
      ${labelsAndPointsSvg}
    </svg>`;

    return { svg, width, height };
  }

  function buildCloMasterySvg(report, pal, interactive) {
    const om = (report && report.outcome_mastery) || {};
    const items = Array.isArray(om.clo_items) ? om.clo_items : [];

    if (interactive) {
      state.chartHitData.cloItems = items;
    }

    if (!items.length) {
      return {
        svg: `<svg xmlns="${SVG_NS}" viewBox="0 0 820 120" width="820" height="120" role="img" aria-label="No CLO attainment data">
          <rect x="0" y="0" width="820" height="120" rx="8" fill="${pal.bg}" />
          <text x="410" y="64" text-anchor="middle" fill="${pal.textSubtle}" font-family="system-ui, -apple-system, sans-serif" font-size="12.5">No CLO attainment records available for this term.</text>
        </svg>`,
        width: 820,
        height: 120,
      };
    }

    const width = 920;
    const padL = 170;
    const padR = 135;
    const padT = 38;
    const padB = 34;
    const rowH = 38;
    const barH = 18;
    const plotW = width - padL - padR;
    const plotH = items.length * rowH;
    const height = Math.max(180, padT + plotH + padB);
    const xOf = (val) => padL + (Math.max(0, Math.min(100, val)) / 100) * plotW;

    const gridTicks = [0, 25, 50, 75, 100];
    const gridSvg = gridTicks
      .map((tick) => {
        const x = xOf(tick);
        return `<line x1="${x.toFixed(1)}" y1="${padT - 4}" x2="${x.toFixed(1)}" y2="${(padT + plotH).toFixed(1)}" stroke="${pal.grid}" stroke-width="1" opacity="0.75" />
          <text x="${x.toFixed(1)}" y="${(padT + plotH + 18).toFixed(1)}" text-anchor="middle" fill="${pal.textSubtle}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5">${tick}%</text>`;
      })
      .join("");

    const rowsSvg = items
      .map((item, idx) => {
        const yCenter = padT + idx * rowH + rowH / 2;
        const barY = yCenter - barH / 2;
        const att = numOrNull(item.attainment_pct);
        const tgt = numOrNull(item.target_pct);
        const color = cloColor(item.status, pal);
        const label = `${item.course_code || "—"} · ${item.co_id || "CLO"}`;
        const hitAttrs = interactive
          ? ` class="ssr-svg-hit" data-ssr-tip="clo" data-ssr-idx="${idx}" style="cursor:pointer;"`
          : "";

        const bw = att !== null ? Math.max(3, xOf(att) - padL) : 0;
        const targetMark =
          tgt !== null
            ? `<line x1="${xOf(tgt).toFixed(1)}" y1="${(barY - 4).toFixed(1)}" x2="${xOf(tgt).toFixed(1)}" y2="${(barY + barH + 4).toFixed(1)}" stroke="${pal.targetMarker}" stroke-width="2.4" />`
            : "";

        const statusTxt = item.status || (att === null ? "No Data" : "—");
        const valTxt = att !== null ? `${att.toFixed(1)}%` : "—";

        return `<g${hitAttrs}>
          <rect x="4" y="${(yCenter - rowH / 2).toFixed(1)}" width="${width - 8}" height="${rowH}" fill="transparent" />
          <text x="${padL - 10}" y="${(yCenter + 4).toFixed(1)}" text-anchor="end" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="11.5" font-weight="700">${esc(truncateLabel(label, 22))}</text>
          <rect x="${padL}" y="${barY.toFixed(1)}" width="${plotW}" height="${barH}" rx="4" fill="${pal.track}" />
          ${att !== null ? `<rect x="${padL}" y="${barY.toFixed(1)}" width="${bw.toFixed(1)}" height="${barH}" rx="4" fill="${color}" />` : ""}
          ${targetMark}
          <text x="${(padL + plotW + 10).toFixed(1)}" y="${(yCenter + 4).toFixed(1)}" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="11.5" font-weight="700">${valTxt}</text>
          <text x="${(padL + plotW + 58).toFixed(1)}" y="${(yCenter + 4).toFixed(1)}" fill="${color}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="700">${esc(truncateLabel(statusTxt, 12))}</text>
        </g>`;
      })
      .join("");

    const legendSvg = `
      <text x="14" y="20" fill="${pal.textMuted}" font-family="system-ui, -apple-system, sans-serif" font-size="11" font-weight="600">Course · CLO</text>
      <rect x="${width - 310}" y="10" width="10" height="10" rx="2" fill="${pal.cloMet}" />
      <text x="${width - 295}" y="19" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="600">Met</text>
      <rect x="${width - 255}" y="10" width="10" height="10" rx="2" fill="${pal.cloDev}" />
      <text x="${width - 240}" y="19" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="600">Developing</text>
      <rect x="${width - 170}" y="10" width="10" height="10" rx="2" fill="${pal.cloNotMet}" />
      <text x="${width - 155}" y="19" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="600">Not Met</text>
      <line x1="${width - 96}" y1="8" x2="${width - 96}" y2="22" stroke="${pal.targetMarker}" stroke-width="2.5" />
      <text x="${width - 89}" y="19" fill="${pal.text}" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="600">Target %</text>`;

    const svg = `<svg xmlns="${SVG_NS}" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img" aria-label="CLO mastery bullet bar chart vs target standard">
      <rect x="0" y="0" width="${width}" height="${height}" rx="8" fill="${pal.bg}" />
      ${legendSvg}
      ${gridSvg}
      ${rowsSvg}
    </svg>`;

    return { svg, width, height };
  }

  /* --------------------------------------------------------------------------
     Tooltip Content Formatters
     -------------------------------------------------------------------------- */
  function buildTooltipHtml(tipType, idx) {
    if (tipType === "course") {
      const c = state.chartHitData.courses[idx];
      if (!c) return "";
      const afg = numOrNull(c.afg_rounded != null ? c.afg_rounded : c.afg);
      return `<div class="ssr-tip-title">${esc(c.course_code || "Course")}${c.course_title ? " — " + esc(c.course_title) : ""}</div>
        <div class="ssr-tip-row"><span>Units:</span><strong>${esc(fmtUnits(c.units))}</strong></div>
        <div class="ssr-tip-row"><span>Source:</span><strong>${esc(c.source_label || (c.is_manual ? "Manual Entry" : "Class Record"))}</strong></div>
        <div class="ssr-tip-row"><span>AFG (Final, Rounded):</span><strong>${afg !== null ? Math.round(afg) + "%" : "—"}</strong></div>
        <div class="ssr-tip-row"><span>Transmuted Grade:</span><strong>${esc(fmtGrade(c.transmuted_grade))}</strong></div>
        <div class="ssr-tip-row"><span>Outcome:</span><strong>${esc(c.outcome_category || c.remarks || "—")}</strong></div>
        ${c.is_finalized === false ? `<div class="ssr-tip-note">Provisional / not yet finalized</div>` : ""}`;
    }
    if (tipType === "unit") {
      const s = state.chartHitData.unitSlices[idx];
      if (!s) return "";
      return `<div class="ssr-tip-title">${esc(s.label)} Units</div>
        <div class="ssr-tip-row"><span>Units:</span><strong>${s.value.toFixed(1)} u</strong></div>
        <div class="ssr-tip-row"><span>Share:</span><strong>${s.pct.toFixed(1)}% of ${s.total.toFixed(1)} u</strong></div>`;
    }
    if (tipType === "traj") {
      const p = state.chartHitData.trajectoryPoints[idx];
      if (!p) return "";
      if (p.is_loa_term) {
        return `<div class="ssr-tip-title">${esc(p.term_label || p.short_label || "LOA Term")}</div>
          <div class="ssr-tip-row"><span>Status:</span><strong>${esc(p.loa_status || "Approved LOA")}</strong></div>
          <div class="ssr-tip-note">Excluded from GWA plotting (no enrollment gap).</div>`;
      }
      return `<div class="ssr-tip-title">${esc(p.term_label || p.short_label || "Term")}${p.is_selected ? " (Selected)" : ""}</div>
        <div class="ssr-tip-row"><span>Term GWA:</span><strong>${esc(fmtNum(p.term_gwa, 2))}</strong></div>
        <div class="ssr-tip-row"><span>Running CGWA:</span><strong>${esc(fmtNum(p.cgwa, 2))}</strong></div>
        <div class="ssr-tip-row"><span>Standing:</span><strong>${esc(p.standing || "—")}</strong></div>
        <div class="ssr-tip-row"><span>Delinquency:</span><strong>${esc(p.delinquency_tier || "—")}</strong></div>`;
    }
    if (tipType === "clo") {
      const c = state.chartHitData.cloItems[idx];
      if (!c) return "";
      const att = numOrNull(c.attainment_pct);
      const tgt = numOrNull(c.target_pct);
      const gap = att !== null && tgt !== null ? att - tgt : null;
      const tags = []
        .concat(Array.isArray(c.pi) && c.pi.length ? ["PI: " + c.pi.join(", ")] : [])
        .concat(Array.isArray(c.pgo) && c.pgo.length ? ["PGO: " + c.pgo.join(", ")] : [])
        .concat(Array.isArray(c.iga) && c.iga.length ? ["IGA: " + c.iga.join(", ")] : [])
        .concat(Array.isArray(c.cdio) && c.cdio.length ? ["CDIO: " + c.cdio.join(", ")] : []);
      return `<div class="ssr-tip-title">${esc(c.course_code || "")} · ${esc(c.co_id || "CLO")}</div>
        ${c.description ? `<div class="ssr-tip-desc">${esc(truncateLabel(c.description, 160))}</div>` : ""}
        <div class="ssr-tip-row"><span>Attainment:</span><strong>${att !== null ? att.toFixed(1) + "%" : "N/A"}</strong></div>
        <div class="ssr-tip-row"><span>Target:</span><strong>${tgt !== null ? tgt.toFixed(1) + "%" : "N/A"}</strong></div>
        ${gap !== null ? `<div class="ssr-tip-row"><span>Variance:</span><strong>${gap >= 0 ? "+" : ""}${gap.toFixed(1)} pts</strong></div>` : ""}
        <div class="ssr-tip-row"><span>Status:</span><strong>${esc(c.status || "—")}</strong></div>
        ${tags.length ? `<div class="ssr-tip-note">${esc(tags.join(" • "))}</div>` : ""}`;
    }
    return "";
  }

  /* --------------------------------------------------------------------------
     HTML Section Renderers
     -------------------------------------------------------------------------- */
  function renderOutcomeTags(item) {
    const groups = [
      { label: "PI", vals: item.pi },
      { label: "PGO", vals: item.pgo },
      { label: "IGA", vals: item.iga },
      { label: "CDIO", vals: item.cdio },
    ];
    const html = [];
    groups.forEach((g) => {
      const list = Array.isArray(g.vals) ? g.vals.filter((x) => String(x || "").trim()) : [];
      list.forEach((v) => {
        html.push(`<span class="sm-tag">${esc(g.label)}: ${esc(v)}</span>`);
      });
    });
    return html.join("");
  }

  function renderTimelineStrip(traj) {
    const points = traj && Array.isArray(traj.points) ? traj.points : [];
    if (!points.length) return "";
    const pills = points
      .map((pt) => {
        const isSel = Boolean(pt.is_selected);
        const tk = String(pt.term_key || "");
        const lbl = pt.short_label || pt.term_label || "Term";
        if (pt.is_loa_term) {
          const isPending = String(pt.loa_status || "").toLowerCase().includes("pending");
          return `<button type="button" class="ssr-timeline-pill is-loa${isSel ? " is-selected" : ""}" data-ssr-action="jump-term" data-ssr-term-key="${esc(tk)}">
            <span class="ssr-tl-term">${esc(lbl)}</span>
            <span class="ssr-tl-meta">${isPending ? "Pending LOA" : "Approved LOA"}</span>
          </button>`;
        }
        const delinq = String(pt.delinquency_tier || "Good Standing");
        const standing = String(pt.standing || "Regular");
        const dLow = delinq.toLowerCase();
        const tone = dLow.includes("dismiss")
          ? "is-risk"
          : dLow.includes("probation")
            ? "is-probation"
            : dLow.includes("warning")
              ? "is-warning"
              : "is-good";
        return `<button type="button" class="ssr-timeline-pill ${tone}${isSel ? " is-selected" : ""}" data-ssr-action="jump-term" data-ssr-term-key="${esc(tk)}">
          <span class="ssr-tl-term">${esc(lbl)}</span>
          <span class="ssr-tl-meta">${esc(standing)} · ${esc(delinq)}</span>
        </button>`;
      })
      .join("");
    return `<div class="ssr-timeline-strip" role="navigation" aria-label="Term-by-term standing and delinquency timeline">${pills}</div>`;
  }

  function renderLoaSummaryCard(report) {
    const loa = (report && report.loa_summary) || {};
    const status = String(loa.loa_status || loa.status || "Approved LOA");
    const isApproved = status.toLowerCase().includes("approved");
    const dur = loa.duration_label || loa.duration_type || "—";
    const exclYrs = numOrNull(loa.excluded_residency_years != null ? loa.excluded_residency_years : loa.loa_excluded_years);
    const exclSems = numOrNull(loa.excluded_regular_semesters);
    const retTerm = loa.return_term || loa.return_target_term || "Not specified";
    const refNo = loa.reference_no || loa.memo_ref || "—";
    const appDate = loa.approval_date || "—";
    const category = loa.category || "—";
    const remarks = loa.remarks || "No additional remarks recorded.";
    const covered = Array.isArray(loa.covered_terms) && loa.covered_terms.length
      ? loa.covered_terms.map((ct) => (typeof ct === "object" ? (ct.term_label || [ct.semester, ct.academic_year].filter(Boolean).join(" ")) : String(ct))).filter(Boolean).join(" + ")
      : (report.term_label || "—");

    return `<section class="ssr-loa-card${isApproved ? " is-approved" : " is-pending"}" aria-label="Leave of Absence Summary">
      <div class="ssr-loa-card-head">
        <div>
          <span class="ssr-loa-pill">${esc(status)}</span>
          <h3 class="ssr-loa-title">${esc(report.term_label || covered)}</h3>
        </div>
        <span class="ssr-loa-duration">${esc(dur)}</span>
      </div>
      <div class="ssr-loa-grid">
        <div class="ssr-loa-field">
          <span class="ssr-loa-lbl">Covered Term(s)</span>
          <span class="ssr-loa-val">${esc(covered)}</span>
        </div>
        <div class="ssr-loa-field">
          <span class="ssr-loa-lbl">Excluded Residency</span>
          <span class="ssr-loa-val">${exclYrs !== null ? `${exclYrs.toFixed(1)} yr` : (isApproved ? "Excluded" : "0.0 yr (Pending)")}${exclSems !== null ? ` (${exclSems} ${exclSems === 1 ? "sem" : "sems"})` : ""}</span>
        </div>
        <div class="ssr-loa-field">
          <span class="ssr-loa-lbl">Return Target Term</span>
          <span class="ssr-loa-val">${esc(retTerm)}</span>
        </div>
        <div class="ssr-loa-field">
          <span class="ssr-loa-lbl">Memo / Reference No.</span>
          <span class="ssr-loa-val">${esc(refNo)}</span>
        </div>
        <div class="ssr-loa-field">
          <span class="ssr-loa-lbl">Approval Date</span>
          <span class="ssr-loa-val">${esc(appDate)}</span>
        </div>
        <div class="ssr-loa-field">
          <span class="ssr-loa-lbl">Category</span>
          <span class="ssr-loa-val">${esc(category)}</span>
        </div>
        <div class="ssr-loa-field ssr-loa-field-wide">
          <span class="ssr-loa-lbl">Memo / Advising Remarks</span>
          <span class="ssr-loa-val">${esc(remarks)}</span>
        </div>
      </div>
      <div class="ssr-loa-note">Course performance and CLO mastery charts are intentionally omitted for Leave of Absence slots. Zero units and no GWA are plotted for this term.</div>
    </section>`;
  }

  function renderReportBody(report) {
    const pal = getPalette();
    const exec = (report && report.executive) || {};
    const kpis = exec.kpis || {};
    const cp = (report && report.course_performance) || {};
    const traj = (report && report.trajectory) || {};
    const om = (report && report.outcome_mastery) || {};
    const nar = (report && report.narrative) || {};
    const qa = (report && report.quick_actions) || {};
    const isLoa = Boolean(report && report.is_loa_term);
    const sentiment = String(exec.sentiment || (isLoa ? "loa" : "neutral")).toLowerCase();
    const unfinalized = Array.isArray(report && report.unfinalized_courses) ? report.unfinalized_courses : [];

    const provisionalBanner = report && report.is_provisional
      ? `<div class="ssr-provisional-banner" role="alert">
          <strong>Provisional / Partial Data:</strong> Some enrolled courses for this term are not yet finalized${unfinalized.length ? ` (${esc(unfinalized.map((u) => (typeof u === "object" ? (u.course_code || u.code || "") : String(u))).filter(Boolean).join(", "))})` : ""}. Metrics may change once grades are finalized.
        </div>`
      : "";

    // Chapter 1: Executive Headline & 6 KPI Cards
    const deltaInfo = formatGwaDelta(kpis.gwa_delta_vs_prior, kpis.prior_active_term_label);
    const loaFollowBadge = kpis.following_loa_label
      ? `<span class="ssr-kpi-badge is-loa">${esc(kpis.following_loa_label)}</span>`
      : "";
    const maxRes = numOrNull(kpis.max_residency_years) || 6.0;
    const countedRes = numOrNull(kpis.counted_residency_years);
    const exclRes = numOrNull(kpis.loa_excluded_years) || 0;
    const standing = String(kpis.standing || "—");
    const delinq = String(kpis.delinquency_tier || "—");
    const avgClo = numOrNull(kpis.avg_clo_attainment_pct != null ? kpis.avg_clo_attainment_pct : om.avg_attainment_pct);

    const chapter1Html = `
      <section class="ssr-chapter" aria-label="Executive Headline and Key Metrics">
        <div class="ssr-headline-banner is-${esc(sentiment)}">
          <div class="ssr-headline-kicker">Chapter 1 • Executive Summary${report.term_label ? " — " + esc(report.term_label) : ""}</div>
          <h3 class="ssr-headline-text">${esc(exec.headline || "Semester academic performance overview.")}</h3>
        </div>
        <div class="ssr-kpi-grid">
          <div class="ssr-kpi-card">
            <span class="ssr-kpi-lbl">Term GWA</span>
            <span class="ssr-kpi-val">${esc(isLoa ? "LOA" : fmtNum(kpis.term_gwa, 2))}</span>
            <span class="ssr-kpi-sub ${deltaInfo.cls}">${esc(isLoa ? "Excluded from GWA" : deltaInfo.text)}</span>
            ${loaFollowBadge}
          </div>
          <div class="ssr-kpi-card">
            <span class="ssr-kpi-lbl">Cumulative GWA</span>
            <span class="ssr-kpi-val">${esc(fmtNum(kpis.cgwa, 2))}</span>
            <span class="ssr-kpi-sub is-neutral">1.00 Best • 5.00 Fail</span>
          </div>
          <div class="ssr-kpi-card">
            <span class="ssr-kpi-lbl">Units Earned / Enrolled</span>
            <span class="ssr-kpi-val">${esc(fmtUnits(kpis.units_earned))} / ${esc(fmtUnits(kpis.units_enrolled))}</span>
            <span class="ssr-kpi-sub is-neutral">Failed: ${esc(fmtUnits(kpis.units_failed))} • DRP: ${esc(fmtUnits(kpis.units_dropped))} • INC: ${esc(fmtUnits(kpis.units_inc))}</span>
          </div>
          <div class="ssr-kpi-card">
            <span class="ssr-kpi-lbl">Standing &amp; Delinquency</span>
            <div class="ssr-kpi-pills">
              <span class="${standingPillClass(standing)}">${esc(standing)}</span>
              <span class="${delinquencyPillClass(delinq)}">${esc(delinq)}</span>
            </div>
            <span class="ssr-kpi-sub is-neutral">Evaluated term status</span>
          </div>
          <div class="ssr-kpi-card">
            <span class="ssr-kpi-lbl">Counted Residency</span>
            <span class="ssr-kpi-val">${countedRes !== null ? `${countedRes.toFixed(1)} / ${maxRes.toFixed(1)} yrs` : "—"}</span>
            <span class="ssr-kpi-sub is-neutral">${exclRes > 0 ? `${exclRes.toFixed(1)} yr Approved LOA excl.` : `Max limit ${maxRes.toFixed(1)} yrs`}</span>
          </div>
          <div class="ssr-kpi-card">
            <span class="ssr-kpi-lbl">Avg CLO Attainment</span>
            <span class="ssr-kpi-val">${avgClo !== null ? `${avgClo.toFixed(1)}%` : "N/A"}</span>
            <span class="ssr-kpi-sub is-neutral">${om.has_clo_data ? `${(om.clo_items || []).length} CLO(s) mapped` : "No CLO records this term"}</span>
          </div>
        </div>
      </section>`;

    // Trajectory SVG (shown for BOTH active and LOA terms so gap context is clear)
    const trajChart = buildTrajectorySvg(report, pal, true);
    const priorComp = traj.prior_active_comparison;
    const priorCallout = priorComp && typeof priorComp === "object"
      ? `<div class="ssr-prior-callout">
          ${priorComp.following_loa_label ? `<span class="sm-delta-loa-tag">${esc(priorComp.following_loa_label)}</span>` : ""}
          <span><strong>vs Prior Active Term${priorComp.prev_term_label ? " (" + esc(priorComp.prev_term_label) + ")" : ""}:</strong>
          ${esc(priorComp.gwa_trend_label || deltaInfo.text)}${priorComp.standing_transition ? " • " + esc(priorComp.standing_transition) : ""}${priorComp.delinquency_transition ? " • " + esc(priorComp.delinquency_transition) : ""}</span>
        </div>`
      : "";

    const chapter3Html = `
      <section class="ssr-chapter" aria-label="Longitudinal Trajectory and Prior-Semester Context">
        <div class="ssr-chapter-head">
          <h4 class="ssr-chapter-title">Chapter ${isLoa ? "2" : "3"} — Longitudinal Trajectory &amp; Prior-Semester Context</h4>
          <span class="ssr-chapter-sub">Inverted Y-axis (1.00 top, 5.00 bottom) so improvements trend upward</span>
        </div>
        ${priorCallout}
        <div class="ssr-chart-card">
          <div class="ssr-chart-card-head">
            <span>Term GWA &amp; Running CGWA Trend</span>
            <span class="ssr-chart-hint">Hover points for details • Click timeline pills to switch term</span>
          </div>
          <div class="ssr-svg-wrap" id="ssrChartTrajectory">${trajChart.svg}</div>
        </div>
        ${renderTimelineStrip(traj)}
      </section>`;

    // Narrative & Quick Actions
    const strengths = Array.isArray(nar.strengths) ? nar.strengths : [];
    const attention = Array.isArray(nar.attention_areas) ? nar.attention_areas : [];
    const prereqs = Array.isArray(nar.at_risk_prereq_chains) ? nar.at_risk_prereq_chains : [];
    const recs = Array.isArray(nar.recommendations) ? nar.recommendations : [];
    const canPos = Boolean(qa.can_generate_plan_of_study && qa.plan_of_study_handoff);
    const canNotice = Boolean(qa.delinquency_eligible && qa.can_issue_delinquency_notice !== false);

    const narrativeBadge = nar.ai_enhanced
      ? `<span class="ssr-ai-badge" title="${esc(nar.ai_model_used || "AI-enhanced narrative")}">✨ AI-Enhanced Narrative</span>`
      : `<span class="ssr-ai-badge is-deterministic">Rule-Based Summary</span>`;

    const prereqHtml = prereqs.length
      ? `<div class="ssr-prereq-box">
          <div class="ssr-prereq-title">At-Risk Prerequisite Chains</div>
          <ul>${prereqs
            .map((p) => {
              if (p && typeof p === "object") {
                const src = p.course_code || p.failed_course || p.source || "";
                const blocked = Array.isArray(p.downstream_courses)
                  ? p.downstream_courses.join(", ")
                  : (p.blocked_courses || p.chain || p.message || "");
                return `<li><strong>${esc(src)}</strong>${blocked ? " → " + esc(blocked) : ""}</li>`;
              }
              return `<li>${esc(p)}</li>`;
            })
            .join("")}</ul>
        </div>`
      : "";

    const quickActionsHtml = (canPos || canNotice)
      ? `<div class="ssr-quick-actions">
          ${canPos ? `<button type="button" class="sm-btn sm-btn-pos sm-btn-sm" data-ssr-action="handoff-pos">Generate Plan of Study</button>` : ""}
          ${canNotice ? `<button type="button" class="sm-btn sm-btn-notice sm-btn-sm" data-ssr-action="issue-notice">Issue Notice of Scholastic Delinquency</button>` : ""}
        </div>`
      : "";

    const chapter5Html = `
      <section class="ssr-chapter" aria-label="Narrative Insights and Recommended Actions">
        <div class="ssr-chapter-head">
          <h4 class="ssr-chapter-title">Chapter ${isLoa ? "3" : "5"} — Narrative Insights &amp; Recommended Actions</h4>
          ${narrativeBadge}
        </div>
        <div class="ssr-narrative-grid">
          <div class="ssr-narrative-card is-strength">
            <h5 class="ssr-narrative-title">Strengths</h5>
            ${strengths.length ? `<ul>${strengths.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>` : `<p class="ssr-empty-note">No standout strength highlights computed for this term.</p>`}
          </div>
          <div class="ssr-narrative-card is-attention">
            <h5 class="ssr-narrative-title">Areas Needing Attention</h5>
            ${attention.length ? `<ul>${attention.map((a) => `<li>${esc(a)}</li>`).join("")}</ul>` : `<p class="ssr-empty-note">No academic risk alerts flagged for this term.</p>`}
            ${prereqHtml}
          </div>
          <div class="ssr-narrative-card is-recommend">
            <h5 class="ssr-narrative-title">Recommended Next Steps</h5>
            ${recs.length ? `<ul>${recs.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : `<p class="ssr-empty-note">Maintain current academic pace and monitoring.</p>`}
          </div>
        </div>
        ${quickActionsHtml}
      </section>`;

    if (isLoa) {
      return `${provisionalBanner}${chapter1Html}${renderLoaSummaryCard(report)}${Array.isArray(traj.points) && traj.points.length ? chapter3Html : ""}${chapter5Html}`;
    }

    // Chapter 2: Course-Level Performance & Unit Split
    const courseChart = buildCourseBarSvg(report, pal, true);
    const donutChart = buildUnitSplitDonutSvg(report, pal, true);

    const chapter2Html = `
      <section class="ssr-chapter" aria-label="Course-Level Performance and Unit Split">
        <div class="ssr-chapter-head">
          <h4 class="ssr-chapter-title">Chapter 2 — Course-Level Performance &amp; Unit Split</h4>
          <span class="ssr-chapter-sub">AFG (Final, Rounded) vs 75% passing cutoff • Transmuted grade labels</span>
        </div>
        <div class="ssr-chart-grid">
          <div class="ssr-chart-card ssr-chart-card-wide">
            <div class="ssr-chart-card-head">
              <span>Course Performance (AFG % &amp; Transmuted Grade)</span>
              <span class="ssr-chart-hint">Hover bars for source &amp; details</span>
            </div>
            <div class="ssr-svg-wrap" id="ssrChartCourseBar">${courseChart.svg}</div>
          </div>
          <div class="ssr-chart-card">
            <div class="ssr-chart-card-head">
              <span>Unit Breakdown</span>
              <span class="ssr-chart-hint">Earned • Failed • DRP • INC</span>
            </div>
            <div class="ssr-svg-wrap" id="ssrChartUnitSplit">${donutChart.svg}</div>
          </div>
        </div>
      </section>`;

    // Chapter 4: Outcome Mastery (CLO / IGA / CDIO)
    const cloChart = buildCloMasterySvg(report, pal, true);
    const cloItems = Array.isArray(om.clo_items) ? om.clo_items : [];
    const cloNotes = [];
    if (om.missing_clo_note) cloNotes.push(`<div class="ssr-info-note">${esc(om.missing_clo_note)}</div>`);
    if (om.manual_only_note) cloNotes.push(`<div class="ssr-info-note is-manual">${esc(om.manual_only_note)}</div>`);

    const cloTagListHtml = cloItems.length
      ? `<div class="ssr-clo-tags-grid">
          ${cloItems
            .map((item) => {
              const tagsHtml = renderOutcomeTags(item);
              if (!tagsHtml) return "";
              return `<div class="ssr-clo-tag-row">
                <strong>${esc(item.course_code || "")} · ${esc(item.co_id || "")}</strong>
                <div class="sm-tag-list">${tagsHtml}</div>
              </div>`;
            })
            .filter(Boolean)
            .join("")}
        </div>`
      : "";

    const chapter4Html = `
      <section class="ssr-chapter" aria-label="Outcome Mastery">
        <div class="ssr-chapter-head">
          <h4 class="ssr-chapter-title">Chapter 4 — Outcome Mastery (CLO / IGA / CDIO)</h4>
          <span class="ssr-chapter-sub">Student attainment % vs target standard tick</span>
        </div>
        ${om.has_clo_data && cloItems.length
          ? `<div class="ssr-chart-card">
              <div class="ssr-chart-card-head">
                <span>CLO Attainment vs Target Standard</span>
                <span class="ssr-chart-hint">Hover rows for full outcome description &amp; tags</span>
              </div>
              <div class="ssr-svg-wrap" id="ssrChartCloMastery">${cloChart.svg}</div>
              ${cloTagListHtml}
            </div>`
          : `<div class="ssr-chart-card ssr-empty-clo">
              <p>${esc(om.missing_clo_note || "No CLO attainment records are available for the courses in this term.")}</p>
            </div>`}
        ${cloNotes.join("")}
      </section>`;

    return `${provisionalBanner}${chapter1Html}${chapter2Html}${chapter3Html}${chapter4Html}${chapter5Html}`;
  }

  function rerenderChartsOnly() {
    if (!state.isOpen || !state.report) return;
    const doc = getDoc();
    if (!doc) return;
    const pal = getPalette();

    const courseEl = doc.getElementById("ssrChartCourseBar");
    if (courseEl) courseEl.innerHTML = buildCourseBarSvg(state.report, pal, true).svg;

    const unitEl = doc.getElementById("ssrChartUnitSplit");
    if (unitEl) unitEl.innerHTML = buildUnitSplitDonutSvg(state.report, pal, true).svg;

    const trajEl = doc.getElementById("ssrChartTrajectory");
    if (trajEl) trajEl.innerHTML = buildTrajectorySvg(state.report, pal, true).svg;

    const cloEl = doc.getElementById("ssrChartCloMastery");
    if (cloEl) cloEl.innerHTML = buildCloMasterySvg(state.report, pal, true).svg;
  }

  /* --------------------------------------------------------------------------
     Modal DOM Lifecycle & Rendering
     -------------------------------------------------------------------------- */
  function ensureOverlay() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
    if (state.overlayEl && state.overlayEl.parentNode) return state.overlayEl;

    const existing = doc.getElementById(OVERLAY_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }

    const overlay = doc.createElement("div");
    overlay.id = OVERLAY_ID;
    overlay.className = "ssr-modal-overlay";
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-labelledby", "ssrModalTitle");
    overlay.style.zIndex = "10065";

    overlay.addEventListener("click", (e) => {
      if (e.target === overlay) {
        close();
        return;
      }
      const btn = e.target && e.target.closest ? e.target.closest("[data-ssr-action]") : null;
      if (!btn) return;
      const action = btn.getAttribute("data-ssr-action");
      if (action === "close") {
        close();
      } else if (action === "refresh") {
        refresh(state.termKey);
      } else if (action === "jump-term") {
        const nextTk = btn.getAttribute("data-ssr-term-key") || "";
        if (nextTk && nextTk !== state.termKey) {
          refresh(nextTk);
        }
      } else if (action === "export-pdf") {
        exportPdf();
      } else if (action === "print") {
        printReport();
      } else if (action === "handoff-pos") {
        handlePlanOfStudyHandoff();
      } else if (action === "issue-notice") {
        handleIssueNotice();
      }
    });

    overlay.addEventListener("change", (e) => {
      const el = e && e.target;
      if (el && el.id === "ssrTermSelect") {
        const nextTk = String(el.value || "");
        if (nextTk && nextTk !== state.termKey) {
          refresh(nextTk);
        }
      }
    });

    overlay.addEventListener("mousemove", (e) => {
      const hit = e && e.target && e.target.closest ? e.target.closest("[data-ssr-tip]") : null;
      if (!hit) {
        hideTooltip();
        return;
      }
      const tipType = hit.getAttribute("data-ssr-tip");
      const idx = parseInt(hit.getAttribute("data-ssr-idx") || "-1", 10);
      if (!tipType || !Number.isFinite(idx) || idx < 0) {
        hideTooltip();
        return;
      }
      const html = buildTooltipHtml(tipType, idx);
      if (html) {
        showTooltip(html, e.clientX, e.clientY);
      } else {
        hideTooltip();
      }
    });

    overlay.addEventListener("mouseleave", () => {
      hideTooltip();
    });

    doc.body.appendChild(overlay);
    state.overlayEl = overlay;
    lockBodyScroll();
    bindGlobalListeners();
    startThemeObserver();
    return overlay;
  }

  function renderModal() {
    const overlay = state.overlayEl;
    if (!overlay) return;

    const r = state.report;
    const hint = state.torHint || {};
    const studentName = (r && (r.student_name || r.full_name)) || hint.full_name || hint.student_name || state.studentId || "Student";
    const sid = (r && r.student_id) || state.studentId || "";
    const prog = (r && (r.program_code || r.program_name)) || hint.program_code || "";
    const yearLbl = (r && r.year_level_label) || hint.current_year_level_label || "";
    const availableTerms = r && Array.isArray(r.available_terms) ? r.available_terms : [];
    const currentTk = (r && r.term_key) || state.termKey || "";
    const isProvisional = Boolean(r && r.is_provisional);
    const pdfDisabled = !r || state.loading || state.exportingPdf;

    const termSelectHtml = availableTerms.length
      ? `<select id="ssrTermSelect" class="ssr-term-select" aria-label="Switch semester report term"${state.loading ? " disabled" : ""}>
          ${availableTerms
            .map((t) => {
              const tk = String(t.term_key || "");
              const lbl = String(t.term_label || tk) + (t.is_loa_term ? " [LOA]" : "");
              return `<option value="${esc(tk)}"${tk === currentTk ? " selected" : ""}>${esc(lbl)}</option>`;
            })
            .join("")}
        </select>`
      : "";

    let bodyContent = "";
    if (state.loading) {
      bodyContent = `<div class="sm-state-box">Generating Semester Storytelling Report...</div>`;
    } else if (state.error) {
      bodyContent = `<div class="sm-state-box is-error">
        <strong>Unable to load Semester Report.</strong>
        <p>${esc(state.error)}</p>
        <button type="button" class="sm-btn sm-btn-primary sm-btn-sm" data-ssr-action="refresh">Retry</button>
      </div>`;
    } else if (r) {
      bodyContent = renderReportBody(r);
    }

    const identityParts = [sid, prog, yearLbl].filter(Boolean).join(" • ");

    overlay.innerHTML = `<div class="ssr-modal-card" role="document" style="width:min(1140px,95vw);max-height:90dvh;display:flex;flex-direction:column;overflow:hidden;">
      <div class="ssr-modal-head">
        <div class="ssr-head-identity">
          <h3 id="ssrModalTitle" class="ssr-modal-title">Semester Performance Report — ${esc(studentName)}</h3>
          <div class="ssr-head-meta">
            ${identityParts ? `<span>${esc(identityParts)}</span>` : ""}
            ${isProvisional ? `<span class="ssr-provisional-pill">⚠ Provisional / Partial Data</span>` : ""}
          </div>
        </div>
        <div class="ssr-head-controls">
          ${termSelectHtml}
          <button type="button" class="sm-btn-icon-close" data-ssr-action="close" aria-label="Close semester report">&times;</button>
        </div>
      </div>

      <div class="ssr-modal-body" style="flex:1 1 auto;min-height:0;overflow-y:auto;-webkit-overflow-scrolling:touch;">
        ${bodyContent}
      </div>

      <div class="ssr-modal-foot">
        <div class="ssr-foot-note">
          ${r && r.generated_at_pst ? `Generated: ${esc(r.generated_at_pst)} • ` : ""}Unofficial internal academic monitoring report
        </div>
        <div class="ssr-foot-actions">
          <button type="button" class="sm-btn sm-btn-secondary sm-btn-sm" data-ssr-action="print"${!r || state.loading ? " disabled" : ""}>Print</button>
          <button type="button" class="sm-btn sm-btn-pdf sm-btn-sm" data-ssr-action="export-pdf"${pdfDisabled ? " disabled" : ""}>${state.exportingPdf ? "Exporting PDF..." : "Export Report PDF (.pdf)"}</button>
          <button type="button" class="sm-btn sm-btn-close sm-btn-sm" data-ssr-action="close">Close</button>
        </div>
      </div>
    </div>`;
  }

  /* --------------------------------------------------------------------------
     Quick Actions (Plan of Study Handoff & Notice of Scholastic Delinquency)
     -------------------------------------------------------------------------- */
  async function handlePlanOfStudyHandoff() {
    const r = state.report;
    const qa = r && r.quick_actions;
    const handoff = qa && qa.plan_of_study_handoff;
    if (!handoff) {
      toast("No Plan of Study handoff data available.", "warning");
      return;
    }
    close();
    if (globalScope.StudentMonitoring && typeof globalScope.StudentMonitoring.closeTorModal === "function") {
      globalScope.StudentMonitoring.closeTorModal();
    }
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

  function handleIssueNotice() {
    const sid = (state.report && state.report.student_id) || state.studentId;
    if (!sid) return;
    if (globalScope.StudentMonitoring && typeof globalScope.StudentMonitoring.openNoticeModal === "function") {
      close();
      globalScope.StudentMonitoring.openNoticeModal(sid);
    } else {
      toast("Student Monitoring module is not loaded yet.", "warning");
    }
  }

  /* --------------------------------------------------------------------------
     High-DPI Light-Palette SVG -> PNG Serialization for White-Paper PDF Export
     -------------------------------------------------------------------------- */
  function svgToPngDataUrl(svgString, width, height, scale) {
    return new Promise((resolve) => {
      try {
        const doc = getDoc();
        const urlApi = globalScope.URL || (typeof URL !== "undefined" ? URL : null);
        const ImageCtor = globalScope.Image || (typeof Image !== "undefined" ? Image : null);
        if (!doc || !urlApi || typeof urlApi.createObjectURL !== "function" || !ImageCtor) {
          resolve(null);
          return;
        }
        const dpiScale = scale || 2;
        const svgBlob = new Blob([svgString], { type: "image/svg+xml;charset=utf-8" });
        const svgUrl = urlApi.createObjectURL(svgBlob);
        const img = new ImageCtor();
        img.onload = () => {
          try {
            const canvas = doc.createElement("canvas");
            canvas.width = Math.round(width * dpiScale);
            canvas.height = Math.round(height * dpiScale);
            const ctx = canvas.getContext("2d");
            if (!ctx) {
              urlApi.revokeObjectURL(svgUrl);
              resolve(null);
              return;
            }
            ctx.fillStyle = "#ffffff";
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
            urlApi.revokeObjectURL(svgUrl);
            resolve(canvas.toDataURL("image/png", 1.0));
          } catch (_) {
            try { urlApi.revokeObjectURL(svgUrl); } catch (__) {}
            resolve(null);
          }
        };
        img.onerror = () => {
          try { urlApi.revokeObjectURL(svgUrl); } catch (_) {}
          resolve(null);
        };
        img.src = svgUrl;
      } catch (_) {
        resolve(null);
      }
    });
  }

  async function buildLightChartPngs(report) {
    const out = {};
    if (!report) return out;
    const pal = getPalette("light");
    const tasks = [];

    if (!report.is_loa_term) {
      const courseChart = buildCourseBarSvg(report, pal, false);
      tasks.push(
        svgToPngDataUrl(courseChart.svg, courseChart.width, courseChart.height, 2).then((url) => {
          if (url) out.course_bar = url;
        })
      );

      const unitChart = buildUnitSplitDonutSvg(report, pal, false);
      tasks.push(
        svgToPngDataUrl(unitChart.svg, unitChart.width, unitChart.height, 2).then((url) => {
          if (url) out.unit_split = url;
        })
      );

      const om = report.outcome_mastery || {};
      if (om.has_clo_data && Array.isArray(om.clo_items) && om.clo_items.length) {
        const cloChart = buildCloMasterySvg(report, pal, false);
        tasks.push(
          svgToPngDataUrl(cloChart.svg, cloChart.width, cloChart.height, 2).then((url) => {
            if (url) out.clo_mastery = url;
          })
        );
      }
    }

    const traj = report.trajectory || {};
    if (Array.isArray(traj.points) && traj.points.length) {
      const trajChart = buildTrajectorySvg(report, pal, false);
      tasks.push(
        svgToPngDataUrl(trajChart.svg, trajChart.width, trajChart.height, 2).then((url) => {
          if (url) out.gwa_trajectory = url;
        })
      );
    }

    await Promise.all(tasks);
    return out;
  }

  async function exportPdf() {
    const r = state.report;
    const sid = (r && r.student_id) || state.studentId;
    if (!r || !sid || state.exportingPdf) return;

    state.exportingPdf = true;
    renderModal();

    try {
      const chartImages = await buildLightChartPngs(r);
      const csrf = getCsrfToken();
      const res = await fetch(
        `/api/student-monitoring/students/${encodeURIComponent(sid)}/semester-report/pdf`,
        {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": csrf || "",
            "X-CSRFToken": csrf || "",
          },
          body: JSON.stringify({
            term_key: r.term_key || state.termKey || "",
            include_ai: true,
            chart_images: chartImages,
          }),
        }
      );

      if (!res.ok) {
        const errJson = await res.json().catch(() => null);
        throw new Error((errJson && (errJson.error || errJson.message)) || `PDF export failed (HTTP ${res.status})`);
      }

      const safeSid = sanitizeFilename(sid);
      const safeTerm = sanitizeFilename(r.term_label || r.term_key || "term");
      const dispHeader = res.headers && typeof res.headers.get === "function" ? res.headers.get("Content-Disposition") : "";
      const filename = parseContentDispositionFilename(dispHeader, `Semester_Report_${safeSid}_${safeTerm}.pdf`);
      const blob = await res.blob();
      triggerBlobDownload(blob, filename);
      toast("Semester Performance Report PDF downloaded.", "success");
    } catch (err) {
      toast(err && err.message ? err.message : "Unable to export Semester Report PDF.", "error");
    } finally {
      state.exportingPdf = false;
      if (state.isOpen) renderModal();
    }
  }

  /* --------------------------------------------------------------------------
     White-Paper Print Preview
     -------------------------------------------------------------------------- */
  function printReport() {
    const r = state.report;
    if (!r) return;
    if (typeof globalScope.open !== "function") {
      toast("Print preview is unavailable in this browser environment.", "warning");
      return;
    }

    const pal = getPalette("light");
    const exec = r.executive || {};
    const kpis = exec.kpis || {};
    const nar = r.narrative || {};
    const om = r.outcome_mastery || {};
    const isLoa = Boolean(r.is_loa_term);
    const maxRes = numOrNull(kpis.max_residency_years) || 6.0;
    const countedRes = numOrNull(kpis.counted_residency_years);

    const courseSvg = !isLoa ? buildCourseBarSvg(r, pal, false).svg : "";
    const unitSvg = !isLoa ? buildUnitSplitDonutSvg(r, pal, false).svg : "";
    const trajSvg = (r.trajectory && Array.isArray(r.trajectory.points) && r.trajectory.points.length)
      ? buildTrajectorySvg(r, pal, false).svg
      : "";
    const cloSvg = (!isLoa && om.has_clo_data && Array.isArray(om.clo_items) && om.clo_items.length)
      ? buildCloMasterySvg(r, pal, false).svg
      : "";

    const renderList = (arr, emptyMsg) =>
      Array.isArray(arr) && arr.length
        ? `<ul>${arr.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`
        : `<p class="muted">${esc(emptyMsg)}</p>`;

    const loaHtml = isLoa && r.loa_summary
      ? `<section class="card loa">
          <h3>Leave of Absence Summary</h3>
          <p><strong>Status:</strong> ${esc(r.loa_summary.loa_status || "Approved LOA")} &nbsp;|&nbsp;
          <strong>Duration:</strong> ${esc(r.loa_summary.duration_label || "—")} &nbsp;|&nbsp;
          <strong>Return Term:</strong> ${esc(r.loa_summary.return_term || "Not specified")}</p>
          <p><strong>Reference / Memo:</strong> ${esc(r.loa_summary.reference_no || "—")} &nbsp;|&nbsp;
          <strong>Remarks:</strong> ${esc(r.loa_summary.remarks || "—")}</p>
        </section>`
      : "";

    const html = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Semester Performance Report — ${esc(r.student_id || "")} — ${esc(r.term_label || "")}</title>
<style>
  @page { size: A4 portrait; margin: 14mm; }
  * { box-sizing: border-box; }
  body { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; color: #0f172a; background: #fff; margin: 0; font-size: 11.5px; line-height: 1.4; }
  .banner { background: #fef3c7; border: 1px solid #f59e0b; color: #78350f; font-size: 9.5px; font-weight: 700; text-align: center; padding: 6px 10px; border-radius: 4px; margin-bottom: 12px; letter-spacing: 0.03em; }
  .header { border-bottom: 2px solid #7c1d23; padding-bottom: 8px; margin-bottom: 12px; display: flex; justify-content: space-between; align-items: flex-end; gap: 12px; }
  h1 { margin: 0; font-size: 18px; color: #7c1d23; }
  h2 { margin: 14px 0 6px; font-size: 13px; color: #0f172a; border-bottom: 1px solid #e2e8f0; padding-bottom: 3px; }
  h3 { margin: 0 0 6px; font-size: 12px; color: #0f172a; }
  .meta { font-size: 11px; color: #475569; }
  .headline { background: #f8fafc; border-left: 4px solid #7c1d23; padding: 8px 12px; font-size: 12.5px; font-weight: 700; margin-bottom: 10px; }
  .kpi-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-bottom: 12px; }
  .kpi { border: 1px solid #cbd5e1; border-radius: 6px; padding: 7px 10px; break-inside: avoid; }
  .kpi-l { font-size: 9.5px; text-transform: uppercase; letter-spacing: 0.04em; color: #64748b; font-weight: 700; }
  .kpi-v { font-size: 15px; font-weight: 800; color: #0f172a; margin: 2px 0; }
  .kpi-s { font-size: 10px; color: #475569; }
  .chart-row { display: grid; grid-template-columns: 1.75fr 1fr; gap: 10px; break-inside: avoid; margin-bottom: 10px; }
  .card { border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px; background: #fff; break-inside: avoid; margin-bottom: 10px; }
  .card.loa { border-color: #d97706; background: #fffbeb; }
  .card svg { width: 100%; height: auto; display: block; }
  .nar-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
  ul { margin: 4px 0 0; padding-left: 16px; }
  li { margin-bottom: 3px; }
  .muted { color: #64748b; font-style: italic; margin: 4px 0 0; }
  .foot { margin-top: 14px; font-size: 9.5px; color: #64748b; text-align: right; }
</style>
</head>
<body>
  <div class="banner">${esc(UNOFFICIAL_BANNER)}</div>
  <div class="header">
    <div>
      <h1>Semester Performance Storytelling Report</h1>
      <div class="meta"><strong>${esc(r.student_name || r.full_name || r.student_id || "")}</strong> (${esc(r.student_id || "")}) &bull; ${esc(r.program_name || r.program_code || "")} &bull; ${esc(r.year_level_label || "")}</div>
    </div>
    <div class="meta" style="text-align:right;">
      <div><strong>Term:</strong> ${esc(r.term_label || "")}</div>
      <div>${r.generated_at_pst ? esc(r.generated_at_pst) : ""}</div>
    </div>
  </div>
  ${r.is_provisional ? `<div class="banner">PROVISIONAL / PARTIAL DATA — Some courses are not yet finalized.</div>` : ""}
  <div class="headline">${esc(exec.headline || "")}</div>
  <div class="kpi-grid">
    <div class="kpi"><div class="kpi-l">Term GWA</div><div class="kpi-v">${esc(isLoa ? "LOA" : fmtNum(kpis.term_gwa, 2))}</div><div class="kpi-s">${esc(kpis.following_loa_label || kpis.prior_active_term_label || "")}</div></div>
    <div class="kpi"><div class="kpi-l">Cumulative GWA</div><div class="kpi-v">${esc(fmtNum(kpis.cgwa, 2))}</div><div class="kpi-s">1.00 Best • 5.00 Fail</div></div>
    <div class="kpi"><div class="kpi-l">Units Earned / Enrolled</div><div class="kpi-v">${esc(fmtUnits(kpis.units_earned))} / ${esc(fmtUnits(kpis.units_enrolled))}</div><div class="kpi-s">Failed ${esc(fmtUnits(kpis.units_failed))} • DRP ${esc(fmtUnits(kpis.units_dropped))} • INC ${esc(fmtUnits(kpis.units_inc))}</div></div>
    <div class="kpi"><div class="kpi-l">Standing &amp; Delinquency</div><div class="kpi-v" style="font-size:12.5px;">${esc(kpis.standing || "—")}</div><div class="kpi-s">${esc(kpis.delinquency_tier || "—")}</div></div>
    <div class="kpi"><div class="kpi-l">Counted Residency</div><div class="kpi-v">${countedRes !== null ? `${countedRes.toFixed(1)} / ${maxRes.toFixed(1)} yrs` : "—"}</div><div class="kpi-s">${(numOrNull(kpis.loa_excluded_years) || 0) > 0 ? `${Number(kpis.loa_excluded_years).toFixed(1)} yr LOA excl.` : ""}</div></div>
    <div class="kpi"><div class="kpi-l">Avg CLO Attainment</div><div class="kpi-v">${numOrNull(kpis.avg_clo_attainment_pct) !== null ? `${Number(kpis.avg_clo_attainment_pct).toFixed(1)}%` : "N/A"}</div><div class="kpi-s">${om.has_clo_data ? "Mapped outcomes" : "No CLO records"}</div></div>
  </div>
  ${loaHtml}
  ${!isLoa ? `<h2>Course-Level Performance &amp; Unit Split</h2><div class="chart-row"><div class="card">${courseSvg}</div><div class="card">${unitSvg}</div></div>` : ""}
  ${trajSvg ? `<h2>Longitudinal Trajectory (Inverted Y-Axis: 1.00 Top, 5.00 Bottom)</h2><div class="card">${trajSvg}</div>` : ""}
  ${cloSvg ? `<h2>Outcome Mastery (CLO vs Target)</h2><div class="card">${cloSvg}</div>` : ""}
  <h2>Narrative Insights &amp; Recommended Actions</h2>
  <div class="nar-grid">
    <div class="card"><h3>Strengths</h3>${renderList(nar.strengths, "None highlighted.")}</div>
    <div class="card"><h3>Areas Needing Attention</h3>${renderList(nar.attention_areas, "No risks flagged.")}</div>
    <div class="card"><h3>Recommended Next Steps</h3>${renderList(nar.recommendations, "Continue monitoring.")}</div>
  </div>
  <div class="foot">USeP College of Engineering — Academic Monitoring System${r.generated_at_pst ? " • " + esc(r.generated_at_pst) : ""}</div>
</body>
</html>`;

    const win = globalScope.open("", "_blank", "width=980,height=780");
    if (!win || !win.document) {
      toast("Pop-up blocked. Please allow pop-ups to open print preview.", "warning");
      return;
    }
    win.document.open();
    win.document.write(html);
    win.document.close();
    setTimeout(() => {
      try {
        win.focus();
        win.print();
      } catch (_) {}
    }, 220);
  }

  /* --------------------------------------------------------------------------
     Data Fetching & Public API
     -------------------------------------------------------------------------- */
  async function loadReport(studentId, termKey) {
    const sid = String(studentId || "").trim();
    if (!sid) return;
    const tk = termKey != null ? String(termKey).trim() : "";

    state.loading = true;
    state.error = "";
    hideTooltip();
    renderModal();

    try {
      const qs = new URLSearchParams();
      if (tk) qs.set("term_key", tk);
      qs.set("include_ai", "true");
      const res = await fetch(
        `/api/student-monitoring/students/${encodeURIComponent(sid)}/semester-report?${qs.toString()}`,
        {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store",
          headers: { Accept: "application/json" },
        }
      );
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        const msg = (data && (data.error || data.message)) || `Failed to load semester report (HTTP ${res.status})`;
        throw new Error(msg);
      }
      state.report = data;
      state.termKey = String(data.term_key || tk || "");
    } catch (err) {
      state.error = err && err.message ? err.message : "Unable to load Semester Storytelling Report.";
    } finally {
      state.loading = false;
      if (state.isOpen) renderModal();
    }
  }

  function open(studentId, termKey, torHint) {
    const sid = String(studentId || "").trim();
    if (!sid) {
      toast("No student selected for Semester Report.", "warning");
      return;
    }
    state.studentId = sid;
    state.termKey = termKey != null ? String(termKey).trim() : "";
    state.torHint = torHint && typeof torHint === "object" ? torHint : null;
    state.report = null;
    state.error = "";
    state.exportingPdf = false;
    state.isOpen = true;

    ensureOverlay();
    loadReport(sid, state.termKey);
  }

  function refresh(nextTermKey) {
    if (!state.isOpen || !state.studentId) return;
    if (nextTermKey !== undefined && nextTermKey !== null) {
      state.termKey = String(nextTermKey).trim();
    }
    loadReport(state.studentId, state.termKey);
  }

  function close() {
    hideTooltip();
    removeTooltip();
    stopThemeObserver();
    if (state.overlayEl && state.overlayEl.parentNode) {
      state.overlayEl.parentNode.removeChild(state.overlayEl);
    }
    state.overlayEl = null;
    state.isOpen = false;
    state.loading = false;
    state.exportingPdf = false;
    state.error = "";
    state.report = null;
    state.torHint = null;
    unlockBodyScroll();
    unbindGlobalListeners();
  }

  const api = {
    open,
    close,
    refresh,
    exportPdf,
    printReport,
  };

  if (typeof window !== "undefined") {
    window.SemesterStoryReport = api;
  }
  if (globalScope && typeof globalScope === "object") {
    globalScope.SemesterStoryReport = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
