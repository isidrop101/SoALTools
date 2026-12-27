"use strict";
// Music and sounds: the player, the list, and who makes which sound.
// The names and links come from tools/gamedata/gamesounds.py; the audio is made by viewer/serve.py when it is asked for.

// ---------------------------------------------------------------- bgm player
// The score is MusyX sequences, rendered to WAV per song by serve.py
// (tools/gamedata/musyx.py) with the loop points and the sequence end in the
// X-Bgm-Meta header.  Playback is Web Audio, not <audio>: a looping song has to
// loop on [loopStart, loopEnd), and a boss score is a chain of songs that must
// start sample-accurately at the previous song's sequence end while that song's
// release tail keeps ringing -- which is what the game does.
//
// The chaining is the game's own rule: a posted
// list plays entry 0 once, then cycles entries 1..n-1; a one-entry list cycles
// its one song.  Posting a multi-entry list stops the old song at once
// (sndSeqStop); posting a one-entry list fades it out over 500 ms first.
const BGMP = {
  ctx: null, out: null,
  live: [],               // {src, gain} still sounding (tails included)
  cache: new Map(),       // "bank.song" -> Promise<{buffer, meta}>
  cue: null,              // the list being served, see bgmPost
  paint: null,            // redraws the open pane's player, if one is open
  ticker: 0,
};

function bgmCtx() {
  if (!BGMP.ctx) {
    // the renders are 32 kHz, the DSP's rate; a 32 kHz context keeps loop points
    // exact instead of resampled
    try { BGMP.ctx = new AudioContext({ sampleRate: 32000 }); }
    catch (e) { BGMP.ctx = new AudioContext(); }
    BGMP.out = BGMP.ctx.createGain();
    BGMP.out.connect(BGMP.ctx.destination);
  }
  if (BGMP.ctx.state === "suspended") BGMP.ctx.resume();
  return BGMP.ctx;
}

function bgmLoad(bank, song) {
  const k = `${bank}.${song}`;
  if (!BGMP.cache.has(k)) {
    const p = (async () => {
      const r = await fetch(`/api/bgm?bank=${bank}&song=${song}&v=${APIV}`);
      if (!r.ok) throw new Error(`render failed: ${r.status} ${r.statusText}`);
      const meta = JSON.parse(r.headers.get("X-Bgm-Meta") || "{}");
      const buffer = await bgmCtx().decodeAudioData(await r.arrayBuffer());
      return { buffer, meta };
    })();
    p.catch(() => BGMP.cache.delete(k));
    BGMP.cache.set(k, p);
    // decoded buffers are big (a 3-minute song is ~45 MB of float); keep the
    // playing bank and a few others
    const bankOf = (key) => key.split(".")[0];
    for (const key of BGMP.cache.keys()) {
      if (BGMP.cache.size <= 24) break;
      if (bankOf(key) !== bank && (!BGMP.cue || bankOf(key) !== BGMP.cue.bank))
        BGMP.cache.delete(key);
    }
  }
  return BGMP.cache.get(k);
}

function bgmSilence(fade) {
  const ctx = BGMP.ctx;
  if (!ctx) return;
  const t = ctx.currentTime;
  for (const { src, gain } of BGMP.live) {
    gain.gain.setValueAtTime(gain.gain.value, t);
    gain.gain.linearRampToValueAtTime(0, t + fade);
    try { src.stop(t + fade + 0.02); } catch (e) { /* not started yet */ }
  }
  BGMP.live = [];
}

// one thing sounds at a time: a streamed track's <audio> (kept here even once its
// pane is replaced -- a detached element plays on) or the BGM player
let AUDIO_NOW = null;
function audioStop() {
  const a = AUDIO_NOW;
  AUDIO_NOW = null;
  if (a) a.pause();
}

function stopAll() {
  audioStop();
  bgmStop();
}

function bgmPaint() {
  if (BGMP.paint) BGMP.paint();
  dockPaint();
}

function bgmStop() {
  BGMP.cue = null;
  bgmSilence(0.02);
  bgmPaint();
}

// post a list of song indices of `bank`; `once` for a sound effect, which does not start again
function bgmPost(bank, list, what, once) {
  const ctx = bgmCtx();
  audioStop();
  const was = BGMP.cue;
  const fade = list.length === 1 && was ? 0.5 : 0.02;
  bgmSilence(fade);
  const c = BGMP.cue = {
    bank, list, what, once, cursor: 0, playing: null, error: null,
    nextAt: ctx.currentTime + (fade > 0.1 ? fade : 0.05),
  };
  bgmPump(c);
  if (!BGMP.ticker) {
    BGMP.ticker = setInterval(() => {
      if (!BGMP.cue) { clearInterval(BGMP.ticker); BGMP.ticker = 0; }
      bgmPaint();
    }, 250);
  }
  bgmPaint();
}

async function bgmPump(c) {
  const ctx = BGMP.ctx;
  while (BGMP.cue === c) {
    const song = c.list[c.cursor];
    let item;
    try {
      c.loading = song;
      bgmPaint();
      item = await bgmLoad(c.bank, song);
    } catch (e) {
      c.error = String(e.message || e);
      bgmPaint();
      return;
    }
    if (BGMP.cue !== c) return;
    c.loading = null;
    const { buffer, meta } = item;
    const rate = meta.rate || 32000;
    // a render that came back late starts as soon as it can
    const when = Math.max(c.nextAt, ctx.currentTime + 0.03);
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    if (meta.loop) {
      src.loop = true;
      src.loopStart = meta.loop[0] / rate;
      src.loopEnd = meta.loop[1] / rate;
    }
    const gain = ctx.createGain();
    src.connect(gain).connect(BGMP.out);
    src.start(when);
    const entry = { src, gain };
    BGMP.live.push(entry);
    src.onended = () => { BGMP.live = BGMP.live.filter((x) => x !== entry); };
    c.playing = { song, when, meta, index: c.cursor };
    bgmPaint();
    c.silent = !!meta.silent;
    if (meta.loop) return;              // a looping sequence never ends
    if (c.once) {
      src.addEventListener("ended", () => { if (BGMP.cue === c) { BGMP.cue = null; bgmPaint(); } });
      return;
    }
    c.nextAt = when + meta.end / rate;
    c.cursor += 1;
    if (c.cursor >= c.list.length) c.cursor = c.list.length === 1 ? 0 : 1;
    bgmLoad(c.bank, c.list[c.cursor]).catch(() => {});   // render ahead
    // wake shortly before the hand-over and schedule it exactly
    while (BGMP.cue === c && ctx.currentTime < c.nextAt - 1.0)
      await new Promise((r) => setTimeout(r, Math.min(500,
        Math.max(20, (c.nextAt - 1.0 - ctx.currentTime) * 1000))));
  }
}

const fmtT = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const hex4 = (n) => "0x" + n.toString(16).toUpperCase().padStart(4, "0");

// what a song of a cue bank is for, from the lists
function cueRoles(cues, song) {
  const out = [];
  for (const [state, list] of Object.entries(cues.states))
    if (list.includes(song)) out.push(`${state} · phrase ${list.indexOf(song) + 1}/${list.length}`);
  for (const [k, list] of Object.entries(cues.start))
    if (list[0] === song) out.push(`opening into ${k}`);
  for (const [k, list] of Object.entries(cues.change))
    if (list[0] === song) out.push(`transition ${k.replace(">", " → ")}`);
  return out;
}

function bgmNow() {
  const c = BGMP.cue;
  if (!c || !c.playing || !BGMP.ctx) return null;
  const { when, meta, song } = c.playing;
  const rate = meta.rate || 32000;
  let t = BGMP.ctx.currentTime - when;
  if (t < 0) return { song, t: 0, meta, pending: true };
  if (meta.loop && t * rate >= meta.loop[1]) {
    const a = meta.loop[0] / rate, len = (meta.loop[1] - meta.loop[0]) / rate;
    t = a + ((t - a) % len);
  }
  return { song, t, meta };
}


// ------------------------------------------------------------------ names and links
async function soundIndex() {
  if (INDEX.sound) return;
  const [s, lengths] = await Promise.all([load("sound.json"), load("lengths.json").catch(() => null)]);
  s.track = new Map(s.tracks.map((t) => [t.name, t]));
  s.song = new Map(s.bgm.map((b) => [b.name, b]));
  s.lengths = lengths;                       // only after `build.py lengths`
  INDEX.sound = s;
}

// "m0235" and "141" are whole files, "b7000000_50" one sound of a bank, "m0401.3" a phrase of a boss's music
const splitSound = (name) => { const m = /^(.*?)[_.](\w+)$/.exec(name); return m ? [m[1], m[2]] : [name, null]; };
const soundLength = (name) => {
  const s = INDEX.sound;
  return s.track.has(name) ? s.track.get(name).seconds : s.lengths && name in s.lengths ? s.lengths[name] : null;
};
const soundIsEmpty = (name) => soundLength(name) === 0;

function soundInfo(name) {
  const [bank, n] = splitSound(name);
  const typed = LABELS && LABELS["sound/" + name], own = typed && !/^\?+$/.test(typed) ? typed : "";      // "???" is no name
  const info = INDEX.sound.sounds[name] || INDEX.sound.sounds[bank] || { title: name, basis: "guess", uses: [], places: [], events: [] };
  if (own) return { ...info, title: own, basis: "given" };
  if (name.includes(".")) {
    const whole = soundInfo(bank);
    return { ...info, title: n === "cues" ? whole.title : `${whole.title}, phrase ${+n + 1}`, basis: whole.basis };
  }
  return info;
}
const BASIS = { given: ["Named by hand", "Someone listened to it, or it is on the soundtrack."],
                code: ["From the game's code", "The game's own tables say who or what plays it."],
                scene: ["From where it plays", "Named after the scene or the place whose script plays it."],
                guess: ["A guess", "Nothing in the game names it. Listen and type a better name above."] };

function playSound(name) {
  const [bank, n] = splitSound(name);
  BGMP.name = name;
  if (INDEX.sound.track.has(name)) {
    bgmStop();
    audioStop();
    const a = AUDIO_NOW = new Audio(`/api/sound?name=${enc(name)}&v=${APIV}`);
    a.onended = a.onerror = () => { if (AUDIO_NOW === a) { AUDIO_NOW = null; dockPaint(); } };
    a.ontimeupdate = dockPaint;
    a.play().catch(() => {});
    dockPaint();
  } else if (n === "cues") {
    const [k, list] = Object.entries(INDEX.sound.song.get(bank).cues.start)[0];
    bgmPost(bank, list, k);
  } else bgmPost(bank, [Number(n || 0)], "song", !bank.startsWith("m0"));
}

function dockPaint() {
  const c = BGMP.cue, on = !!(c || AUDIO_NOW);
  $("#dock").hidden = !on;
  if (!on) return;
  const name = c && c.what !== "song" ? `${c.bank}.cues` : BGMP.name;
  const a = $("#dockname");
  a.textContent = soundInfo(name).title;
  a.href = `#sound/all/${enc(name)}`;
  const now = c && bgmNow();
  $("#docktime").textContent = c && c.error ? "Could not be played" : c && c.silent ? "Empty on the disc" : c && !now ? "Preparing"
    : now ? fmtT(now.t) : fmtT(AUDIO_NOW.currentTime);
}

function playButton(name, big) {
  const b = el("button", big ? "playbtn playbig" : "playbtn", "Play");
  b.setAttribute("aria-label", "Play " + soundInfo(name).title);
  b.onclick = (e) => { e.stopPropagation(); playSound(name); };
  return b;
}

// [[what for, sound]] as rows with a play button
function soundTable(pairs) {
  const box = el("div", "soundlist");
  let left = 0;
  for (const [does, name] of pairs) {
    if (soundIsEmpty(name)) { left++; continue; }
    box.append(playButton(name), el("span", "does", does[0].toUpperCase() + does.slice(1)), link(name, `sound/all/${enc(name)}`, "addr"));
  }
  const d = el("div");
  d.append(box);
  if (left) d.append(el("p", "note", `${left} more ${left === 1 ? "is" : "are"} empty on the disc.`));
  return d;
}

// ------------------------------------------------------------------ the list
const SGROUPS = [
  ["music", "Music", (n) => /^m0/.test(n)],
  ["battle", "Fighters", (n, s) => s.uses.length > 0],
  ["moves", "Spells and special moves", (n) => /^(ko|b702)/.test(n)],
  ["crew", "Crew attacks", (n) => /^cr/.test(n)],
  ["party", "Party's spoken lines", (n) => /^\d/.test(n)],
  ["voices", "Voices in fights", (n) => /^stv/.test(n)],
  ["noises", "Battle noises", (n) => /^b7000000/.test(n)],
  ["scenes", "Story scenes", (n) => /^e6/.test(n)],
  ["places", "Places", (n) => /^(m5|k8)/.test(n)],
  ["ships", "Ship battles", (n) => /^f/.test(n)],
  ["menus", "Menus and common", (n) => /^s1/.test(n)],
  ["all", "Everything", () => true],
];

function soundNames() {
  if (INDEX.soundNames) return INDEX.soundNames;
  const out = [];
  for (const name of Object.keys(INDEX.sound.sounds)) {
    const b = INDEX.sound.song.get(name);
    if (!b || b.songs.length === 1) { out.push(name); continue; }
    if (b.cues) out.push(`${name}.cues`);
    b.songs.forEach((_, i) => out.push(`${name}.${i}`));
  }
  return INDEX.soundNames = out;
}
const soundGroup = (key) => SGROUPS.find(([k]) => k === key) || SGROUPS[0];
const usedBy = (s) => [...new Set(s.uses.map((u) => u.who))];

const SOUND = {
  textKeys: true,
  async nav() {
    await soundIndex();
    navList(SGROUPS.map(([k, label, test]) => ({ label, hash: `sound/${k}`, on: KEY === k,
      right: soundNames().filter((n) => test(n, soundInfo(n)) && !soundIsEmpty(n)).length })));
  },
  async open() {
    await Promise.all([soundIndex(), enemyIndex()]);
    const [key, label, test] = soundGroup(KEY);
    KEY = key;
    DATA = soundNames().filter((n) => test(n, soundInfo(n)));
    head(label, key === "music" ? "The first play of a song takes a few seconds." : "");
    const where = (s) => (s.uses.length ? usedBy(s) : [...new Set(s.places.map((p) => p.name).filter(Boolean))]).join(", ");
    GRID = {
      cols: [{ name: "", cls: "play", sort: () => 0 }, { name: "name", cls: "name first" }, { name: "used by or in", cls: "name" },
             { name: "name comes from", cls: "name quiet" }, { name: "seconds" }, { name: "file", cls: "addr" }],
      rows: DATA,
      key: (n) => n,
      link: (n) => `sound/${KEY}/${enc(n)}`,
      search: (n) => { const s = soundInfo(n); return `${n} ${s.title} ${where(s)} ${s.uses.map((u) => u.does).join(" ")} ${s.events.join(" ")} ${s.why || ""}`; },
      hide: INDEX.sound.lengths ? soundIsEmpty : null, hideText: "Leave out empty sounds",
      cell: (n, i) => {
        const s = soundInfo(n);
        return i === 0 ? playButton(n) : i === 1 ? s.title : i === 2 ? where(s) : i === 3 ? BASIS[s.basis][0]
          : i === 4 ? (soundLength(n) == null ? "" : soundLength(n)) : n;
      },
    };
  },
  detail(id) {
    const name = String(id), [bank, n] = splitSound(name);
    if (!soundNames().includes(name)) return null;
    const s = soundInfo(name), d = document.createDocumentFragment();
    const title = el("h3", "", s.title);
    d.append(title, el("div", "sub", name));
    const b = INDEX.sound.song.get(bank);
    if (n === "cues") {
      const ui = el("div", "bgm");
      ui.append(el("p", "note", "A boss's music is made of phrases, and the game changes them as the fight turns. Play it the way the game does:"));
      cuePane(ui, b);
      d.append(ui);
    } else {
      const bar = el("div", "player"), secs = soundLength(name);
      bar.append(playButton(name, true));
      if (secs === 0) bar.append(el("span", "note", "Empty: the disc has a place for it but no sound in it."));
      else if (secs) bar.append(el("span", "note", `${secs} seconds`));
      d.append(bar);
    }
    d.append(labelBox("sound/" + name, () => { renderGrid(); title.textContent = soundInfo(name).title; }));
    const why = el("p", "");
    why.append(el("span", "basis " + s.basis, BASIS[s.basis][0]), " ", s.why ? `${s.why[0].toUpperCase()}${s.why.slice(1)}.` : BASIS[s.basis][1]);
    d.append(why);
    if (b && b.cues && n !== "cues") {
      const roles = cueRoles(b.cues, Number(n));
      if (roles.length) d.append(el("p", "note", "When it plays: " + roles.join("; ")));
      d.append(link("Play the whole fight's music", `sound/music/${bank}.cues`));
    }

    if (s.uses.length) {
      const by = new Map();
      for (const u of s.uses) {
        const at = by.get(u.who) || by.set(u.who, { ids: new Set(), does: new Set() }).get(u.who);
        if (u.id !== null) at.ids.add(u.id);
        at.does.add(u.does);
      }
      d.append(el("h4", "", by.size === 1 ? "Used by" : `Used by ${by.size} fighters`));
      const dl = el("dl");
      for (const [who, u] of by) {
        const dt = el("dt"), e = u.ids.size ? enemyByNumber([...u.ids][0]) : null;
        dt.append(e ? link(who, `enemies/all/${enc(e.file)}:${e.offset}`) : who);
        dl.append(dt, el("dd", "", [...u.does].join(", ") + (u.ids.size > 1 ? ` (${u.ids.size} versions)` : "")));
      }
      d.append(dl);
    }
    if (s.places.length) {
      d.append(el("h4", "", "Loaded in"));
      const box = el("div", "xrefs"), seen = new Map();
      for (const p of s.places) seen.set(p.area, [...(seen.get(p.area) || []), p.event].filter(Boolean));
      for (const [area, events] of seen) {
        const x = el("span");
        x.append(mapLink(area), events.length ? ` event ${events.join(", ")}` : "");
        box.append(x);
      }
      d.append(box);
    }
    if (s.events.length) d.append(el("h4", "", "In the story"), el("p", "", s.events.join("; ")));
    const t = INDEX.sound.track.get(name), files = t ? t.files : [`${bank}.info`, `${bank}.samp`];
    d.append(more("Files", el("p", "note", files.map((f) => `sound/${f}`).join(", ") + (t ? `. ${t.rate} Hz, ${t.channels === 2 ? "stereo" : "mono"}.`
      : ". Notes and instruments, played by a copy of the game's sequencer without its reverb, so it can differ a little from the game."))));
    return d;
  },
};

function bgmButton(text, onclick, on, disabled) {
  const bt = button(text, onclick, disabled);
  bt.classList.toggle("on", !!on);
  return bt;
}

function cuePane(ui, b) {
  const cues = b.cues;
  const states = Object.keys(cues.states);
  const bar = el("div", "bgmbar"), sw = el("div", "bgmbar"), status = el("div", "bgmstatus");
  const lists = el("div", "cuelists"), pre = el("div", "note");
  ui.append(el("h4", "", "Start the battle"), bar, el("h4", "", "The battle turns"), sw,
            status, lists, pre, el("p", "note", INDEX.sound.cue_rules));
  // every song of the bank is rendered ahead, so a switch never waits
  let ready = 0;
  const all = b.songs.map((_, i) => i);
  (async () => {
    for (const i of all) {
      try { await bgmLoad(b.name, i); } catch (e) { pre.textContent = String(e); return; }
      ready += 1;
      if (pre.isConnected)
        pre.textContent = ready === all.length ? "All phrases are ready."
                                               : `Getting the phrases ready: ${ready} of ${all.length}`;
    }
  })();
  const mine = () => BGMP.cue && BGMP.cue.bank === b.name && BGMP.cue.what !== "song";
  const paint = () => {
    // the pane is built detached and attached by route(); only a pane that was
    // on screen and has since been replaced is stale
    if (!bar.isConnected) {
      if (shown && BGMP.paint === paint) BGMP.paint = null;
      return;
    }
    shown = true;
    const c = mine() ? BGMP.cue : null;
    bar.textContent = "";
    for (const [k, list] of Object.entries(cues.start))
      bar.append(bgmButton(`Start with ${k}`, () => bgmPost(b.name, list, k)));
    bar.append(bgmButton("Stop", bgmStop, false, !c));
    sw.textContent = "";
    for (const st of states) {
      const key = c ? `${c.what}>${st}` : null;
      const list = key && cues.change[key];
      sw.append(bgmButton(st, () => bgmPost(b.name, list, st), c && c.what === st,
                          !c || c.what === st || !list));
    }
    const now = c && bgmNow();
    status.textContent = !c ? "Not playing"
      : c.error ? c.error
      : !now ? "Preparing"
      : `${c.what}, phrase ${now.song} ${fmtT(now.t)}`
        + ` / ${fmtT(now.meta.end / now.meta.rate)}`;
    lists.textContent = "";
    if (c) {
      const row = el("div", "cuelist");
      c.list.forEach((sg, i) => {
        const cell = el("span", (c.playing && c.playing.index === i ? "on " : "")
                               + (i === 0 ? "first" : ""), String(sg));
        cell.title = cueRoles(cues, sg).join("; ");
        row.append(cell);
        if (i === 0 && c.list.length > 1) row.append(el("span", "arrow", "→"));
      });
      if (c.list.length > 1) row.append(el("span", "arrow", "↺ 1…"));
      lists.append(el("div", "note", "The first phrase plays once, then the others go round."), row);
    }
  };
  let shown = false;
  BGMP.paint = paint;
  requestAnimationFrame(paint);
}

