/* USeP CoE OBE Studio — PWA Service Worker Registration & Install Prompt */
(function () {
  'use strict';

  const DISMISS_KEY = 'usep_pwa_install_dismissed';
  const BANNER_ID = 'usep-pwa-install-banner';
  let deferredPrompt = null;

  function isStandalone() {
    try {
      return (
        (window.matchMedia &&
          window.matchMedia('(display-mode: standalone)').matches) ||
        window.navigator.standalone === true
      );
    } catch (_) {
      return false;
    }
  }

  function isDismissed() {
    try {
      return window.sessionStorage.getItem(DISMISS_KEY) === '1';
    } catch (_) {
      return false;
    }
  }

  function markDismissed() {
    try {
      window.sessionStorage.setItem(DISMISS_KEY, '1');
    } catch (_) {
      // Ignore storage restrictions
    }
  }

  function isIosSafari() {
    try {
      const ua = window.navigator.userAgent || '';
      const isIos =
        /iphone|ipad|ipod/i.test(ua) ||
        (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
      const isSafari =
        /safari/i.test(ua) && !/crios|fxios|opios|edgios|chrome/i.test(ua);
      return isIos && isSafari;
    } catch (_) {
      return false;
    }
  }

  function removeBanner() {
    const existing = document.getElementById(BANNER_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }
  }

  function renderBanner(mode) {
    if (isStandalone() || isDismissed()) return;
    if (!document.body) return;

    removeBanner();

    const banner = document.createElement('div');
    banner.id = BANNER_ID;
    banner.setAttribute('role', 'region');
    banner.setAttribute('aria-label', 'Install USeP OBE Studio App');
    banner.style.cssText = [
      'position:fixed',
      'right:16px',
      'bottom:16px',
      'z-index:9999',
      'display:flex',
      'align-items:center',
      'gap:10px',
      'max-width:calc(100vw - 32px)',
      'padding:10px 14px',
      'border-radius:9999px',
      'background:linear-gradient(135deg,#7f1d1d 0%,#0f172a 100%)',
      'color:#ffffff',
      'border:1px solid rgba(245,158,11,0.55)',
      'box-shadow:0 12px 28px rgba(15,23,42,0.32)',
      'font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif',
      'font-size:13px',
      'line-height:1.3',
    ].join(';');

    const iconImg = document.createElement('img');
    iconImg.src = '/static/icons/icon-192.png';
    iconImg.alt = '';
    iconImg.width = 24;
    iconImg.height = 24;
    iconImg.style.cssText =
      'width:24px;height:24px;border-radius:6px;background:#ffffff;flex-shrink:0;object-fit:contain;';

    const textWrap = document.createElement('div');
    textWrap.style.cssText = 'display:flex;flex-direction:column;gap:1px;min-width:0;';

    const title = document.createElement('span');
    title.textContent = 'Install USeP OBE App';
    title.style.cssText = 'font-weight:700;font-size:13px;white-space:nowrap;';
    textWrap.appendChild(title);

    if (mode === 'ios') {
      const hint = document.createElement('span');
      hint.textContent = 'Tap Share \u2192 Add to Home Screen';
      hint.style.cssText = 'font-size:11px;color:#fde68a;white-space:nowrap;';
      textWrap.appendChild(hint);
    }

    banner.appendChild(iconImg);
    banner.appendChild(textWrap);

    if (mode === 'prompt') {
      const installBtn = document.createElement('button');
      installBtn.type = 'button';
      installBtn.textContent = 'Install';
      installBtn.style.cssText = [
        'border:none',
        'border-radius:9999px',
        'padding:6px 12px',
        'background:#f59e0b',
        'color:#0f172a',
        'font-weight:800',
        'font-size:12px',
        'cursor:pointer',
        'flex-shrink:0',
      ].join(';');
      installBtn.addEventListener('click', function () {
        triggerInstall();
      });
      banner.appendChild(installBtn);
    }

    const dismissBtn = document.createElement('button');
    dismissBtn.type = 'button';
    dismissBtn.textContent = '\u2715';
    dismissBtn.setAttribute('aria-label', 'Dismiss install prompt');
    dismissBtn.style.cssText = [
      'border:none',
      'background:transparent',
      'color:rgba(255,255,255,0.82)',
      'font-size:14px',
      'line-height:1',
      'padding:4px 6px',
      'cursor:pointer',
      'flex-shrink:0',
    ].join(';');
    dismissBtn.addEventListener('click', function () {
      markDismissed();
      removeBanner();
    });
    banner.appendChild(dismissBtn);

    document.body.appendChild(banner);
  }

  function canInstall() {
    return Boolean(deferredPrompt) && !isStandalone();
  }

  async function triggerInstall() {
    if (!deferredPrompt) {
      if (isIosSafari() && !isStandalone()) {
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
        markDismissed();
      }
      return choice || { outcome: 'unknown' };
    } catch (_) {
      removeBanner();
      return { outcome: 'error' };
    }
  }

  function registerServiceWorker() {
    if (!('serviceWorker' in navigator)) return;
    navigator.serviceWorker
      .register('/sw.js', { scope: '/' })
      .catch(function (err) {
        if (typeof console !== 'undefined' && console.warn) {
          console.warn('[UsepPwa] Service worker registration skipped:', err);
        }
      });
  }

  window.addEventListener('beforeinstallprompt', function (event) {
    event.preventDefault();
    deferredPrompt = event;
    renderBanner('prompt');
  });

  window.addEventListener('appinstalled', function () {
    deferredPrompt = null;
    removeBanner();
  });

  function onReady() {
    registerServiceWorker();
    if (isIosSafari() && !isStandalone() && !isDismissed()) {
      renderBanner('ios');
    }
  }

  if (document.readyState === 'complete') {
    onReady();
  } else {
    window.addEventListener('load', onReady);
  }

  window.UsepPwa = {
    triggerInstall: triggerInstall,
    canInstall: canInstall,
    isStandalone: isStandalone,
  };
})();
