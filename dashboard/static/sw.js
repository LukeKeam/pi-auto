/* pi-auto service worker.
 *
 * Caches the app shell so the dashboard opens with no network. The live feed
 * (/events) and /api/* are never cached — a stale position is worse than none.
 * Bump VERSION whenever a shell file changes.
 */
'use strict';

const VERSION = 'pi-auto-v9';
const SHELL = [
  '/',
  '/index.html',
  '/style.css',
  '/app.js',
  '/manifest.webmanifest',
  '/icon.svg',
  '/icon-192.png',
  '/icon-512.png',
  '/vendor/leaflet.css',
  '/vendor/leaflet.js',
  '/vendor/images/marker-icon.png',
  '/vendor/images/marker-shadow.png',
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(VERSION).then(cache => cache.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(key => key !== VERSION).map(key => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);

  // Live data and health checks always go to the network.
  if (url.pathname === '/events' || url.pathname.indexOf('/api/') === 0) return;

  // Navigations: network first, fall back to the cached shell when offline.
  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request)
        .then(response => {
          const copy = response.clone();
          caches.open(VERSION).then(cache => cache.put('/', copy));
          return response;
        })
        .catch(() => caches.match('/').then(hit => hit || caches.match('/index.html')))
    );
    return;
  }

  // Same-origin assets: cache first, refresh in the background.
  if (url.origin === self.location.origin) {
    event.respondWith(
      caches.match(request).then(hit => {
        const network = fetch(request).then(response => {
          if (response && response.ok) {
            const copy = response.clone();
            caches.open(VERSION).then(cache => cache.put(request, copy));
          }
          return response;
        }).catch(() => hit);
        return hit || network;
      })
    );
  }
});
