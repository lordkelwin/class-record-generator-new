"""
Isolated frontend unit tests for:
- static/usep-design-tokens.css (:root[data-theme="dark"])
- static/theme_and_shell.css (dark theme selectors, @media print white-paper override, shell components)
- static/theme_toggle.js (window.UsepTheme)
- static/idle_timeout.js (window.UsepIdleTimeout)
- static/notifications_drawer.js (window.UsepNotifications)

Uses `node --check` and a Node.js VM/DOM harness with zero writes to live DBs or data/.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "static"
TOKENS_CSS = STATIC_DIR / "usep-design-tokens.css"
SHELL_CSS = STATIC_DIR / "theme_and_shell.css"
THEME_JS = STATIC_DIR / "theme_toggle.js"
IDLE_JS = STATIC_DIR / "idle_timeout.js"
NOTIF_JS = STATIC_DIR / "notifications_drawer.js"


NODE_HARNESS_SCRIPT = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const [themePath, idlePath, notifPath] = process.argv.slice(2);

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    contains: (c) => set.has(c),
    toggle: (c) => (set.has(c) ? (set.delete(c), false) : (set.add(c), true)),
    toString: () => Array.from(set).join(" ")
  };
}

function makeStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(String(k)) ? map.get(String(k)) : null),
    setItem: (k, v) => map.set(String(k), String(v)),
    removeItem: (k) => map.delete(String(k)),
    clear: () => map.clear(),
    _dump: () => Object.fromEntries(map.entries())
  };
}

function makeElement(tag, id = "") {
  const attrs = {};
  const listeners = {};
  const children = [];
  let _innerHTML = "";
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    id: id || "",
    className: "",
    classList: makeClassList(),
    dataset: {},
    style: {},
    textContent: "",
    value: "",
    parentElement: null,
    children,
    setAttribute(k, v) {
      attrs[k] = String(v);
      if (k === "id") el.id = String(v);
      if (k === "class") el.className = String(v);
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        el.dataset[camel] = String(v);
      }
    },
    getAttribute(k) {
      if (k === "id") return el.id || null;
      if (k === "class") return el.className || null;
      return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null;
    },
    addEventListener(evt, fn) {
      listeners[evt] = listeners[evt] || [];
      listeners[evt].push(fn);
    },
    dispatchEvent(evt) {
      const eventObj = Object.assign({
        type: evt.type || evt,
        target: evt.target || el,
        key: evt.key || "",
        defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() { this._stopped = true; }
      }, typeof evt === "string" ? {} : evt);
      const list = listeners[eventObj.type] || [];
      for (const fn of list) {
        fn(eventObj);
      }
      return eventObj;
    },
    appendChild(child) {
      child.parentElement = el;
      children.push(child);
      return child;
    },
    contains(other) {
      if (other === el) return true;
      return children.some((c) => c === other || (typeof c.contains === "function" && c.contains(other)));
    },
    closest(selector) {
      if (el._matches && el._matches(selector)) return el;
      return el.parentElement && el.parentElement.closest ? el.parentElement.closest(selector) : null;
    },
    get innerHTML() {
      return _innerHTML;
    },
    set innerHTML(html) {
      _innerHTML = String(html || "");
    }
  };
  return el;
}

function buildDomEnv({ initialUrl = "https://obe.usep.local/", idleLogoutUrl = "/logout?reason=idle_timeout", withBell = true } = {}) {
  const localStorage = makeStorage();
  const sessionStorage = makeStorage();
  const docListeners = {};
  const winListeners = {};
  const elementsById = new Map();

  const htmlEl = makeElement("html");
  const bodyEl = makeElement("body");
  bodyEl.dataset.idleLogoutUrl = idleLogoutUrl;

  const themeBtn = makeElement("button", "btnThemeToggle");
  themeBtn.setAttribute("data-theme-toggle", "");
  themeBtn.setAttribute("aria-pressed", "false");
  themeBtn.textContent = "🌙 Night Mode";
  elementsById.set("btnThemeToggle", themeBtn);
  bodyEl.appendChild(themeBtn);

  let bellWrapper = null;
  let bellBtn = null;
  let unreadBadge = null;
  let drawerEl = null;
  if (withBell) {
    bellWrapper = makeElement("div", "notifBellWrapper");
    bellBtn = makeElement("button", "btnNotificationBell");
    unreadBadge = makeElement("span", "notifUnreadBadge");
    unreadBadge.style.display = "none";
    drawerEl = makeElement("div", "notificationDrawer");
    drawerEl.style.display = "none";

    bellWrapper.appendChild(bellBtn);
    bellBtn.appendChild(unreadBadge);
    bellWrapper.appendChild(drawerEl);
    bodyEl.appendChild(bellWrapper);

    elementsById.set("notifBellWrapper", bellWrapper);
    elementsById.set("btnNotificationBell", bellBtn);
    elementsById.set("notifUnreadBadge", unreadBadge);
    elementsById.set("notificationDrawer", drawerEl);
  }

  let simulatedNow = 1765200000000;
  let nextTimerId = 1;
  const intervals = new Map();
  const timeouts = new Map();

  const document = {
    readyState: "complete",
    hidden: false,
    documentElement: htmlEl,
    body: bodyEl,
    getElementById(id) {
      if (elementsById.has(id)) return elementsById.get(id);
      const found = bodyEl.children.find((c) => c.id === id);
      if (found) elementsById.set(id, found);
      return found || null;
    },
    querySelectorAll(selector) {
      if (selector.includes("data-theme-toggle") || selector.includes("btnThemeToggle")) {
        return [themeBtn];
      }
      return [];
    },
    querySelector(selector) {
      if (selector === ".user-box, .sp-user-panel, #btnNotificationBell") {
        return bellBtn || makeElement("div");
      }
      return null;
    },
    createElement(tag) {
      const created = makeElement(tag);
      const origAppend = bodyEl.appendChild;
      // Register appended IDs lazily when added
      return created;
    },
    addEventListener(evt, fn) {
      docListeners[evt] = docListeners[evt] || [];
      docListeners[evt].push(fn);
    },
    dispatchEvent(evt) {
      const type = typeof evt === "string" ? evt : evt.type;
      const list = docListeners[type] || [];
      list.forEach((fn) => fn(typeof evt === "string" ? { type } : evt));
    }
  };

  // Keep elementsById synced whenever appendChild adds an element with an id
  const origBodyAppend = bodyEl.appendChild.bind(bodyEl);
  bodyEl.appendChild = function (child) {
    const res = origBodyAppend(child);
    if (child && child.id) {
      elementsById.set(child.id, child);
    }
    return res;
  };

  const fetchCalls = [];
  let fetchHandler = async () => ({ ok: true, status: 200, json: async () => ({}) });
  const navigatedUrls = [];

  class FakeDate extends Date {
    constructor(...args) {
      if (args.length === 0) super(simulatedNow);
      else super(...args);
    }
    static now() {
      return simulatedNow;
    }
  }

  const sandbox = {
    console,
    Date: FakeDate,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    JSON,
    Promise,
    Error,
    RegExp,
    encodeURIComponent,
    decodeURIComponent,
    CustomEvent: function (type, init) {
      return { type, detail: init ? init.detail : null };
    },
    localStorage,
    sessionStorage,
    document,
    setInterval(fn, ms) {
      const id = nextTimerId++;
      intervals.set(id, { fn, ms });
      return id;
    },
    clearInterval(id) {
      intervals.delete(id);
    },
    setTimeout(fn, ms) {
      const id = nextTimerId++;
      timeouts.set(id, { fn, ms });
      return id;
    },
    clearTimeout(id) {
      timeouts.delete(id);
    },
    fetch: async (url, opts) => {
      fetchCalls.push({ url, opts: opts || {} });
      return fetchHandler(url, opts || {});
    }
  };

  const windowObj = {
    document,
    localStorage,
    sessionStorage,
    CSRF_TOKEN: "csrf-test-token-123",
    location: {
      href: initialUrl,
      assign(u) {
        navigatedUrls.push(u);
        this.href = u;
      }
    },
    addEventListener(evt, fn) {
      winListeners[evt] = winListeners[evt] || [];
      winListeners[evt].push(fn);
    },
    dispatchEvent(evt) {
      const list = winListeners[evt.type] || [];
      list.forEach((fn) => fn(evt));
    },
    fetch: sandbox.fetch
  };
  sandbox.window = windowObj;
  sandbox.globalThis = sandbox;
  sandbox.self = windowObj;

  vm.createContext(sandbox);

  return {
    sandbox,
    window: windowObj,
    document,
    localStorage,
    sessionStorage,
    elementsById,
    themeBtn,
    bellBtn,
    unreadBadge,
    drawerEl,
    fetchCalls,
    navigatedUrls,
    setFetchHandler(fn) { fetchHandler = fn; },
    advanceTimeMs(deltaMs) {
      simulatedNow += deltaMs;
      for (const item of Array.from(intervals.values())) {
        item.fn();
      }
    },
    runPendingTimeouts() {
      for (const [id, item] of Array.from(timeouts.entries())) {
        timeouts.delete(id);
        item.fn();
      }
    },
    runScript(filePath) {
      const code = fs.readFileSync(filePath, "utf8");
      vm.runInContext(code, sandbox, { filename: filePath });
    }
  };
}

async function runTests() {
  // ---------------- TEST 1: UsepTheme ----------------
  {
    const env = buildDomEnv();
    env.localStorage.setItem("usep_active_course_id", "COURSE_999");
    env.sessionStorage.setItem("draft_flag", "1");
    env.runScript(themePath);

    const UsepTheme = env.window.UsepTheme;
    assert(UsepTheme, "window.UsepTheme must be exported");
    assert.strictEqual(UsepTheme.getTheme(), "light", "Default theme should be light");
    assert.strictEqual(env.document.documentElement.dataset.theme, "light");
    assert.strictEqual(env.themeBtn.textContent, "🌙 Night Mode");
    assert.strictEqual(env.themeBtn.getAttribute("aria-pressed"), "false");

    // Toggle via API -> dark
    const afterToggle = UsepTheme.toggle();
    assert.strictEqual(afterToggle, "dark");
    assert.strictEqual(UsepTheme.getTheme(), "dark");
    assert.strictEqual(env.localStorage.getItem("usep_theme"), "dark");
    assert.strictEqual(env.document.documentElement.dataset.theme, "dark");
    assert.strictEqual(env.themeBtn.textContent, "☀️ Light Mode");
    assert.strictEqual(env.themeBtn.getAttribute("aria-pressed"), "true");

    // Toggle via button click -> light (verifying no double-binding)
    env.themeBtn.dispatchEvent({ type: "click" });
    assert.strictEqual(UsepTheme.getTheme(), "light");
    assert.strictEqual(env.localStorage.getItem("usep_theme"), "light");
    assert.strictEqual(env.themeBtn.textContent, "🌙 Night Mode");

    // Switch back to dark and test clearStoragePreservingTheme()
    UsepTheme.setTheme("dark");
    UsepTheme.clearStoragePreservingTheme();
    assert.strictEqual(env.localStorage.getItem("usep_theme"), "dark", "usep_theme must survive sign-out storage clear");
    assert.strictEqual(env.localStorage.getItem("usep_active_course_id"), null, "other keys must be cleared");
    assert.strictEqual(env.sessionStorage.getItem("draft_flag"), null, "sessionStorage must be cleared");
  }

  // ---------------- TEST 2: UsepIdleTimeout ----------------
  {
    const env = buildDomEnv({ idleLogoutUrl: "/student/logout?reason=idle_timeout" });
    let flushCalled = 0;
    env.window.flushPendingCourseChangesBeforeAction = async () => {
      flushCalled += 1;
    };
    env.setFetchHandler(async (url, opts) => {
      if (url === "/api/session/keepalive") {
        return { ok: true, status: 200, json: async () => ({ ok: true }) };
      }
      return { ok: true, status: 200, json: async () => ({ notifications: [], unread_count: 0 }) };
    });

    env.runScript(idlePath);
    const UsepIdleTimeout = env.window.UsepIdleTimeout;
    assert(UsepIdleTimeout, "window.UsepIdleTimeout must be exported");

    const initState = UsepIdleTimeout.getState();
    assert.strictEqual(initState.timeoutSeconds, 300);
    assert.strictEqual(initState.warningAtSeconds, 270);
    assert.strictEqual(initState.warningVisible, false);

    // Advance 269s -> no warning yet
    env.advanceTimeMs(269 * 1000);
    assert.strictEqual(UsepIdleTimeout.getState().warningVisible, false);

    // Advance +1s (270s total) -> warning modal appears with 30s countdown
    env.advanceTimeMs(1000);
    const warnState = UsepIdleTimeout.getState();
    assert.strictEqual(warnState.warningVisible, true, "Warning modal must appear at 270s");
    assert.strictEqual(warnState.remainingSeconds, 30);

    // Capture injected modal & register sub-buttons for test lookup
    const modal = env.document.getElementById("usepIdleWarningModal");
    assert(modal, "#usepIdleWarningModal must be injected in DOM");
    assert.strictEqual(modal.classList.contains("is-visible"), true);

    // Passive mousemove while warning is visible MUST NOT reset timer or close warning
    const recordedWhileOpen = UsepIdleTimeout.recordActivity();
    assert.strictEqual(recordedWhileOpen, false, "Passive activity must be ignored while warning modal is open");
    assert.strictEqual(UsepIdleTimeout.getState().warningVisible, true);

    // Trigger "Stay Signed In" click via innerHTML-parsed or handler test:
    // Our minimal DOM doesn't parse HTML inside innerHTML into child objects, so test Stay Signed In by
    // checking modal markup + triggering keepalive directly via button wiring if present, or testing DOM with real button:
    assert(modal.innerHTML.includes("usepIdleStayBtn"), "Modal must contain Stay Signed In button");
    assert(modal.innerHTML.includes("usepIdleLogoutBtn"), "Modal must contain Sign Out Now button");
    assert(modal.innerHTML.includes("usepIdleCountdown"), "Modal must contain countdown badge");

    // Now test pre-populated modal with real DOM elements for Stay Signed In button click
    const env2 = buildDomEnv({ idleLogoutUrl: "/student/logout?reason=idle_timeout" });
    let flushed2 = 0;
    env2.window.flushPendingCourseChangesBeforeAction = async () => { flushed2 += 1; };
    env2.setFetchHandler(async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) }));

    const preModal = makeElement("div", "usepIdleWarningModal");
    const preCountdown = makeElement("span", "usepIdleCountdown");
    const preStayBtn = makeElement("button", "usepIdleStayBtn");
    const preLogoutBtn = makeElement("button", "usepIdleLogoutBtn");
    preModal.appendChild(preCountdown);
    preModal.appendChild(preStayBtn);
    preModal.appendChild(preLogoutBtn);
    env2.document.body.appendChild(preModal);
    env2.elementsById.set("usepIdleCountdown", preCountdown);
    env2.elementsById.set("usepIdleStayBtn", preStayBtn);
    env2.elementsById.set("usepIdleLogoutBtn", preLogoutBtn);

    // Re-run with pre-created buttons? Note ensureWarningModal returns existing modal; attach stay click test via a second init after wiring
    // Better yet: test resetTimer({ force: true }) AND test fresh modal creation with createElement hook!
    const createdById = new Map();
    const origCreate = env2.document.createElement.bind(env2.document);
    env2.document.getElementById = (id) => {
      if (env2.elementsById.has(id)) return env2.elementsById.get(id);
      if (createdById.has(id)) return createdById.get(id);
      return null;
    };
    // Remove preModal so ensureWarningModal creates it and registers #usepIdleStayBtn listener
    env2.elementsById.delete("usepIdleWarningModal");
    env2.elementsById.delete("usepIdleStayBtn");
    env2.elementsById.delete("usepIdleLogoutBtn");
    env2.elementsById.delete("usepIdleCountdown");
    env2.document.createElement = (tag) => {
      const el = origCreate(tag);
      let _html = "";
      Object.defineProperty(el, "innerHTML", {
        get: () => _html,
        set: (val) => {
          _html = String(val || "");
          if (_html.includes("usepIdleStayBtn")) {
            createdById.set("usepIdleCountdown", preCountdown);
            createdById.set("usepIdleStayBtn", preStayBtn);
            createdById.set("usepIdleLogoutBtn", preLogoutBtn);
          }
        }
      });
      return el;
    };

    env2.runScript(idlePath);
    const Idle2 = env2.window.UsepIdleTimeout;
    env2.advanceTimeMs(270 * 1000);
    assert.strictEqual(Idle2.getState().warningVisible, true);
    assert.strictEqual(preCountdown.textContent, "30s");

    // Click Stay Signed In
    preStayBtn.dispatchEvent({ type: "click" });
    await new Promise((r) => setImmediate(r));
    const keepaliveCall = env2.fetchCalls.find((c) => c.url === "/api/session/keepalive");
    assert(keepaliveCall, "Stay Signed In must POST /api/session/keepalive");
    assert.strictEqual(keepaliveCall.opts.method, "POST");
    assert.strictEqual(keepaliveCall.opts.headers["X-CSRF-Token"], "csrf-test-token-123");
    assert.strictEqual(Idle2.getState().warningVisible, false, "Warning modal must close after keepalive");
    assert.strictEqual(Idle2.getState().elapsedSeconds, 0, "Activity timer must reset after keepalive");

    // Now advance full 300s to test automatic logout redirect + flush
    env2.advanceTimeMs(300 * 1000);
    await new Promise((r) => setImmediate(r));
    assert.strictEqual(flushed2, 1, "Pending course changes must flush before idle logout");
    assert.strictEqual(Idle2.getState().loggedOut, true);
    assert.strictEqual(env2.navigatedUrls[0], "/student/logout?reason=idle_timeout");
  }

  // ---------------- TEST 3: UsepNotifications ----------------
  {
    const env = buildDomEnv({ withBell: true });
    const routed = { loadedCourses: [], ribbons: [], steps: [], approvalRefreshes: 0 };
    env.window.currentCourseId = "C_OTHER";
    env.window.loadCourse = async (cid) => { routed.loadedCourses.push(cid); env.window.currentCourseId = cid; };
    env.window.switchRibbon = (r, t) => { routed.ribbons.push([r, t]); };
    env.window.switchSyllabusStep = (t) => { routed.steps.push(t); };
    env.window.loadApprovalRequests = (force) => { if (force) routed.approvalRefreshes += 1; };

    let mockNotifs = [
      {
        id: "n1",
        title: "Syllabus Approved by Dean <script>alert(1)</script>",
        message: "Ready for Class Record setup",
        event_type: "syllabus_approved",
        course_id: "C_EE101",
        course_code: "EE 101",
        target_ribbon: "ribbon-syllabus",
        target_tab: "tab-assessments",
        created_at_display: "Dec 8, 2026 · 6:50 PM PST",
        is_read: false
      },
      {
        id: "n2",
        title: "80% Student Acknowledgment Reached",
        message: "Forwarded to College Dean",
        event_type: "ack_threshold_met",
        course_id: "C_EE102",
        course_code: "EE 102",
        target_ribbon: "ribbon-approvals",
        target_tab: "tab-approvals",
        created_at_display: "Dec 8, 2026 · 6:40 PM PST",
        is_read: false
      }
    ];

    env.setFetchHandler(async (url, opts) => {
      if (url.startsWith("/api/notifications?limit=40")) {
        const unread = mockNotifs.filter((x) => !x.is_read).length;
        return { ok: true, status: 200, json: async () => ({ notifications: mockNotifs, unread_count: unread }) };
      }
      if (url === "/api/notifications/n1/read") {
        mockNotifs[0].is_read = true;
        return { ok: true, status: 200, json: async () => ({ ok: true, unread_count: mockNotifs.filter((x) => !x.is_read).length }) };
      }
      if (url === "/api/notifications/read-all") {
        mockNotifs.forEach((x) => { x.is_read = true; });
        return { ok: true, status: 200, json: async () => ({ ok: true, unread_count: 0 }) };
      }
      return { ok: false, status: 404, json: async () => ({}) };
    });

    env.runScript(notifPath);
    await new Promise((r) => setImmediate(r));

    const UsepNotifications = env.window.UsepNotifications;
    assert(UsepNotifications, "window.UsepNotifications must be exported");

    const initFetch = env.fetchCalls.find((c) => c.url === "/api/notifications?limit=40");
    assert(initFetch, "Initial poll must fetch /api/notifications?limit=40");
    assert.strictEqual(initFetch.opts.headers["X-Idle-Ignore"], "1", "Notifications poll must send X-Idle-Ignore: 1");

    assert.strictEqual(env.unreadBadge.textContent, "2");
    assert.strictEqual(env.unreadBadge.style.display, "inline-flex");

    // Open drawer -> refreshes & renders PST timestamps + escaped XSS
    UsepNotifications.toggleDrawer();
    await new Promise((r) => setImmediate(r));
    assert.strictEqual(env.drawerEl.style.display, "block");
    assert(env.drawerEl.innerHTML.includes("Dec 8, 2026 · 6:50 PM PST"));
    assert(env.drawerEl.innerHTML.includes("Mark as Read"));
    assert(env.drawerEl.innerHTML.includes("Mark All as Read"));
    assert(!env.drawerEl.innerHTML.includes("<script>alert(1)</script>"), "XSS payload must be escaped");
    assert(env.drawerEl.innerHTML.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));

    // Mark single item read
    await UsepNotifications.markRead("n1");
    assert.strictEqual(env.unreadBadge.textContent, "1");
    const markCall = env.fetchCalls.find((c) => c.url === "/api/notifications/n1/read");
    assert(markCall && markCall.opts.method === "POST");
    assert.strictEqual(markCall.opts.headers["X-CSRF-Token"], "csrf-test-token-123");

    // Open notification n2 -> marks read, closes drawer, loads course & routes to approvals
    await UsepNotifications.openNotification("n2");
    assert.strictEqual(env.drawerEl.style.display, "none");
    assert.deepStrictEqual(routed.loadedCourses, ["C_EE102"]);
    assert.deepStrictEqual(routed.ribbons[0], ["ribbon-approvals", "tab-approvals"]);
    assert.strictEqual(routed.approvalRefreshes, 1);

    // Open n1 directly -> routes to syllabus step
    await UsepNotifications.openNotification("n1");
    assert.deepStrictEqual(routed.loadedCourses, ["C_EE102", "C_EE101"]);
    assert.deepStrictEqual(routed.steps, ["tab-assessments"]);

    // Escape closes drawer
    UsepNotifications.toggleDrawer();
    assert.strictEqual(env.drawerEl.style.display, "block");
    env.document.dispatchEvent({ type: "keydown", key: "Escape" });
    assert.strictEqual(env.drawerEl.style.display, "none");

    // Mark all read
    mockNotifs[0].is_read = false;
    await UsepNotifications.refresh();
    assert.strictEqual(env.unreadBadge.textContent, "1");
    await UsepNotifications.markAllRead();
    assert.strictEqual(env.unreadBadge.style.display, "none");
    assert.strictEqual(env.unreadBadge.textContent, "0");
  }

  console.log("NODE_HARNESS_ALL_PASSED");
}

runTests().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""


class TestThemeIdleAndNotifUi(unittest.TestCase):
    def test_01_node_syntax_check(self):
        for js_file in (THEME_JS, IDLE_JS, NOTIF_JS):
            res = subprocess.run(
                ["node", "--check", str(js_file)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                res.returncode,
                0,
                f"node --check failed for {js_file.name}: {res.stderr}",
            )

    def test_02_design_tokens_and_shell_css_contracts(self):
        tokens_css = TOKENS_CSS.read_text(encoding="utf-8")
        self.assertIn(':root[data-theme="dark"]', tokens_css)
        for token in (
            "--usep-bg: #0b1120",
            "--usep-surface: #1e293b",
            "--usep-surface-subtle: #162032",
            "--usep-surface-elevated: #273549",
            "--usep-border: #334155",
            "--usep-text: #f8fafc",
            "--usep-text-secondary: #cbd5e1",
            "--usep-muted: #94a3b8",
        ):
            self.assertIn(token, tokens_css)

        shell_css = SHELL_CSS.read_text(encoding="utf-8")
        for selector in (
            'html[data-theme="dark"]',
            ".ribbon-system",
            ".subject-sidebar",
            "#liveGradebookTable",
            ".flowchart-viewport",
            ".iga-cdio-kpi-card",
            ".chart-card",
            ".sp-header",
            ".sp-card",
            ".sp-metric-card",
            ".sp-course-card",
            ".sp-user-pill",
            ".auth-card",
            ".auth-brand-head",
            ".auth-callout",
            ".auth-field input",
            ".auth-footer",
            "#btnThemeToggle",
            ".usep-shell-icon-btn",
            ".usep-auth-theme-toggle",
            "#notifBellWrapper",
            "#btnNotificationBell",
            "#notifUnreadBadge",
            "#notificationDrawer",
            ".notif-drawer-head",
            ".notif-item",
            ".notif-item.is-unread",
            ".notif-time-pst",
            ".notif-mark-btn",
            "#usepIdleWarningModal",
            "#courseSwitchLoadingBar",
            ".course-switching-busy",
            "@media print",
            ".print-sheet",
            "#tab-syllabus",
            "#tab-tos",
            "#tab-cloreport",
        ):
            self.assertIn(selector, shell_css, f"Missing CSS selector: {selector}")

        print_idx = shell_css.index("@media print")
        print_block = shell_css[print_idx:]
        self.assertIn("background: #ffffff !important;", print_block)
        self.assertIn("color: #0f172a !important;", print_block)
        self.assertIn("border-color: #cbd5e1 !important;", print_block)
        self.assertIn("#btnThemeToggle", print_block)
        self.assertIn("#notifBellWrapper", print_block)
        self.assertIn("#usepIdleWarningModal", print_block)
        self.assertIn("display: none !important;", print_block)

    def test_03_node_vm_dom_behavior_for_all_three_scripts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            harness_path = Path(tmpdir) / "run_ui_harness.js"
            harness_path.write_text(NODE_HARNESS_SCRIPT, encoding="utf-8")
            res = subprocess.run(
                [
                    "node",
                    str(harness_path),
                    str(THEME_JS),
                    str(IDLE_JS),
                    str(NOTIF_JS),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                res.returncode,
                0,
                f"Node harness failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}",
            )
            self.assertIn("NODE_HARNESS_ALL_PASSED", res.stdout)


if __name__ == "__main__":
    unittest.main()
