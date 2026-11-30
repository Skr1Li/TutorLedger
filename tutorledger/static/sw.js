/* Service worker «Журнал уроків»: сторінки відкриваються без інтернету (остання збережена версія).
   Позначки без інтернету ставить у чергу app.js. */
const VERSION = "tl-v19";
const STATIC = ["/static/app.css?v=19", "/static/app.js?v=14", "/static/icon.svg", "/static/icon-192.png",
                "/static/manifest.json", "/offline"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(VERSION).then((c) => c.addAll(STATIC)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin) return;
  // вхід, вихід, Google OAuth і завантаження файлів — лише з мережі
  if (url.pathname.startsWith("/auth") || url.pathname.startsWith("/demo/login") ||
      url.pathname.startsWith("/month/export") || url.pathname === "/login") return;

  if (url.pathname.startsWith("/static/")) {
    event.respondWith(caches.match(req).then((hit) => hit || fetch(req).then((res) => {
      const copy = res.clone();
      caches.open(VERSION).then((c) => c.put(req, copy));
      return res;
    })));
    return;
  }

  if (req.mode === "navigate") {
    // спершу мережа; без неї — остання збережена версія сторінки
    event.respondWith(fetch(req).then((res) => {
      if (res.ok && !res.redirected) {
        const copy = res.clone();
        caches.open(VERSION).then((c) => c.put(req, copy));
      }
      return res;
    }).catch(() => caches.match(req).then((hit) => hit || caches.match("/offline"))));
  }
});
