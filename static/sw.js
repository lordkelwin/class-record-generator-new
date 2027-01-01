/* USeP CoE OBE Studio — Auth-Safe Service Worker */
const STATIC_CACHE = 'usep-obe-static-v14';

const PRECACHE_ASSETS = [
  '/offline.html',
  '/manifest.json',
  '/static/usep-design-tokens.css',
  '/static/styles.css',
  '/static/iga_cdio_dashboards.css',
  '/static/coe_logo.png',
  '/static/coe_favicon.png',
  '/static/image1.jpg',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/pwa-register.js',
  '/static/cdio_iga_report.js',
  '/static/curriculum_cdio_map.js',
  '/static/iga_cdio_dashboards.js',
  '/static/approved_syllabus_loader.js',
];

const NETWORK_ONLY_PATHS = [
  '/login',
  '/logout',
  '/auth/google-login',
  '/student',
  '/student/login',
  '/student/logout',
  '/student/google-login',
  '/api/auth/sessions',
  '/api/csrf-token',
  '/api/reports/semestral-program',
  '/change-password',
  '/admin',
  '/dashboard',
  '/attendance',
];

const NETWORK_ONLY_CROSS_ORIGINS = [
  'accounts.google.com',
  'identitytoolkit.googleapis.com',
  'securetoken.googleapis.com',
];

function isNetworkOnlyPath(pathname) {
  if (pathname === '/' || pathname === '/healthz' || pathname.startsWith('/api/')) {
    return true;
  }
  return NETWORK_ONLY_PATHS.some(
    (prefix) => pathname === prefix || pathname.startsWith(prefix + '/')
  );
}

function isHtmlNavigationRequest(request) {
  if (request.mode === 'navigate' || request.destination === 'document') {
    return true;
  }
  const accept = request.headers.get('accept') || '';
  return accept.includes('text/html');
}

function isCacheableStaticAsset(pathname) {
  return pathname.startsWith('/static/') || pathname.startsWith('/fonts/');
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(STATIC_CACHE).then((cache) =>
      Promise.allSettled(
        PRECACHE_ASSETS.map((url) =>
          cache.add(new Request(url, { cache: 'reload' })).catch(() => null)
        )
      )
    )
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key !== STATIC_CACHE)
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const { request } = event;

  // Never intercept or cache non-GET requests (POST, PUT, PATCH, DELETE, etc.)
  if (request.method !== 'GET') {
    return;
  }

  const url = new URL(request.url);

  // Strictly Network-Only (never intercept) for Google & Firebase auth origins
  if (
    NETWORK_ONLY_CROSS_ORIGINS.some(
      (host) => url.hostname === host || url.hostname.endsWith('.' + host)
    )
  ) {
    return;
  }

  // Never intercept non-same-origin requests
  if (url.origin !== self.location.origin) {
    return;
  }

  // Strictly Network-Only for Semestral Program Report (including /narrative, /narrative/regenerate, /export)
  if (url.pathname.startsWith('/api/reports/semestral-program')) {
    event.respondWith(fetch(request, { cache: 'no-store' }));
    return;
  }

  // Strictly Network-Only for API calls (including /api/student-monitoring/ LOA & attachment routes) and health checks
  if (url.pathname.startsWith('/api/') || url.pathname === '/healthz') {
    event.respondWith(fetch(request, { cache: 'no-store' }));
    return;
  }

  // HTML navigations & document requests: Network-Only (never stored in cache),
  // falling back ONLY to /offline.html when network is unreachable.
  if (isHtmlNavigationRequest(request)) {
    event.respondWith(
      fetch(request, { cache: 'no-store' }).catch(() =>
        caches.match('/offline.html').then(
          (cachedOffline) =>
            cachedOffline ||
            new Response('Offline — live connection required.', {
              status: 503,
              statusText: 'Service Unavailable',
              headers: { 'Content-Type': 'text/plain; charset=utf-8' },
            })
        )
      )
    );
    return;
  }

  // Strictly Network-Only for auth, session/CSRF, admin, dashboard, and root dynamic routes
  if (isNetworkOnlyPath(url.pathname)) {
    event.respondWith(fetch(request, { cache: 'no-store' }));
    return;
  }

  // Manifest: Network-First with cache fallback
  if (url.pathname === '/manifest.json') {
    event.respondWith(
      fetch(request)
        .then((response) => {
          if (response && response.ok) {
            const copy = response.clone();
            caches.open(STATIC_CACHE).then((cache) => cache.put(request, copy));
          }
          return response;
        })
        .catch(() => caches.match('/manifest.json'))
    );
    return;
  }

  // Static assets (/static/ and /fonts/): Stale-While-Revalidate
  if (isCacheableStaticAsset(url.pathname)) {
    event.respondWith(
      caches.open(STATIC_CACHE).then((cache) =>
        cache.match(request).then((cached) => {
          const networkFetch = fetch(request)
            .then((response) => {
              if (response && response.ok && response.type === 'basic') {
                cache.put(request, response.clone());
              }
              return response;
            })
            .catch(() => cached);

          return cached || networkFetch;
        })
      )
    );
  }
});
