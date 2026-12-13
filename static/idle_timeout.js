/**
 * USeP College of Engineering — Strict 5-Minute (300s) Idle Session Timeout
 * Warns at 270s (30s countdown), sends POST /api/session/keepalive on "Stay Signed In",
 * syncs activity across tabs via localStorage["usep_last_activity_ms"],
 * flushes pending course changes (<=800ms), and redirects cleanly on expiry.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.UsepIdleTimeout = api;
  }
  if (root && typeof root === "object") {
    root.UsepIdleTimeout = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const DEFAULT_TIMEOUT_SECONDS = 300;
  const DEFAULT_WARNING_AT_SECONDS = 270;
  const ACTIVITY_STORAGE_KEY = "usep_last_activity_ms";
  const ACTIVITY_THROTTLE_MS = 1000;
  const FLUSH_TIMEOUT_MS = 800;
  const ACTIVITY_EVENTS = ["mousemove", "keydown", "click", "scroll", "touchstart"];

  const state = {
    initialized: false,
    listenersBound: false,
    warningVisible: false,
    loggedOut: false,
    lastActivityMs: 0,
    lastThrottleMs: 0,
    timeoutSeconds: DEFAULT_TIMEOUT_SECONDS,
    warningAtSeconds: DEFAULT_WARNING_AT_SECONDS,
    remainingSeconds: DEFAULT_TIMEOUT_SECONDS,
    tickTimerId: null,
    keepaliveInFlight: false,
    onLogout: null
  };

  function getDoc() {
    if (typeof document !== "undefined" && document) return document;
    if (root && root.document) return root.document;
    return null;
  }

  function getWin() {
    if (typeof window !== "undefined" && window) return window;
    return root || globalThis;
  }

  function getStorage() {
    try {
      const store = typeof localStorage !== "undefined" ? localStorage : root && root.localStorage;
      return store || null;
    } catch (_) {
      return null;
    }
  }

  function nowMs() {
    return Date.now();
  }

  function getFetch() {
    if (typeof fetch === "function") return fetch;
    const win = getWin();
    if (win && typeof win.fetch === "function") return win.fetch.bind(win);
    return null;
  }

  function resolveCsrfToken() {
    const win = getWin();
    if (win && typeof win.CSRF_TOKEN === "string" && win.CSRF_TOKEN) {
      return win.CSRF_TOKEN;
    }
    const doc = getDoc();
    if (!doc) return "";
    if (typeof doc.querySelector === "function") {
      const meta = doc.querySelector('meta[name="csrf-token"]');
      if (meta && typeof meta.getAttribute === "function") {
        const val = meta.getAttribute("content");
        if (val) return val;
      }
      const input = doc.querySelector('input[name="_csrf"]');
      if (input && input.value) return input.value;
    }
    return "";
  }

  function getLogoutUrl() {
    const doc = getDoc();
    if (doc && doc.body && doc.body.dataset && doc.body.dataset.idleLogoutUrl) {
      return String(doc.body.dataset.idleLogoutUrl);
    }
    if (doc && doc.body && typeof doc.body.getAttribute === "function") {
      const attr = doc.body.getAttribute("data-idle-logout-url");
      if (attr) return String(attr);
    }
    return "/logout?reason=idle_timeout";
  }

  function resolveThresholds(options) {
    const opts = options || {};
    const win = getWin();
    const rawTimeout = opts.timeoutSeconds !== undefined
      ? opts.timeoutSeconds
      : (win && win.USEP_IDLE_TIMEOUT_SECONDS !== undefined ? win.USEP_IDLE_TIMEOUT_SECONDS : DEFAULT_TIMEOUT_SECONDS);
    const parsedTimeout = Number(rawTimeout);
    const timeoutSeconds = Number.isFinite(parsedTimeout) && parsedTimeout > 0
      ? Math.floor(parsedTimeout)
      : DEFAULT_TIMEOUT_SECONDS;

    const rawWarn = opts.warningAtSeconds !== undefined
      ? opts.warningAtSeconds
      : (win && win.USEP_IDLE_WARNING_AT_SECONDS !== undefined ? win.USEP_IDLE_WARNING_AT_SECONDS : undefined);

    let warningAtSeconds;
    if (rawWarn !== undefined && Number.isFinite(Number(rawWarn)) && Number(rawWarn) >= 0) {
      warningAtSeconds = Math.min(timeoutSeconds - 1, Math.floor(Number(rawWarn)));
    } else if (timeoutSeconds === DEFAULT_TIMEOUT_SECONDS) {
      warningAtSeconds = DEFAULT_WARNING_AT_SECONDS;
    } else {
      warningAtSeconds = Math.max(0, Math.floor(timeoutSeconds * 0.9));
    }

    state.timeoutSeconds = timeoutSeconds;
    state.warningAtSeconds = warningAtSeconds;
  }

  function writeActivityStorage(ts) {
    const ls = getStorage();
    if (!ls) return;
    try {
      ls.setItem(ACTIVITY_STORAGE_KEY, String(ts));
    } catch (_) {}
  }

  function readActivityStorage() {
    const ls = getStorage();
    if (!ls) return 0;
    try {
      const val = Number(ls.getItem(ACTIVITY_STORAGE_KEY));
      return Number.isFinite(val) && val > 0 ? val : 0;
    } catch (_) {
      return 0;
    }
  }

  function ensureWarningModal() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
    let modal = typeof doc.getElementById === "function" ? doc.getElementById("usepIdleWarningModal") : null;
    if (modal) return modal;

    if (typeof doc.createElement !== "function") return null;
    modal = doc.createElement("div");
    modal.id = "usepIdleWarningModal";
    modal.className = "usep-idle-modal-overlay";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "usepIdleModalTitle");
    modal.setAttribute("aria-describedby", "usepIdleModalDesc");
    modal.innerHTML = [
      '<div class="usep-idle-modal-card">',
      '  <div class="usep-idle-modal-head">',
      '    <h2 id="usepIdleModalTitle" class="usep-idle-modal-title">⏳ Session Expiring Soon</h2>',
      '    <span id="usepIdleCountdown" class="usep-idle-countdown" aria-live="polite">30s</span>',
      '  </div>',
      '  <p id="usepIdleModalDesc" class="usep-idle-modal-desc">',
      '    You have been inactive for nearly 5 minutes. For your security, your session will automatically sign out when the timer reaches 0.',
      '  </p>',
      '  <div class="usep-idle-modal-actions">',
      '    <button type="button" id="usepIdleLogoutBtn" class="usep-idle-btn-secondary">Sign Out Now</button>',
      '    <button type="button" id="usepIdleStayBtn" class="usep-idle-btn-primary">Stay Signed In</button>',
      '  </div>',
      '</div>'
    ].join("\n");

    doc.body.appendChild(modal);

    const stayBtn = typeof doc.getElementById === "function" ? doc.getElementById("usepIdleStayBtn") : null;
    const logoutBtn = typeof doc.getElementById === "function" ? doc.getElementById("usepIdleLogoutBtn") : null;
    if (stayBtn && typeof stayBtn.addEventListener === "function") {
      stayBtn.addEventListener("click", handleStaySignedIn);
    }
    if (logoutBtn && typeof logoutBtn.addEventListener === "function") {
      logoutBtn.addEventListener("click", function () {
        triggerLogout();
      });
    }
    return modal;
  }

  function showWarningModal(remainingSec) {
    const modal = ensureWarningModal();
    state.warningVisible = true;
    state.remainingSeconds = remainingSec;
    if (!modal) return;

    if (modal.classList && typeof modal.classList.add === "function") {
      modal.classList.add("is-visible");
    }
    if (modal.style) {
      modal.style.display = "flex";
    }
    const doc = getDoc();
    const countdownEl = doc && typeof doc.getElementById === "function"
      ? doc.getElementById("usepIdleCountdown")
      : null;
    if (countdownEl) {
      countdownEl.textContent = String(Math.max(0, remainingSec)) + "s";
    }
  }

  function hideWarningModal() {
    state.warningVisible = false;
    const doc = getDoc();
    const modal = doc && typeof doc.getElementById === "function"
      ? doc.getElementById("usepIdleWarningModal")
      : null;
    if (!modal) return;
    if (modal.classList && typeof modal.classList.remove === "function") {
      modal.classList.remove("is-visible");
    }
    if (modal.style) {
      modal.style.display = "none";
    }
  }

  async function handleStaySignedIn() {
    if (state.loggedOut || state.keepaliveInFlight) return;
    state.keepaliveInFlight = true;
    const fetchFn = getFetch();
    const csrf = resolveCsrfToken();
    const headers = { "Content-Type": "application/json" };
    if (csrf) {
      headers["X-CSRF-Token"] = csrf;
    }

    let shouldLogout = false;
    if (fetchFn) {
      try {
        const res = await fetchFn("/api/session/keepalive", {
          method: "POST",
          headers: headers,
          credentials: "same-origin",
          body: JSON.stringify({ keepalive: true })
        });
        if (res && res.status === 401) {
          shouldLogout = true;
        }
      } catch (_) {
        // Keep user active locally if transient network blip occurred
      }
    }

    state.keepaliveInFlight = false;
    if (shouldLogout) {
      triggerLogout();
      return;
    }
    resetTimer({ force: true });
  }

  function resetTimer(options) {
    const opts = options || {};
    if (state.loggedOut) return;
    if (state.warningVisible && !opts.force) {
      return;
    }
    const ts = nowMs();
    state.lastActivityMs = ts;
    state.lastThrottleMs = ts;
    state.remainingSeconds = state.timeoutSeconds;
    if (state.warningVisible) {
      hideWarningModal();
    }
    if (!opts.skipStorage) {
      writeActivityStorage(ts);
    }
  }

  function recordActivity() {
    if (!state.initialized || state.loggedOut) return false;
    // Do NOT auto-reset while warning modal is visible; user must click Stay Signed In
    if (state.warningVisible) return false;

    const ts = nowMs();
    if (state.lastThrottleMs && (ts - state.lastThrottleMs) < ACTIVITY_THROTTLE_MS) {
      return false;
    }
    state.lastThrottleMs = ts;
    state.lastActivityMs = ts;
    state.remainingSeconds = state.timeoutSeconds;
    writeActivityStorage(ts);
    return true;
  }

  async function flushPendingBeforeLogout() {
    const win = getWin();
    if (!win || typeof win.flushPendingCourseChangesBeforeAction !== "function") {
      return;
    }
    try {
      await Promise.race([
        Promise.resolve().then(function () {
          return win.flushPendingCourseChangesBeforeAction();
        }),
        new Promise(function (resolve) {
          setTimeout(resolve, FLUSH_TIMEOUT_MS);
        })
      ]);
    } catch (_) {}
  }

  async function triggerLogout() {
    if (state.loggedOut) return;
    state.loggedOut = true;
    if (state.tickTimerId !== null) {
      clearInterval(state.tickTimerId);
      state.tickTimerId = null;
    }
    hideWarningModal();

    await flushPendingBeforeLogout();

    const targetUrl = getLogoutUrl();
    if (typeof state.onLogout === "function") {
      state.onLogout(targetUrl);
      return;
    }
    const win = getWin();
    if (win && win.location) {
      if (typeof win.location.assign === "function") {
        win.location.assign(targetUrl);
      } else {
        win.location.href = targetUrl;
      }
    }
  }

  function evaluateIdleTick() {
    if (!state.initialized || state.loggedOut) return;
    const elapsedSeconds = Math.floor(Math.max(0, nowMs() - state.lastActivityMs) / 1000);
    const remainingSeconds = Math.max(0, state.timeoutSeconds - elapsedSeconds);
    state.remainingSeconds = remainingSeconds;

    if (elapsedSeconds >= state.timeoutSeconds) {
      triggerLogout();
      return;
    }
    if (elapsedSeconds >= state.warningAtSeconds) {
      showWarningModal(remainingSeconds);
    } else if (state.warningVisible) {
      hideWarningModal();
    }
  }

  function bindGlobalListeners() {
    if (state.listenersBound) return;
    state.listenersBound = true;
    const doc = getDoc();
    const win = getWin();

    if (doc && typeof doc.addEventListener === "function") {
      ACTIVITY_EVENTS.forEach(function (evtName) {
        try {
          doc.addEventListener(evtName, recordActivity, { passive: true });
        } catch (_) {
          doc.addEventListener(evtName, recordActivity, false);
        }
      });
    }

    if (win && typeof win.addEventListener === "function") {
      win.addEventListener("storage", function (evt) {
        if (!evt || evt.key !== ACTIVITY_STORAGE_KEY) return;
        if (state.warningVisible || state.loggedOut) return;
        const remoteTs = Number(evt.newValue);
        if (Number.isFinite(remoteTs) && remoteTs > state.lastActivityMs) {
          state.lastActivityMs = remoteTs;
          state.remainingSeconds = state.timeoutSeconds;
        }
      });
    }
  }

  function init(options) {
    const opts = options || {};
    if (state.tickTimerId !== null) {
      clearInterval(state.tickTimerId);
      state.tickTimerId = null;
    }
    state.loggedOut = false;
    state.keepaliveInFlight = false;
    state.warningVisible = false;
    state.onLogout = typeof opts.onLogout === "function" ? opts.onLogout : null;
    resolveThresholds(opts);

    const ts = nowMs();
    const storedTs = readActivityStorage();
    // Respect fresh cross-tab activity only if it isn't already stale/expired from a closed session
    if (storedTs && (ts - storedTs) < state.timeoutSeconds * 1000 && opts.reset !== true) {
      state.lastActivityMs = storedTs;
    } else {
      state.lastActivityMs = ts;
      writeActivityStorage(ts);
    }
    state.lastThrottleMs = state.lastActivityMs;
    state.remainingSeconds = state.timeoutSeconds;
    state.initialized = true;

    bindGlobalListeners();
    state.tickTimerId = setInterval(evaluateIdleTick, 1000);
    return getState();
  }

  function getState() {
    const elapsedSeconds = state.initialized
      ? Math.floor(Math.max(0, nowMs() - state.lastActivityMs) / 1000)
      : 0;
    const remainingSeconds = Math.max(0, state.timeoutSeconds - elapsedSeconds);
    return {
      initialized: state.initialized,
      warningVisible: state.warningVisible,
      loggedOut: state.loggedOut,
      lastActivityMs: state.lastActivityMs,
      timeoutSeconds: state.timeoutSeconds,
      warningAtSeconds: state.warningAtSeconds,
      elapsedSeconds: elapsedSeconds,
      remainingSeconds: remainingSeconds
    };
  }

  function shouldAutoInit() {
    const doc = getDoc();
    if (!doc || !doc.body) return false;
    const hasIdleAttr = Boolean(
      (doc.body.dataset && doc.body.dataset.idleLogoutUrl) ||
      (typeof doc.body.getAttribute === "function" && doc.body.getAttribute("data-idle-logout-url"))
    );
    if (hasIdleAttr) return true;
    if (typeof doc.querySelector === "function") {
      return Boolean(doc.querySelector(".user-box, .sp-user-panel, #btnNotificationBell"));
    }
    return false;
  }

  const doc = getDoc();
  if (doc) {
    const maybeBoot = function () {
      if (!state.initialized && shouldAutoInit()) {
        init();
      }
    };
    if (doc.readyState && doc.readyState !== "loading") {
      maybeBoot();
    } else if (typeof doc.addEventListener === "function") {
      doc.addEventListener("DOMContentLoaded", maybeBoot);
    }
  }

  return {
    init: init,
    resetTimer: resetTimer,
    recordActivity: recordActivity,
    triggerLogout: triggerLogout,
    getState: getState
  };
});
