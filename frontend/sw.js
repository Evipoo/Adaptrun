const CACHE_NAME = "adaptrun-v5.13.0-swiss-broadsheet-r7";
const STATIC_ASSETS = [
  "/static/styles.css",
  "/static/vendor/chart.umd.min.js",
  "/static/vendor/fonts/BarlowCondensed-700.woff2",
  "/static/vendor/fonts/BarlowCondensed-800.woff2",
  "/static/vendor/fonts/SpaceGrotesk-500.woff2",
  "/static/vendor/fonts/SpaceGrotesk-700.woff2",
  "/static/vendor/fonts/JetBrainsMono-500.woff2",
  "/static/vendor/fonts/JetBrainsMono-700.woff2",
  "/static/app.js",
  "/static/js/state.js",
  "/static/js/api.js",
  "/static/js/glossary.js",
  "/static/js/charts.js",
  "/static/js/weather_curve.js",
  "/static/js/today.js",
  "/static/js/calendar.js",
  "/static/js/plan.js",
  "/static/js/mobility.js",
  "/static/js/stretch_diagrams.js",
  "/static/js/stretch_figure.js",
  "/static/js/lab.js",
  "/static/js/risk_settings.js",
  "/static/js/hr_zones.js",
  "/static/js/daily_plan.js",
  "/static/js/system.js",
  "/static/icon.svg",
  "/static/icon-192.png",
  "/static/icon-512.png",
  "/manifest.json",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => Promise.all(STATIC_ASSETS.map((u) => cache.add(new Request(u, { cache: "no-cache" })))))
      .catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (
    url.pathname.startsWith("/api/")
    || url.pathname === "/login"
    || url.pathname === "/logout"
  ) {
    event.respondWith(fetch(event.request));
    return;
  }
  const req = (event.request.method === "GET" && url.origin === self.location.origin)
    ? new Request(event.request, { cache: "no-cache" })
    : event.request;
  event.respondWith(
    fetch(req)
      .then((resp) => {
        if (resp && resp.status === 200 && !resp.redirected && event.request.method === "GET") {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((c) => c.put(event.request, clone)).catch(() => {});
        }
        return resp;
      })
      .catch(() => caches.match(event.request))
  );
});
