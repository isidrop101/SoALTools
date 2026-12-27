"use strict";
// Shared by every view: loading, the table, the lists on the left, labels.
// Presentation only: viewer/build.py and viewer/serve.py read the game's formats.

const $ = (s) => document.querySelector(s);
const hex8 = (n) => "0x" + n.toString(16).toUpperCase().padStart(8, "0");
const el = (tag, cls, txt) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (txt !== undefined) e.textContent = txt;
  return e;
};
const button = (text, onclick, disabled) => {
  const b = el("button", "", text);
  b.onclick = onclick;
  b.disabled = !!disabled;
  return b;
};
const enc = encodeURIComponent;
const link = (txt, hash, cls) => {
  const a = el("a", cls, txt);
  a.href = "#" + hash;
  return a;
};
const cache = new Map();
// build.py may rewrite the data files while the server runs, so they must never come from the browser's HTTP cache.
// `cache: "no-store"` is needed: a hard reload does not reach later fetch() calls in every browser (Firefox).
// The in-process `cache` (the Map) is fine: it lives for one page load.
async function load(path) {
  if (!cache.has(path))
    cache.set(path, (await fetch(`data/${path}`, { cache: "no-store" })).json());
  return cache.get(path);
}

let VIEW = "";           // a key of VIEWS (app.js)
let KEY = "";            // which table / group / area / script
let PICKED = null;       // selected row key within the view
let DATA = null;         // whatever the current view loaded
let SORT = { col: -1, dir: 1 };
let INDEX = {};          // per-view nav data, loaded once
let LABELS = {};         // path -> what it is, curated in names/asset_labels.tsv
                         // null means the load FAILED -- not the same as empty
let APIV = 0;                   // the server's api version, stamped into cacheable URLs
// set by the models view (a container's blocks) or the actors view (an actor's
// meshes) while one is open; the keydown handler calls it for ←/→.  null otherwise.
let BLOCKNAV = null;

// Labels are written to a file in the repository (names/asset_labels.tsv), not to the browser's storage, so that they can be shared.
async function saveLabel(path, label) {
  if (!LABELS) return;                 // never write from a page that never read
  LABELS[path] = label;
  if (!label) delete LABELS[path];
  try {
    await fetch("/api/label", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, label }),
    });
  } catch (e) { /* server gone: the box still shows what was typed */ }
}

function labelBox(path, onsave) {
  const wrap = el("div", "labelbox");
  const input = el("input");
  input.type = "text";
  input.setAttribute("aria-label", "Your name for it");
  input.title = "Saved to names/asset_labels.tsv";
  input.placeholder = "Give it your own name";
  input.value = (LABELS && LABELS[path]) || "";
  const commit = async () => {
    const v = input.value.trim();
    if (v === ((LABELS && LABELS[path]) || "")) return;
    await saveLabel(path, v);
    input.classList.add("saved");
    setTimeout(() => input.classList.remove("saved"), 700);
    onsave && onsave();
  };
  input.onblur = commit;
  input.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); input.blur(); } };
  wrap.append(input);
  return wrap;
}

// ------------------------------------------------------------- world-map grid
// fiel<row><col><variant>.mld -> a clickable 6x7 board under the page heading.
// Variants are the story-state swaps: a 27-entry table in the DOL replaces a
// cell's letter as the plot advances, which is why 27 cells have more than one.
function worldMapGrid(rows) {
  const cells = new Map();                       // "rc" -> [{letter, row}]
  let maxRow = 0, maxCol = 0;
  for (const m of rows) {
    const mt = /^fiel(\d)(\d)([a-z])\.mld$/i.exec(m.path.split("/").pop() || "");
    if (!mt) continue;
    const r = +mt[1], c = +mt[2];
    maxRow = Math.max(maxRow, r); maxCol = Math.max(maxCol, c);
    const k = `${r}${c}`;
    if (!cells.has(k)) cells.set(k, []);
    cells.get(k).push({ letter: mt[3], row: m });
  }
  if (!cells.size) return;

  const board = el("div", "wmgrid");
  board.style.gridTemplateColumns = `repeat(${maxCol + 1}, minmax(0, 1fr))`;
  for (let r = 0; r <= maxRow; r++) {
    for (let c = 0; c <= maxCol; c++) {
      const list = (cells.get(`${r}${c}`) || []).sort((a, b) =>
        a.letter < b.letter ? -1 : a.letter > b.letter ? 1 : 0);
      const cell = el("div", "wmcell" + (list.length ? "" : " empty"));
      cell.append(el("span", "wmid", `${r}${c}`));
      if (!list.length) { board.append(cell); continue; }
      // The label is the container's own internal name -- fldIsland, fldStorm1,
      // fldAsterWall -- which is what the cell actually IS.
      const name = list[0].row.name || "";
      if (name) cell.append(el("span", "wmname", name));
      const vars = el("span", "wmvars");
      for (const v of list) {
        const a = el("b", "wmvar", v.letter);
        a.title = `${v.row.path} · ${v.row.size.toLocaleString()} B`
                + (v.row.name ? ` · ${v.row.name}` : "");
        a.onclick = (ev) => {
          ev.stopPropagation();
          location.hash = `models/${KEY}/${encodeURIComponent(v.row.path)}`;
        };
        vars.append(a);
      }
      cell.append(vars);
      const bytes = list.reduce((n, v) => n + v.row.size, 0);
      cell.append(el("span", "wmsize", `${(bytes / 1024) | 0} KB`));
      board.append(cell);
    }
  }
  const wrap = el("div");
  wrap.append(board,
    el("div", "wmlegend",
       "The sky, one box per map square. Letters are the versions a square has as the story goes on."));
  $("#head").append(wrap);
}

// --------------------------------------------------------------- generic grid
// A view returns {cols, rows, key(row), cell(row, i)} and everything below is
// shared: sorting, filtering, selection, the sticky header.
let GRID = null;
let VISIBLE = [];        // the rows as currently sorted and filtered, for the arrow keys

function renderGrid() {
  const wrap = $("#gridwrap"), table = $("#grid");
  table.textContent = "";
  if (!GRID) { wrap.scrollTop = 0; return; }
  const f = $("#rowfilter").value.trim().toLowerCase();
  const thead = el("thead"), htr = el("tr");
  GRID.cols.forEach((c, i) => {
    const th = el("th", c.cls, c.name + (SORT.col === i ? (SORT.dir > 0 ? " ▲" : " ▼") : ""));
    if (SORT.col === i) th.classList.add("sorted");
    th.onclick = () => { SORT = { col: i, dir: SORT.col === i ? -SORT.dir : 1 }; renderGrid(); };
    htr.append(th);
  });
  thead.append(htr);

  let rows = GRID.rows.slice();
  if (SORT.col >= 0) {
    const k = (r) => GRID.cols[SORT.col].sort ? GRID.cols[SORT.col].sort(r)
                                              : GRID.cell(r, SORT.col);
    rows.sort((a, b) => {
      const x = k(a), y = k(b);
      return (x < y ? -1 : x > y ? 1 : 0) * SORT.dir;
    });
  }
  // space-separated terms, all of which must match; a leading "-" excludes.
  // "field aika" finds the cutscene maps she is bundled into, "-aika" hides them.
  if (f) {
    const terms = f.split(/\s+/).filter(Boolean)
                   .map((t) => t[0] === "-" ? [t.slice(1), false] : [t, true])
                   .filter(([t]) => t);
    rows = rows.filter((r) => {
      const hay = GRID.search(r).toLowerCase();
      return terms.every(([t, want]) => hay.includes(t) === want);
    });
  }
  // a per-view toggle beside the filter -- the models grid uses it to drop the 778
  // containers that hold no geometry (tables, texture sets, archives)
  const box = $("#hidebox");
  box.hidden = !GRID.hide;
  if (GRID.hide) $("#hidetext").textContent = GRID.hideText;
  if (GRID.hide && $("#hideempty").checked) rows = rows.filter((r) => !GRID.hide(r));

  // remembered so the arrow keys can step through exactly what is on screen,
  // in the order it is sorted and filtered into
  VISIBLE = rows.slice(0, 4000);
  const tbody = el("tbody");
  for (const r of VISIBLE) {
    const tr = el("tr");
    if (GRID.key(r) === PICKED) {
      tr.classList.add("on");
      requestAnimationFrame(() => tr.scrollIntoView({ block: "nearest" }));
    }
    GRID.cols.forEach((c, i) => {
      const v = GRID.cell(r, i);
      const td = el("td", (c.cls || "") + (v === 0 || v === "" ? " zero" : ""));
      td.append(v);                      // a text, or a button
      tr.append(td);
    });
    tr.onclick = () => { location.hash = GRID.link(r); };
    tbody.append(tr);
  }
  table.append(thead, tbody);
  $("#count").textContent = (rows.length === GRID.rows.length ? `${rows.length} in all`
    : `${rows.length} of ${GRID.rows.length} shown`) + (rows.length > VISIBLE.length ? `, the first ${VISIBLE.length} listed` : "");
}

function hexdump(bytes, hi = 0, cols = 8) {
  const wrap = el("div", "hex");
  for (let off = 0; off < bytes.length; off += cols) {
    const line = el("div");
    line.append(el("span", "off", "+" + off.toString(16).toUpperCase().padStart(3, "0") + " "));
    let ascii = "";
    for (let i = off; i < off + cols; i++) {
      if (i >= bytes.length) { line.append(el("span", "", "   ")); continue; }
      const b = bytes[i];
      line.append(el("span", "b" + (b === 0 || b === 0xFF ? " z" : i < hi ? " f" : ""),
                     b.toString(16).toUpperCase().padStart(2, "0") + " "));
      ascii += b >= 0x20 && b < 0x7F ? String.fromCharCode(b) : ".";
    }
    line.append(el("span", "asc", " " + ascii));
    wrap.append(line);
  }
  return wrap;
}
const unhex = (s) => s.match(/../g).map((h) => parseInt(h, 16));

function head(title, sub) {
  const h = $("#head");
  h.textContent = "";
  const p = el("p", "", sub ? sub[0].toUpperCase() + sub.slice(1).replace(/\.?$/, ". ") : "");
  const c = el("span", "count");
  c.id = "count";
  p.append(c);
  h.append(el("h2", "", title), p);
}

function navList(items) {  // items: {label, right, hash, on, group, sub, open, title}
  const ul = $("#nav");
  ul.textContent = "";
  const f = $("#navfilter").value.trim().toLowerCase();
  let group = null;
  for (const it of items) {
    if (f && !it.label.toLowerCase().includes(f)) continue;
    if (it.group !== group) { group = it.group; if (group) ul.append(el("li", "group", group)); }
    const li = el("li", (it.on ? "on " : it.dim ? "uncurated " : "")
                      + (it.sub ? "sub " : "") + (it.open !== undefined ? "tree " : "") + (it.cls || ""));
    if (it.title) li.title = it.title;
    // a parent that has children showing gets a twisty, so the two levels read as
    // a tree rather than as a list that grew
    if (it.open !== undefined) li.append(el("span", "twist", it.open ? "▾" : "▸"));
    li.append(el("span", "", it.label), el("span", "n", it.right ?? ""));
    li.onclick = () => location.hash = it.hash;
    ul.append(li);
    if (it.on) requestAnimationFrame(() => li.scrollIntoView({ block: "nearest" }));
  }
}


// A part that most readers skip: closed until asked for.
function more(title, ...kids) {
  const d = el("details", "more");
  d.append(el("summary", "", title), ...kids);
  return d;
}

// English names of the maps ("a101b" -> "Valuan Battleship"), from areas.json
let PLACES = {};
const placeName = (id) => PLACES[id] || PLACES[id.slice(0, 5)] || "";
const mapLink = (id) => link(placeName(id) ? `${placeName(id)} (${id})` : id, `area/${id}`);

// A light or a dark page, for what CSS cannot colour (the 3D views)
const pageIsDark = () => document.documentElement.dataset.theme
  ? document.documentElement.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
