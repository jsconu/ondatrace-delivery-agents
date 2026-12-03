// Ondatrace service worker: lets the site be installed as an app and shows a plain offline page when
// there's no connection. It deliberately caches nothing else: pages hold private project data, and
// everything but anonymous static files is sent with no-store (webapp/security_headers.py).
const OFFLINE = "/static/offline.html?v=1";
const CACHE = "ondatrace-offline-v1";

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.add(OFFLINE)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  if (event.request.mode !== "navigate") return;
  event.respondWith(fetch(event.request).catch(() => caches.match(OFFLINE)));
});
