/**
 * USeP OBE Studio — Client Auth & Session Isolation Utilities
 *
 * Ensures logout, account switching, idle timeout, and bfcache restores never
 * retain stale client-side state, timers, in-flight requests, or cached data.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.UsepAuthSession = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const PRESERVED_LOCAL_KEYS = [
    "usep_theme",
    "theme",
    "usep_pwa_install_dismissed_until",
  ];
  const GLOBAL_TIMER_NAMES = [
    "autoSaveTimer",
    "deltaSaveTimer",
    "receiptAckPollTimer",
  ];
  const GLOBAL_CACHE_NAMES = [
    "courseCache",
    "currentCourse",
    "blueprint",
    "currentWorkflow",
  ];

  let bfCacheGuardBound = false;

  function getWin() {
    if (typeof window !== "undefined" && window) return window;
    return root || globalThis;
  }

  function getStorage(name) {
    try {
      const win = getWin();
      if (win && win[name]) return win[name];
      if (name === "sessionStorage" && typeof sessionStorage !== "undefined") {
        return sessionStorage;
      }
      if (name === "localStorage" && typeof localStorage !== "undefined") {
        return localStorage;
      }
    } catch (_) {}
    return null;
  }

  function clearTimers(win) {
    if (!win) return;
    const clearTO =
      typeof win.clearTimeout === "function"
        ? win.clearTimeout.bind(win)
        : typeof clearTimeout === "function"
          ? clearTimeout
          : null;
    const clearIV =
      typeof win.clearInterval === "function"
        ? win.clearInterval.bind(win)
        : typeof clearInterval === "function"
          ? clearInterval
          : null;

    GLOBAL_TIMER_NAMES.forEach(function (name) {
      try {
        const handle = win[name];
        if (handle !== undefined && handle !== null) {
          if (clearTO) clearTO(handle);
          if (clearIV) clearIV(handle);
          win[name] = null;
        }
      } catch (_) {}
    });
  }

  function abortInFlightControllers(win) {
    if (!win) return;
    try {
      const group = win.__usepAbortControllers;
      if (group) {
        if (typeof group.forEach === "function") {
          group.forEach(function (ctrl) {
            try {
              if (ctrl && typeof ctrl.abort === "function") ctrl.abort();
            } catch (_) {}
          });
          if (typeof group.clear === "function") {
            group.clear();
          } else if (Array.isArray(group)) {
            group.length = 0;
          }
        } else if (typeof group === "object") {
          Object.keys(group).forEach(function (key) {
            try {
              const ctrl = group[key];
              if (ctrl && typeof ctrl.abort === "function") ctrl.abort();
            } catch (_) {}
          });
          win.__usepAbortControllers = {};
        }
      }
    } catch (_) {}

    try {
      if (
        win.courseFetchController &&
        typeof win.courseFetchController.abort === "function"
      ) {
        win.courseFetchController.abort();
      }
      if ("courseFetchController" in win) {
        win.courseFetchController = null;
      }
    } catch (_) {}
  }

  function clearMemoryCaches(win) {
    if (!win) return;
    GLOBAL_CACHE_NAMES.forEach(function (name) {
      try {
        const val = win[name];
        if (val && typeof val.clear === "function") {
          val.clear();
        }
        win[name] = null;
      } catch (_) {}
    });
  }

  function clearClientAuthState(opts) {
    const options = opts && typeof opts === "object" ? opts : {};
    const preserveTheme = options.preserveTheme !== false;
    const win = getWin();

    clearTimers(win);
    abortInFlightControllers(win);
    clearMemoryCaches(win);

    const ss = getStorage("sessionStorage");
    if (ss && typeof ss.clear === "function") {
      try {
        ss.clear();
      } catch (_) {}
    }

    const ls = getStorage("localStorage");
    if (ls && typeof ls.clear === "function") {
      try {
        const saved = {};
        if (preserveTheme && typeof ls.getItem === "function") {
          PRESERVED_LOCAL_KEYS.forEach(function (key) {
            try {
              const v = ls.getItem(key);
              if (v !== null && v !== undefined) {
                saved[key] = v;
              }
            } catch (_) {}
          });
        }
        ls.clear();
        if (preserveTheme && typeof ls.setItem === "function") {
          Object.keys(saved).forEach(function (key) {
            try {
              ls.setItem(key, saved[key]);
            } catch (_) {}
          });
        }
      } catch (_) {}
    }
  }

  function resolveCsrfToken(win) {
    try {
      const doc = win && win.document;
      if (doc) {
        const inp = doc.querySelector('input[name="_csrf"]');
        if (inp && inp.value) return inp.value;
        const meta = doc.querySelector('meta[name="csrf-token"]');
        if (meta && meta.getAttribute("content")) {
          return meta.getAttribute("content");
        }
      }
    } catch (_) {}
    return (win && win.CSRF_TOKEN) || "";
  }

  function withTimeout(promise, ms) {
    return new Promise(function (resolve) {
      let done = false;
      const finish = function () {
        if (!done) {
          done = true;
          resolve();
        }
      };
      const timer = setTimeout(finish, ms);
      Promise.resolve(promise)
        .then(function () {
          clearTimeout(timer);
          finish();
        })
        .catch(function () {
          clearTimeout(timer);
          finish();
        });
    });
  }

  async function performLogout(logoutUrl, opts) {
    const win = getWin();
    const options = opts && typeof opts === "object" ? opts : {};
    const targetLogoutUrl = logoutUrl || "/logout";
    const redirectTo = options.redirectTo || "/login?signed_out=1";
    const signOutTimeoutMs =
      typeof options.firebaseTimeoutMs === "number"
        ? options.firebaseTimeoutMs
        : 1500;

    clearClientAuthState({ preserveTheme: options.preserveTheme !== false });

    try {
      if (
        win &&
        win.UsepGoogleAuth &&
        typeof win.UsepGoogleAuth.signOutFirebase === "function"
      ) {
        await withTimeout(win.UsepGoogleAuth.signOutFirebase(), signOutTimeoutMs);
      }
    } catch (_) {}

    const fetchFn =
      win && typeof win.fetch === "function"
        ? win.fetch.bind(win)
        : typeof fetch === "function"
          ? fetch
          : null;

    if (fetchFn) {
      const headers = {};
      const csrf = resolveCsrfToken(win);
      if (csrf) {
        headers["X-CSRF-Token"] = csrf;
      }
      try {
        await fetchFn(targetLogoutUrl, {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: headers,
        });
      } catch (_) {}
    }

    if (win && win.location) {
      if (typeof win.location.replace === "function") {
        win.location.replace(redirectTo);
      } else {
        win.location.href = redirectTo;
      }
    }
  }

  function bindBfCacheGuard() {
    if (bfCacheGuardBound) return false;
    const win = getWin();
    if (!win || typeof win.addEventListener !== "function") return false;
    bfCacheGuardBound = true;
    win.addEventListener("pageshow", function (e) {
      if (e && e.persisted && win.location && typeof win.location.reload === "function") {
        win.location.reload();
      }
    });
    return true;
  }

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    bindBfCacheGuard();
  }

  return {
    clearClientAuthState: clearClientAuthState,
    performLogout: performLogout,
    bindBfCacheGuard: bindBfCacheGuard,
  };
});
