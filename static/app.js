/* The whole behaviour of the website. No library, nothing from the internet. */
"use strict";
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const token = document.body.dataset.token;
let state = document.body.dataset.state ? JSON.parse(document.body.dataset.state) : null;
const memory = { get(k) { try { return localStorage.getItem(k); } catch { return null; } }, set(k, v) { try { localStorage.setItem(k, v); } catch { /* private window */ } } };

function make(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attributes)) node.setAttribute(k, v);
  node.append(...children);
  return node;
}

/* clock, "now" line and running durations */
function span(s) {
  s = Math.max(0, Math.floor(s));
  const two = n => String(n).padStart(2, "0");
  return s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min ${two(s % 60)} s` : `${Math.floor(s / 3600)} h ${two(Math.floor(s % 3600 / 60))} min`;
}
function tick() {
  const now = new Date(), text = now.toTimeString().slice(0, 8);
  $$("[data-clock]").forEach(n => { n.textContent = n.dataset.clock === "short" ? text.slice(0, 5) : text; });
  const part = (now.getHours() * 3600 + now.getMinutes() * 60 + now.getSeconds()) / 864;
  $$("[data-now]").forEach(n => { n.style.left = part + "%"; });
  $$("[data-since]").forEach(n => { n.textContent = span(now / 1000 - n.dataset.since); });
}
tick();
setInterval(tick, 1000);
const recorder = $("[data-recorder]");
if (recorder && recorder.scrollWidth > recorder.clientWidth) recorder.scrollLeft = ($("[data-now]", recorder).offsetLeft + $(".track", recorder).offsetLeft) - recorder.clientWidth * .6;

/* messages */
function say(text, ok = true) {
  const box = $("#toasts");
  if (!box) return;
  const node = make("div", { class: "toast" + (ok ? "" : " toast-error"), role: ok ? "status" : "alert" }, text);
  box.append(node);
  setTimeout(() => node.remove(), ok ? 4000 : 8000);
}
function announce(incident) {
  const high = incident.severity === "High";
  const node = make("div", { class: "toast toast-incident" + (high ? " toast-high" : "") });
  const link = make("a", { href: incident.url });
  link.append(incident.picture ? make("img", { src: incident.picture, alt: "" }) : make("span", { class: "no-picture" }, "No picture"),
    make("span", {}, make("strong", {}, incident.title), make("small", {}, `${incident.place}, ${incident.code}`), ...(incident.who?.length ? [make("small", {}, incident.who.join(", "))] : []), make("small", { class: "num" }, incident.time + (incident.by ? `, reported by ${incident.by}` : "") + (incident.test ? ", test" : ""))));
  const close = make("button", { class: "icon-btn", type: "button", "aria-label": "Close" });
  close.innerHTML = '<svg class="icon" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg>';
  close.onclick = () => node.remove();
  const quiet = make("button", { class: "btn-link", type: "button" }, "Block this type for 1 hour");
  quiet.onclick = async () => { const data = new FormData(); data.set("incident", incident.id); data.set("time", "hour"); const reply = await send("/incidents/blocked", data); node.remove(); say(reply.message, reply.ok); if (reply.ok) await refreshParts(); };
  node.append(link, close, ...(incident.by ? [] : [quiet]));
  $("#toasts").append(node);
  while ($$(".toast-incident", $("#toasts")).length > 3) $(".toast-incident", $("#toasts")).remove();       // never a wall of messages
  setTimeout(() => node.remove(), 15000);
}

/* sound: two short tones, made by the browser */
const soundButton = $("[data-sound]");
let audio = null;
const soundOn = () => memory.get("sound") !== "off";
function wake() {
  try { audio = audio || new AudioContext(); if (audio.state === "suspended") audio.resume(); } catch { /* no sound device */ }
}
function beep(high) {
  if (!soundOn() || !audio || audio.state !== "running") return;
  (high ? [880, 660, 880, 660] : [660, 880]).forEach((pitch, i) => {
    const tone = audio.createOscillator(), volume = audio.createGain(), at = audio.currentTime + i * .18;
    tone.frequency.value = pitch;
    volume.gain.setValueAtTime(0, at);
    volume.gain.linearRampToValueAtTime(.18, at + .02);
    volume.gain.linearRampToValueAtTime(0, at + .16);
    tone.connect(volume).connect(audio.destination);
    tone.start(at);
    tone.stop(at + .17);
  });
}
/* alarm: a loud siren for High incidents. It repeats until somebody presses Stop alarm or reviews the incident. */
const alarmBar = $("[data-alarm]");
let alarmTimer = null;
function siren() {
  wake();
  const silent = soundOn() && (!audio || audio.state !== "running");      // a fresh page may play sound only after a click
  if (alarmBar) $("[data-alarm-hint]", alarmBar).hidden = !silent;
  if (!soundOn() || silent) return;
  const tone = audio.createOscillator(), volume = audio.createGain(), limit = audio.createDynamicsCompressor(), at = audio.currentTime;
  tone.type = "square";
  for (let i = 0; i < 4; i++) { tone.frequency.setValueAtTime(760, at + i * .5); tone.frequency.linearRampToValueAtTime(1500, at + i * .5 + .25); tone.frequency.linearRampToValueAtTime(760, at + i * .5 + .5); }
  volume.gain.setValueAtTime(0, at);
  volume.gain.linearRampToValueAtTime(.9, at + .03);
  volume.gain.setValueAtTime(.9, at + 1.95);
  volume.gain.linearRampToValueAtTime(0, at + 2);
  tone.connect(volume).connect(limit).connect(audio.destination);
  tone.start(at);
  tone.stop(at + 2);
}
const alarmKey = a => a ? `${a.id}-${a.title}` : "";
function alarm(found) {
  const on = Boolean(found) && memory.get("alarm-stopped") !== alarmKey(found);
  if (alarmBar) {
    alarmBar.hidden = !on;
    if (on) { $("[data-alarm-link]", alarmBar).href = found.url; $("[data-alarm-text]", alarmBar).textContent = `${found.title}, ${found.place} (${found.code})`; }
  }
  if (on && !alarmTimer) {
    siren();
    alarmTimer = setInterval(siren, 2600);
    if (window.Notification && Notification.permission === "granted" && memory.get("alarm-shown") !== alarmKey(found)) {
      memory.set("alarm-shown", alarmKey(found));
      const note = new Notification(found.title, { body: `${found.place} (${found.code}), ${found.time}`, icon: found.picture || undefined, requireInteraction: true });
      note.onclick = () => { window.focus(); location.href = found.url; };
    }
  }
  if (!on && alarmTimer) { clearInterval(alarmTimer); alarmTimer = null; }
}
$("[data-alarm-stop]")?.addEventListener("click", () => { memory.set("alarm-stopped", alarmKey(state.alarm)); alarm(null); });
$("[data-alarm-test]")?.addEventListener("click", () => { wake(); setTimeout(() => { if (!soundOn()) say("The alert sound is off. Switch it on with the speaker button at the top.", false); siren(); }, 80); });
$("[data-alarm-allow]")?.addEventListener("click", async () => {
  const reply = window.Notification ? await Notification.requestPermission() : "none";
  if (reply === "granted") { new Notification("Notifications are on", { body: "Serious incidents appear here, also when another window is open." }); say("Notifications are on for this computer."); }
  else say("The browser blocks notifications. Allow them with the icon left of the address, then try again.", false);
});

if (soundButton) {
  const show = () => { soundButton.setAttribute("aria-pressed", soundOn()); soundButton.title = soundOn() ? "Alert sound is on" : "Alert sound is off"; };
  show();
  soundButton.onclick = () => { memory.set("sound", soundOn() ? "off" : "on"); show(); wake(); setTimeout(() => beep(false), 60); };
  ["pointerdown", "keydown"].forEach(e => document.addEventListener(e, wake, { once: true }));   // browsers allow sound only after a click
}

/* live state, every 2 seconds */
const words = { online: "Online", offline: "Offline", off: "Switched off", starting: "Connecting", waiting: document.body.dataset.copy !== undefined ? "Computer is off" : "Waiting for AI" };
const signs = {
  online: '<path d="M5 12.5l4.5 4.5L19 7.5"/>', offline: '<path d="M12 4l9 16H3zM12 10v4.5M12 17.2v.3"/>', off: '<path d="M12 4v8M7 7a7 7 0 1010 0"/>',
  other: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5l3.5 2"/>',
};
const pageTitle = document.title;
function paint() {
  if (!state) return;
  document.title = (state.active ? `(${state.active}) ` : "") + pageTitle;
  $$("[data-engine]").forEach(n => { n.className = `system is-${state.engine.level}`; $("span", n).textContent = state.engine.text; });
  $$("[data-online]").forEach(n => { n.textContent = `${state.online} of ${state.on} cameras online`; });
  $$("[data-online-short]").forEach(n => { n.textContent = `${state.online} of ${state.on} online`; });
  $$("[data-waiting]").forEach(n => { n.hidden = !state.waiting; n.textContent = state.waiting; });
  $$("[data-asked]").forEach(n => { n.hidden = !state.asked; n.textContent = state.asked; });
  $$("[data-joins]").forEach(n => { n.hidden = !state.joins; n.textContent = state.joins; });
  const line = $("[data-joins-line]");
  if (line) { line.hidden = !state.joins; $("[data-joins-number]", line).textContent = state.joins; $("[data-joins-word]", line).textContent = state.joins === 1 ? "registration waits" : "registrations wait"; }
  $$("[data-home]").forEach(n => { n.hidden = !state.home; n.textContent = state.home; });
  $$("[data-active]").forEach(n => { n.hidden = !state.active; $("span", n).textContent = `${state.active} active`; });
  for (const cam of state.cameras) {
    $$(`[data-cam-state="${cam.id}"]`).forEach(n => {
      n.className = `cam-state is-${cam.status}`;
      $("span", n).textContent = words[cam.status];
      $("svg", n).innerHTML = signs[cam.status] || signs.other;
    });
    $$(`[data-fps="${cam.id}"]`).forEach(n => { n.textContent = cam.status === "online" ? `${Math.round(cam.fps)} per s` : "-"; });
    const tile = $(`[data-camera="${cam.id}"].tile`);
    if (tile) paintTile(tile, cam);
  }
}
function paintTile(tile, cam) {
  $("[data-people]", tile).textContent = cam.status === "online" ? (cam.persons === 1 ? "1 person" : `${cam.persons} people`) : "";
  const red = $("[data-red]", tile), tip = $("[data-tip]", tile);
  if (red) { red.hidden = cam.status !== "online" || !cam.no_entry; red.textContent = `${cam.no_entry} without entry`; }
  if (tip) { tip.hidden = cam.status !== "online" || !cam.blurred; tip.textContent = "The picture is not sharp, so faces cannot be read. Turn the ring on the lens, or clean it."; }
  const alert = $(".tile-alert", tile), hot = cam.status !== "off" && cam.alert;
  alert.hidden = !hot;
  if (hot) { alert.textContent = hot.title; alert.href = `/incidents/${hot.id}`; }
  tile.classList.toggle("has-alert", Boolean(hot && hot.high));
  tile.classList.toggle("has-alert-medium", Boolean(hot && !hot.high));
  const texts = {
    offline: ["No picture" + (cam.seen ? ` since ${cam.seen}` : ""), tile.dataset.webcam ? "Press the camera key on the laptop keyboard, it may be switched off. Also close Zoom, Teams and Camera." : "Check the power, the network cable and the address of the camera."],
    off: ["Switched off", "An administrator can switch it on under Cameras."],
    starting: ["Connecting", "The picture appears in a few seconds."],
    waiting: document.body.dataset.copy !== undefined ? ["The college computer is off", "The live picture comes back when it is on."] : state.engine.level === "wait" ? ["The AI is starting", "This takes up to a minute."] : ["The AI is not running", "Close the Smart Campus window and start it again."],
  };
  const box = $(".tile-message", tile), text = texts[cam.status], key = text ? text.join() : "";
  if (box.dataset.key !== key) { box.dataset.key = key; box.replaceChildren(...(text ? [make("strong", {}, text[0]), make("p", {}, text[1])] : [])); }
  if (text) $("img", tile).hidden = true;
}

async function refreshParts() {
  for (const part of $$("[data-part]")) {
    if (part.contains(document.activeElement) && document.activeElement.matches("input, textarea, select")) continue;
    if ($("[data-join]:checked", part)) continue;                  // people are selected: the list waits until they are answered
    const reply = await fetch(part.dataset.part, { headers: { "X-Fetch": "1" } });
    if (!reply.ok) continue;
    const box = make("template");
    box.innerHTML = await reply.text();
    const fresh = box.content.firstElementChild, scroll = $("[data-recorder]", part)?.scrollLeft;
    const focused = part.contains(document.activeElement) ? document.activeElement : null;
    const again = focused && (focused.id ? "#" + focused.id : focused.getAttribute("href") ? `a[href="${focused.getAttribute("href")}"]` : null);
    part.replaceWith(fresh);
    if (scroll) $("[data-recorder]", fresh).scrollLeft = scroll;
    if (again) $(again, fresh)?.focus();
    $$("[data-player]", fresh).forEach(player);
    if (many) paintMany();
    if (fresh.matches("[data-player]")) player(fresh);
  }
  tick();
}
if ($(".enter-code")) setInterval(refreshParts, 20000);          // the code for phones changes every minute
let last = state ? state.last : 0, lost = 0;
async function poll() {
  try {
    const reply = await fetch(`/api/state?since=${last}`, { signal: AbortSignal.timeout(8000) });
    if (reply.status === 401) { location.href = "/login"; return; }
    if (!reply.ok) throw new Error(reply.status);
    const old = state;
    state = await reply.json();
    lost = 0;
    last = Math.max(last, state.last);
    paint();
    state.fresh.reverse().forEach(announce);
    if (state.fresh.some(i => i.severity === "High") && !state.alarm) beep(true);      // Medium: a message, but no sound
    alarm(state.alarm);
    if (old.mark !== state.mark || old.engine.ok !== state.engine.ok) await refreshParts();
  } catch {
    if (++lost === 3) $$("[data-engine]").forEach(n => { n.className = "system is-bad"; $("span", n).textContent = "No connection to the system"; });
  }
  setTimeout(poll, 2000);
}
if (state) { paint(); alarm(state.alarm); setTimeout(poll, 2000); }

/* live pictures: one after the other, about 12 per second, fewer with many cameras. Only the cameras that are visible on the screen are loaded. */
const offScreen = new WeakSet();
const far = document.body.dataset.far !== undefined;             // through the public link: a small picture about once a second
const pace = () => far ? 1000 : Math.max(80, 14 * $$("[data-live]").filter(i => !i.hidden).length);
const seen = window.IntersectionObserver ? new IntersectionObserver(list => list.forEach(e => { if (e.isIntersecting) offScreen.delete(e.target); else offScreen.add(e.target); }), { rootMargin: "120px" }) : null;
async function watch(img) {
  const frame = img.closest(".tile, .cam-thumb") || img.parentElement;
  if (seen) seen.observe(frame);
  const slow = img.dataset.slow !== undefined;
  let have = "";
  for (;;) {
    const begin = performance.now();
    let pause = slow ? 3000 : pace();
    const cam = state.cameras.find(c => c.id === Number(img.dataset.live));
    if (document.hidden || !cam || cam.status !== "online" || offScreen.has(frame)) { pause = 500; if (!cam || cam.status !== "online") img.hidden = true; }
    else {
      try {
        const reply = await fetch(`/live/${cam.id}.jpg?have=${have}`);
        if (reply.status === 204) pause = slow ? 3000 : far ? 1000 : performance.now() - begin + 40;      // nothing new yet: ask again soon
        if (reply.status === 200) {
          have = reply.headers.get("X-Picture") || "";
          const url = URL.createObjectURL(await reply.blob()), old = img.src;
          await new Promise(done => { img.onload = img.onerror = done; img.src = url; });
          img.hidden = false;
          if (old.startsWith("blob:")) URL.revokeObjectURL(old);
        }
      } catch { pause = 1500; }
    }
    await new Promise(done => setTimeout(done, Math.max(12, pause - (performance.now() - begin))));
  }
}
if (state) $$("[data-live]").forEach(watch);

const wall = $("#wall");
if (wall) {
  const set = n => { wall.style.setProperty("--columns", n); $$("button[data-columns]", wall).forEach(b => b.setAttribute("aria-pressed", b.dataset.columns === String(n))); };
  set(memory.get("columns") || Math.min(2, Math.max(1, $$(".tile").length)));
  $$("button[data-columns]", wall).forEach(b => { b.onclick = () => { memory.set("columns", b.dataset.columns); set(b.dataset.columns); }; });
}

const liveFind = $("[data-live-find]");
if (liveFind) liveFind.addEventListener("input", () => {
  const text = liveFind.value.trim().toLowerCase();
  $$(".tile", wall).forEach(tile => { tile.hidden = !$("figcaption", tile).textContent.toLowerCase().includes(text); });
});

/* clip player with a mark where the incident starts */
function player(box) {
  const video = $("video", box), track = $(".player-track", box), offset = Number(box.dataset.offset);
  const ready = () => { if (!Number.isFinite(video.duration)) return; const b = $("b", track); b.hidden = false; b.title = "Start of the incident"; b.style.left = Math.min(99, offset / video.duration * 100) + "%"; };
  if (video.readyState) ready();
  video.addEventListener("loadedmetadata", ready);
  video.addEventListener("timeupdate", () => { $("i", track).style.width = video.currentTime / video.duration * 100 + "%"; });
  track.addEventListener("click", e => { const r = track.getBoundingClientRect(); video.currentTime = (e.clientX - r.left) / r.width * video.duration; });
  $("[data-jump]", box).onclick = () => { video.currentTime = Math.min(offset, video.duration || offset); video.play(); };
  video.addEventListener("error", () => say("The clip could not be played. Reload the page.", false));
}
$$("[data-player]").forEach(player);

/* forms */
async function send(url, data) {
  try {
    const reply = await fetch(url, { method: "POST", body: data, headers: { "X-Fetch": "1", "X-Token": token }, signal: AbortSignal.timeout(40000) });
    if (reply.status === 401) location.href = "/login";
    return await reply.json();
  } catch { return { ok: false, message: "The system did not answer. Check that the Smart Campus window is open." }; }
}
function ask(form) {
  const box = $("#ask");
  $("h2", box).textContent = form.dataset.ask;
  $("p", box).textContent = form.dataset.askText;
  $(".btn-danger", box).textContent = form.dataset.askYes;
  box.returnValue = "no";
  box.showModal();
  return new Promise(done => box.addEventListener("close", () => done(box.returnValue === "yes"), { once: true }));
}
/* form.action is not safe: when a form has a field named "action", the browser gives that field and not the address */
const address = form => form.getAttribute("action") || location.pathname;
document.addEventListener("submit", async event => {
  const form = event.target;
  if (form.dataset.ask) {
    event.preventDefault();
    if (await ask(form)) form.submit();
    return;
  }
  if (form.dataset.ajax === undefined) { form.dataset.sent = "1"; return; }
  event.preventDefault();
  const buttons = $$("button", form);
  const data = new FormData(form, event.submitter);
  buttons.forEach(b => { b.disabled = true; });
  const reply = await send(address(form), data);
  buttons.forEach(b => { b.disabled = false; });
  const result = $("[data-reply]", form) || $(".form-result", form);
  if (!reply.ok && result) { result.textContent = reply.message; result.className = "form-result is-error"; return; }
  say(reply.message, reply.ok);
  if (reply.ok && form.dataset.ajax === "reload") { setTimeout(() => location.reload(), 700); return; }
  if (reply.ok && form.dataset.reset !== undefined) { form.reset(); document.activeElement?.blur(); }
  if (reply.ok) await refreshParts(); else if (form.dataset.auto !== undefined) setTimeout(() => location.reload(), 2500);
});
document.addEventListener("change", event => {
  const form = event.target.form;
  if (!form) return;
  if (form.dataset.auto !== undefined) form.requestSubmit();
  if (form.dataset.filters !== undefined && (event.target.type !== "date" || event.target.value || address(form).includes("incidents"))) {
    $$("input, select", form).forEach(n => { if (!n.value) n.disabled = true; });      // short address: only the filters in use
    form.requestSubmit();
  }
});
document.addEventListener("click", event => {
  const button = event.target.closest("button, .scrim");
  if (!button) return;
  const d = button.dataset;
  if (d.menu !== undefined) {
    const open = $("#side").classList.toggle("is-open");
    $(".scrim").hidden = !open;
    $(".menu-btn").setAttribute("aria-expanded", open);
  } else if (d.open) {
    const box = $(d.open);
    if (d.fillAction) { $("form", box).setAttribute("action", d.fillAction); $("h2", box).textContent = d.fillTitle; }
    $("form", box)?.reset();
    $$("[data-kinds]", box).forEach(kinds);
    $$(".form-result", box).forEach(n => { n.textContent = ""; });
    box.showModal();
  } else if (d.close !== undefined) button.closest("dialog").close();
  else if (d.print !== undefined) window.print();
  else if (d.fullscreen) { if (document.fullscreenElement) document.exitFullscreen(); else $(d.fullscreen).requestFullscreen?.().catch(() => say("Full screen is not allowed in this window.", false)); }
});
document.addEventListener("keydown", e => { if (e.key === "Escape" && $("#side.is-open")) $(".scrim").click(); });

/* incident list: tick many rows, then one action for all */
const many = $("#many"), ticked = new Set();
function paintMany() {
  const boxes = $$("[data-pick]"), table = $("[data-total]"), total = Number(table?.dataset.total || 0), all = many.elements.all.value === "1";
  boxes.forEach(b => { b.checked = all || ticked.has(b.dataset.pick); });
  const page = $("[data-pick-page]");
  if (page) { page.checked = boxes.length > 0 && boxes.every(b => b.checked); page.indeterminate = !page.checked && boxes.some(b => b.checked); }
  const count = all ? total : ticked.size;
  many.hidden = !count;
  $("[data-many-text]").textContent = `${count} selected`;
  const more = $("[data-many-all]");
  more.hidden = all || total <= ticked.size;
  more.textContent = `Select all ${total}`;
}
if (many) {
  document.addEventListener("change", event => {
    const d = event.target.dataset;
    if (d.pick === undefined && d.pickPage === undefined) return;
    if (many.elements.all.value === "1") { many.elements.all.value = ""; ticked.clear(); $$("[data-pick]").forEach(b => { if (b.checked) ticked.add(b.dataset.pick); }); }
    if (d.pickPage !== undefined) $$("[data-pick]").forEach(b => event.target.checked ? ticked.add(b.dataset.pick) : ticked.delete(b.dataset.pick));
    else if (event.target.checked) ticked.add(d.pick); else ticked.delete(d.pick);
    paintMany();
  });
  $("[data-many-all]").onclick = () => { many.elements.all.value = "1"; paintMany(); };
  $("[data-many-none]").onclick = () => { many.elements.all.value = ""; ticked.clear(); paintMany(); };
  many.addEventListener("submit", async event => {
    event.preventDefault();
    event.stopPropagation();
    const action = event.submitter.value, count = many.elements.all.value === "1" ? Number($("[data-total]").dataset.total) : ticked.size, what = `${count} incident${count === 1 ? "" : "s"}`;
    const texts = { files: [`Delete clips and photos of ${what}?`, "Snapshots and clips are removed for good. The records stay. Confirmed incidents are kept.", "Delete files"], delete: [`Delete ${what}?`, "Records, snapshots, clips and notes are removed for good. Confirmed incidents are kept.", "Delete incidents"] }[action];
    if (texts) { [many.dataset.ask, many.dataset.askText, many.dataset.askYes] = texts; const yes = await ask(many); for (const k of ["ask", "askText", "askYes"]) delete many.dataset[k]; if (!yes) return; }
    const data = new FormData(many);
    data.set("action", action);
    if (many.elements.all.value !== "1") ticked.forEach(id => data.append("id", id));
    const reply = await send(address(many), data);
    say(reply.message, reply.ok);
    if (!reply.ok) return;
    many.elements.all.value = "";
    ticked.clear();
    await refreshParts();
    paintMany();
  });
}

/* forms whose fields depend on a choice: only the needed fields are visible and sent */
function kinds(form) {
  const now = new FormData(form).get(form.dataset.kinds);
  $$("[data-for]", form).forEach(n => { const on = n.dataset.for.split(" ").includes(now); n.hidden = !on; n.disabled = !on; $$("select, input", n).forEach(f => { if (n.tagName !== "FIELDSET") f.disabled = !on; }); });
}
if (location.hash === "#edit") { const box = $("details#edit"); if (box) box.open = true; }
$$("[data-kinds]").forEach(form => { kinds(form); form.addEventListener("change", e => { if (e.target.name === form.dataset.kinds) kinds(form); }); });

/* camera form */
const cameraForm = $("#camera-form");
if (cameraForm) {
  const screen = $("#test-screen"), result = $("#test-result"), button = $("[data-test]");
  let kind = cameraForm.elements.type.value;
  const show = () => {
    const now = cameraForm.elements.type.value;
    $$("[data-for]", cameraForm).forEach(n => { const on = n.dataset.for.split(" ").includes(now); n.hidden = !on; if (n.tagName === "FIELDSET") n.disabled = !on; });
    const port = cameraForm.elements.port;
    if (now !== kind && ["554", "8080", "80", ""].includes(port.value)) port.value = { phone: "8080", auto: "80" }[now] || "554";
    kind = now;
  };
  show();
  $$("[name=type]", cameraForm).forEach(n => { n.addEventListener("change", show); });
  button.onclick = async () => {
    button.disabled = true;
    result.textContent = "";
    const begin = Date.now(), text = make("p", {}, "Connecting to the camera, 0 s");
    screen.replaceChildren(text);
    const timer = setInterval(() => { text.textContent = `Connecting to the camera, ${Math.round((Date.now() - begin) / 1000)} s. This can take up to 20 seconds.`; }, 1000);
    const reply = await send(button.dataset.test, new FormData(cameraForm));
    clearInterval(timer);
    button.disabled = false;
    screen.replaceChildren(reply.image ? make("img", { src: reply.image, alt: "Picture from the camera" }) : make("p", {}, "No picture"));
    result.textContent = reply.message;
    result.className = "test-result " + (reply.ok ? "is-ok" : "is-error");
  };
}

/* find cameras in the network */
const finder = $("[data-finder]");
if (finder) {
  const start = $(".finder-start button", finder), note = $(".finder-state", finder), form = $("form", finder), list = $(".finder-list", finder);
  const kinds = { onvif: "CCTV camera or recorder", video: "Video device, brand not known", phone: "Phone" };
  const tell = (text, bad = false) => { note.hidden = !text; note.textContent = text; note.classList.toggle("is-error", bad); };
  const row = f => {
    const box = make("input", { type: "checkbox", name: f.kind === "phone" ? "phone" : "host", value: f.host });
    const line = make(f.kind === "video" ? "div" : "label", { class: "finder-row", "data-host": f.host });
    if (f.kind !== "video") { box.checked = !f.added.length; line.append(box); }
    line.append(make("span", {}, make("strong", { class: "num" }, f.host), make("small", {}, f.name || kinds[f.kind])));
    if (f.added.length) line.append(make("span", { class: "tag" }, `Added as ${f.added.slice(0, 3).join(", ")}${f.added.length > 3 ? ` and ${f.added.length - 3} more` : ""}`));
    else if (f.kind === "video") line.append(make("a", { class: "btn btn-small", href: f.form }, "Choose the brand"));
    return line;
  };
  start.onclick = async () => {
    start.disabled = true;
    form.hidden = true;
    const begin = Date.now(), timer = setInterval(() => tell(`Searching, ${Math.round((Date.now() - begin) / 1000)} s. This takes about 10 seconds.`), 500);
    tell("Searching.");
    const reply = await send(finder.dataset.finder, new FormData());
    clearInterval(timer);
    start.disabled = false;
    $("span", start).textContent = "Search again";
    if (!reply.ok) { tell(reply.message, true); return; }
    if (!reply.found.length) { tell(`No camera answered in the network ${reply.networks.join(", ")}. Check that the cameras have power and that this computer uses the same network as the cameras. Cameras can also be added by hand.`); return; }
    tell(`${reply.found.length} device${reply.found.length === 1 ? "" : "s"} found.`);
    list.replaceChildren(...reply.found.map(row));
    $(".finder-login", form).hidden = !reply.found.some(f => f.kind === "onvif");
    form.hidden = !reply.found.some(f => f.kind !== "video") && !reply.found.length;
    $(".actions", form).hidden = !reply.found.some(f => f.kind !== "video");
  };
  form.addEventListener("submit", async event => {
    event.preventDefault();
    event.stopPropagation();
    const button = $(".actions button", form);
    button.disabled = true;
    tell("Signing in at the cameras. This can take 20 seconds.");
    const reply = await send(form.dataset.add, new FormData(form));
    button.disabled = false;
    $$(".finder-row em", form).forEach(n => n.remove());
    tell(reply.message, !reply.ok);
    (reply.problems || []).forEach(p => $(`[data-host="${p.host}"]`, list)?.append(make("em", {}, p.text)));
    if (reply.ok && !(reply.problems || []).length) { say(reply.message); location.href = reply.list; }
    else if (reply.added) note.append(" ", make("a", { href: reply.list }, "Open the camera list"));
  });
}

/* add a user: security needs an ID card, an administrator an email address */
const roles = $("[data-roles]");
roles?.addEventListener("change", () => $$("[data-role]", roles).forEach(n => {
  n.hidden = n.dataset.role !== roles.elements.role.value;
  $$("input", n).forEach(f => { f.disabled = n.hidden; });
}));

/* new registrations: select some, confirm or refuse them together */
const countJoins = () => {
  const boxes = $$("[data-join]"), ticked = boxes.filter(b => b.checked), many = $("[data-join-many]");
  if (!many) return;
  many.disabled = $("[data-refuse='']").disabled = !ticked.length;
  $("span", many).textContent = ticked.length ? `Confirm ${ticked.length} selected` : "Confirm selected";
  $("[data-join-all]").checked = ticked.length === boxes.length;
};
document.addEventListener("change", event => {
  if (event.target.matches("[data-join-all]")) $$("[data-join]").forEach(b => { b.checked = event.target.checked; });
  if (event.target.matches("[data-join], [data-join-all]")) countJoins();
});
document.addEventListener("click", event => {
  const button = event.target.closest("[data-refuse]");
  if (!button) return;
  const ids = button.dataset.refuse ? [button.dataset.refuse] : $$("[data-join]:checked").map(b => b.value), box = $("#refuse");
  $("[data-refuse-ids]", box).replaceChildren(...ids.map(id => make("input", { type: "hidden", name: "id", value: id })));
  $("h2", box).textContent = ids.length === 1 ? "Refuse the registration" : `Refuse ${ids.length} registrations`;
  box.showModal();
});

/* copy a link: the button says for two seconds that it worked */
document.addEventListener("click", async event => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const field = $("input", button.closest("article, dialog")), words = $("span", button);
  try { await navigator.clipboard.writeText(button.dataset.copy); } catch { field.select(); document.execCommand("copy"); }
  words.dataset.old ||= words.textContent;
  words.textContent = "Copied";
  clearTimeout(button.timer);
  button.timer = setTimeout(() => { words.textContent = words.dataset.old; }, 2000);
});
document.addEventListener("focusin", event => { if (event.target.closest(".share-link")) event.target.select(); });

/* a photo of a phone has 5 to 10 MB: make it smaller before it is sent */
async function smaller(file, most) {
  const picture = await createImageBitmap(file, { imageOrientation: "from-image" }), scale = Math.min(1, most / Math.max(picture.width, picture.height)), canvas = document.createElement("canvas");
  canvas.width = Math.round(picture.width * scale);
  canvas.height = Math.round(picture.height * scale);
  canvas.getContext("2d").drawImage(picture, 0, 0, canvas.width, canvas.height);
  picture.close();
  return new Promise(ready => canvas.toBlob(ready, "image/jpeg", .9));
}

/* people: read a folder of ID card photos, two at a time, each made smaller first */
const photos = $("[data-photos]");
if (photos) photos.addEventListener("submit", async event => {
  event.preventDefault();
  event.stopPropagation();
  const files = [...$("input[type=file]", photos).files], agreed = photos.elements.agreed.checked, bar = $(".cover-bar", photos), note = $(".form-result", photos), list = $(".photo-problems", photos), button = $(".btn-main", photos);
  let done = 0, saved = 0, next = 0;
  button.disabled = true;
  bar.hidden = false;
  list.hidden = true;
  list.replaceChildren();
  const worker = async () => {
    while (next < files.length) {
      const file = files[next++], data = new FormData();
      let reply;
      try {
        data.set("photo", await smaller(file, 1000), file.name.replace(/\.[^.]+$/, "") + ".jpg");
        if (agreed) data.set("agreed", "1");
        reply = await send(photos.dataset.photos, data);
      } catch { reply = { ok: false, message: "This is not a photo the system can read." }; }
      done++;
      if (reply.ok) saved++; else { list.hidden = false; if (list.children.length < 200) list.append(make("li", {}, make("strong", {}, file.name), " ", reply.message)); }
      $("i", bar).style.width = `${done / files.length * 100}%`;
      note.className = "form-result";
      note.textContent = `${done} of ${files.length} photos read`;
    }
  };
  await Promise.all([worker(), worker()]);
  button.disabled = false;
  note.className = "form-result " + (saved === files.length ? "is-ok" : "is-error");
  note.textContent = `${saved} of ${files.length} ${agreed ? "faces" : "photos"} saved.` + (saved < files.length ? " These need another photo:" : "");
  if (saved) photos.closest("dialog").addEventListener("close", () => location.reload(), { once: true });
});

/* photo of a person: from a file, or from one of the cameras. The photo is checked while the person is still there */
$$("[data-photo-pick]").forEach(pick => {
  const input = $("input[type=file]", pick), img = $("img", pick), empty = $(".photo-frame p", pick), which = $("[data-photo-which]", pick), note = $(".form-result", pick), box = pick.closest("dialog");
  const start = $("[data-photo-live]", pick), take = $("[data-photo-take]", pick), stop = $("[data-photo-stop]", pick), upload = $(".photo-file", pick);
  let live = 0, shown = null, turn = 0;
  const tell = (text, kind = "") => { note.textContent = text; note.className = "form-result " + kind; };
  const picture = blob => { if (img.src) URL.revokeObjectURL(img.src); img.hidden = !blob; empty.hidden = Boolean(blob); if (blob) img.src = URL.createObjectURL(blob); else img.removeAttribute("src"); };
  const mode = on => { live = on ? ++turn : 0; for (const n of [which, take, stop]) n.hidden = !on; start.hidden = upload.hidden = on; take.disabled = true; shown = null; };
  const put = file => { const list = new DataTransfer(); if (file) list.items.add(file); input.files = list.files; };
  const clear = () => { mode(false); put(null); picture(null); tell(""); start.lastChild.textContent = "Use a camera"; };
  const use = async file => {
    put(file);
    picture(file);
    tell("Checking the photo");
    const mine = ++turn, data = new FormData();
    data.set("photo", file);
    let reply;
    try { reply = await send(pick.dataset.photoPick, data); } catch { reply = { ok: false, message: "The photo could not be checked. Is the system still running?" }; }
    if (mine === turn) tell(reply.message, reply.ok ? "is-ok" : "is-error");
  };
  const show = async () => {
    const mine = live;
    while (live && live === mine && box.open) {
      try {
        const reply = await fetch(`/live/${$("select", which).value}/photo.jpg?t=${Date.now()}`, { headers: { "X-Fetch": "1" } });
        if (live !== mine) return;
        shown = reply.status === 200 ? await reply.blob() : null;
        if (live !== mine) return;
        if (shown) { picture(shown); if (!note.classList.contains("is-error")) tell(""); } else if (!img.src) tell("Waiting for the camera picture. If nothing comes, check the camera on the Live page.");
        take.disabled = !shown;
      } catch { tell("No connection to the system."); }
      await new Promise(next => setTimeout(next, shown ? 150 : 500));
    }
  };
  start.addEventListener("click", () => { put(null); picture(null); tell(""); mode(true); take.focus(); show(); });
  stop.addEventListener("click", clear);
  which.addEventListener("change", () => { picture(null); shown = null; take.disabled = true; });
  take.addEventListener("click", () => { const file = new File([shown], "camera.jpg", { type: "image/jpeg" }); mode(false); start.lastChild.textContent = "Take again"; start.focus(); use(file); });
  input.addEventListener("change", async () => {
    if (!input.files.length) return;
    try { await use(new File([await smaller(input.files[0], 1600)], "photo.jpg", { type: "image/jpeg" })); }
    catch { clear(); tell("This is not a photo the system can read. Use a JPG or PNG picture.", "is-error"); }
  });
  box.addEventListener("close", clear);
  pick.closest("form").addEventListener("submit", event => {
    if (input.files.length || (!live && input.dataset.needed === undefined)) return;
    event.preventDefault();
    event.stopPropagation();
    tell(live ? "Press Take photo now first, or stop the camera." : "Take a photo or upload one first.", "is-error");
  });
});

/* a person reports something */
$$("[data-where]").forEach(select => {
  const other = $("[data-other-place]", select.form);
  const show = () => { const pick = select.selectedOptions[0]; other.hidden = Boolean(select.value) || pick.dataset.none !== undefined; $("input", other).required = !other.hidden; };
  select.addEventListener("change", () => { show(); if (!other.hidden) $("input", other).focus(); });
  select.form.addEventListener("reset", () => setTimeout(show));
  show();
});
$$("[data-download]").forEach(form => form.addEventListener("submit", () => { form.closest("dialog").close(); say("The file is being made. The download starts by itself."); }));
$$("[data-report], [data-emergency]").forEach(form => form.addEventListener("submit", async event => {
  event.preventDefault();
  event.stopPropagation();
  const button = $(".btn-main, .btn-danger", form), note = $(".form-result", form), data = new FormData(form), photo = data.get("photo");
  button.disabled = true;
  note.textContent = "";
  try { if (photo && photo.size) data.set("photo", await smaller(photo, 1600), "photo.jpg"); }
  catch { button.disabled = false; note.className = "form-result is-error"; note.textContent = "The photo could not be read. Use a JPG or PNG picture."; return; }
  const reply = await send(address(form), data);
  if (reply.ok) { location.href = reply.url; return; }
  button.disabled = false;
  note.className = "form-result is-error";
  note.textContent = reply.message;
}));

/* Telegram buttons */
$$("[data-telegram]").forEach(button => {
  button.onclick = async () => {
    const form = button.form, result = $(".form-result", form), list = $("#chat-list");
    button.disabled = true;
    result.className = "form-result";
    result.textContent = "Asking Telegram...";
    const reply = await send(button.dataset.telegram, new FormData(form));
    button.disabled = false;
    result.textContent = reply.message;
    result.className = "form-result " + (reply.ok ? "is-ok" : "is-error");
    list.replaceChildren(...(reply.chats || []).map(chat => {
      const pick = make("button", { type: "button", class: "btn btn-small" }, `${chat.name || "Chat"} (${chat.id})`);
      pick.onclick = () => { form.elements.telegram_chat.value = chat.id; };
      return pick;
    }));
  };
});

/* rules and area drawing */
const rulesForm = $("#rules-form");
if (rulesForm) {
  const zoneField = row => $("input[name$='-zone']", row);
  const zoneOf = row => JSON.parse(zoneField(row)?.value || "[]");
  const dirty = () => { rulesForm.classList.add("is-dirty"); $("[data-dirty-text]").textContent = "You have unsaved changes"; };
  const paintRule = row => {
    row.classList.toggle("rule-off", !$(".switch input", row).checked);
    const wait = $("input[type=radio]:checked", row);
    const alert = $("[data-alert]", row), quiet = alert && !alert.checked;
    $("[data-wait-text]", row).textContent = `Alert after ${wait.dataset.wait} seconds`;
    if (alert) wait.closest(".field").hidden = quiet;
    const text = $("[data-zone-text]", row);
    if (text) text.textContent = zoneOf(row).length ? "Own area drawn" : row.dataset.zone === "required" ? "Needed for this rule" : "Whole picture";
  };
  const rows = $$("[data-rule]");
  rows.forEach(row => {
    paintRule(row);
    row.addEventListener("input", dirty);
    row.addEventListener("change", e => {
      if (e.target.closest(".switch") && e.target.checked && row.dataset.zone === "required" && !zoneOf(row).length) draw(row);
      paintRule(row);
    });
    const button = $("[data-draw]", row);
    if (button) button.onclick = () => draw(row);
  });
  const count = () => { const on = $$(".switch input:checked", rulesForm).length; $("[data-count]").textContent = `${on} of ${rows.length} rules are on.`; };
  rulesForm.addEventListener("change", count);
  count();
  /* ready set for a place: fills the form, nothing is stored before "Save rules" */
  const sets = JSON.parse($("#places").textContent);
  $$("[data-place]").forEach(chip => {
    chip.onclick = () => {
      const set = sets[chip.dataset.place], wanted = [];
      rows.forEach(row => {
        const own = set.on[row.dataset.rule], field = end => $(`input[name$='-${end}']`, row);
        const on = own !== undefined, needsArea = row.dataset.zone === "required" && !zoneOf(row).length;
        if (on && needsArea) wanted.push($("h2", row).textContent);
        $(".switch input", row).checked = on && !needsArea;
        if (on) for (const end of ["limit", "from", "to"]) if (own[end] !== undefined && field(end)) field(end).value = own[end];
        row.classList.toggle("rule-wanted", on && needsArea);
        paintRule(row);
      });
      $$("[data-place]").forEach(c => c.setAttribute("aria-pressed", c === chip));
      dirty();
      count();
      if (wanted.length) $("[data-count]").textContent += ` Draw an area to use: ${wanted.join(", ")}.`;
    };
  });
  window.addEventListener("beforeunload", e => { if (rulesForm.classList.contains("is-dirty") && !rulesForm.dataset.sent) e.preventDefault(); });

  const box = $("#draw"), stage = $("#stage"), svg = $("svg", stage), img = $("img", stage);
  let points = [], current = null, dragged = -1, done = false;
  const shape = (tag, attributes) => { const n = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(attributes)) n.setAttribute(k, v); return n; };
  const paintArea = () => {
    const w = svg.clientWidth, h = svg.clientHeight, list = points.map(([x, y]) => `${x * w},${y * h}`).join(" ");
    svg.replaceChildren(shape(points.length > 2 ? "polygon" : "polyline", { points: list }), ...points.map(([x, y], i) => { const c = shape("circle", { cx: x * w, cy: y * h, r: 8 }); c.dataset.i = i; return c; }));
    $("[data-points]", box).textContent = points.length === 1 ? "1 point" : `${points.length} points`;
    $("[data-do=finish]", box).disabled = points.length > 0 && points.length < 3;
  };
  const place = e => { const r = svg.getBoundingClientRect(), fix = v => Math.round(Math.min(1, Math.max(0, v)) * 1000) / 1000; return [fix((e.clientX - r.left) / r.width), fix((e.clientY - r.top) / r.height)]; };
  async function draw(row) {
    current = row;
    points = zoneOf(row);
    done = false;
    $("#draw-title").textContent = `Draw area: ${row.dataset.title}`;
    box.showModal();
    paintArea();
    let reply = null;
    while (box.open && reply?.status !== 200) {                    // the camera may still be starting: keep asking
      reply = await fetch(`/live/${img.dataset.camera}.jpg`).catch(() => null);
      if (reply?.status !== 200) await new Promise(next => setTimeout(next, 1000));
    }
    if (reply?.status === 200) {
      img.onload = () => { stage.style.aspectRatio = `${img.naturalWidth} / ${img.naturalHeight}`; img.hidden = false; $("p", stage).hidden = true; paintArea(); };
      img.src = URL.createObjectURL(await reply.blob());
    }
  }
  svg.addEventListener("pointerdown", e => {
    if (e.target.dataset.i !== undefined) dragged = Number(e.target.dataset.i);
    else if (points.length < 40) { points.push(place(e)); dragged = points.length - 1; }
    svg.setPointerCapture(e.pointerId);
    paintArea();
  });
  svg.addEventListener("pointermove", e => { if (dragged >= 0) { points[dragged] = place(e); paintArea(); } });
  ["pointerup", "pointercancel"].forEach(n => svg.addEventListener(n, () => { dragged = -1; }));
  window.addEventListener("resize", () => { if (box.open) paintArea(); });
  $$("[data-do]", box).forEach(b => {
    b.onclick = () => {
      if (b.dataset.do === "undo") points.pop();
      if (b.dataset.do === "clear") points = [];
      if (b.dataset.do === "finish") { zoneField(current).value = JSON.stringify(points); dirty(); done = true; box.close(); }
      if (b.dataset.do === "cancel") box.close();
      paintArea();
    };
  });
  box.addEventListener("close", () => {
    if (current.dataset.zone === "required" && !zoneOf(current).length) $(".switch input", current).checked = false;
    else if (done && points.length) $(".switch input", current).checked = true;
    if (zoneOf(current).length) current.classList.remove("rule-wanted");
    paintRule(current);
    count();
  });
}

/* main gate: who stands in front of the camera now. A name stays for some seconds after the person walked on */
const scan = $("[data-faces]");
if (scan) {
  const box = $(".scan-now", scan), here = new Map(), KEEP = 8000;
  const tick = '<path d="M5 12.5l4.5 4.5L19 7.5"/>', cross = '<path d="M6 6l12 12M18 6L6 18"/>', wait = '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>';
  const mark = path => { const n = make("i"); n.innerHTML = `<svg class="icon" viewBox="0 0 24 24">${path}</svg>`; return n; };
  const words = p => p.state === "blocked" ? ["Do not let in", "This ID is blocked. Ask the office.", cross] :
    p.state === "locked" ? ["Locked: check the person", `${p.why} Type the ID below, compare the photo, then let the person in.`, cross] :
    p.state === "going" ? ["May leave", p.why, tick] :
    p.state === "card" ? ["Check the ID card", "The entry was cancelled today, or the visitor pass is over.", wait] :
    p.state === "out" ? [`Exit ${p.at}`, "", tick] :
    p.today && p.by_face ? [`Entered at ${p.at}`, "Recognised by face. No ID needed.", tick] :
    [p.today ? "Already entered" : "Inside", [p.face ? "Recognised by face." : p.saved ? "" : "No face is saved for this person, so the ID is needed every time.",
      p.at && p.today ? `Entry at ${p.at}: ${p.how.toLowerCase().replace("id", "ID")}.` : "One entry a day is enough."].filter(Boolean).join(" "), tick];
  let key = "", newest = null;
  const paint = r => {
    const many = (n, one, more) => n === 1 ? one : more.replace("#", n), notes = [];
    if (r.unknown) notes.push(["is-unknown", many(r.unknown, "This face is not known", "# faces are not known"), "Scan the ID card or type the number below."]);
    if (r.dark) notes.push(["", "Too dark to read a face", "Switch on a light in front of the people."]);
    if (r.look) notes.push(["", many(r.look, "Look straight into the camera", "# people: look into the camera"), "One step closer helps, too."]);
    const people = [...here.values()].reverse().slice(0, 5), now = JSON.stringify([people.map(p => [p.code, p.state, p.at, p.photo, p.face, p.saved, p.how]), notes]);
    if (now === key) return;
    key = now;
    box.replaceChildren(...people.map((p, i) => {
      const [title, text, path] = words(p), face = make("span", { class: "gate-photo" });
      if (p.photo) face.append(make("img", { src: p.photo, alt: "" })); else face.innerHTML = '<svg class="icon" viewBox="0 0 24 24"><circle cx="12" cy="8" r="3.5"/><path d="M5 20c.8-3.6 3.4-5.5 7-5.5s6.200 1.900 7 5.500"/></svg>';
      const result = make("b", { class: "num" }, mark(path), title);
      return make("article", { class: `scan-person is-${p.state}${i ? "" : " is-first"}` }, face, make("div", {}, make("strong", {}, p.name), make("span", { class: "num" }, `${p.code}, ${p.info}`), ...(text ? [make("span", {}, text)] : [])), result);
    }), ...notes.map(([look, title, text]) => make("article", { class: `scan-note ${look}` }, mark(wait), make("div", {}, make("strong", {}, title), make("span", {}, text)))));
    if (!box.children.length) box.append(make("p", { class: "scan-empty" }, box.dataset.none));
  };
  const watch = async () => {
    if (!document.hidden) {
      try {
        const reply = await fetch(scan.dataset.faces, { headers: { "X-Fetch": "1" }, signal: AbortSignal.timeout(6000) });
        if (reply.status === 401) { location.href = "/login"; return; }
        const r = await reply.json(), now = Date.now();
        for (const p of r.people) {
          const old = here.get(p.code);
          if (p.fresh && p.state !== "blocked" && p.state !== "locked" && (!old || old.at !== p.at)) beep(false);
          if (old) Object.assign(old, p, { seen: now }); else here.set(p.code, { ...p, seen: now });
        }
        for (const [code, p] of here) if (now - p.seen > KEEP) here.delete(code);
        paint(r);
        if (newest !== null && r.last !== newest) refreshParts();
        newest = r.last;
      } catch { /* the bar at the top already says that the system does not answer */ }
    }
    setTimeout(watch, 600);
  };
  watch();
}

/* phones as cameras: many at once */
const phonesForm = $("[data-phones]");
if (phonesForm) {
  const list = $(".phone-rows", phonesForm), first = $(".phone-row", list), blank = first.cloneNode(true), result = $("[data-reply]", phonesForm), button = $(".btn-main", phonesForm);
  const number = () => $$(".phone-row", list).forEach((row, i) => { $("legend", row).textContent = `Phone ${i + 1}`; });
  $("[data-more]", phonesForm).addEventListener("click", () => {
    if (list.children.length >= 12) return say("Connect these 12 first, then the others.", false);
    list.append(blank.cloneNode(true));
    number();
    $("input", list.lastElementChild).focus();
  });
  phonesForm.addEventListener("submit", async event => {
    event.preventDefault();
    event.stopPropagation();
    const rows = $$(".phone-row:not(.is-done)", list), data = new FormData(phonesForm);
    if (!rows.length) { result.className = "form-result is-ok"; result.textContent = "All phones are connected. Press Another phone to add one more."; return; }
    rows.forEach(row => { $("p", row).className = "form-result"; $("p", row).textContent = "Connecting"; });
    result.textContent = "";
    button.disabled = true;
    const reply = await send(address(phonesForm), data);
    button.disabled = false;
    result.className = "form-result " + (reply.ok ? "is-ok" : "is-error");
    result.textContent = reply.message;
    rows.forEach((row, i) => {
      const r = (reply.results || [])[i], text = $("p", row);
      text.className = "form-result " + (r?.ok ? "is-ok" : "is-error");
      text.textContent = r ? r.text : "";
      if (!r?.ok) return;
      row.classList.add("is-done");
      row.disabled = true;
      if (r.image) $(".phone-picture", row).replaceChildren(make("img", { src: r.image, alt: "Picture of this phone" }));
    });
  }, true);
}

/* main gate: type an ID, use a card scanner, or read the QR code with a camera */
const desk = $("[data-gate]");
if (desk) {
  const form = $("form", desk), box = $(".gate-result", desk), view = $(".gate-view", desk), button = $("[data-gate-start]", desk), chosen = $("[data-gate-camera]", desk);
  const icons = { yes: '<path d="M5 12.5l4.5 4.5L19 7.5"/>', no: '<path d="M6 6l12 12M18 6L6 18"/>' };
  const agree = $(".gate-ask", desk);
  let scanning = false, shown = "";
  const show = (r, typed) => {
    const card = make("div", { class: "gate-card" + (r.choices || r.ask ? " is-ask" : !r.ok ? " is-no" : r.title === "Exit" ? " is-out" : "") }), head = make("h2");
    head.innerHTML = `<svg class="icon" viewBox="0 0 24 24">${r.choices || r.ask ? '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V13M12 16v.5"/>' : r.ok ? icons.yes : icons.no}</svg>`;
    head.append(r.title);
    card.append(head);
    if (r.photo) card.append(make("img", { src: r.photo, alt: `Photo of ${r.name}` }));
    if (r.name) card.append(make("strong", {}, r.name), make("span", { class: "num" }, `${r.code}, ${r.info}`));
    if (r.warning) card.append(make("p", { class: "gate-warn" }, r.warning));
    card.append(make("p", {}, r.message));
    if (r.choices) card.append(make("ul", { class: "gate-choices" }, ...r.choices.map(p => {              // the same roll number in different classes
      const pick = make("button", { class: "btn", type: "button" }, make("strong", {}, p.name), make("span", { class: "num" }, `${p.info}, ${p.code}`));
      pick.onclick = () => { form.elements.code.value = p.code; form.requestSubmit(); };
      return make("li", {}, pick);
    })));
    if (r.locked) {                                                            // somebody used this ID with a wrong face: a person decides
      const step = make("div", { class: "gate-same" }), pass = make("button", { class: "btn btn-main", type: "button" }, "Checked, let in");
      pass.onclick = async () => { pass.disabled = true; const answer = await send(`/gate/unlock/${r.code}`, new FormData()); step.replaceChildren(make("p", { class: "form-result " + (answer.ok ? "is-ok" : "is-error") }, answer.message)); shown = ""; refreshParts(); };
      step.append(make("div", { class: "actions" }, pass));
      if (r.new) {                                                             // registered with the own phone, but it is somebody else
        const wrong = make("button", { class: "btn", type: "button" }, "Wrong person, delete it");
        wrong.onclick = async () => { const data = new FormData(); data.set("same", "0"); const answer = await send(desk.dataset.waitingUrl.replace("CODE", r.code), data); step.replaceChildren(make("p", { class: "form-result " + (answer.ok ? "is-ok" : "is-error") }, answer.message)); refreshParts(); };
        $(".actions", step).append(wrong);
      }
      card.append(step);
    }
    if (r.leave) {                                                             // no permission to leave: security decides
      const step = make("div", { class: "gate-same" }), go = make("button", { class: "btn btn-main", type: "button" }, "Allow, let out");
      go.onclick = async () => { go.disabled = true; const answer = await send(`/gate/out/${r.code}`, new FormData()); step.replaceChildren(make("p", { class: "form-result " + (answer.ok ? "is-ok" : "is-error") }, answer.message)); shown = ""; refreshParts(); };
      step.append(make("div", { class: "actions" }, go));
      card.append(step);
    }
    if (r.ok && r.title === "Entry" && r.face === "waiting") {
      const step = make("div", { class: "gate-same" }, make("p", {}, `${r.name} sent a photo from the own phone. Is this the person on the ID card?`));
      const reply = async same => { const data = new FormData(); data.set("same", same); const answer = await send(desk.dataset.waitingUrl.replace("CODE", r.code), data); step.replaceChildren(make("p", { class: "form-result " + (answer.ok ? "is-ok" : "is-error") }, answer.message)); };
      const yes = make("button", { class: "btn btn-main", type: "button" }, "Yes, same person"), no = make("button", { class: "btn", type: "button" }, "No, delete the photo");
      yes.onclick = () => reply("1");
      no.onclick = () => reply("0");
      step.append(make("div", { class: "actions" }, yes, no));
      card.append(step);
    }
    if (typed && r.ok && r.title === "Entry" && r.face === "none") {           // no card in front of the camera and no face: the cameras cannot know who this is
      card.append(make("div", { class: "gate-same" }, make("p", {}, "No camera knows this face yet, so the live picture shows only \u201cPerson\u201d. Take one photo and the name appears."),
        make("div", { class: "actions" }, make("button", { class: "btn btn-main", type: "button", "data-open": "#face", "data-fill-action": desk.dataset.photoUrl.replace("CODE", r.code), "data-fill-title": `Add the face of ${r.name}` }, "Take photo of the face"))));
    }
    box.replaceChildren(card);
  };
  const post = async (url, code) => {
    const data = new FormData();
    if (code !== undefined) data.set("code", code);
    data.set("way", $("[name=way]:checked", desk).value);
    const reply = await fetch(url, { method: "POST", headers: { "X-Fetch": "1", "X-Token": token }, body: data });
    if (reply.status === 401) location.href = "/login";
    return reply.json();
  };
  form.addEventListener("submit", async event => {
    event.preventDefault();
    event.stopPropagation();
    const input = form.elements.code;
    try { const r = await post(desk.dataset.check, input.value); show(r, true); beep(!r.ok && !r.choices); await refreshParts(); }
    catch { say("The check did not work. Is the system still running?", false); }
    input.value = "";
    input.focus();
  });
  if (matchMedia("(hover: hover)").matches) form.elements.code.focus({ preventScroll: true });        // a card scanner types like a keyboard
  const look = async () => {
    if (!scanning) return;
    try {
      const picture = $("img", view), id = chosen.value;
      picture.src = `/live/${id}.jpg?t=${Date.now()}`;
      const r = await post(`/gate/look/${id}`);
      $("p", view).textContent = r.picture ? "Hold the QR code about 20 cm from the camera" : "No picture from this camera now. Check it on the Live page.";
      const step = $(".gate-step", desk);
      step.hidden = !r.step;
      if (r.step) {
        step.classList.toggle("is-done", r.step.done);
        step.classList.toggle("is-bad", r.step.face === "other");
        const text = r.step.entered === false && r.step.face === "other" ? `No entry: this is not the face of ${r.step.name}. The ID is locked until security has checked the person.` :
          r.step.entered === false && r.step.slow ? `No entry yet: the camera does not see the face of ${r.step.name}. More light, look straight into the camera and hold the card lower. Then show the card again.` :
          r.step.face === "other" ? `Stop: this face is not the saved face of ${r.step.name}. Check who holds the card. If it is somebody else, cancel the entry.` :
          r.step.wait_face ? `${r.step.name}, look straight into the camera. The light must be on.` :
          r.step.done ? `Entry complete. ${r.step.name} is known on the other cameras now${r.step.face ? ", by face" : ", by clothes"}.` :
          `Step 2: ${r.step.name}, look into the camera and sit or stand back until it sees your shoulders and shirt. The light must be on.`;
        if (step.textContent !== text) step.textContent = text;
      }
      agree.hidden = !(r.step && r.step.ask);
      agree.dataset.code = r.step ? r.step.code : "";
      const key = r.found ? `${r.code}-${r.title}-${r.message.startsWith("Already") ? "" : Date.now()}` : "";
      if (r.found && !(r.repeat && shown.startsWith(`${r.code}-`)) && !(!r.name && shown === "bad")) { show(r); beep(!r.ok); shown = r.name ? key : "bad"; await refreshParts(); }
    } catch { $("p", view).textContent = "No connection to the system."; }
    setTimeout(look, 500);
  };
  $("button", agree).addEventListener("click", async () => {
    try { const r = await post(`/gate/face/${agree.dataset.code}`); say(r.message, r.ok); agree.hidden = r.ok; }
    catch { say("The permission was not saved. Is the system still running?", false); }
  });
  $$("[name=way]", desk).forEach(radio => radio.addEventListener("change", () => { shown = ""; }));
  button?.addEventListener("click", () => {
    scanning = !scanning;
    shown = "";
    view.hidden = !scanning;
    button.setAttribute("aria-pressed", scanning);
    $("span", button).textContent = scanning ? "Stop scanning" : "Start scanning";
    look();
  });
}
