"use strict";
// Which views there are, the address (#view/key/record), search, theme, start-up.

const VIEWS = { enemies: ENEMIES, actors: ACTORS, models: MODELS, sound: SOUND, areas: AREAS, tables: TABLES, text: TEXT, ...SAVEVIEWS, ...LEVELVIEWS };
const MODES = {
  assets: ["enemies", "actors", "models", "sound", "area", "areas", "tables", "text"],
  save: ["saveedit", "savewalk", "savebits", "savediff", "scripts"],
};
const VIEW_LABELS = { enemies: "Enemies", actors: "Characters", models: "Models", sound: "Music and sounds", area: "Maps in 3D", areas: "Encounters",
  tables: "Items and tables", text: "Dialogue", saveedit: "Edit a save", savewalk: "Walkthrough", savebits: "Flags", savediff: "Compare two saves",
  scripts: "Event scripts" };
const MOVED = { ai: "enemies" };
let MODE = "";
const lastHash = {};           // mode -> where you were
const modeOf = (v) => Object.keys(MODES).find((m) => MODES[m].includes(v));
const asideOf = (v) => (VIEWS[v].aside ? VIEWS[v].aside() : null);

function renderModes() {
  document.body.dataset.mode = MODE;
  document.body.dataset.view = VIEW;
  for (const b of document.querySelectorAll("#modes button")) b.classList.toggle("on", b.dataset.mode === MODE);
  const vb = $("#views");
  vb.textContent = "";
  for (const v of MODES[MODE]) {
    const b = button(VIEW_LABELS[v], () => { KEY = ""; location.hash = v; });
    b.classList.toggle("on", v === VIEW);
    if (v === VIEW) b.setAttribute("aria-current", "page");
    vb.append(b);
  }
}

let ROUTE_REST = "";           // what follows view/key/record (the map viewer's cards: #area/a101b/bit/flag:1555)
let ROUTING = 0;
let OPENED = false;            // the page of VIEW and KEY has finished opening
let OPENING = Promise.resolve();   // one page opens at a time: a slow one that you left must not draw over the next
async function route() {
  const turn = ++ROUTING;
  const parts = location.hash.slice(1).split("/");
  const [asked, key, rec] = parts;
  ROUTE_REST = parts.slice(3).join("/");
  const v = VIEWS[asked] ? asked : MOVED[asked] || "enemies";
  const changed = !OPENED || v !== VIEW || (key || "") !== KEY;
  const from = VIEW;
  if (v !== VIEW) { KEY = key || ""; $("#navfilter").value = ""; } else KEY = key || KEY;
  VIEW = v;
  PICKED = rec === undefined ? null : rec !== "" && !VIEWS[v].textKeys && !isNaN(Number(rec)) ? Number(rec) : decodeURIComponent(rec);
  MODE = modeOf(v);
  lastHash[MODE] = location.hash;
  document.title = `${VIEW_LABELS[v]}: Skies of Arcadia Legends`;
  renderModes();
  $("#main").classList.toggle("formview", !!VIEWS[v].form);
  $("#rowfilter").hidden = !!VIEWS[v].form;
  if (v !== from) {                            // nothing of the last page stays while this one loads
    GRID = null;
    BLOCKNAV = null;
    $("#nav").textContent = $("#detail").textContent = "";
    $("#modbar").hidden = true;
    renderGrid();
    head(VIEW_LABELS[v], "Loading");
  }
  if (changed) {
    if (from && VIEWS[from].bar !== VIEWS[v].bar) $("#modlog").textContent = "";
    DATA = null;
    SORT = { col: -1, dir: 1 };
    $("#rowfilter").value = "";
    const before = OPENING;
    let done;
    OPENING = new Promise((r) => { done = r; });
    await before;
    try {
      if (turn === ROUTING) {
        OPENED = false;
        const wait = setTimeout(() => { if ($("#head").childElementCount) return;
          const w = el("div", "waiting");          // gone as soon as the page puts its own title next to it (style.css)
          w.append(el("h2", "", VIEW_LABELS[v]), el("p", "", "Loading."));
          $("#head").append(w); }, 300);   // slow only after a server start
        try { await VIEWS[v].open(); } finally { clearTimeout(wait); }
        OPENED = turn === ROUTING;
      }
    } catch (e) { GRID = null; head(VIEW_LABELS[v], "This could not be loaded: " + e.message); OPENED = true; } finally { done(); }
    if (turn !== ROUTING) return;              // another link was followed meanwhile
  }
  try { await VIEWS[v].nav(); } catch (e) { $("#nav").textContent = ""; }
  if (turn !== ROUTING) return;
  $("#navfilter").hidden = !$("#navfilter").value && $("#nav").children.length < 14;
  setWidth();
  renderGrid();
  const hasBar = !!VIEWS[v].bar;
  $("#modbar").hidden = !hasBar;
  $("#modlog").hidden = !hasBar || !$("#modlog").textContent;
  if (hasBar) svBar();
  if (!GRID) $("#hidebox").hidden = true;       // a page without a table has nothing to leave out
  const d = $("#detail");
  d.textContent = "";
  d.scrollTop = 0;
  BLOCKNAV = null;                             // the page that owned it is gone
  const body = PICKED === null ? asideOf(v) : VIEWS[v].detail(PICKED);
  document.body.classList.toggle("picked", PICKED !== null && !!body);
  const back = button("Back to the list", () => document.body.classList.remove("picked"));
  back.classList.add("back");
  d.append(back, body || el("div", "empty", PICKED === null ? "Pick a row to see it here." : "There is nothing with this address."));
}

// ---------------------------------------------------------------- column width, one per section
const widthKey = () => "width-" + (VIEW === "area" ? "maps" : MODE);
function setWidth() {
  let w = null;
  try { w = localStorage.getItem(widthKey()); } catch (e) { /* private window */ }
  if (w) $("#app").style.setProperty("--detail", Math.max(260, Math.min(innerWidth - 560, +w)) + "px");
  else $("#app").style.removeProperty("--detail");
}
function initGutter() {
  const g = $("#gutter");
  g.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    g.classList.add("dragging");
    document.body.classList.add("resizing");
    const move = (ev) => { try { localStorage.setItem(widthKey(), Math.round(innerWidth - ev.clientX)); } catch (x) { /* private window */ } setWidth(); };
    const up = () => {
      removeEventListener("pointermove", move);
      removeEventListener("pointerup", up);
      g.classList.remove("dragging");
      document.body.classList.remove("resizing");
    };
    addEventListener("pointermove", move);
    addEventListener("pointerup", up);
  });
  g.addEventListener("dblclick", () => { try { localStorage.removeItem(widthKey()); } catch (e) { /* ignore */ } setWidth(); });
}

// ---------------------------------------------------------------- theme
function initTheme() {
  const b = $("#theme"), root = document.documentElement;
  const say = () => { b.textContent = { light: "Light", dark: "Dark" }[root.dataset.theme] || "Auto"; b.setAttribute("aria-label", `Colours: ${b.textContent}`); };
  b.onclick = () => {
    const next = { undefined: "light", light: "dark", dark: "" }[root.dataset.theme];
    if (next) root.dataset.theme = next; else delete root.dataset.theme;
    try { if (next) localStorage.setItem("theme", next); else localStorage.removeItem("theme"); } catch (e) { /* private window */ }
    say();
  };
  say();
}

// ---------------------------------------------------------------- search over everything
let FIND = null;
async function findIndex() {
  await Promise.all([enemyIndex(), actorIndex(), modelIndex(), tableIndex()]);
  const out = [], add = (kind, name, hash, also) => { if (name) out.push({ kind, name, hash, hay: `${name} ${also || ""}`.toLowerCase() }); };
  const seen = new Set();
  for (const r of ENEMY.rows) if (r.table !== "area" && !seen.has(r.en)) { seen.add(r.en); add("Enemy", r.en || r.name, `enemies/all/${enc(r.file)}:${r.offset}`, r.name); }
  for (const a of INDEX.actors) if (a.label) add("Character", a.label, `actors/all/${enc(a.id)}`, a.id);
  const zones = new Set();
  for (const [id, name] of Object.entries(PLACES)) { const first = !zones.has(name); zones.add(name); if (first) add("Map", name, `area/${id}`, id); }
  for (const n of soundNames()) if (!soundIsEmpty(n)) { const s = soundInfo(n); add(/^m0/.test(n) ? "Music" : "Sound", s.title, `sound/all/${enc(n)}`, `${n} ${usedBy(s).slice(0, 4).join(" ")}`); }
  const tables = INDEX.tables.filter((t) => t.curated && t.label !== "actions" && t.label !== "fld_obj_classes");
  for (const [t, doc] of await Promise.all(tables.map(async (t) => [t, await load(`table_${t.label}.json`)])))
    for (const r of doc.rows) if (r.name) add(tableName(t.label), r.name, `tables/${t.label}/${r.i}`);
  for (const m of INDEX.models) if (LABELS && LABELS[m.path]) add("Model", LABELS[m.path], `models/all/${enc(m.path)}`, m.path);
  if (!SV.cat) SV.cat = await svGet("/api/save/catalog");
  for (const [i, f] of Object.entries(SV.cat.flag_info)) add("Flag", f.name, `savebits/flag:${i}`, `${i} ${f.meaning || ""}`);
  return out;
}
function initFind() {
  const box = $("#findbox"), list = $("#findlist");
  let at = 0, shown = [];
  const close = () => { list.hidden = true; };
  const mark = () => [...list.querySelectorAll("a")].forEach((a, i) => { a.classList.toggle("on", i === at); if (i === at) a.scrollIntoView({ block: "nearest" }); });
  const draw = async () => {
    const words = box.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return close();
    list.hidden = false;
    if (!FIND) {
      list.replaceChildren(el("p", "", "Reading the lists"));
      try { FIND = await (findIndex.going ??= findIndex()); } catch (e) { findIndex.going = null; list.replaceChildren(el("p", "", "Search could not start: " + e.message)); return; }
      return draw();
    }
    const q = words.join(" "), rank = (f) => { const n = f.name.toLowerCase(); return n === q ? 0 : n.startsWith(q) ? 1 : n.includes(q) ? 2 : 3; };
    const per = {};
    shown = FIND.filter((f) => words.every((w) => f.hay.includes(w))).sort((a, b) => rank(a) - rank(b)).filter((f) => (per[f.kind] = (per[f.kind] || 0) + 1) <= 6).slice(0, 40);
    at = 0;
    list.replaceChildren(...shown.map((f) => { const a = link(f.name, f.hash); a.append(el("span", "", f.kind)); a.onclick = close; return a; }));
    if (!shown.length) list.append(el("p", "", "Nothing has that name. Lines of dialogue are searched in the Dialogue view."));
    mark();
  };
  box.oninput = draw;
  box.onfocus = draw;
  box.onkeydown = (e) => {
    if (e.key === "Escape") { close(); box.blur(); }
    else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && shown.length) { e.preventDefault(); e.stopPropagation(); at = (at + (e.key === "ArrowDown" ? 1 : -1) + shown.length) % shown.length; mark(); }
    else if (e.key === "Enter" && shown[at] && !list.hidden) { location.hash = shown[at].hash; close(); box.blur(); }
  };
  addEventListener("pointerdown", (e) => { if (!$("#find").contains(e.target)) close(); });
}

function banner(strong, text) {
  const bar = el("div", "stale");
  bar.append(el("strong", "", strong + " "), text);
  document.body.prepend(bar);
}

(async function main() {
  initTheme();
  initGutter();
  initFind();
  $("#dockstop").onclick = stopAll;
  for (const b of document.querySelectorAll("#modes button"))
    b.onclick = () => { location.hash = lastHash[b.dataset.mode] || MODES[b.dataset.mode][0]; };
  // the page comes fresh from the disk, the server is whatever was started: an old one would answer in old shapes
  const WANT_API = 30;
  try {
    const v = await (await fetch("/api/version", { cache: "no-store" })).json();
    APIV = v.api;
    $("#version").textContent = [v.version, v.language].filter(Boolean).join(", ");
    if (v.api < WANT_API) banner("The server is older than this page.", "Stop viewer/serve.py, start it again, then reload.");
  } catch (e) { banner("The server does not answer.", "Start it with python3 viewer/serve.py, then reload."); return; }
  try {
    LABELS = await (await fetch("/api/labels", { cache: "no-store" })).json();
  } catch (e) {
    LABELS = null;                // never write names over a file that could not be read
    banner("Your names could not be loaded.", "They are safe in names/asset_labels.tsv. Restart the server, then reload.");
  }
  try {
    PLACES = Object.fromEntries((await load("areas.json")).rows.map((a) => [a.area, a.place]).filter((x) => x[1]));
  } catch (e) { banner("There is no game data yet.", "Run python3 viewer/build.py, then reload."); return; }
  $("#navfilter").oninput = () => VIEWS[VIEW].nav();
  $("#rowfilter").oninput = renderGrid;
  $("#hideempty").onchange = renderGrid;
  addEventListener("hashchange", route);
  addEventListener("keydown", (e) => {
    const on = document.activeElement, typing = /^(INPUT|TEXTAREA|SELECT)$/.test(on.tagName);
    if ((e.ctrlKey || e.metaKey) && e.key === "k") { e.preventDefault(); $("#findbox").focus(); $("#findbox").select(); return; }
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "/" && !typing && !$("#rowfilter").hidden) { e.preventDefault(); $("#rowfilter").focus(); return; }
    // up and down walk the table, also while its filter has the focus
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && GRID && VISIBLE.length && (!typing || on.id === "rowfilter")) {
      e.preventDefault();
      const at = VISIBLE.findIndex((r) => GRID.key(r) === PICKED);
      location.hash = GRID.link(VISIBLE[at < 0 ? 0 : Math.min(VISIBLE.length - 1, Math.max(0, at + (e.key === "ArrowDown" ? 1 : -1)))]);
    }
    if ((e.key === "ArrowLeft" || e.key === "ArrowRight") && BLOCKNAV && !typing) { e.preventDefault(); BLOCKNAV(e.key === "ArrowRight" ? 1 : -1); }
  });
  addEventListener("beforeunload", (e) => { if (svDirty()) { e.preventDefault(); e.returnValue = ""; } });
  route();
})();
