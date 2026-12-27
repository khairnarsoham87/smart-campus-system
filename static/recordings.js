/* The page Recordings: one day of every camera as a tape. Uses the small helpers of app.js. */
"use strict";
(() => {
  const tape = $("[data-tape]");
  if (!tape) return;
  const DAY = 86400, start = Number(tape.dataset.start), isToday = tape.dataset.liveDay === "1";
  const reel = $(".reel"), inner = $(".reel-inner"), cursor = $("[data-reel-cursor]"), message = $(".tape-message", tape);
  const clockText = $("[data-tape-clock]"), playButton = $("[data-play]"), markLink = $("[data-tape-mark]");
  let videos = $$("video", tape), films = {}, marks = {}, newest = 0;
  let camera = null, now = null, film = null, wanted = false, seeking = 0, atEnd = false;      // now = seconds since midnight

  const text = t => { t = Math.max(0, Math.min(DAY - 1, Math.floor(t))); return [t / 3600, t / 60 % 60, t % 60].map(n => String(Math.floor(n)).padStart(2, "0")).join(":"); };
  const row = id => $(`[data-reel="${id}"]`);
  const address = f => `/recordings/${f.id}.mp4`;
  const tell = (title, more = "") => { message.hidden = !title; $("strong", message).textContent = title; $("p", message).textContent = more; };

  /* the tape rows */
  function draw() {
    for (const box of $$("[data-reel]")) {
      const id = box.dataset.reel, track = $(".reel-track", box), parts = [];
      for (const f of films[id] || []) {                                       // films without a gap are one bar
        const last = parts[parts.length - 1];
        if (last && f.at - last.end < 2) last.end = f.end; else parts.push({ at: f.at, end: f.end });
      }
      track.replaceChildren(...parts.map(p => {
        const bar = make("i", { class: "film" });
        bar.style.left = Math.max(0, p.at) / DAY * 100 + "%";
        bar.style.width = `max(1px, ${(Math.min(DAY, p.end) - Math.max(0, p.at)) / DAY * 100}%)`;
        return bar;
      }), ...(marks[id] || []).map(m => {
        const button = make("button", { class: `reel-mark mark-${m.kind}`, type: "button", title: `${text(m.at)}  ${m.title}`, "aria-label": `${m.title} at ${text(m.at)}` });
        button.style.left = m.at / DAY * 100 + "%";
        button.onclick = event => { event.stopPropagation(); go(id, m.at - 5, true); };
        return button;
      }));
      box.classList.toggle("is-chosen", id === String(camera));
    }
  }
  function ticks(hours) {
    const step = hours === 24 ? 7200 : hours === 6 ? 1800 : 300, nodes = [];
    for (let t = 0; t <= DAY; t += step) { const n = make("span", { class: "num" }, text(t).slice(0, hours === 24 ? 2 : 5)); if (t === DAY) n.textContent = hours === 24 ? "24" : "24:00"; n.style.left = t / DAY * 100 + "%"; nodes.push(n); }
    $(".reel-ticks").replaceChildren(...nodes);
  }
  function zoom(hours) {
    inner.style.setProperty("--zoom", 24 / hours);
    $$("[data-zoom]").forEach(b => b.setAttribute("aria-pressed", b.dataset.zoom === String(hours)));
    ticks(hours);
    show(true);
  }
  function show(center = false) {                                              // the line over all rows, the clock, the incident at this time
    cursor.hidden = now === null;
    if (now === null) return;
    cursor.style.left = now / DAY * 100 + "%";
    clockText.textContent = text(now);
    const layer = $(".reel-now").getBoundingClientRect(), x = layer.left - reel.getBoundingClientRect().left + now / DAY * layer.width;
    const names = $(".reel-name", reel).offsetWidth;
    if (center || wanted && (x > reel.clientWidth - 24 || x < names)) reel.scrollLeft += x - (center ? (reel.clientWidth + names) / 2 : names + 40);
    const near = (marks[camera] || []).filter(m => now >= m.at - 6 && now < m.at + 60).pop();
    markLink.hidden = !near;
    if (near && markLink.dataset.id !== String(near.id)) { markLink.dataset.id = near.id; markLink.href = `/incidents/${near.id}`; markLink.textContent = `Incident ${near.id}: ${near.title}`; }
    if (!near) markLink.dataset.id = "";
  }

  /* playing: two players, the hidden one loads the next minute already */
  const next = f => (films[camera] || []).find(g => g.at > f.at);
  function prepare() {
    const f = film && next(film), spare = videos[1];
    if (f && spare.dataset.film !== String(f.id)) { spare.dataset.film = f.id; spare.src = address(f); }
  }
  function paintPlay() { playButton.classList.toggle("is-playing", wanted); playButton.setAttribute("aria-label", wanted ? "Pause" : "Play"); }
  function run() {
    videos[0].playbackRate = Number($("[data-speed]").value);
    if (wanted) videos[0].play().catch(() => { /* a newer click has stopped this film */ }); else videos[0].pause();
    paintPlay();
  }
  function swap() {
    videos[0].pause();
    videos = [videos[1], videos[0]];
    videos[0].hidden = false;
    videos[1].hidden = true;
  }
  function load(f, at) {
    film = f;
    atEnd = false;
    const mine = ++seeking;
    if (videos[0].dataset.film !== String(f.id) && videos[1].dataset.film === String(f.id)) swap();
    const video = videos[0], ready = () => {
      if (mine !== seeking) return;
      video.currentTime = Math.max(0, Math.min(at - f.at, (video.duration || 60) - .1));
      tell("");
      run();
      prepare();
    };
    if (video.dataset.film !== String(f.id)) { video.dataset.film = f.id; video.src = address(f); video.addEventListener("loadedmetadata", ready, { once: true }); }
    else if (video.readyState) ready();
    else video.addEventListener("loadedmetadata", ready, { once: true });
  }
  function go(id, at, play = wanted) {
    atEnd = false;
    camera = String(id);
    wanted = play;
    const box = row(camera), list = films[camera] || [];
    $$("[data-reel]").forEach(n => n.classList.toggle("is-chosen", n === box));
    $("[data-tape-camera]").textContent = `${box.dataset.code}, ${box.dataset.place}`;
    at = Math.max(0, Math.min(DAY - 1, at));
    const f = list.find(g => at < g.end);                                      // this moment, or the first film after it
    $$("[data-needs-film]").concat($("[data-save]")).forEach(b => { b.disabled = !f; });
    if (!f) {
      seeking++;
      film = null;
      videos.forEach(v => v.pause());
      wanted = false;
      now = at;
      paintPlay();
      show();
      const last = list[list.length - 1];
      tell(list.length ? `Nothing recorded after ${text(last.end)}` : "Nothing recorded on this day", list.length ? "Click on a green part of the tape." : "Choose another day or another camera.");
      return;
    }
    now = Math.max(at, f.at);
    if (f.at - at > 30) say(`Nothing recorded at ${text(at)}. This is ${text(f.at)}.`);
    show();
    load(f, now);
  }
  videos.forEach(v => {
    v.addEventListener("timeupdate", () => { if (v === videos[0] && film && v.dataset.film === String(film.id) && !v.seeking) { now = film.at + v.currentTime; show(); } });
    v.addEventListener("ended", () => {
      if (v !== videos[0] || !film) return;
      const f = next(film);
      if (f) { load(f, f.at); return; }
      wanted = false;
      atEnd = isToday;
      paintPlay();
      say(isToday ? "This is the newest recording. It goes on when the next minute is ready." : "End of the recordings of this day.");
    });
    v.addEventListener("error", () => {
      if (v !== videos[0] || !film || !v.dataset.film) return;
      v.dataset.film = "";
      wanted = false;
      paintPlay();
      tell("This minute cannot be played", "It was deleted, or the file is damaged. Choose another time.");
    });
  });

  /* buttons, mouse, keys */
  const toggle = () => { if (!film) { if (camera !== null) go(camera, now ?? 0, true); return; } wanted = !wanted; run(); };
  playButton.onclick = toggle;
  $$("[data-step]").forEach(b => { b.onclick = () => { if (camera !== null && now !== null) jump(Number(b.dataset.step)); }; });
  function jump(seconds) {
    let at = now + seconds;
    if (seconds < 0 && film && at < film.at) {                                 // back over a gap: to the end of the film before
      const before = (films[camera] || []).filter(f => f.at < film.at).pop();
      if (before && at > before.end) at = Math.max(before.at, before.end + seconds);
      else if (!before) at = film.at;
    }
    go(camera, at);
  }
  $("[data-speed]").onchange = () => { videos[0].playbackRate = Number($("[data-speed]").value); };
  $$("[data-zoom]").forEach(b => { b.onclick = () => zoom(Number(b.dataset.zoom)); });
  $$("[data-reel]").forEach(box => {
    const track = $(".reel-track", box);
    const time = event => { const r = track.getBoundingClientRect(); return (event.clientX - r.left) / r.width * DAY; };
    track.addEventListener("click", event => go(box.dataset.reel, time(event), true));
    track.addEventListener("mousemove", event => { track.title = text(time(event)); });
    $(".reel-name", box).onclick = () => { const list = films[box.dataset.reel] || []; go(box.dataset.reel, now ?? (list.length ? list[list.length - 1].at : 0)); };
  });
  document.addEventListener("keydown", event => {
    if (event.target.closest("input, select, textarea, dialog, button, a") || event.ctrlKey || event.altKey || event.metaKey || camera === null) return;
    if (event.key === " ") toggle(); else if (event.key === "ArrowLeft") jump(-10); else if (event.key === "ArrowRight") jump(10); else return;
    event.preventDefault();
  });
  $("[data-day] input").onchange = event => { if (event.target.value) event.target.form.submit(); };
  const moment = form => { form.elements.camera.value = camera; form.elements.at.value = (start + now).toFixed(1); return `${row(camera).dataset.code}, ${row(camera).dataset.place}, from ${text(now)}`; };
  const pause = () => { wanted = false; run(); };
  $("[data-save]").onclick = () => { pause(); const box = $("#save-clip"); $("[data-save-text]", box).textContent = moment($("form", box)); box.showModal(); };
  $("#save-clip form").addEventListener("submit", () => { $("#save-clip").close(); say("The clip is being made. The download starts by itself."); });
  const make_ = $("[data-moment]");
  if (make_) make_.onclick = () => { pause(); const box = $("#moment"); $("[data-moment-text]", box).textContent = moment($("form", box)); box.showModal(); };

  /* delete a part of the day: says how much it is before it is gone */
  const eraser = $("#erase");
  if (eraser) {
    const form = $("form", eraser), field = form.elements, seconds = v => { const [h, m] = v.split(":").map(Number); return h * 3600 + m * 60; };
    const count = () => {
      const from = seconds(field.from.value), to = seconds(field.to.value) + 60;
      const list = Object.entries(films).filter(([id]) => field.camera.value === "all" || id === field.camera.value).flatMap(([, l]) => l).filter(f => f.end > from && f.at < to);
      const minutes = Math.round(list.reduce((sum, f) => sum + f.end - f.at, 0) / 60);
      $("[data-erase-text]", form).textContent = !(from < to) ? "The first time has to be before the last one." : list.length ? `${minutes < 1 ? "Less than 1 minute" : minutes + (minutes === 1 ? " minute" : " minutes")} of video in ${list.length} recording${list.length === 1 ? "" : "s"}.` : "Nothing is recorded in this time.";
      $("[data-erase-go]", form).disabled = !list.length || !(from < to);
    };
    form.addEventListener("input", count);
    $("[data-erase]").onclick = () => { pause(); videos.forEach(v => { v.removeAttribute("src"); v.dataset.film = ""; v.load(); }); film = null; if (camera !== null) field.camera.value = camera; count(); eraser.showModal(); };
  }

  /* data */
  async function ask() {
    try {
      const reply = await fetch(`${tape.dataset.tape}&since=${newest}`, { headers: { "X-Fetch": "1" }, signal: AbortSignal.timeout(20000) });
      if (!reply.ok) return false;
      const data = await reply.json();
      for (const [id, cam, at, length] of data.films) { (films[cam] ||= []).push({ id, at, end: at + length }); newest = Math.max(newest, id); }
      for (const list of Object.values(films)) list.sort((a, b) => a.at - b.at);
      marks = {};
      for (const [id, cam, at, title, kind] of data.marks) (marks[cam] ||= []).push({ id, at, title, kind });
      draw();
      const more = atEnd && film && next(film);                                // somebody waits at the end of the tape
      if (more) { wanted = true; load(more, more.at); } else prepare();
      return true;
    } catch { return false; }
  }
  (async () => {
    ticks(24);
    if (!await ask()) { tell("The recordings could not be loaded", "Check that the Smart Campus window is open, then reload this page."); return; }
    const from = new URLSearchParams(location.search), chosen = from.get("camera"), first = $$("[data-reel]").map(n => n.dataset.reel);
    const id = first.includes(chosen) ? chosen : first.find(i => films[i]) || first[0], list = films[id] || [], at = Number(from.get("at"));
    if (from.has("at") && list.length) { zoom(1); go(id, at, true); show(true); }
    else go(id, list.length ? list[list.length - 1].at : 0, false);
    if (isToday) setInterval(() => { if (!document.hidden) ask(); }, 15000);
  })();
})();
