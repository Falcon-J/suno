// Suno service worker: makes the app installable, opens instantly, and focuses it from a call alert.
// It never caches /api: live calls and the call log are always fresh.
const CACHE = "suno-shell-v5";
const SHELL = [
  "/app/",
  "/app/static/app.css",
  "/app/static/face.js",
  "/app/static/app.js",
  "/app/static/fonts/pixelify-sans.woff2",
  "/app/static/fonts/google-sans-flex.woff2",
  "/app/static/icon-192.png",
];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

// Network first, so a deploy shows up right away; the cache is only for when you're offline.
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || !url.pathname.startsWith("/app/") || url.search) return;
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(e.request, copy));
        }
        return res;
      })
      .catch(() => caches.match(e.request))
  );
});

// ---------- push: Suno rings your phone even when the app is closed ----------

self.addEventListener("push", (e) => {
  let msg = {};
  try {
    msg = e.data ? e.data.json() : {};
  } catch (_) {}
  let title, opts;
  if (msg.type === "screen") {
    title = (msg.who || "Someone") + (msg.vip ? " (important)" : "") + " is calling";
    opts = {
      body: (msg.about ? msg.about + "\n" : "") + "Suno takes a message in " + (msg.timeout_s || 25) + "s",
      tag: "screen-" + msg.id,
      renotify: true,
      requireInteraction: true,
      vibrate: [400, 150, 400, 150, 400, 150, 400],
      actions: [
        { action: "put_through", title: "Take it" },
        { action: "message", title: "Get a message" },
      ],
      data: { path: "/push/decide", key: "decision", id: msg.id, url: "/app/" },
    };
  } else if (msg.type === "lead" || msg.type === "summary") {
    title = msg.title;
    opts = {
      body: msg.body || "",
      tag: "call-" + msg.id,
      renotify: true,
      vibrate: [300, 150, 300],
      actions: [{ action: "called_back", title: "Called back" }],
      data: { path: "/push/handled", key: "action", id: msg.id, url: "/app/#call/" + encodeURIComponent(msg.id) },
    };
    if (msg.type === "lead") opts.actions.push({ action: "not_a_lead", title: "Not a lead" });
  } else {
    title = msg.title || "Suno";
    opts = { body: msg.body || "", data: { url: "/app/" } };
  }
  opts.icon = "/app/static/icon-192.png";
  opts.badge = "/app/static/icon-192.png";
  e.waitUntil(self.registration.showNotification(title, opts));
});

/** A button on the notification: tell the server, then say what happened in its place. */
async function act(data, action, tag) {
  const sub = await self.registration.pushManager.getSubscription();
  let body = "Couldn't reach Suno. Open the app instead.";
  try {
    const res = await fetch(data.path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint: sub.endpoint, id: data.id, [data.key]: action }),
    });
    if (res.ok) body = (await res.json()).toast;
  } catch (_) {}
  await self.registration.showNotification("Suno", { body, tag, icon: "/app/static/icon-192.png", silent: true, data: { url: data.url } });
}

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const data = e.notification.data || {};
  if (e.action && data.path) {
    e.waitUntil(act(data, e.action, e.notification.tag));
    return;
  }
  const target = data.url || "/app/";
  e.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((wins) => {
      for (const w of wins) {
        if (w.url.includes("/app/")) {
          w.navigate(target).catch(() => {});
          return w.focus();
        }
      }
      return self.clients.openWindow(target);
    })
  );
});
