/* USeP CoE OBE Studio — PWA Service Worker Registration & Mobile-Only Install Prompt */
(function () {
  'use strict';

  const DISMISS_UNTIL_KEY = 'usep_pwa_install_dismissed_until';
  const DISMISS_COOLDOWN_MS = 604800000; // 7 days
  const BANNER_ID = 'usep-pwa-install-banner';
  const MOBILE_UA_REGEX = /android|webos|iphone|ipad|ipod|blackberry|iemobile|opera mini|mobile|tablet/i;

  let deferredPrompt = null;

  function getWin(winObj) {
    if (winObj) return winObj;
    return typeof window !== 'undefined' ? window : undefined;
  }

  function getNav(navObj, winObj) {
    if (navObj) return navObj;
    const w = getWin(winObj);
    if (w && w.navigator) return w.navigator;
    return typeof navigator !== 'undefined' ? navigator : undefined;
  }

  function isMobileDevice(navObj, winObj) {
    try {
      const nav = getNav(navObj, winObj);
      const win = getWin(winObj);
      if (!nav) return false;

      const ua = String(nav.userAgent || '');
      const platform = String(nav.platform || '');
      const maxTouchPoints = Number(nav.maxTouchPoints || 0);
      const isIpadOs = platform === 'MacIntel' && maxTouchPoints > 1;
      const matchesMobileUa = MOBILE_UA_REGEX.test(ua) || isIpadOs;

      if (nav.userAgentData && typeof nav.userAgentData.mobile === 'boolean') {
        if (nav.userAgentData.mobile === true) return true;
        if (!matchesMobileUa) return false;
      }

      if (matchesMobileUa) return true;

      if (win && typeof win.matchMedia === 'function') {
        const coarsePointer = Boolean(win.matchMedia('(pointer: coarse)').matches);
        const finePointer = Boolean(win.matchMedia('(pointer: fine)').matches);
        const narrowScreen = Boolean(win.matchMedia('(max-width: 1024px)').matches);
        if (coarsePointer && !finePointer && narrowScreen) {
          return true;
        }
      }

      return false;
    } catch (_) {
      return false;
    }
  }

  function isStandalone(winObj, navObj) {
    try {
      const win = getWin(winObj);
      const nav = getNav(navObj, winObj);
      const mediaStandalone =
        win && typeof win.matchMedia === 'function'
          ? Boolean(win.matchMedia('(display-mode: standalone)').matches)
          : false;
      const navStandalone = Boolean(nav && nav.standalone === true);
      return mediaStandalone || navStandalone;
    } catch (_) {
      return false;
    }
  }

  function isDismissCooldownActive(winObj) {
    try {
      const win = getWin(winObj);
      const storage = win && win.localStorage ? win.localStorage : (typeof localStorage !== 'undefined' ? localStorage : null);
      if (!storage || typeof storage.getItem !== 'function') return false;
      const raw = storage.getItem(DISMISS_UNTIL_KEY);
      if (!raw) return false;
      const until = Number(raw);
      return Number.isFinite(until) && until > Date.now();
    } catch (_) {
      return false;
    }
  }

  function setDismissCooldown(winObj) {
    try {
      const win = getWin(winObj);
      const storage = win && win.localStorage ? win.localStorage : (typeof localStorage !== 'undefined' ? localStorage : null);
      if (!storage || typeof storage.setItem !== 'function') return false;
      storage.setItem(DISMISS_UNTIL_KEY, String(Date.now() + DISMISS_COOLDOWN_MS));
      return true;
    } catch (_) {
      return false;
    }
  }

  function isIosSafari(navObj, winObj) {
    try {
      const nav = getNav(navObj, winObj);
      if (!nav) return false;
      const ua = String(nav.userAgent || '');
      const isIos =
        /iphone|ipad|ipod/i.test(ua) ||
        (nav.platform === 'MacIntel' && Number(nav.maxTouchPoints || 0) > 1);
      const isSafari =
        /safari/i.test(ua) && !/crios|fxios|opios|edgios|chrome/i.test(ua);
      return isIos && isSafari;
    } catch (_) {
      return false;
    }
  }

  function isDarkThemeActive() {
    try {
      if (typeof document === 'undefined' || !document.documentElement) return false;
      return document.documentElement.getAttribute('data-theme') === 'dark';
    } catch (_) {
      return false;
    }
  }

  function removeBanner() {
    if (typeof document === 'undefined') return;
    const existing = document.getElementById(BANNER_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }
  }

  function dismissInstallPrompt() {
    setDismissCooldown();
    removeBanner();
    return { dismissed: true, key: DISMISS_UNTIL_KEY };
  }

  function renderBanner(mode) {
    if (typeof document === 'undefined' || !document.body) return false;
    if (!isMobileDevice() || isStandalone() || isDismissCooldownActive()) return false;

    removeBanner();

    const dark = isDarkThemeActive();

    const banner = document.createElement('div');
    banner.id = BANNER_ID;
    banner.className = 'usep-pwa-banner';
    banner.setAttribute('role', 'dialog');
    banner.setAttribute('aria-label', 'Install USeP OBE Studio App');
    banner.setAttribute('data-pwa-mode', mode);
    banner.style.cssText = [
      'position:fixed',
      'left:16px',
      'right:16px',
      'bottom:max(16px, env(safe-area-inset-bottom, 0px))',
      'z-index:9999',
      'display:flex',
      'align-items:center',
      'gap:12px',
      'max-width:440px',
      'margin:0 auto',
      'padding:12px 14px',
      'border-radius:16px',
      dark
        ? 'background:linear-gradient(135deg,#1e293b 0%,#0f172a 100%)'
        : 'background:linear-gradient(135deg,#7f1d1d 0%,#0f172a 100%)',
      'color:#f8fafc',
      dark
        ? 'border:1px solid rgba(251,191,36,0.45)'
        : 'border:1px solid rgba(245,158,11,0.55)',
      dark
        ? 'box-shadow:0 16px 36px rgba(2,6,23,0.65)'
        : 'box-shadow:0 14px 32px rgba(15,23,42,0.34)',
      'font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif',
      'font-size:13px',
      'line-height:1.3',
    ].join(';');

    const iconImg = document.createElement('img');
    iconImg.src = '/static/icons/icon-192.png';
    iconImg.alt = '';
    iconImg.width = 36;
    iconImg.height = 36;
    iconImg.style.cssText =
      'width:36px;height:36px;border-radius:10px;background:#ffffff;flex-shrink:0;object-fit:contain;padding:2px;';

    const textWrap = document.createElement('div');
    textWrap.style.cssText = 'display:flex;flex-direction:column;gap:2px;min-width:0;flex:1;';

    const title = document.createElement('span');
    title.className = 'usep-pwa-title';
    title.textContent = 'Install USeP OBE App';
    title.style.cssText = 'font-weight:700;font-size:13px;color:#f8fafc;';
    textWrap.appendChild(title);

    const subtitle = document.createElement('span');
    subtitle.className = 'usep-pwa-sub';
    if (mode === 'ios') {
      subtitle.textContent = 'Tap Share \u2192 Add to Home Screen';
      subtitle.style.cssText = dark
        ? 'font-size:11px;color:#fde68a;line-height:1.25;'
        : 'font-size:11px;color:#fde68a;line-height:1.25;';
    } else {
      subtitle.textContent = 'Add to your Home Screen for quick access.';
      subtitle.style.cssText = dark
        ? 'font-size:11px;color:#cbd5e1;line-height:1.25;'
        : 'font-size:11px;color:rgba(248,250,252,0.85);line-height:1.25;';
    }
    textWrap.appendChild(subtitle);

    banner.appendChild(iconImg);
    banner.appendChild(textWrap);

    const actions = document.createElement('div');
    actions.style.cssText = 'display:flex;align-items:center;gap:6px;flex-shrink:0;';

    if (mode === 'prompt') {
      const installBtn = document.createElement('button');
      installBtn.type = 'button';
      installBtn.className = 'usep-pwa-btn-install';
      installBtn.textContent = 'Install';
      installBtn.style.cssText = [
        'border:none',
        'border-radius:9999px',
        'padding:7px 13px',
        'background:#f59e0b',
        'color:#0f172a',
        'font-weight:800',
        'font-size:12px',
        'cursor:pointer',
        'white-space:nowrap',
      ].join(';');
      installBtn.addEventListener('click', function () {
        triggerInstall();
      });
      actions.appendChild(installBtn);
    }

    const dismissBtn = document.createElement('button');
    dismissBtn.type = 'button';
    dismissBtn.className = 'usep-pwa-btn-dismiss';
    dismissBtn.textContent = 'Not Now';
    dismissBtn.setAttribute('aria-label', 'Not Now');
    dismissBtn.style.cssText = [
      dark
        ? 'border:1px solid #334155'
        : 'border:1px solid rgba(255,255,255,0.28)',
      'border-radius:9999px',
      dark
        ? 'background:rgba(148,163,184,0.16)'
        : 'background:rgba(255,255,255,0.12)',
      dark ? 'color:#cbd5e1' : 'color:rgba(255,255,255,0.92)',
      'font-size:12px',
      'font-weight:600',
      'line-height:1.2',
      'padding:7px 11px',
      'cursor:pointer',
      'white-space:nowrap',
    ].join(';');
    dismissBtn.addEventListener('click', function () {
      dismissInstallPrompt();
    });
    actions.appendChild(dismissBtn);

    banner.appendChild(actions);
    document.body.appendChild(banner);
    return true;
  }

  function canInstall() {
    return Boolean(deferredPrompt) && isMobileDevice() && !isStandalone();
  }

  async function triggerInstall() {
    if (!isMobileDevice()) {
      return { outcome: 'suppressed_desktop' };
    }
    if (!deferredPrompt) {
      if (isIosSafari() && !isStandalone() && !isDismissCooldownActive()) {
        renderBanner('ios');
      }
      return { outcome: 'unavailable' };
    }
    const promptEvent = deferredPrompt;
    deferredPrompt = null;
    try {
      await promptEvent.prompt();
      const choice = await promptEvent.userChoice;
      removeBanner();
      if (choice && choice.outcome === 'dismissed') {
        setDismissCooldown();
      }
      return choice || { outcome: 'unknown' };
    } catch (_) {
      removeBanner();
      return { outcome: 'error' };
    }
  }

  function registerServiceWorker() {
    if (typeof navigator === 'undefined' || !('serviceWorker' in navigator) || !navigator.serviceWorker) return;
    navigator.serviceWorker
      .register('/sw.js', { scope: '/' })
      .catch(function (err) {
        if (typeof console !== 'undefined' && console.warn) {
          console.warn('[UsepPwa] Service worker registration skipped:', err);
        }
      });
  }

  function onBeforeInstallPrompt(event) {
    if (event && typeof event.preventDefault === 'function') {
      event.preventDefault();
    }
    deferredPrompt = event || null;
    if (isMobileDevice() && !isStandalone() && !isDismissCooldownActive()) {
      renderBanner('prompt');
    } else {
      removeBanner();
    }
  }

  function onAppInstalled() {
    deferredPrompt = null;
    removeBanner();
  }

  function onReady() {
    registerServiceWorker();
    if (isMobileDevice() && isIosSafari() && !isStandalone() && !isDismissCooldownActive()) {
      renderBanner('ios');
    }
  }

  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('beforeinstallprompt', onBeforeInstallPrompt);
    window.addEventListener('appinstalled', onAppInstalled);

    if (typeof document !== 'undefined') {
      if (document.readyState === 'complete') {
        onReady();
      } else {
        window.addEventListener('load', onReady);
      }
    }
  }

  const api = {
    isMobileDevice: isMobileDevice,
    isDismissCooldownActive: isDismissCooldownActive,
    isStandalone: isStandalone,
    canInstall: canInstall,
    triggerInstall: triggerInstall,
    dismissInstallPrompt: dismissInstallPrompt,
    DISMISS_UNTIL_KEY: DISMISS_UNTIL_KEY,
    DISMISS_COOLDOWN_MS: DISMISS_COOLDOWN_MS,
  };

  if (typeof window !== 'undefined') {
    window.UsepPwa = api;
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})();
