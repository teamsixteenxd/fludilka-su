// Флудилка.su — Service Worker для офлайн-режима
const CACHE_NAME = "fludilka-v1";
const STATIC_ASSETS = [
  "/",
  "/static/css/main.css",
  "/static/js/app.js",
  "/static/js/voice.js",
  "/static/js/graffiti.js",
  "/static/img/favicon.svg",
  "/static/img/default_avatar.svg",
  "/static/img/icon-192.svg",
  "/static/img/icon-512.svg",
  "/static/manifest.json",
  "/offline",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS))
  );
});

self.addEventListener("fetch", (event) => {
  event.respondWith(
    caches.match(event.request).then((response) => {
      if (response) {
        return response;
      }
      return fetch(event.request).catch(() => {
        if (event.request.mode === "navigate") {
          return caches.match("/offline");
        }
        return new Response("Офлайн — Флудилка暂时 недоступна.", {
          status: 503,
          headers: { "Content-Type": "text/plain; charset=utf-8" },
        });
      });
    })
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))
      )
    )
  );
});
