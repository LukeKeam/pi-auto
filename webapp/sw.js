/* pi-auto cluster service worker.
 *
 * Caches ONLY the app shell (this build's own files). Navigations are
 * network-first with a fallback to the cached index; everything else —
 * /gps/, /latest, /status, any cross-origin API call — passes straight
 * through untouched. A stale position is worse than none, so data is never
 * served from cache.
 *
 * Registered from assets/app.js as ./sw.js (relative), so the same build
 * works at a site root or under a sub-path (e.g. /pwa/ on app.fleet-track.org).
 */
'use strict';

const CACHE = 'pi-auto-cluster-v1';

const SHELL = [
    './',
    './index.html',
    './assets/app.js',
    './assets/cluster.css',
    './manifest.webmanifest',
    './config.json',
    './icons/icon.svg',
    './icons/icon-192.png',
    './icons/icon-512.png',
    './icons/icon-maskable-512.png',
    './icons/apple-touch-icon.png',
];

self.addEventListener('install', (event) => {
    event.waitUntil((async () => {
        const cache = await caches.open(CACHE);
        // addAll would fail the whole install on one 404; cache each piece
        // independently so a missing icon never bricks the shell.
        await Promise.all(SHELL.map(async (url) => {
            try { await cache.add(url); } catch (e) { /* optional asset */ }
        }));
        self.skipWaiting();
    })());
});

self.addEventListener('activate', (event) => {
    event.waitUntil((async () => {
        const names = await caches.keys();
        await Promise.all(names.filter((n) => n !== CACHE).map((n) => caches.delete(n)));
        await self.clients.claim();
    })());
});

self.addEventListener('fetch', (event) => {
    const req = event.request;
    if (req.method !== 'GET') return; // never intercept POST /gps/, /pair/…

    if (req.mode === 'navigate') {
        // Network-first: fresh code when online, cached shell when not.
        event.respondWith((async () => {
            try {
                const fresh = await fetch(req);
                const cache = await caches.open(CACHE);
                cache.put('./index.html', fresh.clone());
                return fresh;
            } catch (e) {
                const cached = await caches.match('./index.html');
                return cached || Response.error();
            }
        })());
        return;
    }

    // Same-origin shell assets: stale-while-revalidate.
    const url = new URL(req.url);
    if (url.origin === self.location.origin) {
        event.respondWith((async () => {
            const cache = await caches.open(CACHE);
            const cached = await cache.match(req);
            const refresh = fetch(req).then((fresh) => {
                cache.put(req, fresh.clone());
                return fresh;
            }).catch(() => null);
            return cached || (await refresh) || Response.error();
        })());
        return;
    }

    // Cross-origin (the fleet-track API, the Pi's local API): pass through.
});
