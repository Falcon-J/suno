// Suno web app. No framework, no build step. Text from the server only ever goes in as text, never as HTML.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const TOKEN = "suno.token";
const INVITE = "suno.invite";
const IOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const ANDROID = /Android/.test(navigator.userAgent);
const INSTALLED = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const ICONS = {
  phone: "M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2",
  tick: "M5 12.5l4.5 4.5L19 7.5",
};

let token = localStorage.getItem(TOKEN) || "";
let me = null; // GET /me: who you are, your number, and the next setup step
let calls = [];
let filter = "open";
let shownStep = ""; // the setup step on screen, so polling never redraws a step you're using
let pollTimer = null;
const rung = new Set();

// ---------- helpers ----------

function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  n.append(...keep(kids));
  return n;
}

/** Drop the nulls and falses that `cond && node` leaves behind. */
const keep = (kids) => kids.flat(Infinity).filter((x) => x != null && x !== false && x !== "");

function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("aria-hidden", "true");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  p.setAttribute("d", ICONS[name]);
  s.append(p);
  return s;
}

const p = (text, cls) => el("p", { text, class: cls });
const button = (text, onclick, cls) => el("button", { type: "button", text, class: cls, onclick: (ev) => busy(ev.currentTarget, onclick) });
const tel = (n) => "tel:" + n.replace(/[^\d+]/g, "");

/** Disable the button while its work runs, and show what went wrong if it fails. */
async function busy(btn, work) {
  btn.disabled = true;
  try {
    await work();
  } catch (e) {
    if (e.status !== 401) toast(e.message);
  } finally {
    btn.disabled = false;
  }
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 5000);
}

async function api(path, body, method) {
  let res;
  try {
    res = await fetch("/api" + path, {
      method: method || (body ? "POST" : "GET"),
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: "Bearer " + token } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (_) {
    $("#conn").hidden = false;
    throw new Error("Can't reach Suno. Check your internet and try again.");
  }
  $("#conn").hidden = true;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "Something went wrong. Try again.";
    const err = Object.assign(new Error(detail), { status: res.status });
    if (res.status === 401 && token) signedOut();
    throw err;
  }
  return data;
}

function when(iso) {
  const d = new Date(iso);
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString([], { day: "numeric", month: "short" });
}

async function copy(text, done = "Copied") {
  try {
    await navigator.clipboard.writeText(text);
    toast(done);
  } catch (_) {
    toast("Couldn't copy. Press and hold the text to copy it.");
  }
}

// ---------- signing in ----------

async function signIn(newToken) {
  token = newToken;
  localStorage.setItem(TOKEN, token);
  const invite = localStorage.getItem(INVITE);
  if (invite) {
    await api("/invite", { code: invite }).catch(() => {});
    localStorage.removeItem(INVITE);
  }
  me = await api("/me");
  poll();
}

function signedOut() {
  localStorage.removeItem(TOKEN);
  token = "";
  me = null;
  clearTimeout(pollTimer);
  $("#live").replaceChildren();
  location.hash = "";
  route();
}

$("#signup").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const btn = $("button", ev.target);
  $("#su-err").textContent = "";
  btn.disabled = true;
  try {
    const r = await api("/signup", {
      name: $("#su-name").value,
      phone: $("#su-phone").value,
      kind: new FormData(ev.target).get("kind"),
      invite: localStorage.getItem(INVITE) || "",
    });
    localStorage.removeItem(INVITE);
    await signIn(r.token);
    location.hash = "#setup";
  } catch (e) {
    $("#su-err").textContent = e.message;
  } finally {
    btn.disabled = false;
  }
});

async function useCode(code) {
  const r = await api("/signin", { code });
  await signIn(r.token);
}

$("#signin").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  try {
    await useCode($("#si-code").value.trim().replace(/^.*#code=/, ""));
    $("#si-code").value = "";
    location.hash = "#calls";
    route();
  } catch (e) {
    $("#si-err").textContent = e.message;
  }
});

// ---------- moving between views ----------

function route() {
  const [view, arg] = (location.hash.slice(1) || (me && me.step !== "done" && !me.calls_seen ? "setup" : "calls")).split("/");
  const name = !me ? "start" : ["setup", "calls", "call", "settings"].includes(view) ? view : "calls";
  document.querySelectorAll(".view").forEach((v) => (v.hidden = v.id !== name));
  $("#tabs").hidden = !me || name === "setup";
  document.querySelectorAll("#tabs a").forEach((a) => {
    const on = a.dataset.tab === (name === "call" ? "calls" : name);
    on ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  });
  window.scrollTo(0, 0);
  shownStep = "";
  if (name === "setup") drawSetup();
  if (name === "calls") drawCalls();
  if (name === "call") drawCall(decodeURIComponent(arg || ""));
  if (name === "settings") drawSettings();
}

window.addEventListener("hashchange", () => {
  route();
  $("#main").focus({ preventScroll: true });
});

// ---------- setup, one step at a time ----------

const STEPS = ["you", "number", "forward", "try"];
const STEP_NAMES = { you: "You", number: "Suno's number", forward: "Forward missed calls", try: "Try it" };

function drawSetup(step) {
  step = step || (me.step === "done" ? "try" : me.step);
  if (step === shownStep) return;
  shownStep = step;
  const i = STEPS.indexOf(step);
  const body = el("div");
  $("#setup").replaceChildren(
    el("ol", { class: "steps", "aria-hidden": "true" }, STEPS.map((_, j) => el("li", { class: j < i ? "done" : j === i ? "now" : "" }))),
    p(`Step ${i + 1} of ${STEPS.length}: ${STEP_NAMES[step]}`, "stepname"),
    body
  );
  ({ number: stepNumber, forward: stepForward, try: stepTry })[step](body);
}

async function reload() {
  me = await api("/me");
}

function next(step) {
  $("#toast").hidden = true; // "Setting up…" is over
  shownStep = "";
  drawSetup(step);
  $("#main").focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

async function stepNumber(body) {
  body.append(
    el("h1", { text: "Which number should Suno answer on?" }),
    p("Your missed calls get forwarded here. People keep calling your usual mobile, so you never hand this number out.", "lead-in")
  );
  const opts = el("div", { class: "opts" }, p("Checking for a free number…", "hint"));
  body.append(opts);
  let o;
  try {
    o = await api("/numbers");
  } catch (e) {
    return opts.replaceChildren(p(e.message, "err"), button("Try again", () => next("number")));
  }
  const suno = o.suno;
  const why = {
    ready: "Free with your invite. Nothing to buy, ready in a few seconds.",
    invite: "You need an invite for this. Ask the person who told you about Suno.",
    none: "All of them are taken right now. Check back later, or use your own.",
  }[suno];
  opts.replaceChildren(
    el("button", { type: "button", class: "opt", disabled: suno !== "ready", onclick: (ev) => busy(ev.currentTarget, takeSuno) },
      el("span", {}, el("b", { text: "Give me a Suno number" }), el("small", { text: why }))),
    el("button", { type: "button", class: "opt", onclick: () => ownNumber(body, o) },
      el("span", {}, el("b", { text: "Use my own number" }),
        el("small", { text: "A virtual number in your name, from Bolna, Plivo, Exotel, Twilio or Vobiz. You pay them directly." })))
  );
}

async function takeSuno() {
  toast("Setting up your number…");
  me = await api("/numbers/suno", {});
  next();
}

/** Bring your own number: connect a Bolna account once, then pick from the numbers on it. */
function ownNumber(body, o) {
  const box = el("div");
  body.replaceChildren(el("h1", { text: "Use your own number" }), box, button("Back", () => next("number"), "quiet"));
  o.connected ? pickNumber(box, o.numbers) : connectBolna(box);
  $("#main").focus({ preventScroll: true });
}

function connectBolna(box) {
  const input = el("input", { id: "bolna-key", type: "password", autocomplete: "off", required: true });
  const err = el("p", { class: "err", role: "alert" });
  const go = el("button", { class: "primary", type: "submit", text: "Connect" });
  box.replaceChildren(
    p("Suno's voice runs on Bolna, so your number connects through a Bolna account.", "lead-in"),
    el("ol", { class: "how" },
      el("li", {}, el("a", { href: "https://platform.bolna.ai/developers", target: "_blank", rel: "noopener", text: "Open Bolna's API Keys page" }), " and sign in or create an account."),
      el("li", { text: "Tap Create a new API Key, and copy it." }),
      el("li", { text: "Paste it here." })),
    el("form", { class: "stack", onsubmit: async (ev) => {
      ev.preventDefault();
      err.textContent = "";
      go.disabled = true;
      go.textContent = "Checking…";
      try {
        const o = await api("/numbers/connect", { key: input.value.trim() });
        pickNumber(box, o.numbers);
      } catch (e) {
        err.textContent = e.message;
      } finally {
        go.disabled = false;
        go.textContent = "Connect";
      }
    } }, el("label", { for: "bolna-key", text: "Bolna API key" }), input,
      p("Stored encrypted. Suno uses it to set up your assistant and answer your calls, on your own Bolna balance.", "hint"), err, go)
  );
}

function pickNumber(box, numbers) {
  const howTo = [
    fold("My number is with Plivo, Exotel, Twilio or Vobiz", p("In Bolna, open Settings, then Integrations, and connect that account. Its numbers then show up here.")),
    fold("I don't have a number yet", p("In Bolna, open Deploy, then My Numbers, and tap Buy Phone Number. Pick India. It costs $5 a month and Bolna asks for your ID documents.")),
  ];
  const again = button("Check again", async () => pickNumber(box, (await api("/numbers")).numbers));
  if (!numbers.length) {
    return box.replaceChildren(el("div", { class: "good" }, p("Bolna is connected.")), p("There's no phone number on that account yet."), el("div", { class: "btns" }, again), ...howTo);
  }
  const err = el("p", { class: "err", role: "alert" });
  const warn = el("p", { class: "note", hidden: true, text: "This number is answered by another agent on your account. Suno will replace it." });
  const go = el("button", { class: "primary", type: "submit", text: "Use this number" });
  const pick = () => numbers.find((n) => n.id === new FormData(form).get("num"));
  const check = () => {
    warn.hidden = !pick()?.busy;
    go.textContent = pick()?.busy ? "Replace and use it" : "Use this number";
  };
  const form = el("form", { class: "stack", onchange: check, onsubmit: async (ev) => {
    ev.preventDefault();
    go.disabled = true;
    err.textContent = "";
    try {
      const n = pick();
      me = await api("/numbers/use", { id: n.id, replace: n.busy });
      next();
    } catch (e) {
      err.textContent = e.message;
      go.disabled = false;
    }
  } },
    el("fieldset", {}, el("legend", { text: "Pick a number" }), numbers.map((n, i) =>
      el("label", { class: "opt" }, el("input", { type: "radio", name: "num", value: n.id, checked: i === 0 }),
        el("span", {}, el("b", { text: n.number }), el("small", { text: n.busy ? "Answered by another agent now" : "Free to use" }))))),
    warn, err, go);
  box.replaceChildren(form, ...howTo, again);
  check();
}

function fold(title, ...kids) {
  return el("details", { class: "fold" }, el("summary", { text: title }), ...kids);
}

/** The code that turns forwarding on or off. iPhones refuse to dial these from a link, so they copy it. */
function codeBlock(code, label) {
  return [
    el("span", { class: "code", text: code }),
    ANDROID
      ? el("a", { class: "btn primary", href: "tel:" + code.replaceAll("#", "%23"), text: label })
      : button("Copy the code", () => copy(code, "Copied. Now paste it in the Phone app."), "primary"),
  ];
}

function stepForward(body) {
  body.append(
    el("h1", { text: "Send missed calls to Suno" }),
    p("Dial this once from your SIM. Your phone still rings first. Suno only gets the calls you miss, decline, or can't take."),
    el("div", { class: "stack" }, codeBlock(me.forward_on, "Open in my dialer")),
    ANDROID
      ? el("ol", { class: "how" }, el("li", { text: "Press call." }), el("li", { text: "Wait for the message that forwarding is on, then come back." }))
      : el("ol", { class: "how" },
          el("li", { text: IOS ? "Open the Phone app and tap Keypad." : "On your phone, open the dialer." }),
          el("li", { text: IOS ? "Press and hold above the keys, tap Paste, then call." : "Type the code and press call." }),
          el("li", { text: "Wait for the message that forwarding is on, then come back." })),
    el("div", { class: "btns wide" }, button("Done, it's on", async () => {
      me = await api("/forwarded", {});
      next();
    }, ANDROID ? "" : "primary")),
    fold("It didn't work",
      el("ol", { class: "how" }, el("li", { text: "Turn off Wi-Fi and dial again." }), el("li", { text: "On Android, turn off 4G calling (VoLTE) for a minute, then dial again." }), el("li", { text: "On two SIMs, dial from the one people call you on." })),
      p("Some prepaid plans block forwarding. Your carrier's helpline can turn it on.")),
    fold("I use Truecaller Assistant", p("A SIM forwards missed calls to one place only. This code moves them from Truecaller Assistant to Suno. Truecaller's caller ID keeps working.")),
    fold("How do I undo this?", p("Dial " + me.forward_off + " any time. It's in Settings too."))
  );
}

function task(done, title, ...kids) {
  return el("div", { class: "task" + (done ? " done" : "") }, el("span", { class: "tick" }, icon("tick")), el("h2", { text: title + (done ? " (done)" : "") }), el("div", {}, ...kids));
}

async function stepTry(body) {
  const alerts = el("div");
  const result = el("div", { "aria-live": "polite" });
  body.append(el("h1", { text: "Try it with a real call" }), alerts, result);
  const drawResult = () => {
    if (me.calls_seen) {
      result.replaceChildren(
        task(true, "Suno answered your first call",
          me.caller_id === "hidden"
            ? p("Your carrier hid the caller's number from Suno, so you'll only have a number to call back when the caller gives one.", "note")
            : p("The caller's number came through too.")),
        el("div", { class: "btns wide" }, el("a", { class: "btn primary", href: "#calls", text: "See my calls" }))
      );
    } else {
      result.replaceChildren(
        task(false, "Miss a call", p("Ask someone to call your mobile, and don't pick up."), p("Waiting for the first call…", "waiting")),
        el("div", { class: "btns wide" }, button("Hear Suno first: call me", async () => toast((await api("/testcall", {})).message))),
        fold("Suno didn't answer", p("Let it ring until it stops by itself, or decline it. If callers hear a busy tone or a switched-off message, forwarding isn't on yet."), button("Show the code again", () => next("forward"))),
        el("a", { class: "btn quiet", href: "#calls", text: "Finish later" })
      );
    }
  };
  stepTry.refresh = drawResult;
  drawResult();
  await drawAlerts(alerts);
}

// ---------- alerts on this phone ----------

async function subscription() {
  const reg = await navigator.serviceWorker?.getRegistration("/app/");
  return reg?.pushManager ? reg.pushManager.getSubscription() : null;
}

async function drawAlerts(box) {
  const canAsk = "Notification" in window && "serviceWorker" in navigator;
  const on = canAsk && Notification.permission === "granted" && !!(await subscription().catch(() => null));
  if (on) {
    return box.replaceChildren(task(true, "Suno can ring this phone", el("div", { class: "btns" },
      button("Send a test alert", async () => toast((await api("/push/test", {})).sent ? "Sent. It should ring in a few seconds." : "It didn't get through. Turn alerts off and on again.")),
      button("Turn off", async () => { await alertsOff(); await drawAlerts(box); }))));
  }
  if (IOS && !INSTALLED) {
    // An iPhone web app only gets alerts from the Home Screen, where it starts signed out.
    // The icon opens a one-time sign-in link, so setup carries on where it stopped.
    const { code } = await api("/signin-code", {});
    $("#manifest").href = "/app/manifest.webmanifest?code=" + encodeURIComponent(code);
    return box.replaceChildren(task(false, "Add Suno to your Home Screen", p("iPhones only let Suno ring you from there."),
      el("ol", { class: "how" }, el("li", { text: "Tap Share in your browser." }), el("li", { text: "Tap Add to Home Screen." }), el("li", { text: "Open Suno from the new icon and turn on alerts." }))));
  }
  const blocked = canAsk && Notification.permission === "denied";
  box.replaceChildren(task(false, "Let Suno ring this phone",
    p(blocked ? "Alerts are blocked. Allow notifications for this site in your browser's settings, then come back."
      : canAsk ? "You get an alert when a caller is waiting or leaves a message, even with Suno closed."
      : "This browser can't show alerts. Open Suno in Chrome on Android, or in Safari on iPhone."),
    canAsk && !blocked && button("Turn on alerts", async () => { await alertsOn(); await drawAlerts(box); }, "primary")));
}

async function alertsOn() {
  beep(); // a tap is what lets the page make sound later
  if ((await Notification.requestPermission()) !== "granted") throw new Error("Alerts are off. You can allow them in your browser's settings.");
  const reg = await navigator.serviceWorker.ready;
  const { public_key } = await api("/push/key");
  const raw = atob((public_key + "===".slice((public_key.length + 3) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
  const sub = (await reg.pushManager.getSubscription()) ||
    (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: Uint8Array.from(raw, (c) => c.charCodeAt(0)) }));
  const { endpoint, keys } = sub.toJSON();
  await api("/push/subscribe", { endpoint, keys });
  toast("Alerts are on");
}

async function alertsOff() {
  const sub = await subscription().catch(() => null);
  if (!sub) return;
  await api("/push/unsubscribe", { endpoint: sub.endpoint });
  await sub.unsubscribe();
}

let audio = null;
function beep() {
  try {
    audio = audio || new AudioContext();
    for (let i = 0; i < 3; i++) {
      const at = audio.currentTime + i * 0.35;
      const o = audio.createOscillator();
      const g = audio.createGain();
      o.frequency.value = 880;
      g.gain.setValueAtTime(0.0001, at);
      g.gain.exponentialRampToValueAtTime(0.25, at + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, at + 0.25);
      o.connect(g).connect(audio.destination);
      o.start(at);
      o.stop(at + 0.3);
    }
  } catch (_) {}
}

// ---------- a caller waiting for you ----------

const DECIDED = {
  put_through: "Putting them through to you",
  message: "Suno is taking a message",
  decline: "Suno is ending the call politely",
  timeout: "No answer, so Suno is taking a message",
};

function drawLive(screens, timeout) {
  const box = $("#live");
  const ids = new Set(screens.map((s) => String(s.id)));
  for (const c of [...box.children]) if (!ids.has(c.dataset.id)) c.remove();
  for (const s of screens) {
    if (!s.decision && !rung.has(s.id)) {
      rung.add(s.id);
      beep();
      navigator.vibrate?.([300, 150, 300, 150, 300]);
    }
    const old = box.querySelector(`[data-id="${s.id}"]`);
    if (old && old.dataset.state === s.decision) {
      if (!s.decision) tick(old, s.seconds_left, timeout);
      continue;
    }
    const act = (text, decision, cls) => button(text, async () => {
      toast((await api("/live/" + s.id, { decision })).toast);
      await refresh();
    }, cls);
    const back = s.decision === "message" || s.decision === "timeout";
    const card = el("article", { class: "card screen", "data-id": s.id, "data-state": s.decision },
      p(s.decision ? DECIDED[s.decision] : "Calling you now", "eyebrow"),
      el("h2", { class: "who", text: s.who + (s.vip ? " (VIP)" : "") }),
      s.about && p(s.about),
      s.number && p(s.number, "hint"),
      !s.decision && el("div", { class: "timer" }, el("i")),
      !s.decision && p("", "hint left"),
      el("div", { class: "btns wide" }, !s.decision && [act("Take it", "put_through", "primary"), act("Get a message", "message"), act("Decline", "decline")],
        back && act("Take it after all", "put_through", "primary")));
    old ? old.replaceWith(card) : box.prepend(card);
    if (!s.decision) tick(card, s.seconds_left, timeout);
  }
  document.title = screens.some((s) => !s.decision) ? "Call for you · Suno" : "Suno";
}

function tick(card, left, total) {
  $(".timer i", card).style.width = (100 * left) / total + "%";
  $(".left", card).textContent = left ? `Suno takes a message in ${left}s` : "Taking a message…";
}

// ---------- calls ----------

function drawCalls() {
  if (!me) return;
  const list = $("#call-list");
  const open = calls.filter((c) => c.todo);
  const rows = filter === "open" ? open : calls;
  const left = { number: "Pick Suno's number", forward: "Forward your missed calls", try: "Try it with a real call" }[me.step];
  $("#unfinished").hidden = !left;
  $("#unfinished").textContent = "Finish setup: " + left;
  list.replaceChildren(...rows.map((c) => el("li", {},
    el("a", { class: "row", href: "#call/" + encodeURIComponent(c.id) },
      el("b", { text: c.who }), el("small", { text: c.line }), el("small", { class: "meta", text: when(c.at) + " · " + c.label })),
    c.call_back && el("a", { class: "btn iconbtn", href: tel(c.call_back), "aria-label": "Call " + c.who }, icon("phone")))));
  const empty = $("#calls-empty");
  empty.hidden = rows.length > 0;
  empty.replaceChildren(el("b", { text: calls.length ? "All caught up" : "No calls yet" }),
    calls.length ? "Nobody is waiting to hear from you." : "When Suno answers a missed call, it shows up here.");
}

$(".chips").addEventListener("click", (ev) => {
  if (!ev.target.dataset.filter) return;
  filter = ev.target.dataset.filter;
  document.querySelectorAll(".chips button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.filter === filter));
  drawCalls();
});

async function drawCall(id) {
  const box = $("#call");
  const back = el("a", { class: "btn quiet", href: "#calls", text: "Back to calls" });
  let c;
  try {
    c = await api("/calls/" + encodeURIComponent(id));
  } catch (e) {
    return box.replaceChildren(back, p(e.message, "err"));
  }
  const mark = (text, action, cls) => button(text, async () => {
    toast((await api(`/calls/${encodeURIComponent(id)}/${action}`, {})).message);
    await refresh();
    await drawCall(id);
  }, cls);
  const lead = c.lead && c.lead.outcome === "Lead";
  box.replaceChildren(...keep([back, el("div", { class: "card" },
    p(c.label, "eyebrow"), el("h1", { class: "who", text: c.who }), !lead && p(c.line),
    el("dl", {}, c.facts.flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })])),
    el("div", { class: "btns wide" },
      c.call_back && el("a", { class: "btn primary", href: tel(c.call_back), text: "Call back" }),
      c.handled !== "called_back" && c.bucket !== "ended" && mark("Mark as called back", "called_back"),
      lead && c.handled !== "not_a_lead" && mark("Not a lead", "not_a_lead"))),
    c.recording_url && el("div", { class: "card" }, el("h2", { text: "Recording" }), el("audio", { controls: true, preload: "none", src: c.recording_url })),
    c.transcript && el("details", { class: "fold" }, el("summary", { text: "What was said" }), el("pre", { text: c.transcript })),
    c.number && el("details", { class: "fold" }, el("summary", { text: "This caller" }),
      p("VIPs are put straight through. Blocked callers are turned away."),
      el("div", { class: "btns" }, c.relation !== "vip" && mark("Make VIP", "vip"), c.relation !== "blocked" && mark("Block", "block", "danger")))]));
}

// ---------- settings: each group shows its current value, and opens to change it ----------

function group(id, title, now, ...kids) {
  return el("details", { class: "fold", id }, el("summary", {}, el("span", {}, title, el("small", { text: now }))), ...kids);
}

async function save(body) {
  me = await api("/me", body, "PATCH");
  toast("Saved");
  drawSettings();
}

async function drawSettings() {
  const openIds = [...document.querySelectorAll("#settings details[open]")].map((d) => d.id);
  const people = el("div");
  const alerts = el("div");
  const invites = el("div");
  const broker = me.kind === "broker";
  const field = (id, label, value, attrs = {}) => [el("label", { for: id, text: label }), el("input", { id, value, ...attrs })];
  const kinds = { screener: "Asks me, live", broker: "Takes property leads" };
  const form = (onsubmit, ...kids) => el("form", { class: "stack", onsubmit: (ev) => { ev.preventDefault(); busy($("button[type=submit]", ev.target), () => onsubmit(ev.target)); } }, ...kids, el("button", { type: "submit", class: "primary", text: "Save" }));

  $("#settings").replaceChildren(...keep([el("h1", { text: "Settings" }),
    group("g-number", "Suno's number", me.number ? `${me.number}, ${me.number_source === "own" ? "yours" : "from Suno"}` : "Not picked yet",
      me.number
        ? [p("Turn forwarding on"), codeBlock(me.forward_on, "Open in my dialer"), p("Turn forwarding off"), codeBlock(me.forward_off, "Open in my dialer"),
           el("div", { class: "btns" }, button("Change number", async () => {
             if (!sure("change", "Your missed calls stop reaching Suno until you dial the new code. Tap again to change it.")) return;
             me = await api("/numbers", undefined, "DELETE");
             location.hash = "#setup";
           }))]
        : el("a", { class: "btn primary", href: "#setup", text: "Pick a number" })),
    group("g-answers", "How Suno answers", kinds[me.kind] + (me.quiet_hours ? `, quiet ${me.quiet_hours}` : ""),
      form((f) => save({ kind: new FormData(f).get("kind"), ...(broker ? {} : { screening: f.screening.checked ? "on" : "off", quiet_hours: f.quiet.value }) }),
        el("fieldset", {}, el("legend", { text: "What should Suno do?" }), Object.entries(kinds).map(([v, t]) =>
          el("label", { class: "opt" }, el("input", { type: "radio", name: "kind", value: v, checked: v === me.kind }), el("span", { text: t })))),
        !broker && [
          el("label", { class: "opt" }, el("input", { type: "checkbox", name: "screening", checked: me.screening === "on" }), el("span", {}, el("b", { text: "Check with me first" }), el("small", { text: "Off: Suno puts VIPs and emergencies through and takes messages from the rest." }))),
          ...field("quiet", "Quiet hours, India time", me.quiet_hours, { name: "quiet", placeholder: "22:00-07:00" }),
          p("Only emergencies get through. Leave empty for none.", "hint")])),
    group("g-people", "People", "VIPs, contacts and blocked numbers", people),
    group("g-you", "You", `${me.name}, ${me.phone}`,
      form((f) => save({ name: f.name.value, phone: f.phone.value }), ...field("me-name", "Your name", me.name, { name: "name", required: true }), ...field("me-phone", "Your mobile number", me.phone, { name: "phone", type: "tel", required: true }))),
    group("g-phone", "This phone", "Alerts, and signing in on another phone", alerts,
      el("div", { class: "btns" }, button("Add another phone", addPhone), button("Sign out", async () => { await alertsOff().catch(() => {}); await api("/signout", {}); signedOut(); }))),
    me.operator && group("g-invites", "Invites", "Give someone a Suno number", invites),
    group("g-delete", "Delete my Suno", "Removes your calls, people and keys",
      p(`Dial ${me.forward_off} first, so your missed calls stop going to Suno.`),
      me.operator ? p("This is the account that runs the server, so it can't be deleted here.", "hint")
        : button("Delete everything", async () => {
            if (!sure("delete", "This can't be undone. Tap again to delete everything.")) return;
            await api("/me", undefined, "DELETE");
            signedOut();
            toast("Your Suno is deleted");
          }, "danger"))]));
  for (const id of openIds) document.getElementById(id)?.setAttribute("open", "");
  drawAlerts(alerts).catch(() => {});
  drawPeople(people).catch((e) => people.replaceChildren(p(e.message, "err")));
  if (me.operator) drawInvites(invites).catch((e) => invites.replaceChildren(p(e.message, "err")));
}

/** Two taps for anything that can't be undone. */
function sure(what, warning) {
  if (sure.what === what && Date.now() - sure.at < 8000) return !(sure.what = "");
  Object.assign(sure, { what, at: Date.now() });
  toast(warning);
  return false;
}

async function addPhone() {
  const { code } = await api("/signin-code", {});
  const url = location.origin + "/app/#code=" + code;
  if (navigator.share) await navigator.share({ title: "Sign in to Suno", url }).catch(() => {});
  else await copy(url, "Link copied. It works once, for an hour.");
}

async function drawPeople(box) {
  const rows = await api("/people");
  const kinds = { vip: "VIP, put straight through", contact: "Known, Suno takes a message", blocked: "Blocked" };
  const f = el("form", { class: "stack", onsubmit: (ev) => {
    ev.preventDefault();
    busy($("button", f), async () => {
      await api("/people", { name: f.name.value, number: f.number.value, kind: f.kind.value });
      await drawPeople(box);
    });
  } },
    el("label", { for: "p-name", text: "Name" }), el("input", { id: "p-name", name: "name", required: true, maxlength: 100 }),
    el("label", { for: "p-number", text: "Number" }), el("input", { id: "p-number", name: "number", type: "tel", required: true }),
    el("fieldset", {}, el("legend", { text: "When they call" }), Object.entries(kinds).map(([v, t], i) =>
      el("label", { class: "opt" }, el("input", { type: "radio", name: "kind", value: v, checked: !i }), el("span", { text: t })))),
    el("button", { type: "submit", text: "Add" }));
  box.replaceChildren(
    me.kind === "broker" && p("In lead mode Suno takes details from everyone, so this only names callers for you.", "hint") || "",
    el("ul", { class: "list" }, rows.map((r) => el("li", {}, el("div", { class: "row" }, el("b", { text: r.name }), el("small", { text: `${r.number} · ${kinds[r.kind]}` })),
      el("button", { type: "button", text: "Remove", "aria-label": "Remove " + r.name, onclick: (ev) => busy(ev.currentTarget, async () => { await api("/people/" + encodeURIComponent(r.number), undefined, "DELETE"); await drawPeople(box); }) })))), f);
}

async function drawInvites(box) {
  const rows = await api("/invites");
  box.replaceChildren(p("Each invite works once. The person gets a number from your Bolna account, and their calls use your balance."),
    button("Create an invite", async () => {
      const { code } = await api("/invites", {});
      const url = location.origin + "/app/#invite=" + code;
      if (navigator.share) await navigator.share({ title: "Try Suno", url }).catch(() => {});
      else await copy(url, "Invite link copied");
      await drawInvites(box);
    }, "primary"),
    el("ul", { class: "list" }, rows.map((r) => el("li", {}, el("div", { class: "row" }, el("b", { text: r.used_by || "Not used yet" }), el("small", { text: r.used_by ? `${r.minutes} min of calls` : r.code }))))));
}

// ---------- keeping up to date ----------

async function refresh() {
  if (!token) return;
  const box = await api("/inbox");
  drawLive(box.live, box.timeout_s);
  const changed = JSON.stringify(box.calls) !== JSON.stringify(calls);
  calls = box.calls;
  const todo = calls.filter((c) => c.todo).length;
  $("#badge").hidden = !todo;
  $("#badge").textContent = todo;
  const skipped = Object.entries(box.no_card_24h).map(([k, n]) => `${n} ${k.toLowerCase()}`);
  $("#no-card").hidden = !skipped.length;
  $("#no-card").textContent = "Left out in the last 24 hours: " + skipped.join(", ");
  if (box.step !== me.step || box.calls_seen !== me.calls_seen) {
    await reload();
    if (!$("#setup").hidden && shownStep === "try") stepTry.refresh();
  }
  if (!$("#calls").hidden && (changed || !$("#call-list").children.length)) drawCalls();
}

function poll() {
  clearTimeout(pollTimer);
  const turn = async () => {
    await refresh().catch(() => {});
    if (token) pollTimer = setTimeout(turn, document.hidden ? 5000 : 1500);
  };
  turn();
}

document.addEventListener("visibilitychange", () => !document.hidden && me && poll());

async function start() {
  // Links that open the app: #code= signs this phone in once, #invite= is kept until sign-up.
  const link = new URLSearchParams(location.hash.slice(1));
  if (link.has("code") || link.has("invite")) history.replaceState(null, "", location.pathname);
  if (link.has("invite")) localStorage.setItem(INVITE, link.get("invite"));
  try {
    if (token) await signIn(token);
    else if (link.has("code")) await useCode(link.get("code"));
  } catch (e) {
    if (link.has("code")) toast(e.message);
    else if (e.status !== 401) {
      toast(e.message); // offline: keep the sign-in and try again
      return setTimeout(start, 3000);
    }
  }
  route();
}

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/app/sw.js", { scope: "/app/" }).catch(() => {});
start();
