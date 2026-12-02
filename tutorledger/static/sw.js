/* Service worker of «Журнал уроків»: pages open without internet (the last saved version).
   Marks made offline are queued by app.js. */
const VERSION = "tl-v30";
const STATIC = ["/static/app.css?v=28", "/static/app.js?v=21", "/static/icon.svg", "/static/icon-192.png",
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
  // sign-in, sign-out, Google OAuth and file downloads — network only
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
    // network first; without it — the last saved version of the page. While the journal is being updated the
    // proxy in front of it answers 502–504: that also gets the saved page instead of a bare error.
    event.respondWith(fetch(req).then((res) => {
      if (res.status >= 502 && res.status <= 504) return saved(req);
      if (res.ok && !res.redirected) {
        const copy = res.clone();
        caches.open(VERSION).then((c) => c.put(req, copy));
      }
      return res;
    }).catch(() => saved(req)));
  }
});

/* The saved copy of a page (or the /offline page), marked with <meta name="tl-saved"> so app.js can say that it
   is an old copy and reload the page once the server answers again. A marker, not a script: the copy keeps the
   Content-Security-Policy it was saved with, and its nonce matches only the scripts that were on the page. */
function saved(req) {
  return caches.match(req).then((hit) => hit || caches.match("/offline")).then((hit) => {
    if (!hit) {
      return new Response("Журнал зараз не відповідає. Спробуйте за кілька хвилин.",
        { status: 503, headers: { "Content-Type": "text/plain; charset=utf-8" } });
    }
    const headers = { "Content-Type": "text/html; charset=utf-8" };
    const csp = hit.headers.get("Content-Security-Policy");
    if (csp) headers["Content-Security-Policy"] = csp;
    return hit.text().then((html) => new Response(
      html.replace("<head>", '<head><meta name="tl-saved" content="1">'), { headers }));
  });
}
