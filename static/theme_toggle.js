/**
 * USeP College of Engineering — Night / Light Theme Manager
 * Persists user preference in localStorage["usep_theme"] across sessions & sign-out.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof window !== "undefined") {
    window.UsepTheme = api;
  }
  if (root && typeof root === "object") {
    root.UsepTheme = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const STORAGE_KEY = "usep_theme";
  const VALID_THEMES = { light: true, dark: true };

  function getDoc() {
    if (typeof document !== "undefined" && document) return document;
    if (root && root.document) return root.document;
    return null;
  }

  function getStorage(kind) {
    try {
      const store = kind === "session"
        ? (typeof sessionStorage !== "undefined" ? sessionStorage : root && root.sessionStorage)
        : (typeof localStorage !== "undefined" ? localStorage : root && root.localStorage);
      return store || null;
    } catch (_) {
      return null;
    }
  }

  function normalizeTheme(value) {
    const raw = String(value || "").trim().toLowerCase();
    return VALID_THEMES[raw] ? raw : "light";
  }

  function applyThemeToDocument(theme) {
    const doc = getDoc();
    if (!doc || !doc.documentElement) return;
    const html = doc.documentElement;
    if (typeof html.setAttribute === "function") {
      html.setAttribute("data-theme", theme);
    }
    if (html.dataset) {
      html.dataset.theme = theme;
    } else {
      html.dataset = { theme: theme };
    }
  }

  function getTheme() {
    const ls = getStorage("local");
    if (ls) {
      try {
        const stored = ls.getItem(STORAGE_KEY);
        if (stored && VALID_THEMES[String(stored).toLowerCase()]) {
          return normalizeTheme(stored);
        }
      } catch (_) {}
    }
    const doc = getDoc();
    if (doc && doc.documentElement) {
      const attr = (doc.documentElement.dataset && doc.documentElement.dataset.theme) ||
        (typeof doc.documentElement.getAttribute === "function" ? doc.documentElement.getAttribute("data-theme") : "");
      if (attr && VALID_THEMES[String(attr).toLowerCase()]) {
        return normalizeTheme(attr);
      }
    }
    return "light";
  }

  function syncButtons(themeOverride) {
    const doc = getDoc();
    if (!doc || typeof doc.querySelectorAll !== "function") return;
    const activeTheme = themeOverride ? normalizeTheme(themeOverride) : getTheme();
    const isDark = activeTheme === "dark";
    const buttons = doc.querySelectorAll("[data-theme-toggle], #btnThemeToggle");
    buttons.forEach(function (btn) {
      if (!btn) return;
      if (typeof btn.setAttribute === "function") {
        btn.setAttribute("aria-pressed", isDark ? "true" : "false");
        btn.setAttribute("title", isDark ? "Switch to Light Mode" : "Switch to Night Mode");
      }
      const isCompact = Boolean(
        (btn.dataset && btn.dataset.themeCompact === "1") ||
        (btn.classList && btn.classList.contains("sp-theme-btn-compact"))
      );
      if (isCompact) {
        btn.textContent = isDark ? "☀️ Light" : "🌙 Night";
      } else {
        btn.textContent = isDark ? "☀️ Light Mode" : "🌙 Night Mode";
      }
    });
  }

  function setTheme(theme) {
    const next = normalizeTheme(theme);
    applyThemeToDocument(next);
    const ls = getStorage("local");
    if (ls) {
      try {
        ls.setItem(STORAGE_KEY, next);
      } catch (_) {}
    }
    syncButtons(next);
    try {
      const win = typeof window !== "undefined" ? window : root;
      if (win && typeof win.dispatchEvent === "function" && typeof CustomEvent === "function") {
        win.dispatchEvent(new CustomEvent("usep:themechange", { detail: { theme: next } }));
      }
    } catch (_) {}
    return next;
  }

  function toggle() {
    const current = getTheme();
    return setTheme(current === "dark" ? "light" : "dark");
  }

  function clearStoragePreservingTheme() {
    const ls = getStorage("local");
    const ss = getStorage("session");
    let savedTheme = null;
    if (ls) {
      try {
        const raw = ls.getItem(STORAGE_KEY);
        if (raw && VALID_THEMES[String(raw).toLowerCase()]) {
          savedTheme = normalizeTheme(raw);
        }
      } catch (_) {}
    }
    if (ss) {
      try {
        ss.clear();
      } catch (_) {}
    }
    if (ls) {
      try {
        ls.clear();
        if (savedTheme) {
          ls.setItem(STORAGE_KEY, savedTheme);
        }
      } catch (_) {}
    }
    return savedTheme || getTheme();
  }

  function bindToggleButtons() {
    const doc = getDoc();
    if (!doc || typeof doc.querySelectorAll !== "function") return;
    const buttons = doc.querySelectorAll("[data-theme-toggle], #btnThemeToggle");
    buttons.forEach(function (btn) {
      if (!btn) return;
      const inlineOnClick = typeof btn.getAttribute === "function" ? (btn.getAttribute("onclick") || "") : "";
      if (inlineOnClick.indexOf("UsepTheme") !== -1) {
        return;
      }
      if (btn.dataset && btn.dataset.themeBound === "1") {
        return;
      }
      if (btn.dataset) {
        btn.dataset.themeBound = "1";
      }
      if (typeof btn.addEventListener === "function") {
        btn.addEventListener("click", function (evt) {
          if (evt && typeof evt.preventDefault === "function") {
            evt.preventDefault();
          }
          toggle();
        });
      }
    });
    syncButtons();
  }

  // Immediate FOUC-prevention sync on script load
  applyThemeToDocument(getTheme());

  const doc = getDoc();
  if (doc) {
    if (doc.readyState && doc.readyState !== "loading") {
      bindToggleButtons();
    } else if (typeof doc.addEventListener === "function") {
      doc.addEventListener("DOMContentLoaded", bindToggleButtons);
    }
  }

  if (root && typeof root.addEventListener === "function") {
    root.addEventListener("storage", function (evt) {
      if (evt && evt.key === STORAGE_KEY) {
        const synced = normalizeTheme(evt.newValue);
        applyThemeToDocument(synced);
        syncButtons(synced);
      }
    });
  }

  return {
    getTheme: getTheme,
    setTheme: setTheme,
    toggle: toggle,
    syncButtons: syncButtons,
    clearStoragePreservingTheme: clearStoragePreservingTheme
  };
});
