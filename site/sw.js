// Офлайн-режим: оболочка приложения из кэша, данные — сначала из сети.
const VERSION = "afisha-v9";
const SHELL = ["./", "index.html", "app.css", "app.js?v=20261230", "config.js", "manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(VERSION).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

async function networkFirst(request, url) {
  const cache = await caches.open(VERSION);
  const key = request.mode === "navigate" && (url.pathname === new URL(self.registration.scope).pathname || url.pathname.endsWith("/index.html")) ? new URL("./", self.registration.scope).href : request;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 12000);
  let response;
  try {
    response = await fetch(request, { signal: controller.signal, cache: "no-cache" });
    if (!response.ok) return (await cache.match(key)) || response;
    if (url.pathname.endsWith("/data/events.json")) {
      const data = await response.clone().json();
      if (!Array.isArray(data.events)) throw new Error("Invalid event list");
    }
    try { await cache.put(key, response.clone()); } catch (_) { /* Storage may be full. */ }
    return response;
  } catch (_) {
    return (await cache.match(key)) || Response.error();
  } finally {
    clearTimeout(timer);
  }
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || !url.href.startsWith(self.registration.scope)) return;
  const asset = /\.(json|ics|html|js|css)$/.test(url.pathname);
  if (request.mode === "navigate" || asset) {
    event.respondWith(networkFirst(request, url));
    return;
  }
  event.respondWith((async () => {
    const cache = await caches.open(VERSION);
    const hit = await cache.match(request);
    if (hit) return hit;
    const response = await fetch(request);
    if (response.ok && url.pathname.includes("/img/")) {
      try { await cache.put(request, response.clone()); } catch (_) {}
    }
    return response;
  })());
});
