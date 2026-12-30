// Приложение берём из версионного кэша, фоновое обновление афиши выполняет app.js.
const VERSION = "radar-shell-v10";
const SHELL = ["./", "index.html", "app.css", "app.js?v=20261230-2", "config.js", "manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png"];
const scope = self.registration.scope;
const shellURLs = new Set(SHELL.map(file => new URL(file, scope).href));
const images = "radar-covers-v1";

self.addEventListener("install", event => {
  event.waitUntil((async () => {
    const cache = await caches.open(VERSION);
    await cache.addAll(SHELL.map(file => new Request(new URL(file, scope), {cache:"reload"})));
    await self.skipWaiting();
  })());
});
self.addEventListener("activate", event => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter(k => /^radar-shell-v\d+$/.test(k) && k !== VERSION).map(k => caches.delete(k)));
    await self.clients.claim();
  })());
});

async function cachedResource(request, key, bucket) {
  let cache;
  try {
    cache = await caches.open(bucket);
    const saved = await cache.match(key);
    if (saved) return saved;
  } catch (_) {}
  const response = await fetch(request);
  if (response.ok && cache) {
    try {
      await cache.put(key, response.clone());
      if (bucket === images) {
        const keys = await cache.keys();
        if (keys.length > 200) await Promise.all(keys.slice(0, keys.length - 180).map(k => cache.delete(k)));
      }
    } catch (_) {}
  }
  return response;
}

self.addEventListener("fetch", event => {
  const request = event.request;
  if (request.method !== "GET" || !request.url.startsWith(scope)) return;
  const url = new URL(request.url);
  const root = new URL(scope).pathname;
  if (request.mode === "navigate" && [root, root + "index.html"].includes(url.pathname)) {
    event.respondWith(cachedResource(request, scope, VERSION));
  } else if (shellURLs.has(url.href)) {
    event.respondWith(cachedResource(request, request, VERSION));
  } else if (url.pathname.startsWith(root + "img/")) {
    event.respondWith(cachedResource(request, request, images));
  }
  // JSON идёт напрямую в приложение с условным HTTP-запросом и отдельным хранилищем.
});
