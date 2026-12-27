/* The pages for phones: scan an ID card, take a photo of a face. No library, nothing from the internet. */
"use strict";
const $ = (s, root = document) => root.querySelector(s);
const make = (tag, attributes = {}, ...children) => { const n = document.createElement(tag); for (const [k, v] of Object.entries(attributes)) n.setAttribute(k, v); n.append(...children); return n; };

/* a phone photo has 5 to 10 MB. Made smaller on the phone, it is sent in a moment. */
async function shrink(file, most) {
  const url = URL.createObjectURL(file), img = new Image();
  await new Promise((done, bad) => { img.onload = done; img.onerror = () => bad(new Error("not a picture")); img.src = url; });
  const scale = Math.min(1, most / Math.max(img.naturalWidth, img.naturalHeight)), canvas = document.createElement("canvas");
  canvas.width = Math.round(img.naturalWidth * scale);
  canvas.height = Math.round(img.naturalHeight * scale);
  canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
  URL.revokeObjectURL(url);
  return new Promise(done => canvas.toBlob(done, "image/jpeg", .88));
}
async function send(url, data, wait = 25000) {
  try {
    const stop = new AbortController(), timer = setTimeout(() => stop.abort(), wait);
    const reply = await fetch(url, { method: "POST", body: data, headers: { "X-Fetch": "1", "X-Token": document.body.dataset.token }, signal: stop.signal });
    clearTimeout(timer);
    if (reply.status === 401) { location.reload(); return { ok: false, title: "Not connected", message: "Connect this phone again." }; }
    return await reply.json();
  } catch { return { ok: false, title: "No connection", message: "The computer at the gate did not answer. " + (location.protocol === "https:" ? "Check the internet of this phone, then try again." : "Check that this phone uses the Wi-Fi of the college.") }; }
}
async function busy(label, text, work) {
  const span = $("span", label), old = span.textContent;
  label.classList.add("is-busy");
  span.textContent = text;
  try { return await work(); } finally { label.classList.remove("is-busy"); span.textContent = old; $("input", label).value = ""; }
}

/* security: scan a card */
const scanner = $("[data-scanner]");
if (scanner) {
  const box = $(".handy-result", scanner), marks = { yes: '<path d="M5 12.5l4.5 4.5L19 7.5"/>', no: '<path d="M6 6l12 12M18 6L6 18"/>' };
  const note = (text, bad) => make("p", { class: "form-result " + (bad ? "is-error" : "is-ok") }, text);
  const show = r => {
    const card = make("div", { class: "gate-card" + (r.choices || r.ask ? " is-ask" : !r.ok ? " is-no" : r.title === "Exit" ? " is-out" : "") }), head = make("h2");
    head.innerHTML = `<svg class="icon" viewBox="0 0 24 24">${r.choices || r.ask ? '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V13M12 16v.5"/>' : r.ok ? marks.yes : marks.no}</svg>`;
    head.append(r.title || "Not accepted");
    card.append(head);
    if (r.photo) card.append(make("img", { src: r.photo, alt: `Photo of ${r.name}` }));
    if (r.name) card.append(make("strong", {}, r.name), make("span", { class: "num" }, `${r.code}, ${r.info}`));
    if (r.warning) card.append(make("p", { class: "gate-warn" }, r.warning));
    card.append(make("p", {}, r.message));
    if (r.choices) card.append(make("ul", { class: "gate-choices" }, ...r.choices.map(p => {              // the same roll number in different classes
      const pick = make("button", { class: "btn", type: "button" }, make("strong", {}, p.name), make("span", { class: "num" }, `${p.info}, ${p.code}`)), typed = $("[data-typed]", scanner);
      pick.onclick = () => { typed.elements.code.value = p.code; typed.requestSubmit(); };
      return make("li", {}, pick);
    })));
    if (r.locked) {
      const step = make("div", { class: "handy-step" }), pass = make("button", { class: "btn btn-main", type: "button" }, "Checked, let in");
      pass.onclick = async () => { pass.disabled = true; const answer = await send(`/phone/unlock/${r.code}`, new FormData()); step.replaceChildren(note(answer.message, !answer.ok)); };
      step.append(pass);
      if (r.new) {                                                              // registered with the own phone, but it is somebody else
        const wrong = make("button", { class: "btn", type: "button" }, "Wrong person, delete it");
        wrong.onclick = async () => { const data = new FormData(); data.set("same", "0"); const answer = await send(scanner.dataset.waitingUrl.replace("CODE", r.code), data); step.replaceChildren(note(answer.message, !answer.ok)); };
        step.append(wrong);
      }
      card.append(step);
    }
    if (r.leave) {
      const step = make("div", { class: "handy-step" }), go = make("button", { class: "btn btn-main", type: "button" }, "Allow, let out");
      go.onclick = async () => { go.disabled = true; const answer = await send(`/phone/out/${r.code}`, new FormData()); step.replaceChildren(note(answer.message, !answer.ok)); };
      step.append(go);
      card.append(step);
    }
    if (r.ok && r.title === "Entry" && r.face === "waiting") card.append(confirmStep(r));
    if (r.ok && r.title === "Entry" && r.face === "none") card.append(photoStep(r));
    box.replaceChildren(card);
    if (navigator.vibrate) navigator.vibrate(r.ok || r.choices ? 60 : [120, 80, 120]);
  };
  const confirmStep = r => {
    const step = make("div", { class: "handy-step" }, make("p", {}, `${r.name} sent a photo from the own phone. Is this the person on the ID card?`));
    const reply = async same => {
      const data = new FormData();
      data.set("same", same);
      const answer = await send(scanner.dataset.waitingUrl.replace("CODE", r.code), data);
      step.replaceChildren(note(answer.message, !answer.ok));
    };
    const yes = make("button", { class: "btn btn-main", type: "button" }, "Yes, same person"), no = make("button", { class: "btn", type: "button" }, "No, delete the photo");
    yes.onclick = () => reply("1");
    no.onclick = () => reply("0");
    step.append(make("div", { class: "actions" }, yes, no));
    return step;
  };
  const photoStep = r => {
    const step = make("div", { class: "handy-step" }, make("p", {}, "Next time without a scan? Ask first: may the system remember this face? It is saved as numbers on the college computer only and can be deleted at any time."));
    const label = make("label", { class: "btn" }, make("span", {}, "Agreed, take photo of the face")), input = make("input", { class: "sr", type: "file", accept: "image/*", capture: "environment" });
    label.append(input);
    input.addEventListener("change", async () => {
      if (!input.files[0]) return;
      const answer = await busy(label, "Checking the photo", async () => {
        const data = new FormData();
        data.set("agreed", "1");
        try { data.set("photo", await shrink(input.files[0], 1280), "face.jpg"); } catch { return { ok: false, message: "The photo could not be read. Try again." }; }
        return send(scanner.dataset.face.replace("CODE", r.code), data);
      });
      $(".form-result", step)?.remove();
      if (answer.ok) step.replaceChildren(note(answer.message)); else step.append(note(answer.message, true));
    });
    step.append(label);
    return step;
  };
  const check = async data => { data.set("way", $("[name=way]:checked", scanner).value); show(await send(scanner.dataset.check, data)); };
  $("[data-card]", scanner).addEventListener("change", async event => {
    const file = event.target.files[0];
    if (!file) return;
    await busy(event.target.closest("label"), "Reading the card", async () => {
      const data = new FormData();
      try { data.set("photo", await shrink(file, 1600), "card.jpg"); } catch { show({ ok: false, title: "No picture", message: "The photo could not be read. Try again." }); return; }
      await check(data);
    });
  });
  /* the camera stays open and reads one card after the other. Browsers allow that only on an encrypted address (the public link) */
  const eye = $("[data-eye]", scanner), start = $("[data-eye-start]", scanner);
  if (navigator.mediaDevices?.getUserMedia && window.isSecureContext) {
    const film = $("video", eye), tell = $("[data-eye-text]", eye), canvas = document.createElement("canvas"), shots = $("[data-card]", scanner).closest("label");
    let stream = null, last = "", until = 0, reader = null;
    start.hidden = false;
    shots.classList.replace("btn-main", "btn-plain");
    $("span", shots).textContent = "Take a photo of the card instead";
    $("[data-hint]", box).textContent = "Start the scanner, then hold one card after the other in front of the camera.";
    const close = () => { stream?.getTracks().forEach(t => t.stop()); stream = null; eye.hidden = true; $("span", start).textContent = "Start the scanner"; };
    const small = most => {
      const scale = Math.min(1, most / Math.max(film.videoWidth, film.videoHeight));
      canvas.width = Math.round(film.videoWidth * scale); canvas.height = Math.round(film.videoHeight * scale);
      canvas.getContext("2d").drawImage(film, 0, 0, canvas.width, canvas.height);
      return new Promise(done => canvas.toBlob(done, "image/jpeg", .8));
    };
    const done = (r, text) => { last = text; until = Date.now() + 6000; show(r); tell.textContent = r.ok ? `${r.title}: ${r.name}. Next card` : "Next card"; };
    const look = async () => {
      if (!stream) return;
      const busy = $("button:not([disabled])", box) && Date.now() < until;                      // security is looking at the answer
      if (!document.hidden && film.readyState >= 2 && !busy) {
        try {
          if (reader) {
            const [found] = await reader.detect(film);
            if (found && (found.rawValue !== last || Date.now() > until)) {
              tell.textContent = "Checking";
              const data = new FormData();
              data.set("code", found.rawValue); data.set("scan", "1"); data.set("way", $("[name=way]:checked", scanner).value);
              done(await send(scanner.dataset.check, data), found.rawValue);
            }
          } else {                                                                                // iPhone: the college computer reads the picture
            const data = new FormData();
            data.set("photo", await small(960), "card.jpg"); data.set("way", $("[name=way]:checked", scanner).value); data.set("last", last && Date.now() < until ? last : "");
            const r = await send(scanner.dataset.check, data);
            if (!r.again && !r.same) done(r, r.text || "");
          }
        } catch { /* this picture was not readable, the next one comes */ }
      }
      setTimeout(look, reader ? 250 : 700);
    };
    start.onclick = async () => {
      if (stream) { close(); return; }
      try {
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment", width: { ideal: 1280 } }, audio: false });
        if (window.BarcodeDetector && (await BarcodeDetector.getSupportedFormats()).includes("qr_code")) reader = new BarcodeDetector({ formats: ["qr_code"] });
      } catch { show({ ok: false, title: "The camera did not start", message: "Allow the camera for this page, or take a photo of the card instead." }); return; }
      film.srcObject = stream;
      await film.play().catch(() => {});
      eye.hidden = false;
      $("span", start).textContent = "Stop the scanner";
      tell.textContent = "Hold the QR code of the ID card in the frame";
      look();
    };
    addEventListener("pagehide", close);
  }
  $("[data-typed]", scanner).addEventListener("submit", async event => {
    event.preventDefault();
    const input = event.target.elements.code, data = new FormData();
    data.set("code", input.value);
    await check(data);
    input.value = "";
    input.blur();
  });
}

/* 10 small pictures per second out of a video, from a long one fewer. The video itself is never sent: it has 10 to 50 MB */
const RATE = 10, MOST = 130, SHORTEST = 3, LONGEST = 30;
const when = (thing, name, most) => new Promise((done, bad) => {
  const stop = setTimeout(() => bad(new Error("unreadable")), most);
  thing.addEventListener(name, () => { clearTimeout(stop); done(); }, { once: true });
  thing.addEventListener("error", () => { clearTimeout(stop); bad(new Error("unreadable")); }, { once: true });
});
async function pictures(file, tell, away) {                     // away = seconds since the camera was opened
  const film = document.createElement("video"), url = URL.createObjectURL(file), found = [];
  try {
    film.muted = film.playsInline = true;
    film.preload = "auto";
    const open = when(film, "loadeddata", 15000);
    film.src = url;
    film.load();
    await open;
    if (!Number.isFinite(film.duration) || !film.videoWidth) throw new Error("unreadable");
    if (film.duration < SHORTEST) throw new Error("short");
    if (film.duration > LONGEST) throw new Error("long");
    if (film.duration > away + 1) throw new Error("old");                       // nobody records 10 seconds in 3: this is a clip from the gallery
    const canvas = document.createElement("canvas"), small = Math.min(1, 640 / Math.max(film.videoWidth, film.videoHeight));
    canvas.width = Math.round(film.videoWidth * small);
    canvas.height = Math.round(film.videoHeight * small);
    const long = film.duration - .1, count = Math.min(MOST, Math.floor(long * RATE));
    for (let i = 0; i < count; i++) {
      const there = when(film, "seeked", 5000);
      film.currentTime = .05 + i * long / count;
      await there;
      canvas.getContext("2d").drawImage(film, 0, 0, canvas.width, canvas.height);
      found.push(await new Promise(done => canvas.toBlob(done, "image/jpeg", .72)));
      if (i % 5 === 0) tell(Math.round(i / count * 100));
    }
    return found;
  } finally { film.removeAttribute("src"); film.load(); URL.revokeObjectURL(url); }
}

/* the parts of a form that belong to a student, a teacher or other staff */
document.querySelectorAll("[data-kinds]").forEach(form => {
  const set = () => {
    const now = new FormData(form).get(form.dataset.kinds);
    form.querySelectorAll("[data-for]").forEach(n => {
      const on = n.dataset.for.split(" ").includes(now);
      n.hidden = !on;
      n.querySelectorAll("select, input").forEach(f => { f.disabled = !on; });
    });
  };
  set();
  form.addEventListener("change", e => { if (e.target.name === form.dataset.kinds) set(); });
});

/* student: the registration and the own entry at the gate. One short video, the head is turned slowly to the sides on the page. A registration can also use one photo */
const enter = $("[data-enter]");
if (enter) {
  const result = $(".form-result", enter), selfie = $("[data-selfie]", enter), snap = $("[data-snap]", enter), list = $(".enter-steps", enter), inputs = [selfie, snap].filter(Boolean);
  const STEPS = {
    left: ['<circle cx="14" cy="12" r="7"/><path d="M10 11v.5M14 11v.5M10 15h3M5 9l-3 3 3 3M2 12h3"/>', "to the left"],
    right: ['<circle cx="10" cy="12" r="7"/><path d="M10 11v.5M14 11v.5M11 15h3M19 9l3 3-3 3M22 12h-3"/>', "to the right"],
  };
  const problems = {
    short: "The video is too short. Make it 10 to 15 seconds.",
    long: "The video is too long. Make it 10 to 15 seconds.",
    old: "This was not recorded now. Nothing from the gallery is accepted. Press the button and use the camera.",
    unreadable: snap ? "This phone could not open the video. Try again, or take a photo instead." : "This phone could not open the video. Try again, or go to security at the main gate.",
  };
  const show = moves => list.replaceChildren(...moves.map((move, i) => {
    const row = make("li", {}, make("b", {}, String(i + 1)));
    row.insertAdjacentHTML("beforeend", `<svg viewBox="0 0 24 24" aria-hidden="true">${STEPS[move][0]}</svg>`);
    row.append(make("span", {}, make("strong", {}, `${i && moves[i - 1] === move ? "Once more" : "Turn your head"} ${STEPS[move][1]}`), make("small", {}, "Slowly, then look straight again")));
    return row;
  }));
  const tell = (message, ok) => { result.textContent = message; result.className = "form-result " + (ok ? "is-ok" : "is-error"); };
  show(enter.dataset.moves.split(" "));
  enter.addEventListener("submit", e => e.preventDefault());
  let opened = 0;                                                               // when the camera was opened for this video
  inputs.forEach(input => input.addEventListener("click", () => { opened = Date.now(); input.value = ""; }));
  if (!/Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent) && !(/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1)) {
    inputs.forEach(input => { input.disabled = true; });                        // a computer would offer its files instead of the camera
    snap?.closest("label").remove();
    selfie.closest("label").replaceWith(make("p", { class: "notice notice-error", role: "alert" }, "Open this page on your phone. The video is recorded with the camera of the phone, a file from a computer is not accepted."));
  }
  if (enter.elements.agreed) {                                                  // registration: first the permission
    const parent = $("[data-parent]", enter), text = $("[data-agree-text]", enter), adult = text.textContent, young = () => enter.elements.age.value === "under";
    const ready = () => {
      parent.hidden = !young();
      text.textContent = young() ? "I and my parent or guardian agree that the college keeps my photo and my face as numbers." : adult;
    };
    ready();
    enter.addEventListener("change", ready);
    inputs.forEach(input => input.addEventListener("click", e => {
      const problem = !enter.elements.age.value ? "Choose your age first." : young() && enter.elements.parent.value.trim().length < 3 ? "Write the name of the parent or guardian who agrees." :
        !enter.elements.agreed.checked ? "Tick that you agree." : "";
      if (problem) { e.preventDefault(); tell(problem, false); result.scrollIntoView({ block: "center" }); }
    }));
  }
  const give = (input, start, collect) => input.addEventListener("change", async () => {
    const file = input.files[0], label = input.closest("label");
    if (!file) return;
    tell("", true);
    const away = (Date.now() - opened) / 1000;
    if (!opened || file.lastModified < opened - 2000) { input.value = ""; tell(problems.old, false); return; }      // the file is older than the press on the button
    inputs.forEach(other => other.closest("label").classList.add("is-busy"));
    const answer = await busy(label, start, async () => {
      const data = new FormData(enter), text = $("span", label);
      try { await collect(file, data, text, away); } catch (error) { return { ok: false, message: problems[error.message] || problems.unreadable }; }
      text.textContent = "Checking your face";
      return send(enter.dataset.enter, data, 90000);
    });
    inputs.forEach(other => other.closest("label").classList.remove("is-busy"));
    if (answer.go) { location.href = answer.go; return; }
    if (answer.done || answer.locked || answer.stop) {
      const next = [];
      if (answer.profile) next.push(make("a", { class: "btn btn-main btn-big", href: answer.profile }, "Open my profile"));
      if (answer.keep) {                                                        // the face was right: the ID may stay on this phone
        const keep = make("button", { class: "btn btn-main btn-big", type: "button" }, "Keep my ID on this phone"), said = make("p", { class: "form-result", role: "alert" });
        keep.onclick = async () => { keep.disabled = true; const reply = await send(answer.keep, new FormData()); if (reply.go) { location.href = reply.go; return; } said.className = "form-result is-error"; said.textContent = reply.message; };
        next.push(make("div", { class: "enter-next" }, keep, said, make("p", { class: "hint" }, "Only if this is your own phone. With the ID you see your profile, ask for permission to leave, and type nothing next time. On another phone the ID is closed then.")));
      }
      $("main").replaceChildren(make("div", { class: "enter-end " + (answer.done ? "is-yes" : "is-no"), role: "status" }, make("h1", {}, answer.title || (answer.done ? "Entry made" : "No entry")), make("p", {}, answer.message)), ...next);
      if (navigator.vibrate) navigator.vibrate(answer.done ? 60 : [120, 80, 120]);
      window.scrollTo(0, 0);
      return;
    }
    if (answer.moves) show(answer.moves);
    tell(answer.message + (answer.moves ? " The steps above are new." : ""), answer.ok);
    list.scrollIntoView({ block: "center" });
  });
  give(selfie, "Reading the video", async (file, data, text, away) => {
    for (const picture of await pictures(file, part => { text.textContent = `Reading the video, ${part}%`; }, away)) data.append("photo", picture, "face.jpg");
  });
  if (snap) give(snap, "Reading the photo", async (file, data) => { data.set("still", "1"); data.append("photo", await shrink(file, 1280), "face.jpg"); });
}

/* security: emergency. The alarm sounds on the computers, the guard sees that it worked. */
const alarm = $("[data-emergency]");
if (alarm) {
  const where = $("[data-where]", alarm), other = $("[data-other-place]", alarm), note = $(".form-result", alarm), button = $(".btn-danger", alarm);
  where.addEventListener("change", () => { other.hidden = where.value !== "0"; $("input", other).required = !other.hidden; });
  alarm.addEventListener("submit", async event => {
    event.preventDefault();
    button.disabled = true;
    const reply = await send(alarm.action, new FormData(alarm));
    button.disabled = false;
    note.className = "form-result " + (reply.ok ? "is-ok" : "is-error");
    note.textContent = reply.ok ? `${reply.message} Incident ${reply.number}. Every computer of security shows it now.` : reply.message;
    if (reply.ok) { alarm.reset(); other.hidden = true; }
  });
}

/* a registration waits for the college office: the ID card appears by itself */
const wait = $("[data-wait]");
if (wait && wait.dataset.state === "asked") setInterval(async () => {
  if (document.hidden) return;
  try { if ((await (await fetch(wait.dataset.wait)).json()).state !== "asked") location.reload(); } catch { /* no connection now: the next try comes in a moment */ }
}, 6000);

/* the own ID: the code changes by itself, and the answer to "may I leave" appears */
const mine = $("[data-me]");
if (mine) {
  const code = $("[data-code]", mine), state = $("[data-state]", mine), leaving = $("[data-leave]"), option = $("[data-option-leave]"), text = $("[data-leave-text]"), ask = $("[data-ask-leave]");
  let missed = 0;
  const look = async () => {
    if (document.hidden) return;
    let now;
    try {
      const reply = await fetch(mine.dataset.me);
      if (reply.status === 401) { location.reload(); return; }
      now = await reply.json();
      missed = 0;
    } catch {
      if (++missed === 3) { code.hidden = true; state.className = "own-state is-bad"; state.textContent = "No connection. Use the Wi-Fi of the college, then this ID works again."; }
      return;
    }
    code.hidden = !now.image;
    if (now.image && code.src !== now.image) code.src = now.image;
    state.className = `own-state is-${now.state}`;
    if (state.textContent !== now.line) state.textContent = now.line;
    if (leaving) leaving.hidden = !now.inside;
    text.className = `own-leave is-${now.leave.state}`;
    if (text.textContent !== now.leave.text) {
      text.textContent = now.leave.text;
      if (["given", "refused"].includes(now.leave.state)) { if (option) option.open = true; if (navigator.vibrate) navigator.vibrate(80); }
    }
    ask.hidden = now.leave.state !== "none";
  };
  setInterval(look, 5000);
  document.addEventListener("visibilitychange", look);
}
/* the ID card as a picture for the gallery. Its code is not the one of the page: a picture can be sent to a friend, so it counts only with the face (gate.py) */
const card = $("[data-save-card]");
if (card) card.addEventListener("click", async () => {
  const c = document.createElement("canvas"), p = c.getContext("2d"), d = card.dataset, W = c.width = 1012, H = c.height = 638;
  const load = src => new Promise(done => { const i = new Image(); i.onload = () => done(i); i.onerror = () => done(null); i.src = src; });
  const lines = (text, size, weight, most) => {                                 // long class names go over two lines
    p.font = `${weight} ${size}px Plex, sans-serif`;
    return text.split(" ").reduce((rows, word) => { const last = rows[rows.length - 1]; if (last && p.measureText(`${last} ${word}`).width <= most) rows[rows.length - 1] = `${last} ${word}`; else rows.push(word); return rows; }, []);
  };
  const write = (text, x, y, size, weight, colour, most) => {
    do p.font = `${weight} ${size}px Plex, sans-serif`; while (p.measureText(text).width > most && --size > 18);
    p.fillStyle = colour;
    p.fillText(text, x, y, most);
  };
  card.disabled = true;
  await Promise.all([400, 600].map(weight => document.fonts.load(`${weight} 30px Plex`).catch(() => null)));
  const [logo, face, code] = await Promise.all([load(d.logo), load($(".own-who img")?.src || "data:,"), load(d.qr || "data:,")]);
  p.fillStyle = "#fff"; p.fillRect(0, 0, W, H);
  p.fillStyle = "#0F5C6E"; p.fillRect(0, 0, W, 136);
  if (logo) { p.fillStyle = "#fff"; p.fillRect(32, 20, 96, 96); p.drawImage(logo, 36, 24, 88, 88); }
  write(d.college, 152, 68, 38, 600, "#fff", W - 184);
  write(d.kind, 152, 108, 28, 400, "#fff", W - 184);
  p.fillStyle = "#F4F6F7"; p.fillRect(40, 176, 320, 380);
  if (face) { const s = Math.min(face.width / 320, face.height / 380); p.drawImage(face, (face.width - 320 * s) / 2, (face.height - 380 * s) / 2, 320 * s, 380 * s, 40, 176, 320, 380); }
  write(d.name, 400, 232, 54, 600, "#12212B", W - 440);
  write(d.code, 400, 300, 42, 600, "#0F5C6E", W - 440);
  const room = code ? 340 : W - 440;
  d.lines.split("|").filter(Boolean).flatMap(line => lines(line, 28, 400, room)).slice(0, 6).forEach((line, i) => write(line, 400, 364 + i * 38, 28, 400, "#12212B", room));
  if (code) { p.imageSmoothingEnabled = false; p.drawImage(code, 756, 328, 228, 228); p.imageSmoothingEnabled = true; }
  write("Valid only for the person on the photo. The code counts only together with this face.", 40, 604, 24, 400, "#51606E", W - 80);
  p.strokeStyle = "#8492A0"; p.lineWidth = 2; p.strokeRect(1, 1, W - 2, H - 2);
  const link = make("a", { download: `ID-${d.code}.png`, href: URL.createObjectURL(await new Promise(done => c.toBlob(done, "image/png"))) });
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
  card.disabled = false;
  $("span", card).textContent = "Saved in the downloads";
});
document.querySelectorAll("[data-sure]:not([data-send])").forEach(form => form.addEventListener("submit", e => { if (!confirm(form.dataset.sure)) e.preventDefault(); }));
document.addEventListener("submit", async event => {
  const form = event.target;
  if (form.dataset.send === undefined) return;
  event.preventDefault();
  if (form.dataset.sure && !confirm(form.dataset.sure)) return;
  const button = $("button:not([type=button])", form), result = $(".form-result", form);
  button.disabled = true;
  const reply = await send(form.dataset.send, new FormData(form));
  button.disabled = false;
  result.className = "form-result " + (reply.ok ? "is-ok" : "is-error");
  result.textContent = reply.message;
  if (reply.go) { if (reply.go === location.pathname + location.search) location.reload(); else location.href = reply.go; }
  if (reply.ok && form.dataset.then === "refresh") setTimeout(refresh, 700);
});

/* a part of the page that is loaded again by itself: the page of the class teacher */
const live = $("[data-refresh]");
async function refresh() {
  if (!live || document.hidden) return;
  try {
    const reply = await fetch(live.dataset.refresh);
    if (reply.status === 401 || reply.status === 403) { location.reload(); return; }
    const text = await reply.text();
    if (reply.ok && text !== live.dataset.have) { live.dataset.have = text; live.innerHTML = text; }
  } catch { /* the next try comes by itself */ }
}
if (live) { setInterval(() => { if (!$("button:disabled", live)) refresh(); }, 6000); document.addEventListener("visibilitychange", refresh); }

/* permission: the days only for staying at home, the other teacher only when needed, and the answer appears by itself */
const wish = $("[data-ask-for]");
if (wish) {
  const days = $("[data-days]", wish), pick = $("[data-teacher]", wish), other = $("[data-other-teacher]", wish), { from, to } = wish.elements;
  const set = () => {
    const home = new FormData(wish).get("what") === "home";
    days.hidden = !home;
    from.required = to.required = home;
    to.min = from.value;
    if (to.value < from.value) to.value = from.value;
    if (pick) { other.hidden = pick.value !== "other"; $("input", other).required = !other.hidden; if (other.hidden) $("input", other).value = ""; }
  };
  wish.addEventListener("change", set);
  set();
}
const wished = $("[data-permission]");
if (wished?.dataset.permission) setInterval(async () => {
  if (document.hidden) return;
  try {
    const reply = await fetch(wished.dataset.permission), now = await reply.json(), box = $(".ask-state", wished);
    if (!now.ok || $("p", box).textContent === now.text) return;
    wished.hidden = now.state === "none";
    box.className = `ask-state is-${now.state}`;
    $("h2", box).textContent = now.title;
    $("p", box).textContent = now.text;
    $(".ask-tell", wished).hidden = now.state !== "asked";
    if (navigator.vibrate && now.state !== "asked") navigator.vibrate(80);
  } catch { /* no connection: the next try comes by itself */ }
}, 5000);
const idForm = $("[data-id-form]");
if (idForm) idForm.elements.code.addEventListener("input", event => { if (/^[a-z]{2}[\s-]?\d{5}$/i.test(event.target.value.trim())) idForm.requestSubmit(); });

// the QR code of the administrator link has the code behind the #, so that no server log gets it
const fromLink = $("[data-from-link]");
if (fromLink && /^#[A-Z0-9]{8}$/.test(location.hash)) { fromLink.value = `${location.hash.slice(1, 5)}-${location.hash.slice(5)}`; history.replaceState(null, "", location.pathname); }
