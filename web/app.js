"use strict";
// ---------------------------------------------------------------- helpers
const $ = (sel, root = document) => root.querySelector(sel);
const view = $("#view");

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "html") el.innerHTML = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : String(kid));
  return el;
}

async function api(method, url, body) {
  const r = await fetch(url, {
    method, headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return r.json();
}
const GET = (u) => api("GET", u), POST = (u, b = {}) => api("POST", u, b),
  PUT = (u, b) => api("PUT", u, b), PATCH = (u, b) => api("PATCH", u, b), DEL = (u) => api("DELETE", u);

function toast(msg, err = false) {
  const t = h("div", { class: "toast" + (err ? " err" : "") }, msg);
  document.body.append(t);
  setTimeout(() => t.remove(), err ? 6000 : 3500);
}
const fmtTime = (s) => {
  s = Math.max(0, s || 0);
  return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
};
const fmtSize = (b) => b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : Math.round(b / 1e3) + " KB";
const STEP_LABEL = { import: "Import", separate: "Music separated", lyrics: "Lyrics" };
const hasDevanagari = (s) => /[ऀ-ॿ]/.test(s);

// ---------------------------------------------------------------- live status (websocket)
const live = { status: { mode: "idle" }, at: performance.now(), pos: 0, listeners: new Set() };
function connectWS() {
  const ws = new WebSocket(`ws://${location.host}/ws/status`);
  ws.onmessage = (e) => {
    const s = JSON.parse(e.data);
    live.status = s;
    if (s.position != null) { live.pos = s.position; live.at = performance.now(); }
    const mini = $("#meter-mini");
    mini.classList.toggle("on", s.mode !== "idle");
    mini.firstElementChild.style.width = Math.min(100, levelPct(s.level)) + "%";
    live.listeners.forEach((fn) => fn(s));
  };
  ws.onclose = () => setTimeout(connectWS, 1000);
}
connectWS();
// position she is hearing right now, interpolated between status messages
const livePos = () => live.pos + (performance.now() - live.at) / 1000;
// meter in dB: -48 dBFS .. 0 dBFS -> 0..100 %
const levelPct = (lv) => lv <= 0 ? 0 : Math.max(0, (20 * Math.log10(lv) + 48) / 48 * 100);

// ---------------------------------------------------------------- lyric stage
class LyricStage {
  constructor(el, lyrics) {
    this.el = el;
    this.set(lyrics);
    this.lyr = h("div", { class: "lyr" },
      this.cd = h("div", { class: "countdown" }),
      this.prev = h("div", { class: "prev" }),
      this.cur = h("div", { class: "cur" }),
      this.curR = h("div", { class: "cur-r" }),
      this.next = h("div", { class: "next" }),
      this.nextR = h("div", { class: "next-r" }));
    this.time = h("div", { class: "time" });
    el.append(this.lyr, this.time);
    this.idx = -2;
  }
  set(lyrics) {
    this.lines = (lyrics?.lines || []).filter((l) => l.words.length);
    this.offset = lyrics?.offset || 0;
    this.roman = this.lines.some((l) => l.words.some((w) => hasDevanagari(w.w)));
    // when each line appears: after the previous line ends, at most 2.5 s early
    this.show = this.lines.map((l, i) => {
      const prevEnd = i ? this.lines[i - 1].words.at(-1).e : -1e9;
      return Math.max(prevEnd, l.words[0].s - 2.5);
    });
    this.idx = -2;
  }
  lineAt(t) {
    t -= this.offset;
    let i = -1;
    for (let k = 0; k < this.show.length; k++) if (this.show[k] <= t) i = k; else break;
    return i;
  }
  _words(line, key) {
    return line ? line.words.map((w) => h("span", { class: "w" }, w[key] || w.w)) : [];
  }
  update(t, duration) {
    const i = this.lineAt(t);
    const T = t - this.offset;
    if (i !== this.idx) {
      this.idx = i;
      const L = this.lines[i], N = this.lines[i + 1], P = this.lines[i - 1];
      this.prev.textContent = P ? P.words.map((w) => w.w).join(" ") : "";
      this.cur.replaceChildren(...this._words(L, "w"));
      this.curR.replaceChildren(...(this.roman ? this._words(L, "r") : []));
      this.next.textContent = N ? N.words.map((w) => w.w).join(" ") : "";
      this.nextR.textContent = N && this.roman ? N.words.map((w) => w.r).join(" ") : "";
      if (i === -1 && this.lines[0]) { // before the first line: show it as "next"
        this.next.textContent = this.lines[0].words.map((w) => w.w).join(" ");
        this.nextR.textContent = this.roman ? this.lines[0].words.map((w) => w.r).join(" ") : "";
      }
    }
    const L = this.lines[i];
    if (L) {
      const spans = [this.cur.children, this.curR.children];
      L.words.forEach((w, k) => {
        const nextS = L.words[k + 1]?.s;
        const end = nextS != null && nextS - w.e < 0.6 ? nextS : w.e;
        const p = Math.max(0, Math.min(1, (T - w.s) / Math.max(0.05, end - w.s)));
        for (const list of spans) {
          const sp = list[k];
          if (!sp) continue;
          sp.style.setProperty("--p", (p * 100).toFixed(1) + "%");
          sp.classList.toggle("now", p > 0 && p < 1);
        }
      });
    }
    // 3-2-1 dots before a line that starts after a pause
    const upcoming = this.lines[i + 1] || (i === -1 ? this.lines[0] : null);
    const curDone = !L || T > L.words.at(-1).e;
    const wait = upcoming ? upcoming.words[0].s - T : 99;
    this.cd.textContent = curDone && wait > 0 && wait <= 3 ? "●".repeat(Math.ceil(wait)) : "";
    this.time.textContent = `${fmtTime(t)} / ${fmtTime(duration)}`;
  }
}

// ---------------------------------------------------------------- router
let cleanup = [];
function onLeave(fn) { cleanup.push(fn); }
async function route() {
  cleanup.forEach((f) => { try { f(); } catch {} });
  cleanup = [];
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  try {
    if (parts[0] === "song" && parts[1]) await songView(parts[1], parts[2] || "sing");
    else await libraryView();
  } catch (e) {
    view.replaceChildren(h("div", { class: "empty" }, "Something went wrong: " + e.message));
  }
}
window.addEventListener("hashchange", route);

// ---------------------------------------------------------------- library
async function libraryView() {
  const urlIn = h("input", { placeholder: "Paste a YouTube (or other) link…", type: "url" });
  const fileIn = h("input", { type: "file", accept: "video/*,audio/*,.mkv,.webm", hidden: true });
  const upBar = h("div", { class: "progress", hidden: true }, h("div"));
  const drop = h("div", { class: "drop" },
    h("div", {}, h("div", { style: "font-size:30px" }, "⬇"),
      h("div", {}, "Drop a video or audio file here"),
      h("div", { class: "hint" }, "or click to browse (MP4, MKV, WEBM, MP3, WAV…)"), upBar));
  const addUrl = async () => {
    const url = urlIn.value.trim();
    if (!url) return;
    try { await POST("/api/songs/url", { url }); urlIn.value = ""; toast("Downloading… the song will appear below."); refresh(); }
    catch (e) { toast(e.message, true); }
  };
  urlIn.addEventListener("keydown", (e) => e.key === "Enter" && addUrl());
  const upload = (file) => {
    const fd = new FormData();
    fd.append("file", file);
    const xhr = new XMLHttpRequest();
    upBar.hidden = false;
    xhr.upload.onprogress = (e) => { upBar.firstChild.style.width = (e.loaded / e.total * 100) + "%"; };
    xhr.onload = () => { upBar.hidden = true; xhr.status < 300 ? (toast("Added! Processing has started."), refresh()) : toast("Upload failed", true); };
    xhr.open("POST", "/api/songs/upload");
    xhr.send(fd);
  };
  drop.onclick = () => fileIn.click();
  fileIn.onchange = () => fileIn.files[0] && upload(fileIn.files[0]);
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); [...e.dataTransfer.files].forEach(upload); };

  const list = h("div", { class: "songs" });
  view.replaceChildren(
    h("div", { class: "add" },
      h("div", { class: "panel" }, h("h2", {}, "Add a song from a link"),
        h("div", { class: "url-row" }, urlIn, h("button", { class: "primary", onclick: addUrl }, "Add")),
        h("p", { class: "hint" }, "YouTube, YouTube Music, Instagram, Facebook, Vimeo and most other sites. ",
          "The app downloads it, separates the voice from the music and writes out the lyrics automatically.")),
      h("div", { class: "panel drop-wrap", style: "padding:0;display:grid" }, drop, fileIn)),
    h("h2", {}, "Songs"), list);

  let timer;
  async function refresh() {
    const songs = await GET("/api/songs");
    if (!songs.length) { list.replaceChildren(h("div", { class: "empty" }, "No songs yet. Add one above.")); return; }
    list.replaceChildren(...songs.map(songCard));
    const busy = songs.some((s) => Object.values(s.steps).some((v) => v === "running" || v === "pending"));
    clearTimeout(timer);
    timer = setTimeout(refresh, busy ? 1500 : 8000);
  }
  onLeave(() => clearTimeout(timer));
  await refresh();
}

function stepChips(steps) {
  return h("div", { class: "steps" }, ...Object.entries(steps).map(([k, v]) =>
    h("span", { class: "chip " + v }, (v === "done" ? "✓ " : v === "error" ? "✕ " : v === "running" ? "… " : "") + STEP_LABEL[k])));
}

function songCard(s) {
  const ready = s.steps.separate === "done";
  return h("div", { class: "panel song" },
    h("h3", {}, s.title),
    h("div", { class: "hint" }, [s.duration ? fmtTime(s.duration) : null, s.takes ? `${s.takes} recording${s.takes > 1 ? "s" : ""}` : null].filter(Boolean).join(" · ")),
    stepChips(s.steps),
    h("div", { class: "row" },
      h("button", { class: "primary", disabled: !ready, onclick: () => location.hash = `#/song/${s.id}/sing` }, "🎤 Sing"),
      h("button", { onclick: () => location.hash = `#/song/${s.id}/lyrics` }, "Lyrics"),
      h("button", { onclick: () => location.hash = `#/song/${s.id}/takes` }, "Recordings"),
      h("div", { class: "spacer" }),
      h("button", { class: "ghost small danger", title: "Delete song", onclick: async () => {
        if (!confirm(`Delete "${s.title}" and all its recordings?`)) return;
        try { await DEL(`/api/songs/${s.id}`); route(); } catch (e) { toast(e.message, true); }
      } }, "🗑")));
}

// ---------------------------------------------------------------- song view
async function songView(id, tab) {
  const song = await GET(`/api/songs/${id}`);
  const tabs = h("div", { class: "tabs" },
    ...[["sing", "🎤 Sing"], ["lyrics", "Lyrics"], ["takes", "Recordings & export"]].map(([k, label]) =>
      h("a", { href: `#/song/${id}/${k}`, class: tab === k ? "active" : "" }, label)));
  const body = h("div");
  const jobsBox = h("div");
  view.replaceChildren(
    h("div", { class: "titlebar" }, h("a", { href: "#/" }, "← Songs"), h("h1", {}, song.title)),
    jobsBox, tabs, body);

  // progress of background work on this song
  let jt;
  const pollJobs = async () => {
    const s = await GET(`/api/songs/${id}`).catch(() => null);
    if (!s) return;
    const act = s.jobs.filter((j) => j.status === "running" || j.status === "queued");
    const err = s.jobs.find((j) => j.status === "error" && Date.now() / 1000 - j.created < 600);
    jobsBox.replaceChildren(
      ...act.map((j) => h("div", { class: "panel", style: "margin:10px 0;padding:12px 16px" },
        h("div", { class: "row" }, h("b", {}, j.kind === "separate" ? "Separating voice & music" : j.kind === "lyrics" ? "Writing out lyrics" : j.kind === "export" ? "Exporting" : "Importing"),
          h("span", { class: "jobmsg" }, `${j.message} ${Math.round(j.progress * 100)}%`)),
        h("div", { class: "progress", style: "margin-top:8px" }, h("div", { style: `width:${j.progress * 100}%` })))),
      err ? h("div", { class: "panel warn", style: "margin:10px 0;padding:12px 16px" }, `${err.kind} failed: ${err.error}`) : "");
    if (act.length) jt = setTimeout(pollJobs, 1000);
    else if (song._wasBusy) { song._wasBusy = false; route(); return; }
    if (act.length) song._wasBusy = true;
  };
  onLeave(() => clearTimeout(jt));
  pollJobs();
  song.repoll = pollJobs;

  if (tab === "lyrics") await lyricsTab(song, body);
  else if (tab === "takes") await takesTab(song, body);
  else await singTab(song, body);
}

// ---------------------------------------------------------------- sing tab
async function singTab(song, body) {
  if (song.steps.separate !== "done") {
    body.append(h("div", { class: "empty" }, song.steps.separate === "error"
      ? h("div", {}, "Separation failed. ", h("button", { onclick: async () => { await POST(`/api/songs/${song.id}/process`, { steps: ["separate"] }); song.repoll(); } }, "Try again"))
      : "The music track is still being prepared. This page will update when it's ready."));
    return;
  }
  const lyrics = await GET(`/api/songs/${song.id}/lyrics`);
  const stage = h("div", { class: "stage" }, h("div", { class: "recdot" }, "REC"));
  const ls = new LyricStage(stage, lyrics);
  let video = null;
  const pref = JSON.parse(localStorage.getItem("singPrefs") || '{"music":100,"guide":0,"bg":"plain"}');

  const btnStart = h("button", { class: "rec", onclick: () => start() }, "● Start singing");
  const btnStop = h("button", { class: "primary", hidden: true, onclick: () => stop(true) }, "■ Stop & save");
  const btnDiscard = h("button", { hidden: true, onclick: () => stop(false) }, "Discard");
  const fsStop = h("button", { class: "primary", onclick: () => stop(true) }, "■ Stop & save");
  stage.append(h("div", { class: "fs-controls" }, fsStop, h("button", { onclick: () => document.exitFullscreen() }, "Exit full screen")));

  const startSel = h("select", {}, h("option", { value: 0 }, "From the beginning"),
    ...ls.lines.map((l, i) => h("option", { value: Math.max(0, l.words[0].s + ls.offset - 3) },
      `${fmtTime(l.words[0].s + ls.offset)}  ${l.words.map((w) => w.w).join(" ").slice(0, 40)}`)));
  const music = h("input", { type: "range", min: 0, max: 150, value: pref.music });
  const guide = h("input", { type: "range", min: 0, max: 100, value: pref.guide });
  const bgSel = h("select", {}, h("option", { value: "plain" }, "Plain background"),
    song.has_video ? h("option", { value: "video" }, "Original video") : null);
  bgSel.value = song.has_video ? pref.bg : "plain";
  const meter = h("div", { class: "meter" }, h("div"));
  const savePref = () => localStorage.setItem("singPrefs", JSON.stringify({ music: +music.value, guide: +guide.value, bg: bgSel.value }));
  [music, guide, bgSel].forEach((el) => el.addEventListener("change", savePref));

  const applyBg = () => {
    if (bgSel.value === "video" && !video) {
      video = h("video", { src: `/api/songs/${song.id}/media/source`, muted: true, playsinline: true, preload: "auto" });
      video.muted = true;
      stage.prepend(video);
    } else if (bgSel.value !== "video" && video) { video.remove(); video = null; }
  };
  bgSel.onchange = () => { applyBg(); savePref(); };
  applyBg();

  body.append(stage,
    h("div", { class: "controls" },
      h("div", { class: "main-btns" }, btnStart, btnStop, btnDiscard,
        h("button", { class: "ghost", title: "Full screen (F)", onclick: () => stage.requestFullscreen() }, "⛶")),
      h("div", { class: "knobs" },
        h("label", { class: "knob" }, "Start from", startSel),
        h("label", { class: "knob" }, "Music volume", music),
        h("label", { class: "knob" }, "Original singer (guide)", guide),
        h("label", { class: "knob" }, "Screen", bgSel))),
    h("div", { class: "row", style: "margin-top:14px" }, h("span", { class: "hint" }, "Mic"), meter,
      h("span", { class: "hint", id: "lat-info" })),
    lyrics.lines.length ? "" : h("p", { class: "hint warn" }, "No lyrics yet. You can still sing; lyrics will appear once they're ready."),
    h("p", { class: "hint" }, "Shortcuts: Space = start / stop & save, F = full screen. Turn the guide up to hear the original singer quietly while practising ",
      "(wired headphones keep it out of the recording)."));

  // preview mode (not recording): lyrics follow nothing, show first line
  ls.update(+startSel.value, song.duration);
  startSel.onchange = () => ls.update(+startSel.value, song.duration);

  let raf;
  const tick = () => {
    const s = live.status;
    if (s.mode === "singing" && s.song_id === song.id) {
      const t = livePos();
      ls.update(t, song.duration);
      if (video) {
        if (video.paused) video.play().catch(() => {});
        if (Math.abs(video.currentTime - t) > 0.2) video.currentTime = t;
      }
    }
    raf = requestAnimationFrame(tick);
  };
  tick();
  const onStatus = (s) => {
    meter.firstChild.style.width = Math.min(100, levelPct(s.level)) + "%";
    if (s.mode === "singing" && s.ended) stop(true);
    if (s.latency_ms != null) $("#lat-info").textContent = `sync: ${s.latency_ms} ms (${s.latency_source === "calibrated" ? "calibrated ✓" : "estimated, calibrate in Audio settings"})`;
  };
  live.listeners.add(onStatus);
  const onKey = (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
    if (e.code === "Space") { e.preventDefault(); live.status.mode === "singing" ? stop(true) : start(); }
    if (e.key === "f") stage.requestFullscreen();
  };
  document.addEventListener("keydown", onKey);
  onLeave(() => {
    cancelAnimationFrame(raf); live.listeners.delete(onStatus); document.removeEventListener("keydown", onKey);
    if (live.status.mode === "singing") POST("/api/sing/stop", { keep: true });
  });

  let stopping = false;
  async function start() {
    if (live.status.mode === "singing") return;
    btnStart.disabled = true;
    try {
      await POST("/api/audio/monitor", { on: false });
      const s = await POST("/api/sing/start", { song_id: song.id, start_sec: +startSel.value, music_gain: music.value / 100, guide_gain: guide.value / 100 });
      live.pos = s.position || +startSel.value; live.at = performance.now(); live.status = s;
      stage.classList.add("recording");
      btnStart.hidden = true; btnStop.hidden = false; btnDiscard.hidden = false;
      [startSel, music, guide].forEach((el) => el.disabled = true);
    } catch (e) { toast(e.message, true); }
    btnStart.disabled = false;
  }
  async function stop(keep) {
    if (stopping) return;
    stopping = true;
    try {
      const r = await POST("/api/sing/stop", { keep });
      stage.classList.remove("recording");
      if (video) video.pause();
      if (document.fullscreenElement) document.exitFullscreen();
      btnStart.hidden = false; btnStop.hidden = true; btnDiscard.hidden = true;
      [startSel, music, guide].forEach((el) => el.disabled = false);
      if (r.take) {
        toast(r.take.clipped ? "Saved, but the mic was too loud in places (clipping). Turn the Yeti gain down a little." : "Saved! Opening your recording…", r.take.clipped);
        location.hash = `#/song/${song.id}/takes`;
      } else if (keep) toast("Recording was too short, nothing saved.");
    } catch (e) { toast(e.message, true); }
    stopping = false;
  }
}

// ---------------------------------------------------------------- lyrics tab
async function lyricsTab(song, body) {
  let data = await GET(`/api/songs/${song.id}/lyrics`);
  let dirty = false;
  const stage = h("div", { class: "stage", style: "height:300px;min-height:300px" });
  const ls = new LyricStage(stage, data);
  const audio = h("audio", { controls: true, src: `/api/songs/${song.id}/media/source`, preload: "auto" });
  const offset = h("input", { type: "range", min: -2, max: 2, step: 0.05, value: data.offset || 0, style: "flex:1" });
  const offLabel = h("span", { class: "hint", style: "min-width:70px" });
  const btnSave = h("button", { class: "primary", disabled: true, onclick: save }, "Save changes");
  const lines = h("div", { class: "lines" });

  const markDirty = () => { dirty = true; btnSave.disabled = false; ls.set(data); };
  offset.oninput = () => { data.offset = +offset.value; offLabel.textContent = `${data.offset > 0 ? "+" : ""}${(+offset.value).toFixed(2)} s`; markDirty(); };
  offset.oninput(); dirty = false; btnSave.disabled = true;

  function shiftLine(l, d) { l.words.forEach((w) => { w.s = Math.max(0, w.s + d); w.e = Math.max(0, w.e + d); }); }
  function renderLines() {
    lines.replaceChildren(...data.lines.map((l, i) => {
      const inp = h("input", { value: l.words.map((w) => w.w).join(" ") });
      inp.onchange = () => {
        const toks = inp.value.trim().split(/\s+/).filter(Boolean);
        if (!toks.length) return;
        if (toks.length === l.words.length) toks.forEach((t, k) => l.words[k].w = t);
        else {
          const s = l.words[0].s, e = l.words.at(-1).e, step = (e - s) / toks.length;
          l.words = toks.map((t, k) => ({ w: t, s: s + k * step, e: s + (k + 1) * step - 0.02 }));
        }
        markDirty();
      };
      const row = h("div", { class: "lrow", "data-i": i },
        h("span", { class: "t", title: "Play from here", onclick: () => { audio.currentTime = Math.max(0, l.words[0].s + data.offset - 1.5); audio.play(); } },
          "▶ " + fmtTime(l.words[0].s + data.offset) + "." + String(Math.floor(((l.words[0].s + data.offset) % 1) * 10))),
        inp,
        h("div", { class: "btns" },
          h("button", { class: "small", title: "Line starts NOW (set while the song plays)", onclick: () => {
            shiftLine(l, audio.currentTime - data.offset - l.words[0].s); markDirty(); renderLines();
          } }, "⏱ now"),
          h("button", { class: "small", title: "0.1 s earlier", onclick: () => { shiftLine(l, -0.1); markDirty(); renderLines(); } }, "−"),
          h("button", { class: "small", title: "0.1 s later", onclick: () => { shiftLine(l, 0.1); markDirty(); renderLines(); } }, "+"),
          h("button", { class: "small danger", title: "Delete line", onclick: () => { data.lines.splice(i, 1); markDirty(); renderLines(); } }, "✕")),
        l.words.some((w) => hasDevanagari(w.w)) ? h("div", { class: "roman" }, l.words.map((w) => w.r || "").join(" ")) : "");
      return row;
    }));
  }
  renderLines();

  async function save() {
    try {
      data = await PUT(`/api/songs/${song.id}/lyrics`, data);
      ls.set(data); renderLines(); dirty = false; btnSave.disabled = true; toast("Lyrics saved");
    } catch (e) { toast(e.message, true); }
  }

  let raf, lastActive = -1;
  const tick = () => {
    ls.update(audio.currentTime, song.duration);
    const i = ls.lineAt(audio.currentTime);
    if (i !== lastActive) {
      lines.querySelectorAll(".lrow.active").forEach((r) => r.classList.remove("active"));
      const r = lines.querySelector(`[data-i="${i}"]`);
      if (r) { r.classList.add("active"); if (!audio.paused) r.scrollIntoView({ block: "center", behavior: "smooth" }); }
      lastActive = i;
    }
    raf = requestAnimationFrame(tick);
  };
  tick();
  onLeave(() => { cancelAnimationFrame(raf); audio.pause(); if (dirty && confirm("Save your lyric changes?")) save(); });

  const paste = h("textarea", { placeholder: "Paste the correct lyrics here, one line per line (Hindi in Devanagari works best, e.g. copied from a lyrics website).\n\nमोह मोह के धागे\nतेरी उँगलियों से जा उलझे…" });
  const lang = h("select", {}, h("option", { value: "auto" }, "Detect language"), h("option", { value: "hi" }, "Hindi"), h("option", { value: "en" }, "English"));
  const engine = h("select", {}, h("option", { value: "local" }, "On this laptop (offline)"),
    song.azure_available ? h("option", { value: "azure" }, "Azure OpenAI") : null);
  const status = song.steps.lyrics;

  body.append(h("div", { class: "two" },
    h("div", {},
      stage,
      h("div", { style: "margin-top:10px" }, audio),
      h("div", { class: "row", style: "margin:10px 0" },
        h("span", { class: "hint" }, "Lyrics timing"), offset, offLabel, btnSave),
      h("p", { class: "hint" }, "Play the song and check the highlight. If ALL lyrics are early or late, move the timing slider. ",
        "To fix one line, press ", h("b", {}, "⏱ now"), " exactly when that line starts, or use − / +. You can also correct the words directly."),
      status === "running" || status === "pending" ? h("div", { class: "empty" }, "Listening to the song and writing out the lyrics… this page refreshes when done.")
        : data.lines.length ? lines : h("div", { class: "empty" }, "No lyrics yet."),
    ),
    h("div", {},
      h("div", { class: "panel" },
        h("h3", { style: "margin-top:0" }, "Paste the correct lyrics"),
        h("p", { class: "hint" }, "Speech recognition mishears some sung words. Paste the real lyrics and the app will time every word to the singing automatically."),
        paste,
        h("div", { class: "row", style: "margin-top:10px" }, h("button", { class: "primary", onclick: async (e) => {
          e.target.disabled = true;
          try { data = await POST(`/api/songs/${song.id}/lyrics/paste`, { text: paste.value }); offset.value = 0; ls.set(data); renderLines(); toast("Lyrics matched to the song ✓"); paste.value = ""; }
          catch (err) { toast(err.message, true); }
          e.target.disabled = false;
        } }, "Match these lyrics to the song"))),
      h("div", { class: "panel", style: "margin-top:16px" },
        h("h3", { style: "margin-top:0" }, "Listen again"),
        h("p", { class: "hint" }, "Re-run lyric recognition from the separated vocals. This replaces the current lyrics."),
        h("div", { class: "row" }, lang, engine,
          h("button", { disabled: song.steps.separate !== "done", onclick: async () => {
            await POST(`/api/songs/${song.id}/process`, { steps: ["lyrics"], language: lang.value, engine: engine.value });
            toast("Started…"); song.repoll();
          } }, "Re-listen"))))));
}

// ---------------------------------------------------------------- takes tab
async function takesTab(song, body) {
  if (!song.takes.length) {
    body.append(h("div", { class: "empty" }, "No recordings yet. ", h("a", { href: `#/song/${song.id}/sing` }, "Go sing!")));
  }
  const takes = h("div", { class: "takes" });
  for (const t of song.takes) takes.append(takeCard(song, t));
  const exports = h("div", { class: "exports" }, ...song.exports.map((x) =>
    h("a", { href: `/api/songs/${song.id}/media/export?name=${encodeURIComponent(x.name)}`, download: x.name },
      h("span", {}, (x.name.endsWith(".mp4") ? "🎬 " : "🎵 ") + x.name), h("span", { class: "hint" }, fmtSize(x.size)))));
  body.append(takes,
    h("div", { class: "panel", style: "margin-top:18px" },
      h("div", { class: "row" }, h("h3", { style: "margin:0" }, "Exported files"), h("div", { class: "spacer" }),
        h("button", { class: "small", onclick: () => POST(`/api/songs/${song.id}/open-folder`) }, "Open folder")),
      song.exports.length ? exports : h("p", { class: "hint" }, "Nothing exported yet.")));
}

function takeCard(song, t) {
  const prefs = JSON.parse(localStorage.getItem("mixPrefs") || '{"fx":"studio","voice_db":0,"music_db":-2}');
  const fx = h("select", {},
    h("option", { value: "raw" }, "Raw (untouched)"), h("option", { value: "clean" }, "Clean (EQ + compression)"),
    h("option", { value: "studio" }, "Studio (clean + light reverb)"), h("option", { value: "hall" }, "Hall (clean + bigger reverb)"));
  fx.value = prefs.fx;
  const vdb = h("input", { type: "range", min: -12, max: 12, step: 0.5, value: prefs.voice_db });
  const mdb = h("input", { type: "range", min: -24, max: 6, step: 0.5, value: prefs.music_db });
  const nudge = h("input", { type: "range", min: -300, max: 300, step: 5, value: t.nudge_ms || 0 });
  const lbl = (el, unit) => { const s = h("span"); const f = () => s.textContent = `${el.value > 0 ? "+" : ""}${el.value} ${unit}`; el.addEventListener("input", f); f(); return s; };
  const audio = h("audio", { controls: true, preload: "none" });
  const opts = () => ({ fx: fx.value, voice_db: +vdb.value, music_db: +mdb.value });
  const saveMix = () => localStorage.setItem("mixPrefs", JSON.stringify(opts()));
  [fx, vdb, mdb].forEach((el) => el.addEventListener("change", () => { saveMix(); stale(); }));
  nudge.addEventListener("change", async () => { await PATCH(`/api/songs/${song.id}/takes/${t.id}`, { nudge_ms: +nudge.value }); stale(); });
  const btnPrev = h("button", { onclick: makePreview }, "▶ Make preview");
  function stale() { btnPrev.textContent = "▶ Update preview"; btnPrev.classList.add("primary"); }
  async function makePreview() {
    btnPrev.disabled = true; btnPrev.textContent = "Mixing…";
    try {
      const r = await POST(`/api/songs/${song.id}/takes/${t.id}/preview`, { ...opts(), content: "mix" });
      audio.src = `/api/songs/${song.id}/media/take?name=${encodeURIComponent(r.name)}&v=${r.mtime}`;
      audio.play();
      btnPrev.textContent = "▶ Make preview"; btnPrev.classList.remove("primary");
    } catch (e) { toast(e.message, true); btnPrev.textContent = "▶ Make preview"; }
    btnPrev.disabled = false;
  }

  const what = h("select", {}, h("option", { value: "mix" }, "Her voice + music"), h("option", { value: "voice" }, "Her voice only"), h("option", { value: "music" }, "Music only (karaoke track)"));
  const as = h("select", {},
    h("option", { value: "video:lyrics" }, "MP4 video: lyrics on plain background"),
    song.has_video ? h("option", { value: "video:original" }, "MP4 video: original video + lyrics") : null,
    song.has_video ? h("option", { value: "video:original-clean" }, "MP4 video: original video, no added lyrics") : null,
    h("option", { value: "audio:mp3" }, "Audio: MP3 (320 kbps)"),
    h("option", { value: "audio:wav" }, "Audio: WAV (lossless, best quality)"));
  const credit = h("input", { placeholder: "Text in the corner of the video, e.g. 'Cover by Pihu'", value: localStorage.getItem("credit") || "" });
  credit.onchange = () => localStorage.setItem("credit", credit.value);
  const jobLine = h("div", { class: "hint" });
  const btnExport = h("button", { class: "primary", onclick: async () => {
    const [kind, bg] = as.value.split(":");
    const o = { ...opts(), kind, content: what.value, credit: credit.value, title: song.title };
    if (kind === "audio") o.fmt = bg;
    else { o.background = bg === "lyrics" ? "lyrics" : "original"; o.show_lyrics = bg !== "original-clean"; }
    btnExport.disabled = true;
    try {
      const { job_id } = await POST(`/api/songs/${song.id}/takes/${t.id}/export`, o);
      const poll = async () => {
        const j = await GET(`/api/jobs/${job_id}`);
        jobLine.textContent = `${j.message} ${Math.round(j.progress * 100)}%`;
        if (j.status === "done") { toast("Export ready ✓"); route(); }
        else if (j.status === "error") { toast(j.error, true); btnExport.disabled = false; }
        else setTimeout(poll, 700);
      };
      poll();
    } catch (e) { toast(e.message, true); btnExport.disabled = false; }
  } }, "Export");

  const created = new Date(t.created * 1000);
  return h("div", { class: "panel take" },
    h("div", { class: "head" },
      h("b", {}, t.name || created.toLocaleString([], { dateStyle: "medium", timeStyle: "short" })),
      h("span", { class: "hint" }, `${fmtTime(t.duration)} · from ${fmtTime(t.start_sec)} · peak ${t.peak_db} dB`),
      t.clipped ? h("span", { class: "chip error" }, "too loud in places") : null,
      h("span", { class: "chip " + (t.latency_source === "calibrated" ? "done" : "") }, `sync ${t.latency_ms} ms ${t.latency_source === "calibrated" ? "(calibrated)" : "(estimated)"}`),
      h("div", { class: "spacer" }),
      h("button", { class: "small ghost danger", onclick: async () => { if (confirm("Delete this recording?")) { await DEL(`/api/songs/${song.id}/takes/${t.id}`); route(); } } }, "Delete")),
    h("div", { class: "grid3" },
      h("label", { class: "field" }, "Voice sound", fx),
      h("label", { class: "field" }, h("span", {}, "Voice volume ", lbl(vdb, "dB")), vdb),
      h("label", { class: "field" }, h("span", {}, "Music volume ", lbl(mdb, "dB")), mdb)),
    h("label", { class: "field" }, h("span", {}, "Fine sync (if her voice sounds early or late): ", lbl(nudge, "ms"), "   (+ = voice later)"), nudge),
    h("div", { class: "row" }, btnPrev, h("div", { style: "flex:1" }, audio)),
    h("div", { class: "grid3", style: "align-items:end" },
      h("label", { class: "field" }, "What", what),
      h("label", { class: "field" }, "As", as),
      h("label", { class: "field" }, "Credit text (videos)", credit)),
    h("div", { class: "row" }, btnExport, jobLine));
}

// ---------------------------------------------------------------- settings dialog
const dlg = $("#dlg-settings");
$("#btn-settings").onclick = async () => {
  try {
    const d = await GET("/api/audio/devices");
    const fill = (sel, list, cur) => {
      sel.replaceChildren(h("option", { value: "" }, "Windows default (or Yeti if plugged in)"),
        ...list.map((x) => h("option", { value: x.name }, x.name + (x.default ? "  (default)" : ""))));
      sel.value = cur || "";
    };
    fill($("#set-input"), d.inputs, d.settings.input_device);
    fill($("#set-output"), d.outputs, d.settings.output_device);
    $("#set-exclusive").checked = !!d.settings.exclusive;
    $("#set-sr").value = String(d.settings.samplerate);
    $("#cal-result").textContent = d.settings.calibrated_latency_ms != null ? `Last calibration: ${d.settings.calibrated_latency_ms} ms` : "Not calibrated yet";
    dlg.showModal();
  } catch (e) { toast(e.message, true); }
};
const saveSettings = () => PUT("/api/settings", {
  input_device: $("#set-input").value || null, output_device: $("#set-output").value || null,
  exclusive: $("#set-exclusive").checked, samplerate: +$("#set-sr").value,
});
["#set-input", "#set-output", "#set-exclusive", "#set-sr"].forEach((s) => $(s).addEventListener("change", async () => {
  await saveSettings();
  if (live.status.mode === "monitor") { await POST("/api/audio/monitor", { on: false }); await POST("/api/audio/monitor", { on: true }); }
}));
$("#btn-test-mic").onclick = async () => {
  try {
    const on = live.status.mode !== "monitor";
    await POST("/api/audio/monitor", { on });
    $("#btn-test-mic").textContent = on ? "Stop test" : "Test mic";
  } catch (e) { toast(e.message, true); }
};
live.listeners.add((s) => { $("#set-meter").style.width = (s.mode === "monitor" ? Math.min(100, levelPct(s.level)) : 0) + "%"; });
$("#btn-calibrate").onclick = async () => {
  const b = $("#btn-calibrate");
  b.disabled = true; $("#cal-result").textContent = "Listening for clicks…";
  try {
    const r = await POST("/api/audio/calibrate");
    $("#cal-result").textContent = r.ok ? `✓ Delay measured: ${r.latency_ms} ms. Recordings will be lined up automatically.` : r.message;
  } catch (e) { $("#cal-result").textContent = e.message; }
  b.disabled = false; $("#btn-test-mic").textContent = "Test mic";
};
dlg.addEventListener("close", () => { if (live.status.mode === "monitor") POST("/api/audio/monitor", { on: false }); $("#btn-test-mic").textContent = "Test mic"; });

route();
