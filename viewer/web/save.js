"use strict";
// `save` mode: the save editor (saveedit) as two views -- `edit` and `diff` -- over the
// /api/save/* routes (viewer/saveapi.py).  Presentation only: every name, offset, check and
// byte lives in tools/gamedata/saveedit*.py; this file renders the JSON and sends back
// "key=value" assignments, the same strings `saveedit.py set` takes.
//
// Loaded BEFORE app.js, which merges SAVEVIEWS into VIEWS/MODES.  Uses its globals ($, el,
// link, button, head, GRID, KEY, DATA ...) only inside functions, i.e. after app.js ran.

const SV = {
  locs: null,        // /api/save/roots
  lists: {},         // location id -> [save summaries]
  cat: null,         // /api/save/catalog
  cur: null,         // /api/save/show of the open save
  edits: new Map(),  // assignment key -> value string, ONLY where it differs from the save
  ctl: {},           // key -> {orig, input, msg, box}
  res: { errors: [], warnings: [], notes: [] },   // last /api/save/check
  checkTimer: 0, checkSeq: 0,
  inv: { block: "cur", filter: "", cat: -1, add: "" },
  armed: "",         // two-step confirm ("overwrite", or a nav ref that would drop edits)
  pendingNav: "",
  diffA: "", diffB: "",
  fl: { area: "", state: "all", q: "" },   // Chests tab: filters
  tab: (() => { try { return localStorage.getItem("svTab") || "chars"; } catch (e) { return "chars"; } })(),
  ctx: "",           // "flag:N" / "event:N" shown in the side pane
  pre: {},           // story preset picker state {part, addOnly, items, note}
  ofl: { show: "used", q: "", open: new Set() },   // All flags tab: filter, search, opened blocks
  col: new Set(["chests"]),   // Collectibles tab: open sections
  st: { q: "", state: "all", unnamed: false },   // Story tab: filters
  editsRef: "",      // the save the pending edits belong to
  keepEdits: false,  // the next open() keeps SV.edits (a preset was just queued)
  busy: false,
};

const svEnc = encodeURIComponent;
const svDirty = () => SV.edits.size > 0;

async function svGet(path) {
  const r = await fetch(path, { cache: "no-store" });
  const j = await r.json().catch(() => ({ ok: false, error: `${path}: ${r.status}` }));
  if (j.ok === false && j.error) throw new Error(j.error);
  return j;
}
// POST as JSON with the header the server insists on (a web page cannot send it without a preflight).
// A 4xx with {ok:false,error} throws; {ok:false,errors:[...]} is a validation result and is returned.
async function svPost(path, body) {
  const r = await fetch(path, { method: "POST", cache: "no-store",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({ ok: false, error: `${path}: ${r.status}` }));
  if (j.ok === false && j.error) throw new Error(j.error);
  return j;
}

async function svLoadLocs(force) {
  if (force || !SV.locs) {
    SV.locs = await svGet("/api/save/roots");
    SV.lists = {};
    await Promise.all(SV.locs.locations.filter((l) => l.exists && l.count).map(async (l) => {
      SV.lists[l.id] = (await svGet("/api/save/list?dir=" + svEnc(l.id))).saves;
    }));
  }
  if (!SV.cat) SV.cat = await svGet("/api/save/catalog");
}

const svAllSaves = () => Object.values(SV.lists).flat();
const svFind = (ref) => svAllSaves().find((s) => s.ref === ref);
const svTitle = (s) => s.error ? s.file
  : `${s.slot ? "#" + String(s.slot).padStart(2, "0") + " " : ""}${s.place} · Lv ${s.level} · ${s.play_time}`;

// ------------------------------------------------------------------ opening a file from this computer
const SV_CARD_MAX = 1 << 25;           // no memory card is larger

function svToB64(buf) {
  let s = "";
  const b = new Uint8Array(buf);
  for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode(...b.subarray(i, i + 0x8000));
  return btoa(s);
}

// Sends the files to the server's memory and hands each ref to `pick`, as if it had been clicked in the list.
async function svOpenFiles(files, pick) {
  const bad = [];
  const refs = [];
  for (const f of files) {
    try {
      if (f.size > SV_CARD_MAX) throw new Error(`${f.name} is too large to be a save`);
      refs.push((await svPost("/api/save/open", { name: f.name, data: svToB64(await f.arrayBuffer()) })).ref);
    } catch (e) { bad.push(e.message); }
  }
  if (refs.length) {
    await svLoadLocs(true);
    svStatus([]);
    for (const r of refs) pick(r);
    await VIEWS[VIEW].nav();
  }
  if (bad.length) svStatus(bad, "err");
}

function svOpenButton(pick, multiple) {
  const inp = el("input");
  inp.type = "file";
  inp.accept = ".gci";
  inp.multiple = !!multiple;
  inp.hidden = true;
  inp.onchange = () => { const l = [...inp.files]; inp.value = ""; svOpenFiles(l, pick); };
  const b = button(multiple ? "Open saves" : "Open a save", () => inp.click());
  b.classList.add("primary", "svopen");
  b.append(inp);
  inp.onclick = (e) => e.stopPropagation();
  return b;
}

// A save dropped anywhere on the two save pages is opened.
let svDropPick = null;
const svDropHere = (e) => (VIEW === "saveedit" || VIEW === "savediff") && svDropPick && [...e.dataTransfer.types].includes("Files");
document.addEventListener("dragover", (e) => { if (svDropHere(e)) { e.preventDefault(); document.body.classList.add("svdrag"); } });
document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) document.body.classList.remove("svdrag"); });
document.addEventListener("drop", (e) => {
  document.body.classList.remove("svdrag");
  if (!svDropHere(e)) return;
  e.preventDefault();
  const l = [...e.dataTransfer.files];
  svOpenFiles(VIEW === "saveedit" ? l.slice(0, 1) : l, svDropPick);
});

function svDownload(name, b64) {
  const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  const a = el("a");
  a.href = URL.createObjectURL(new Blob([bytes], { type: "application/octet-stream" }));
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
}

// ------------------------------------------------------------------ picker (the sidebar)
function svNav(opts) {            // opts: {on(ref)->bool, pick(ref), extra(li, save)}
  const ul = $("#nav");
  ul.textContent = "";
  const f = $("#navfilter").value.trim().toLowerCase();
  const top = el("li", "group svtop");
  const rf = el("a", "", "refresh");
  rf.href = "#";
  rf.onclick = async (e) => { e.preventDefault(); await svLoadLocs(true); svNav(opts); };
  top.append(el("span", "", "saves"), rf);
  svDropPick = opts.pick;
  const open = el("li", "svopenrow");
  open.append(svOpenButton(opts.pick, VIEW === "savediff"));
  ul.append(open, top);
  if (!SV.locs) return;
  if (!SV.locs.locations.some((l) => l.count)) ul.append(el("li", "svempty", "none open"));
  for (const loc of SV.locs.locations) {
    const list = (SV.lists[loc.id] || []).filter((s) => !f
      || `${s.file} ${s.place || ""} ${(s.party || []).join(" ")} lv${s.level} #${s.slot}`.toLowerCase().includes(f));
    if (!loc.count) continue;
    const g = el("li", "group", `${loc.label}${loc.writable || loc.id === "open" ? "" : " · read-only"}`);
    g.title = loc.path;
    ul.append(g);
    if (!list.length) {
      ul.append(el("li", "svempty", "no match"));
      continue;
    }
    for (const s of list) {
      const li = el("li", "svrow" + (opts.on(s.ref) ? " on" : "") + (s.error || !s.checksum_ok ? " bad" : ""));
      li.title = `${loc.path ? loc.path + "/" : ""}${s.file}\n${s.error || (s.party || []).join(", ")}\nsaved ${s.saved || ""}`;
      li.append(el("span", "", s.error ? s.file : `${s.slot ? "#" + String(s.slot).padStart(2, "0") + " " : ""}${s.place}${s.ship ? " ⛵" : ""}`),
                el("span", "n", s.error ? "unreadable" : `Lv ${s.level}`));
      li.append(el("div", "subline",
        s.error ? s.error
        : `${s.edited ? "edited · " : ""}${s.slot ? "" : s.file.replace(/\.gci$/, "") + " · "}${s.play_time} · ${(s.party || []).join(", ")}`
          + (s.checksum_ok ? "" : " · BAD CHECKSUM")));
      li.onclick = () => opts.pick(s.ref);
      if (opts.extra) opts.extra(li, s);
      ul.append(li);
      if (opts.on(s.ref)) requestAnimationFrame(() => li.scrollIntoView({ block: "nearest" }));
    }
  }
}

// ------------------------------------------------------------------ helpers
const svRange = (fmt) => {
  const n = { B: 1, b: 1, H: 2, h: 2, I: 4, i: 4 }[fmt];
  if (!n) return null;
  const signed = fmt === fmt.toLowerCase();
  return signed ? [-(2 ** (8 * n - 1)), 2 ** (8 * n - 1) - 1] : [0, 2 ** (8 * n) - 1];
};
const svHex = (n, w = 4) => "0x" + n.toString(16).toUpperCase().padStart(w, "0");
const svCatItems = (cat) => (SV.cat.categories.find((c) => c.cat === cat) || { items: [] }).items;
const svItemName = (id) => {
  for (const c of SV.cat.categories) for (const it of c.items) if (it.id === id) return it.name;
  return "item#" + id;
};
const svSel = (id) => id === -1 ? "-1" : "#" + id;     // an item select's value for a global item id

const svErr = (text) => { const d = el("div", "svmsg some"); d.append(el("div", "err", text)); return d; };

function svAside(rec, extra) {
  SV.ctx = "";
  document.querySelectorAll(".svsel").forEach((n) => n.classList.remove("svsel"));
  const d = $("#detail");
  d.textContent = "";
  d.append(el("h3", "", rec ? rec.label : "Save editor"));
  if (!rec) { d.append(...svAboutNodes()); return; }
  d.append(el("div", "sub", `${rec.path} · +${svHex(rec.off)} · ${rec.fmt}`));
  d.append(el("h4", "", rec.proven ? "evidence" : "NOT PROVEN"));
  d.append(el("p", "note", rec.evidence));
  if (extra) d.append(extra);
}

function svAboutNodes() {
  const p = (x) => el("p", "note", x);
  return [
    p("A file you open is never changed: you download an edited copy of it."),
    p("Saves found in Dolphin's folder are listed too. For those, \"Save as\" writes a copy into its own folder, and \"Overwrite\" keeps a backup next to the original first."),
    p("Click a field, a flag or a step to see here what is known about it."),
    p("Level and EXP are two separate numbers in the save, so change both. To find what an event changes, save before and after it and use Compare two saves."),
  ];
}

// ------------------------------------------------------------------ edit-state bookkeeping
function svResetEdits() {
  SV.edits.clear();
  SV.ctl = {};
  SV.res = { errors: [], warnings: [], notes: [] };
  SV.armed = "";
  SV.pendingNav = "";
}

// Bind an input to an assignment key.  `get()` reads the control as the string the CLI takes;
// the key is only in SV.edits while it differs from `orig`.
function svBind(key, orig, input, get, box) {
  const msg = el("div", "svmsg");
  SV.ctl[key] = { orig, input, msg, box: box || input };
  if (SV.edits.has(key)) {          // rebuilt while pending (a preset, a re-render): show the pending value
    const v = SV.edits.get(key);
    if (input.type === "checkbox") input.checked = v === "1"; else input.value = v;
    (box || input).classList.add("modded");
  }
  const upd = () => {
    const v = get();
    const same = v === "" || v === orig || (v !== "" && !isNaN(Number(v)) && !isNaN(Number(orig)) && Number(v) === Number(orig));
    if (same) SV.edits.delete(key); else SV.edits.set(key, v);
    (box || input).classList.toggle("modded", !same);
    svChanged();
  };
  input.addEventListener("input", upd);
  input.addEventListener("change", upd);
  return msg;
}

function svChanged() {
  SV.armed = "";
  svBar();
  svPending();
  clearTimeout(SV.checkTimer);
  if (!SV.edits.size) { svPaint({ errors: [], warnings: [], notes: [] }); return; }
  SV.checkTimer = setTimeout(svCheck, 280);
}

async function svCheck() {
  if (!SV.cur || !SV.edits.size) return;
  const seq = ++SV.checkSeq;
  try {
    const j = await svPost("/api/save/check", { ref: SV.cur.ref, assigns: svAssigns() });
    if (seq === SV.checkSeq) svPaint(j);
  } catch (e) {
    if (seq === SV.checkSeq) svPaint({ errors: [{ key: "", error: e.message }], warnings: [], notes: [] });
  }
}

const svAssigns = () => [...SV.edits].map(([k, v]) => `${k}=${v}`);

// Show the server's verdict next to the field it is about; the rest in the strip at the top.
function svPaint(res) {
  SV.res = res;
  for (const c of Object.values(SV.ctl)) { c.msg.textContent = ""; c.msg.className = "svmsg"; c.box.classList.remove("bad"); }
  const put = (key, text, cls) => {
    const c = SV.ctl[key];
    if (!c) return false;
    if (cls === "err") c.box.classList.add("bad");
    c.msg.append(el("div", cls, text));
    c.msg.className = "svmsg some";
    return true;
  };
  for (const e of res.errors) if (!put(e.key, e.error, "err")) e.loose = true;
  for (const w of res.warnings) if (!put(w.key, w.warning, "warn")) w.loose = true;
  svBar();
  svPending();
}

function svPending() {
  const box = $("#svpending");
  if (!box) return;
  box.textContent = "";
  const n = SV.edits.size;
  box.className = "svpending" + (n ? " some" : "");
  box.append(el("b", "", n ? `${n} unsaved edit${n === 1 ? "" : "s"}` : "No edits"));
  const r = SV.res;
  if (r.errors.length) box.append(el("span", "err", ` · ${r.errors.length} error${r.errors.length === 1 ? "" : "s"} (nothing can be written until fixed)`));
  if (r.warnings.length) box.append(el("span", "warn", ` · ${r.warnings.length} warning${r.warnings.length === 1 ? "" : "s"}`));
  for (const e of r.errors.filter((x) => x.loose)) box.append(el("div", "err", `${e.key}: ${e.error}`));
  for (const w of r.warnings.filter((x) => x.loose)) box.append(el("div", "warn", `${w.key}: ${w.warning}`));
  for (const t of r.notes || []) box.append(el("div", "note", "note: " + t));
}

// ------------------------------------------------------------------ the save bar (#modbar)
function svOutLocations() {
  return (SV.locs ? SV.locs.locations : []).filter((l) => l.writable && (l.exists || l.id === SV.locs.out_root));
}

function svBar() {
  const bar = $("#modbar");
  if (!bar) return;
  bar.textContent = "";
  if (VIEW !== "saveedit") { bar.hidden = true; return; }
  bar.hidden = false;
  if (!SV.cur) { bar.append(el("span", "editn", "no save open")); return; }
  const n = SV.edits.size, bad = SV.res.errors.length;
  bar.append(el("span", "editn" + (n ? " some" : ""), n ? `${n} edit${n === 1 ? "" : "s"}` : "No edits"));
  if (SV.cur.root === "open") {
    const name = el("input", "note export");
    name.placeholder = SV.cur.file;
    name.title = "file name of the copy (empty: same name as the original)";
    name.value = SV.outName || "";
    name.oninput = () => { SV.outName = name.value.trim(); };
    const go = button("Download edited copy", () => svWrite("download"), SV.busy || !n || bad);
    go.classList.add("primary");
    bar.append(name, go, button("Discard edits", () => svReopen(), SV.busy || !n));
    return;
  }
  const sel = el("select", "svout");
  sel.title = "where \"Save as\" writes";
  for (const l of svOutLocations()) {
    const o = el("option", "", l.label);
    o.value = l.id;
    sel.append(o);
  }
  sel.value = SV.outDir || (SV.locs && SV.locs.out_root) || "";
  sel.onchange = () => { SV.outDir = sel.value; };
  const name = el("input", "note export");
  name.placeholder = SV.cur.file;
  name.title = "file name of the copy (empty: same name as the original)";
  name.value = SV.outName || "";
  name.oninput = () => { SV.outName = name.value.trim(); };
  const go = button("Save as", () => svWrite("saveas"), SV.busy || !n || bad);
  go.classList.add("primary");
  bar.append(sel, name, go);

  const ow = el("label", "svow");
  const cb = el("input");
  cb.type = "checkbox";
  cb.checked = !!SV.overwrite;
  cb.disabled = !SV.cur.writable;
  cb.onchange = () => { SV.overwrite = cb.checked; SV.armed = ""; svBar(); };
  ow.append(cb, el("span", "", SV.cur.writable ? " Overwrite the original (keeps a backup)" : " The original is read-only"));
  bar.append(ow);
  if (SV.overwrite && SV.cur.writable) {
    const armed = SV.armed === "overwrite";
    const b = button(armed ? "click again: overwrite " + SV.cur.file : "Overwrite", () => {
      if (SV.armed !== "overwrite") { SV.armed = "overwrite"; svBar(); return; }
      svWrite("overwrite");
    }, SV.busy || !n || bad);
    b.classList.add("danger");
    bar.append(b);
    if (SV.locs && SV.locs.dolphin_running && SV.cur.root === "card")
      bar.append(el("span", "err", "Dolphin is running: it rewrites the card when it saves or exits"));
  }
  bar.append(button("Discard edits", () => svReopen(), SV.busy || !n));
}

function svStatus(lines, cls) {
  const box = $("#modlog");
  box.hidden = !lines || !lines.length;
  box.className = cls || "";
  box.textContent = "";
  for (const l of lines || []) {
    const row = el("div");
    if (typeof l === "string") row.textContent = l; else row.append(...l);
    box.append(row);
  }
}

async function svWrite(mode) {
  if (SV.busy || !SV.cur) return;
  SV.busy = true;
  svBar();
  svStatus(["writing…"], "busy");
  const ref = SV.cur.ref;
  try {
    const body = { ref, assigns: svAssigns(), mode };
    if (mode !== "overwrite" && SV.outName) body.out_name = /\.gci$/.test(SV.outName) ? SV.outName : SV.outName.replace(/\.gci$/i, "") + ".gci";
    if (mode === "saveas") {
      body.out_dir = SV.outDir || undefined;
      body.replace = !!SV.replace;
    }
    const j = await svPost("/api/save/write", body);
    if (!j.ok) {
      svPaint({ errors: j.errors || [], warnings: j.warnings || [], notes: j.notes || [] });
      if (j.exists) {
        const again = el("a", "", "replace it (a .bak of the old copy is made first)");
        again.href = "#";
        again.onclick = (e) => { e.preventDefault(); SV.replace = true; svWrite("saveas"); };
        svStatus([["not written: ", ...(j.errors || []).map((e) => e.error), " — ", again]], "err");
      } else {
        svStatus(["not written: " + (j.errors || []).map((e) => `${e.key}: ${e.error}`).join("; ")], "err");
      }
      SV.busy = false;
      svBar();
      return;
    }
    SV.replace = false;
    if (mode === "download") svDownload(j.file, j.data);
    const lines = mode === "download" ? [`Downloaded ${j.file}. The file you opened was not changed.`]
      : [`wrote ${j.path}`, `checksum ${j.checksum} ${j.checksum_ok ? "ok" : "BAD"} · read back and verified`];
    if (j.backup) lines.push("backup of the previous file -> " + j.backup);
    for (const n of j.notes) lines.push("note: " + n);
    for (const w of j.warnings) lines.push(`warning: ${w.key}: ${w.warning}`);
    lines.push([...(mode === "download" ? [] : [link("open it", "saveedit/" + svEnc(j.ref)), " · "]),
                link("diff original ↔ result", "savediff/" + svEnc(ref) + "~" + svEnc(j.ref))]);
    if (mode === "saveas") lines.push("Copy it into the card folder (same name as the original) with Dolphin closed to load it in-game.");
    if (mode === "download") lines.push("To play it, import it with Dolphin's Memory Card Manager (delete the old save there first), or put it in the GCI folder in place of the old one, with the game closed.");
    SV.edits.clear();
    await svLoadLocs(true);
    SV.busy = false;
    if (mode === "overwrite") { SV.overwrite = false; await svReopen(); } else location.hash = "saveedit/" + svEnc(j.ref);
    svStatus(lines, "ok");
  } catch (e) {
    SV.busy = false;
    svStatus(["not written: " + e.message], "err");
    svBar();
  }
}

// re-read the open save from disk, dropping edits
async function svReopen() {
  SV.edits.clear();
  const keep = $("#modlog").textContent;
  await SAVEEDIT.open();
  await SAVEEDIT.nav();
  svBar();
  if (!keep) svStatus([]);
}

// ------------------------------------------------------------------ controls
function svField(label, rec, key, opts = {}) {
  // a labelled numeric input for one field record
  const orig = String(rec.v);
  const wrap = el("label", "svf" + (opts.cls ? " " + opts.cls : ""));
  wrap.append(el("span", "svl", label));
  const input = el("input");
  input.type = "number";
  const rg = svRange(rec.fmt);
  if (opts.min !== undefined) input.min = opts.min; else if (rg) input.min = rg[0];
  if (opts.max !== undefined) input.max = opts.max; else if (rg) input.max = rg[1];
  if (rec.kind === "float") input.step = "any";
  input.value = orig;
  input.title = `${rec.path} +${svHex(rec.off)}`;
  input.addEventListener("focus", () => svAside(rec));
  wrap.append(input);
  const msg = svBind(key || rec.path, orig, input, () => input.value.trim(), wrap);
  // an emptied box means "no edit": put the saved value back instead of leaving it blank
  input.addEventListener("blur", () => { if (input.value.trim() === "") { input.value = orig; input.dispatchEvent(new Event("input")); } });
  const f = el("div", "svfield");
  f.append(wrap, msg);
  return f;
}

function svSelect(label, rec, key, groups, opts = {}) {
  // groups: [{label|null, options:[[value,text]]}]; selects the record's current value
  const orig = opts.orig !== undefined ? opts.orig : String(rec.v);
  const wrap = el("label", "svf svsel");
  wrap.append(el("span", "svl", label));
  const sel = el("select");
  let have = false;
  for (const g of groups) {
    const par = g.label ? el("optgroup") : sel;
    if (g.label) par.label = g.label;
    for (const [v, t] of g.options) {
      const o = el("option", "", t);
      o.value = v;
      if (v === orig) have = true;
      par.append(o);
    }
    if (g.label) sel.append(par);
  }
  if (!have) {          // a raw value the table has no row for: keep it selectable so "unchanged" stays unchanged
    const o = el("option", "", `(raw ${rec.v})`);
    o.value = orig;
    sel.prepend(o);
  }
  sel.value = orig;
  sel.title = `${rec.path} +${svHex(rec.off)}`;
  sel.addEventListener("focus", () => svAside(rec));
  wrap.append(sel);
  const msg = svBind(key || rec.path, orig, sel, () => sel.value, wrap);
  const f = el("div", "svfield");
  f.append(wrap, msg);
  return f;
}

// equipment dropdown for one character, split into "can use" and "cannot use" (a warning, never refused)
function svEquip(ch, rec, cat, label) {
  const eq = SV.cat.equip;
  const ok = [], no = [];
  for (const it of svCatItems(cat)) {
    const who = eq[String(it.id)];
    const row = [svSel(it.id), `${it.name} [${it.id}]`];
    (!who || who.includes(ch.index) ? ok : no).push(row);
  }
  const groups = [{ label: null, options: [["-1", "(none)"]] },
                  { label: `${ch.name} can use`, options: ok }];
  if (no.length) groups.push({ label: `not usable by ${ch.name} (warning)`, options: no });
  return svSelect(label, rec, `${ch.key}.${rec.path.split(".")[1]}`, groups, { orig: svSel(rec.v) });
}

// ------------------------------------------------------------------ the edit view
function svCard(title, sub) {
  const c = el("section", "svcard");
  const h = el("h3", "", title);
  if (sub) h.append(el("span", "svsub", sub));
  c.append(h);
  return c;
}

function svCharCard(ch) {
  const F = ch.fields;
  const det = el("details", "svchar" + (ch.in_party ? " inparty" : "") + (ch.met ? "" : " unmet"));
  det.open = ch.in_party;
  const sm = el("summary");
  sm.append(el("b", "", ch.name),
            el("span", "svbadge" + (ch.in_party ? " on" : ""), ch.in_party ? "in party" : ch.met ? "met" : "not met yet"),
            el("span", "svsub", `Lv ${F.level.v} · EXP ${F.exp.v} · HP ${F.hp.v}/${F.hpmax.v} · MP ${F.mp.v}/${F.mpmax.v}`));
  det.append(sm);
  const body = el("div", "svbody");
  if (!ch.met) body.append(el("p", "svhint", `flag ${ch.flag_met} (met/recruited) is clear: the game treats ${ch.name} as not recruited yet, so these numbers are the default record until the story adds them.`));
  const row = (cls, ...kids) => { const r = el("div", "svrow2 " + cls); r.append(...kids); body.append(r); return r; };
  // "max": the game's own caps (PartySetExp: level 99, exp 99,999,999, hp 9999, mp 99, stats 999).
  // Fills the inputs like typing would, so it goes through the same check / unsaved-edit path.
  const maxBtn = el("button", "svmax", "max");
  maxBtn.type = "button";
  maxBtn.title = "level 99, EXP 99,999,999, HP/MP full at 9999/99, the 5 stats at 999 (magic and skills unchanged)";
  maxBtn.addEventListener("click", () => {
    const caps = [["level", 99], ["exp", 99999999], ["hpmax", 9999], ["hp", 9999], ["mpmax", 99], ["mp", 99],
                  ["power", 999], ["will", 999], ["vigor", 999], ["agile", 999], ["quick", 999]];
    for (const [k, v] of caps) {
      const c = F[k] && SV.ctl[F[k].path];
      if (!c) continue;
      c.input.value = String(v);
      c.input.dispatchEvent(new Event("input"));
    }
  });
  body.append(maxBtn);
  row("g4", svField("Level", F.level), svField("EXP", F.exp), svField("Spirit/turn", F.spirit_turn), svField("Spirit max", F.spirit_max));
  row("g4", svField("HP", F.hp), svField("HP max", F.hpmax), svField("MP", F.mp), svField("MP max", F.mpmax));
  row("g5", svField("Power", F.power), svField("Will", F.will), svField("Vigor", F.vigor), svField("Agile", F.agile), svField("Quick", F.quick));
  row("g3", svEquip(ch, F.weapon, 0, "Weapon"), svEquip(ch, F.armor, 1, "Armor"), svEquip(ch, F.accessory, 2, "Accessory"));
  const mg = el("details", "svmag");
  mg.append(el("summary", "", "magic levels / exp"));
  const t = el("div", "svmaggrid");
  for (const c of SV.cat.colours) {
    t.append(el("span", "svl col-" + c, c),
             svField("level", F["maglevel_" + c], null, { min: 0, max: 6 }),
             svField("exp", F["magexp_" + c]));
  }
  mg.append(t);
  body.append(mg);
  body.append(el("div", "svro", `skill/spell unlock bits (read-only, +${svHex(ch.unlock_off)}): ${ch.unlock}`));
  det.append(body);
  return det;
}

function svGameCard(d) {
  const c = svCard("Party, gold, Cupil");
  const cur = d.blocks.cur.fields;
  const row = el("div", "svrow2 g4");
  const chOpts = [["-1", "(empty)"], ...SV.cat.chars.map((x) => [String(x.index), x.name])];
  for (let k = 0; k < 4; k++)
    row.append(svSelect(`Party slot ${k + 1}`, cur["party" + k], null, [{ label: null, options: chOpts }]));
  c.append(row);
  const r2 = el("div", "svrow2 g4");
  r2.append(svField("Gold", cur.gold, "gold"));
  const cup = svCatItems(0).filter((it) => it.id >= 32 && it.id <= 47).map((it) => [String(it.id), `${it.name} [${it.id}]`]);
  r2.append(svSelect("Cupil form", cur.cupil_weapon, null, [{ label: null, options: cup }], { orig: String(cur.cupil_weapon.v) }),
            svField("Cupil fed", cur.cupil_fed), svField("Cupil level", cur.cupil_level));
  c.append(r2);
  c.append(el("div", "svro", `where it was saved: ${d.top.place.text} · area ${d.top.area.v} (sub ${d.top.area_sub.v}) · play time ${d.summary.play_time} · ${d.summary.saved}`));
  return c;
}

function svShipCard(d) {
  const c = svCard("Ship", d.ship.present ? d.ship.fields.id.text : "no ship yet");
  const S = d.ship.fields;
  const ids = [["-1", "(none)"], ...SV.cat.ships.map((n, i) => [String(i), `${n} [${i}]`])];
  const r1 = el("div", "svrow2 g3");
  r1.append(svSelect("Ship", S.id, "ship.id", [{ label: null, options: ids }]),
            svField("Ship level", S.level));
  const hp = svField("Ship HP (unproven)", S.hp, null, { cls: "unproven" });
  r1.append(hp);
  c.append(r1);
  const wopts = [{ label: null, options: [["-1", "(none)"], ...svCatItems(5).map((it) => [svSel(it.id), `${it.name} [${it.id}]`])] }];
  const popts = [{ label: null, options: [["-1", "(none)"], ...svCatItems(6).map((it) => [svSel(it.id), `${it.name} [${it.id}]`])] }];
  const r2 = el("div", "svrow2 g4");
  for (const k of ["weapon0", "weapon1", "weapon2", "weapon3"]) r2.append(svSelect(S[k].label, S[k], null, wopts, { orig: svSel(S[k].v) }));
  c.append(r2);
  const r3 = el("div", "svrow2 g4");
  r3.append(svSelect(S.special.label, S.special, null, wopts, { orig: svSel(S.special.v) }));
  for (const k of ["part0", "part1", "part2"]) r3.append(svSelect(S[k].label, S[k], null, popts, { orig: svSel(S[k].v) }));
  c.append(r3);
  if (!d.ship.present) c.append(el("p", "svhint", "No ship in this save yet (id -1). Choosing one only writes the ship record; the story flags that make the ship usable are separate."));
  return c;
}

// ---- inventory: one flat, searchable table over all eight category arrays
function svInvCard(d) {
  const c = svCard("Inventory", "item ids are global; count 0 removes");
  const bar = el("div", "svinvbar");
  const blocks = [["cur", "live"], ["saved", "second party"]];
  const seg = el("div", "seg");
  for (const [k, t] of blocks) {
    const n = d.blocks[k].inventory.reduce((a, x) => a + x.items.length, 0);
    const b = button(`${t} (${n})`, () => { SV.inv.block = k; draw(); });
    if (SV.inv.block === k) b.classList.add("on");
    seg.append(b);
  }
  const search = el("input");
  search.type = "search";
  search.placeholder = "search owned items";
  search.value = SV.inv.filter;
  search.oninput = () => { SV.inv.filter = search.value; drawRows(); };
  const catSel = el("select");
  catSel.append(Object.assign(el("option", "", "all categories"), { value: "-1" }));
  for (const cc of SV.cat.categories) catSel.append(Object.assign(el("option", "", cc.name.replace("_", " ")), { value: String(cc.cat) }));
  catSel.value = String(SV.inv.cat);
  catSel.onchange = () => { SV.inv.cat = +catSel.value; drawRows(); };
  bar.append(seg, search, catSel);
  c.append(bar);

  const tbl = el("table", "svtab");
  tbl.innerHTML = "<thead><tr><th>category</th><th>id</th><th>item</th><th>count</th><th></th></tr></thead>";
  const tb = el("tbody");
  tbl.append(tb);
  const wrap = el("div", "svtabwrap");
  wrap.append(tbl);
  c.append(wrap);

  // add: search the whole catalogue, click to add one
  const add = el("div", "svadd");
  const ai = el("input");
  ai.type = "search";
  ai.placeholder = "add an item: type a name (any category)";
  ai.value = SV.inv.add;
  const res = el("div", "svadds");
  const drawAdd = () => {
    SV.inv.add = ai.value;
    res.textContent = "";
    const q = ai.value.trim().toLowerCase();
    if (!q) return;
    const hits = [];
    for (const cc of SV.cat.categories)
      for (const it of cc.items) if (it.name.toLowerCase().includes(q) && hits.length < 24) hits.push([cc, it]);
    if (!hits.length) res.append(el("span", "svhint", "no item with that name"));
    for (const [cc, it] of hits) {
      const b = button(`${it.name}`, () => {
        bump(it.id);
      });
      b.title = `${cc.name} · id ${it.id}`;
      b.append(el("small", "", " " + cc.name.replace("_", " ")));
      res.append(b);
    }
  };
  ai.oninput = drawAdd;
  add.append(ai, res);
  c.append(add);

  const prefix = () => SV.inv.block === "saved" ? "saved.item." : "item.";
  const added = new Map();          // id -> name, for rows that are not in the save yet
  const owned = () => {
    const rows = [];
    for (const cc of d.blocks[SV.inv.block].inventory)
      for (const it of cc.items) rows.push({ cat: cc.name, id: it.id, name: it.name, count: it.count });
    const have = new Set(rows.map((r) => r.id));
    const catOf = (id) => (SV.cat.categories.find((x) => svCatItems(x.cat).some((i) => i.id === id)) || { name: "?" }).name;
    for (const k of SV.edits.keys()) {
      const m = /^(saved\.)?item\.#(\d+)$/.exec(k);
      if (m && (!!m[1] === (SV.inv.block === "saved")) && !have.has(+m[2]))
        rows.push({ cat: catOf(+m[2]), id: +m[2], name: svItemName(+m[2]), count: 0 });
    }
    for (const [id, name] of added) if (!rows.some((r) => r.id === id)) rows.push({ cat: "(new)", id, name, count: 0 });
    return rows;
  };
  const bump = (id) => {
    const key = prefix() + "#" + id;
    const cur = SV.edits.has(key) ? +SV.edits.get(key) : (d.blocks[SV.inv.block].inventory.flatMap((x) => x.items).find((i) => i.id === id) || { count: 0 }).count;
    SV.edits.set(key, String(Math.min(99, cur + 1)));
    added.set(id, svItemName(id));
    svChanged();
    drawRows();
    svCheck();
  };
  function drawRows() {
    tb.textContent = "";
    const q = SV.inv.filter.trim().toLowerCase();
    let n = 0;
    for (const r of owned()) {
      if (SV.inv.cat >= 0 && SV.cat.categories.find((x) => x.name === r.cat) && SV.cat.categories.find((x) => x.name === r.cat).cat !== SV.inv.cat) continue;
      if (q && !(`${r.name} ${r.id} ${r.cat}`).toLowerCase().includes(q)) continue;
      n++;
      const key = prefix() + "#" + r.id;
      const tr = el("tr");
      const input = el("input");
      input.type = "number"; input.min = 0; input.max = 99;
      input.value = SV.edits.has(key) ? SV.edits.get(key) : r.count;
      input.className = "svcount";
      const td = el("td");
      td.append(input);
      const msg = svBind(key, String(r.count), input, () => input.value.trim(), tr);
      SV.ctl[key].msg = msg;
      td.append(msg);
      const x = el("button", "svx", "✕");
      x.title = "remove (count 0)";
      x.onclick = () => { input.value = 0; input.dispatchEvent(new Event("input")); tr.classList.add("removed"); };
      tr.append(el("td", "dim", r.cat.replace("_", " ")), el("td", "dim", String(r.id)), el("td", "", r.name), td, el("td"));
      tr.lastChild.append(x);
      if (SV.edits.has(key)) tr.classList.add("modded");
      tr.classList.toggle("removed", SV.edits.get(key) === "0");
      tb.append(tr);
    }
    if (!n) tb.append(Object.assign(el("tr"), { innerHTML: '<td colspan="5" class="dim">nothing matches</td>' }));
    count.textContent = `${n} shown`;
  }
  const count = el("div", "svhint");
  c.append(count);
  function draw() {
    // block switch redraws the whole card in place
    const fresh = svInvCard(d);
    c.replaceWith(fresh);
    svPaint(SV.res);
  }
  drawRows();
  return c;
}

// ---- the raw / unproven section: read-only, with offsets
function svRawCard(d) {
  const c = svCard("Raw · unproven · not editable here", "read-only, shown with payload offsets");
  const un = [];
  const addRecs = (recs, who) => { for (const r of Object.values(recs)) if (!r.proven) un.push([who, r]); };
  for (const ch of d.chars) addRecs(ch.fields, ch.name);
  addRecs(d.blocks.cur.fields, "live block");
  addRecs(d.blocks.saved.fields, "second-party block");
  addRecs(d.ship.fields, "ship");
  const tbl = el("table", "svtab");
  tbl.innerHTML = "<thead><tr><th>whose</th><th>field</th><th>offset</th><th>fmt</th><th>value</th><th>why unproven</th></tr></thead>";
  const tb = el("tbody");
  for (const [who, r] of un) {
    const tr = el("tr");
    tr.append(el("td", "", who), el("td", "", r.path.split(".").slice(1).join(".") + (r.label && r.label !== "?" ? ` (${r.label})` : "")),
              el("td", "dim", svHex(r.off)), el("td", "dim", r.fmt), el("td", "", r.text), el("td", "dim wrap", r.evidence));
    tb.append(tr);
  }
  tbl.append(tb);
  const w1 = el("div", "svtabwrap");
  w1.append(tbl);
  const det = (title, ...kids) => { const x = el("details", "svdet"); x.append(el("summary", "", title), ...kids); c.append(x); return x; };
  det(`${un.length} unproven fields`, w1);

  const evt = d.events;
  const et = el("div", "svchips");
  for (const e of evt.nonzero) {
    const s = el("span", "svchip", `[${svHex(e.off, 3)}]=${svHex(e.v, 2)}`);
    s.title = `payload +${svHex(e.abs)}`;
    et.append(s);
  }
  det(`event block (script variables): ${evt.nonzero.length} of ${evt.size} bytes non-zero`, et);

  const un2 = el("div", "svro");
  un2.textContent = d.unnamed.length
    ? d.unnamed.map((u) => `+${svHex(u.off)}: ${u.hex}`).join("\n") : "every non-zero byte outside the flag and event blocks is named by the field map";
  det(`unnamed non-zero bytes: ${d.unnamed.length} run${d.unnamed.length === 1 ? "" : "s"}`, un2);

  const other = [];
  for (const r of Object.values(d.top)) other.push(`${r.label}: ${r.text}  (+${svHex(r.off)} ${r.fmt})`);
  for (const ch of d.chars) other.push(`${ch.name} MP growth: ${ch.fields.mp_grow.text}  (+${svHex(ch.fields.mp_grow.off)} f)`);
  det("named but not editable here (location, positions, MP growth)", Object.assign(el("div", "svro"), { textContent: other.join("\n") }));
  return c;
}

// ------------------------------------------------------------------ the flag tabs (Story, Chests, Other flags, Event bytes)
// Names, categories and statuses come from names/flags.tsv, chests from tables/chests.tsv (both via
// /api/save/catalog).  A tick box is the `flag.N=0|1` assignment `saveedit.py set` takes.
const SV_CAT_TITLES = {
  story: "Story beats", chest: "Chests", party: "Party members", location: "Place-specific (kept)",
  "world map": "World map / discoveries", minimap: "Minimap explored", "area-local": "Area-local slots (reused per area)",
  scene: "Cutscene / scene state", system: "System",
};

function svFlagBox(i, isSet) {
  const key = `flag.${i}`;
  const cb = el("input");
  cb.type = "checkbox";
  cb.checked = SV.edits.has(key) ? SV.edits.get(key) === "1" : isSet;
  const box = el("label", "svflag" + (SV.edits.has(key) ? " modded" : ""));
  box.append(cb);
  svBind(key, isSet ? "1" : "0", cb, () => (cb.checked ? "1" : "0"), box);
  return box;
}

// A row / chip that opens the flag's context in the side pane; the tick box inside keeps its own click.
function svClickable(node, kind, id) {
  const key = `${kind}:${id}`;
  node.classList.add("svclick");
  node.dataset.ctx = key;
  if (SV.ctx === key) node.classList.add("svsel");
  node.addEventListener("click", (e) => {
    if (e.target.closest("input, label, select, a, summary")) return;
    svFlagCtx(kind, id);
  });
  return node;
}

// The story, flag by flag: names/flags.tsv says what each means and which come before it, the scripts say where it is set.
const svLetter = (i, f) => (f && f.story_part) || (i < 600 ? "ABCDEFGHIJKL"[Math.floor(i / 50)] : "");
function svStoryCard(set, info, sf, openers) {
  const flags = [...new Set([...Object.keys(info).filter((k) => info[k].beat), ...Object.keys(sf).filter((k) => +k < 600 && +sf[k].n_set > 0)].map(Number))]
    .sort((a, b) => a - b).map((i) => ({ i, f: info[i] || {}, s: sf[i] || {} }));
  const main = flags.filter((x) => x.f.beat);
  const isOn = (i) => { const e = SV.edits.get(`flag.${i}`); return e === undefined ? set.has(i) : e === "1"; };
  const card = svCard("Story", `${main.filter((x) => set.has(x.i)).length} of ${main.length} steps done`);
  card.append(el("p", "svhint", "Each line is something that has happened. Tick it to make it so. A step usually needs earlier ones: the missing ones are listed, "
    + "and one click ticks them all. Click a line for the scripts and the dialogue around it."), svPresetBar());
  const bar = el("div", "svinvbar"), q = el("input"), state = el("select"), unnamed = el("input"), lab = el("label", "svchk");
  q.type = "search"; q.placeholder = "Filter the steps"; q.setAttribute("aria-label", "Filter the steps"); q.value = SV.st.q;
  for (const [v, x] of [["all", "Done and not done"], ["on", "Done"], ["off", "Not done"]]) state.append(Object.assign(el("option", "", x), { value: v }));
  state.setAttribute("aria-label", "Which steps"); state.value = SV.st.state;
  unnamed.type = "checkbox"; unnamed.checked = SV.st.unnamed;
  lab.append(unnamed, " Flags without a known meaning too");
  bar.append(q, state, lab);
  card.append(bar);
  const boxes = new Map(), needCells = [];
  const missing = (i, seen = new Set()) => {           // every earlier step that is off, first ones first
    for (const n of (info[i] || {}).needs || []) if (!isOn(n) && !seen.has(n)) { missing(n, seen); seen.add(n); }
    return [...seen];
  };
  const drawNeeds = () => {
    for (const [i, cell] of needCells) {
      cell.textContent = "";
      const lost = missing(i);
      if (!lost.length) continue;
      const names = lost.map((n) => `${n} ${(info[n] || {}).name || ""}`);
      const b = button(`Tick ${lost.length} earlier`, () => { for (const n of lost) { const cb = boxes.get(n); if (cb && !cb.checked) { cb.checked = true; cb.dispatchEvent(new Event("input")); } } });
      b.title = names.join("\n");
      cell.append(b);
    }
  };
  const parts = {};
  for (const x of flags) (parts[svLetter(x.i, x.f)] ||= []).push(x);
  const keys = Object.keys(parts).sort((a, b) => (a.length - b.length) || a.localeCompare(b));
  const reached = keys.filter((k) => k.length === 1 && parts[k].some((x) => x.f.beat && set.has(x.i)));
  const now = reached[reached.length - 1] || keys[0];
  const blocks = [];
  for (const k of keys) {
    const list = parts[k], steps = list.filter((x) => x.f.beat);
    const places = {};
    for (const x of list) { const a = (x.s.areas || "").split(" +")[0].split(",")[0]; if (a) places[a] = (places[a] || 0) + 1; }
    const top = Object.entries(places).sort((a, b) => b[1] - a[1]).map((x) => x[0]).filter((x) => !/stage/.test(x)).slice(0, 3).join(", ");
    const det = el("details", "svpart"), sum = el("summary"), t = el("table", "svtab svstory"), body = el("tbody");
    det.open = k === now;
    sum.append(el("b", "", k === "side" ? "Side quests" : k ? `Part ${k}` : "Other"), el("span", "svsub", top), el("span", "svcount", `${steps.filter((x) => set.has(x.i)).length} of ${steps.length}`));
    const rows = [];
    for (const { i, f, s } of list) {
      const tr = svClickable(el("tr"), "flag", i), box = svFlagBox(i, set.has(i)), what = el("td", "svwhat"), needs = el("td", "svneeds"), where = el("td", "svwhere");
      const cb = box.querySelector("input"), tick = el("td");
      boxes.set(i, cb);
      cb.setAttribute("aria-label", f.name || `flag ${i}`);
      cb.addEventListener("input", drawNeeds);
      tick.append(box);
      const first = (s.set_in || "").split(" ")[0];
      what.append(el("b", "", f.name || "Meaning not known"));
      if (f.meaning) what.append(el("div", "", f.meaning)); else if (!f.name && openers[first]) what.append(el("div", "", `The scene opens with: ${openers[first]}`));
      if (f.beat && !["scene", "step", "side quest"].includes(f.beat)) what.append(el("span", "svbadge", f.beat));
      where.append((s.areas || "").split(" +")[0].replace("event stage", "cutscene"));
      if (first) where.append(el("div", "", first));
      tr.append(tick, el("td", "svno", String(i)), what, needs, where);
      needCells.push([i, needs]);
      rows.push([tr, { i, f, hay: `${i} ${f.name || ""} ${f.meaning || ""} ${s.areas || ""} ${first}`.toLowerCase() }]);
      body.append(tr);
    }
    t.append(body);
    det.append(sum, t);
    card.append(det);
    blocks.push([det, rows, k]);
  }
  const filter = () => {
    SV.st = { q: q.value, state: state.value, unnamed: unnamed.checked };
    const words = q.value.trim().toLowerCase().split(/\s+/).filter(Boolean), narrow = words.length > 0;
    for (const [det, rows, k] of blocks) {
      let n = 0;
      for (const [tr, x] of rows) {
        const ok = (x.f.beat || unnamed.checked) && (state.value === "all" || isOn(x.i) === (state.value === "on")) && words.every((w) => x.hay.includes(w));
        tr.hidden = !ok;
        n += ok;
      }
      det.hidden = !n;
      if (narrow) det.open = n > 0; else if (det.dataset.narrow) det.open = k === now;
      if (narrow) det.dataset.narrow = "1"; else delete det.dataset.narrow;
    }
  };
  q.oninput = state.onchange = unnamed.onchange = filter;
  filter();
  drawNeeds();
  return { card, count: `${main.filter((x) => set.has(x.i)).length}/${main.length}` };
}

// The flag cards, one per tab: {story, chests, other, events}.  Names, categories and statuses come from
// names/flags.tsv, chests from tables/chests.tsv, story parts from tables/script_flags.tsv (all via
// /api/save/catalog; the opening lines are read from the disc mirror by the server).
function svFlagsCards(d) {
  const info = SV.cat.flag_info || {};
  const set = new Set(d.flags.set);
  const sf = SV.cat.script_flags || {}, openers = SV.cat.event_openers || {};
  const detIn = (c) => (title, open, ...kids) => { const x = el("details", "svdet"); x.open = open; x.append(el("summary", "", title), ...kids); c.append(x); return x; };
  const wrapT = (t) => { const w = el("div", "svtabwrap"); w.append(t); return w; };
  const out = {};

  // ---- story
  const story = svStoryCard(set, info, sf, openers);
  out.story = story.card;
  out.storyCount = story.count;

  // ---- chests
  const chests = SV.cat.chests || [];
  const ch = svCard("Collectibles", "chests, discoveries, Moonfish, Chams, crew, world map: each one's flag comes from the game code (tables/*.tsv)");
  ch.append(el("p", "svhint", "Tick boxes edit the flag only: ticking a chest marks it opened without giving the item, ticking a "
    + "discovery sets its flags and the found counter (event 0x33) together. Click a row for its context on the right."));
  const areas = [];
  for (const c of chests) if (!areas.includes(c.area)) areas.push(c.area);
  const opened = chests.filter((c) => set.has(+c.flag)).length;
  const bar = el("div", "svinvbar");
  const aSel = el("select");
  aSel.append(Object.assign(el("option", "", "all areas"), { value: "" }));
  for (const a of areas) {
    const n = chests.filter((c) => c.area === a);
    const o = n.filter((c) => set.has(+c.flag)).length;
    aSel.append(Object.assign(el("option", "", `${a} (${o}/${n.length})`), { value: a }));
  }
  aSel.value = SV.fl.area;
  const sSel = el("select");
  for (const [v, t] of [["all", "opened + not opened"], ["open", "opened"], ["closed", "not opened"]])
    sSel.append(Object.assign(el("option", "", t), { value: v }));
  sSel.value = SV.fl.state;
  const q = el("input");
  q.type = "search";
  q.placeholder = "search contents / area";
  q.value = SV.fl.q;
  bar.append(aSel, sSel, q);
  const tbl = el("table", "svtab");
  tbl.innerHTML = "<thead><tr><th>opened</th><th>#</th><th>flag</th><th>area</th><th>map</th><th>contents</th></tr></thead>";
  const tb = el("tbody");
  tbl.append(tb);
  const drawChests = () => {
    tb.textContent = "";
    const needle = SV.fl.q.toLowerCase();
    for (const c of chests) {
      const f = +c.flag, isSet = set.has(f);
      if (SV.fl.area && c.area !== SV.fl.area) continue;
      if (SV.fl.state === "open" && !isSet) continue;
      if (SV.fl.state === "closed" && isSet) continue;
      if (needle && !`${c.contents} ${c.area} ${c.area_jp}`.toLowerCase().includes(needle)) continue;
      const tr = svClickable(el("tr", isSet ? "" : "dimrow"), "flag", f);
      const td = el("td");
      td.append(svFlagBox(f, isSet));
      const map = el("td", "dim", `a${c.stage}${c.variants}`);
      map.title = `${c.area_jp} · pos ${c.x}, ${c.y}, ${c.z} · object ${c.obj_id}` + (c.also ? ` · also placed in ${c.also}` : "");
      tr.append(td, el("td", "dim", c.chest), el("td", "dim", String(f)), el("td", "", c.area), map, el("td", "", c.contents));
      tb.append(tr);
    }
  };
  aSel.onchange = () => { SV.fl.area = aSel.value; drawChests(); };
  sSel.onchange = () => { SV.fl.state = sSel.value; drawChests(); };
  q.oninput = () => { SV.fl.q = q.value; drawChests(); };
  drawChests();
  const cdet = detIn(ch);
  const chx = cdet(`Chests: ${opened} of ${chests.length} opened · flag 0x800 + chest number`, SV.col.has("chests"), bar, wrapT(tbl));
  chx.addEventListener("toggle", () => { if (chx.open) SV.col.add("chests"); else SV.col.delete("chests"); });

  // discoveries / Moonfish / Chams: one row per flag (a fish placed in several map variants is one fish)
  const group = (rows) => { const m = new Map(); for (const r of rows) { const f = +r.flag; if (!m.has(f)) m.set(f, []); m.get(f).push(r); } return m; };
  const simple = (key, title, head, rows, cells, note) => {
    const t = el("table", "svtab");
    t.innerHTML = `<thead><tr><th>${head[0]}</th>${head.slice(1).map((h) => `<th>${h}</th>`).join("")}</tr></thead>`;
    const b = el("tbody");
    let n = 0;
    for (const [f, rs] of rows) {
      const isSet = set.has(f);
      if (isSet) n++;
      const tr = svClickable(el("tr", isSet ? "" : "dimrow"), "flag", f);
      const td = el("td");
      td.append(svFlagBox(f, isSet));
      tr.append(td, ...cells(f, rs).map((c) => (Array.isArray(c) ? el("td", c[0], String(c[1])) : c)));
      b.append(tr);
    }
    t.append(b);
    const kids = [wrapT(t)];
    if (note) kids.unshift(el("p", "svhint", note));
    const x = cdet(`${title}: ${n} of ${rows.size}`, SV.col.has(key), ...kids);
    x.addEventListener("toggle", () => { if (x.open) SV.col.add(key); else SV.col.delete(key); });
    return n;
  };
  const disc = SV.cat.discoveries || [], fish = SV.cat.moonfish || [], chams = SV.cat.chams || [];
  const nDisc = svDiscSection(group(disc), set, cdet, new Map(d.events.nonzero.map((e) => [e.off, e.v])).get(0x33) || 0);
  const nFish = simple("fish", "Moonfish caught", ["caught", "flag", "where", "position"], group(fish),
    (f, rs) => [["dim", f], ["", [...new Set(rs.map((r) => r.area))].join(", ") + " · " + rs.map((r) => r.map).join(" ")],
                ["dim", `${rs[0].x}, ${rs[0].y}, ${rs[0].z}`]],
    "one moonfish placement record per spot (fldAct_moonfish): catching it sets its flag.");
  const nCham = simple("cham", "Chams", ["got", "#", "flag", "item", "where (script)"], group(chams),
    (f, rs) => [["dim", rs[0].number], ["dim", f], ["", rs[0].item],
                ["", [...new Set(rs.map((r) => `${r.area} (${r.script}:${r.scene})`))].join(", ")]],
    "flag 2560 + n (scptChamGet). Numbers 0, 3, 29, 31-33 have no script call site: given another way, or unused.");
  const crew = SV.cat.crew || [];
  const nCrew = svCrewSection(crew, set, cdet);
  const [wg, nW] = svWorldGrid(set);
  const wx = cdet(`World map explored: ${nW} of 168 cells`, SV.col.has("wmap"),
                  el("p", "svhint", "12 x 14 cells, flag 1312 + n (fld_map_world.c)."), wg);
  wx.addEventListener("toggle", () => { if (wx.open) SV.col.add("wmap"); else SV.col.delete("wmap"); });
  out.chests = ch;
  out.chestCount = `${opened + nDisc + nFish + nCham + nCrew}/${chests.length + group(disc).size + group(fish).size + group(chams).size + crew.length}`;

  // ---- every flag, by block (names/flag_blocks.tsv) -- minimaps as 16 x 16 grids (tables/minimaps.tsv)
  out.other = svBlocksCard(d, set, info, sf);

  // ---- event bytes
  const ei = SV.cat.event_info || {};
  const ev = new Map(d.events.nonzero.map((e) => [e.off, e.v]));
  const ec = svCard("Event bytes", `the event block: ${d.events.size} script variables (counters, not bits) · ${d.events.nonzero.length} non-zero`);
  ec.append(el("p", "svhint", "Small numbers the scripts keep. Click a row for the scripts that use it. They can only be read here."));
  const et = el("table", "svtab");
  et.innerHTML = "<thead><tr><th>byte</th><th>value</th><th>meaning</th><th>status</th></tr></thead>";
  const eb = el("tbody");
  const offs = [...new Set([...Object.keys(ei).map(Number), ...ev.keys()])].sort((a, b) => a - b);
  for (const k of offs) {
    const tr = svClickable(el("tr", ev.get(k) ? "" : "dimrow"), "event", k);
    tr.append(el("td", "dim", svHex(k, 3)), el("td", "", String(ev.get(k) || 0)),
              el("td", ei[k] ? "" : "dim", ei[k] ? ei[k].name : "(unnamed)"), el("td", "dim", ei[k] ? ei[k].status : ""));
    eb.append(tr);
  }
  et.append(eb);
  ec.append(wrapT(et));
  out.events = ec;
  return out;
}

// Crew by post (crew_flags.c): members 2k and 2k+1 share post k; joined = 1039 + n, active = 1061 + n.
// The game never leaves a staffed post without someone on duty (crewJoin activates the newcomer unless the
// partner already is), so this section keeps that rule: joining puts the member on duty if the post was empty,
// leaving hands the post to the partner, and a save that breaks the rule is repaired as pending edits.
function svCrewSection(crew, set, cdet) {
  const box = el("div");
  const hidden = el("div");
  hidden.hidden = true;                      // the active bits' bound tick boxes (the radio buttons drive them)
  const t = el("table", "svtab svcrew");
  t.innerHTML = "<thead><tr><th>post</th><th>member</th><th>member</th><th>on duty</th></tr></thead>";
  const tb = el("tbody");
  t.append(tb);
  const on = (i) => (SV.edits.has(`flag.${i}`) ? SV.edits.get(`flag.${i}`) === "1" : set.has(i));
  const setFlag = (i, v) => {
    const c = SV.ctl[`flag.${i}`];
    if (!c || c.input.checked === v) return;
    c.input.checked = v;
    c.input.dispatchEvent(new Event("change"));
  };
  const posts = [];
  for (let k = 0; k < crew.length / 2; k++) posts.push([crew[2 * k], crew[2 * k + 1]]);
  let repaired = 0, joinedN = 0;
  const rows = [];
  // the rule: one on duty iff someone joined; keep the current one when still valid
  const enforce = (pair) => {
    const [a, b] = pair, ja = on(+a.joined_flag), jb = on(+b.joined_flag);
    let aa = on(+a.active_flag) && ja, ab = on(+b.active_flag) && jb;
    if (aa && ab) ab = false;
    if (!aa && !ab) { if (ja) aa = true; else if (jb) ab = true; }
    const changed = aa !== on(+a.active_flag) || ab !== on(+b.active_flag);
    setFlag(+a.active_flag, aa);
    setFlag(+b.active_flag, ab);
    return changed;
  };
  posts.forEach((pair, k) => {
    const tr = el("tr");
    const post = el("td", "", pair[0].post);
    const duty = el("td", "svduty");
    const radios = [];
    const cells = pair.map((m, j) => {
      const td = svClickable(el("td", "svmember"), "flag", +m.joined_flag);
      const jbox = svFlagBox(+m.joined_flag, set.has(+m.joined_flag));
      td.append(jbox, el("span", "", ` ${m.name}`));
      hidden.append(svFlagBox(+m.active_flag, set.has(+m.active_flag)));
      const r = el("input");
      r.type = "radio";
      r.name = `svcrew${k}`;
      const lab = el("label", "svchk");
      lab.append(r, ` ${m.name}`);
      lab.title = `flag ${m.active_flag}`;
      radios.push(r);
      duty.append(lab);
      r.addEventListener("change", () => {
        if (!r.checked) return;
        setFlag(+m.active_flag, true);
        setFlag(+pair[1 - j].active_flag, false);
        paint();
      });
      jbox.querySelector("input").addEventListener("change", () => { enforce(pair); paint(); });
      return td;
    });
    const paint = () => {
      pair.forEach((m, j) => {
        const joined = on(+m.joined_flag);
        radios[j].disabled = !joined;
        radios[j].checked = on(+m.active_flag);
        cells[j].classList.toggle("dim", !joined);
      });
      const staffed = pair.some((m) => on(+m.joined_flag));
      tr.classList.toggle("dimrow", !staffed);
    };
    tr.append(post, ...cells, duty);
    tb.append(tr);
    rows.push(paint);
    if (pair.some((m) => set.has(+m.joined_flag))) joinedN += pair.filter((m) => set.has(+m.joined_flag)).length;
  });
  box.append(hidden, t);
  // repair a save that breaks the rule (e.g. members ticked "joined" with nobody on duty)
  posts.forEach((pair) => { if (enforce(pair)) repaired++; });
  rows.forEach((p) => p());
  const note = el("p", "svhint", "One row per post: tick who has joined, pick who is on duty. Joining fills an empty post, "
    + "leaving hands it to the partner (what the game's crewJoin does). joined = flag 1039 + n, on duty = 1061 + n.");
  const kids = [note, box];
  if (repaired) kids.unshift(el("p", "warn", `${repaired} post${repaired === 1 ? "" : "s"} had joined crew but nobody on duty `
    + "(or two): repaired as pending edits -- Save as to keep them."));
  const x = cdet(`Crew: ${joinedN} of ${crew.length} joined · ${posts.length} posts`, SV.col.has("crew") || repaired > 0, ...kids);
  x.addEventListener("toggle", () => { if (x.open) SV.col.add("crew"); else SV.col.delete("crew"); });
  if (repaired) svChanged();
  return joinedN;
}

// Discoveries: one state per row, each a combination of three flags ([found, sold, Domingo] in SV_DISC_STATES) the game keeps per discovery n (0..87):
//   found   2900 + n (0xB54, scptGetHakken)
//   sold    3170 + n (0xC62: reported to the Guild, "Found By Vyse")
//   Domingo 2990 + n (0xBAE: "Found By Domingo"; set when found after the deadline, or by any Guild visit at
//                     StoryProgress >= the deadline while not sold: BountyRefreshBoard)
// The info-bought flags (0x8A2 / 0xC08 + n) are left alone.  Event byte 0x33 is the found count the game recounts on each find.
const SV_DISC_STATES = [
  ["none", "not found", [0, 0, 0]],
  ["found", "found, not sold", [1, 0, 0]],
  ["sold", "found + sold to the Guild (Vyse)", [1, 1, 0]],
  ["domingo", "Domingo's (not found)", [0, 0, 1]],
  ["late", "found late (Domingo's)", [1, 0, 1]],
];
function svDiscSection(rows, set, cdet, evFound) {
  const box = el("div");
  const hidden = el("div");
  hidden.hidden = true;                      // the bound flag boxes (the selects drive them) + the found counter
  const on = (i) => (SV.edits.has(`flag.${i}`) ? SV.edits.get(`flag.${i}`) === "1" : set.has(i));
  const setFlag = (i, v) => {
    const c = SV.ctl[`flag.${i}`];
    if (!c || c.input.checked === v) return;
    c.input.checked = v;
    c.input.dispatchEvent(new Event("change"));
  };
  const cnt = el("input");
  cnt.type = "number";
  svBind("event.0x33", String(evFound), cnt, () => cnt.value);
  hidden.append(cnt);
  const t = el("table", "svtab");
  t.innerHTML = "<thead><tr><th>state</th><th>#</th><th>discovery</th><th>deadline</th><th>flags found / sold / Domingo</th></tr></thead>";
  const tb = el("tbody");
  t.append(tb);
  const found = [];
  let nFound = 0, nSold = 0, nDom = 0;
  for (const [f, rs] of rows) {
    const r = rs[0], n = +r.index, guild = n < 88;
    const fl = guild ? [f, 0xC62 + n, 0xBAE + n] : [f];   // the SV_DISC_STATES order: found, sold, Domingo
    found.push(f);
    for (const i of fl) hidden.append(svFlagBox(i, set.has(i)));
    if (set.has(f)) nFound++;
    if (guild && set.has(0xC62 + n)) nSold++;
    if (guild && set.has(0xBAE + n)) nDom++;
    const tr = svClickable(el("tr"), "flag", f);
    const sel = el("select");
    const states = guild ? SV_DISC_STATES : SV_DISC_STATES.slice(0, 2);
    const cur = () => fl.map((i) => (on(i) ? 1 : 0));
    const match = () => { const c = cur(); return states.find((st) => st[2].slice(0, fl.length).every((v, k) => v === c[k])); };
    const other = el("option", "", "");
    other.value = "other";
    for (const [k, label] of states) { const o = el("option", "", label); o.value = k; sel.append(o); }
    sel.append(other);
    const paint = () => {
      const m = match();
      other.textContent = `other (${cur().join("/")})`;
      other.hidden = !!m;
      sel.value = m ? m[0] : "other";
      const orig = fl.every((i) => !SV.edits.has(`flag.${i}`));
      sel.classList.toggle("modded", !orig);
      tr.classList.toggle("dimrow", !on(f));
    };
    sel.addEventListener("change", () => {
      const st = states.find((x) => x[0] === sel.value);
      if (!st) return;
      fl.forEach((i, k) => setFlag(i, st[2][k] === 1));
      cnt.value = String(found.filter((i) => on(i)).length);
      cnt.dispatchEvent(new Event("change"));
      paint();
    });
    const td = el("td");
    td.append(sel);
    const fcell = el("td", "dim", fl.join(" / "));
    fcell.title = guild ? "found 2900 + n · sold 3170 + n · Domingo 2990 + n" : "found 2900 + n (no Guild flags for this one)";
    tr.append(td, el("td", "dim", String(n)), el("td", "", `${r.name} — ${r.subtitle}`), el("td", "dim", r.deadline), fcell);
    tb.append(tr);
    paint();
  }
  box.append(hidden, t);
  const note = el("p", "svhint", "One state per discovery: it sets the found / sold / Domingo flags together and keeps the found "
    + "counter (event 0x33) equal to the number found. Domingo = \"Found By Domingo\" at the Guild; the game also gives Domingo "
    + "every unsold discovery when you open a Guild at or after its deadline (StoryProgress >= the deadline column).");
  const x = cdet(`Discoveries: ${nFound} found · ${nSold} sold · ${nDom} Domingo's · of ${rows.size}`, SV.col.has("disc"), note, box);
  x.addEventListener("toggle", () => { if (x.open) SV.col.add("disc"); else SV.col.delete("disc"); });
  return nFound;
}

// World map explored (fld_map_world.c): land[i][j] = flag 0x520 + (11 - i) * 14 + (13 - j), 12 rows x 14 columns.
// Drawn row 0 at the top, column 0 at the left -- whether that is north / west is not proven yet.
function svWorldGrid(set) {
  const g = el("div", "svmini svwmap");
  let n = 0;
  for (let i = 0; i < 12; i++) for (let j = 0; j < 14; j++) {
    const f = 0x520 + (11 - i) * 14 + (13 - j), on = set.has(f);
    if (on) n++;
    const cell = svClickable(el("span", on ? "on" : ""), "flag", f);
    cell.title = `flag ${f}: row ${i} col ${j}`;
    g.append(cell);
  }
  return [g, n];
}

// ------------------------------------------------------------------ the Other flags tab: the whole array, block by block
// Blocks: names/flag_blocks.tsv (hand-edited, with evidence).  Minimaps: tables/minimaps.tsv (256 bits each, from the
// map files' kmap records).  A block's table is only built when it is opened (the array is 27,328 bits).
const SV_BLOCK_SHOW = [["used", "set, named or used by a script"], ["set", "set in this save"], ["all", "every bit"]];

function svBlocksCard(d, set, info, sf) {
  const blocks = SV.cat.flag_blocks || [];
  const c = svCard("All flags, by block", `${d.flags.count} of ${d.flags.total} bits set in this save`);
  c.append(el("p", "svhint", "The flag array is laid out by purpose: one block per kind of thing (story, places, chests, "
    + "minimaps ...). Open a block to see its flags; click a row for its full context on the right. Blocks and their "
    + "evidence: names/flag_blocks.tsv. Story and Chests have their own tabs."));
  const bar = el("div", "svinvbar");
  const show = el("select");
  for (const [v, t] of SV_BLOCK_SHOW) show.append(Object.assign(el("option", "", t), { value: v }));
  show.value = SV.ofl.show;
  const q = el("input");
  q.type = "search";
  q.placeholder = "find a flag: number, or words in its name / lead";
  q.value = SV.ofl.q;
  bar.append(show, q);
  c.append(bar);
  const results = el("div");
  c.append(results);
  const list = el("div");
  c.append(list);

  const used = (i) => set.has(i) || info[i] || sf[i];
  const keep = (i) => SV.ofl.show === "all" || (SV.ofl.show === "set" ? set.has(i) : used(i));
  const lead = (i) => {
    const r = sf[i];
    if (!r) return "";
    const first = (r.set_in || r.cleared_in || "").split(" ")[0];
    return first ? `${r.set_in ? "set" : "cleared"} in ${first}${+r.n_set > 1 ? " +" + (+r.n_set - 1) : ""}` : `tested ${r.n_test}x`;
  };
  const row = (i) => {
    const isSet = set.has(i);
    const tr = svClickable(el("tr", isSet ? "" : "dimrow"), "flag", i);
    const td = el("td");
    td.append(svFlagBox(i, isSet));
    const nm = info[i] ? el("td", "svst-" + info[i].status, info[i].name) : el("td", "dim", "");
    const r = sf[i];
    tr.append(td, el("td", "dim", String(i)), nm, el("td", "dim", lead(i)),
              el("td", "", r ? (r.zone === "shared" ? "shared" : (r.areas || "").split(" +")[0]) : ""));
    return tr;
  };
  const table = (ids, cap) => {
    const t = el("table", "svtab");
    t.innerHTML = "<thead><tr><th>set</th><th>flag</th><th>name</th><th>scripts</th><th>area</th></tr></thead>";
    const b = el("tbody");
    for (const i of ids.slice(0, cap)) b.append(row(i));
    t.append(b);
    const w = el("div", "svtabwrap");
    w.append(t);
    if (ids.length > cap) w.append(el("p", "svhint", `first ${cap} of ${ids.length}: narrow the filter`));
    return w;
  };

  const minimapBody = (lo, hi) => {
    const box = el("div", "svminis");
    for (const m of (SV.cat.minimaps || []).filter((m) => +m.base >= lo && +m.base <= hi)) {
      const base = +m.base;
      let n = 0;
      const g = el("div", "svmini");
      for (let k = 0; k < 256; k++) {
        const i = base + k, on = set.has(i);
        if (on) n++;
        const cell = svClickable(el("span", on ? "on" : ""), "flag", i);
        cell.title = `flag ${i}: row ${k >> 4} col ${k & 15}`;
        g.append(cell);
      }
      if (SV.ofl.show === "set" && !n) continue;
      const card = el("div", "svminicard" + (n ? "" : " dim"));
      card.append(el("div", "svminihead", `${m.area} · ${m.maps}${m.floor !== "0" ? " floor " + m.floor : ""}`),
                  el("div", "svhint", `${n} / 256 tiles · flags ${base}-${base + 255}`), g);
      box.append(card);
    }
    return box;
  };

  const blockBody = (b) => {
    const lo = +b.lo, hi = +b.hi;
    const wrap = el("div");
    wrap.append(el("p", "svhint", `${b.status}: ${b.evidence}`));
    if (b.group === "minimap") { wrap.append(minimapBody(lo, hi)); return wrap; }
    if (b.group === "worldgrid") { wrap.append(svWorldGrid(set)[0]); return wrap; }
    if (b.group === "story") { wrap.append(el("p", "svhint", "→ the Story tab lists these by part, with the events that set them.")); }
    if (b.group === "chests") { wrap.append(el("p", "svhint", "→ the Chests tab lists these with contents and area.")); return wrap; }
    const ids = [];
    for (let i = lo; i <= hi; i++) if (keep(i)) ids.push(i);
    wrap.append(ids.length ? table(ids, 1200) : el("p", "svhint", "nothing to show with this filter"));
    return wrap;
  };

  const drawList = () => {
    list.textContent = "";
    for (const b of blocks) {
      const lo = +b.lo, hi = +b.hi;
      let nSet = 0, nUsed = 0;
      for (let i = lo; i <= hi; i++) { if (set.has(i)) nSet++; if (info[i] || sf[i]) nUsed++; }
      const x = el("details", "svdet svblock svgrp-" + b.group);
      const key = `${lo}-${hi}`;
      x.open = SV.ofl.open.has(key);
      const sum = el("summary");
      sum.append(el("span", "svbrange", `${lo}-${hi}`), el("span", "svbname", b.block),
                 el("span", "svbcount", `${nSet} set · ${nUsed} known · ${hi - lo + 1} bits`));
      x.append(sum);
      let built = false;
      const build = () => { if (!built && x.open) { built = true; x.append(blockBody(b)); } };
      x.addEventListener("toggle", () => { if (x.open) SV.ofl.open.add(key); else SV.ofl.open.delete(key); build(); });
      build();
      list.append(x);
    }
  };

  const search = () => {
    results.textContent = "";
    const s = SV.ofl.q.trim().toLowerCase();
    if (!s) return;
    const ids = [];
    if (/^\d+$/.test(s)) {
      const n = +s;
      if (n < d.flags.total) ids.push(n);
    } else {
      for (let i = 0; i < d.flags.total && ids.length < 400; i++) {
        const text = `${info[i] ? info[i].name : ""} ${sf[i] ? sf[i].set_in + " " + sf[i].areas : ""}`.toLowerCase();
        if (text.includes(s)) ids.push(i);
      }
    }
    results.append(el("div", "svhint", `${ids.length} match${ids.length === 1 ? "" : "es"}`), ids.length ? table(ids, 400) : el("span"));
  };
  show.onchange = () => { SV.ofl.show = show.value; drawList(); };
  q.oninput = () => { SV.ofl.q = q.value; search(); };
  drawList();
  search();
  return c;
}

// ------------------------------------------------------------------ story presets (the developers' debug menu)
// tables/story_presets.json (tools/gamedata/storypreset.py): each preset is the debug script ME355A's
// "jump to part X": its story flags, event counters, party, ships and the target map.  Loading one only
// queues edits (all visible as pending); nothing is written until "Save as".
function svPresetBar() {
  const box = el("div", "svpreset");
  box.append(el("b", "", "Jump to"));
  const sel = el("select");
  sel.append(Object.assign(el("option", "", "Start of a part"), { value: "" }));
  const add = el("label", "svchk");
  const addCb = el("input"); addCb.type = "checkbox"; addCb.checked = !!SV.pre.addOnly;
  add.append(addCb, " Keep story flags already set");
  add.title = "Off (default): story flags 0-599 the preset does not set are cleared, so a later save can be moved back.";
  const dbg = el("label", "svchk");
  const dbgCb = el("input"); dbgCb.type = "checkbox"; dbgCb.checked = !!SV.pre.items;
  dbg.append(dbgCb, " All six Moon Stones");
  dbg.title = "The debug menu also gives all six Moon Stones at once (part A's subroutine).";
  const go = button("Load as edits", async () => {
    if (!sel.value || !SV.cur) return;
    SV.pre = { part: sel.value, addOnly: addCb.checked, items: dbgCb.checked };
    go.disabled = true;
    try {
      const r = await svGet(`/api/save/preset?ref=${svEnc(SV.cur.ref)}&part=${sel.value}&add_only=${addCb.checked ? 1 : 0}&debug_items=${dbgCb.checked ? 1 : 0}`);
      for (const kv of r.assigns) { const i = kv.indexOf("="); SV.edits.set(kv.slice(0, i), kv.slice(i + 1)); }
      SV.pre.note = `${r.assigns.length} edits queued — ${r.notes.join(" · ")}. Review them (tabs, pending list), then "Save as".`;
      SV.keepEdits = true;
      await SAVEEDIT.open();
      svChanged();
    } catch (e) {
      SV.pre.note = "preset failed: " + e.message;
      go.disabled = false;
      info.textContent = SV.pre.note;
    }
  });
  const info = el("div", "svhint", SV.pre.note || "");
  box.append(sel, add, dbg, go, info);
  svGet("/api/save/presets").then((d) => {
    for (const p of d.presets) {
      const o = el("option", "", `Part ${p.part} — ${p.area} (${p.map}) · ${p.party.join(", ")} · ship: ${p.ship} · ${p.flags} flags`);
      o.value = p.part;
      sel.append(o);
    }
    if (SV.pre.part) sel.value = SV.pre.part;
  }).catch((e) => { info.textContent = "presets unavailable: " + e.message; });
  return box;
}

// ------------------------------------------------------------------ the side pane: one flag's full context
function svDialogue(lines, marks) {
  // marks: [{offset, text}] placed before the first line past their offset (inline message lists run in file order)
  const box = el("div", "svdlg");
  const ms = [...(marks || [])].sort((a, b) => a.offset - b.offset);
  let m = 0;
  const flush = (upTo) => { while (m < ms.length && ms[m].offset < upTo) box.append(el("div", "svmark", ms[m++].text)); };
  for (const l of lines) {
    flush(l.offset);
    const row = el("div", "svline");
    if (l.speaker) row.append(el("span", "svwho", l.speaker));
    row.append(el("span", "svsay", l.text));
    row.title = l.label;
    box.append(row);
  }
  flush(Infinity);
  if (!lines.length && !ms.length) box.append(el("div", "note", "(no dialogue near it)"));
  return box;
}

async function svFlagCtx(kind, id) {
  const key = `${kind}:${id}`;
  SV.ctx = key;
  document.querySelectorAll(".svsel").forEach((n) => n.classList.remove("svsel"));
  document.querySelectorAll(`[data-ctx="${key}"]`).forEach((n) => n.classList.add("svsel"));
  const d = $("#detail");
  d.textContent = "";
  const isFlag = kind === "flag";
  d.append(el("h3", "", isFlag ? `flag ${id}` : `event byte ${svHex(id, 3)}`));
  if (SV.cur) {
    const state = isFlag
      ? (SV.cur.flags.set.includes(id) ? "SET in this save" : "not set in this save")
      : `= ${(SV.cur.events.nonzero.find((e) => e.off === id) || { v: 0 }).v} in this save`;
    d.append(el("div", "sub", isFlag ? `${svHex(id, 3)} · word ${id >> 5} bit ${id & 31} · ${state}` : state));
  }
  const body = el("div", "detailbody");
  d.append(body);
  let c;
  try {
    c = await svGet(`/api/save/flagctx?kind=${kind}&id=${id}`);
  } catch (e) {
    body.append(svErr(e.message));
    return;
  }
  if (SV.ctx !== key) return;       // a later click won
  svCtxRender(c, body, kind, id);
}

// The body of a flag's context (block, flags.tsv row, script writers with their dialogue, readers with the lines they
// gate) into `body`: the edit view's side pane and the bits view's main page share it.
function svCtxRender(c, body, kind, id) {
  const isFlag = kind === "flag";
  const h4 = (t) => body.append(el("h4", "", t));
  const dl = (pairs) => {
    const x = el("dl");
    for (const [k, v] of pairs) if (v) x.append(el("dt", "", k), el("dd", "", String(v)));
    body.append(x);
  };
  if (c.collectible) {
    h4("collectible");
    body.append(el("p", "", c.collectible));
  }
  if (c.block) {
    h4("block");
    dl([["range", `${c.block.lo}-${c.block.hi}`], ["block", c.block.block], ["status", c.block.status]]);
    if (c.minimap) dl([["minimap", `${c.minimap.area} · ${c.minimap.maps}${c.minimap.floor !== "0" ? " floor " + c.minimap.floor : ""}`],
                       ["tile", `row ${c.minimap.row}, col ${c.minimap.col} (of 16 x 16)`]]);
    body.append(el("p", "note", c.block.evidence));
  }
  h4("What it is");
  if (c.named) {
    if (c.named.meaning) body.append(el("p", "", c.named.meaning));
    dl([["name", c.named.name], ["status", c.named.status], ["category", c.named.category], ["scope", c.named.scope]]);
    if (c.named.evidence) body.append(el("p", "note", "How it is known: " + c.named.evidence));
    for (const [title, ids] of [["Needs first", c.named.needs], ["Comes after", c.named.follows]]) {
      if (!ids || !ids.length) continue;
      h4(title);
      const box = el("div", "xrefs");
      for (const n of ids) box.append(link(`${n} ${((SV.cat && SV.cat.flag_info[n]) || {}).name || ""}`, `savebits/flag:${n}`));
      body.append(box);
    }
  } else body.append(el("p", "note", "Not named yet."));
  if (c.chest) {
    h4("chest");
    dl([["chest", "#" + c.chest.chest], ["contents", c.chest.contents], ["area", `${c.chest.area} (${c.chest.area_jp})`],
        ["map", `a${c.chest.stage}${c.chest.variants}`], ["position", `${c.chest.x}, ${c.chest.y}, ${c.chest.z}`]]);
  }
  h4("scripts (summary)");
  const s = c.summary;
  if (s) {
    const z = c.zone;
    dl([["part", s.part], ["zone", z ? `${z.lo}-${z.hi} ${z.kind}: ${z.what}` : s.zone], ["areas", s.areas],
        ["set in", s.set_in], ["cleared in", s.cleared_in], ["tested", `${s.n_test}x ${s.tested_in}`],
        ["values", s.values], ["debug", s.debug_set]]);
  } else body.append(el("p", "note", "no script writes or tests it: game code does (or nothing does)"));
  if (c.error) body.append(el("p", "warn", c.error));
  const sc = c.scripts;
  if (!sc) return;
  for (const b of sc.blocks) {
    const verbs = [...new Set(b.writes.map((w) => w.action))].join(" / ");
    h4(`${verbs} in ${b.file} · ${b.title} · ${b.area}`);
    const marks = b.writes.map((w) => ({ offset: w.offset,
      text: `▶ ${isFlag ? "flag " + id : "byte " + svHex(id, 3)} ${w.action}${w.value !== "" ? " = " + w.value : ""} here (${w.label})`
        + (w.cond ? ` when ${w.cond}` : "") }));
    if (b.trigger) body.append(el("div", "svtrigger", "▸ " + b.trigger));
    body.append(svDialogue(b.lines, marks));
  }
  if (sc.tests.length) {
    const nt = (sc.counts.test || 0);
    h4(`tested in ${nt} place${nt === 1 ? "" : "s"}` + (nt > sc.tests.length ? ` (first ${sc.tests.length})` : ""));
    for (const t of sc.tests) {
      const box = el("div", "svtest");
      box.append(el("div", "svtesthead", `${t.file} · ${t.label}${t.scene && t.scene !== t.label ? " (" + t.scene + ")" : ""} · ${t.area}`));
      box.append(el("code", "", `${t.op === "scptIf" ? "if" : t.op}: ${t.expr}`));
      if (t.cond) box.append(el("div", "svcond", "when " + t.cond));
      if (t.trigger) box.append(el("div", "svtrigger", "▸ " + t.trigger));
      if (t.gated_lines.length) box.append(svDialogue(t.gated_lines));
      else if (t.after) box.append(el("div", "note", "next line: " + t.after));
      body.append(box);
    }
  }
  if (sc.debug.length) body.append(el("p", "note", `also set by developer debug scripts: ${sc.debug.join(" ")}`));
}

const SAVEEDIT = {
  form: true,
  bar: true,
  async nav() {
    await svLoadLocs();
    const ref = KEY ? decodeURIComponent(KEY) : "";
    svNav({
      on: (r) => r === ref,
      pick: (r) => {
        if (svDirty() && SV.pendingNav !== r) {
          SV.pendingNav = r;
          svStatus([`${SV.edits.size} unsaved edit${SV.edits.size === 1 ? "" : "s"} on this save: click ${r === ref ? "it" : "the other save"} again to drop them and open it.`], "err");
          return;
        }
        SV.edits.clear();
        SV.pendingNav = "";
        location.hash = "saveedit/" + svEnc(r);
      },
    });
  },
  async open() {
    GRID = null;
    DATA = null;
    const h = $("#head");
    h.textContent = "";
    if (!SV.keepEdits && svDirty() && KEY && SV.editsRef === decodeURIComponent(KEY)) SV.keepEdits = true;     // back from another page
    if (SV.keepEdits) {                // re-render after a preset: the edits stay pending
      SV.keepEdits = false;
      SV.ctl = {};
    } else svResetEdits();
    SV.cur = null;
    SV.outName = "";
    SV.replace = false;
    try {
      await svLoadLocs();
    } catch (e) {
      h.append(el("h2", "", "Save editor"), el("p", "", e.message));
      return;
    }
    const ref = KEY ? decodeURIComponent(KEY) : "";
    if (!ref) {
      h.append(el("h2", "", "Save editor"),
               el("p", "", "Open a .gci file, or drop it anywhere on this page. Your file is not changed: you download an edited copy."));
      const drop = el("div", "svdrop");
      drop.append(svOpenButton((r) => svDropPick(r)), el("span", "", "or drop it here"));
      h.append(drop);
      const found = SV.locs.locations.some((l) => l.id !== "open" && l.count);
      if (found) h.append(el("p", "", "The saves found in Dolphin's folder are in the list on the left."));
      h.append(el("p", "", "To get a .gci file from Dolphin: Tools, Memory Card Manager, pick the save, Export."));
      svBar();
      return;
    }
    let d;
    try {
      d = await svGet("/api/save/show?ref=" + svEnc(ref));
    } catch (e) {
      h.append(el("h2", "", "Save editor"), svErr(e.message));
      svBar();
      return;
    }
    SV.cur = d;
    SV.editsRef = ref;
    const s = d.summary;
    h.append(el("h2", "", `${s.slot ? "#" + String(s.slot).padStart(2, "0") + " " : ""}${s.place} · Lv ${s.level}`),
             el("p", "", `${d.file} · ${s.play_time} · saved ${s.saved} · party ${s.party.join(", ")} · checksum `
               + (s.checksum_ok ? "ok" : `BAD (stored ${s.stored_checksum}, computed ${s.computed_checksum}) — a write fixes it`)
               + (d.writable || d.root === "open" ? "" : " · read-only location")));
    if (!s.magic_ok) h.append(svErr("the payload magic is wrong: this is not a normal save"));
    const pend = el("div", "svpending");
    pend.id = "svpending";
    h.append(pend);
    const chars = svCard("Party members", "the members in the party start open; level and EXP are separate bytes (the curve is on the disc)");
    for (const ch of d.chars) chars.append(svCharCard(ch));
    const fl = svFlagsCards(d);
    // every pane is built and kept in the DOM (hidden), so edits on any tab stay bound and pending
    const panes = {
      chars: ["Characters", [chars]],
      party: ["Party & items", [svGameCard(d), svInvCard(d), svShipCard(d)]],
      story: [`Story ${fl.storyCount}`, [fl.story]],
      chests: [`Collectibles ${fl.chestCount}`, [fl.chests]],
      flags: ["All flags", [fl.other]],
      events: ["Event bytes", [fl.events]],
      raw: ["Raw", [svRawCard(d)]],
    };
    if (!panes[SV.tab]) SV.tab = "chars";
    const tabs = el("div", "seg svtabs");
    const form = el("div", "sv");
    const show = (k) => {
      SV.tab = k;
      try { localStorage.setItem("svTab", k); } catch (e) { /* private window: the tab is not remembered */ }
      for (const b of tabs.children) b.classList.toggle("on", b.dataset.tab === k);
      for (const p of form.children) p.hidden = p.dataset.tab !== k;
    };
    for (const [k, [title, cards]] of Object.entries(panes)) {
      const b = button(title, () => show(k));
      b.dataset.tab = k;
      tabs.append(b);
      const pane = el("div", "svpane");
      pane.dataset.tab = k;
      pane.append(...cards);
      form.append(pane);
    }
    h.append(tabs, form);
    show(SV.tab);
    svPending();
    svBar();
    if (SV.ctx) svFlagCtx(...SV.ctx.split(":").map((x, j) => (j ? +x : x)));
    else svAside(null);
  },
  detail() { return null; },
  aside() { const d = document.createElement("div"); d.append(el("h3", "", "Save editor"), ...svAboutNodes()); return d; },
};

// ------------------------------------------------------------------ the diff view
function svSavePick(label, cur, onchange) {
  const wrap = el("label", "svf svsel");
  wrap.append(el("span", "svl", label));
  const sel = el("select");
  sel.append(Object.assign(el("option", "", "(pick a save)"), { value: "" }));
  for (const loc of SV.locs.locations) {
    const list = SV.lists[loc.id] || [];
    if (!list.length) continue;
    const g = el("optgroup");
    g.label = loc.label;
    for (const s of list) {
      const o = el("option", "", `${s.edited ? "edited: " : ""}${s.file}${s.error ? "" : " — " + svTitle(s)}`);
      o.value = s.ref;
      g.append(o);
    }
    sel.append(g);
  }
  sel.value = cur;
  sel.onchange = () => onchange(sel.value);
  wrap.append(sel);
  return wrap;
}

function svDiffSection(title, n, ...kids) {
  const c = svCard(title, `${n}`);
  if (!n) { c.classList.add("none"); c.append(el("div", "svro", "no differences")); return c; }
  c.append(...kids);
  return c;
}

function svTable(cols, rows, cls) {
  const t = el("table", "svtab " + (cls || ""));
  const th = el("thead"), tr = el("tr");
  for (const c of cols) tr.append(el("th", "", c));
  th.append(tr);
  const tb = el("tbody");
  for (const r of rows) {
    const row = el("tr", r.cls || "");
    for (const c of r.cells) row.append(c instanceof Node ? c : el("td", c.cls || "", c.t === undefined ? String(c) : c.t));
    tb.append(row);
  }
  t.append(th, tb);
  const w = el("div", "svtabwrap");
  w.append(t);
  return w;
}

function svDiffGo() {
  location.hash = SV.diffA && SV.diffB ? `savediff/${svEnc(SV.diffA)}~${svEnc(SV.diffB)}` : "savediff";
}

const SAVEDIFF = {
  form: true,
  async nav() {
    await svLoadLocs();
    svNav({
      on: (r) => r === SV.diffA || r === SV.diffB,
      pick: (r) => {
        // first click fills A, second B, then they alternate with the older one replaced
        if (!SV.diffA || (SV.diffA && SV.diffB)) { SV.diffA = r; SV.diffB = ""; } else SV.diffB = r;
        svDiffGo();
      },
      extra: (li, s) => {
        const tag = s.ref === SV.diffA ? "A" : s.ref === SV.diffB ? "B" : "";
        if (tag) li.querySelector(".n").textContent = tag + " · " + li.querySelector(".n").textContent;
      },
    });
  },
  async open() {
    GRID = null;
    DATA = null;
    SV.ctl = {};                       // the edits themselves wait for you on the other page
    SV.cur = null;
    const h = $("#head");
    h.textContent = "";
    await svLoadLocs();
    const [a, b] = KEY ? KEY.split("~").map((x) => x ? decodeURIComponent(x) : "") : ["", ""];
    SV.diffA = a || "";
    SV.diffB = b || "";
    $("#modbar").hidden = true;
    h.append(el("h2", "", "Compare two saves"),
             el("p", "", "what changed between A and B: named fields, items, skill bits, and the global story-flag bits by index"));
    const pick = el("div", "svdiffpick");
    pick.append(svSavePick("A (before)", SV.diffA, (v) => { SV.diffA = v; svDiffGo(); }),
                svSavePick("B (after)", SV.diffB, (v) => { SV.diffB = v; svDiffGo(); }));
    const swap = button("swap", () => { [SV.diffA, SV.diffB] = [SV.diffB, SV.diffA]; svDiffGo(); }, !SV.diffA && !SV.diffB);
    pick.append(swap);
    h.append(pick);
    if (!SV.diffA || !SV.diffB) {
      h.append(el("p", "svhint", "Open two saves, or click two in the list: the first is A, the second is B. "
        + "To find the flags of an event, save before and after it, then compare the two."));
      return;
    }
    let d;
    try {
      d = await svGet(`/api/save/diff?a=${svEnc(SV.diffA)}&b=${svEnc(SV.diffB)}`);
    } catch (e) {
      h.append(svErr(e.message));
      return;
    }
    const sum = (tag, s) => `${tag}: ${s.place} · Lv ${s.level} · ${s.play_time} · saved ${s.saved}`;
    h.append(el("div", "svro", sum("A", d.a) + "\n" + sum("B", d.b)));
    const tot = el("div", "svpending some");
    tot.append(el("b", "", d.n ? `${d.n} difference group${d.n === 1 ? "" : "s"}` : "identical payloads"));
    tot.append(el("span", "", ` · ${d.flags.length} flag bit${d.flags.length === 1 ? "" : "s"} · ${d.fields.length} named field${d.fields.length === 1 ? "" : "s"} · ${d.inventory.length} item count${d.inventory.length === 1 ? "" : "s"} · ${d.events.length} event byte${d.events.length === 1 ? "" : "s"} · ${d.unnamed.length} unnamed run${d.unnamed.length === 1 ? "" : "s"}`));
    h.append(tot);
    const form = el("div", "sv");

    // flags first: it is the discovery workflow
    const set = d.flags.filter((f) => f.state === "set"), clr = d.flags.filter((f) => f.state === "cleared");
    const fl = svDiffSection("Story flags (global bits)", d.flags.length ? `${set.length} set · ${clr.length} cleared` : 0);
    if (d.flags.length) {
      const line = `set: ${set.map((f) => f.index).join(" ") || "-"}   cleared: ${clr.map((f) => f.index).join(" ") || "-"}`;
      const cp = el("div", "svcopy");
      cp.append(el("code", "", line));
      const b = button("copy", async () => { try { await navigator.clipboard.writeText(line); b.textContent = "copied"; } catch (e) { b.textContent = "select + ctrl-C"; } });
      cp.append(b);
      fl.append(cp);
      fl.append(svTable(["", "bit", "hex", "word", "bit in word", "known meaning"], d.flags.map((f) => ({
        cls: f.state,
        cells: [{ t: f.state === "set" ? "+ set" : "− cleared", cls: "st" }, { t: String(f.index), cls: "idx" }, svHex(f.index, 3),
                String(f.word), String(f.bit), { t: f.name || "unnamed", cls: f.name ? "" : "dim" }],
      }))));
      fl.append(el("p", "svhint", "bit index = word*32 + bit of gGameFlags (payload +0x2370, big-endian words). Cleared bits right after loading a save are usually transient flags the game clears on load (gameFlagsClearOnLoad)."));
    }
    form.append(fl);

    form.append(svDiffSection("Named fields", d.fields.length, svTable(["field", "label", "offset", "A", "B"], d.fields.map((f) => ({
      cells: [f.path, { t: f.label + (f.proven ? "" : " (unproven)"), cls: f.proven ? "" : "dim" }, { t: svHex(f.off), cls: "dim" }, { t: f.a, cls: "a" }, { t: f.b, cls: "b" }],
    })))));
    const inv = d.inventory;
    form.append(svDiffSection("Items", inv.length, svTable(["block", "item", "A", "B", "change"], inv.map((r) => ({
      cells: [r.block === "cur" ? "live" : "second party", r.name, String(r.a), String(r.b), { t: (r.b - r.a > 0 ? "+" : "") + (r.b - r.a), cls: r.b > r.a ? "up" : "down" }],
    })))));
    if (d.skills.length)
      form.append(svDiffSection("Skill / spell unlock bits", d.skills.length, svTable(["character", "offset", "gained", "lost"], d.skills.map((r) => ({
        cells: [r.path, svHex(r.off), r.gained.join(", ") || "-", r.lost.join(", ") || "-"] })))));
    form.append(svDiffSection("Event block bytes", d.events.length, svTable(["index", "payload offset", "name", "A", "B"], d.events.map((e) => ({
      cells: [svHex(e.off, 3), svHex(e.abs), { t: e.name || "?", cls: e.name ? "" : "dim" }, { t: svHex(e.a, 2), cls: "a" }, { t: svHex(e.b, 2), cls: "b" }] })))));
    form.append(svDiffSection("Unnamed payload bytes", d.unnamed.length, svTable(["range", "A", "B"], d.unnamed.map((u) => ({
      cells: [`${svHex(u.from)}..${svHex(u.to)}`, { t: u.a, cls: "a" }, { t: u.b, cls: "b" }] })))));
    h.append(form);
  },
  detail() { return null; },
  aside() { const d = document.createElement("div"); d.append(el("h3", "", "Diff"), ...svAboutNodes()); return d; },
};


// ------------------------------------------------------------------ the walkthrough: the story as flags, checkpoint to checkpoint
// /api/save/walk (tools/gamedata/walkthrough.py -> tables/walkthrough.json).
// World flags only (story, places, world map, area / NPC progress): no characters, items, chests or collectibles --
// those are the editor's own tabs, the customisation layer on top of a checkpoint.
SV.walk = { data: null, target: "" };

function svWalkApply(cp) {
  const box = el("div", "svplayapply");
  box.append(svSavePick("apply to", SV.walk.target, (v) => { SV.walk.target = v; }));
  const msg = el("div", "svhint");
  const go = button("Queue this checkpoint's world state as edits", async () => {
    if (!SV.walk.target) { msg.textContent = "pick a save to apply it to"; return; }
    go.disabled = true;
    try {
      const r = await svGet(`/api/save/walkapply?ref=${svEnc(SV.walk.target)}&cp=${svEnc(cp.id)}`);
      SV.edits.clear();
      for (const kv of r.assigns) { const i = kv.indexOf("="); SV.edits.set(kv.slice(0, i), kv.slice(i + 1)); }
      SV.keepEdits = true;
      location.hash = "saveedit/" + svEnc(SV.walk.target);
    } catch (err) { msg.textContent = err.message; go.disabled = false; }
  });
  go.classList.add("primary");
  go.title = "every world flag set / cleared to this checkpoint and its story bytes; characters, items, chests and "
    + "collectibles untouched. Opens the save in the editor with the edits pending: review, then Save as.";
  const line = cp.flags.map((i) => `flag.${i}=1`).concat(Object.entries(cp.events).map(([k, v]) => `event.${k}=${v}`)).join(" ");
  const cp2 = button("Copy as command line", async () => {
    try { await navigator.clipboard.writeText(line); cp2.textContent = "copied"; } catch (e) { cp2.textContent = "select + ctrl-C"; }
  });
  cp2.title = "the flags this checkpoint has set, as `saveedit.py set` arguments (sets only; the queue above also clears)";
  box.append(go, cp2, msg);
  return box;
}

// The guide (tools/gamedata/guide.py): Main story by area, Side quests by quest; every step with what its script
// blocks set (decoded), its chests, battles, items, save points; per area what its scripts can set that no step claims.
SV.guide = null;
const svGuideKey = (sec, name) => `${sec}:${name}`;

function svGuideWrites(rows, showLabel) {
  const t = svTable(showLabel ? ["", "bit", "meaning", "when", "block"] : ["", "bit", "meaning", "when"], rows.map((w) => {
    const bit = w.kind === "flag" ? `flag ${w.id}` : `byte ${svHex(w.id, 3)}${w.value !== "" ? " = " + w.value : ""}`;
    const cells = [{ t: svActTag[w.action] || w.action, cls: "st" }, link(bit, svBitHash(w.kind, w.id)),
                   { t: (w.name || "unnamed") + (w.by ? ` (by ${w.by})` : ""), cls: w.local ? "local" : w.name ? "" : "dim" },
                   { t: w.cond || "", cls: "dim" }];
    if (showLabel) cells.push({ t: `${w.script}:${w.label}`, cls: "dim" });
    return { cls: w.action === "clear" ? "cleared" : "set", cells };
  }));
  return t;
}

function svGuideStep(g, st) {
  const c = svCard(`${st.id} · ${st.title}`, st.maps.join(" "));
  if (st.saves.length || st.checkpoint) c.classList.add("svsavept");
  if (st.refs.length) {
    const p = el("div", "svhint");
    p.append("blocks: ");
    st.refs.forEach((r, k) => {
      const [scn, lab] = r.includes(":") && !/^(flag|event):/.test(r) ? r.split(":") : ["me" + (st.maps[0] || "").slice(1), r];
      p.append(k ? " " : "", /^(flag|event):/.test(r) ? el("code", "", r) : link(r, "scripts/" + scn));
    });
    c.append(p);
  }
  if (st.note) c.append(el("p", "svnote", st.note));
  const chips = el("div", "svchips");
  for (const x of st.chests) chips.append(Object.assign(link(`chest #${x.chest}: ${x.contents}`, svBitHash("flag", x.flag), "svchip chest"), { title: `flag ${x.flag} · object ${x.obj}` }));
  for (const x of st.battles) chips.append(el("span", "svchip battle", "forced battle " + x.text.replace("scptEncountForce ", "")));
  for (const x of st.items) chips.append(el("span", "svchip item", "item: " + x.item));
  for (const x of st.party) chips.append(el("span", "svchip", "party: " + x.text));
  for (const x of st.saves) chips.append(el("span", "svchip save", "SAVE POINT"));
  for (const x of st.warps) chips.append(link("→ " + x.to.replace(".sct", ""), "scripts/" + x.to.replace(".sct", ""), "svchip"));
  if (chips.childNodes.length) c.append(chips);
  const shown = st.writes.filter(svBfShow);
  if (shown.length) c.append(svGuideWrites(shown, false));
  if (st.writes.length > shown.length) c.append(el("div", "svhint", `+${st.writes.length - shown.length} filtered (see the bit filter above)`));
  if (!st.writes.length && !chips.childNodes.length) c.append(el("div", "svhint", "no flag, chest, battle or item in its blocks"));
  const cp = st.checkpoint && g.checkpoints[st.checkpoint];
  if (cp) {
    c.append(el("h4", "", `checkpoint “${cp.title}”: copy its world state onto a save`));
    c.append(svWalkApply(cp));
  }
  return c;
}

// Modes: "playthrough" (each main part, then the side-thread pieces done during it), "story" (main parts only), or one
// side thread on its own page (World map, Moonfish ...).  Parts come from names/parts.tsv; a bit's part / during from
// names/flags.tsv (edited on the bits page).
SV.gmode = (() => { try { return localStorage.getItem("svGuideMode") || "play"; } catch (e) { return "play"; } })();
const svRoman = (n) => { const r = [[10, "X"], [9, "IX"], [5, "V"], [4, "IV"], [1, "I"]]; let o = ""; for (const [v, t] of r) while (n >= v) { o += t; n -= v; } return o; };
const svAllBits = () => [...(SV.bx.flags || []).map((b) => ({ ...b, kind: "flag" })), ...(SV.bx.events || []).map((b) => ({ ...b, kind: "event" }))];

function svPartBits(list, title, sub) {
  const c = svCard(title, sub);
  if (!list.length) { c.append(el("div", "svhint", "none yet: set part / during on a bit's page (bits view)")); return c; }
  c.append(svTable(["bit", "meaning", "status", "during", "block"], list.map((b) => ({
    cells: [link(b.kind === "flag" ? String(b.id) : svHex(b.id, 3), svBitHash(b.kind, b.id)),
            { t: (b.name || "").replace(/ +\|.*$/, ""), cls: b.name ? "" : "dim" }, b.status || "", b.during || "", b.block] }))));
  return c;
}

function svMilestones(g) { const m = {}; for (const x of g.milestones) m[x.flag] = x.value; return m; }
function svMilestoneName(g, v) {
  const x = g.milestones.find((m) => m.value === v);
  return x ? `milestone ${v} (flag ${x.flag})` : "never late";
}

// The area page: one story-ordered list of every bit its steps flip, then chests, battles, items, saves, the steps.
function svGuideArea(g, gr) {
  const out = el("div", "sv");
  const ms = svMilestones(g);
  const sum = svCard("Story order", "every bit / byte the area's steps flip, in story order; the steps come from names/guide.tsv");
  const t = el("table", "svtab svsum");
  const tb = el("tbody");
  let hidden = 0, n = 0;
  for (const st of gr.steps) {
    const rows = st.writes.filter(svBfShow);
    hidden += st.writes.length - rows.length;
    const hr = el("tr", "svstephead" + (st.saves.length || st.checkpoint ? " savept" : ""));
    const td = el("td", "", "");
    td.colSpan = 4;
    td.append(el("b", "", `${st.id} · ${st.title}`));
    const extra = [...st.chests.map((x) => `chest #${x.chest} ${x.contents}`), ...st.battles.map((x) => "forced battle"),
                   ...st.items.map((x) => "item " + x.item.replace(/ \[\d+\]$/, "")), ...st.saves.map(() => "SAVE POINT")];
    if (extra.length) td.append(el("span", "svhint", "  " + extra.join(" · ")));
    hr.append(td);
    tb.append(hr);
    for (const w of rows) {
      n++;
      const tr = el("tr", w.action === "clear" ? "cleared" : "set");
      const bit = w.kind === "flag" ? `flag ${w.id}` : `byte ${svHex(w.id, 3)}${w.value !== "" ? " = " + w.value : ""}`;
      const name = (w.name || "unnamed") + (w.kind === "flag" && ms[w.id] !== undefined && w.action === "set" ? `  ★ story milestone ${ms[w.id]}` : "");
      tr.append(el("td", "st", svActTag[w.action] || w.action));
      const c2 = el("td"); c2.append(link(bit, svBitHash(w.kind, w.id))); tr.append(c2);
      tr.append(el("td", w.local ? "local" : w.name ? "" : "dim", name));
      tr.append(el("td", "dim", w.cond || ""));
      svClickable(tr, w.kind === "flag" ? "flag" : "event", w.id);
      tb.append(tr);
    }
  }
  t.append(tb);
  const wrap = el("div", "svtabwrap"); wrap.append(t);
  sum.append(wrap);
  if (hidden) sum.append(el("div", "svhint", `${hidden} more hidden by the bit filter`));
  out.append(sum);
  const chests = gr.steps.flatMap((st) => st.chests.map((x) => ({ st, x })));
  const cc = svCard("Chests", `${chests.length}`);
  if (chests.length) cc.append(svTable(["#", "contents", "flag", "step"], chests.map(({ st, x }) => ({
    cells: [String(x.chest), x.contents, link(String(x.flag), svBitHash("flag", x.flag)), `${st.id} ${st.title.slice(0, 50)}`] }))));
  out.append(cc);
  const evs = gr.steps.flatMap((st) => [...st.battles.map((x) => [st, "forced battle", x.text.replace("scptEncountForce ", "")]),
    ...st.items.map((x) => [st, "item given", x.item]), ...st.party.map((x) => [st, "party", x.text]),
    ...st.saves.map((x) => [st, "save point", `${x.script}:${x.label}`])]);
  const ec = svCard("Battles, items, party, save points", `${evs.length}`);
  if (evs.length) ec.append(svTable(["step", "what", ""], evs.map(([st, k, v]) => ({ cells: [`${st.id}`, k, v] }))));
  out.append(ec);
  const det = el("details", "svstepsdet");
  det.append(el("summary", "", `the ${gr.steps.length} steps in detail (blocks, notes, checkpoint copy)`));
  for (const st of gr.steps) det.append(svGuideStep(g, st));
  out.append(det);
  const free = gr.all.writes.filter((w) => !w.steps.length && svBfShow(w));
  const seen = new Set();
  const uniq = free.filter((w) => { const k = `${w.kind}${w.id}${w.action}${w.script}${w.label}`; if (seen.has(k)) return false; seen.add(k); return true; });
  const fc = svCard("Possible in this area, not placed in a step yet", `${uniq.length} (filtered) — add a ref to a step in names/guide.tsv to place one`);
  if (uniq.length) fc.append(svGuideWrites(uniq, true)); else fc.append(el("div", "svhint", "everything is placed"));
  out.append(fc);
  return out;
}

function svGuideWorld(g, after) {
  const out = el("div", "sv");
  const order = (g.parts || []).map((p) => p.name);
  const rank = (d) => (d.after ? order.indexOf(d.after) : 1e9);
  const list = g.world.discoveries.filter((d) => after === "*" || (after === "" ? !d.after : d.after === after))
    .sort((a, b) => rank(a) - rank(b) || a.index - b.index);
  const c = svCard(after === "*" ? "All discoveries" : after ? `Discoveries reachable after “${after}”` : "Discoveries not placed yet",
    `${list.length} — deadline = the game's own story milestone after which it counts as found late (StoryProgress); `
    + "'after' = the story area that makes it reachable (hand column, names/guide_world.tsv)");
  c.append(svTable(["#", "discovery", "deadline", "altitude", "during", "also", "note"], list.map((d) => ({
    cells: [String(d.index), link(`${d.name} — ${d.subtitle}`, svBitHash("flag", d.flag)), svMilestoneName(g, d.deadline),
            d.pos ? String(Math.round(d.pos.alt)) : "?", d.after || "-",
            [...d.items.map((x) => "item " + x.item.replace(/ \[\d+\]$/, "")), ...d.writes.map((w) => `${w.action} ${w.id}`)].join(", "),
            { t: d.note, cls: "dim" }] }))));
  out.append(c);
  return out;
}

const SAVEWALK = {
  form: true,
  async nav() {
    const ul = $("#nav");
    ul.textContent = "";
    try { if (!SV.guide) SV.guide = await svGet("/api/save/guide"); await svBitsLoad(); }
    catch (e) { ul.append(el("li", "svempty", e.message)); return; }
    const g = SV.guide, bits = svAllBits();
    const mains = g.parts.filter((p) => p.kind === "main").map((p) => p.name);
    const sides = g.parts.filter((p) => p.kind === "side").map((p) => p.name);
    const key = KEY ? decodeURIComponent(KEY) : "";
    const modes = el("li", "svbfli");
    const seg = el("div", "svbf");
    for (const [k, label] of [["play", "Playthrough"], ["story", "Story"], ...sides.map((n) => ["thread:" + n, n])]) {
      const b = el("button", "svchip" + (SV.gmode === k ? " on" : ""), label);
      b.onclick = () => {
        SV.gmode = k;
        try { localStorage.setItem("svGuideMode", k); } catch (e) { /* ignore */ }
        if (k.startsWith("thread:")) location.hash = "savewalk/" + svEnc(k); else SAVEWALK.nav();
      };
      seg.append(b);
    }
    modes.append(seg);
    ul.append(modes);
    const row = (k, text, sub, cls) => {
      const li = el("li", "svrow " + (cls || "") + (k === key ? " on" : ""));
      li.append(el("span", "", text));
      if (sub) li.append(el("div", "subline", sub));
      li.onclick = () => { location.hash = "savewalk/" + svEnc(k); };
      ul.append(li);
    };
    if (SV.gmode.startsWith("thread:")) {
      const t = SV.gmode.slice(7);
      ul.append(el("li", "group", t));
      row("thread:" + t, `all of ${t}`, "", "svarea");
      return;
    }
    const groups = Object.fromEntries(g.sections.flatMap((s) => s.groups).map((x) => [x.name, x]));
    const sideCount = (t, m) => {
      const ids = new Set(bits.filter((b) => b.part === t && b.during === m).map((b) => b.id));
      if (t === "World map") for (const d of g.world.discoveries) if (d.after === m) ids.add(d.flag);
      return ids.size;
    };
    ul.append(el("li", "group", "Main story"));
    mains.forEach((m, k) => {
      const own = bits.filter((b) => b.part === m).length;
      const gr = groups[m];
      const pieces = SV.gmode === "play" ? sides.map((t) => [t, sideCount(t, m)]).filter(([, n]) => n) : [];
      if (!gr && !own && !pieces.length) return;
      row("part:" + m, `Part ${svRoman(k + 1)} · ${m}`,
          [gr ? `${gr.steps.length} steps` : "", own ? `${own} bits tagged` : ""].filter(Boolean).join(" · "), "svarea");
      for (const [t, n] of pieces) row(`side:${t}:${m}`, `↳ ${t}`, `${n}`, "svworld");
    });
    const todo = mains.filter((m) => !groups[m] && !bits.some((b) => b.part === m || b.during === m));
    if (todo.length) ul.append(el("li", "svempty", `${todo.length} more parts in names/parts.tsv, nothing tagged yet (next: ${todo[0]})`));
    if (SV.gmode === "play") {
      const unplaced = g.world.discoveries.filter((d) => !d.after).length;
      if (unplaced) row("side:World map:", "World map: not placed yet", `${unplaced} discoveries`, "svworld");
    }
  },
  async open() {
    GRID = null; DATA = null; SV.cur = null;
    $("#modbar").hidden = true;
    const h = $("#head");
    h.textContent = "";
    try { await svLoadLocs(); SV.guide = await svGet("/api/save/guide"); await svBitsLoad(); }
    catch (e) { h.append(el("h2", "", "Walkthrough"), svErr(e.message)); return; }
    SAVEWALK.render();
    svAside(null);
  },
  render() {
    const g = SV.guide, h = $("#head"), bits = svAllBits();
    const y = h.scrollTop;
    h.textContent = "";
    const mains = g.parts.filter((p) => p.kind === "main").map((p) => p.name);
    let key = KEY ? decodeURIComponent(KEY) : "";
    if (!/^(part|side|thread):/.test(key)) key = "part:" + mains[0];
    h.append(svBitFilterBar(() => { SAVEWALK.render(); }));
    const [kind, ...rest] = key.split(":");
    if (kind === "part") {
      const m = rest.join(":"), k = mains.indexOf(m);
      const gr = g.sections.flatMap((s) => s.groups).find((x) => x.name === m);
      h.append(el("h2", "", `Part ${svRoman(k + 1)} — ${m}`),
               el("p", "", gr ? `${gr.steps.length} steps · maps ${gr.maps.join(" ")}`
                               : "No steps written for this part yet, only the flags tagged with it"));
      if (gr) h.append(svGuideArea(g, gr));
      h.append(svPartBits(bits.filter((b) => b.part === m), `Bits tagged “${m}”`, "part = this main part, on the bits page"));
    } else if (kind === "side") {
      const [t, m] = [rest[0], rest.slice(1).join(":")];
      h.append(el("h2", "", m ? `${t} — during ${m}` : `${t} — not placed yet`));
      if (t === "World map") h.append(svGuideWorld(g, m));
      h.append(svPartBits(bits.filter((b) => b.part === t && b.during === m), `Bits tagged “${t}”${m ? " during " + m : ""}`, ""));
    } else {
      const t = rest.join(":");
      h.append(el("h2", "", t), el("p", "", "the whole thread on one page, by the main part it is done during"));
      if (t === "World map") h.append(svGuideWorld(g, "*"));
      const tagged = bits.filter((b) => b.part === t);
      for (const m of [...mains, ""]) {
        const list = tagged.filter((b) => (b.during || "") === m);
        if (list.length) h.append(svPartBits(list, m ? `during ${m}` : "during: not set", ""));
      }
      if (!tagged.length && t !== "World map") h.append(el("p", "svhint", `no bit has part “${t}” yet: set it on the bits page`));
    }
    h.scrollTop = y;
  },
  detail() { return null; },
  aside() {
    const d = document.createElement("div");
    d.append(el("h3", "", "Walkthrough"), el("p", "note",
      "Playthrough: each main part (names/parts.tsv order), then the side-thread pieces done during it. Story: main parts only. "
      + "A side thread (World map, Moonfish …) on its own: one page. A bit's part / during are set on its bits page. "
      + "★ = one of the game's 20 story milestones."));
    return d;
  },
};

// ------------------------------------------------------------------ scripts + bits: the field scripts as data (viewer/scriptapi.py)
// `scripts`: every me*.sct with what it writes / reads in memory and its dialogue, label by label.
// `bits`: every flag / event byte with who writes it, who reads it (and the lines that read gates), per-map names,
// and where the walkthrough saw it change.  Both from the disc, no save needed.
SV.sx = { list: null, cur: null, open: new Set(), all: false, data: null };

// The bit filter, shared by both views and remembered per browser: categories (from the block map) + "hide noise"
// (the cutscene bracket and bookkeeping bits dozens of scripts touch -- scriptapi.is_noise; story flags never are).
const SV_CATS = [["story", "Story"], ["places", "Places & progress"], ["world", "World map"], ["collect", "Chests & collectibles"],
                 ["system", "System"], ["scratch", "Per-map scratch"], ["events", "Event bytes"], ["minimap", "Minimap"], ["other", "Other"]];
const SV_STORY_CATS = ["story", "places", "world"];
SV.bf = (() => {
  try {
    const j = JSON.parse(localStorage.getItem("svBitFilter") || "null");
    if (j) return { cats: new Set(j.cats), noise: j.noise };
  } catch (e) { /* no storage: defaults */ }
  return { cats: new Set(SV_CATS.map((c) => c[0])), noise: true };
})();
const svBfSave = () => { try { localStorage.setItem("svBitFilter", JSON.stringify({ cats: [...SV.bf.cats], noise: SV.bf.noise })); } catch (e) { /* ignore */ } };
const svBfShow = (b) => SV.bf.cats.has(b.cat) && !(SV.bf.noise && b.noise);

function svBitFilterBar(onchange) {
  const box = el("div", "svbf");
  const chips = el("div", "svbfchips");
  for (const [k, label] of SV_CATS) {
    const c = el("button", "svchip" + (SV.bf.cats.has(k) ? " on" : ""), label);
    c.onclick = () => { if (SV.bf.cats.has(k)) SV.bf.cats.delete(k); else SV.bf.cats.add(k); svBfSave(); onchange(); };
    chips.append(c);
  }
  const story = button("story only", () => { SV.bf.cats = new Set(SV_STORY_CATS); svBfSave(); onchange(); });
  const all = button("all", () => { SV.bf.cats = new Set(SV_CATS.map((c) => c[0])); svBfSave(); onchange(); });
  const nz = el("label", "svchk");
  const cb = el("input"); cb.type = "checkbox"; cb.checked = SV.bf.noise;
  cb.onchange = () => { SV.bf.noise = cb.checked; svBfSave(); onchange(); };
  nz.append(cb, " hide noise");
  nz.title = "the cutscene bracket (1024 1087 1094) and system / scratch / unnamed bits or bytes touched by 40+ scripts";
  box.append(chips, story, all, nz);
  return box;
}
SV.bx = { flags: null, events: null };

const svBitHash = (kind, id) => `savebits/${kind}:${id}`;
const svActTag = { set: "+ set", clear: "− clear", toggle: "± toggle", write: "= write", test: "? read" };

function svScriptItem(it) {
  if (it.t === "line") {
    const row = el("div", "svline");
    if (it.speaker) row.append(el("span", "svwho", it.speaker));
    row.append(el("span", "svsay", it.text));
    return row;
  }
  const row = el("div", "svsite " + it.action);
  const what = it.kind === "flag" ? `flag ${it.id}` : `byte ${svHex(it.id, 3)}`;
  let tail = "";
  if (it.action === "test") tail = `${it.op === "scptIf" ? "if" : it.op} ${it.expr}`;
  else if (it.value !== "") tail = `:= ${it.value}`;
  else if (it.op) tail = `by ${it.op}`;
  row.append(el("span", "svact", svActTag[it.action] || it.action), " ", link(what, svBitHash(it.kind, it.id), "svbit"),
             " ", el("span", "svname" + (it.local ? " local" : ""), it.name || "unnamed"));
  if (tail) row.append(el("code", "", " " + tail));
  if (it.cond) row.append(el("div", "svcond", "when " + it.cond));
  if (it.gated) row.append(el("div", "svgated", "→ gates: " + it.gated));
  return row;
}

function svScriptPage(d) {
  const out = el("div", "sv");
  out.append(svBitFilterBar(() => SCRIPTS.render()));
  const shown = d.memory.filter(svBfShow);
  const mem = svCard("Memory", `${shown.length} of ${d.memory.length} bits / bytes shown — writes first; names in blue are this map's own meaning (flags.tsv local rows)`);
  const rows = [...shown].sort((a, b) => (b.set + b.clear > 0) - (a.set + a.clear > 0) || a.kind.localeCompare(b.kind) || a.id - b.id);
  const t = svTable(["bit", "meaning", "writes", "reads", "block", "labels"], rows.map((m) => ({
    cells: [link(m.kind === "flag" ? String(m.id) : svHex(m.id, 3), svBitHash(m.kind, m.id)),
            { t: m.name || "unnamed", cls: m.local ? "local" : m.name ? "" : "dim" },
            [m.set ? `set ${m.set}` : "", m.clear ? `clear ${m.clear}` : "", m.values.length ? `= ${m.values.join("/")}` : ""].filter(Boolean).join(" · ") || "-",
            m.test ? String(m.test) : "-", m.block, { t: m.labels.join(" "), cls: "dim" }] })));
  mem.append(t);
  out.append(mem);
  const lc = svCard("Labels", `${d.labels.length} — decoded by sctdis: each label lists its instructions' sites and lines in the order the VM runs them; `
    + "labels sit in file order, each runs when its trigger fires; “when” is the If / Switch gate inside the label (a caller's gate is not included)");
  const tools = el("div", "svpreset");
  const all = el("label", "svchk");
  const cb = el("input"); cb.type = "checkbox"; cb.checked = SV.sx.all;
  cb.onchange = () => { SV.sx.all = cb.checked; SCRIPTS.render(); };
  all.append(cb, " show labels without memory sites");
  tools.append(all);
  lc.append(tools);
  for (const L of d.labels) {
    const items = L.items.filter((it) => it.t !== "site" || svBfShow(it));
    const nSites = items.filter((it) => it.t === "site").length;
    if (!SV.sx.all && !nSites) continue;
    const det = el("details", "svlabel " + L.kind);
    const key = d.name + ":" + L.name;
    det.open = SV.sx.open.has(key) || (nSites > 0 && L.kind === "code");
    det.ontoggle = () => { if (det.open) SV.sx.open.add(key); else SV.sx.open.delete(key); };
    const sum = el("summary", "", `${L.name}${L.aliases && L.aliases.length ? " = " + L.aliases.join(" = ") : ""}${L.event ? " · event " + L.event : ""} · ${L.kind} · ${nSites} site${nSites === 1 ? "" : "s"}`
      + (nSites < L.n_sites ? ` (+${L.n_sites - nSites} filtered)` : "") + (L.opens ? ` — “${L.opens.slice(0, 80)}”` : ""));
    if (L.trigger) sum.append(el("div", "svtrigger", "▸ " + L.trigger));
    det.append(sum);
    const body = el("div", "svlabelbody");
    for (const it of items) body.append(svScriptItem(it));
    if (!items.length) body.append(el("div", "svhint", "(no memory site, no dialogue)"));
    det.append(body);
    lc.append(det);
  }
  out.append(lc);
  return out;
}

const SCRIPTS = {
  form: true,
  async nav() {
    const ul = $("#nav");
    ul.textContent = "";
    try { if (!SV.sx.list) SV.sx.list = (await svGet("/api/save/scripts")).scripts; }
    catch (e) { ul.append(el("li", "svempty", e.message)); return; }
    const f = $("#navfilter").value.trim().toLowerCase();
    const cur = KEY ? decodeURIComponent(KEY) : "";
    const top = el("li", "group svtop");
    top.append(el("span", "", `scripts · ${SV.sx.list.length}`));
    ul.append(top);
    let lastArea = "";
    const list = [...SV.sx.list].sort((a, b) => (a.debug - b.debug) || ((a.stage ?? 999) - (b.stage ?? 999)) || a.name.localeCompare(b.name));
    for (const s of list) {
      if (f && !`${s.name} ${s.area} ${s.map}`.toLowerCase().includes(f)) continue;
      const area = s.debug ? "developer debug scripts" : s.area;
      if (area !== lastArea) { ul.append(el("li", "group", area)); lastArea = area; }
      const li = el("li", "svrow" + (s.name === cur ? " on" : "") + (s.writes_bits ? "" : " quiet"));
      li.append(el("span", "", s.name), el("span", "n", s.writes_bits ? `${s.writes_bits} bits` : ""));
      li.append(el("div", "subline", `${s.sets} set · ${s.clears} clear · ${s.tests} read · ${s.lines} lines`));
      li.onclick = () => { location.hash = "scripts/" + svEnc(s.name); };
      ul.append(li);
      if (s.name === cur) requestAnimationFrame(() => li.scrollIntoView({ block: "nearest" }));
    }
  },
  async open() {
    GRID = null; DATA = null; SV.cur = null;
    $("#modbar").hidden = true;
    const h = $("#head");
    h.textContent = "";
    const name = KEY ? decodeURIComponent(KEY) : "";
    if (!name) {
      h.append(el("h2", "", "Script explorer"),
               el("p", "", "The field scripts (field/meNNNx.sct, one per map) are where the story and world flags are written. "
                 + "Pick a script on the left: what it writes and reads in memory, and its dialogue, label by label, decoded "
                 + "instruction by instruction (tools/gamedata/sctdis.py) with what starts each label and the condition on each site. "
                 + "The first load decodes all 258 scripts (a few seconds from the disassembler's cache)."));
      return;
    }
    h.append(el("h2", "", `${name} · loading…`));
    try { SV.sx.data = await svGet("/api/save/script?name=" + svEnc(name)); } catch (e) { h.textContent = ""; h.append(svErr(e.message)); return; }
    SCRIPTS.render();
    svAside(null);
  },
  render() {
    const d = SV.sx.data;
    const h = $("#head");
    const y = h.scrollTop;
    h.textContent = "";
    h.append(el("h2", "", `${d.name} — ${d.area}`),
             el("p", "", `map ${d.map}${d.debug ? " · developer debug script" : ""}`
               + (d.chains.length ? " · chains into: " : "")));
    if (d.chains.length) { const p = h.lastChild; d.chains.forEach((c, k) => { p.append(k ? ", " : "", link(c, "scripts/" + c)); }); }
    h.append(svScriptPage(d));
    h.scrollTop = y;
  },
  detail() { return null; },
  aside() {
    const d = document.createElement("div");
    d.append(el("h3", "", "Script explorer"), el("p", "note",
      "+ set / − clear / = write: the script changes that bit or byte; ? read: it tests it (the line after → is what that "
      + "test gates). ▸ under a label: what starts it (map load, the main loop, an A-button / walk-into event number, a caller). "
      + "“when”: the path condition inside the label. Click a bit for its page: every script that writes or reads it."));
    return d;
  },
};

async function svBitsLoad() {
  if (!SV.bx.flags) {
    const [f, e] = await Promise.all([svGet("/api/save/bits?kind=flag"), svGet("/api/save/bits?kind=event")]);
    SV.bx.flags = f.bits; SV.bx.events = e.bits; SV.bx.blocks = f.blocks;
  }
}


// The hand fields of names/flags.tsv for one bit, edited in place (POST /api/save/flagrow: the server rewrites the
// bit's row, or adds one, validates the whole file, and reloads the names).
function svBitEditForm(c, kind, id) {
  const card = svCard("Your notes", "kept in names/flags.tsv; part and during place it in the walkthrough");
  const cur = c.named || {};
  const meta = c.edit || { parts: [], statuses: [], categories: [] };
  const f = el("div", "svedit");
  const field = (label, input) => { const l = el("label", "svf"); l.append(el("span", "svl", label), input); f.append(l); return input; };
  const txt = (v, wide) => { const i = el("input"); i.type = "text"; i.value = v || ""; if (wide) i.className = "wide"; return i; };
  const sel = (opts, v, blank) => {
    const x = el("select");
    if (blank !== undefined) x.append(Object.assign(el("option", "", blank), { value: "" }));
    for (const o of opts) x.append(Object.assign(el("option", "", o), { value: o }));
    x.value = v || ""; return x;
  };
  const name = field("name", txt(cur.name, true));
  const status = field("status", sel(meta.statuses, cur.status || "candidate"));
  const cat = field("category", sel(meta.categories, cur.category || "story"));
  const scope = field("scope", txt(cur.scope || "global"));
  const mains = meta.parts.filter((p) => p.kind === "main").map((p) => p.name);
  const sides = meta.parts.filter((p) => p.kind === "side").map((p) => p.name);
  const part = el("select");
  part.append(Object.assign(el("option", "", "(none)"), { value: "" }));
  const og1 = el("optgroup"); og1.label = "main parts"; for (const n of mains) og1.append(Object.assign(el("option", "", n), { value: n }));
  const og2 = el("optgroup"); og2.label = "side threads"; for (const n of sides) og2.append(Object.assign(el("option", "", n), { value: n }));
  part.append(og1, og2, Object.assign(el("option", "", "+ new part…"), { value: "__new" }));
  part.value = cur.part || "";
  field("part", part);
  const newName = txt(""), newKind = sel(["side", "main"], "side");
  const newBox = el("span", "svnewpart"); newBox.append(newName, newKind); newBox.hidden = true;
  f.append(newBox);
  part.onchange = () => { newBox.hidden = part.value !== "__new"; };
  const during = field("during", sel(mains, cur.during, "(the part itself)"));
  during.title = "for a side-thread bit: the main part it is done during (where it shows in the playthrough)";
  const group = field("group", txt(cur.group));
  const ev = el("textarea"); ev.rows = 2; ev.value = cur.evidence || ""; field("evidence", ev);
  const msg = el("div", "svhint");
  const save = button("Save the notes", async () => {
    save.disabled = true;
    const body = { kind, id, name: name.value, status: status.value, category: cat.value, scope: scope.value,
                   part: part.value === "__new" ? newName.value : part.value, during: during.value, group: group.value, evidence: ev.value };
    if (part.value === "__new") body.new_part_kind = newKind.value;
    try {
      await svPost("/api/save/flagrow", body);
      SV.bx.flags = null; SV.guide = null;
      msg.textContent = "saved";
      await BITS.open(); await BITS.nav();
    } catch (e) { msg.textContent = "not saved: " + e.message; save.disabled = false; }
  });
  save.classList.add("primary");
  card.append(f, save, msg);
  if (!c.named) card.append(el("div", "svhint", "no row yet: saving creates one (a bit inside a range row gets its own row, which overrides the range)"));
  return card;
}

const BITS = {
  form: true,
  async nav() {
    const ul = $("#nav");
    ul.textContent = "";
    try { await svBitsLoad(); } catch (e) { ul.append(el("li", "svempty", e.message)); return; }
    const f = $("#navfilter").value.trim().toLowerCase();
    const cur = KEY ? decodeURIComponent(KEY) : "";
    const top = el("li", "group svtop");
    top.append(el("span", "", `bits · ${SV.bx.flags.length} flags · ${SV.bx.events.length} bytes`));
    ul.append(top);
    const fb = el("li", "svbfli");
    fb.append(svBitFilterBar(() => BITS.nav()));
    ul.append(fb);
    const groups = [["flag", SV.bx.flags], ["event", SV.bx.events]];
    let shown = 0, hidden = 0;
    for (const [kind, list] of groups) {
      let lastBlock = "";
      for (const b of list) {
        const key = `${kind}:${b.id}`;
        if (!svBfShow(b)) { hidden++; continue; }
        if (f && !`${b.id} ${kind === "event" ? svHex(b.id, 3) : ""} ${b.name} ${b.block} ${b.areas}`.toLowerCase().includes(f)) continue;
        if (++shown > 1500) break;
        const blk = kind === "event" ? "event bytes" : b.block;
        if (blk !== lastBlock) { ul.append(el("li", "group", blk)); lastBlock = blk; }
        const li = el("li", "svrow" + (key === cur ? " on" : "") + (b.status ? " named" : ""));
        li.append(el("span", "", `${kind === "event" ? svHex(b.id, 3) : b.id} ${b.name ? b.name.replace(/ +\|.*$/, "").slice(0, 60) : ""}`),
                  el("span", "n", [b.n_set ? "w" + (b.n_set + b.n_clear) : "", b.n_test ? "r" + b.n_test : ""].filter(Boolean).join(" ")));
        li.title = `${b.spread} script${b.spread === 1 ? "" : "s"} touch it · ${b.cat}${b.noise ? " · noise" : ""}`;
        li.onclick = () => { location.hash = svBitHash(kind, b.id); };
        ul.append(li);
        if (key === cur) requestAnimationFrame(() => li.scrollIntoView({ block: "nearest" }));
      }
    }
    if (shown > 1500) ul.append(el("li", "svempty", "… type in the filter to narrow"));
    top.firstChild.textContent += ` · ${hidden} filtered out`;
  },
  async open() {
    GRID = null; DATA = null; SV.cur = null;
    $("#modbar").hidden = true;
    const h = $("#head");
    h.textContent = "";
    const key = KEY ? decodeURIComponent(KEY) : "";
    const m = /^(flag|event):(\d+)$/.exec(key);
    if (!m) {
      h.append(el("h2", "", "Flags"),
               el("p", "", "Every flag bit and event byte the scripts touch or names/flags.tsv names. Pick one (filter by number, "
                 + "name, block or area): who writes it, who reads it and what the read gates, its per-map meanings, and where "
                 + "the walkthrough saw it change."));
      return;
    }
    const [kind, id] = [m[1], +m[2]];
    h.append(el("h2", "", kind === "flag" ? `flag ${id}` : `event byte ${svHex(id, 3)}`));
    let c;
    try { c = await svGet(`/api/save/bit?kind=${kind}&id=${id}`); } catch (e) { h.append(svErr(e.message)); return; }
    const out = el("div", "sv");
    const top = svCard((c.named && c.named.name) || (kind === "flag" ? "unnamed flag" : "unnamed byte"),
      kind === "flag" ? `${svHex(id, 3)} · word ${id >> 5} bit ${id & 31}${c.block ? " · block " + c.block.block : ""}` : `event block +${svHex(id, 3)}`);
    if (c.locals && c.locals.length) {
      top.append(el("h4", "", "per map (area-local bit: one meaning per map)"));
      top.append(svTable(["map", "meaning here", "status"], c.locals.map((l) => ({ cells: [l.map, l.name, l.status] }))));
    }
    if (c.walk && c.walk.length) {
      top.append(el("h4", "", "seen in play"));
      for (const w of c.walk || [])
        top.append(el("div", "", `walkthrough ${w.from} → ${w.to}: ${w.on === undefined || w.on === null ? "= " + w.value : w.on ? "set" : "cleared"}: ${w.note}`));
      if (c.walk_state && c.walk_state.length) top.append(el("div", "svhint", `set at checkpoints: ${c.walk_state.join(", ")}`));

    }
    out.append(top);
    out.append(svBitEditForm(c, kind, id));
    const body = el("div", "svcard svctxmain");
    svCtxRender(c, body, kind, id);
    out.append(body);
    for (const a of body.querySelectorAll(".svtesthead, h4")) {     // script names -> the script page
      const mm = /\b(me\d{3}[a-z])\b/i.exec(a.textContent);
      if (mm) a.append(" ", link("→ open script", "scripts/" + mm[1]));
    }
    h.append(out);
    svAside(null);
  },
  detail() { return null; },
  aside() {
    const d = document.createElement("div");
    d.append(el("h3", "", "Flags"), el("p", "note",
      "w = script sites that write it, r = sites that read it. A bit with no script site is written by game code "
      + "(chests, minimaps, discoveries ...) or by nothing. Scratch bits 1856-1950 mean something different on each map."));
    return d;
  },
};

const SAVEVIEWS = { saveedit: SAVEEDIT, savediff: SAVEDIFF, savewalk: SAVEWALK, scripts: SCRIPTS, savebits: BITS };
window.addEventListener("beforeunload", (e) => {
  if (!svDirty()) return;
  e.preventDefault();
  e.returnValue = "";
});
