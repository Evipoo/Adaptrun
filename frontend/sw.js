const CACHE_NAME = "adaptrun-v5.12.0-daily-plan";
const STATIC_ASSETS = [
  "/",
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
  "/static/js/recovery.js",
  "/static/js/glossary.js",
  "/static/js/charts.js",
  "/static/js/today.js",
  "/static/js/calendar.js",
  "/static/js/plan.js",
  "/static/js/mobility.js",
  "/static/js/stretch_diagrams.js",
  "/static/js/stretch_figure.js",
  "/static/js/lab.js",
  "/static/js/build_recovery.js",
  "/static/js/daily_plan.js",
  "/static/js/system.js",
  "/static/icon.svg",
  "/manifest.json",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)).catch(() => {}));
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
  if (url.pathname.startsWith("/api/")) {
    event.respondWith(fetch(event.request));
    return;
  }
  event.respondWith(
    fetch(event.request)
      .then((resp) => {
        if (resp && resp.status === 200 && event.request.method === "GET") {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((c) => c.put(event.request, clone)).catch(() => {});
        }
        return resp;
      })
      .catch(() => caches.match(event.request))
  );
});
