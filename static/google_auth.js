/**
 * USeP Institutional Google Sign-In (@usep.edu.ph)
 * Lazy-loads Firebase App + Auth compat SDK (10.12.5), enforces @usep.edu.ph
 * client-side before sending the Firebase ID token to /auth/google-login or
 * /student/google-login for server-side verification and session creation.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.UsepGoogleAuth = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const FIREBASE_SDK_VERSION = "10.12.5";
  const FIREBASE_APP_URL =
    "https://www.gstatic.com/firebasejs/" + FIREBASE_SDK_VERSION + "/firebase-app-compat.js";
  const FIREBASE_AUTH_URL =
    "https://www.gstatic.com/firebasejs/" + FIREBASE_SDK_VERSION + "/firebase-auth-compat.js";
  const REDIRECT_CTX_KEY = "usep_google_redirect_ctx";
  const REDIRECT_CTX_TTL_MS = 10 * 60 * 1000;

  const AUTH_ERROR_MESSAGES = [
    ["auth/popup-closed-by-user", ""],
    ["auth/cancelled-popup-request", ""],
    [
      "auth/configuration-not-found",
      "Google Sign-In is not configured on this Firebase project yet (auth/configuration-not-found). Please enable Google Sign-In in Firebase Console → Authentication → Sign-in method, or sign in with your institutional credentials above.",
    ],
    [
      "auth/operation-not-allowed",
      "Google Sign-In is currently disabled for this Firebase project. An administrator must enable the Google provider in Firebase Console → Authentication → Sign-in method. Meanwhile, please sign in using your institutional credentials above.",
    ],
    [
      "auth/unauthorized-domain",
      "This domain is not authorized for Google Sign-In (auth/unauthorized-domain). Add this host under Firebase Console → Authentication → Settings → Authorized domains.",
    ],
    [
      "auth/popup-blocked",
      "Your browser blocked the Google Sign-In popup. Please allow popups for this site and try again.",
    ],
    [
      "auth/network-request-failed",
      "Network error while contacting Google Sign-In. Please check your internet connection and try again.",
    ],
    [
      "auth/web-storage-unsupported",
      "Your browser is blocking storage or cookies required for Google Sign-In. Please enable cookies and site data, or sign in using your institutional credentials above.",
    ],
    [
      "auth/operation-not-supported-in-this-environment",
      "Google Sign-In is not supported in this browser environment. Please try a standard browser or sign in using your institutional credentials above.",
    ],
  ];

  let sdkLoadPromise = null;

  function getDoc() {
    if (typeof document !== "undefined" && document) return document;
    return root && root.document ? root.document : null;
  }

  function getWin() {
    if (typeof window !== "undefined" && window) return window;
    return root || globalThis;
  }

  function getNavigator() {
    const win = getWin();
    if (win && win.navigator) return win.navigator;
    if (typeof navigator !== "undefined" && navigator) return navigator;
    return null;
  }

  function getSessionStorage() {
    try {
      const win = getWin();
      if (win && win.sessionStorage) return win.sessionStorage;
      if (typeof sessionStorage !== "undefined" && sessionStorage) return sessionStorage;
    } catch (_) {}
    return null;
  }

  function isMobileBrowser() {
    const nav = getNavigator();
    if (!nav) return false;
    const ua = String(nav.userAgent || nav.vendor || "");
    if (/Android|iPhone|iPad|iPod|IEMobile|Opera Mini|Mobile/i.test(ua)) {
      return true;
    }
    // iPadOS Safari may report a Macintosh UA alongside multi-touch support.
    if (/Macintosh/i.test(ua) && Number(nav.maxTouchPoints || 0) > 1) {
      return true;
    }
    return false;
  }

  function isAllowedUsepEmail(email) {
    const clean = String(email || "").trim().toLowerCase();
    return clean.endsWith("@usep.edu.ph") && clean.indexOf("@") > 0;
  }

  function showError(message) {
    const doc = getDoc();
    if (!doc) return;
    const box = doc.getElementById("googleAuthError");
    if (!box) return;
    if (!message) {
      box.textContent = "";
      box.style.display = "none";
      return;
    }
    box.textContent = String(message);
    box.style.display = "flex";
  }

  function loadScript(src) {
    return new Promise(function (resolve, reject) {
      const doc = getDoc();
      if (!doc) {
        reject(new Error("Document unavailable"));
        return;
      }
      const existing = doc.querySelector('script[src="' + src + '"]');
      if (existing) {
        if (existing.dataset.loaded === "1") {
          resolve();
          return;
        }
        existing.addEventListener("load", function () { resolve(); }, { once: true });
        existing.addEventListener("error", function () {
          reject(new Error("Failed to load " + src));
        }, { once: true });
        return;
      }
      const script = doc.createElement("script");
      script.src = src;
      script.async = true;
      script.onload = function () {
        script.dataset.loaded = "1";
        resolve();
      };
      script.onerror = function () {
        reject(new Error("Failed to load Firebase Auth SDK (" + src + ")"));
      };
      (doc.head || doc.body || doc.documentElement).appendChild(script);
    });
  }

  function loadFirebaseAuthCompat() {
    const win = getWin();
    if (win.firebase && typeof win.firebase.auth === "function") {
      return Promise.resolve(win.firebase);
    }
    if (!sdkLoadPromise) {
      sdkLoadPromise = loadScript(FIREBASE_APP_URL)
        .then(function () { return loadScript(FIREBASE_AUTH_URL); })
        .then(function () {
          const w = getWin();
          if (!w.firebase || typeof w.firebase.auth !== "function") {
            throw new Error("Firebase Auth SDK did not initialize.");
          }
          return w.firebase;
        })
        .catch(function (err) {
          sdkLoadPromise = null;
          throw err;
        });
    }
    return sdkLoadPromise;
  }

  function getFirebaseConfig() {
    const win = getWin();
    const primary = win && win.FIREBASE_WEB_CONFIG;
    const fallback = win && win.__FIREBASE_CONFIG__;
    const raw =
      primary && typeof primary === "object" && Object.keys(primary).length
        ? primary
        : fallback && typeof fallback === "object"
          ? fallback
          : {};
    if (!raw || typeof raw !== "object") return null;
    const apiKey = String(raw.apiKey || "").trim();
    const projectId = String(raw.projectId || "").trim();
    let authDomain = String(raw.authDomain || "").trim();
    if (!authDomain && projectId) {
      authDomain = `${projectId}.firebaseapp.com`;
    }
    if (!apiKey || !projectId || !authDomain) {
      return null;
    }
    return Object.assign({}, raw, {
      apiKey: apiKey,
      projectId: projectId,
      authDomain: authDomain,
    });
  }

  function getAuthErrorCode(err) {
    const explicit = err && err.code ? String(err.code).trim().toLowerCase() : "";
    if (explicit) return explicit;
    const rawMsg =
      typeof err === "string"
        ? err.trim()
        : err && err.message
          ? String(err.message).trim()
          : "";
    if (rawMsg) {
      const m = rawMsg.match(/\(?(auth\/[a-z0-9-]+)\)?/i);
      if (m && m[1]) {
        return m[1].toLowerCase();
      }
    }
    return "";
  }

  function formatAuthErrorMessage(err) {
    const code = getAuthErrorCode(err);
    const rawMsg =
      typeof err === "string"
        ? err.trim()
        : err && err.message
          ? String(err.message).trim()
          : "";
    const normMsg = rawMsg.toLowerCase();

    for (let i = 0; i < AUTH_ERROR_MESSAGES.length; i += 1) {
      const key = AUTH_ERROR_MESSAGES[i][0];
      if (code === key || (normMsg && normMsg.indexOf(key) !== -1)) {
        return AUTH_ERROR_MESSAGES[i][1];
      }
    }
    return rawMsg || "Google Sign-In failed. Please try again.";
  }

  function resolveCsrfToken() {
    const doc = getDoc();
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
    const win = getWin();
    return (win && win.CSRF_TOKEN) || "";
  }

  function syncCsrfToken(token) {
    const clean = typeof token === "string" ? token.trim() : "";
    if (!clean) return "";
    const win = getWin();
    if (
      win &&
      win.UsepAuthSession &&
      typeof win.UsepAuthSession.syncCsrfTokenToDom === "function"
    ) {
      return win.UsepAuthSession.syncCsrfTokenToDom(clean, win);
    }
    try {
      if (win) win.CSRF_TOKEN = clean;
    } catch (_) {}
    const doc = getDoc();
    if (doc && typeof doc.querySelectorAll === "function") {
      try {
        const inputs = doc.querySelectorAll('input[name="_csrf"], input[name="csrf_token"]');
        for (let i = 0; i < inputs.length; i += 1) {
          const el = inputs[i];
          if (!el) continue;
          el.value = clean;
          if (typeof el.setAttribute === "function") {
            el.setAttribute("value", clean);
          }
        }
        const metas = doc.querySelectorAll('meta[name="csrf-token"]');
        for (let j = 0; j < metas.length; j += 1) {
          const meta = metas[j];
          if (meta && typeof meta.setAttribute === "function") {
            meta.setAttribute("content", clean);
          }
        }
      } catch (_) {}
    }
    return clean;
  }

  async function fetchFreshCsrfToken(fetchFn) {
    const win = getWin();
    if (
      win &&
      win.UsepAuthSession &&
      typeof win.UsepAuthSession.refreshCsrfToken === "function"
    ) {
      return await win.UsepAuthSession.refreshCsrfToken({ win: win });
    }
    try {
      const resp = await fetchFn("/api/csrf-token", {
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
      return syncCsrfToken(fresh);
    } catch (_) {
      return "";
    }
  }

  function isCsrfExpiredResponse(status, payload) {
    if (status !== 400 && status !== 403) return false;
    if (!payload || typeof payload !== "object") return false;
    if (payload.error_code === "csrf_expired") return true;
    const errText = typeof payload.error === "string" ? payload.error : "";
    return /security token|csrf/i.test(errText);
  }

  function resolveNextUrl() {
    const doc = getDoc();
    if (doc) {
      const inp = doc.querySelector('input[name="next"]');
      if (inp && inp.value) return inp.value;
    }
    const win = getWin();
    try {
      if (win && win.location && win.location.search) {
        const params = new URLSearchParams(win.location.search);
        return params.get("next") || "";
      }
    } catch (_) {}
    return "";
  }

  function saveRedirectContext(endpoint, nextUrl) {
    const storage = getSessionStorage();
    if (!storage || typeof storage.setItem !== "function") return;
    try {
      storage.setItem(
        REDIRECT_CTX_KEY,
        JSON.stringify({
          endpoint: endpoint || "/auth/google-login",
          next: nextUrl || "",
          ts: Date.now(),
        })
      );
    } catch (_) {}
  }

  function clearRedirectContext() {
    const storage = getSessionStorage();
    if (!storage || typeof storage.removeItem !== "function") return;
    try {
      storage.removeItem(REDIRECT_CTX_KEY);
    } catch (_) {}
  }

  async function safeSignOut(authInstance) {
    if (!authInstance || typeof authInstance.signOut !== "function") return;
    try {
      await authInstance.signOut();
    } catch (_) {}
  }

  async function deleteFirebaseAuthIndexedDb() {
    const win = getWin();
    const idb = win && win.indexedDB;
    if (!idb || typeof idb.deleteDatabase !== "function") return;
    await new Promise(function (resolve) {
      let settled = false;
      const done = function () {
        if (!settled) {
          settled = true;
          resolve();
        }
      };
      const timer = setTimeout(done, 500);
      try {
        const req = idb.deleteDatabase("firebaseLocalStorageDb");
        if (!req) {
          clearTimeout(timer);
          done();
          return;
        }
        req.onsuccess = function () { clearTimeout(timer); done(); };
        req.onerror = function () { clearTimeout(timer); done(); };
        req.onblocked = function () { clearTimeout(timer); done(); };
      } catch (_) {
        clearTimeout(timer);
        done();
      }
    });
  }

  async function signOutFirebase() {
    clearRedirectContext();
    const win = getWin();
    try {
      const fb = win && win.firebase;
      if (fb && typeof fb.auth === "function") {
        const hasApps = !fb.apps || fb.apps.length > 0;
        if (hasApps) {
          await safeSignOut(fb.auth());
        }
      }
    } catch (_) {}
    await deleteFirebaseAuthIndexedDb();
  }

  async function initFirebaseAuth() {
    const fbCfg = getFirebaseConfig();
    if (!fbCfg) {
      return { error: "Missing Firebase config", firebase: null, authInstance: null };
    }
    const firebase = await loadFirebaseAuthCompat();
    if (!firebase.apps || !firebase.apps.length) {
      firebase.initializeApp(fbCfg);
    }
    return { error: null, firebase: firebase, authInstance: firebase.auth() };
  }

  async function completeFirebaseGoogleSession(fbUser, authInstance, targetEndpoint, nextOverride) {
    const endpoint = targetEndpoint || "/auth/google-login";
    const email = fbUser && fbUser.email ? String(fbUser.email).trim().toLowerCase() : "";

    if (!isAllowedUsepEmail(email)) {
      await safeSignOut(authInstance);
      const msg = "Only official @usep.edu.ph institutional Google accounts are permitted.";
      showError(msg);
      return { success: false, error: msg };
    }

    const idToken = await fbUser.getIdToken(true);
    const csrfToken = resolveCsrfToken();
    const nextUrl = nextOverride !== undefined ? nextOverride : resolveNextUrl();

    const win = getWin();
    const fetchFn =
      win && typeof win.fetch === "function"
        ? win.fetch.bind(win)
        : typeof fetch === "function"
          ? fetch
          : null;
    if (!fetchFn) {
      throw new Error("Fetch API unavailable");
    }

    async function postGoogleSession(token) {
      if (token) {
        syncCsrfToken(token);
      }
      const res = await fetchFn(endpoint, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-Requested-With": "fetch",
          "X-CSRF-Token": token,
        },
        body: JSON.stringify({
          id_token: idToken,
          _csrf: token,
          next: nextUrl,
        }),
      });
      let data = {};
      try {
        data = await res.json();
      } catch (_) {}
      return { resp: res, payload: data || {} };
    }

    let result = await postGoogleSession(csrfToken);

    if (isCsrfExpiredResponse(result.resp && result.resp.status, result.payload)) {
      let freshToken = "";
      if (
        result.payload &&
        typeof result.payload.csrf_token === "string" &&
        result.payload.csrf_token.trim()
      ) {
        freshToken = syncCsrfToken(result.payload.csrf_token);
      } else {
        freshToken = await fetchFreshCsrfToken(fetchFn);
      }
      if (freshToken) {
        result = await postGoogleSession(freshToken);
      }
    }

    const resp = result.resp;
    const payload = result.payload;

    if (resp.ok && payload && payload.success) {
      if (win && win.location && typeof win.location.assign === "function") {
        win.location.assign(payload.redirect || "/");
      }
      return payload;
    }

    await safeSignOut(authInstance);

    const errMsg =
      (payload && payload.error) ||
      "Google Sign-In could not be completed. Please ensure your @usep.edu.ph account is enrolled or provisioned.";
    showError(errMsg);
    return { success: false, error: errMsg };
  }

  async function startRedirectSignIn(authInstance, provider, targetEndpoint) {
    saveRedirectContext(targetEndpoint, resolveNextUrl());
    try {
      await authInstance.signInWithRedirect(provider);
      return { success: false, redirecting: true };
    } catch (err) {
      clearRedirectContext();
      throw err;
    }
  }

  function handleAuthCatch(err, authInstance) {
    const code = getAuthErrorCode(err);
    const friendly = formatAuthErrorMessage(err);
    if (
      code === "auth/popup-closed-by-user" ||
      code === "auth/cancelled-popup-request" ||
      friendly === ""
    ) {
      showError("");
      return { success: false, cancelled: true };
    }
    showError(friendly);
    return safeSignOut(authInstance).then(function () {
      return { success: false, error: friendly };
    });
  }

  async function signInWithUSePGoogle(endpoint, triggerBtn) {
    const targetEndpoint = endpoint || "/auth/google-login";
    showError("");

    const originalHtml = triggerBtn ? triggerBtn.innerHTML : "";
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.setAttribute("aria-busy", "true");
    }

    let authInstance = null;
    try {
      await signOutFirebase();
      const init = await initFirebaseAuth();
      if (init.error || !init.authInstance) {
        showError("Firebase Google Sign-In configuration is unavailable.");
        return { success: false, error: "Missing Firebase config" };
      }
      const firebase = init.firebase;
      authInstance = init.authInstance;
      if (authInstance.currentUser) {
        await safeSignOut(authInstance);
      }

      const provider = new firebase.auth.GoogleAuthProvider();
      provider.setCustomParameters({
        hd: "usep.edu.ph",
        prompt: "select_account",
      });

      if (isMobileBrowser() && typeof authInstance.signInWithRedirect === "function") {
        return await startRedirectSignIn(authInstance, provider, targetEndpoint);
      }

      let result;
      try {
        result = await authInstance.signInWithPopup(provider);
      } catch (popupErr) {
        const popupCode = getAuthErrorCode(popupErr);
        if (
          (popupCode === "auth/popup-blocked" ||
            popupCode === "auth/operation-not-supported-in-this-environment") &&
          typeof authInstance.signInWithRedirect === "function"
        ) {
          return await startRedirectSignIn(authInstance, provider, targetEndpoint);
        }
        throw popupErr;
      }

      const fbUser = result && result.user ? result.user : null;
      return await completeFirebaseGoogleSession(fbUser, authInstance, targetEndpoint);
    } catch (err) {
      return await handleAuthCatch(err, authInstance);
    } finally {
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.removeAttribute("aria-busy");
        if (originalHtml) {
          triggerBtn.innerHTML = originalHtml;
        }
      }
    }
  }

  async function handlePendingGoogleRedirect() {
    const storage = getSessionStorage();
    if (!storage || typeof storage.getItem !== "function") {
      return { handled: false };
    }

    let raw = null;
    try {
      raw = storage.getItem(REDIRECT_CTX_KEY);
    } catch (_) {
      return { handled: false };
    }
    if (!raw) {
      return { handled: false };
    }

    clearRedirectContext();

    let ctx = null;
    try {
      ctx = JSON.parse(raw);
    } catch (_) {
      return { handled: false };
    }

    const ts = ctx && typeof ctx.ts === "number" ? ctx.ts : Number(ctx && ctx.ts);
    if (!ctx || !Number.isFinite(ts) || (Date.now() - ts) > REDIRECT_CTX_TTL_MS) {
      return { handled: false };
    }

    let authInstance = null;
    try {
      const init = await initFirebaseAuth();
      if (init.error || !init.authInstance) {
        showError("Firebase Google Sign-In configuration is unavailable.");
        return { handled: true, success: false, error: "Missing Firebase config" };
      }
      authInstance = init.authInstance;
      if (typeof authInstance.getRedirectResult !== "function") {
        return { handled: false };
      }

      const result = await authInstance.getRedirectResult();
      if (result && result.user) {
        const outcome = await completeFirebaseGoogleSession(
          result.user,
          authInstance,
          ctx.endpoint || "/auth/google-login",
          ctx.next
        );
        return Object.assign({ handled: true }, outcome);
      }
      return { handled: true, success: false, cancelled: true };
    } catch (err) {
      const handledErr = await handleAuthCatch(err, authInstance);
      return Object.assign({ handled: true }, handledErr);
    }
  }

  function bindGoogleButtons() {
    const doc = getDoc();
    if (doc && typeof doc.querySelectorAll === "function") {
      const buttons = doc.querySelectorAll("[data-google-signin]");
      buttons.forEach(function (btn) {
        if (btn.dataset.googleBound === "1") return;
        btn.dataset.googleBound = "1";
        btn.addEventListener("click", function () {
          const endpoint = btn.getAttribute("data-endpoint") || "/auth/google-login";
          signInWithUSePGoogle(endpoint, btn);
        });
      });
    }
    handlePendingGoogleRedirect();
  }

  const doc = getDoc();
  if (doc && typeof doc.addEventListener === "function") {
    if (doc.readyState === "loading") {
      doc.addEventListener("DOMContentLoaded", bindGoogleButtons);
    } else {
      bindGoogleButtons();
    }
  }

  return {
    isAllowedUsepEmail: isAllowedUsepEmail,
    isMobileBrowser: isMobileBrowser,
    getFirebaseConfig: getFirebaseConfig,
    formatAuthErrorMessage: formatAuthErrorMessage,
    loadFirebaseAuthCompat: loadFirebaseAuthCompat,
    completeFirebaseGoogleSession: completeFirebaseGoogleSession,
    signInWithUSePGoogle: signInWithUSePGoogle,
    signOutFirebase: signOutFirebase,
    handlePendingGoogleRedirect: handlePendingGoogleRedirect,
    bindGoogleButtons: bindGoogleButtons,
  };
});
