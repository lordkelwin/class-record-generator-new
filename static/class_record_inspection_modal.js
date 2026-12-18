/* ==========================================================================
   USeP College of Engineering — Mandatory Class Record Bundled Preview
   & Conditional Sign-Off Modal (#classRecordInspectionModal)
   Full Light Mode & Night Mode ([data-theme="dark"]) support.
   Consumes:
     GET  /api/courses/<course_id>/class-record/inspection
     POST /api/courses/<course_id>/class-record/sign
   Exposes:
     window.ClassRecordInspectionModal = { open, close, switchTab, ... }
   ========================================================================== */
(function (globalScope) {
  "use strict";

  const MODAL_ID = "classRecordInspectionModal";
  const STYLE_TAG_ID = "classRecordInspectionModalStyles";

  const TRANSMUTED_ORDER = [
    "1.00", "1.25", "1.50", "1.75", "2.00",
    "2.25", "2.50", "2.75", "3.00", "5.00",
    "INC", "DRP", "UW"
  ];

  const _state = {
    isOpen: false,
    courseId: null,
    activeTab: "class_record", // "class_record" | "clo_report" | "cdio_iga" | "cqi_plan" | "evidence"
    loading: false,
    loadError: "",
    packet: null,
    inspectedAt: "",
    confirmed: false,
    submitting: false,
    sigMode: "saved", // "saved" | "canvas"
    uploadedSigData: "",
    canvasObj: null,
    canvasCtx: null,
    isDrawing: false,
    hasDrawn: false,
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
    } else if (typeof globalScope.alert === "function") {
      globalScope.alert(msg);
    }
  }

  function fmtPst(isoStr) {
    if (!isoStr) return "—";
    if (typeof globalScope.formatWorkflowTimestamp === "function") {
      return globalScope.formatWorkflowTimestamp(isoStr);
    }
    try {
      const d = new Date(isoStr);
      if (isNaN(d.getTime())) return String(isoStr);
      return (
        d.toLocaleString("en-US", {
          timeZone: "Asia/Manila",
          month: "short",
          day: "numeric",
          year: "numeric",
          hour: "2-digit",
          minute: "2-digit",
          hour12: true,
        }) + " PST"
      );
    } catch (_) {
      return String(isoStr);
    }
  }

  function nowPstIso() {
    try {
      const now = new Date();
      const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: "Asia/Manila",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }).formatToParts(now);
      const map = {};
      parts.forEach(p => {
        if (p.type !== "literal") map[p.type] = p.value;
      });
      const hh = map.hour === "24" ? "00" : map.hour;
      return `${map.year}-${map.month}-${map.day}T${hh}:${map.minute}:${map.second}+08:00`;
    } catch (_) {
      return new Date().toISOString();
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

  function getCurrentUser() {
    if (globalScope.__crInspectHostBridge && typeof globalScope.__crInspectHostBridge.getState === "function") {
      const st = globalScope.__crInspectHostBridge.getState();
      if (st && st.currentUser) return st.currentUser;
    }
    return globalScope.CURRENT_USER || globalScope.currentUser || null;
  }

  function fmtNum(val, dec = 2) {
    if (val === null || val === undefined || val === "") return "—";
    const n = Number(val);
    if (!Number.isFinite(n)) return esc(String(val));
    return n.toFixed(dec);
  }

  function ensureStyles() {
    const doc = getDoc();
    if (!doc || doc.getElementById(STYLE_TAG_ID)) return;
    const style = doc.createElement("style");
    style.id = STYLE_TAG_ID;
    style.textContent = `
      #${MODAL_ID} {
        position: fixed;
        inset: 0;
        z-index: 10500;
        background: rgba(15, 23, 42, 0.72);
        backdrop-filter: blur(3px);
        display: none;
        align-items: center;
        justify-content: center;
        padding: 14px;
      }
      .crim-dialog {
        width: 96vw;
        max-width: 1320px;
        height: 92vh;
        max-height: 92vh;
        background: #ffffff;
        color: #0f172a;
        border: 1px solid #cbd5e1;
        border-radius: 14px;
        box-shadow: 0 24px 60px rgba(15, 23, 42, 0.35);
        display: flex;
        flex-direction: column;
        overflow: hidden;
      }
      .crim-header {
        background: linear-gradient(135deg, #7f1d1d 0%, #1e3a8a 100%);
        color: #ffffff;
        padding: 14px 20px;
        display: flex;
        justify-content: space-between;
        align-items: flex-start;
        gap: 12px;
        flex-shrink: 0;
      }
      .crim-title {
        font-size: 1.08rem;
        font-weight: 800;
        margin: 0;
        color: #ffffff;
      }
      .crim-subtitle {
        font-size: 0.78rem;
        color: #e2e8f0;
        margin-top: 3px;
      }
      .crim-close-btn {
        background: rgba(255, 255, 255, 0.16);
        border: 1px solid rgba(255, 255, 255, 0.32);
        color: #ffffff;
        width: 32px;
        height: 32px;
        border-radius: 8px;
        font-size: 1.25rem;
        line-height: 1;
        cursor: pointer;
        flex-shrink: 0;
      }
      .crim-close-btn:hover { background: rgba(255, 255, 255, 0.28); }

      .crim-tabs {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        padding: 10px 18px;
        background: #f1f5f9;
        border-bottom: 1px solid #cbd5e1;
        flex-shrink: 0;
      }
      .crim-tab-btn {
        border: 1px solid #cbd5e1;
        background: #ffffff;
        color: #334155;
        border-radius: 8px;
        padding: 7px 13px;
        font-size: 0.80rem;
        font-weight: 700;
        cursor: pointer;
        transition: all 0.15s ease;
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }
      .crim-tab-btn:hover {
        background: #eef2ff;
        border-color: #6366f1;
        color: #1e3a8a;
      }
      .crim-tab-btn.active {
        background: #1e3a8a;
        border-color: #1e3a8a;
        color: #ffffff;
        box-shadow: 0 2px 6px rgba(30, 58, 138, 0.25);
      }

      .crim-body {
        flex: 1;
        overflow-y: auto;
        padding: 16px 20px;
        background: #f8fafc;
        display: flex;
        flex-direction: column;
        gap: 14px;
      }
      .crim-card {
        background: #ffffff;
        border: 1px solid #cbd5e1;
        border-radius: 10px;
        padding: 14px 16px;
        box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
      }
      .crim-section-title {
        font-size: 0.88rem;
        font-weight: 800;
        color: #0f172a;
        margin: 0 0 10px;
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        flex-wrap: wrap;
      }
      .crim-kpi-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(135px, 1fr));
        gap: 10px;
      }
      .crim-kpi {
        border: 1px solid #e2e8f0;
        background: #f8fafc;
        border-radius: 8px;
        padding: 10px 12px;
      }
      .crim-kpi-lbl {
        font-size: 0.70rem;
        font-weight: 800;
        text-transform: uppercase;
        color: #64748b;
      }
      .crim-kpi-val {
        font-size: 1.22rem;
        font-weight: 800;
        color: #0f172a;
        margin-top: 2px;
      }
      .crim-kpi-sub {
        font-size: 0.71rem;
        color: #475569;
      }

      .crim-table-wrap {
        overflow-x: auto;
        border: 1px solid #cbd5e1;
        border-radius: 8px;
        background: #ffffff;
      }
      .crim-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.77rem;
      }
      .crim-table th, .crim-table td {
        padding: 7px 9px;
        border-bottom: 1px solid #e2e8f0;
        border-right: 1px solid #f1f5f9;
        text-align: left;
        vertical-align: middle;
      }
      .crim-table thead th {
        background: #f1f5f9;
        color: #1e293b;
        font-weight: 800;
        position: sticky;
        top: 0;
        z-index: 2;
      }
      .crim-table tbody tr:hover { background: #f8fafc; }

      .crim-pill {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        padding: 2px 8px;
        border-radius: 999px;
        font-size: 0.70rem;
        font-weight: 800;
      }
      .crim-pill-success { background: #dcfce7; color: #166534; border: 1px solid #86efac; }
      .crim-pill-danger { background: #fee2e2; color: #991b1b; border: 1px solid #fca5a5; }
      .crim-pill-warning { background: #fef3c7; color: #92400e; border: 1px solid #fcd34d; }
      .crim-pill-info { background: #e0f2fe; color: #0369a1; border: 1px solid #7dd3fc; }
      .crim-pill-muted { background: #f1f5f9; color: #475569; border: 1px solid #cbd5e1; }

      .crim-bar-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(72px, 1fr));
        gap: 6px;
        align-items: end;
      }
      .crim-bar-col {
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: 3px;
        padding: 6px 4px;
        border-radius: 6px;
        background: #f8fafc;
        border: 1px solid #e2e8f0;
      }
      .crim-bar-track {
        width: 24px;
        height: 54px;
        background: #e2e8f0;
        border-radius: 4px;
        display: flex;
        align-items: flex-end;
        overflow: hidden;
      }
      .crim-bar-fill {
        width: 100%;
        background: #2563eb;
        border-radius: 4px 4px 0 0;
      }
      .crim-bar-fill.fail { background: #dc2626; }

      .crim-notice {
        padding: 10px 13px;
        border-radius: 8px;
        font-size: 0.79rem;
        font-weight: 600;
        border: 1px solid #bfdbfe;
        background: #eff6ff;
        color: #1e40af;
      }
      .crim-notice.warning {
        border-color: #fde68a;
        background: #fffbeb;
        color: #92400e;
      }

      /* Signatory Grid */
      .crim-sig-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
        gap: 10px;
      }
      .crim-sig-slot {
        border: 1px solid #cbd5e1;
        border-radius: 8px;
        padding: 10px 12px;
        background: #ffffff;
        display: flex;
        flex-direction: column;
        justify-content: space-between;
        gap: 6px;
      }
      .crim-sig-slot.signed {
        border-color: #86efac;
        background: #f0fdf4;
      }
      .crim-sig-slot.pending {
        border-style: dashed;
        background: #f8fafc;
      }
      .crim-sig-img-box {
        height: 52px;
        border: 1px dashed #cbd5e1;
        border-radius: 6px;
        background: #ffffff;
        display: flex;
        align-items: center;
        justify-content: center;
        overflow: hidden;
      }
      .crim-sig-img-box img {
        max-height: 46px;
        max-width: 100%;
        object-fit: contain;
      }

      /* Sticky Footer */
      .crim-footer {
        background: #ffffff;
        border-top: 2px solid #cbd5e1;
        padding: 12px 20px;
        flex-shrink: 0;
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      .crim-footer-top {
        display: grid;
        grid-template-columns: 1.5fr 1fr;
        gap: 12px;
        align-items: start;
      }
      @media (max-width: 820px) {
        .crim-footer-top { grid-template-columns: 1fr; }
      }
      .crim-textarea {
        width: 100%;
        border: 1px solid #cbd5e1;
        border-radius: 7px;
        padding: 7px 10px;
        font-size: 0.79rem;
        background: #ffffff;
        color: #0f172a;
        box-sizing: border-box;
        resize: vertical;
      }
      .crim-sig-pad-wrap {
        border: 1px solid #cbd5e1;
        border-radius: 8px;
        padding: 8px 10px;
        background: #f8fafc;
      }
      .crim-footer-bottom {
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-wrap: wrap;
        gap: 10px;
      }
      .crim-confirm-label {
        display: inline-flex;
        align-items: center;
        gap: 8px;
        font-size: 0.81rem;
        font-weight: 800;
        color: #0f172a;
        cursor: pointer;
        background: #fefce8;
        border: 1px solid #fde047;
        padding: 6px 11px;
        border-radius: 8px;
      }
      .crim-btn {
        border: 1px solid #cbd5e1;
        background: #ffffff;
        color: #1e293b;
        border-radius: 7px;
        padding: 7px 14px;
        font-size: 0.80rem;
        font-weight: 700;
        cursor: pointer;
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }
      .crim-btn:hover:not(:disabled) { background: #f1f5f9; }
      .crim-btn:disabled { opacity: 0.52; cursor: not-allowed; }
      .crim-btn-return {
        background: #fef2f2;
        border-color: #f87171;
        color: #b91c1c;
      }
      .crim-btn-return:hover:not(:disabled) { background: #fee2e2; }
      .crim-btn-approve {
        background: #16a34a;
        border-color: #15803d;
        color: #ffffff;
      }
      .crim-btn-approve:hover:not(:disabled) { background: #15803d; }

      /* ================================================================
         NIGHT MODE ([data-theme="dark"]) OVERRIDES
         Tokens: #0F172A, #1E293B, #273549, #334155, #F8FAFC, #CBD5E1
         ================================================================ */
      [data-theme="dark"] .crim-dialog {
        background: #1E293B;
        color: #F8FAFC;
        border-color: #334155;
      }
      [data-theme="dark"] .crim-tabs {
        background: #0F172A;
        border-bottom-color: #334155;
      }
      [data-theme="dark"] .crim-tab-btn {
        background: #1E293B;
        border-color: #334155;
        color: #CBD5E1;
      }
      [data-theme="dark"] .crim-tab-btn:hover {
        background: #273549;
        color: #F8FAFC;
      }
      [data-theme="dark"] .crim-tab-btn.active {
        background: #2563eb;
        border-color: #3b82f6;
        color: #F8FAFC;
      }
      [data-theme="dark"] .crim-body {
        background: #0F172A;
      }
      [data-theme="dark"] .crim-card {
        background: #1E293B;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .crim-section-title,
      [data-theme="dark"] .crim-kpi-val {
        color: #F8FAFC;
      }
      [data-theme="dark"] .crim-kpi {
        background: #273549;
        border-color: #334155;
      }
      [data-theme="dark"] .crim-kpi-lbl,
      [data-theme="dark"] .crim-kpi-sub {
        color: #CBD5E1;
      }
      [data-theme="dark"] .crim-table-wrap {
        background: #1E293B;
        border-color: #334155;
      }
      [data-theme="dark"] .crim-table th,
      [data-theme="dark"] .crim-table td {
        border-bottom-color: #334155;
        border-right-color: #273549;
        color: #F8FAFC;
      }
      [data-theme="dark"] .crim-table thead th {
        background: #273549;
        color: #F8FAFC;
      }
      [data-theme="dark"] .crim-table tbody tr:hover {
        background: #273549;
      }
      [data-theme="dark"] .crim-bar-col {
        background: #273549;
        border-color: #334155;
      }
      [data-theme="dark"] .crim-bar-track {
        background: #0F172A;
      }
      [data-theme="dark"] .crim-notice {
        background: rgba(30, 58, 138, 0.35);
        border-color: #3b82f6;
        color: #bfdbfe;
      }
      [data-theme="dark"] .crim-notice.warning {
        background: rgba(146, 64, 14, 0.3);
        border-color: #f59e0b;
        color: #fde68a;
      }
      [data-theme="dark"] .crim-pill-success { background: rgba(16, 185, 129, 0.22); color: #6ee7b7; border-color: rgba(52, 211, 153, 0.45); }
      [data-theme="dark"] .crim-pill-danger { background: rgba(239, 68, 68, 0.22); color: #fca5a5; border-color: rgba(248, 113, 113, 0.45); }
      [data-theme="dark"] .crim-pill-warning { background: rgba(245, 158, 11, 0.22); color: #fcd34d; border-color: rgba(251, 191, 36, 0.45); }
      [data-theme="dark"] .crim-pill-info { background: rgba(14, 165, 233, 0.22); color: #7dd3fc; border-color: rgba(56, 189, 248, 0.45); }
      [data-theme="dark"] .crim-pill-muted { background: #273549; color: #CBD5E1; border-color: #334155; }
      [data-theme="dark"] .crim-sig-slot {
        background: #273549;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .crim-sig-slot.signed {
        background: rgba(16, 185, 129, 0.16);
        border-color: #10b981;
      }
      [data-theme="dark"] .crim-sig-slot.pending {
        background: #0F172A;
        border-color: #475569;
      }
      [data-theme="dark"] .crim-sig-img-box {
        background: #F8FAFC;
        border-color: #475569;
      }
      [data-theme="dark"] .crim-footer {
        background: #1E293B;
        border-top-color: #334155;
      }
      [data-theme="dark"] .crim-textarea {
        background: #0F172A;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .crim-sig-pad-wrap {
        background: #273549;
        border-color: #334155;
        color: #CBD5E1;
      }
      [data-theme="dark"] .crim-confirm-label {
        background: rgba(234, 179, 8, 0.16);
        border-color: rgba(250, 204, 21, 0.45);
        color: #fef08a;
      }
      [data-theme="dark"] .crim-btn {
        background: #273549;
        border-color: #334155;
        color: #F8FAFC;
      }
      [data-theme="dark"] .crim-btn:hover:not(:disabled) { background: #334155; }
      [data-theme="dark"] .crim-btn-return {
        background: rgba(220, 38, 38, 0.25);
        border-color: #ef4444;
        color: #fecaca;
      }
      [data-theme="dark"] .crim-btn-approve {
        background: #16a34a;
        border-color: #22c55e;
        color: #F8FAFC;
      }
    `;
    doc.head.appendChild(style);
  }

  function ensureModalElement() {
    const doc = getDoc();
    if (!doc) return null;
    let modal = doc.getElementById(MODAL_ID);
    if (!modal) {
      modal = doc.createElement("div");
      modal.id = MODAL_ID;
      modal.setAttribute("role", "dialog");
      modal.setAttribute("aria-modal", "true");
      modal.addEventListener("click", (ev) => {
        if (ev.target === modal) close();
      });
      doc.body.appendChild(modal);
    }
    return modal;
  }

  async function open(courseId) {
    const cid = courseId || (globalScope.currentCourseId || "");
    if (!cid) {
      toast("No course selected for Class Record inspection.", "warning");
      return;
    }
    ensureStyles();
    const modal = ensureModalElement();
    if (!modal) return;

    _state.isOpen = true;
    _state.courseId = cid;
    _state.activeTab = "class_record";
    _state.loading = true;
    _state.loadError = "";
    _state.packet = null;
    _state.confirmed = false;
    _state.submitting = false;
    _state.hasDrawn = false;

    const u = getCurrentUser();
    const savedSig = (u && u.signature_data) || "";
    _state.uploadedSigData = savedSig;
    _state.sigMode = savedSig ? "saved" : "canvas";

    modal.style.display = "flex";
    renderModal();

    try {
      const res = await fetch(`/api/courses/${encodeURIComponent(cid)}/class-record/inspection`, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && data.error) || `HTTP ${res.status} loading Class Record inspection packet`);
      }
      _state.packet = data;
      _state.inspectedAt = data.inspected_at_server || nowPstIso();
    } catch (err) {
      _state.loadError = err.message || "Failed to load Class Record inspection packet.";
    } finally {
      _state.loading = false;
      if (_state.isOpen) {
        renderModal();
      }
    }
  }

  function close() {
    const doc = getDoc();
    if (doc) {
      const modal = doc.getElementById(MODAL_ID);
      if (modal) modal.style.display = "none";
    }
    _state.isOpen = false;
    _state.courseId = null;
    _state.packet = null;
    _state.confirmed = false;
    _state.submitting = false;
  }

  function switchTab(tabKey) {
    _state.activeTab = tabKey || "class_record";
    renderModalBodyAndTabs();
  }

  function extractAssessmentColumns(cr) {
    const cols = [];
    const seen = new Set();
    const cats = Array.isArray(cr.categories) ? cr.categories : [];
    cats.forEach(cat => {
      const items = Array.isArray(cat.items) ? cat.items : [];
      items.forEach(it => {
        const id = String(it.id || it.item_id || "").trim();
        if (id && !seen.has(id)) {
          seen.add(id);
          cols.push({
            id: id,
            label: it.name || it.label || id,
            max_score: it.max_score || "",
            category: cat.name || "",
          });
        }
      });
    });
    if (cols.length === 0 && Array.isArray(cr.items)) {
      cr.items.forEach(it => {
        const id = String(it.id || it.item_id || "").trim();
        if (id && !seen.has(id)) {
          seen.add(id);
          cols.push({ id, label: it.name || id, max_score: it.max_score || "", category: it.category || "" });
        }
      });
    }
    return cols;
  }

  function formatRawScoreCell(student, colId) {
    const scores = (student && student.scores) || {};
    if (scores[colId] !== undefined && scores[colId] !== null && scores[colId] !== "") {
      return esc(scores[colId]);
    }
    // Check CLO-split keys like itemId__CLO1
    const splitKeys = Object.keys(scores).filter(k => k.startsWith(colId + "__") || k.startsWith(colId + "_"));
    if (splitKeys.length) {
      const sum = splitKeys.reduce((acc, k) => {
        const v = Number(scores[k]);
        return Number.isFinite(v) ? acc + v : acc;
      }, 0);
      return esc(Number.isInteger(sum) ? sum : sum.toFixed(1));
    }
    return "—";
  }

  function renderTabClassRecord(packet) {
    const cr = packet.class_record || {};
    const students = Array.isArray(cr.students) ? cr.students : [];
    const summary = cr.grade_outcomes_summary || {};
    const breakdown = cr.transmuted_breakdown || {};
    const cols = extractAssessmentColumns(cr);

    const total = Number(summary.total != null ? summary.total : students.length);
    const passed = Number(summary.passed || 0);
    const failed = Number(summary.failed || 0);
    const dropped = Number(summary.dropped || 0);
    const incomplete = Number(summary.incomplete || 0);

    // Normalize transmuted_breakdown (object map or array of {grade, count, pct})
    const tbMap = {};
    if (Array.isArray(breakdown)) {
      breakdown.forEach(entry => {
        const g = String(entry.grade || entry.label || "").trim();
        if (g) tbMap[g] = Number(entry.count || 0);
      });
    } else if (breakdown && typeof breakdown === "object") {
      Object.keys(breakdown).forEach(k => {
        const v = breakdown[k];
        tbMap[k] = (v && typeof v === "object") ? Number(v.count || 0) : Number(v || 0);
      });
    }
    const maxTb = Math.max(1, ...TRANSMUTED_ORDER.map(g => tbMap[g] || 0));

    return `
      <div class="crim-card">
        <div class="crim-section-title">
          <span>📈 Grade Outcomes Summary</span>
          <span style="font-size:0.75rem; opacity:0.8;">${total} Enrolled Student(s)</span>
        </div>
        <div class="crim-kpi-grid">
          <div class="crim-kpi"><div class="crim-kpi-lbl">Total Students</div><div class="crim-kpi-val">${total}</div></div>
          <div class="crim-kpi"><div class="crim-kpi-lbl">Passed</div><div class="crim-kpi-val" style="color:#16a34a;">${passed}</div><div class="crim-kpi-sub">${total ? ((passed / total) * 100).toFixed(1) : "0.0"}%</div></div>
          <div class="crim-kpi"><div class="crim-kpi-lbl">Failed</div><div class="crim-kpi-val" style="color:#dc2626;">${failed}</div><div class="crim-kpi-sub">${total ? ((failed / total) * 100).toFixed(1) : "0.0"}%</div></div>
          <div class="crim-kpi"><div class="crim-kpi-lbl">Dropped (DRP)</div><div class="crim-kpi-val" style="color:#d97706;">${dropped}</div><div class="crim-kpi-sub">${total ? ((dropped / total) * 100).toFixed(1) : "0.0"}%</div></div>
          <div class="crim-kpi"><div class="crim-kpi-lbl">Incomplete (INC)</div><div class="crim-kpi-val" style="color:#6366f1;">${incomplete}</div><div class="crim-kpi-sub">${total ? ((incomplete / total) * 100).toFixed(1) : "0.0"}%</div></div>
        </div>
      </div>

      <div class="crim-card">
        <div class="crim-section-title"><span>📊 Transmuted Grade Breakdown</span></div>
        <div class="crim-bar-grid">
          ${TRANSMUTED_ORDER.map(g => {
            const cnt = tbMap[g] || 0;
            const hPct = Math.round((cnt / maxTb) * 100);
            const isFail = g === "5.00" || g === "UW";
            return `
              <div class="crim-bar-col">
                <div style="font-size:0.74rem; font-weight:800;">${cnt}</div>
                <div class="crim-bar-track">
                  <div class="crim-bar-fill ${isFail ? "fail" : ""}" style="height:${hPct}%;"></div>
                </div>
                <div style="font-size:0.71rem; font-weight:700;">${esc(g)}</div>
              </div>
            `;
          }).join("")}
        </div>
      </div>

      <div class="crim-card">
        <div class="crim-section-title">
          <span>📋 Consolidated Class Record Roster (${students.length})</span>
          <span style="font-size:0.73rem; opacity:0.75;">Includes raw scores, Midterm, Final, AFG, AFG (Final, Rounded), Transmuted Grade &amp; Remarks</span>
        </div>
        <div class="crim-table-wrap">
          <table class="crim-table">
            <thead>
              <tr>
                <th>#</th>
                <th>ID #</th>
                <th style="min-width:170px;">Name</th>
                ${cols.map(c => `<th title="${esc(c.category ? c.category + " — " + c.label : c.label)}">${esc(c.label)}${c.max_score ? `<br/><small>/${esc(c.max_score)}</small>` : ""}</th>`).join("")}
                <th>Midterm Grade</th>
                <th>Final Grade</th>
                <th>AFG</th>
                <th>AFG (Final, Rounded)</th>
                <th>Transmuted Grade</th>
                <th>Remarks</th>
              </tr>
            </thead>
            <tbody>
              ${students.length === 0 ? `<tr><td colspan="${9 + cols.length}" style="text-align:center; padding:18px;">No student records encoded yet.</td></tr>` : students.map((st, idx) => {
                const rem = String(st.remarks || "").trim();
                const remLow = rem.toLowerCase();
                let pillCls = "crim-pill-muted";
                if (remLow.includes("pass")) pillCls = "crim-pill-success";
                else if (remLow.includes("fail")) pillCls = "crim-pill-danger";
                else if (remLow.includes("drop") || remLow.includes("inc")) pillCls = "crim-pill-warning";
                const afgRounded = st.afg_rounded != null ? st.afg_rounded : (st.afg_final_rounded != null ? st.afg_final_rounded : (st.afg != null ? Math.round(Number(st.afg)) : ""));
                return `
                  <tr>
                    <td>${idx + 1}</td>
                    <td><strong>${esc(st.student_id || "—")}</strong></td>
                    <td>${esc(st.name || st.full_name || "—")}</td>
                    ${cols.map(c => `<td style="text-align:center;">${formatRawScoreCell(st, c.id)}</td>`).join("")}
                    <td style="text-align:center;">${fmtNum(st.midterm_grade)}</td>
                    <td style="text-align:center;">${fmtNum(st.final_grade)}</td>
                    <td style="text-align:center;">${fmtNum(st.afg)}</td>
                    <td style="text-align:center; font-weight:800;">${afgRounded !== "" && afgRounded != null ? esc(afgRounded) : "—"}</td>
                    <td style="text-align:center; font-weight:800;">${esc(st.transmuted_grade || "—")}</td>
                    <td><span class="crim-pill ${pillCls}">${esc(rem || "—")}</span></td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderTabCloReport(packet) {
    const cloRep = packet.clo_report || {};
    const metrics = cloRep.clo_metrics || {};
    const outcomes = Array.isArray(metrics.outcomes) ? metrics.outcomes : (Array.isArray(cloRep.outcomes) ? cloRep.outcomes : []);
    const remByClo = cloRep.remarks_by_clo || {};
    const actNeeded = cloRep.actions_needed_by_clo || {};
    const actTaken = cloRep.action_taken_by_clo || {};
    const cloWf = cloRep.clo_report_workflow || {};
    const phApproved = Boolean(cloRep.program_head_approved || cloWf.status === "approved");
    const overall = cloRep.overall_weighted || {};

    return `
      ${!phApproved ? `
        <div class="crim-notice warning">
          ℹ️ <strong>Program Head CLO Signature Gate:</strong> The Program Head CLO Report signature remains <strong>blank / unapproved</strong> until the CLO Report (FM-USeP-MID-10) is officially reviewed and approved in Step 9.
        </div>
      ` : `
        <div class="crim-notice">
          ✅ CLO Report officially approved${cloWf.approved_by_name ? ` by <strong>${esc(cloWf.approved_by_name)}</strong>` : ""}${cloWf.approved_at ? ` (${esc(fmtPst(cloWf.approved_at))})` : ""}.
        </div>
      `}

      <div class="crim-card">
        <div class="crim-section-title">
          <span>🎯 Course Learning Outcomes (CLO) Attainment Summary</span>
          ${overall && overall.attainment_rate_pct != null ? `<span class="crim-pill crim-pill-info">Overall Attainment: ${fmtNum(overall.attainment_rate_pct, 1)}%</span>` : ""}
        </div>
        <div class="crim-table-wrap">
          <table class="crim-table">
            <thead>
              <tr>
                <th>CLO</th>
                <th style="min-width:200px;">Description</th>
                <th>Target %</th>
                <th>Actual %</th>
                <th>Status</th>
                <th style="min-width:140px;">Remarks</th>
                <th style="min-width:140px;">Actions Needed</th>
                <th style="min-width:140px;">Action Taken</th>
              </tr>
            </thead>
            <tbody>
              ${outcomes.length === 0 ? `<tr><td colspan="8" style="text-align:center; padding:16px;">No aligned CLOs found.</td></tr>` : outcomes.map(co => {
                const coId = String(co.co_id || co.code || co.id || "").trim();
                const target = co.target_class_pass_pct != null ? co.target_class_pass_pct : (co.target_pct != null ? co.target_pct : (co.target_score_pct || 75));
                const actual = co.attainment_rate_pct != null ? co.attainment_rate_pct : (co.actual_pct != null ? co.actual_pct : co.avg_score);
                const attained = co.attained !== undefined ? Boolean(co.attained) : (Number(actual) >= Number(target));
                const statusText = co.status || (actual == null ? "No Data" : (attained ? "Attained" : "Not Attained"));
                const pillCls = statusText === "No Data" ? "crim-pill-muted" : (attained ? "crim-pill-success" : "crim-pill-danger");

                const rText = remByClo[coId] || co.remarks || "—";
                const anText = actNeeded[coId] || co.actions_needed || "—";
                const atText = actTaken[coId] || co.action_taken || "—";
                return `
                  <tr>
                    <td><strong>${esc(coId)}</strong></td>
                    <td>${esc(co.description || co.statement || "")}</td>
                    <td style="text-align:center;">${fmtNum(target, 1)}%</td>
                    <td style="text-align:center; font-weight:800;">${actual != null ? fmtNum(actual, 1) + "%" : "—"}</td>
                    <td><span class="crim-pill ${pillCls}">${esc(statusText)}</span></td>
                    <td>${esc(rText)}</td>
                    <td>${esc(anText)}</td>
                    <td>${esc(atText)}</td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
        ${cloRep.general_remarks ? `
          <div style="margin-top:10px; font-size:0.79rem;">
            <strong>General Remarks:</strong> ${esc(cloRep.general_remarks)}
          </div>
        ` : ""}
      </div>
    `;
  }

  function renderTabCdioIga(packet) {
    const rep = packet.cdio_iga_report || {};
    const summ = rep.summary || {};
    const igas = Array.isArray(rep.iga_results) ? rep.iga_results : [];
    const cdioStds = Array.isArray(rep.cdio_results) ? rep.cdio_results : [];

    return `
      <div class="crim-card">
        <div class="crim-section-title"><span>🧭 CDIO &amp; USeP IGA Attainment Overview</span></div>
        <div class="crim-kpi-grid">
          <div class="crim-kpi"><div class="crim-kpi-lbl">IGA Avg Attainment</div><div class="crim-kpi-val">${fmtNum(summ.iga_avg_attainment_pct, 1)}%</div><div class="crim-kpi-sub">${summ.iga_met_count || 0} / ${summ.iga_mapped_count || igas.length} Met</div></div>
          <div class="crim-kpi"><div class="crim-kpi-lbl">CDIO Avg Attainment</div><div class="crim-kpi-val">${fmtNum(summ.cdio_avg_attainment_pct, 1)}%</div><div class="crim-kpi-sub">${summ.cdio_met_count || 0} / ${summ.cdio_mapped_count || cdioStds.length} Met</div></div>
          <div class="crim-kpi"><div class="crim-kpi-lbl">Evaluated Students</div><div class="crim-kpi-val">${summ.student_count || 0}</div></div>
        </div>
      </div>

      <div class="crim-card">
        <div class="crim-section-title"><span>🌟 Institutional Graduate Attributes (IGA1–IGA5)</span></div>
        <div class="crim-table-wrap">
          <table class="crim-table">
            <thead>
              <tr>
                <th>IGA</th>
                <th>Title</th>
                <th>Aligned CLOs</th>
                <th>Target %</th>
                <th>Actual Attainment</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              ${igas.length === 0 ? `<tr><td colspan="6" style="text-align:center; padding:14px;">No IGA metrics computed.</td></tr>` : igas.map(g => {
                const pct = Number(g.attainment_rate_pct || 0);
                const cls = g.status === "Met" ? "crim-pill-success" : (g.status === "Not Met" ? "crim-pill-danger" : "crim-pill-muted");
                return `
                  <tr>
                    <td><strong>${esc(g.code)}</strong></td>
                    <td>${esc(g.title || g.short_label || "")}</td>
                    <td>${esc((g.aligned_clos || []).join(", ") || "—")}</td>
                    <td style="text-align:center;">${fmtNum(g.target_class_pass_pct, 1)}%</td>
                    <td style="min-width:140px;">
                      <div style="display:flex; align-items:center; gap:8px;">
                        <div style="flex:1; height:7px; background:#e2e8f0; border-radius:999px; overflow:hidden;">
                          <div style="width:${Math.min(100, Math.max(0, pct))}%; height:100%; background:${g.status === "Not Met" ? "#dc2626" : "#2563eb"};"></div>
                        </div>
                        <strong style="font-size:0.75rem;">${fmtNum(pct, 1)}%</strong>
                      </div>
                    </td>
                    <td><span class="crim-pill ${cls}">${esc(g.status || "No Data")}</span></td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>

      <div class="crim-card">
        <div class="crim-section-title"><span>⚙️ CDIO Syllabus 3.0 Standards</span></div>
        <div class="crim-table-wrap">
          <table class="crim-table">
            <thead>
              <tr>
                <th>CDIO</th>
                <th>Standard</th>
                <th>Aligned CLOs</th>
                <th>Target %</th>
                <th>Actual Attainment</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              ${cdioStds.length === 0 ? `<tr><td colspan="6" style="text-align:center; padding:14px;">No CDIO standards mapped.</td></tr>` : cdioStds.map(c => {
                const pct = Number(c.attainment_rate_pct || 0);
                const cls = c.status === "Met" ? "crim-pill-success" : (c.status === "Not Met" ? "crim-pill-danger" : "crim-pill-muted");
                return `
                  <tr>
                    <td><strong>${esc(c.code)}</strong></td>
                    <td>${esc(c.title || "")}</td>
                    <td>${esc((c.aligned_clos || []).join(", ") || "—")}</td>
                    <td style="text-align:center;">${fmtNum(c.target_class_pass_pct, 1)}%</td>
                    <td style="min-width:140px;">
                      <div style="display:flex; align-items:center; gap:8px;">
                        <div style="flex:1; height:7px; background:#e2e8f0; border-radius:999px; overflow:hidden;">
                          <div style="width:${Math.min(100, Math.max(0, pct))}%; height:100%; background:${c.status === "Not Met" ? "#dc2626" : "#059669"};"></div>
                        </div>
                        <strong style="font-size:0.75rem;">${fmtNum(pct, 1)}%</strong>
                      </div>
                    </td>
                    <td><span class="crim-pill ${cls}">${esc(c.status || "No Data")}</span></td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderTabCqiPlan(packet) {
    const cqi = packet.cqi_plan || {};
    const isPrepared = Boolean(cqi.is_prepared || cqi.action_plan || cqi.areas_for_improvement || cqi.key_strengths);
    const statusLbl = cqi.status_label || (isPrepared ? (cqi.status || "Prepared") : "Pending / Not Yet Prepared");

    return `
      <div class="crim-card">
        <div class="crim-section-title">
          <span>🔁 Continuous Quality Improvement (CQI) Plan</span>
          <span class="crim-pill ${isPrepared ? "crim-pill-success" : "crim-pill-warning"}">${esc(statusLbl)}</span>
        </div>
        ${!isPrepared ? `
          <div class="crim-notice warning">
            ⏳ <strong>Pending / Not Yet Prepared:</strong> No formal CQI Plan has been finalized or attached for this cycle yet. This does not block Class Record inspection.
          </div>
        ` : `
          <div style="display:grid; gap:10px; font-size:0.81rem;">
            ${cqi.date_of_evaluation ? `<div><strong>Date of Evaluation:</strong> ${esc(cqi.date_of_evaluation)}</div>` : ""}
            <div>
              <strong>Key Strengths:</strong>
              <div style="margin-top:4px; padding:8px 10px; border-radius:6px; border:1px solid #cbd5e1;">${esc(cqi.key_strengths || "—")}</div>
            </div>
            <div>
              <strong>Areas for Improvement:</strong>
              <div style="margin-top:4px; padding:8px 10px; border-radius:6px; border:1px solid #cbd5e1;">${esc(cqi.areas_for_improvement || "—")}</div>
            </div>
            <div>
              <strong>Action Plan:</strong>
              <div style="margin-top:4px; padding:8px 10px; border-radius:6px; border:1px solid #cbd5e1;">${esc(cqi.action_plan || "—")}</div>
            </div>
          </div>
        `}
      </div>
    `;
  }

  function renderTabEvidence(packet, courseId) {
    const ev = packet.supporting_evidence || {};
    const att = ev.attendance || {};
    const attKpis = att.kpis || {};
    const attRoster = Array.isArray(att.roster) ? att.roster : [];
    const au = ev.assessment_uploads || {};
    const auStats = au.stats || {};
    const slots = Array.isArray(au.slots) ? au.slots : [];
    const unlinked = Array.isArray(au.unlinked_uploads) ? au.unlinked_uploads : [];
    const pendingSlots = Number(auStats.pending_slots || 0);

    return `
      <div class="crim-card">
        <div class="crim-section-title"><span>📅 Attendance Summary</span></div>
        <div class="crim-kpi-grid">
          <div class="crim-kpi"><div class="crim-kpi-lbl">Conducted Sessions</div><div class="crim-kpi-val">${attKpis.conducted_sessions || 0}</div></div>
          <div class="crim-kpi"><div class="crim-kpi-lbl">Make-Up Classes</div><div class="crim-kpi-val">${attKpis.make_up_classes || 0}</div></div>
          <div class="crim-kpi"><div class="crim-kpi-lbl">No-Class Days</div><div class="crim-kpi-val">${attKpis.no_class_days || 0}</div></div>
          <div class="crim-kpi"><div class="crim-kpi-lbl">Avg Attendance %</div><div class="crim-kpi-val">${fmtNum(attKpis.average_attendance_pct || 0, 1)}%</div></div>
        </div>
        ${attRoster.length > 0 ? `
          <div class="crim-table-wrap" style="margin-top:10px; max-height:210px;">
            <table class="crim-table">
              <thead><tr><th>ID #</th><th>Student</th><th>Present</th><th>Tardy</th><th>Absent</th><th>Attendance %</th></tr></thead>
              <tbody>
                ${attRoster.map(r => `
                  <tr>
                    <td>${esc(r.student_id)}</td>
                    <td>${esc(r.full_name || r.name || "")}</td>
                    <td style="text-align:center;">${r.present_count || 0}</td>
                    <td style="text-align:center;">${r.tardy_count || 0}</td>
                    <td style="text-align:center;">${r.absent_count || 0}</td>
                    <td style="text-align:center; font-weight:700;">${fmtNum(r.attendance_pct || 0, 1)}%</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div style="margin-top:8px; font-size:0.78rem; opacity:0.8;">No attendance roster records recorded.</div>`}
      </div>

      <div class="crim-card">
        <div class="crim-section-title">
          <span>📎 FA / SA Assessment Evidence Uploads</span>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <span class="crim-pill crim-pill-info">${auStats.uploaded_slots || 0} / ${auStats.total_slots || slots.length} Slots Uploaded (${auStats.total_files || 0} files)</span>
            ${pendingSlots > 0 ? `<span class="crim-pill crim-pill-warning">⚠️ ${pendingSlots} Missing Upload(s) (Non-Blocking)</span>` : `<span class="crim-pill crim-pill-success">✅ All Slots Evidenced</span>`}
          </div>
        </div>
        <div class="crim-table-wrap">
          <table class="crim-table">
            <thead>
              <tr>
                <th>Assessment</th>
                <th>Term / Type</th>
                <th>Aligned CLOs</th>
                <th>Uploaded Evidence Files</th>
              </tr>
            </thead>
            <tbody>
              ${slots.length === 0 ? `<tr><td colspan="4" style="text-align:center; padding:14px;">No declared FA/SA assessment slots found.</td></tr>` : slots.map(sl => {
                const files = Array.isArray(sl.uploads) ? sl.uploads : (Array.isArray(sl.files) ? sl.files : []);
                return `
                  <tr>
                    <td><strong>${esc(sl.label || sl.name || sl.assessment_key || "")}</strong></td>
                    <td>${esc(sl.term || "")} &bull; ${esc(sl.assessment_type || "FA")}</td>
                    <td>${esc((sl.aligned_clos || []).join(", ") || "—")}</td>
                    <td>
                      ${files.length === 0 ? `<span class="crim-pill crim-pill-warning">Missing Upload</span>` : files.map(f => {
                        const uid = f.upload_id || f.id || "";
                        const viewUrl = `/api/courses/${encodeURIComponent(courseId)}/assessment-uploads/${encodeURIComponent(uid)}/file`;
                        const dlUrl = `${viewUrl}?download=1`;
                        return `
                          <div style="display:flex; align-items:center; gap:8px; margin-bottom:3px;">
                            <span>📄 ${esc(f.filename || f.original_filename || uid)}</span>
                            <a href="${esc(viewUrl)}" target="_blank" rel="noopener noreferrer" style="font-size:0.72rem; font-weight:700;">Preview</a>
                            <a href="${esc(dlUrl)}" target="_blank" rel="noopener noreferrer" style="font-size:0.72rem; font-weight:700;">Download</a>
                          </div>
                        `;
                      }).join("")}
                    </td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
        ${unlinked.length > 0 ? `
          <div style="margin-top:10px;">
            <strong style="font-size:0.78rem;">Additional Unlinked Assessment Uploads (${unlinked.length}):</strong>
            <div style="margin-top:4px; display:flex; flex-direction:column; gap:4px; font-size:0.77rem;">
              ${unlinked.map(f => {
                const uid = f.upload_id || f.id || "";
                const viewUrl = `/api/courses/${encodeURIComponent(courseId)}/assessment-uploads/${encodeURIComponent(uid)}/file`;
                return `<div>📄 ${esc(f.filename || uid)} — <a href="${esc(viewUrl)}" target="_blank" rel="noopener noreferrer">Preview</a> &middot; <a href="${esc(viewUrl)}?download=1" target="_blank" rel="noopener noreferrer">Download</a></div>`;
              }).join("")}
            </div>
          </div>
        ` : ""}
      </div>
    `;
  }

  function renderSignatoryBlockHtml(packet) {
    const crWf = packet.class_record_workflow || {};
    const slots = Array.isArray(packet.signatory_slots) && packet.signatory_slots.length
      ? packet.signatory_slots
      : (Array.isArray(crWf.signatory_slots) ? crWf.signatory_slots : []);
    const sigs = Array.isArray(crWf.signatures) ? crWf.signatures : [];

    // Fallback construct if backend returns signatures without signatory_slots
    const resolvedSlots = slots.length ? slots : [
      { role_key: "faculty", label: "Faculty in Charge" },
      { role_key: crWf.is_owner_program_head ? "associate_dean" : "program_head", label: crWf.is_owner_program_head ? "Associate Dean" : "Program Head" },
      { role_key: "qa_head", label: "College QA Head" },
      { role_key: "dean", label: "College Dean" },
    ].map(def => {
      const match = sigs.find(s => (s.role_key || s.step) === def.role_key || (def.role_key === "faculty" && (s.role_key === "faculty_submission")));
      return {
        role_key: def.role_key,
        label: def.label,
        signed: Boolean(match),
        name: match ? (match.name || match.full_name || "") : "",
        signed_at: match ? (match.signed_at || "") : "",
        remarks: match ? (match.remarks || "") : "",
        signature_data: match ? (match.signature_data || "") : "",
      };
    });

    return `
      <div class="crim-card">
        <div class="crim-section-title">
          <span>✍️ Signatory &amp; Endorsement Block</span>
          <span style="font-size:0.72rem; opacity:0.8;">Unapproved approving body signatures remain explicitly blank</span>
        </div>
        <div class="crim-sig-grid">
          ${resolvedSlots.map(slot => {
            const isSigned = Boolean(slot.signed);
            return `
              <div class="crim-sig-slot ${isSigned ? "signed" : "pending"}">
                <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
                  <strong style="font-size:0.77rem;">${esc(slot.label || slot.role_label || slot.role_key)}</strong>
                  <span class="crim-pill ${isSigned ? "crim-pill-success" : "crim-pill-muted"}">${isSigned ? "✓ Signed" : "Blank / Pending Confirmation"}</span>
                </div>
                <div class="crim-sig-img-box">
                  ${(isSigned && slot.signature_data) ? `<img src="${esc(slot.signature_data)}" alt="Signature" />` : `<span style="font-size:0.70rem; color:#94a3b8; font-style:italic;">${isSigned ? "Electronically Sealed" : "Blank / Pending Confirmation"}</span>`}
                </div>
                <div style="font-size:0.72rem;">
                  ${isSigned ? `
                    <div><strong>${esc(slot.name || "Verified Signatory")}</strong></div>
                    <div style="opacity:0.8;">${esc(fmtPst(slot.signed_at))}</div>
                    ${slot.remarks ? `<div style="font-style:italic; margin-top:2px;">"${esc(slot.remarks)}"</div>` : ""}
                  ` : `<div style="opacity:0.75;">Awaiting official review &amp; confirmation</div>`}
                </div>
              </div>
            `;
          }).join("")}
        </div>
      </div>
    `;
  }

  function renderModalBodyAndTabs() {
    const doc = getDoc();
    if (!doc || !_state.packet) return;
    const tabsEl = doc.getElementById("crimTabsBar");
    const bodyEl = doc.getElementById("crimBodyScroll");
    if (tabsEl) {
      tabsEl.querySelectorAll(".crim-tab-btn").forEach(btn => {
        btn.classList.toggle("active", btn.getAttribute("data-tab") === _state.activeTab);
      });
    }
    if (!bodyEl) return;

    let tabHtml = "";
    if (_state.activeTab === "class_record") tabHtml = renderTabClassRecord(_state.packet);
    else if (_state.activeTab === "clo_report") tabHtml = renderTabCloReport(_state.packet);
    else if (_state.activeTab === "cdio_iga") tabHtml = renderTabCdioIga(_state.packet);
    else if (_state.activeTab === "cqi_plan") tabHtml = renderTabCqiPlan(_state.packet);
    else if (_state.activeTab === "evidence") tabHtml = renderTabEvidence(_state.packet, _state.courseId);

    bodyEl.innerHTML = tabHtml + renderSignatoryBlockHtml(_state.packet);
  }

  function initInspectCanvas() {
    const doc = getDoc();
    if (!doc) return;
    const canvas = doc.getElementById("crInspectSignCanvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    _state.canvasObj = canvas;
    _state.canvasCtx = ctx;

    const startDraw = (e) => {
      _state.isDrawing = true;
      _state.hasDrawn = true;
      ctx.beginPath();
      const rect = canvas.getBoundingClientRect();
      const clientX = e.clientX != null ? e.clientX : (e.touches && e.touches[0].clientX);
      const clientY = e.clientY != null ? e.clientY : (e.touches && e.touches[0].clientY);
      ctx.moveTo((clientX - rect.left) * (canvas.width / rect.width), (clientY - rect.top) * (canvas.height / rect.height));
    };
    const draw = (e) => {
      if (!_state.isDrawing) return;
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const clientX = e.clientX != null ? e.clientX : (e.touches && e.touches[0].clientX);
      const clientY = e.clientY != null ? e.clientY : (e.touches && e.touches[0].clientY);
      ctx.lineTo((clientX - rect.left) * (canvas.width / rect.width), (clientY - rect.top) * (canvas.height / rect.height));
      ctx.strokeStyle = "#1e3a8a";
      ctx.lineWidth = 2.2;
      ctx.lineCap = "round";
      ctx.stroke();
    };
    const stopDraw = () => { _state.isDrawing = false; };

    canvas.onmousedown = startDraw;
    canvas.onmousemove = draw;
    canvas.onmouseup = stopDraw;
    canvas.onmouseleave = stopDraw;
    canvas.ontouchstart = startDraw;
    canvas.ontouchmove = draw;
    canvas.ontouchend = stopDraw;
  }

  function clearCanvas() {
    if (_state.canvasObj && _state.canvasCtx) {
      _state.canvasCtx.clearRect(0, 0, _state.canvasObj.width, _state.canvasObj.height);
    }
    _state.hasDrawn = false;
    _state.uploadedSigData = "";
  }

  function switchSigMode(mode) {
    _state.sigMode = mode === "canvas" ? "canvas" : "saved";
    renderFooterSignatureArea();
  }

  function handleSigUpload(input) {
    if (!input || !input.files || !input.files[0]) return;
    const reader = new FileReader();
    reader.onload = function (ev) {
      _state.uploadedSigData = ev.target.result || "";
      _state.sigMode = "saved";
      renderFooterSignatureArea();
    };
    reader.readAsDataURL(input.files[0]);
  }

  function renderFooterSignatureArea() {
    const doc = getDoc();
    if (!doc) return;
    const wrap = doc.getElementById("crInspectSigContainer");
    if (!wrap) return;

    const hasSaved = Boolean(_state.uploadedSigData);
    if (_state.sigMode === "saved" && hasSaved) {
      wrap.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
          <strong style="font-size:0.75rem;">E-Signature Preview (Loaded)</strong>
          <div style="display:flex; gap:6px;">
            <button type="button" class="crim-btn" style="padding:2px 8px; font-size:0.70rem;" onclick="ClassRecordInspectionModal.switchSigMode('canvas')">✏️ Draw</button>
            <label class="crim-btn" style="padding:2px 8px; font-size:0.70rem; margin:0; cursor:pointer;">
              Upload <input type="file" accept="image/*" style="display:none;" onchange="ClassRecordInspectionModal.handleSigUpload(this)" />
            </label>
          </div>
        </div>
        <div class="crim-sig-img-box" style="height:56px;">
          <img src="${esc(_state.uploadedSigData)}" alt="User Signature" />
        </div>
      `;
    } else {
      wrap.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
          <strong style="font-size:0.75rem;">Electronic Signature Pad</strong>
          <div style="display:flex; gap:6px;">
            <button type="button" class="crim-btn" style="padding:2px 8px; font-size:0.70rem;" onclick="ClassRecordInspectionModal.clearCanvas()">Clear</button>
            <label class="crim-btn" style="padding:2px 8px; font-size:0.70rem; margin:0; cursor:pointer;">
              Upload <input type="file" accept="image/*" style="display:none;" onchange="ClassRecordInspectionModal.handleSigUpload(this)" />
            </label>
          </div>
        </div>
        <div style="border:1.5px dashed #94a3b8; border-radius:6px; background:#ffffff; overflow:hidden;">
          <canvas id="crInspectSignCanvas" width="360" height="68" style="width:100%; height:68px; display:block; cursor:crosshair; touch-action:none;"></canvas>
        </div>
      `;
      initInspectCanvas();
    }
  }

  function onConfirmCheckboxChange(checked) {
    _state.confirmed = Boolean(checked);
    const doc = getDoc();
    if (!doc) return;
    const approveBtn = doc.getElementById("btnCrInspectApprove");
    if (approveBtn) {
      approveBtn.disabled = !_state.confirmed || _state.submitting;
    }
  }

  function resolveSignatureData() {
    if (_state.sigMode === "saved" && _state.uploadedSigData) {
      return _state.uploadedSigData;
    }
    if (_state.canvasObj && _state.hasDrawn) {
      try {
        return _state.canvasObj.toDataURL("image/png");
      } catch (_) {}
    }
    const u = getCurrentUser();
    return (u && u.signature_data) || "";
  }

  async function submitDecision(decision) {
    if (!_state.courseId || _state.submitting) return;
    const doc = getDoc();
    const remEl = doc ? doc.getElementById("crInspectRemarksInput") : null;
    const remarks = remEl ? remEl.value.trim() : "";

    if (decision === "return" && !remarks) {
      toast("Please provide return remarks explaining why the Class Record is being returned for revision.", "warning");
      if (remEl) remEl.focus();
      return;
    }
    if (decision === "approve" && !_state.confirmed) {
      toast("Please check the inspection acknowledgment box before approving.", "warning");
      return;
    }

    const sigData = resolveSignatureData();
    _state.submitting = true;
    const approveBtn = doc ? doc.getElementById("btnCrInspectApprove") : null;
    const returnBtn = doc ? doc.getElementById("btnCrInspectReturn") : null;
    if (approveBtn) { approveBtn.disabled = true; if (decision === "approve") approveBtn.textContent = "⏳ Approving & Signing..."; }
    if (returnBtn) { returnBtn.disabled = true; if (decision === "return") returnBtn.textContent = "⏳ Returning..."; }

    try {
      const headers = { "Content-Type": "application/json", Accept: "application/json" };
      const csrf = getCsrfToken();
      if (csrf) headers["X-CSRF-Token"] = csrf;

      const bodyPayload = {
        decision: decision,
        remarks: remarks,
        signature_data: sigData,
      };
      if (decision === "approve") {
        bodyPayload.inspection_confirmed = true;
        bodyPayload.inspected_at = _state.inspectedAt || nowPstIso();
      }

      const res = await fetch(`/api/courses/${encodeURIComponent(_state.courseId)}/class-record/sign`, {
        method: "POST",
        credentials: "same-origin",
        headers: headers,
        body: JSON.stringify(bodyPayload),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        throw new Error((data && data.error) || `HTTP ${res.status} signing Class Record`);
      }

      const cid = _state.courseId;
      const nextWf = data.class_record_workflow || null;
      close();
      toast(data.message || (decision === "return" ? "Class record returned for grade revision." : "Class record approved & signed!"), "success");

      if (globalScope.__crInspectHostBridge && typeof globalScope.__crInspectHostBridge.applyCrWorkflowUpdate === "function") {
        globalScope.__crInspectHostBridge.applyCrWorkflowUpdate(cid, nextWf, decision);
      } else {
        if (typeof globalScope.invalidateCourseCache === "function") globalScope.invalidateCourseCache(cid);
        if (cid === globalScope.currentCourseId && nextWf) {
          globalScope.currentClassRecordWorkflow = nextWf;
          if (typeof globalScope.renderClassRecordWorkflowBar === "function") globalScope.renderClassRecordWorkflowBar();
          if (typeof globalScope.checkClassRecordLock === "function") globalScope.checkClassRecordLock();
          if (typeof globalScope.renderLiveGradebookAndReports === "function") globalScope.renderLiveGradebookAndReports();
        }
        if (typeof globalScope.loadApprovalRequests === "function") globalScope.loadApprovalRequests(true);
      }
    } catch (err) {
      toast(err.message || "Error signing Class Record.", "error");
      _state.submitting = false;
      if (approveBtn) {
        approveBtn.disabled = !_state.confirmed;
        approveBtn.textContent = "✅ Confirm Approve & Sign Class Record";
      }
      if (returnBtn) {
        returnBtn.disabled = false;
        returnBtn.textContent = "↩️ Return for Revision";
      }
    }
  }

  function renderModal() {
    const doc = getDoc();
    if (!doc) return;
    const modal = doc.getElementById(MODAL_ID);
    if (!modal) return;

    if (_state.loading) {
      modal.innerHTML = `
        <div class="crim-dialog" style="height:auto; max-width:540px;">
          <div class="crim-header">
            <div>
              <div class="crim-title">🔍 Loading Class Record Inspection Packet...</div>
              <div class="crim-subtitle">Bundling Consolidated Grades, CLO, CDIO/IGA, CQI, and Evidence</div>
            </div>
            <button type="button" class="crim-close-btn" onclick="ClassRecordInspectionModal.close()">&times;</button>
          </div>
          <div style="padding:34px 24px; text-align:center; font-size:0.9rem; font-weight:700;">
            ⏳ Fetching official bundled preview packet...
          </div>
        </div>
      `;
      return;
    }

    if (_state.loadError || !_state.packet) {
      modal.innerHTML = `
        <div class="crim-dialog" style="height:auto; max-width:540px;">
          <div class="crim-header">
            <div>
              <div class="crim-title">⚠️ Unable to Open Class Record Inspection</div>
            </div>
            <button type="button" class="crim-close-btn" onclick="ClassRecordInspectionModal.close()">&times;</button>
          </div>
          <div style="padding:22px;">
            <div class="crim-notice warning">${esc(_state.loadError || "Packet unavailable.")}</div>
            <div style="display:flex; justify-content:flex-end; gap:8px; margin-top:16px;">
              <button type="button" class="crim-btn" onclick="ClassRecordInspectionModal.close()">Close</button>
              <button type="button" class="crim-btn crim-btn-approve" onclick="ClassRecordInspectionModal.open('${esc(_state.courseId || "")}')">Retry</button>
            </div>
          </div>
        </div>
      `;
      return;
    }

    const packet = _state.packet;
    const cr = packet.class_record || {};
    const crWf = packet.class_record_workflow || {};
    const canSign = crWf.can_sign !== false;

    modal.innerHTML = `
      <div class="crim-dialog">
        <div class="crim-header">
          <div>
            <div class="crim-title">
              📋 Class Record Inspection &amp; Sign-Off — ${esc(cr.course_code || "")}: ${esc(cr.course_title || "")}
            </div>
            <div class="crim-subtitle">
              Section: <strong>${esc(cr.section || "—")}</strong> &bull;
              Term: <strong>${esc(cr.semester_ay || "—")}</strong> &bull;
              Faculty: <strong>${esc(cr.faculty_name || cr.owner || "—")}</strong> &bull;
              Stage: <strong>${esc(crWf.current_step_label || crWf.status_label || crWf.status || "In Review")}</strong>
            </div>
          </div>
          <button type="button" class="crim-close-btn" onclick="ClassRecordInspectionModal.close()" title="Close">&times;</button>
        </div>

        <div class="crim-tabs" id="crimTabsBar">
          <button type="button" class="crim-tab-btn" data-tab="class_record" onclick="ClassRecordInspectionModal.switchTab('class_record')">📊 Consolidated Class Record</button>
          <button type="button" class="crim-tab-btn" data-tab="clo_report" onclick="ClassRecordInspectionModal.switchTab('clo_report')">🎯 CLO Report</button>
          <button type="button" class="crim-tab-btn" data-tab="cdio_iga" onclick="ClassRecordInspectionModal.switchTab('cdio_iga')">🧭 CDIO &amp; IGA Report</button>
          <button type="button" class="crim-tab-btn" data-tab="cqi_plan" onclick="ClassRecordInspectionModal.switchTab('cqi_plan')">🔁 CQI Plan</button>
          <button type="button" class="crim-tab-btn" data-tab="evidence" onclick="ClassRecordInspectionModal.switchTab('evidence')">📎 Attendance &amp; FA/SA Evidence</button>
        </div>

        <div class="crim-body" id="crimBodyScroll"></div>

        <div class="crim-footer">
          ${canSign ? `
            <div class="crim-footer-top">
              <div>
                <label for="crInspectRemarksInput" style="font-size:0.75rem; font-weight:800; display:block; margin-bottom:4px;">
                  Review Remarks / Endorsement Notes <span style="font-weight:600; opacity:0.75;">(Required when returning for revision)</span>:
                </label>
                <textarea id="crInspectRemarksInput" class="crim-textarea" rows="2" placeholder="Add verification notes, commendations, or revision instructions..."></textarea>
              </div>
              <div class="crim-sig-pad-wrap" id="crInspectSigContainer"></div>
            </div>
            <div class="crim-footer-bottom">
              <label class="crim-confirm-label" for="crInspectConfirmChk">
                <input type="checkbox" id="crInspectConfirmChk" onchange="ClassRecordInspectionModal.onConfirmCheckboxChange(this.checked)" />
                <span>I have inspected and reviewed the Class Record and accompanying reports</span>
              </label>
              <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center;">
                <button type="button" id="btnCrInspectCancel" class="crim-btn" onclick="ClassRecordInspectionModal.close()">Cancel</button>
                <button type="button" id="btnCrInspectReturn" class="crim-btn crim-btn-return" onclick="ClassRecordInspectionModal.submitDecision('return')">↩️ Return for Revision</button>
                <button type="button" id="btnCrInspectApprove" class="crim-btn crim-btn-approve" disabled onclick="ClassRecordInspectionModal.submitDecision('approve')">✅ Confirm Approve &amp; Sign Class Record</button>
              </div>
            </div>
          ` : `
            <div class="crim-footer-bottom">
              <span style="font-size:0.79rem; font-weight:700; opacity:0.85;">👁️ Read-Only Inspection Mode (Not currently assigned as active signatory)</span>
              <button type="button" id="btnCrInspectCancel" class="crim-btn" onclick="ClassRecordInspectionModal.close()">Close</button>
            </div>
          `}
        </div>
      </div>
    `;

    renderModalBodyAndTabs();
    if (canSign) {
      renderFooterSignatureArea();
    }
  }

  const api = {
    open,
    close,
    switchTab,
    onConfirmCheckboxChange,
    submitDecision,
    switchSigMode,
    clearCanvas,
    handleSigUpload,
  };

  if (typeof window !== "undefined") {
    window.ClassRecordInspectionModal = api;
  }
  if (globalScope && typeof globalScope === "object") {
    globalScope.ClassRecordInspectionModal = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
