// Suno service worker: makes the app installable, opens instantly, and focuses it from a call alert.
// It never caches /api: live calls and the call log are always fresh.
const CACHE = "suno-shell-v3";
const SHELL = [
  "/app/",
  "/app/static/app.css",
  "/app/static/app.js",
  "/app/static/icon-192.png",
  "/app/static/manifest.webmanifest",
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
  if (e.request.method !== "GET" || url.origin !== location.origin || !url.pathname.startsWith("/app/")) return;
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
    title = "🔔 " + (msg.who || "Someone is calling") + (msg.vip ? " ⭐" : "");
    opts = {
      body: (msg.about ? msg.about + "\n" : "") + "Suno takes a message in " + (msg.timeout_s || 25) + "s",
      tag: "screen-" + msg.id,
      renotify: true,
      requireInteraction: true,
      vibrate: [400, 150, 400, 150, 400, 150, 400],
      actions: [
        { action: "put_through", title: "📞 Take it" },
        { action: "message", title: "📩 Message" },
      ],
      data: { screen_id: msg.id, url: "/app/#live" },
    };
  } else if (msg.type === "lead") {
    // The broker pilot's after-call card: the title is the brief's first line, the body the rest.
    title = msg.title || "📞 Naya lead";
    opts = {
      body: msg.body || "",
      tag: "lead-" + msg.id,
      renotify: true,
      vibrate: [300, 150, 300],
      actions: [
        { action: "cb", title: "📞 Called back" },
        { action: "nl", title: "🚫 Not a lead" },
      ],
      data: { lead_id: msg.id, url: "/app/#leads" },
    };
  } else if (msg.type === "summary") {
    title = msg.title || "📩 New message";
    opts = { body: msg.body || "", tag: "call-" + msg.execution_id, data: { url: "/app/#call/" + encodeURIComponent(msg.execution_id || "") } };
  } else {
    title = msg.title || "Suno";
    opts = { body: msg.body || "", data: { url: "/app/#live" } };
  }
  opts.icon = "/app/static/icon-192.png";
  opts.badge = "/app/static/icon-192.png";
  e.waitUntil(self.registration.showNotification(title, opts));
});

async function decideFromNotification(screenId, decision) {
  const sub = await self.registration.pushManager.getSubscription();
  if (!sub) return false;
  const res = await fetch("/push/decide", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ endpoint: sub.endpoint, screen_id: screenId, decision }),
  });
  const out = await res.json().catch(() => ({}));
  await self.registration.showNotification("Suno", {
    body: res.ok ? out.toast : "Couldn't reach Suno. Open the app to decide.",
    tag: "screen-" + screenId,
    icon: "/app/static/icon-192.png",
    silent: true,
  });
  return res.ok;
}

async function leadFromNotification(leadId, action) {
  const sub = await self.registration.pushManager.getSubscription();
  if (!sub) return false;
  const res = await fetch("/push/lead", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ endpoint: sub.endpoint, lead_id: leadId, action }),
  });
  const out = await res.json().catch(() => ({}));
  await self.registration.showNotification("Suno", {
    body: res.ok ? out.toast : "Couldn't reach Suno. Open the app to mark this lead.",
    tag: "lead-" + leadId,
    icon: "/app/static/icon-192.png",
    silent: true,
  });
  return res.ok;
}

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const data = e.notification.data || {};
  if ((e.action === "cb" || e.action === "nl") && data.lead_id) {
    e.waitUntil(leadFromNotification(data.lead_id, e.action));
    return;
  }
  if ((e.action === "put_through" || e.action === "message") && data.screen_id) {
    e.waitUntil(decideFromNotification(data.screen_id, e.action));
    return;
  }
  const target = data.url || "/app/#live";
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
