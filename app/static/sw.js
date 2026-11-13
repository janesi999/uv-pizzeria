/* Service worker – zámerne jednoduchý.
 * Údaje (objednávky) sa NEukladajú do cache: zdroj pravdy je server v pizzerii.
 * Keď server nie je dostupný, namiesto chyby prehliadača sa ukáže stránka „Server je nedostupný“,
 * ktorá sa sama skúša znova pripojiť.
 */
const CACHE = "uv-offline-v1";
const OFFLINE_URL = "/static/offline.html";

self.addEventListener("install", event => {
  event.waitUntil(caches.open(CACHE).then(c => c.add(OFFLINE_URL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", event => {
  if (event.request.mode !== "navigate") return;  // všetko ostatné ide priamo na server
  event.respondWith(fetch(event.request).catch(() => caches.match(OFFLINE_URL)));
});
