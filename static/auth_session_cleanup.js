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
  let loginCsrfAutoRefreshBound = false;
  let loginRefreshListenersBound = false;

  function isLoginPage(win) {
    try {
      const pathname =
        win && win.location && typeof win.location.pathname === "string"
          ? win.location.pathname
          : "";
      return /\/(?:student\/)?login\/?$/i.test(pathname);
    } catch (_) {
      return false;
    }
  }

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
      if (doc && typeof doc.querySelector === "function") {
        const inp = doc.querySelector('input[name="_csrf"]');
        if (inp && inp.value) return inp.value;
        const altInp = doc.querySelector('input[name="csrf_token"]');
        if (altInp && altInp.value) return altInp.value;
        const meta = doc.querySelector('meta[name="csrf-token"]');
        if (meta && typeof meta.getAttribute === "function" && meta.getAttribute("content")) {
          return meta.getAttribute("content");
        }
      }
    } catch (_) {}
    return (win && win.CSRF_TOKEN) || "";
  }

  function syncCsrfTokenToDom(token, winOverride) {
    const clean = typeof token === "string" ? token.trim() : "";
    if (!clean) return "";
    const win = winOverride || getWin();
    try {
      if (win) {
        win.CSRF_TOKEN = clean;
      }
    } catch (_) {}
    try {
      const doc = win && win.document;
      if (doc && typeof doc.querySelectorAll === "function") {
        const inputs = doc.querySelectorAll('input[name="_csrf"], input[name="csrf_token"]');
        if (inputs && inputs.length) {
          for (let i = 0; i < inputs.length; i += 1) {
            const el = inputs[i];
            if (!el) continue;
            el.value = clean;
            if (typeof el.setAttribute === "function") {
              el.setAttribute("value", clean);
            }
          }
        }
        const metas = doc.querySelectorAll('meta[name="csrf-token"]');
        if (metas && metas.length) {
          for (let j = 0; j < metas.length; j += 1) {
            const meta = metas[j];
            if (meta && typeof meta.setAttribute === "function") {
              meta.setAttribute("content", clean);
            }
          }
        }
      }
    } catch (_) {}
    return clean;
  }

  function getFetchFn(win) {
    if (win && typeof win.fetch === "function") {
      return win.fetch.bind(win);
    }
    if (typeof fetch === "function") {
      return fetch;
    }
    return null;
  }

  async function refreshCsrfToken(opts) {
    const options = opts && typeof opts === "object" ? opts : {};
    const win = options.win || getWin();
    const fetchFn = getFetchFn(win);
    if (!fetchFn) return "";

    const url = options.rotate ? "/api/csrf-token?rotate=1" : "/api/csrf-token";
    try {
      const resp = await fetchFn(url, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: {
          Accept: "application/json",
          "X-Requested-With": "fetch",
        },
      });
      if (!resp || !resp.ok) return "";
      const data = await resp.json();
      const fresh =
        data && typeof data.csrf_token === "string" ? data.csrf_token.trim() : "";
      if (!fresh) return "";
      return syncCsrfTokenToDom(fresh, win);
    } catch (_) {
      return "";
    }
  }

  function showInlineFormError(form, message, win) {
    const text = String(
      message || "Unable to sign in right now. Please try again."
    ).trim();
    const doc = (form && form.ownerDocument) || (win && win.document);
    if (!form || !doc) return;

    // Remove or hide any prior server-rendered error alert immediately preceding the form
    try {
      const parent = form.parentNode;
      if (parent && typeof parent.querySelectorAll === "function") {
        const siblingAlerts = parent.querySelectorAll(".alert.alert-error");
        for (let i = 0; i < siblingAlerts.length; i += 1) {
          const el = siblingAlerts[i];
          if (el && el.getAttribute && el.getAttribute("data-login-error") === "1") {
            continue;
          }
          if (el && el.id === "googleAuthError") {
            continue;
          }
          if (el && el.style) {
            el.style.display = "none";
          }
        }
      }
    } catch (_) {}

    let box = null;
    try {
      if (typeof form.querySelector === "function") {
        box = form.querySelector('.alert.alert-error[role="alert"]');
      }
    } catch (_) {}

    if (!box && typeof doc.createElement === "function") {
      box = doc.createElement("div");
      box.className = "alert alert-error";
      if (typeof box.setAttribute === "function") {
        box.setAttribute("role", "alert");
        box.setAttribute("data-login-error", "1");
      }
      if (typeof form.insertBefore === "function") {
        form.insertBefore(box, form.firstChild || null);
      } else if (typeof form.appendChild === "function") {
        form.appendChild(box);
      }
    }
    if (box) {
      box.textContent = text;
      if (box.style) {
        box.style.display = "flex";
      }
    }
  }

  function clearInlineFormError(form) {
    if (!form || typeof form.querySelector !== "function") return;
    try {
      const box = form.querySelector('.alert.alert-error[role="alert"][data-login-error="1"]');
      if (box) {
        box.textContent = "";
        if (box.style) box.style.display = "none";
      }
    } catch (_) {}
  }

  function buildLoginRequestBody(form, csrfToken, win) {
    const FormDataCtor =
      (win && typeof win.FormData === "function" && win.FormData) ||
      (typeof FormData === "function" ? FormData : null);

    if (FormDataCtor) {
      try {
        const fd = new FormDataCtor(form);
        if (csrfToken && typeof fd.set === "function") {
          fd.set("_csrf", csrfToken);
          if (typeof fd.has === "function" && fd.has("csrf_token")) {
            fd.set("csrf_token", csrfToken);
          }
        }
        return fd;
      } catch (_) {}
    }

    const params = new URLSearchParams();
    try {
      if (form && typeof form.querySelectorAll === "function") {
        const fields = form.querySelectorAll("input, select, textarea");
        for (let i = 0; i < fields.length; i += 1) {
          const el = fields[i];
          if (!el || !el.name || el.disabled) continue;
          const type = String(el.type || "").toLowerCase();
          if ((type === "checkbox" || type === "radio") && !el.checked) continue;
          params.set(el.name, el.value == null ? "" : String(el.value));
        }
      }
    } catch (_) {}
    if (csrfToken) {
      params.set("_csrf", csrfToken);
      if (params.has("csrf_token")) {
        params.set("csrf_token", csrfToken);
      }
    }
    return params;
  }

  function hasSignedOutOrReasonQuery(win) {
    try {
      const search = win && win.location && win.location.search;
      if (!search) return false;
      const params = new URLSearchParams(search);
      return params.has("signed_out") || params.has("reason");
    } catch (_) {
      return false;
    }
  }

  function isCsrfExpiredError(status, payload) {
    if (status !== 400 && status !== 403) return false;
    return !!(payload && typeof payload === "object" && payload.error_code === "csrf_expired");
  }

  function bindLoginCsrfAutoRefresh(formSelector) {
    const win = getWin();
    const doc = win && win.document;
    const selector = formSelector || 'form[action*="login"]';
    loginCsrfAutoRefreshBound = true;

    if (!loginRefreshListenersBound && win && typeof win.addEventListener === "function") {
      loginRefreshListenersBound = true;
      win.addEventListener("pageshow", function () {
        refreshCsrfToken({ win: win });
      });
      if (doc && typeof doc.addEventListener === "function") {
        doc.addEventListener("visibilitychange", function () {
          if (doc.visibilityState === "visible") {
            refreshCsrfToken({ win: win });
          }
        });
      }
    }

    if (hasSignedOutOrReasonQuery(win)) {
      refreshCsrfToken({ win: win });
    }

    if (!doc || typeof doc.querySelector !== "function") return false;
    const form = doc.querySelector(selector);
    if (!form) return false;
    if (form.dataset && form.dataset.csrfSubmitBound === "1") return true;
    if (form.dataset) form.dataset.csrfSubmitBound = "1";

    if (typeof form.addEventListener !== "function") return false;

    form.addEventListener("submit", async function (event) {
      const fetchFn = getFetchFn(win);
      clearClientAuthState({ preserveTheme: true });

      if (!fetchFn) {
        return;
      }

      if (event && typeof event.preventDefault === "function") {
        event.preventDefault();
      }
      if (form.dataset && form.dataset.submitting === "1") {
        return;
      }
      if (form.dataset) {
        form.dataset.submitting = "1";
      }

      const submitBtn =
        typeof form.querySelector === "function"
          ? form.querySelector('button[type="submit"], input[type="submit"]')
          : null;
      if (submitBtn) {
        submitBtn.disabled = true;
        if (typeof submitBtn.setAttribute === "function") {
          submitBtn.setAttribute("aria-busy", "true");
        }
      }

      clearInlineFormError(form);

      const actionUrl =
        (typeof form.getAttribute === "function" && form.getAttribute("action")) ||
        form.action ||
        (win && win.location && win.location.pathname) ||
        "/login";

      async function sendLoginPost(token) {
        if (token) {
          syncCsrfTokenToDom(token, win);
        }
        const headers = {
          Accept: "application/json",
          "X-Requested-With": "fetch",
        };
        if (token) {
          headers["X-CSRF-Token"] = token;
        }
        const body = buildLoginRequestBody(form, token, win);
        const resp = await fetchFn(actionUrl, {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: headers,
          body: body,
        });
        let payload = {};
        try {
          if (resp && typeof resp.json === "function") {
            payload = await resp.json();
          }
        } catch (_) {
          payload = {};
        }
        return { resp: resp, payload: payload || {} };
      }

      try {
        let csrfToken = resolveCsrfToken(win);
        let result = await sendLoginPost(csrfToken);

        if (isCsrfExpiredError(result.resp && result.resp.status, result.payload)) {
          let freshToken = "";
          if (
            result.payload &&
            typeof result.payload.csrf_token === "string" &&
            result.payload.csrf_token.trim()
          ) {
            freshToken = syncCsrfTokenToDom(result.payload.csrf_token, win);
          } else {
            freshToken = await refreshCsrfToken({ win: win });
          }
          if (freshToken) {
            result = await sendLoginPost(freshToken);
          }
        }

        const resp = result.resp;
        const payload = result.payload;

        if (resp && resp.ok && payload && payload.success) {
          const target = payload.redirect || "/";
          if (win && win.location) {
            if (typeof win.location.assign === "function") {
              win.location.assign(target);
            } else {
              win.location.href = target;
            }
          }
          return;
        }

        if (resp && resp.redirected && resp.url) {
          if (win && win.location && typeof win.location.assign === "function") {
            win.location.assign(resp.url);
          }
          return;
        }

        const errMsg =
          (payload && payload.error) ||
          "Sign-in failed. Please verify your credentials and try again.";
        showInlineFormError(form, errMsg, win);
      } catch (_) {
        showInlineFormError(
          form,
          "Network error while signing in. Please check your connection and try again.",
          win
        );
      } finally {
        if (form.dataset) {
          form.dataset.submitting = "0";
        }
        if (submitBtn) {
          submitBtn.disabled = false;
          if (typeof submitBtn.removeAttribute === "function") {
            submitBtn.removeAttribute("aria-busy");
          }
        }
      }
    });

    return true;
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

    const fetchFn = getFetchFn(win);

    if (fetchFn) {
      const headers = {
        "X-Requested-With": "fetch",
        Accept: "application/json",
      };
      const csrf = resolveCsrfToken(win);
      if (csrf) {
        headers["X-CSRF-Token"] = csrf;
      }
      try {
        await fetchFn(targetLogoutUrl, {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          redirect: "manual",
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
      if (e && e.persisted) {
        if (loginCsrfAutoRefreshBound || isLoginPage(win)) {
          if (!loginRefreshListenersBound) {
            refreshCsrfToken({ win: win });
          }
          return;
        }
        if (win.location && typeof win.location.reload === "function") {
          win.location.reload();
        }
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
    syncCsrfTokenToDom: syncCsrfTokenToDom,
    refreshCsrfToken: refreshCsrfToken,
    bindLoginCsrfAutoRefresh: bindLoginCsrfAutoRefresh,
  };
});
