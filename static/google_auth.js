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

  let sdkLoadPromise = null;

  function getDoc() {
    if (typeof document !== "undefined" && document) return document;
    return root && root.document ? root.document : null;
  }

  function getWin() {
    if (typeof window !== "undefined" && window) return window;
    return root || globalThis;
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

  function formatAuthErrorMessage(err) {
    let code = err && err.code ? String(err.code).trim() : "";
    const rawMsg = err && err.message ? String(err.message).trim() : "";
    if (!code && rawMsg) {
      const m = rawMsg.match(/\(?(auth\/[a-z0-9-]+)\)?/i);
      if (m && m[1]) {
        code = m[1].toLowerCase();
      }
    }
    if (code === "auth/popup-closed-by-user" || code === "auth/cancelled-popup-request") {
      return "";
    }
    if (code === "auth/configuration-not-found") {
      return "Google Sign-In is not configured on this Firebase project yet (auth/configuration-not-found). Please enable Google Sign-In in Firebase Console → Authentication → Sign-in method, or sign in with your institutional credentials above.";
    }
    if (code === "auth/operation-not-allowed") {
      return "Google Sign-In provider is currently disabled in Firebase Authentication. Please enable the Google provider in Firebase Console → Authentication → Sign-in method, or sign in with your credentials above.";
    }
    if (code === "auth/unauthorized-domain") {
      return "This domain is not authorized for Google Sign-In (auth/unauthorized-domain). Add this host under Firebase Console → Authentication → Settings → Authorized domains.";
    }
    if (code === "auth/popup-blocked") {
      return "Your browser blocked the Google Sign-In popup. Please allow popups for this site and try again.";
    }
    if (code === "auth/network-request-failed") {
      return "Network error while contacting Google Sign-In. Please check your internet connection and try again.";
    }
    return rawMsg || "Google Sign-In failed. Please try again.";
  }

  function resolveCsrfToken() {
    const doc = getDoc();
    if (doc) {
      const inp = doc.querySelector('input[name="_csrf"]');
      if (inp && inp.value) return inp.value;
      const meta = doc.querySelector('meta[name="csrf-token"]');
      if (meta && meta.getAttribute("content")) return meta.getAttribute("content");
    }
    const win = getWin();
    return (win && win.CSRF_TOKEN) || "";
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

  async function signInWithUSePGoogle(endpoint, triggerBtn) {
    const targetEndpoint = endpoint || "/auth/google-login";
    showError("");

    const fbCfg = getFirebaseConfig();
    if (!fbCfg) {
      showError("Firebase Google Sign-In configuration is unavailable.");
      return { success: false, error: "Missing Firebase config" };
    }

    const originalHtml = triggerBtn ? triggerBtn.innerHTML : "";
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.setAttribute("aria-busy", "true");
    }

    let authInstance = null;
    try {
      const firebase = await loadFirebaseAuthCompat();
      if (!firebase.apps || !firebase.apps.length) {
        firebase.initializeApp(fbCfg);
      }
      authInstance = firebase.auth();

      const provider = new firebase.auth.GoogleAuthProvider();
      provider.setCustomParameters({
        hd: "usep.edu.ph",
        prompt: "select_account",
      });

      const result = await authInstance.signInWithPopup(provider);
      const fbUser = result && result.user ? result.user : null;
      const email = fbUser && fbUser.email ? String(fbUser.email).trim().toLowerCase() : "";

      if (!isAllowedUsepEmail(email)) {
        try {
          await authInstance.signOut();
        } catch (_) {}
        const msg = "Only official @usep.edu.ph institutional Google accounts are permitted.";
        showError(msg);
        return { success: false, error: msg };
      }

      const idToken = await fbUser.getIdToken(true);
      const csrfToken = resolveCsrfToken();
      const nextUrl = resolveNextUrl();

      const win = getWin();
      const fetchFn = typeof fetch === "function" ? fetch : win.fetch.bind(win);
      const resp = await fetchFn(targetEndpoint, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
        },
        body: JSON.stringify({
          id_token: idToken,
          _csrf: csrfToken,
          next: nextUrl,
        }),
      });

      let payload = {};
      try {
        payload = await resp.json();
      } catch (_) {}

      if (resp.ok && payload && payload.success) {
        if (win && win.location && typeof win.location.assign === "function") {
          win.location.assign(payload.redirect || "/");
        }
        return payload;
      }

      try {
        await authInstance.signOut();
      } catch (_) {}

      const errMsg =
        (payload && payload.error) ||
        "Google Sign-In could not be completed. Please ensure your @usep.edu.ph account is enrolled or provisioned.";
      showError(errMsg);
      return { success: false, error: errMsg };
    } catch (err) {
      const code = (err && err.code) || "";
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
      if (authInstance) {
        try {
          await authInstance.signOut();
        } catch (_) {}
      }
      return { success: false, error: friendly };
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

  function bindGoogleButtons() {
    const doc = getDoc();
    if (!doc || typeof doc.querySelectorAll !== "function") return;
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
    getFirebaseConfig: getFirebaseConfig,
    formatAuthErrorMessage: formatAuthErrorMessage,
    loadFirebaseAuthCompat: loadFirebaseAuthCompat,
    signInWithUSePGoogle: signInWithUSePGoogle,
    bindGoogleButtons: bindGoogleButtons,
  };
});
