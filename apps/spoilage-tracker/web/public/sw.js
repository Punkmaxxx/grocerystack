// Spoilage Tracker service worker — caches the app shell so both apps can open offline.
const CACHE_NAME = "spoilage-tracker-shell-v99";
const SHELL = [
  "/",
  "/landing.css",
  "/ui.js",
  "/outbox.js",
  "/workflow.js",
  "/workflow.css",
  "/price-batches.js",
  "/price-batches.css",
  "/category-changes.js",
  "/category-changes.css",
  "/camera-scan.js",
  "/camera-scan.css",
  "/vendor/barcode-detector.js",
  "/vendor/zxing_reader.wasm",
  "/spoilage/",
  "/spoilage/style.css",
  "/spoilage/app.js",
  "/inventory/",
  "/inventory/style.css",
  "/inventory/app.js",
  "/inventory/copos-populate.css",
  "/inventory/copos-populate.js",
  "/co-pos/",
  "/co-pos/lib/format.js",
  "/co-pos/lib/plan.js",
  "/co-pos/lib/reference.js",
  "/co-pos/lib/reconcile.js",
  "/co-pos/lib/sell_by.js",
  "/co-pos/lib/registry.js",
  "/co-pos/lib/business_metrics.js",
  "/co-pos/boot-guard.js",
  "/co-pos/style.css",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(
      keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))
    )).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return;
  if (url.pathname.startsWith("/cdn-cgi/")) return;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE_NAME);
    try {
      // Network-first so deploys (shell HTML/CSS/JS) appear immediately when
      // online; the cache is the offline fallback.
      const resp = await fetch(req);
      if (resp && resp.ok) cache.put(req, resp.clone());
      return resp;
    } catch (_) {
      const cached = await cache.match(req);
      if (cached) return cached;
      return new Response("Offline and not cached.", {
        status: 503,
        headers: { "content-type": "text/plain" },
      });
    }
  })());
});
