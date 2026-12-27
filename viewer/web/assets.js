"use strict";
// The asset views: enemies, characters, models, encounters, dialogue, item tables.

// ------------------------------------------------------------------- tables
const TABLE_NAMES = { items: "Items", key_items: "Key items", weapons: "Weapons", armor: "Armour", accessories: "Accessories", magic: "Magic and moves",
  actions: "Battle actions", status_effects: "Status effects", party_chars: "Party members", crew: "Crew", vyse_titles: "Vyse's titles",
  bounties: "Bounties", ships: "Enemy ships", player_ships: "Your ships", ship_weapons: "Ship weapons", ship_parts: "Ship parts", ship_items: "Ship items",
  fld_obj_classes: "Map object kinds", sb_bgm_override: "Ship battle music" };
const tableName = (label) => TABLE_NAMES[label] || label;
const tableOrder = Object.keys(TABLE_NAMES);

async function tableIndex() {
  if (INDEX.tables) return;
  const at = (t) => (tableOrder.indexOf(t.label) + 1) || 99;
  INDEX.tables = (await load("index.json")).tables.slice().sort((a, b) => at(a) - at(b));
}

const TABLES = {
  async nav() {
    await tableIndex();
    navList(INDEX.tables.map((t) => ({ label: tableName(t.label), right: t.count, hash: `tables/${t.label}`, on: t.label === KEY,
                                       dim: !t.curated, group: t.curated ? undefined : "Not worked out yet" })));
  },
  async open() {
    await tableIndex();
    if (!INDEX.tables.some((t) => t.label === KEY)) KEY = INDEX.tables[0].label;
    const t = DATA = await load(`table_${KEY}.json`);
    head(tableName(t.label), t.curated ? "Read from the game's program." : "What these numbers mean is not known yet.");
    // a column whose meaning is unknown stays in the details
    const known = t.columns.map((c, k) => [c, k]).filter(([c]) => !t.curated || !/^(\+0x|unk|pad)/.test(c.name));
    GRID = {
      cols: [{ name: "#", cls: "i" }, { name: "name", cls: "name first" }, ...known.map(([c]) => ({ name: c.name.replace(/_/g, " ") }))],
      rows: t.rows,
      key: (r) => r.i,
      link: (r) => `tables/${t.label}/${r.i}`,
      search: (r) => `${r.i} ${r.name}`,
      cell: (r, i) => i === 0 ? r.i : i === 1 ? (r.name || "no name") : r.v[known[i - 2][1]],
    };
  },
  detail(id) {
    const t = DATA, r = t.rows.find((x) => x.i === Number(id));
    if (!r) return null;
    const d = document.createDocumentFragment();
    d.append(el("h3", "", r.name || `${tableName(t.label)} ${r.i}`), el("div", "sub", `${tableName(t.label)}, number ${r.i}`));
    const dl = el("dl");
    t.columns.forEach((c, k) => {
      const dt = el("dt", "", c.name.replace(/_/g, " "));
      dt.title = `+0x${c.off.toString(16).toUpperCase().padStart(2, "0")} ${c.type}`;
      dl.append(dt, el("dd", "", String(r.v[k])));
    });
    d.append(dl, more("Raw record", el("p", "note", `${t.symbol}, address ${hex8(r.addr)}`), hexdump(unhex(r.hex), t.namelen)));
    return d;
  },
};

// ------------------------------------------------------------------ enemies
const EGROUPS = [["all", "All enemies", (r) => r.table !== "area"], ["common", "Common", (r) => r.table === "common"],
                 ["boss", "Bosses", (r) => r.table === "boss"], ["area copies", "Versions kept in a map", (r) => r.table === "area"]];
const ESTAT = [["level", "level"], ["hp", "HP"], ["exp", "EXP"], ["gold", "gold"], ["attack", "attack"], ["defense", "defense"], ["magdef", "magic def."],
               ["will", "will"], ["vigor", "vigor"], ["agile", "agile"], ["quick", "quick"], ["hit_pct", "hit %"], ["dodge_pct", "dodge %"]];
const RESIST = ["green", "red", "purple", "blue", "yellow", "silver", "poison", "death", "stone", "sleep", "confusion", "silence", "fatigue", "weak"];
const enemyKey = (r) => `${r.file}:${r.offset}`;
const enemyByNumber = (id) => ENEMY.rows.find((r) => r.id === id && r.table !== "area");
let ENEMY = null;

async function enemyIndex() {
  [ENEMY, INDEX.ai] = await Promise.all([load("enemies.json"), load("enemy_ai.json"), soundIndex()]);
}

const aiPct = (p) => {
  const v = p * 100;
  return Math.abs(v - Math.round(v)) < 0.05 ? `${Math.round(v)}%` : `${v.toFixed(1)}%`;
};

function aiOutcome(o) {
  const row = el("div", "aiout k-" + o.kind);
  const bar = el("span", "aibar");
  bar.style.setProperty("--w", Math.max(2, Math.round(o.p * 100)) + "%");
  bar.append(el("span", "aipct", aiPct(o.p)));
  row.append(bar);
  const what = el("span", "aimove");
  what.append(el("b", "", o.move));
  if (o.target) what.append(el("span", "aitgt", ` → ${o.target}`));
  what.title = `script entr${o.e.length > 1 ? "ies" : "y"} ${o.e.join(", ")} · ${o.kind}`;
  row.append(what);
  return row;
}

function aiNode(nd) {
  const box = el("div", "ainode");
  if (nd.t === "do") {
    for (const o of nd.out) box.append(aiOutcome(o));
  } else if (nd.t === "if") {
    nd.arms.forEach((a, i) => {
      const h = el("div", "aiwhen", `${i ? "Else if" : "If"} ${a.when}:`);
      h.title = `condition ${a.c}`;
      box.append(h, aiNest(a.node));
    });
    box.append(el("div", "aiwhen other",
                  "Otherwise" + (nd.otherwise ? ` (${nd.otherwise})` : "") + ":"),
               aiNest(nd.else));
  } else if (nd.t === "mix") {
    for (const o of nd.out) box.append(aiOutcome(o));
    for (const a of nd.arms) {
      box.append(el("div", "aiwhen", `${aiPct(a.p)} of the time:`), aiNest(a.node));
    }
  } else if (nd.t === "ref") {
    box.append(el("div", "airef", `→ pattern ${nd.pat} (below)`));
  } else if (nd.t === "next") {
    box.append(el("div", "airef", "→ carry on with the checks below"));
  } else if (nd.t === "raw") {
    box.append(el("div", "airaw", `raw script from entry ${nd.from} — ${nd.why}`));
  }
  return box;
}
const aiNest = (nd) => { const d = aiNode(nd); d.classList.add("nest"); return d; };


function howItFights(r) {
  const own = INDEX.ai.rows.find((x) => enemyKey(x) === enemyKey(r));
  if (!own) return [];
  const s = INDEX.ai.scripts[own.script];
  const out = [el("h4", "", "How it fights")];
  if (s.summary) out.push(el("p", "", s.summary));
  if (!s.full) out.push(el("div", "warn", "Part of its script could not be simplified: " + s.problems.join("; ")));
  const tree = more("Every round, step by step", aiNode(s.tree));
  for (const [k, p] of Object.entries(s.patterns)) tree.append(el("h4", "", `Pattern ${k}`), aiNode(p));
  const tb = el("table", "airawtab");
  for (const e of s.raw) {
    const tr = el("tr");
    tr.append(el("td", "i", String(e.n)), el("td", "", e.text), el("td", "quiet", e.raw));
    tb.append(tr);
  }
  const others = s.users.filter((u) => u.id !== r.id);
  if (others.length) {
    const box = el("div", "xrefs");
    for (const u of others) box.append(link(u.en || u.name, `enemies/all/${enc(u.key)}`));
    tree.append(el("h4", "", "Others that fight the same way"), box);
  }
  tree.append(el("h4", "", "The script itself"), tb);
  return [...out, tree];
}

// The model with its switches and movements, for a page that is about something else.
function modelPanel(path) {
  const box = el("div"), stage = el("div", "stage"), cap = el("div", "note", "Loading the model"), anim = animMenu(stage), opts = viewOptions(stage);
  box.append(stage, opts, anim, more("Export and file", exportButton(stage, () => path), link(path, `models/all/${enc(path)}`), cap));
  stage.blockIndex = 0;
  mountMesh(stage, `/api/mesh?path=${enc(path)}&v=${APIV}`, (s) => {
    cap.textContent = s;
    stage.ready = true;
    opts.apply();
    anim.rebuild();
  });
  return box;
}

const ENEMIES = {
  async nav() {
    await enemyIndex();
    navList(EGROUPS.map(([g, label, f]) => ({ label, right: ENEMY.rows.filter(f).length, hash: `enemies/${g}`, on: g === KEY })));
  },
  async open() {
    await enemyIndex();
    DATA = ENEMY;
    const grp = EGROUPS.find(([g]) => g === KEY) || EGROUPS[0];
    KEY = grp[0];
    head(grp[1], KEY === "area copies" ? "Some maps carry their own version of an enemy, often with other numbers." : "Pick one to see its model, sounds, drops and tactics.");
    GRID = {
      cols: [{ name: "name", cls: "name first" }, ...(KEY === "area copies" ? [{ name: "map", cls: "name" }] : []), { name: "element", cls: "name" },
             ...ESTAT.map((s) => ({ name: s[1] }))],
      rows: DATA.rows.filter(grp[2]),
      key: enemyKey,
      link: (r) => `enemies/${KEY}/${enc(r.file)}:${r.offset}`,
      search: (r) => `${r.en} ${r.name} ${r.element} ${r.file} ${r.areas.map(placeName).join(" ")}`,
      cell: (r, i) => {
        if (i === 0) return r.en || r.name;
        if (KEY === "area copies") { if (i === 1) return r.areas.map((a) => placeName(a) || a).join(", "); i--; }
        return i === 1 ? r.element : r.f[ESTAT[i - 2][0]];
      },
    };
  },
  detail(id) {
    const r = ENEMY.rows.find((x) => enemyKey(x) === id);
    if (!r) return null;
    const base = enemyByNumber(r.id), model = r.model || (base && base.model);
    const d = document.createDocumentFragment();
    d.append(el("h3", "", r.en || r.name),
             el("div", "sub", `${r.name}, ${r.table === "boss" || r.id >= 128 ? "boss" : "common enemy"} number ${r.id}`));
    if (r.global_name) d.append(el("div", "warn", `Only in this map: elsewhere number ${r.id} is "${r.global_name}".`));
    if (model) d.append(modelPanel(model));
    d.append(el("h4", "", "Stats"));
    const st = el("div", "stats");
    for (const [k, label] of [["element", "element"], ...ESTAT]) {
      const c = el("div");
      c.append(el("span", "", label), el("b", "", k === "element" ? r.element : Number(r.f[k]).toLocaleString("en")));
      st.append(c);
    }
    d.append(st);

    const mine = r.global_name ? [] : INDEX.sound.enemies[r.id] || [];
    d.append(el("h4", "", "Sounds"));
    if (mine.length) d.append(soundTable(mine.map((m) => [m.does, m.sound])));
    else d.append(el("p", "note", "None found for it."));

    if (r.actions.length) {
      d.append(el("h4", "", "Moves"));
      const box = el("div", "xrefs"), seen = new Set();
      for (const a of r.actions) {
        const nm = a.link ? a.link.name : `action ${a.id}`;
        if (seen.has(nm)) continue;
        seen.add(nm);
        box.append(a.link && a.link.row >= 0 ? link(nm, `tables/actions/${a.link.row}`) : el("span", "", nm));
      }
      d.append(box);
    }
    if (r.drops.length) {
      d.append(el("h4", "", "Drops"));
      const dl = el("dl");
      for (const dr of r.drops) {
        const dd = el("dd");
        dd.append(dr.link ? link(dr.link.name, `tables/${dr.link.table}/${dr.link.row}`) : `item ${dr.item}`, dr.count > 1 ? ` ×${dr.count}` : "");
        dl.append(el("dt", "", `${dr.pct}%`), dd);
      }
      d.append(dl);
    }
    d.append(...howItFights(r));
    if (r.areas.length) {
      d.append(el("h4", "", "Where"));
      const box = el("div", "xrefs");
      for (const a of r.areas) box.append(mapLink(a));
      d.append(box);
    }
    const res = RESIST.filter((k) => r.f["res_" + k]);
    if (res.length) {
      d.append(el("h4", "", "Resistances"));
      const dl = el("dl");
      for (const k of res) dl.append(el("dt", "", k), el("dd", "", String(r.f["res_" + k])));
      d.append(dl);
    }
    const dl = el("dl");
    for (const f of ENEMY.fields) dl.append(el("dt", "", f.name), el("dd", "", String(r.f[f.name])));
    d.append(more("Raw record", el("p", "note", r.file + (r.offset ? `, at 0x${r.offset.toString(16).toUpperCase()}` : "")), dl, hexdump(unhex(r.hex), 0x15, 8)));
    return d;
  },
};

// -------------------------------------------------------------------- areas
const AREAS = {
  async nav() { navList([]); },
  async open() {
    INDEX.areas ??= (await load("areas.json")).rows;
    DATA = INDEX.areas.filter((a) => a.ect || a.enemies.length);
    head("Encounters", "The maps with random fights or enemies of their own.");
    GRID = {
      cols: [{ name: "place", cls: "name first" }, { name: "map", cls: "name" }, { name: "enemies", cls: "name" }, { name: "encounter tables" }],
      rows: DATA,
      key: (a) => a.area,
      link: (a) => `areas/all/${a.area}`,
      search: (a) => `${a.area} ${placeName(a.area)} ${a.enemies.map((e) => e.en || e.name).join(" ")}`,
      cell: (a, i) => i === 0 ? placeName(a.area) : i === 1 ? a.area : i === 2 ? [...new Set(a.enemies.map((e) => e.en || e.name))].join(", ") : a.ect ? a.ect.length : 0,
    };
  },
  detail(id) {
    const a = DATA.find((x) => x.area === id);
    if (!a) return null;
    const d = document.createDocumentFragment();
    d.append(el("h3", "", placeName(a.area) || a.area), el("div", "sub", `Map ${a.area}`));
    const go = el("div", "xrefs");
    if (a.model) go.append(link("Open the map in 3D", `area/${a.area}`));
    if (a.messages) go.append(link("Its dialogue", `text/${a.messages.split("/")[1].slice(0, -4).toLowerCase()}`));
    d.append(go);
    if (a.enemies.length) {
      d.append(el("h4", "", "Enemies"));
      const dl = el("dl");
      for (const e of a.enemies) {
        dl.append(el("dt", "", `number ${e.id}`));
        const dd = el("dd");
        dd.append(link(e.en || e.name, `enemies/area copies/${encodeURIComponent(
          `field/${a.area}_ep.enp`)}:${e.offset}`));
        dl.append(dd);
      }
      d.append(dl);
    }
    if (a.odd) d.append(el("h4", "", "Encounter table"), el("div", "warn", a.odd));
    if (a.ect) {
      d.append(el("h4", "", "Encounter table"));
      for (const b of a.ect) {
        d.append(el("div", "note", `Block ${b.block}, set ${b.set}: a fight in ${b.rate_pct}% of the checks`));
        const box = el("div", "slots");
        for (const [slot, w] of b.slots) box.append(el("code", "", `${slot}:${w}%`));
        d.append(box);
      }
      d.append(el("p", "note", "Party number and how often it comes. Which enemies are in a party is not known yet."));
    }
    return d;
  },
};

// --------------------------------------------------------------------- text
const isDebug = (m) => m.stem === "me355a" || /^debug/.test(placeName(m.area || "")) ? 1 : 0;       // the developers' own maps go last
// The game's codes in a line: who speaks, a new line, wait for a button, a choice
const spoken = (t) => t.replace(/\\h\(《?([^》)]*)》?\)/g, "$1: ").replace(/\\n/g, "\n").replace(/\\[a-z]/g, "").trim();
const TEXT = {
  async nav() {
    INDEX.text ??= (await load("messages.json")).rows;
    navList(INDEX.text.filter((m) => m.lines).sort((a, b) => isDebug(a) - isDebug(b)).map((m) => ({
      label: m.area && placeName(m.area) ? `${placeName(m.area)} ${m.area.slice(1)}` : m.stem, right: m.lines, hash: `text/${m.stem}`, on: m.stem === KEY,
    })));
  },
  async open() {
    INDEX.text ??= (await load("messages.json")).rows;
    if (!INDEX.text.some((m) => m.stem === KEY)) KEY = INDEX.text.find((m) => m.lines && m.area === "a002a").stem;
    const meta = INDEX.text.find((m) => m.stem === KEY);
    DATA = await load(`messages/${KEY}.json`);
    head((meta.area && placeName(meta.area)) || KEY, `Every line of text in ${meta.file}.`);
    const btn = el("button", "wide", "Search the filter text in every map");
    btn.onclick = TEXT.searchAll;
    $("#head").append(btn);
    GRID = {
      cols: [{ name: "label", cls: "name" }, { name: "offset", cls: "addr" },
             { name: "text", cls: "name text" }],
      rows: DATA.rows.map((r, i) => ({ ...r, i })),
      key: (r) => r.i,
      link: (r) => `text/${KEY}/${r.i}`,
      search: (r) => `${r.label} ${spoken(r.text)}`,
      cell: (r, i) => i === 0 ? r.label : i === 1 ? "0x" + r.offset.toString(16).toUpperCase()
                    : spoken(r.text),
    };
  },
  async searchAll() {
    const q = $("#rowfilter").value.trim().toLowerCase();
    const btnSay = (t) => { $("#head button").textContent = t; };
    if (q.length < 3) { $("#rowfilter").focus(); btnSay("Type at least 3 letters in the filter first"); return; };
    const btn = $("#head button");
    btn.disabled = true;
    btnSay("Searching");
    const hits = [];
    const docs = await Promise.all(INDEX.text.filter((m) => m.lines).map(async (m) => [m, await load(`messages/${m.stem}.json`)]));
    if (!btn.isConnected) return;                    // the reader went elsewhere meanwhile
    for (const [m, doc] of docs) {
      doc.rows.forEach((r, i0) => { if (spoken(r.text).toLowerCase().includes(q)) hits.push({ ...r, i0, stem: m.stem }); });
    }
    head(`"${q}" in every map`, "");
    GRID = {
      cols: [{ name: "place", cls: "name" }, { name: "label", cls: "name" },
             { name: "text", cls: "name text" }],
      rows: hits.map((r, i) => ({ ...r, i })),
      key: (r) => r.i,
      link: (r) => `text/${r.stem}/${r.i0}`,
      search: (r) => `${r.stem} ${r.label} ${r.text}`,
      cell: (r, i) => i === 0 ? placeName("a" + r.stem.slice(2).toLowerCase()) || r.stem : i === 1 ? r.label : spoken(r.text),
    };
    $("#rowfilter").value = "";
    renderGrid();
  },
  detail(id) {
    const r = DATA.rows[Number(id)];
    if (!r) return null;
    const d = document.createDocumentFragment();
    d.append(el("h3", "", r.label || "Text"),
             el("div", "sub", `${KEY}, at 0x${r.offset.toString(16).toUpperCase()}`),
             el("p", "line", spoken(r.text)), more("As it is in the file", el("p", "note", r.text)));
    return d;
  },
};



// ---------------------------------------------------- shared 3-D view furniture
// The models view and the actors view mount the same WebGL stage, so the switches
// and the animation menu live here rather than twice inside one detail closure.

function viewOptions(stage) {
  // `unlit` matters most: several battle stages are night scenes, and a dark model under a lit shader looks
  // untextured until you can see the raw texture colour.
  const opts = el("div", "viewopts");
  const mine = [];
  const toggle = (label, on, set, title) => {
    const lab = el("label", "", "");
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = on;
    cb.onchange = () => stage.ready && set(cb.checked);
    lab.title = title || "";
    lab.append(cb, el("span", "", label));
    opts.append(lab);
    mine.push(cb);
  };
  toggle("Textures", true, (v) => stage.setTextures(v));
  toggle("No shading", false, (v) => stage.setUnlit(v),
         "show the texture colour with no shading");
  toggle("Hit boxes", false, (v) => stage.setVolumes(v),
         "the untextured 8-corner boxes the game uses for hits");
  toggle("Turn", false, (v) => stage.setSpin(v));
  // Re-applied after every load, so it must fire only these four.  Sweeping `querySelectorAll("input")` would also
  // catch the actors view's "only this actor" box, whose handler reloads the model: an infinite loop.
  opts.apply = () => {
    for (const cb of mine) cb.dispatchEvent(new Event("change"));
  };
  return opts;
}

// "Export .glb": the model on screen as glTF 2.0 for Blender -- mesh, textures,
// skeleton, skin and every motion.  The file is built by tools/gamedata/gltf.py behind
// /api/export.glb (the page parses no game format); this only asks and saves it.
// `pathOf()` is the container the stage is showing, which the actors view changes
// per mesh.  The whole-container block exports every model of the container.
function exportButton(stage, pathOf) {
  const row = el("div", "exportrow");
  const btn = el("button", "", "Export .glb");
  btn.title = "mesh, textures, skeleton, skin and motions as glTF 2.0 -- Blender: "
            + "File > Import > glTF 2.0";
  const lab = el("label", "");
  const withMotions = el("input");
  withMotions.type = "checkbox";
  withMotions.checked = true;
  lab.append(withMotions, el("span", "", "with movements"));
  const msg = el("span", "note", "");
  btn.onclick = async () => {
    const b = (stage.blocks || [])[stage.blockIndex || 0];
    if (!b) return;
    const q = new URLSearchParams({
      path: pathOf(), njcm: b.njcm == null ? "all" : String(b.njcm),
      motions: withMotions.checked ? "all" : "none" });
    btn.disabled = true;
    msg.textContent = "Exporting";
    try {
      const r = await fetch("/api/export.glb?" + q);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.status);
      const name = (/filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") || "")
                    || [])[1] || "model.glb";
      const url = URL.createObjectURL(await r.blob());
      const a = el("a");
      a.href = url;
      a.download = name;
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      msg.textContent = `saved ${name}`;
    } catch (e) {
      msg.textContent = "export failed: " + e.message;
    }
    btn.disabled = false;
  };
  row.append(btn, lab, msg);
  return row;
}

function animMenu(stage) {
  const anim = el("div", "anims");
  // What is on screen, so a caller that remounts the stage can put it back:
  // which motion, which frame, and whether it was running. Without these an A/B
  // switch drops you at frame 0 of the rest pose every flip and compares nothing.
  anim.current = -1;
  anim.frame = 0;
  anim.playing = true;
  anim.rebuild = (want, wantFrame, wantPlaying) => {   // one row per NMDM, plus rest
    anim.textContent = "";
    const list = stage.motions || [];
    const bar = el("div", "animbar");
    const slider = el("input");
    slider.type = "range";
    slider.min = 0; slider.max = 100; slider.value = 0; slider.disabled = true;
    const playBtn = el("button", "", "Pause");
    let playing = true;
    const setPlaying = (v) => {
      playing = anim.playing = v;
      playBtn.textContent = v ? "Pause" : "Play";
      stage.setPlaying(v);
    };
    playBtn.onclick = () => setPlaying(!playing);
    bar.append(playBtn, slider);
    const rows = el("div", "animlist");
    const select = (i, btn) => {
      for (const b of rows.children) b.classList.toggle("on", b === btn);
      anim.current = i;
      anim.frame = 0;
      stage.setMotion(i);
      slider.disabled = i < 0;
      if (!playing) setPlaying(true);
    };
    const rest = el("button", "on", "Standing still");
    rest.onclick = () => select(-1, rest);
    rows.append(rest);
    list.forEach((m, i) => {
      const b = el("button", "", `${i + 1} (${(m.frames / 30).toFixed(1)} s)`);
      b.title = `NMDM at 0x${m.offset.toString(16).toUpperCase()}`;
      b.onclick = () => select(i, b);
      rows.append(b);
    });
    stage.onFrame = (f, total) => {
      anim.frame = f;
      if (slider.disabled || slider.dragging) return;
      slider.max = Math.max(total, 1);
      slider.value = f;
    };
    slider.oninput = () => { anim.frame = +slider.value; stage.setFrame(+slider.value); };
    slider.onpointerdown = () => { slider.dragging = true; stage.setPlaying(false); };
    slider.onpointerup = () => { slider.dragging = false; stage.setPlaying(playing); };
    if (list.length) anim.append(el("h4", "", "Movements"), bar, rows);
    // Restore what the caller was looking at. Only a motion the new list
    // actually has: an A/B switch between two models keeps the same list, but a
    // switch that CHANGES the list must not select something that is not there.
    if (want != null && want >= 0 && want < list.length) {
      select(want, rows.children[want + 1]);
      if (wantFrame) {
        anim.frame = wantFrame;
        stage.setFrame(wantFrame);
        // Paused, `onFrame` never fires, so the slider would sit at 0 while the
        // model stands at frame 14 -- the readout contradicting the picture.
        slider.max = Math.max(list[want].frames, 1);
        slider.value = wantFrame;
      }
      if (wantPlaying === false) setPlaying(false);
    }
  };
  return anim;
}

// A picker with an arrow either side -- stepping through a container's cast, or an
// actor's meshes, is the whole job, so ←/→ drive it too (see BLOCKNAV).
function pickerBar(prevTitle, nextTitle) {
  const bar = el("div", "pickbar");
  const prev = el("button", "", "Previous");
  const next = el("button", "", "Next");
  const pick = el("select", "blockpick");
  prev.title = prevTitle;
  next.title = nextTitle;
  bar.append(prev, pick, next);
  bar.prev = prev; bar.next = next; bar.pick = pick;
  return bar;
}

// ------------------------------------------------------------------- actors
// One row per character, not per copy.  A field container ships the cast of its
// cutscenes, so the models grid lists Vyse 243 times; this view lists him once and
// puts what actually differs between the copies -- meshes, skins, faces, motions --
// in the detail pane.
const ACLASSES = ["character", "background", "prop"];

async function actorIndex() {
  INDEX.actors ??= (await load("actors.json")).rows;
}

const ACTORS = {
  async nav() {
    await actorIndex();
    const items = [{ label: "All", right: INDEX.actors.length, hash: "actors/all",
                     on: KEY === "all" || !KEY }];
    for (const c of ACLASSES) {
      const n = INDEX.actors.filter((a) => a.class === c).length;
      if (n) items.push({ label: { character: "People and creatures", background: "Scenery", prop: "Props" }[c], right: n, hash: `actors/${c}`, on: KEY === c });
    }
    const pooled = INDEX.actors.filter((a) => a.pooled).length;
    items.push({ label: "Shared textures", right: pooled, hash: "actors/pooled",
                 on: KEY === "pooled",
                 title: "a shared texture-id space, split by bone topology" });
    navList(items);
  },
  async open() {
    await actorIndex();
    if (!KEY) KEY = "character";
    DATA = KEY === "all" ? INDEX.actors
         : KEY === "pooled" ? INDEX.actors.filter((a) => a.pooled)
         : INDEX.actors.filter((a) => a.class === KEY);
    head("Characters", "Everyone and everything that is copied into the maps, listed once.");
    const several = (d) => Object.keys(d).length;
    GRID = {
      cols: [{ name: "name", cls: "name first" }, { name: "id", cls: "name" }, { name: "models" }, { name: "movements" }, { name: "faces" }, { name: "skins" },
             { name: "triangles" }, { name: "bones" }, { name: "found in" }],
      rows: DATA,
      key: (a) => a.id,
      link: (a) => `actors/${KEY}/${enc(a.id)}`,
      search: (a) => `${a.id} ${a.label} ${a.class} ${a.keys.join(" ")} ${a.containers.join(" ")}`,
      hide: (a) => !a.label, hideText: "Only those with a name",
      cell: (a, i) => i === 0 ? (a.label || "") : i === 1 ? a.id : i === 2 ? a.meshes.length : i === 3 ? a.motions.length : i === 4 ? several(a.faces)
                    : i === 5 ? several(a.skins) : i === 6 ? a.tris : i === 7 ? a.bones : a.containers.length,
    };
  },
  detail(id) {
    const a = INDEX.actors.find((x) => x.id === id);
    if (!a) return null;
    const d = document.createDocumentFragment();
    d.append(el("h3", "", a.label || a.id),
             el("div", "sub",
                `${a.id}, in ${a.containers.length} files`));
    if (a.pooled)
      d.append(el("div", "warn", "Several people share these textures, so some faces below may be of another one."));

    // The 3-D view, over the actor's OWN meshes rather than a container's blocks:
    // the picker is "this character's models", so stepping through it walks the
    // battle model, the event variants and the props that borrow his textures,
    // wherever on the disc each of them happens to live.
    d.append(el("h4", "", "Model"));
    if (!a.meshes.length) d.append(el("div", "note", "No model under this id."));
    else {
    const pickbar = pickerBar("Previous model (left arrow)", "Next model (right arrow)");
    const { prev, next, pick } = pickbar;
    const stage = el("div", "stage");
    const cap = el("div", "note", "Loading the model");
    const anim = animMenu(stage);
    const opts = viewOptions(stage);
    // A container's blocks are already in world coordinates, so mesh.js offers a
    // synthetic "whole container" block that assembles the scene -- useful in the
    // models view, wrong here by default: this view is about ONE actor, and the
    // scene he was copied into is the context, not the subject.
    const solo = el("label", "solo");
    const soloBox = el("input");
    soloBox.type = "checkbox";
    soloBox.checked = true;
    solo.title = "off: draw the whole container this copy came from, around him";
    solo.append(soloBox, el("span", "", "alone"));
    opts.prepend(solo);
    const volBox = [...opts.querySelectorAll("input")]
      .find((c) => c.nextSibling && c.nextSibling.textContent === "Hit boxes");
    let volWanted = false;
    if (volBox) volBox.addEventListener("change", (e) => {
      if (e.isTrusted) volWanted = volBox.checked;
    });
    d.append(pickbar, stage, opts, anim);
    const about = more(`About these ${a.meshes.length} models, and export`, exportButton(stage, () => a.meshes[+pick.value].at[0]), cap);
    a.meshes.forEach((m, i) => {
      const o = document.createElement("option");
      o.value = i;
      o.textContent = `${i + 1} of ${a.meshes.length}: ${m.role}, `
                    + (m.role === "empty" ? "no polygons"
                       : m.role === "hit box" ? "collision box only"
                       : `${m.tris} triangles, ${m.bones} bones`);
      o.title = m.at[0];
      pick.append(o);
    });
    pickbar.hidden = a.meshes.length < 2;
    const arrows = (i) => {
      prev.disabled = i <= 0;
      next.disabled = i >= a.meshes.length - 1;
      prev.onclick = () => showMesh(i - 1);
      next.onclick = () => showMesh(i + 1);
      BLOCKNAV = a.meshes.length > 1
        ? (dir) => { const to = i + dir;
                     if (to >= 0 && to < a.meshes.length) showMesh(to); }
        : null;
    };
    const showMesh = (i) => {
      const m = a.meshes[i];
      if (!m) return;
      stage.ready = false;
      stage.textContent = "";
      stage.blockIndex = 0;
      pick.value = String(i);
      // An NJCM with a bone tree and no polygon chunks is real -- the disc has
      // several under Vyse -- but the mesh API drops it, so mounting would quietly
      // draw the whole container instead.  Say what it is rather than show a lie.
      if (m.role === "empty" && soloBox.checked) {
        cap.textContent = `empty · a bone tree with no polygon chunks · `
                        + `${m.bones} bones · ${m.copies} copies · in ${m.at[0]}`
                        + ` · nothing to draw (untick "alone" to see the`
                        + ` container it sits in)`;
        anim.textContent = "";
        arrows(i);
        return;
      }
      // A hit box only draws under the switch that shows hit boxes, so turn it on
      // rather than present an empty canvas -- and turn it back off afterwards,
      // because leaving it on hangs a grey slab in front of every model that
      // follows.  The switch is restored to whatever the reader last chose
      // themselves: `isTrusted` separates a real click from opts.apply()'s
      // synthetic one.
      if (volBox) volBox.checked = m.role === "hit box" ? true : volWanted;
      // mesh.js sorts a container's blocks by size, so the block wanted here is
      // named by its NJCM offset, not by an index
      stage.pick = soloBox.checked ? (b) => b.njcm === m.at[1]
                                   : (b) => b.block === -1;
      mountMesh(stage, `/api/mesh?path=${encodeURIComponent(m.at[0])}&v=${APIV}`,
                (st) => {
        const shown = (stage.blocks || [])[stage.blockIndex || 0];
        // never let a failed match quietly become "the whole scene" -- that reads
        // as a broken model rather than as the wrong block
        const missed = soloBox.checked && shown && shown.njcm !== m.at[1];
        cap.textContent = `${m.role} · ${m.tris} triangles`
                        + (m.role === "hit box" ? " of art (the collision box is"
                                                  + " drawn instead)" : "")
                        + ` · ${m.bones} bones · `
                        + `${m.copies} identical ${m.copies === 1 ? "copy" : "copies"}`
                        + ` on the disc · shown from ${m.at[0]} · ${st}`
                        + (missed ? " · COULD NOT ISOLATE THIS MESH — showing the"
                                    + " whole container" : "")
                        + (shown && shown.bad
                             ? " · MISPARSED — njcm.py read this block wrong, the"
                               + " coordinates are garbage" : "")
                        + (soloBox.checked ? "" : " · whole container");
        arrows(i);
        stage.ready = true;
        opts.apply();
        anim.rebuild();
      });
    };
    pick.onchange = () => showMesh(+pick.value);
    soloBox.onchange = () => showMesh(+pick.value);
    showMesh(0);

    const mt = el("table", "mini");
    const hr = el("tr");
    for (const h of ["role", "bones", "tris", "copies", "shown from"])
      hr.append(el("th", "", h));
    mt.append(hr);
    a.meshes.forEach((m, i) => {
      const r = el("tr", m.role);
      for (const v of [m.role, m.bones, m.tris, m.copies]) r.append(el("td", "", v));
      const td = el("td", "name");
      td.append(link(m.at[0], `models/all/${encodeURIComponent(m.at[0])}`));
      r.append(td);
      r.onclick = (e) => { if (e.target.tagName !== "A") showMesh(i); };
      mt.append(r);
    });
    about.append(mt);
    d.append(about);
    }

    // Faces are the reason this view exists: they are in the container's texture
    // bank, unreferenced by any model, so nothing that walks the geometry shows them.
    for (const [side, title] of [["faces", "faces"], ["skins", "skins"]]) {
      const names = Object.keys(a[side]).sort();
      if (!names.length) continue;
      const n = names.reduce((t, k) => t + Object.keys(a[side][k]).length, 0);
      d.append(el("h4", "", `${title[0].toUpperCase()}${title.slice(1)} (${n})`));
      const gal = el("div", "gallery");
      for (const name of names)
        for (const [sig, v] of Object.entries(a[side][name])) {
          const fig = el("figure");
          const img = el("img");
          img.loading = "lazy";
          img.src = `/api/texture?path=${encodeURIComponent(v.at[0])}&off=${v.at[1]}`;
          img.title = `${name} · ${v.w}×${v.h} ${v.fmt} · ${v.copies} copies`
                    + ` · ${sig}`;
          fig.append(img, el("figcaption", "", name));
          gal.append(fig);
        }
      d.append(gal);
    }

    const box = el("div", "xrefs");
    for (const c of a.containers) box.append(link(c, `models/all/${enc(c)}`));
    d.append(more(`The ${a.containers.length} files it is in`, box));
    return d;
  },
};

// ------------------------------------------------------------------- models
// The Ninja containers. Only 2,198 of the 2,976 hold geometry -- the rest are the
// `.std` action tables, texture-only sets, `.sst` archives and a handful of scene
// lists -- so every row carries its `kind` and the toggle beside the row filter
// drops everything that is not a model.
function modelOwner(path) {              // whose model a battle file is, by its number
  const m = /\/(mb|mg|cr)(\d{3})/i.exec(path);
  if (!m) return "";
  if (m[1].toLowerCase() === "cr") return (INDEX.crew || [])[+m[2] - 1] || "";
  const e = enemyByNumber(+m[2] + (m[1].toLowerCase() === "mg" ? 128 : 0));
  return e ? e.en || e.name : "";
}
const DIR_NAMES = { ".": "Loose files", battle: "Battle scenes", bchara: "Fighters", beff: "Battle effects", ending: "Ending", field: "Maps", title: "Title screen" };
const modelTitle = (m) => (LABELS && LABELS[m.path]) || modelOwner(m.path) || (m.cast || []).join(", ") || placeName((/a\d{3}[a-z]+/i.exec(m.path) || [""])[0].toLowerCase()) || "";

async function modelIndex() {
  if (!INDEX.models) {
    const [doc, crew] = await Promise.all([load("models.json"), load("table_crew.json"), enemyIndex()]);
    INDEX.crew = crew.rows.map((r) => r.name);
    INDEX.models = doc.rows;
    INDEX.families = doc.families || {};
  }
}

const MODELS = {
  async nav() {
    await modelIndex();
    // Two levels: every directory, and under the open one its families -- what the
    // containers actually are (party, crew, enemy, boss, weapon, stage, effect...),
    // from names/asset_families.tsv. Expanding only the open directory keeps the
    // list to a screen without a collapse widget to maintain.
    const dirs = [...new Set(INDEX.models.map((m) => m.dir))].sort();
    const [openDir] = String(KEY || "").split(":");
    const items = [{ label: "All", right: INDEX.models.length, hash: "models/all",
                     on: KEY === "all" }];
    for (const d of dirs) {
      const mine = INDEX.models.filter((m) => m.dir === d);
      const open = d === openDir;
      items.push({ label: DIR_NAMES[d] || d, right: mine.length, hash: `models/${d}`,
                   on: d === KEY, open });
      if (!open) continue;
      const fams = [...new Set(mine.map((m) => m.family))].filter(Boolean).sort();
      for (const f of fams)
        items.push({ label: f, right: mine.filter((m) => m.family === f).length,
                     hash: `models/${d}:${f}`, on: KEY === `${d}:${f}`, sub: true,
                     title: INDEX.families[f] || "" });
    }
    navList(items);
  },
  async open() {
    await modelIndex();
    if (!KEY) KEY = "all";
    const [dir, fam] = String(KEY).split(":");
    DATA = KEY === "all" ? INDEX.models
         : INDEX.models.filter((m) => m.dir === dir && (!fam || m.family === fam));
    head(fam ? `Models: ${fam}` : KEY === "all" ? "Models" : `Models: ${DIR_NAMES[dir] || dir}`, (fam && INDEX.families[fam]) || "Every model file of the disc.");
    // The world map is not one container: it is a fixed 6x7 grid of
    // fiel<row><col><variant>.mld tiles on a torus, one field actor per cell and
    // a 3x3 resident neighbourhood.  A flat table hides
    // that completely, so this family gets the map drawn as the map.
    if (dir === "field" && fam === "field") worldMapGrid(DATA);
    GRID = {
      cols: [{ name: "name", cls: "name first" }, { name: "file", cls: "name" }, { name: "family", cls: "name" }, { name: "models" }, { name: "movements" },
             { name: "textures" }, { name: "KB" }],
      rows: DATA,
      key: (m) => m.path,
      link: (m) => `models/${KEY}/${enc(m.path)}`,
      search: (m) => `${m.path} ${m.name} ${m.kind} ${m.family} ${(m.cast || []).join(" ")} ${(LABELS && LABELS[m.path]) || ""} ${modelTitle(m)}`,
      hide: (m) => !(m.kind || "").startsWith("model"), hideText: "Only files with a model",
      cell: (m, i) => i === 0 ? modelTitle(m) : i === 1 ? m.path : i === 2 ? (m.family || "") : i === 3 ? (m.counts.NJCM || 0) : i === 4 ? (m.counts.NMDM || 0)
                    : i === 5 ? m.tex : Math.round(m.size / 1024),
    };
  },
  detail(id) {
    const meta = INDEX.models.find((m) => m.path === id);
    if (!meta) return null;
    const d = document.createDocumentFragment();
    d.append(el("h3", "", modelTitle(meta) || id.split("/").pop()),
             el("div", "sub", `${id}, ${Math.round(meta.size / 1024)} KB`),
             labelBox(id, renderGrid));
    const box = el("div", "detailbody");
    d.append(box);
    const gal = el("div", "gallery");
    load(`models/${id.replace(/\//g, "__")}.json`).then((full) => {
      box.textContent = "";
      if (meta.counts.NJCM) {
        // A field container is a map plus a cast of actors, and stepping through
        // them one at a time is the whole job -- so the picker gets arrows either
        // side, and ←/→ drive them (see BLOCKNAV and the keydown handler).
        const pickbar = pickerBar("Previous model (left arrow)", "Next model (right arrow)");
        const { prev, next, pick } = pickbar;
        pickbar.hidden = true;
        const stage = el("div", "stage");
        const cap = el("div", "note", "Loading the model");
        const anim = animMenu(stage);
        const opts = viewOptions(stage);
        box.append(pickbar, stage, opts, anim, more("Export and counts", exportButton(stage, () => id), cap));
        const meshUrl = `/api/mesh?path=${encodeURIComponent(id)}&v=${APIV}`;
        const galleryFor = (blk) => {
          const used = new Set(blk ? blk.textures : []);
          gal.textContent = "";
          const add = (t) => {
            const fig = el("figure");
            const img = el("img");
            img.loading = "lazy";
            img.src = `/api/texture?path=${encodeURIComponent(id)}&off=${t.offset}`
                    + `&v=${APIV}`;
            img.title = `${t.name || ""} ${t.format} ${t.width}×${t.height}`
                      + ` @ 0x${t.offset.toString(16).toUpperCase()}`;
            fig.append(img, el("figcaption", "",
                                t.name || `${t.width}×${t.height} ${t.format}`));
            gal.append(fig);
          };
          const mine = full.textures.filter((t) => used.has(t.offset));
          mine.forEach(add);
          if (mine.length && mine.length < full.textures.length)
            gal.append(el("div", "galnote",
                          `${full.textures.length - mine.length} more in this container`));
          if (!mine.length) full.textures.slice(0, 120).forEach(add);
        };
        const show = (i) => {
          stage.ready = false;
          stage.textContent = "";
          stage.blockIndex = i;
          pick.value = String(i);
          mountMesh(stage, meshUrl, (s) => {
            cap.textContent = s;
            if (!pick.options.length && stage.blocks) {
              stage.blocks.forEach((b, k) => {
                const o = document.createElement("option");
                o.value = k;
                o.textContent = `${b.who || b.name || "(unnamed)"}`
                              + `, ${b.triangles} triangles`
                              + (b.block === -1 ? " (everything together)" : "");
                pick.append(o);
              });
              pickbar.hidden = stage.blocks.length < 2;
              pick.onchange = () => show(+pick.value);
            }
            const n = (stage.blocks || []).length;
            const step = (d) => {
              const to = stage.blockIndex + d;
              if (to >= 0 && to < n) show(to);
            };
            prev.onclick = () => step(-1);
            next.onclick = () => step(1);
            prev.disabled = i <= 0;
            next.disabled = i >= n - 1;
            BLOCKNAV = n > 1 ? step : null;
            stage.ready = true;
            opts.apply();
            if (stage.blocks) galleryFor(stage.blocks[i]);
            anim.rebuild();
          });
        };
        show(0);
      }
      if (full.std) {
        box.append(el("h4", "", `.std — ${full.std.kind}`));
        const dl = el("dl");
        for (const [k, v] of Object.entries(full.std))
          dl.append(el("dt", "", k), el("dd", "", Array.isArray(v) ? v.join(" ") : String(v)));
        box.append(dl);
        if (full.std.dc_pointers && full.std.dc_pointers.length)
          box.append(el("p", "note", "0x8C…… is Dreamcast main RAM: these pointers"
                                   + " were not rewritten for the GameCube."));
      }
      if (full.textures.length) {
        box.append(el("h4", "", `Textures (${full.textures.length})`));
        // decoded on demand by viewer/serve.py; the page never touches a game format
        box.append(gal);
        const byFmt = {};
        for (const t of full.textures) {
          const k = `${t.format} ${t.width}×${t.height}`;
          byFmt[k] = (byFmt[k] || 0) + 1;
        }
        const dl = el("dl");
        for (const [k, n] of Object.entries(byFmt).sort((a, b) => b[1] - a[1]))
          dl.append(el("dt", "", k), el("dd", "", `×${n}`));
        box.append(dl);
      }
      if (full.names.length) {
        const nb = el("div", "xrefs");
        for (const n of full.names) nb.append(el("code", "", n));
        box.append(more("Names inside the file", nb));
      }
      const list = el("div", "hex");
      for (const c of full.chunks.slice(0, 400))
        list.append(el("div", "", `0x${c.offset.toString(16).toUpperCase().padStart(8, "0")}`
                                + `  ${c.magic}  ${c.size}`));
      if (full.chunks.length > 400)
        list.append(el("div", "note", `… ${full.chunks.length - 400} more`));
      box.append(more(`Its ${full.chunks.length} parts`, list));
    });
    return d;
  },
};


