// Suno web app. No framework, no build step. All text from the server goes in via textContent.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const TOKEN_KEY = "suno.token";
const MODE_KEY = "suno.mode"; // "broker" (lead cards) or "screener" (live screening), from /api/settings
const ICON = { put_through: "📞", message: "📩", ended: "🚫" };
const STATUS = {
  put_through: "📞 Putting them through to you",
  message: "📩 Suno is taking a message",
  decline: "🚫 Suno is ending the call politely",
  timeout: "⌛ No answer, so Suno is taking a message",
};

// A sign-in link (/app/#token=…) signs this phone in once; the token never reaches the server's logs.
const linkToken = new URLSearchParams(location.hash.slice(1)).get("token");
if (linkToken) {
  localStorage.setItem(TOKEN_KEY, linkToken);
  history.replaceState(null, "", "/app/");
}
let token = localStorage.getItem(TOKEN_KEY) || "";
let mode = localStorage.getItem(MODE_KEY) || "screener";
const seenLeads = new Set();
let firstLeadsLoad = true;
let callsCache = [];
let filter = "all";
let livePoll = null;
const seenScreens = new Set();
let firstLiveLoad = true;

// ---------- helpers ----------

function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (const kid of kids) if (kid != null) n.append(kid);
  return n;
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 3000);
}

async function api(path, opts = {}) {
  const res = await fetch("/api" + path, {
    ...opts,
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + token, ...(opts.headers || {}) },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  $("#conn").hidden = true;
  if (res.status === 401) {
    showLogin("That token didn't work.");
    throw new Error("unauthorized");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || "Something went wrong (" + res.status + ")");
  return data;
}

function when(iso) {
  const d = new Date(iso);
  const today = new Date();
  const same = d.toDateString() === today.toDateString();
  return same
    ? d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString([], { day: "numeric", month: "short" });
}

function mmss(s) {
  s = Math.max(0, s | 0);
  return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
}

// ---------- routing ----------

const TABS = ["leads", "live", "calls", "contacts", "setup"];
const home = () => (mode === "broker" ? "leads" : "live");

function applyMode(m) {
  mode = m === "broker" ? "broker" : "screener";
  localStorage.setItem(MODE_KEY, mode);
  // The broker pilot has no live screening, and the screener has no lead cards.
  $('#tabs a[data-tab="leads"]').hidden = mode !== "broker";
  $('#tabs a[data-tab="live"]').hidden = mode === "broker";
}

function route() {
  if (!token) return showLogin();
  const hash = location.hash.slice(1) || home();
  const [view, arg] = hash.split("/");
  document.querySelectorAll(".view").forEach((v) => (v.hidden = true));
  $("#tabs").hidden = false;
  const tab = view === "call" ? "calls" : TABS.includes(view) ? view : home();
  document.querySelectorAll("#tabs a").forEach((a) => {
    if (a.dataset.tab === tab) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  window.scrollTo(0, 0);
  if (view === "call" && arg) {
    $("#call").hidden = false;
    loadCall(decodeURIComponent(arg));
  } else {
    $("#" + tab).hidden = false;
    ({ leads: loadLeads, live: loadLive, calls: loadCalls, contacts: loadContacts, setup: loadSetup })[tab]();
  }
}

function showLogin(err = "") {
  document.querySelectorAll(".view").forEach((v) => (v.hidden = true));
  $("#tabs").hidden = true;
  $("#login").hidden = false;
  $("#login-err").textContent = err;
}

// ---------- leads (broker pilot) ----------

const LEAD_STATUS = { called_back: "✅ Called back", not_a_lead: "🚫 Not a lead" };

async function loadLeads() {
  let data;
  try {
    data = await api("/leads");
  } catch (e) {
    if (e.message !== "unauthorized") $("#conn").hidden = false;
    return;
  }
  const open = data.leads.filter((l) => !l.status);
  for (const l of data.leads) {
    if (!seenLeads.has(l.id)) {
      seenLeads.add(l.id);
      if (!firstLeadsLoad && !l.status) ringLead(l);
    }
  }
  firstLeadsLoad = false;
  const badge = $("#leads-badge");
  badge.hidden = open.length === 0;
  badge.textContent = open.length;

  if ($("#leads").hidden) return;
  const list = $("#lead-list");
  const ids = new Set(data.leads.map((l) => l.id));
  for (const card of [...list.children]) if (!ids.has(card.dataset.id)) card.remove();
  for (const l of [...data.leads].reverse()) renderLead(list, l);
  // The line under the buttons is shown once, under the newest card.
  list.querySelectorAll(".lead-hint").forEach((p, i) => {
    p.hidden = i !== 0;
    p.textContent = data.hint;
  });
  $("#leads-empty").hidden = data.leads.length > 0;
  const skipped = Object.entries(data.no_card_24h || {}).map(([k, n]) => `${n} ${k}`);
  $("#no-card").hidden = !skipped.length;
  $("#no-card").textContent = skipped.length ? "Last 24 hours, no card: " + skipped.join(", ") : "";
}

function renderLead(list, l) {
  let card = list.querySelector(`[data-id="${CSS.escape(l.id)}"]`);
  if (!card) {
    card = $("#t-lead").content.firstElementChild.cloneNode(true);
    card.dataset.id = l.id;
    card.querySelectorAll("[data-a]").forEach((b) => b.addEventListener("click", () => markLead(l.id, b.dataset.a, card)));
    list.prepend(card);
  }
  $(".lead-title", card).textContent = l.title;
  // The number line is a tap-to-dial link; everything else is plain text.
  const lines = $(".lead-lines", card);
  lines.replaceChildren();
  l.lines.forEach((line, i) => {
    if (i) lines.append("\n");
    if (line.startsWith("Number: ") && l.number) {
      lines.append("Number: ", el("a", { href: "tel:" + l.number, text: line.slice(8) }));
    } else lines.append(line);
  });
  $(".lead-status", card).textContent = LEAD_STATUS[l.status] || "";
  card.classList.toggle("marked", !!l.status);
  $('[data-a="cb"]', card).classList.toggle("on", l.status === "called_back");
  $('[data-a="nl"]', card).classList.toggle("on", l.status === "not_a_lead");
}

async function markLead(id, action, card) {
  card.querySelectorAll("button").forEach((b) => (b.disabled = true));
  try {
    const l = await api(`/leads/${encodeURIComponent(id)}/${action}`, { method: "POST" });
    renderLead($("#lead-list"), l);
    toast(LEAD_STATUS[l.status]);
  } catch (e) {
    toast(e.message);
  } finally {
    card.querySelectorAll("button").forEach((b) => (b.disabled = false));
    const reg = await navigator.serviceWorker?.getRegistration("/app/");
    if (reg) (await reg.getNotifications({ tag: "lead-" + id })).forEach((n) => n.close());
  }
}

async function ringLead(l) {
  if (navigator.vibrate) navigator.vibrate([300, 150, 300]);
  if ("Notification" in window && Notification.permission === "granted" && document.hidden) {
    const reg = await navigator.serviceWorker?.getRegistration("/app/");
    if (reg && (await reg.pushManager?.getSubscription())) return; // the push already rang
    const opts = { body: l.lines.join("\n"), tag: "lead-" + l.id, icon: "/app/static/icon-192.png", data: { url: "/app/#leads" } };
    if (reg) reg.showNotification(l.title, opts);
    else new Notification(l.title, opts);
  }
}

// ---------- live ----------

async function loadLive() {
  let data;
  try {
    data = await api("/live");
  } catch (e) {
    if (e.message !== "unauthorized") $("#conn").hidden = false;
    return;
  }
  const list = $("#live-list");
  const screens = data.screens;
  const pending = screens.filter((s) => !s.decision);
  for (const s of pending) {
    if (!seenScreens.has(s.id)) {
      seenScreens.add(s.id);
      if (!firstLiveLoad) ring(s);
    }
  }
  firstLiveLoad = false;
  const badge = $("#live-badge");
  badge.hidden = pending.length === 0;
  badge.textContent = pending.length;
  document.title = pending.length ? "🔔 Call for you · Suno" : "Suno";

  if ($("#live").hidden) return;
  const ids = new Set(screens.map((s) => String(s.id)));
  for (const card of [...list.children]) if (!ids.has(card.dataset.id)) card.remove();
  for (const s of screens) renderScreen(list, s, data.timeout_s);
  $("#live-empty").hidden = screens.length > 0;
}

function renderScreen(list, s, timeout) {
  let card = list.querySelector(`[data-id="${s.id}"]`);
  if (!card) {
    card = $("#t-screen").content.firstElementChild.cloneNode(true);
    card.dataset.id = s.id;
    card.querySelectorAll("[data-d]").forEach((b) =>
      b.addEventListener("click", () => decide(s.id, b.dataset.d, card))
    );
    list.prepend(card);
  }
  $(".who", card).textContent = s.who + (s.vip ? " ⭐" : "");
  $(".says", card).textContent = s.says ? "Says: " + s.says : "";
  $(".about", card).textContent = s.about ? "About: " + s.about : "";
  $(".number", card).textContent = s.number;
  const done = !!s.decision;
  card.classList.toggle("done", done);
  $(".eyebrow", card).textContent = done ? "Decided" : "Call for you right now";
  const timer = $(".timer", card);
  timer.hidden = done;
  if (!done) {
    card.dataset.deadline = Date.now() + s.seconds_left * 1000;
    card.dataset.timeout = timeout;
    tickCard(card);
  }
  $(".status", card).textContent = done ? STATUS[s.decision] || "" : "";
  // After a message or a timeout you can still take the call back.
  const canTakeBack = s.decision === "message" || s.decision === "timeout";
  $(".take", card).hidden = done && !canTakeBack;
  $(".take", card).textContent = canTakeBack ? "🙋 Take it myself instead" : "📞 Take it myself";
  $(".row2", card).hidden = done;
}

function tickCard(card) {
  const left = Math.max(0, Math.round((+card.dataset.deadline - Date.now()) / 1000));
  const total = +card.dataset.timeout || 25;
  const timer = $(".timer", card);
  $(".bar", timer).style.width = (100 * left) / total + "%";
  $(".left", timer).textContent = left > 0 ? `Suno takes a message in ${left}s` : "Taking a message…";
  timer.classList.toggle("low", left <= 5);
}

setInterval(() => document.querySelectorAll(".screen:not(.done)").forEach(tickCard), 1000);

async function decide(id, decision, card) {
  card.querySelectorAll("button").forEach((b) => (b.disabled = true));
  try {
    const r = await api(`/live/${id}`, { method: "POST", body: { decision } });
    toast(r.toast);
    if (r.screen) renderScreen($("#live-list"), r.screen, +card.dataset.timeout);
  } catch (e) {
    toast(e.message);
  } finally {
    card.querySelectorAll("button").forEach((b) => (b.disabled = false));
    closeNotification(id);
  }
}

// ---------- alerts ----------

let audioCtx = null;
function beep() {
  try {
    audioCtx = audioCtx || new AudioContext();
    const now = audioCtx.currentTime;
    for (let i = 0; i < 3; i++) {
      const o = audioCtx.createOscillator();
      const g = audioCtx.createGain();
      o.frequency.value = 880;
      g.gain.setValueAtTime(0.0001, now + i * 0.35);
      g.gain.exponentialRampToValueAtTime(0.25, now + i * 0.35 + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, now + i * 0.35 + 0.25);
      o.connect(g).connect(audioCtx.destination);
      o.start(now + i * 0.35);
      o.stop(now + i * 0.35 + 0.3);
    }
  } catch (_) {}
}

async function ring(s) {
  beep();
  if (navigator.vibrate) navigator.vibrate([300, 150, 300, 150, 300]);
  if ("Notification" in window && Notification.permission === "granted" && document.hidden) {
    const reg = await navigator.serviceWorker?.getRegistration("/app/");
    if (reg && (await reg.pushManager?.getSubscription())) return; // the push already rang
    const opts = {
      body: s.about || s.number || "Suno is asking what to do",
      tag: "screen-" + s.id,
      requireInteraction: true,
      icon: "/app/static/icon-192.png",
      data: { url: "/app/#live" },
    };
    const title = "🔔 " + s.who + (s.vip ? " ⭐" : "");
    if (reg) reg.showNotification(title, opts);
    else new Notification(title, opts);
  }
}

async function closeNotification(id) {
  const reg = await navigator.serviceWorker?.getRegistration("/app/");
  if (!reg) return;
  (await reg.getNotifications({ tag: "screen-" + id })).forEach((n) => n.close());
}

function b64ToBytes(b64) {
  const pad = "=".repeat((4 - (b64.length % 4)) % 4);
  const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

function deviceLabel() {
  const ua = navigator.userAgent;
  const os = /Android/.test(ua) ? "Android" : /iPhone|iPad/.test(ua) ? "iPhone" : /Mac/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : "Device";
  return os + " · " + new Date().toLocaleDateString();
}

async function pushSubscription() {
  const reg = await navigator.serviceWorker?.getRegistration("/app/");
  return reg && reg.pushManager ? reg.pushManager.getSubscription() : null;
}

async function enableAlerts() {
  beep(); // unlocks audio on iOS and Android, which need a tap first
  if (!("Notification" in window)) return toast("This browser can't show alerts. On iPhone, add Suno to your Home Screen first.");
  const p = await Notification.requestPermission();
  if (p !== "granted") {
    loadSetupAlerts();
    return toast("Alerts are blocked in your browser settings");
  }
  try {
    const reg = await navigator.serviceWorker.ready;
    if (!reg.pushManager) throw new Error("no push");
    const { public_key } = await api("/push/key");
    let sub = await reg.pushManager.getSubscription();
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(public_key) });
    const json = sub.toJSON();
    await api("/push/subscribe", { method: "POST", body: { endpoint: json.endpoint, keys: json.keys, label: deviceLabel() } });
    toast("Alerts are on, even when Suno is closed");
  } catch (e) {
    toast("Alerts work while Suno is open. Closed-app alerts aren't supported in this browser.");
  }
  loadSetupAlerts();
  $("#alerts-hint").hidden = true;
}

async function disableAlerts() {
  const sub = await pushSubscription();
  if (sub) {
    await api("/push/unsubscribe", { method: "POST", body: { endpoint: sub.endpoint } }).catch(() => {});
    await sub.unsubscribe();
  }
  toast("Alerts are off on this phone");
  loadSetupAlerts();
}

async function loadSetupAlerts() {
  const perm = !("Notification" in window) ? "unsupported" : Notification.permission;
  const sub = perm === "granted" ? await pushSubscription().catch(() => null) : null;
  const state = sub ? "push" : perm;
  $("#alert-status").textContent = {
    push: "✅ This phone rings for calls, even when Suno is closed.",
    granted: "Alerts only work while Suno is open. Tap below to get them when it's closed too.",
    denied: "Alerts are blocked. Allow notifications for this site in your browser settings.",
    default: "Alerts are off. Turn them on so Suno can ring this phone when a call needs you.",
    unsupported: "This browser can't show alerts. On iPhone, add Suno to your Home Screen first.",
  }[state];
  $("#alerts-on").hidden = state === "push";
  $("#alerts-test").hidden = state !== "push";
  $("#alerts-off").hidden = state !== "push";
  $("#alerts-hint").hidden = state === "push";
}

async function testAlert() {
  try {
    const r = await api("/push/test", { method: "POST" });
    toast(r.sent ? "Sent. It should ring in a few seconds." : "No phone got it. Turn alerts off and on again.");
  } catch (e) {
    toast(e.message);
  }
}

async function copySignInLink() {
  const link = location.origin + "/app/#token=" + encodeURIComponent(token);
  try {
    if (navigator.share) await navigator.share({ title: "Sign in to Suno", url: link });
    else {
      await navigator.clipboard.writeText(link);
      toast("Link copied. Open it on your other phone. Anyone with it can use your Suno.");
    }
  } catch (_) {}
}

// ---------- calls ----------

async function loadCalls() {
  try {
    callsCache = await api("/calls?limit=100");
  } catch (e) {
    return toast(e.message);
  }
  renderCalls();
}

function renderCalls() {
  const ul = $("#call-list");
  ul.replaceChildren();
  const rows = callsCache.filter((c) => filter === "all" || c.bucket === filter);
  for (const c of rows) {
    const name = c.known_as || c.caller_name || c.from_number || "Unknown caller";
    const org = c.caller_org && !c.known_as ? " · " + c.caller_org : "";
    const sub = c.reason || (c.status === "completed" ? "No reason given" : c.status);
    ul.append(
      el(
        "li",
        {},
        el(
          "a",
          { href: "#call/" + encodeURIComponent(c.execution_id) },
          el("span", { class: "ico", text: ICON[c.bucket] || "•", "aria-hidden": "true" }),
          el(
            "div",
            { class: "main" },
            el("div", { class: "title", text: name + org + (c.caller_is_ai === "Yes" ? " 🤖" : "") }),
            el("div", { class: "sub", text: sub })
          ),
          el("span", { class: "when", text: when(c.created_at) })
        )
      )
    );
  }
  $("#calls-empty").hidden = rows.length > 0;
}

async function loadCall(id) {
  const body = $("#call-body");
  body.replaceChildren(el("p", { class: "muted", text: "Loading…" }));
  let c;
  try {
    c = await api("/calls/" + encodeURIComponent(id));
  } catch (e) {
    return body.replaceChildren(el("p", { class: "err", text: e.message }));
  }
  const name = c.known_as || c.caller_name || "Unknown caller";
  const dl = el("dl");
  const add = (k, v) => v && dl.append(el("dt", { text: k }), el("dd", { text: v }));
  add("Organisation", c.caller_org);
  add("Reason", c.reason);
  add("Number", c.from_number);
  if (c.callback_number && c.callback_number !== c.from_number) add("Call back on", c.callback_number);
  add("Urgency", c.urgency);
  add("AI caller", c.caller_is_ai === "Yes" ? "Yes" : "");
  add("Length", c.duration_s ? mmss(c.duration_s) : "");
  add("When", new Date(c.created_at).toLocaleString());

  const btns = el("div", { class: "btns" });
  const callBack = c.callback_number || c.from_number;
  if (callBack) btns.append(el("a", { href: "tel:" + callBack, class: "btn primary", text: "📞 Call back" }));
  if (c.from_number && c.relation !== "vip") {
    btns.append(el("button", { text: "⭐ Make VIP", onclick: () => callAction(c.execution_id, "vip") }));
  }
  if (c.from_number && c.relation !== "blocked") {
    btns.append(el("button", { text: "🚫 Block", onclick: () => callAction(c.execution_id, "block") }));
  }

  const card = el(
    "div",
    { class: "card" },
    el("p", { class: "eyebrow", text: (ICON[c.bucket] || "") + " " + ({ put_through: "Put through", message: "Message", ended: "Declined" }[c.bucket] || c.status) }),
    el("h2", { class: "who", text: name }),
    dl,
    btns
  );
  const parts = [card];
  if (c.recording_url && /^https:\/\//.test(c.recording_url)) {
    parts.push(el("div", { class: "card" }, el("h2", { text: "Recording" }), el("audio", { controls: "", preload: "none", src: c.recording_url })));
  }
  if (c.transcript) {
    parts.push(el("div", { class: "card" }, el("h2", { text: "Transcript" }), el("pre", { class: "transcript", text: c.transcript })));
  }
  body.replaceChildren(...parts);
}

async function callAction(id, action) {
  try {
    toast((await api(`/calls/${encodeURIComponent(id)}/${action}`, { method: "POST" })).message);
    loadCall(id);
  } catch (e) {
    toast(e.message);
  }
}

// ---------- contacts ----------

async function loadContacts() {
  let rows;
  try {
    rows = await api("/contacts");
  } catch (e) {
    return toast(e.message);
  }
  const ul = $("#contact-list");
  ul.replaceChildren();
  const icon = { vip: "⭐", contact: "👤", blocked: "🚫" };
  for (const r of rows) {
    ul.append(
      el(
        "li",
        {},
        el(
          "div",
          { class: "item" },
          el("span", { class: "ico", text: icon[r.kind], "aria-hidden": "true" }),
          el("div", { class: "main" }, el("div", { class: "title", text: r.name }), el("div", { class: "sub", text: r.number })),
          r.editable
            ? el("button", { class: "x", text: "Remove", "aria-label": "Remove " + r.name, onclick: () => removeContact(r.number) })
            : el("span", { class: "when", text: "from file" })
        )
      )
    );
  }
}

async function removeContact(number) {
  try {
    toast((await api("/contacts/" + encodeURIComponent(number), { method: "DELETE" })).message);
    loadContacts();
  } catch (e) {
    toast(e.message);
  }
}

// ---------- setup ----------

async function loadSetup() {
  loadSetupAlerts();
  let s;
  try {
    s = await api("/settings");
  } catch (e) {
    return toast(e.message);
  }
  applyMode(s.mode);
  $("#screening-card").hidden = mode === "broker"; // the pilot takes details, it doesn't screen live
  $("#screening").checked = s.screening === "on";
  $("#quiet").value = s.quiet_hours;
  $("#num").value = s.suno_number;
  $("#num-status").textContent = s.suno_number
    ? "Dial each code below once from your SIM. Tap to open the dialer."
    : "No number yet. Add the Bolna number Suno answers on, then set call forwarding.";
  const fwd = $("#fwd");
  fwd.replaceChildren();
  if (s.forwarding.length) {
    const ul = el("ul", { class: "fwd" });
    for (const f of s.forwarding) {
      ul.append(el("li", {}, el("a", { href: "tel:" + f.code.replaceAll("#", "%23") }, el("span", { text: f.label }), el("code", { text: f.code }))));
    }
    fwd.append(ul);
  }
  const checks = [
    [s.agent_ready, "Bolna agent created", "Send /setup in Telegram, or run python -m agent.setup_agent create"],
    [!!s.suno_number, "Suno number saved", "Add your number above"],
    mode === "broker" ? null : [s.owner_phone_set, "Your phone number set (for put-through)", "Set OWNER_PHONE on the server"],
    [s.push_devices > 0, `Alerts on ${s.push_devices} phone${s.push_devices === 1 ? "" : "s"}`, "Turn on alerts above, so Suno can ring you"],
  ].filter(Boolean);
  $("#status").replaceChildren(...checks.map(([ok, yes, no]) => el("li", { text: (ok ? "✅ " : "⬜ ") + (ok ? yes : no) })));
}

async function saveSettings(body) {
  try {
    await api("/settings", { method: "POST", body });
    toast("Saved");
    loadSetup();
  } catch (e) {
    toast(e.message);
  }
}

// ---------- wiring ----------

$("#login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  token = $("#token").value.trim();
  try {
    await api("/settings");
  } catch (e) {
    if (e.message !== "unauthorized") $("#login-err").textContent = e.message;
    return;
  }
  localStorage.setItem(TOKEN_KEY, token);
  $("#token").value = "";
  await syncMode();
  location.hash = "#" + home();
  route();
  startPolling();
});

$("#contact-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const kind = new FormData(ev.target).get("kind");
  try {
    toast((await api("/contacts", { method: "POST", body: { number: $("#c-number").value, name: $("#c-name").value, kind } })).message);
    ev.target.reset();
    loadContacts();
  } catch (e) {
    toast(e.message);
  }
});

$("#num-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  saveSettings({ suno_number: $("#num").value });
});
$("#quiet-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  saveSettings({ quiet_hours: $("#quiet").value });
});
$("#screening").addEventListener("change", (ev) => saveSettings({ screening: ev.target.checked ? "on" : "off" }));
$("#test-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const btn = $("button", ev.target);
  btn.disabled = true;
  try {
    toast((await api("/testcall", { method: "POST", body: { number: $("#test-num").value } })).message);
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false;
  }
});

document.querySelectorAll(".filters .chip").forEach((b) =>
  b.addEventListener("click", () => {
    filter = b.dataset.filter;
    document.querySelectorAll(".filters .chip").forEach((x) => x.classList.toggle("on", x === b));
    renderCalls();
  })
);

document.addEventListener("click", (ev) => {
  const a = ev.target.closest("[data-action]");
  if (!a) return;
  const action = a.dataset.action;
  if (action === "enable-alerts") enableAlerts();
  if (action === "disable-alerts") disableAlerts();
  if (action === "test-alert") testAlert();
  if (action === "share-link") copySignInLink();
  if (action === "back") history.length > 1 ? history.back() : (location.hash = "#calls");
  if (action === "logout") {
    localStorage.removeItem(TOKEN_KEY);
    token = "";
    showLogin();
  }
});

window.addEventListener("hashchange", route);

function startPolling() {
  clearTimeout(livePoll);
  const tick = async () => {
    if (token) await (mode === "broker" ? loadLeads() : loadLive());
    // Fast while you're looking, slower in the background (browsers throttle it anyway).
    // Lead cards come after the call, so they don't need the live screen's pace.
    const fast = mode === "broker" ? 5000 : 1500;
    livePoll = setTimeout(tick, document.hidden ? Math.max(fast, 4000) : fast);
  };
  tick();
}

async function syncMode() {
  try {
    applyMode((await api("/settings")).mode);
  } catch (_) {}
}
document.addEventListener("visibilitychange", () => !document.hidden && token && startPolling());

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/app/sw.js", { scope: "/app/" }).catch(() => {});

applyMode(mode);
route();
if (token) {
  // The server decides the mode; re-route once if this device had it wrong.
  const before = mode;
  syncMode().then(() => {
    if (mode !== before && !location.hash.slice(1)) route();
    startPolling();
  });
  loadSetupAlerts();
}
