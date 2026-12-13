/**
 * USeP Active Session & Multi-Device Monitor
 * - Tracks active account across browser tabs via BroadcastChannel("usep_session_channel")
 *   and localStorage["usep_active_account_lock"].
 * - Polls GET /api/auth/sessions on load and every 60s (using X-Idle-Ignore: 1).
 * - Renders a dark-mode-safe badge inside #activeSessionIndicatorSlot (or compact
 *   floating pill) with device list & "Sign Out Other Devices" action.
 * - Handles 401 signed_out_elsewhere cleanly.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.UsepSessionMonitor = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const POLL_INTERVAL_MS = 60000;
  const CHANNEL_NAME = "usep_session_channel";
  const LOCK_STORAGE_KEY = "usep_active_account_lock";

  const state = {
    initialized: false,
    pollTimerId: null,
    channel: null,
    accountKey: "",
    currentSessionId: "",
    activeSessions: [],
    otherActiveCount: 0,
    popoverOpen: false,
    redirecting: false,
    fetchWrapped: false,
  };

  function getDoc() {
    if (typeof document !== "undefined" && document) return document;
    return root && root.document ? root.document : null;
  }

  function getWin() {
    if (typeof window !== "undefined" && window) return window;
    return root || globalThis;
  }

  function getStorage() {
    try {
      const s = typeof localStorage !== "undefined" ? localStorage : root && root.localStorage;
      return s || null;
    } catch (_) {
      return null;
    }
  }

  function resolveCsrfToken() {
    const win = getWin();
    if (win && typeof win.CSRF_TOKEN === "string" && win.CSRF_TOKEN) {
      return win.CSRF_TOKEN;
    }
    const doc = getDoc();
    if (!doc) return "";
    const meta = doc.querySelector('meta[name="csrf-token"]');
    if (meta && meta.getAttribute("content")) return meta.getAttribute("content");
    const inp = doc.querySelector('input[name="_csrf"]');
    return inp && inp.value ? inp.value : "";
  }

  function getLoginRedirectUrl(reason) {
    const win = getWin();
    const path = (win && win.location && win.location.pathname) || "/";
    const isStudent = path.indexOf("/student") === 0;
    const base = isStudent ? "/student/login" : "/login";
    return base + "?reason=" + encodeURIComponent(reason || "signed_out_elsewhere");
  }

  function handleSignedOutElsewhere() {
    if (state.redirecting) return;
    state.redirecting = true;
    stopPolling();
    const win = getWin();
    try {
      if (state.channel) {
        state.channel.postMessage({
          type: "signed_out_elsewhere",
          account_key: state.accountKey,
        });
      }
    } catch (_) {}
    if (win && win.location && typeof win.location.assign === "function") {
      win.location.assign(getLoginRedirectUrl("signed_out_elsewhere"));
    }
  }

  function injectStyles() {
    const doc = getDoc();
    if (!doc || doc.getElementById("usepSessionMonitorStyles")) return;
    const style = doc.createElement("style");
    style.id = "usepSessionMonitorStyles";
    style.textContent = [
      ".usep-sess-wrap{position:relative;display:inline-flex;align-items:center;}",
      ".usep-sess-wrap--floating{position:fixed;bottom:16px;right:16px;z-index:9500;}",
      ".usep-sess-badge{display:inline-flex;align-items:center;gap:6px;padding:6px 11px;border-radius:9999px;font-size:0.75rem;font-weight:700;font-family:inherit;cursor:pointer;border:1px solid var(--usep-border,#cbd5e1);background:var(--usep-surface,#ffffff);color:var(--usep-text,#0f172a);box-shadow:var(--usep-shadow-xs,0 1px 2px rgba(15,23,42,.06));white-space:nowrap;transition:background .15s ease,border-color .15s ease;}",
      ".usep-sess-badge:hover{background:var(--usep-surface-subtle,#f8fafc);border-color:var(--usep-border-strong,#94a3b8);}",
      ".usep-sess-badge--warn{background:var(--usep-warning-bg,#fef3c7);color:var(--usep-warning-dark,#92400e);border-color:var(--usep-warning-border,#fde68a);}",
      ".usep-sess-badge--warn:hover{filter:brightness(0.97);}",
      ".usep-sess-popover{position:absolute;top:calc(100% + 8px);right:0;width:min(340px,calc(100vw - 24px));z-index:9600;background:var(--usep-surface,#ffffff);color:var(--usep-text,#0f172a);border:1px solid var(--usep-border,#cbd5e1);border-radius:12px;box-shadow:var(--usep-shadow-modal,0 16px 36px rgba(15,23,42,.22));padding:12px;text-align:left;}",
      ".usep-sess-wrap--floating .usep-sess-popover{top:auto;bottom:calc(100% + 8px);}",
      ".usep-sess-pop-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding-bottom:8px;margin-bottom:8px;border-bottom:1px solid var(--usep-border-subtle,#e2e8f0);font-size:0.82rem;font-weight:800;}",
      ".usep-sess-list{display:flex;flex-direction:column;gap:8px;max-height:240px;overflow-y:auto;}",
      ".usep-sess-item{padding:8px 10px;border-radius:8px;border:1px solid var(--usep-border-subtle,#e2e8f0);background:var(--usep-surface-subtle,#f8fafc);font-size:0.76rem;line-height:1.4;}",
      ".usep-sess-item-top{display:flex;align-items:center;justify-content:space-between;gap:6px;font-weight:700;color:var(--usep-text,#0f172a);}",
      ".usep-sess-pill-cur{font-size:0.65rem;font-weight:800;padding:1px 6px;border-radius:9999px;background:var(--usep-success-bg,#dcfce7);color:var(--usep-success-dark,#166534);}",
      ".usep-sess-pill-prov{font-size:0.65rem;font-weight:700;padding:1px 6px;border-radius:9999px;background:var(--usep-info-bg,#eff6ff);color:var(--usep-info-dark,#1e3a8a);}",
      ".usep-sess-item-meta{margin-top:3px;font-size:0.70rem;color:var(--usep-muted,#64748b);}",
      ".usep-sess-revoke-btn{width:100%;margin-top:10px;padding:8px 12px;border-radius:8px;border:1px solid var(--usep-danger-border,#fecaca);background:var(--usep-danger-bg,#fee2e2);color:var(--usep-danger-dark,#991b1b);font-size:0.76rem;font-weight:800;font-family:inherit;cursor:pointer;}",
      ".usep-sess-revoke-btn:hover:not(:disabled){filter:brightness(0.96);}",
      ".usep-sess-revoke-btn:disabled{opacity:0.6;cursor:wait;}",
      "html[data-theme=\"dark\"] .usep-sess-badge{background:var(--usep-surface,#1e293b);color:var(--usep-text,#f8fafc);border-color:var(--usep-border,#334155);}",
      "html[data-theme=\"dark\"] .usep-sess-badge--warn{background:rgba(217,119,6,0.22);color:#fde68a;border-color:rgba(245,158,11,0.45);}",
      "html[data-theme=\"dark\"] .usep-sess-popover{background:var(--usep-surface,#1e293b);color:var(--usep-text,#f8fafc);border-color:var(--usep-border,#334155);}",
      "html[data-theme=\"dark\"] .usep-sess-item{background:var(--usep-surface-elevated,#273549);border-color:var(--usep-border,#334155);}",
      "html[data-theme=\"dark\"] .usep-sess-item-top{color:#f8fafc;}",
      "html[data-theme=\"dark\"] .usep-sess-item-meta{color:#cbd5e1;}",
      "html[data-theme=\"dark\"] .usep-sess-revoke-btn{background:rgba(185,28,28,0.26);color:#fecaca;border-color:rgba(248,113,113,0.45);}"
    ].join("\n");
    (doc.head || doc.documentElement).appendChild(style);
  }

  function ensureContainer() {
    const doc = getDoc();
    if (!doc) return null;
    let slot = doc.getElementById("activeSessionIndicatorSlot");
    if (slot) {
      slot.classList.add("usep-sess-wrap");
      return slot;
    }
    let floating = doc.getElementById("usepSessionFloatingWrap");
    if (!floating) {
      floating = doc.createElement("div");
      floating.id = "usepSessionFloatingWrap";
      floating.className = "usep-sess-wrap usep-sess-wrap--floating";
      doc.body.appendChild(floating);
    }
    return floating;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function render() {
    injectStyles();
    const container = ensureContainer();
    if (!container) return;

    const sessions = Array.isArray(state.activeSessions) ? state.activeSessions : [];
    const totalCount = sessions.length || 1;
    const isMulti = state.otherActiveCount > 0;
    const badgeLabel = isMulti
      ? "\u26A0\uFE0F Active on " + totalCount + " devices"
      : "\uD83D\uDDA5\uFE0F 1 active session";

    let listHtml = "";
    if (!sessions.length) {
      listHtml = '<div class="usep-sess-item"><div class="usep-sess-item-meta">Current session active.</div></div>';
    } else {
      listHtml = sessions.map(function (s) {
        const dev = escapeHtml(s.device_label || "Web Browser");
        const prov = (s.auth_provider || "password") === "google" ? "Google" : "Password";
        const ip = escapeHtml(s.ip_address || "Local");
        const seen = escapeHtml(s.last_seen_at || s.login_at || "");
        const curBadge = s.is_current ? '<span class="usep-sess-pill-cur">This device</span>' : "";
        return (
          '<div class="usep-sess-item">' +
          '<div class="usep-sess-item-top"><span>' + dev + "</span>" +
          '<span style="display:inline-flex;gap:4px;align-items:center;">' + curBadge +
          '<span class="usep-sess-pill-prov">' + escapeHtml(prov) + "</span></span></div>" +
          '<div class="usep-sess-item-meta">IP: ' + ip + (seen ? " &bull; Last seen: " + seen : "") + "</div>" +
          "</div>"
        );
      }).join("");
    }

    const revokeBtnHtml = isMulti
      ? '<button type="button" class="usep-sess-revoke-btn" id="btnRevokeOtherSessions">Sign Out Other Devices</button>'
      : "";

    container.innerHTML =
      '<button type="button" class="usep-sess-badge ' + (isMulti ? "usep-sess-badge--warn" : "") + '" ' +
      'id="btnActiveSessionBadge" aria-expanded="' + (state.popoverOpen ? "true" : "false") + '">' +
      escapeHtml(badgeLabel) + "</button>" +
      (state.popoverOpen
        ? '<div class="usep-sess-popover" role="region" aria-label="Active Sessions">' +
          '<div class="usep-sess-pop-head"><span>Active Devices (' + totalCount + ")</span>" +
          '<button type="button" id="btnCloseSessionPopover" style="border:none;background:transparent;color:inherit;cursor:pointer;font-size:1rem;line-height:1;" aria-label="Close">&times;</button></div>' +
          '<div class="usep-sess-list">' + listHtml + "</div>" +
          revokeBtnHtml +
          "</div>"
        : "");

    const badgeBtn = container.querySelector("#btnActiveSessionBadge");
    if (badgeBtn) {
      badgeBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        state.popoverOpen = !state.popoverOpen;
        render();
      });
    }
    const closeBtn = container.querySelector("#btnCloseSessionPopover");
    if (closeBtn) {
      closeBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        state.popoverOpen = false;
        render();
      });
    }
    const revokeBtn = container.querySelector("#btnRevokeOtherSessions");
    if (revokeBtn) {
      revokeBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        revokeOtherDevices(revokeBtn);
      });
    }
  }

  function syncCrossTabLock(accountKey, sessionId) {
    if (!accountKey) return;
    const payload = {
      type: "session_active",
      account_key: accountKey,
      session_id: sessionId || "",
      ts: Date.now(),
    };
    const store = getStorage();
    if (store) {
      try {
        store.setItem(LOCK_STORAGE_KEY, JSON.stringify(payload));
      } catch (_) {}
    }
    if (state.channel) {
      try {
        state.channel.postMessage(payload);
      } catch (_) {}
    }
  }

  async function pollSessions() {
    const win = getWin();
    const fetchFn = typeof fetch === "function" ? fetch : win && win.fetch;
    if (!fetchFn || state.redirecting) return null;

    try {
      const resp = await fetchFn("/api/auth/sessions?bg=1", {
        method: "GET",
        credentials: "same-origin",
        headers: {
          "X-Idle-Ignore": "1",
          "Accept": "application/json",
        },
      });
      if (resp.status === 401) {
        let errBody = {};
        try {
          errBody = await resp.json();
        } catch (_) {}
        if (errBody && errBody.reason === "signed_out_elsewhere") {
          handleSignedOutElsewhere();
        }
        return null;
      }
      if (!resp.ok) return null;
      const data = await resp.json();
      state.accountKey = data.account_key || "";
      state.currentSessionId = data.current_session_id || "";
      state.activeSessions = Array.isArray(data.active_sessions) ? data.active_sessions : [];
      state.otherActiveCount = Number(data.other_active_count || 0);
      syncCrossTabLock(state.accountKey, state.currentSessionId);
      render();
      return data;
    } catch (_) {
      return null;
    }
  }

  async function revokeOtherDevices(btn) {
    const win = getWin();
    const fetchFn = typeof fetch === "function" ? fetch : win && win.fetch;
    if (!fetchFn) return null;

    if (btn) {
      btn.disabled = true;
      btn.textContent = "Signing out other devices...";
    }
    try {
      const csrf = resolveCsrfToken();
      const resp = await fetchFn("/api/auth/sessions/revoke-others", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrf,
        },
        body: JSON.stringify({ _csrf: csrf }),
      });
      if (resp.status === 401) {
        const errBody = await resp.json().catch(function () { return {}; });
        if (errBody && errBody.reason === "signed_out_elsewhere") {
          handleSignedOutElsewhere();
          return null;
        }
      }
      const data = await resp.json().catch(function () { return {}; });
      if (resp.ok && data && data.success) {
        state.activeSessions = Array.isArray(data.active_sessions) ? data.active_sessions : [];
        state.otherActiveCount = Number(data.other_active_count || 0);
        if (state.channel) {
          try {
            state.channel.postMessage({
              type: "sessions_updated",
              account_key: state.accountKey,
              session_id: state.currentSessionId,
            });
          } catch (_) {}
        }
        render();
        return data;
      }
    } catch (_) {}
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Sign Out Other Devices";
    }
    return null;
  }

  function installFetchInterceptor() {
    const win = getWin();
    if (!win || typeof win.fetch !== "function" || state.fetchWrapped) return;
    const origFetch = win.fetch.bind(win);
    state.fetchWrapped = true;
    win.fetch = function () {
      return origFetch.apply(win, arguments).then(function (resp) {
        if (resp && resp.status === 401 && typeof resp.clone === "function") {
          resp.clone().json().then(function (data) {
            if (data && data.reason === "signed_out_elsewhere") {
              handleSignedOutElsewhere();
            }
          }).catch(function () {});
        }
        return resp;
      });
    };
  }

  function handleCrossTabMessage(msg) {
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "signed_out_elsewhere") {
      if (!state.accountKey || msg.account_key === state.accountKey) {
        handleSignedOutElsewhere();
      }
      return;
    }
    if (msg.type === "sessions_updated") {
      pollSessions();
      return;
    }
    if (msg.type === "session_active" && state.accountKey && msg.account_key && msg.account_key !== state.accountKey) {
      pollSessions();
    }
  }

  function stopPolling() {
    if (state.pollTimerId) {
      clearInterval(state.pollTimerId);
      state.pollTimerId = null;
    }
  }

  function init() {
    if (state.initialized) return;
    state.initialized = true;

    installFetchInterceptor();

    const win = getWin();
    const doc = getDoc();

    if (typeof BroadcastChannel === "function") {
      try {
        state.channel = new BroadcastChannel(CHANNEL_NAME);
        state.channel.onmessage = function (ev) {
          handleCrossTabMessage(ev && ev.data);
        };
      } catch (_) {}
    }

    if (win && typeof win.addEventListener === "function") {
      win.addEventListener("storage", function (ev) {
        if (ev && ev.key === LOCK_STORAGE_KEY && ev.newValue) {
          try {
            handleCrossTabMessage(JSON.parse(ev.newValue));
          } catch (_) {}
        }
      });
    }

    if (doc && typeof doc.addEventListener === "function") {
      doc.addEventListener("click", function (ev) {
        if (!state.popoverOpen) return;
        const container = doc.getElementById("activeSessionIndicatorSlot") || doc.getElementById("usepSessionFloatingWrap");
        if (container && !container.contains(ev.target)) {
          state.popoverOpen = false;
          render();
        }
      });
    }

    pollSessions();
    state.pollTimerId = setInterval(pollSessions, POLL_INTERVAL_MS);
  }

  const doc = getDoc();
  if (doc && typeof doc.addEventListener === "function") {
    if (doc.readyState === "loading") {
      doc.addEventListener("DOMContentLoaded", init);
    } else {
      init();
    }
  }

  return {
    init: init,
    pollSessions: pollSessions,
    revokeOtherDevices: revokeOtherDevices,
    stopPolling: stopPolling,
    handleSignedOutElsewhere: handleSignedOutElsewhere,
  };
});
