// The Suno app: one chat, and Suno's page behind its picture. No framework, no build step.
// Text from the server only ever goes in as text, never as HTML.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const KEYS = { token: "suno.token", invite: "suno.invite", theme: "suno.theme", colour: "suno.colour", noAlerts: "suno.no-alerts" };
const IOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const ANDROID = /Android/.test(navigator.userAgent);
const INSTALLED = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const ICONS = {
  call: "M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2",
  up: "M12 19V5M6 11l6-6 6 6",
  back: "M15 5l-7 7 7 7",
  close: "M6 6l12 12M18 6L6 18",
};
const COLOURS = { Pink: ["#ff86a9", "#d63d74"], Blue: ["#86b4ff", "#3a6fd8"], Green: ["#82d6a6", "#23875a"], Yellow: ["#ffd15c", "#b87400"] };
const QUIET = "22:00-07:00";
const PAGE = 30; // how many calls the chat shows at first

let token = localStorage.getItem(KEYS.token) || "";
let me = null; // GET /me
let box = null; // GET /inbox
let numbers = null; // GET /numbers, only while picking one
let draft = null; // signing up: {step: "name" | "phone", name, lines}
let sending = ""; // a message on its way to Suno
let words = ""; // what's being said on a call that's still going
let alerts = "unknown"; // on | off | blocked | home (iPhone, not on the Home Screen) | none
let found = ""; // the call a notification opened
let shown = PAGE;
let pollTimer = null;
const open = new Set(); // calls whose words are open
const details = new Map(); // call id -> GET /calls/{id}
const rung = new Set();

// ---------- helpers ----------

function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "value") n.value = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  n.append(...kids.flat(Infinity).filter((x) => x != null && x !== false && x !== ""));
  return n;
}

function icon(name) {
  const t = document.createElement("template");
  t.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${ICONS[name]}"/></svg>`;
  return t.content.firstChild;
}

const p = (text, cls) => el("p", { class: cls }, text);
const row = (...kids) => el("div", { class: "row" }, ...kids);
const btn = (text, onclick, cls = "", ic) => el("button", { type: "button", class: "btn " + cls, onclick: (ev) => busy(ev.currentTarget, onclick) }, ic && icon(ic), text);
const link = (text, onclick, props = {}) => el("button", { type: "button", class: "link", ...props, onclick: (ev) => busy(ev.currentTarget, onclick) }, text);
const waiting = (text) => el("div", { class: "busy" }, el("span", { class: "dots", "aria-hidden": "true" }, el("i"), el("i"), el("i")), el("span", {}, text));
const store = (key, value) => (value ? localStorage.setItem(key, value) : localStorage.removeItem(key));

/** Disable the button while its work runs, and say what went wrong if it fails. */
async function busy(button, work) {
  button.disabled = true;
  try {
    await work();
  } catch (e) {
    if (e.status !== 401) toast(e.message);
  } finally {
    button.disabled = false;
  }
}

function toast(text) {
  const t = $("#toast");
  t.textContent = text;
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
    offline(true);
    throw new Error("Can't reach Suno. Check your internet and try again.");
  }
  offline(false);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && token) signedOut();
    const text = typeof data.detail === "string" ? data.detail : "Something went wrong. Try again.";
    throw Object.assign(new Error(text), { status: res.status });
  }
  return data;
}

function offline(now) {
  if (offline.now === now) return;
  offline.now = now;
  drawStatus();
}

function when(iso) {
  const d = new Date(iso);
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString([], { day: "numeric", month: "short" });
}

async function copy(text, done) {
  try {
    await navigator.clipboard.writeText(text);
    toast(done);
  } catch (_) {
    toast("Couldn't copy. Press and hold the text to copy it.");
  }
}

async function share(title, url, done) {
  if (navigator.share) await navigator.share({ title, url }).catch(() => {});
  else await copy(url, done);
}

const settled = () => me?.step === "done";

// ---------- signing in and out ----------

async function signIn(newToken) {
  token = newToken;
  store(KEYS.token, token);
  const invite = localStorage.getItem(KEYS.invite);
  if (invite) {
    await api("/invite", { code: invite }).catch(() => {});
    store(KEYS.invite, "");
  }
  me = await api("/me");
  draft = null;
  await findAlerts();
  view("chat");
  poll();
}

function signedOut() {
  store(KEYS.token, "");
  token = words = sending = "";
  me = box = numbers = draft = null;
  open.clear();
  details.clear();
  clearTimeout(pollTimer);
  $("#scrim").hidden = true;
  view("meet");
}

async function useCode(code) {
  const r = await api("/signin", { code: code.trim().replace(/^.*#(code|token)=/, "") });
  await signIn(r.token);
}

function signInSheet() {
  const code = field("Sign-in code", { id: "code", autocomplete: "off", autocapitalize: "characters", required: true });
  sheet("I already have Suno",
    p("On your other phone, tap Suno's picture, then You, then Add another phone.", "soft"),
    form("Sign in", async () => { await useCode(code.input.value); close(); }, code));
}

// ---------- views ----------

function view(name) {
  for (const v of ["meet", "chat", "me"]) $("#" + v).hidden = v !== name;
  view.now = name;
  if (name === "me") drawPage();
  if (name === "chat") draw();
  drawFaces();
}

function drawFaces() {
  const mood = box?.on_call || box?.live.some((s) => !s.decision) ? "talking" : me?.paused ? "asleep" : "";
  if (drawFaces.mood === mood) return;
  drawFaces.mood = mood;
  document.querySelectorAll("[data-face]").forEach((s) => s.replaceChildren(face(+s.dataset.face, mood)));
}

function drawStatus() {
  const todo = box ? box.calls.filter((c) => c.todo).length : 0;
  $("#stat").textContent = offline.now ? "Offline"
    : !me || !settled() ? (box?.calls.length ? "Setup isn't finished" : "Getting to know you")
    : box?.on_call ? "On a call"
    : me.paused ? "Paused"
    : todo ? `${todo} to call back` : "All caught up";
  document.title = box?.live.some((s) => !s.decision) ? "Call for you · Suno" : "Suno";
}

// ---------- the chat: a list of keyed items, so only what changed is drawn again ----------

const say = (key, text, ...more) => ({ key, sig: text, make: () => el("div", { class: "says" }, p(text), ...more) });
const you = (key, text) => ({ key, sig: text, make: () => el("div", { class: "you" }, text) });
const wait = (key, text) => ({ key, sig: text, make: () => waiting(text) });

function items() {
  if (!me) return draft ? [...draft.lines.map(([who, text], i) => (who === "you" ? you : say)("d" + i, text)), sending && wait("wait", "Setting up")] : [];
  // Someone changing their number has calls already, so those stay above the steps.
  const first = !settled() && !box?.calls.length;
  const out = settled() ? past() : first ? setup(true) : [...past(), ...setup(false)];
  if (sending) out.push(you("sending", sending), wait("wait", "Thinking"));
  if (box?.checking) out.push(wait("checking", "Ringing you. Don't pick up"));
  if (box?.on_call && !box.live.length) out.push(...onCall());
  return out.concat((box?.live || []).map(liveCard).reverse());
}

function setup(first) {
  const out = first ? [say("s-hi", `Good to meet you, ${me.name}.`)] : [];
  if (me.step === "number") {
    const why = {
      ready: "I have a free number for you. Your missed calls get forwarded to it, and you never need to give it out.",
      none: "I need a number to answer on. My free ones are all taken right now, so check back later or use your own.",
      invite: "I need a number to answer on. For a free one you need an invite. Or use your own.",
    };
    out.push(numbers ? say("s-num", why[numbers.suno]) : wait("s-look", "Looking for a number"));
  } else {
    out.push(
      say("s-got", `I answer on ${me.number}. People keep calling your usual number.`),
      say("s-dial", "Now send me the calls you miss. Dial this once from your SIM. Your phone still rings first."),
      { key: "s-code", sig: me.forward_on, make: () => el("div", { class: "card" }, codeBlock(me.forward_on), el("div", { class: "links" }, link("How do I dial it?", dialSheet))) }
    );
  }
  return first ? out.concat((box?.chat || []).map(line)) : out;
}

function past() {
  const calls = box ? box.calls : [];
  const all = [...calls.slice(0, shown).map((c) => ({ at: c.at, item: note(c) })), ...(box?.chat || []).map((m) => ({ at: m.at, item: line(m) }))];
  const oldest = calls.length > shown ? calls[shown - 1].at : "";
  const out = all.filter((x) => x.at >= oldest).sort((a, b) => (a.at < b.at ? -1 : 1)).map((x) => x.item);
  if (oldest) out.unshift({ key: "more", sig: "", make: () => link("Show earlier calls", () => { shown += PAGE; draw(); }) });
  if (!out.length) out.push(say("empty", `I'm ready, ${me.name}. When you miss a call, I'll tell you here who it was and what they wanted.`));
  if (["off", "home"].includes(alerts) && !localStorage.getItem(KEYS.noAlerts)) out.push(alertCard());
  if (box?.offer) out.push(offerCard(box.offer));
  return out;
}

const line = (m) => m.role === "you" ? you("m" + m.id, m.text) : {
  key: "m" + m.id,
  sig: m.text + m.undo,
  make: () => el("div", { class: "says" }, p(m.text), m.undo && link("Undo", async () => { await api(`/chat/${m.id}/undo`, {}); await reload(); })),
};

/** A finished call. One that needs nothing from you is a single line. */
function note(c) {
  const isOpen = open.has(c.id);
  const more = () => el("div", { class: "links" },
    link(isOpen ? "Hide what was said" : "What was said", () => toggle(c.id), { "aria-expanded": String(isOpen) }),
    c.label !== "Test call" && link("More", () => callerSheet(c), { "aria-label": "More about " + c.who }));
  const body = () => isOpen && transcript(c);
  return {
    key: "c" + c.id,
    sig: JSON.stringify([c, isOpen, details.has(c.id), found === c.id]),
    make: () => c.short
      ? el("div", { class: "says", id: "call-" + c.id }, p(c.short), more(), body())
      : el("article", { class: "card" + (found === c.id ? " found" : ""), id: "call-" + c.id },
          el("div", { class: "top" }, el("b", {}, c.who), el("span", { class: "soft small" }, c.todo || c.label === "Test call" ? when(c.at) : c.label)),
          p(c.line),
          c.unsure && el("div", { class: "unsure" }, el("span", {}, c.unsure), !isOpen && link("Hear it", () => toggle(c.id))),
          c.call_back && row(
            el("a", { class: "btn" + (c.todo ? " main" : ""), href: "tel:" + c.call_back.replace(/[^\d+]/g, ""), onclick: () => mark(c, "called_back") }, icon("call"), "Call back"),
            btn("WhatsApp", () => whatsappSheet(c))),
          more(), body()),
  };
}

async function toggle(id) {
  if (open.delete(id)) return draw();
  if (!details.has(id)) details.set(id, await api("/calls/" + encodeURIComponent(id)));
  open.add(id);
  draw();
}

/** Bolna writes "assistant:" and "user:" before each line. */
function spokenLines(text, caller) {
  return text.split("\n").filter((l) => l.trim()).map((l) => {
    const m = /^\s*(assistant|user)\s*:\s*(.*)$/i.exec(l);
    const suno = m && m[1].toLowerCase() === "assistant";
    return el("p", { class: suno && "suno" }, m && el("b", {}, (suno ? "Suno" : caller) + " "), m ? m[2] : l);
  });
}

function transcript(c) {
  const d = details.get(c.id);
  if (!d) return null;
  return el("div", { class: "said" },
    d.transcript ? spokenLines(d.transcript, c.label === "Test call" ? "You" : "Caller") : p("Nothing was written down for this call.", "soft"),
    d.recording_url && el("audio", { controls: true, preload: "none", src: d.recording_url, "aria-label": "Recording of the call" }),
    d.facts.length > 0 && el("dl", { class: "facts" }, d.facts.map(([k, v]) => [el("dt", {}, k), el("dd", {}, v)])));
}

const mark = async (c, action) => { await api(`/calls/${encodeURIComponent(c.id)}/${action}`, {}).catch((e) => toast(e.message)); await refresh(); };

function onCall() {
  const last = words.split("\n").filter((l) => l.trim()).slice(-4).join("\n");
  return [
    last && { key: "words", sig: last, make: () => el("div", { class: "said" }, spokenLines(last, "Caller")) },
    wait("on-call", last ? "Listening" : "You missed a call. I'm asking what they want"),
  ];
}

const offerCard = (o) => {
  const answer = (yes) => async () => { await api("/offer", { number: o.number, yes }); await refresh(); };
  return { key: "offer", sig: o.text, make: () => el("div", { class: "card" }, p(o.text), row(btn("Yes", answer(true), "main"), btn("No thanks", answer(false)))) };
};

/** Draw the chat. Things already there and unchanged stay put, so a playing recording keeps playing. */
function draw() {
  const log = $("#log");
  const list = items().filter(Boolean);
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  const old = new Map([...log.children].map((n) => [n.dataset.key, n]));
  let added = false;
  const nodes = list.map((it) => {
    const have = old.get(it.key);
    if (have && have.dataset.sig === it.sig) return have;
    added ||= !have;
    const n = it.make();
    Object.assign(n.dataset, { key: it.key, sig: it.sig });
    return n;
  });
  const keep = new Set(nodes);
  const focused = document.activeElement?.closest?.("#log > *")?.dataset.key;
  for (const n of [...log.children]) if (!keep.has(n)) n.remove();
  nodes.forEach((n, i) => log.children[i] !== n && log.insertBefore(n, log.children[i] || null));
  if (focused && document.activeElement === document.body) $("button, a", nodes.find((n) => n.dataset.key === focused) || log)?.focus({ preventScroll: true });
  if (atEnd || (added && !draw.done)) log.scrollTop = log.scrollHeight;
  draw.done = nodes.length > 0;
  drawQuick();
  drawStatus();
  drawFaces();
}

function drawQuick() {
  let q = [];
  if (!me || box?.live.some((s) => !s.decision) || box?.checking) q = [];
  else if (settled()) {
    if (me.paused) q.push(["Resume", () => tell("Resume")]);
    if (box?.calls.some((c) => c.todo)) q.push(["Who called?", () => tell("Who called?")]);
    if (me.kind !== "broker") q.push(["Ask callers something", () => { $("#say").value = "Ask "; $("#say").focus(); }]);
  } else if (me.step === "number") {
    if (numbers?.suno === "ready") q.push(["Get my number", takeNumber, "main"]);
    if (numbers?.suno === "invite") q.push(["I have an invite", inviteSheet]);
    if (numbers) q.push(["Use my own number", ownSheet]);
  } else {
    q.push([me.step === "forward" ? "I've dialed it" : "Check again", check, "main"], ["Hear me first", callMe]);
    if (me.number_source === "suno") q.push(["Use my own number", ownSheet]);
  }
  const sig = JSON.stringify(q);
  if (drawQuick.sig === sig) return;
  drawQuick.sig = sig;
  $("#quick").replaceChildren(...q.map(([text, work, cls]) => btn(text, work, cls)));
}

/** The forwarding code. iPhones refuse to dial these from a link, so there you copy it. */
function codeBlock(code, name = "Copy the code") {
  return [
    el("div", { class: "code" }, code),
    row(ANDROID && el("a", { class: "btn", href: "tel:" + code.replaceAll("#", "%23") }, icon("call"), "Open dialer"),
      btn(name, () => copy(code, ANDROID ? "Copied" : "Copied. Now paste it in the Phone app."))),
  ];
}

// ---------- a caller waiting for you ----------

const DECIDED = {
  put_through: "Putting them through to you",
  message: "Taking a message",
  decline: "Ending the call politely",
  timeout: "No answer from you, so I'm taking a message",
};

function liveCard(s) {
  const act = (text, decision, cls, ic) => btn(text, async () => { 
    const said = (await api("/live/" + s.id, { decision })).toast;
    await refresh();
    const now = box.live.find((x) => x.id === s.id);
    if (now && now.decision !== decision) toast(said); // someone or something was faster
  }, cls, ic);
  liveCard.ends = s.decision ? 0 : Date.now() + s.seconds_left * 1000;
  liveCard.id = s.id;
  const total = box.timeout_s;
  return {
    key: "live" + s.id,
    sig: s.decision,
    make: () => s.decision
      ? el("div", { class: "card" }, waiting(DECIDED[s.decision]), ["message", "timeout"].includes(s.decision) && act("Take it after all", "put_through"))
      : el("div", { class: "card", role: "alert" },
          el("div", { class: "top" }, el("b", {}, s.who), el("span", { class: "soft small" }, s.vip ? "Important" : "On the line")),
          p(s.about || "They didn't say why."),
          s.number && p(s.number, "soft small"),
          el("div", { class: "wave-bar" }, el("i", { "data-total": total, style: `width:${(100 * s.seconds_left) / total}%` })),
          el("p", { class: "soft small left", "aria-live": "off" }, `I'll take a message in ${s.seconds_left}s`),
          act("Take it", "put_through", "main", "call"),
          row(act("Get a message", "message"), act("Decline", "decline"))),
  };
}

setInterval(() => {
  const card = $(`[data-key="live${liveCard.id}"]`);
  if (!card || !liveCard.ends || !$(".left", card)) return;
  const left = Math.max(0, Math.ceil((liveCard.ends - Date.now()) / 1000));
  const bar = $(".wave-bar i", card);
  bar.style.width = (100 * left) / bar.dataset.total + "%";
  $(".left", card).textContent = left ? `I'll take a message in ${left}s` : "Taking a message";
}, 1000);

/** The first time a call shows up: bring it on screen and make a sound. */
function announce(live) {
  const fresh = live.filter((s) => !s.decision && !rung.has(s.id));
  if (!fresh.length) return;
  fresh.forEach((s) => rung.add(s.id));
  beep();
  navigator.vibrate?.([300, 150, 300, 150, 300]);
  $("#scrim").hidden = true;
  view("chat");
  $("#log").scrollTop = $("#log").scrollHeight;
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

// ---------- talking to Suno ----------

function hello() {
  if (!draft) draft = { step: "name", lines: [["suno", "Hi, I'm Suno. When you miss a call, I pick up and ask what they wanted."], ["suno", "Who should I say I work for?"]] };
  view("chat");
  placeholder();
  $("#say").focus();
}

function placeholder() {
  const say = $("#say");
  const step = !me && draft?.step;
  say.placeholder = { name: "Your name", phone: "98765 43210" }[step] || "Message Suno";
  say.type = step === "phone" ? "tel" : "text";
  say.setAttribute("aria-label", { name: "Your name", phone: "Your mobile number" }[step] || "Message Suno");
  say.autocomplete = { name: "name", phone: "tel" }[step] || "off";
}

$("#composer").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const input = $("#say");
  const text = input.value.trim();
  if (!text || sending) return;
  input.value = "";
  try {
    await (me ? tell(text) : signUp(text));
  } catch (e) {
    if (!input.value) input.value = text; // nothing typed is lost
    if (e.status !== 401) toast(e.message);
  }
});

async function tell(text) {
  sending = text;
  draw();
  $("#log").scrollTop = $("#log").scrollHeight;
  try {
    await api("/chat", { text });
    await reload();
  } finally {
    sending = "";
    draw();
  }
  $("#log").scrollTop = $("#log").scrollHeight;
}

/** Two answers make an account: a name, then a mobile number. */
async function signUp(text) {
  draft.lines.push(["you", text]);
  if (draft.step === "name") {
    draft.name = text;
    draft.step = "phone";
    draft.lines.push(["suno", "And what's your mobile number? It's how I put calls through to you. Calls I answer are recorded and written down for you, and you can delete them any time."]);
    placeholder();
    return draw();
  }
  sending = text;
  draw();
  try {
    const r = await api("/signup", { name: draft.name, phone: text, invite: localStorage.getItem(KEYS.invite) || "" });
    sending = "";
    store(KEYS.invite, "");
    await signIn(r.token);
    placeholder();
  } catch (e) {
    sending = "";
    if (draft) draft.lines.push(["suno", e.message]);
    draw();
  }
}

// ---------- setting up ----------

async function takeNumber() {
  toast("Setting up your number…");
  me = await api("/numbers/suno", {});
  $("#toast").hidden = true;
  draw();
}

async function check() {
  await api("/check", {});
  await reload();
}

async function callMe() {
  if (!me) return toast("Tell me your name first");
  toast((await api("/testcall", {})).message);
}

function inviteSheet() {
  const code = field("Invite code", { id: "invite", autocomplete: "off", autocapitalize: "characters", required: true });
  sheet("I have an invite", form("Use it", async () => {
    const { ok } = await api("/invite", { code: code.input.value.trim().replace(/^.*#invite=/, "") });
    if (!ok) throw new Error("That invite doesn't work. Each one works once.");
    numbers = await api("/numbers");
    close();
  }, code));
}

function dialSheet() {
  sheet("How to dial it",
    el("ol", {}, (ANDROID ? ["Tap Open dialer, then the call button.", "Wait for the message that forwarding is on.", "Come back here."]
      : [IOS ? "Copy the code, open the Phone app and tap Keypad." : "Open your phone's dialer.", IOS ? "Press and hold above the keys, tap Paste, then call." : "Type the code and press call.", "Wait for the message that forwarding is on, then come back."]).map((t) => el("li", {}, t))),
    h2("It didn't work"),
    p("Turn off Wi-Fi and dial again. On two SIMs, dial from the one people call you on. On Android, try with 4G calling (VoLTE) off for a minute. Some prepaid plans block forwarding, and your carrier's helpline can turn it on."),
    h2("If you use Truecaller Assistant"),
    p("A SIM forwards missed calls to one place only. This code moves them from Truecaller Assistant to me. Truecaller's caller ID keeps working."),
    h2("To undo it"),
    p(`Dial ${me.forward_off} any time.`));
}

/** Bring your own number: connect a Bolna account once, then pick from the numbers on it. */
async function ownSheet() {
  const options = await api("/numbers");
  if (options.connected) return pickSheet(options.numbers);
  const key = field("Bolna API key", { id: "key", type: "password", autocomplete: "off", required: true });
  sheet("Use my own number",
    p("My voice runs on Bolna, so your number connects through a Bolna account. It can be from Bolna, Plivo, Exotel, Twilio or Vobiz. You pay them directly.", "soft"),
    el("ol", {},
      el("li", {}, el("a", { href: "https://platform.bolna.ai/developers", target: "_blank", rel: "noopener" }, "Open Bolna's API Keys page"), " and sign in."),
      el("li", {}, "Tap Create a new API Key, and copy it."),
      el("li", {}, "Paste it here.")),
    form("Find my numbers", async () => {
      const { numbers: mine } = await api("/numbers/connect", { key: key.input.value });
      me = await api("/me"); // a Suno number was given back just now
      pickSheet(mine);
    }, key, p("It's stored encrypted, and only used to set me up and answer your calls.", "soft small")));
}

function pickSheet(list) {
  const again = btn("Check again", async () => pickSheet((await api("/numbers")).numbers));
  const help = [h2("Not in the list?"), p("In Bolna, open Settings, then Integrations, and connect your Plivo, Exotel, Twilio or Vobiz account. To buy one, open Deploy, then My Numbers.", "soft small")];
  if (!list.length) return sheet("Pick a number", p("Bolna is connected, but there's no phone number on that account yet."), again, help);
  const warn = p("Another agent answers this number now. I'll replace it.");
  const chosen = () => list.find((n) => n.id === $("[name=number]:checked").value);
  const pick = form("Answer on this number", async () => {
    const n = chosen();
    if (me.number) me = await api("/numbers", undefined, "DELETE");
    me = await api("/numbers/use", { id: n.id, replace: n.busy });
    close();
    view("chat");
  }, el("div", {}, list.map((n, i) => el("label", { class: "pick" }, el("input", { type: "radio", name: "number", value: n.id, checked: i === 0 }), n.number))), warn);
  const look = () => (warn.hidden = !chosen().busy);
  pick.addEventListener("change", look);
  sheet("Pick a number", pick, again, help);
  look();
}

// ---------- alerts on this phone ----------

async function subscription() {
  const reg = await navigator.serviceWorker?.getRegistration("/app/");
  return reg?.pushManager ? reg.pushManager.getSubscription() : null;
}

async function findAlerts() {
  if (IOS && !INSTALLED) alerts = "home";
  else if (!("Notification" in window && "serviceWorker" in navigator)) alerts = "none";
  else if (Notification.permission === "denied") alerts = "blocked";
  else alerts = Notification.permission === "granted" && (await subscription().catch(() => null)) ? "on" : "off";
}

async function setAlerts() {
  if (alerts === "on") {
    const sub = await subscription().catch(() => null);
    if (sub) {
      await api("/push/unsubscribe", { endpoint: sub.endpoint });
      await sub.unsubscribe();
    }
  } else if (alerts === "home") return homeSheet();
  else if (alerts === "none") throw new Error("This browser can't show alerts. Open Suno in Chrome on Android, or in Safari on iPhone.");
  else {
    beep(); // a tap is what lets the page make sound later
    if ((await Notification.requestPermission()) !== "granted") {
      await findAlerts();
      throw new Error("Alerts are blocked. Allow notifications for this site in your browser's settings.");
    }
    const reg = await navigator.serviceWorker.ready;
    const { public_key } = await api("/push/key");
    const raw = atob((public_key + "===".slice((public_key.length + 3) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
    const sub = (await reg.pushManager.getSubscription()) ||
      (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: Uint8Array.from(raw, (c) => c.charCodeAt(0)) }));
    const { endpoint, keys } = sub.toJSON();
    await api("/push/subscribe", { endpoint, keys });
    await api("/push/test", {});
    toast("Alerts are on. A test one is on its way.");
  }
  await findAlerts();
}

const alertCard = () => ({
  key: "alerts",
  sig: alerts,
  make: () => el("div", { class: "card" }, p("Should I ring this phone when a caller is waiting or leaves a message? It works with the app closed."),
    row(btn(alerts === "home" ? "Show me how" : "Turn on alerts", async () => { await setAlerts(); draw(); }, "main"),
      btn("Not now", () => { store(KEYS.noAlerts, "1"); draw(); }))),
});

/** An iPhone web app only gets alerts from the Home Screen, where it starts signed out.
 *  The new icon opens a one-time sign-in link, so it carries on where this left off. */
async function homeSheet() {
  const { code } = await api("/signin-code", {});
  $("#manifest").href = "/app/manifest.webmanifest?code=" + encodeURIComponent(code);
  sheet("Add Suno to your Home Screen", p("iPhones only let me ring you from there.", "soft"),
    el("ol", {}, ["Tap Share in your browser.", "Tap Add to Home Screen.", "Open Suno from the new icon and turn on alerts."].map((t) => el("li", {}, t))));
}

// ---------- sheets ----------

const h2 = (text) => el("h2", {}, text);

function field(label, props) {
  const input = el(props.rows ? "textarea" : "input", props);
  const f = el("label", { class: "field" }, label, input);
  f.input = input;
  return f;
}

/** A form with its own place for what went wrong. */
function form(action, work, ...kids) {
  const err = el("p", { class: "error", role: "alert" });
  const go = el("button", { type: "submit", class: "btn main" }, action);
  return el("form", { onsubmit: async (ev) => {
    ev.preventDefault();
    err.textContent = "";
    go.disabled = true;
    try {
      await work();
    } catch (e) {
      err.textContent = e.message;
    } finally {
      go.disabled = false;
    }
  } }, ...kids, err, go);
}

function sheet(title, ...kids) {
  if ($("#scrim").hidden) sheet.from = document.activeElement;
  $("#sheet").replaceChildren(
    el("div", { class: "top" }, el("h1", { id: "sheet-title", tabindex: "-1" }, title), el("button", { type: "button", class: "ic", "aria-label": "Close", onclick: close }, icon("close"))),
    ...kids.flat(Infinity).filter(Boolean));
  $("#scrim").hidden = false;
  $("#sheet").scrollTop = 0;
  $("#sheet-title").focus();
}

function close() {
  $("#scrim").hidden = true;
  if (view.now === "me") drawPage();
  else if (view.now === "chat") draw();
  const back = sheet.from?.isConnected ? sheet.from : view.now === "me" && [...document.querySelectorAll("#page .li")].find((n) => n.dataset.name && n.dataset.name === sheet.from?.dataset?.name);
  back?.focus?.();
}

$("#scrim").addEventListener("click", (ev) => ev.target.id === "scrim" && close());
addEventListener("keydown", (ev) => {
  if ($("#scrim").hidden) return;
  if (ev.key === "Escape") return close();
  if (ev.key !== "Tab") return;
  const all = [...$("#sheet").querySelectorAll("button, a, input, textarea")].filter((n) => !n.disabled && n.offsetParent);
  const at = all.indexOf(document.activeElement);
  if (ev.shiftKey && at <= 0) all.at(-1).focus();
  else if (!ev.shiftKey && at === all.length - 1) all[0].focus();
  else return;
  ev.preventDefault();
});

function whatsappSheet(c) {
  const text = field("Message", { rows: 3 });
  const first = c.who.split(",")[0];
  text.input.value = `Hi${/^[+\d]|^Unknown/.test(first) ? "" : " " + first}, this is ${me.name}. I missed your call. Is now a good time to talk?`;
  const digits = c.call_back.replace(/\D/g, "");
  sheet("WhatsApp " + first, text, btn("Open WhatsApp", async () => {
    window.open(`https://wa.me/${digits.length === 10 ? "91" + digits : digits}?text=${encodeURIComponent(text.input.value)}`, "_blank", "noopener");
    close();
    await mark(c, "messaged");
  }, "main"));
}

async function callerSheet(c) {
  const d = await api("/calls/" + encodeURIComponent(c.id));
  const act = (action, done) => async () => { const r = await api(`/calls/${encodeURIComponent(c.id)}/${action}`, {}); close(); toast(done || r.message); await refresh(); };
  const forget = (done) => async () => { await api("/people/" + encodeURIComponent(d.number), undefined, "DELETE"); close(); toast(done); await refresh(); };
  sheet(c.who,
    p(d.number ? (d.facts.find(([k]) => k === "Number") || [])[1] || d.number : "Your carrier didn't pass on this caller's number.", "soft"),
    c.todo ? btn("I've called back", act("called_back"), "main") : d.handled && btn("Move back to waiting", act("reopen"), "main"),
    d.lead && d.handled !== "not_a_lead" && btn("Not a lead", act("not_a_lead")),
    d.number && [
      d.relation === "vip" ? btn("Not important any more", forget("Saved")) : btn("Mark as important", act("vip")),
      d.relation === "blocked" ? btn("Unblock", forget("Unblocked")) : btn("Block", act("block"), "bad"),
    ]);
}

function questionsSheet() {
  const save = async (questions) => { me = await api("/me", { questions }, "PATCH"); questionsSheet(); };
  const q = field("Add a question", { id: "question", maxlength: 120, required: true, placeholder: "Which area do they want?" });
  const list = me.questions;
  sheet("What Suno asks", p("I always get the name, the reason and when to call back. I ask these too when they fit.", "soft"),
    list.length > 0 && el("div", { class: "group" }, list.map((text, i) => el("div", { class: "li" }, el("span", {}, text),
      el("button", { type: "button", class: "btn", "aria-label": "Remove " + text, onclick: (ev) => busy(ev.currentTarget, () => save(list.filter((_, j) => j !== i))) }, "Remove")))),
    list.length < 5 ? form("Add", () => save([...list, q.input.value]), q) : p("Five is the most I can ask before callers hang up.", "soft"));
}

async function peopleSheet() {
  const rows = await api("/people");
  const kinds = { vip: "important", blocked: "blocked", contact: "saved" };
  const name = field("Name", { id: "p-name", maxlength: 100 });
  const number = field("Mobile number", { id: "p-number", type: "tel" });
  const add = (kind) => async () => {
    if (!name.input.value.trim() && kind === "vip") throw new Error("Add a name.");
    await api("/people", { name: name.input.value, number: number.input.value, kind });
    await peopleSheet();
  };
  peopleSheet.count = rows.length;
  sheet("People", p(me.kind === "broker" ? "While I take property leads, I treat everyone the same. This only names callers for you." : "I always check with you when important people call, except in quiet hours. I turn blocked callers away.", "soft"),
    rows.length ? el("div", { class: "group" }, rows.map((r) => el("div", { class: "li" }, el("span", {}, `${r.name}, ${kinds[r.kind]}`),
      el("button", { type: "button", class: "btn", "aria-label": "Remove " + r.name, onclick: (ev) => busy(ev.currentTarget, async () => { await api("/people/" + encodeURIComponent(r.number), undefined, "DELETE"); await peopleSheet(); }) }, "Remove"))))
      : p("Nobody yet."),
    name, number, row(btn("Add as important", add("vip")), btn("Add as blocked", add("blocked"))));
}

function quietSheet() {
  const [a, b] = (me.quiet_hours || QUIET).split("-");
  const from = field("From", { id: "q-from", type: "time", value: a, required: true });
  const to = field("To", { id: "q-to", type: "time", value: b, required: true });
  const save = async (quiet_hours) => { me = await api("/me", { quiet_hours }, "PATCH"); close(); };
  sheet("Quiet hours", p("I take messages without ringing you. Real emergencies still get through. Times are India time.", "soft"),
    form("Save", () => save(`${from.input.value}-${to.input.value}`), row(from, to)),
    me.quiet_hours && btn("Turn off", () => save("")));
}

function numberSheet() {
  if (!me.number) return view("chat");
  sheet("Suno's number", p(me.number),
    me.caller_id === "hidden" && p("Your carrier hides callers' numbers from me, so I only have one to call back when they say it."),
    p("Dial this to send me your missed calls:", "soft"), codeBlock(me.forward_on),
    btn("Check that it works", async () => { await check(); close(); view("chat"); }),
    p("Dial this to stop:", "soft"), codeBlock(me.forward_off, "Copy the stop code"),
    btn("Change my number", () => sheet("Change your number?",
      p("Your missed calls stop reaching me until you dial the new code."),
      btn("Change it", async () => { me = await api("/numbers", undefined, "DELETE"); numbers = await api("/numbers"); close(); view("chat"); }, "bad"),
      btn("Keep it", numberSheet, "main"))));
}

function youSheet() {
  const name = field("Your name", { id: "y-name", value: me.name, maxlength: 60, required: true, autocomplete: "name" });
  const phone = field("Your mobile number", { id: "y-phone", type: "tel", value: me.phone, required: true, autocomplete: "tel" });
  sheet("You",
    form("Save", async () => { me = await api("/me", { name: name.input.value, phone: phone.input.value }, "PATCH"); close(); toast("Saved"); }, name, phone),
    btn("Add another phone", async () => {
      const { code } = await api("/signin-code", {});
      sheet("Add another phone", p("Open this link on the other phone, or type the code there. It works once, for an hour.", "soft"), el("div", { class: "code" }, code),
        row(btn("Send the link", () => share("Sign in to Suno", `${location.origin}/app/#code=${code}`, "Link copied"), "main"), btn("Copy the code", () => copy(code, "Code copied"))));
    }),
    btn("Sign out", async () => {
      const sub = await subscription().catch(() => null);
      if (sub) await api("/push/unsubscribe", { endpoint: sub.endpoint }).catch(() => {});
      await sub?.unsubscribe();
      await api("/signout", {});
      signedOut();
    }),
    me.operator ? p("This account runs the server, so it can't be deleted here.", "soft small")
      : btn("Delete my account", () => sheet("Delete everything?",
          p(`Your calls, people and number go away for good. Dial ${me.forward_off} first, so your missed calls stop coming to me.`),
          btn("Delete everything", async () => { await api("/me", undefined, "DELETE"); signedOut(); toast("Your account is deleted"); }, "bad"),
          btn("Keep it", youSheet, "main")), "bad"));
}

async function invitesSheet() {
  const rows = await api("/invites");
  sheet("Invites", p("Each invite works once. The person gets a number from your Bolna account, and you pay for their calls.", "soft"),
    btn("Create an invite", async () => {
      const { code } = await api("/invites", {});
      await share("Try Suno", `${location.origin}/app/#invite=${code}`, "Invite link copied");
      await invitesSheet();
    }, "main"),
    rows.length > 0 && el("div", { class: "group" }, rows.map((r) => el("div", { class: "li" }, el("span", {}, r.used_by || r.code), el("span", {}, r.used_by ? `${r.minutes} min of calls` : "Not used yet")))));
}

// ---------- Suno's page ----------

/** `focus` is the row that was just used: it was disabled meanwhile, so it lost the focus. */
function drawPage(focus) {
  if (!me) return;
  const page = $("#page");
  const top = page.scrollTop;
  const focused = focus || document.activeElement?.closest?.("#page [data-name]")?.dataset.name;
  const li = (name, now, work) => el("button", { type: "button", class: "li", "data-name": name, onclick: (ev) => busy(ev.currentTarget, work) }, el("span", {}, name), now && el("span", {}, now));
  const toggleRow = (name, on, work) => el("button", { type: "button", class: "li", role: "switch", "aria-checked": String(on), "data-name": name, onclick: (ev) => busy(ev.currentTarget, async () => { await work(!on); drawPage(name); }) }, el("span", {}, name), el("span", { class: "switch" }));
  const patch = (body) => async () => { me = await api("/me", body, "PATCH"); };
  const group = (title, ...kids) => el("div", { class: "group" }, h2(title), ...kids);
  const broker = me.kind === "broker";
  const calls = box ? box.calls : [];
  const left = Object.entries(box?.no_card_24h || {}).map(([k, n]) => `${n} ${k.toLowerCase()}`).join(", ");
  page.replaceChildren(...[
    el("div", { class: "head" }, face(48, me.paused ? "asleep" : box?.on_call ? "talking" : ""), el("div", {}, el("h1", {}, "Suno"), p(me.paused ? "Paused" : me.number ? "Answers on " + me.number : "No number yet", "soft"))),
    group("Calls", calls.length ? calls.slice(0, 8).map((c) => li(c.who, c.todo ? when(c.at) : c.label, () => openCall(c.id))) : p("No calls yet."), left && p(`Left out in the last day: ${left}.`, "soft small")),
    group("How Suno answers",
      me.number && toggleRow("Answer my missed calls", !me.paused, async (on) => { await patch({ paused: !on })(); await refresh(); }),
      !broker && toggleRow("Check with me live", me.screening === "on", (on) => patch({ screening: on ? "on" : "off" })()),
      !broker && li("What Suno asks", me.questions.length ? `${me.questions.length} of your own` : "The basics", questionsSheet),
      li("People", "", peopleSheet),
      !broker && li("Quiet hours", me.quiet_hours ? me.quiet_hours.replace("-", " to ") : "Off", quietSheet),
      toggleRow("Take property leads", broker, (on) => patch({ kind: on ? "broker" : "screener" })())),
    group("This phone",
      toggleRow("Alerts", alerts === "on", setAlerts),
      toggleRow("Dark mode", document.documentElement.dataset.theme === "dark", (on) => theme(on ? "dark" : "light")),
      el("div", { class: "li" }, el("span", {}, "Suno's colour"), el("div", { class: "colours" }, Object.entries(COLOURS).map(([name, [a]]) =>
        el("button", { type: "button", "aria-label": name, "aria-pressed": String(colour.now === name), "data-name": name, onclick: () => { colour(name); drawPage(); } }, el("i", { style: "background:" + a })))))),
    group("Account", li("Suno's number and code", me.number || "Not picked yet", numberSheet), li("You", me.name, youSheet), me.operator && li("Invites", "", invitesSheet)),
  ]);
  page.scrollTop = top;
  if (focused) $(`[data-name="${CSS.escape(focused)}"]`, page)?.focus({ preventScroll: true });
}

function theme(name) {
  document.documentElement.dataset.theme = name;
  store(KEYS.theme, name);
  $("meta[name=theme-color]").content = name === "dark" ? "#1d171a" : "#fff6f9";
}

function colour(name) {
  colour.now = COLOURS[name] ? name : "Pink";
  store(KEYS.colour, colour.now);
  ["--a", "--b"].forEach((v, i) => document.documentElement.style.setProperty(v, COLOURS[colour.now][i]));
}

/** Show one call in the chat, from a notification or Suno's page. */
function openCall(id) {
  if (!box) return;
  const at = box.calls.findIndex((c) => c.id === id);
  view("chat");
  if (at < 0) return;
  shown = Math.max(shown, at + 1);
  found = id;
  draw();
  document.getElementById("call-" + id)?.scrollIntoView({ block: "center" });
  setTimeout(() => { found = ""; draw(); }, 4000);
}

// ---------- keeping up to date ----------

async function reload() {
  me = await api("/me");
  await refresh();
}

async function refresh() {
  if (!token || !me) return;
  if (me.step === "number" && !numbers) numbers = await api("/numbers");
  const next = await api("/inbox");
  if (!me) return; // signed out while waiting
  const stepped = next.step !== me.step || next.calls_seen !== me.calls_seen;
  const changed = JSON.stringify(next.calls) !== JSON.stringify(box?.calls);
  box = next;
  if (stepped) me = await api("/me");
  if (box.on_call) words = (await api(`/calls/${encodeURIComponent(box.on_call.id)}/words`).catch(() => ({}))).transcript || "";
  else words = "";
  announce(box.live);
  if (view.now === "chat") draw();
  else {
    drawStatus();
    drawFaces();
    if (view.now === "me" && changed && $("#scrim").hidden) drawPage();
  }
}

function poll() {
  clearTimeout(pollTimer);
  const turn = async () => {
    await refresh().catch(() => {});
    if (token) pollTimer = setTimeout(turn, document.hidden ? 5000 : 1500);
  };
  return turn();
}

document.addEventListener("visibilitychange", () => !document.hidden && me && poll());

/** Links that open the app: #code= and #token= sign this phone in, #invite= is kept until sign-up,
 *  #call/ID comes from a notification. */
async function followLink() {
  const hash = location.hash.slice(1);
  if (!hash) return;
  history.replaceState(null, "", location.pathname);
  const params = new URLSearchParams(hash);
  if (params.has("invite")) store(KEYS.invite, params.get("invite"));
  const code = params.get("code") || params.get("token");
  if (code && !token) await useCode(code).catch((e) => toast(e.message));
  if (hash.startsWith("call/") && me) {
    await refresh().catch(() => {});
    openCall(decodeURIComponent(hash.slice(5)));
  }
}
addEventListener("hashchange", followLink);

async function start() {
  try {
    if (token) await signIn(token);
  } catch (e) {
    if (e.status !== 401) {
      toast(e.message); // offline: keep the sign-in and try again
      return setTimeout(start, 3000);
    }
  }
  if (!token) view("meet");
  await followLink();
}

$("#hello").addEventListener("click", hello);
$("#have").addEventListener("click", signInSheet);
$("#who").addEventListener("click", () => (me ? view("me") : toast("Tell me your name first")));
$("#back").addEventListener("click", () => { view("chat"); $("#who").focus(); });
$("#callme").addEventListener("click", (ev) => busy(ev.currentTarget, callMe));
for (const [id, name] of [["callme", "call"], ["send", "up"], ["back", "back"]]) $("#" + id).append(icon(name));
colour(localStorage.getItem(KEYS.colour));
theme(document.documentElement.dataset.theme);
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/app/sw.js", { scope: "/app/" }).catch(() => {});
start();
