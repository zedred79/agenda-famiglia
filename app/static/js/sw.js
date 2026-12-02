// Service worker: cache dell'ultima agenda vista, file statici, notifiche push.
const STATIC_CACHE = "static-v15";
const PAGES_CACHE = "pages-v1";
const CORE = ["/static/css/app.css?v=14", "/static/js/push.js?v=4", "/static/icons/icon-192.png"];
const FONT_HOSTS = ["fonts.googleapis.com", "fonts.gstatic.com"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(STATIC_CACHE).then((c) => c.addAll(CORE)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((k) => k !== STATIC_CACHE && k !== PAGES_CACHE).map((k) => caches.delete(k)),
      ))
      .then(() => self.clients.claim()),
  );
});

const OFFLINE_HTML = `<!doctype html><html lang="it"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark"><title>Offline</title>
<style>@media (prefers-color-scheme: dark){body{background:#121417!important;color:#ECEAE6!important}a{color:#8AB4FF}}</style>
<body style="font:18px system-ui,sans-serif;background:#FBF8F3;color:#1B1F24;padding:40px 20px">
<h1>Sei offline</h1><p>Questa pagina non è ancora stata aperta con la connessione.
Torna a <a href="javascript:history.back()">quella di prima</a> o riprova tra poco.</p></body></html>`;

async function networkFirst(request) {
  const cache = await caches.open(PAGES_CACHE);
  try {
    const response = await fetch(request);
    if (response.ok) cache.put(request, response.clone());
    return response;
  } catch {
    const cached = await cache.match(request);
    return cached || new Response(OFFLINE_HTML, { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } });
  }
}

async function staleWhileRevalidate(request) {
  const cache = await caches.open(STATIC_CACHE);
  const cached = await cache.match(request);
  const network = fetch(request)
    .then((response) => {
      if (response.ok || response.type === "opaque") cache.put(request, response.clone());
      return response;
    })
    .catch(() => cached);
  return cached || network;
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;
  const url = new URL(request.url);

  if (url.origin === self.location.origin) {
    if (url.pathname.startsWith("/p/") && request.mode === "navigate") {
      event.respondWith(networkFirst(request));
    } else if (url.pathname.startsWith("/static/")) {
      event.respondWith(staleWhileRevalidate(request));
    }
    return;
  }
  if (FONT_HOSTS.includes(url.hostname)) {
    event.respondWith(staleWhileRevalidate(request));
  }
});

self.addEventListener("push", (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch { data = { body: event.data && event.data.text() }; }
  event.waitUntil(
    self.registration.showNotification(data.title || "Agenda Famiglia", {
      body: data.body || "",
      icon: "/static/icons/icon-192.png",
      badge: "/static/icons/badge-96.png",
      tag: data.tag || undefined,
      renotify: !!data.tag,
      actions: (data.actions || []).slice(0, 2).map((a) => ({ action: a.action, title: a.title })),
      data: {
        url: data.url || "/",
        actions: Object.fromEntries((data.actions || []).map((a) => [a.action, a.url])),
      },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  const chosen = event.action && data.actions ? data.actions[event.action] : null;
  const target = new URL(chosen || data.url || "/", self.location.origin).href;
  if (chosen && new URL(target).origin !== self.location.origin) {
    // Percorso su Google Maps: apre l'app di navigazione
    event.waitUntil(self.clients.openWindow(target));
    return;
  }
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of windows) {
      if (client.url === target && "focus" in client) return client.focus();
    }
    if (windows.length && "navigate" in windows[0]) {
      await windows[0].navigate(target);
      return windows[0].focus();
    }
    return self.clients.openWindow(target);
  })());
});
