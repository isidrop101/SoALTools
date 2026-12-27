#!/usr/bin/env python3
"""Extract the recovered game data into viewer/web/data/<version>/*.json for the browser.

    viewer/build.py            # everything except `lengths`
    viewer/build.py tables     # just the DOL record tables

Presentation lives in viewer/web/index.html; this side owns every game format, and
imports tools/gamedata/ rather than re-parsing anything.  viewer/web/data/ is
generated and gitignored -- the curated table shapes live in
names/data_tables.tsv and names/data_fields.tsv.
"""
import json, os, sys

ROOT = os.path.abspath(__file__)
while not os.path.exists(os.path.join(ROOT, "viewer", "serve.py")):
    ROOT = os.path.dirname(ROOT)
os.chdir(ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools", "gamedata"))

import aklz     # noqa: E402  (all of these need the path above)
import paths    # noqa: E402


def ready():
    """The disc must be there, unpacked once; the tables of another version than the American one are made from it."""
    if not os.path.isdir(os.path.join(paths.DISC, "files")) or not os.path.exists(paths.DOL):
        sys.exit(f"No extracted disc in {paths.DISC}. Extract yours there (Dolphin: Properties, Filesystem), or set SOA_DISC.")
    print(f"the {paths.VERSIONS[paths.VERSION]} version" + (f", {paths.LANG}" if paths.VERSION == paths.EUROPE else ""))
    done = os.path.join(paths.CACHE, "unpacked")
    if not os.path.exists(done) or not os.path.isdir(os.path.join(paths.DISC, "decomp")):
        print("unpacking the disc's files next to them, once")          # goes on where a stopped one was
        if aklz.main(["--root", paths.DISC, "unpack"]):
            sys.exit("Some files could not be unpacked; the disc may not be extracted completely.")
        os.makedirs(paths.CACHE, exist_ok=True)
        open(done, "w").close()
    made = os.path.exists(os.path.join(paths.MADE, "minimaps.tsv"))         # the last one that localtables makes
    if paths.VERSION != paths.AMERICA and not (made and sys.argv[1:]):
        import sctdis
        import localtables
        print("reading this version's tables")
        if not sctdis.is_warm():
            sctdis.warm()
        localtables.make()


if __name__ == "__main__":
    ready()             # before the imports below: some of them read those tables when they are loaded

if __name__ != "__mp_main__":       # a helper process loads this file too, and needs none of these
    import actors   # noqa: E402
    import aiscript # noqa: E402
    import datatab  # noqa: E402
    import disc     # noqa: E402
    import dsp      # noqa: E402
    import musyx    # noqa: E402
    import ninja    # noqa: E402
    import gamesounds # noqa: E402
    import scriptflags  # noqa: E402
    import sctdis   # noqa: E402
    import sfx      # noqa: E402

OUTDIR = paths.DATA


def write(name, obj):
    os.makedirs(OUTDIR, exist_ok=True)
    path = os.path.join(OUTDIR, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))
    return os.path.getsize(path)


def cmd_tables():
    fields = datatab.load_fields()
    index = []
    for sym, addr, size, stride, count, namelen, label in datatab.here():
        cols = datatab.columns_for(label, namelen, stride, fields)
        named_cols = {nm for _, _, nm in cols if not nm.startswith("+0x")}
        rows = []
        for i in range(count):
            a, name, b = datatab.record(label, addr, stride, namelen, i)
            rows.append({
                "i": i,
                "addr": a,
                "name": name,
                "v": [datatab.decode(b, o, t) for o, t, _ in cols],
                "hex": b.hex(),
            })
        name = label if label != "?" else sym
        write(f"table_{name}.json", {
            "label": name, "symbol": sym, "addr": addr, "size": size,
            "stride": stride, "count": count, "namelen": namelen,
            "curated": label != "?",
            "columns": [{"off": o, "type": t, "name": nm} for o, t, nm in cols],
            "rows": rows,
        })
        index.append({
            "label": name, "symbol": sym, "addr": addr, "stride": stride,
            "count": count, "named": sum(1 for r in rows if r["name"]),
            "fields": len(named_cols), "curated": label != "?",
        })
    index.sort(key=lambda t: (not t["curated"], t["label"]))
    write("index.json", {"tables": index})
    print(f"{len(index)} tables, {sum(t['count'] for t in index)} records "
          f"-> {os.path.relpath(OUTDIR, ROOT)}/")
    for t in index:
        print(f"  {t['label']:22}{t['count']:5} records  {t['fields']:3} named fields")


# ------------------------------------------------------------------- enemies
# The DOL side is a flat id space per category; the disc side references items
# and actions through it, so every reference here is resolved to (table, row)
# and the page can link an enemy's drop straight to the item record.

def item_links():
    """global item id -> {table, row, name}, per disc.ITEM_CATEGORIES."""
    out = {}
    for cat, base in disc.ITEM_CATEGORIES:
        names = disc._tsv_names(cat) or {}
        for i, nm in names.items():
            out[base + i] = {"table": cat, "row": i, "name": nm}
    return out


def action_links():
    """record actionId -> {table, row, name} in the 345-row actions table."""
    names = disc._tsv_names("actions") or {}
    out = {}
    for aid in range(1024):
        if aid in disc.ACTION_SPECIAL:
            out[aid] = {"table": "", "row": -1, "name": disc.ACTION_SPECIAL[aid]}
            continue
        row = (aid - disc.ACTION_MAGIC_BASE if aid >= disc.ACTION_MAGIC_BASE
               else aid + disc.ACTION_SKILL_SHIFT)
        if row in names:
            out[aid] = {"table": "actions", "row": row, "name": names[row]}
    return out


def area_of(path):
    """field/a017a_ep.enp -> a017a"""
    m = __import__("re").fullmatch(r"field/(a\d{3}\w?)_ep\.enp", path)
    return m.group(1) if m else ""


_bchara = {}


def model_for(rec):
    """The bchara model an enemy id maps to."""
    name = ("mg%03d.mld" if rec["table"] == "boss" or rec["id"] >= disc.BOSS_ID_BASE else "mb%03d.mld") % rec["slot"]
    if not _bchara:                     # one file, MB000.mld, is in capitals
        _bchara.update((f.lower(), f) for f in os.listdir(os.path.join(disc.DECOMP, "bchara")))
    return "bchara/" + _bchara[name] if name in _bchara else ""


def cmd_enemies():
    entries = disc.init_files() + disc.enp_files()
    if not entries:
        sys.exit("no enemy records found -- run tools/gamedata/aklz.py unpack")
    glob = disc.global_index()
    en = disc.english_names()
    items, actions = item_links(), action_links()

    # id -> the areas whose .enp embeds a copy, so a global record can say where
    # its enemy is actually fought.
    areas = {}
    for e in entries:
        if e["table"] == "area" and area_of(e["path"]):
            areas.setdefault(e["id"], []).append(area_of(e["path"]))

    rows = []
    for e in sorted(entries, key=lambda e: (e["id"], e["table"], e["path"])):
        rec = disc.parse_record(e["buf"])
        gn = glob.get(e["id"], "")
        rows.append({
            "id": e["id"], "table": e["table"], "slot": e["slot"],
            "file": e["path"], "offset": e["offset"],
            "name": rec["name"], "en": en.get(rec["name"], ""),
            "element": disc.ELEMENTS.get(rec["element"], rec["element"]),
            "f": {nm: rec[nm] for _, _, nm, _ in disc.FIELDS},
            "drops": [{"pct": p, "count": c, "item": i,
                       "link": items.get(i)} for p, c, i in disc.parse_drops(e["buf"])],
            "actions": [{"group": g, "id": a,
                         "param": None if p == 0xFFFF else p,
                         "link": actions.get(a)}
                        for g, a, p in disc.parse_actions(e["buf"])],
            # a non-blank global_name on an area copy flags an area-only enemy
            "global_name": "" if e["table"] != "area" or gn == rec["name"] else gn,
            "areas": sorted(set(areas.get(e["id"], []))),
            "model": model_for(e),
            "hex": e["buf"][:disc.REC_LEN].hex(),
        })
    write("enemies.json", {
        "fields": [{"off": o, "type": t, "name": nm, "conf": c}
                   for o, t, nm, c in disc.FIELDS],
        "rows": rows,
    })
    n_area = sum(1 for r in rows if r["table"] == "area")
    print(f"{len(rows)} enemy records ({len(rows) - n_area} global, {n_area} area "
          f"copies), {sum(1 for r in rows if r['en'])} with an English name")


# --------------------------------------------------------------------------- #
# enemy AI: each record's AI script (+0x8A), translated to a readable decision
# tree by tools/gamedata/aiscript.py

def cmd_enemy_ai():
    entries = disc.init_files() + disc.enp_files()
    if not entries:
        sys.exit("no enemy records found -- run tools/gamedata/aklz.py unpack")
    en = disc.english_names()
    names = disc.action_names()
    scripts, index, rows = [], {}, []
    for e in sorted(entries, key=lambda e: (e["id"], e["table"], e["path"])):
        ent = tuple(disc.parse_actions(e["buf"]))
        if ent not in index:
            index[ent] = len(scripts)
            scripts.append(dict(aiscript.translate(list(ent), names), users=[]))
        nm = disc.decode_name(e["buf"])
        r = {"id": e["id"], "table": e["table"], "file": e["path"],
             "offset": e["offset"], "name": nm, "en": en.get(nm, ""),
             "boss": e["table"] == "boss" or e["id"] >= disc.BOSS_ID_BASE,
             "script": index[ent]}
        rows.append(r)
        u = scripts[index[ent]]["users"]
        if not any(x["id"] == r["id"] for x in u):
            u.append({"id": r["id"], "en": r["en"], "name": nm,
                      "key": f"{e['path']}:{e['offset']}"})
    write("enemy_ai.json", {"rows": rows, "scripts": scripts})
    full = sum(1 for s in scripts if s["full"])
    print(f"{len(rows)} enemy records, {len(scripts)} distinct AI scripts, "
          f"{full} fully simplified, {len(scripts) - full} with a raw fallback")


# --------------------------------------------------------------------------- #
# areas: the id that keys every per-area file

def cmd_areas():
    import re
    fdir = os.path.join(disc.DECOMP, "field")
    if not os.path.isdir(fdir):
        sys.exit("no decompressed mirror -- run tools/gamedata/aklz.py unpack")
    areas = {}

    def slot(aid):
        return areas.setdefault(aid, {"area": aid, "model": False, "messages": "",
                                      "tec": False, "ect": None, "enemies": [],
                                      "odd": ""})

    for fn in sorted(os.listdir(fdir)):
        m = re.fullmatch(r"a(\d{3}\w?)\.mld", fn)
        if m:
            slot("a" + m.group(1))["model"] = True
        m = re.fullmatch(r"[Mm][Ee](\d{3}\w?)\.sct", fn)
        if m:
            slot("a" + m.group(1).lower())["messages"] = f"field/{fn}"
        m = re.fullmatch(r"r(\d{3}\w?)\.tec", fn)
        if m:
            slot("a" + m.group(1))["tec"] = True
        m = re.fullmatch(r"(a\d{3}\w?)\.ect", fn)
        if m:
            buf = open(os.path.join(fdir, fn), "rb").read()
            blocks = disc.parse_ect(buf)
            a = slot(m.group(1))
            if blocks is None:
                a["odd"] = f"{fn}: {len(buf)} bytes, not the 1056-byte format"
            else:
                a["ect"] = blocks

    en = disc.english_names()
    for e in disc.enp_files():
        aid = area_of(e["path"])
        if aid:
            nm = disc.decode_name(e["buf"])
            slot(aid)["enemies"].append(
                {"id": e["id"], "name": nm, "en": en.get(nm, ""),
                 "offset": e["offset"]})

    rows = sorted(areas.values(), key=lambda a: a["area"])
    for a in rows:
        m = re.match(r"a(\d{3})(\w?)", a["area"])
        name = scriptflags.area_name(int(m[1]), m[2])
        a["place"] = "" if name.startswith("stage ") else name
    write("areas.json", {"rows": rows})
    print(f"{len(rows)} areas: {sum(1 for a in rows if a['messages'])} with messages, "
          f"{sum(1 for a in rows if a['ect'])} with an encounter table, "
          f"{sum(1 for a in rows if a['enemies'])} with parties")


# --------------------------------------------------------------------------- #
# messages: the English text, one JSON per script so the page loads it on demand

def cmd_messages():
    import re
    fdir = os.path.join(disc.DECOMP, "field")
    if not os.path.isdir(fdir):
        sys.exit("no decompressed mirror -- run tools/gamedata/aklz.py unpack")
    os.makedirs(os.path.join(OUTDIR, "messages"), exist_ok=True)
    index, total = [], 0
    for fn in sorted(os.listdir(fdir)):
        if not re.fullmatch(r"[Mm][Ee]\w+\.sct", fn):
            continue
        buf = open(os.path.join(fdir, fn), "rb").read()
        runs = [r for r in disc.parse_sct_text(buf) if r.pop("lang", "") in ("", paths.LANG)]
        stem = fn[:-4].lower()
        write(f"messages/{stem}.json", {"file": f"field/{fn}", "rows": runs})
        area = "a" + stem[2:] if len(stem) > 2 else ""
        preview = next((r["text"] for r in runs if len(r["text"]) > 20), "")
        index.append({"stem": stem, "file": f"field/{fn}", "area": area,
                      "lines": len(runs), "bytes": len(buf),
                      "preview": preview[:120]})
        total += len(runs)
    write("messages.json", {"rows": index})
    print(f"{len(index)} message scripts, {total} text runs")


# --------------------------------------------------------------------------- #
# models: an inventory of the Ninja containers

def cmd_models():
    if not os.path.isdir(ninja.DECOMP):
        sys.exit("no decompressed mirror -- run tools/gamedata/aklz.py unpack")
    os.makedirs(os.path.join(OUTDIR, "models"), exist_ok=True)
    index = []
    for path in ninja.iter_containers():
        buf = aklz.load(path)
        rel = os.path.relpath(path, ninja.DECOMP).replace(os.sep, "/")
        chunks = ninja.scan(buf)
        tex = ninja.textures(buf)
        # the container's texture directory names every GVR; a model's NJTL joins
        # to it by name, so carry the names through to the gallery
        for t, entry in zip(tex, ninja.texture_bank(buf)):
            t["name"] = entry["name"]
        std = ninja.std_shape(buf) if rel.endswith(".std") else None
        counts = {}
        for c in chunks:
            counts[c["magic"]] = counts.get(c["magic"], 0) + 1
        write(f"models/{rel.replace('/', '__')}.json", {
            "path": rel, "size": len(buf), "chunks": chunks, "textures": tex,
            "names": ninja.names(buf, 48), "std": std,
        })
        index.append({
            "path": rel, "dir": rel.split("/")[0] if "/" in rel else ".",
            "ext": os.path.splitext(rel)[1][1:], "size": len(buf),
            "counts": counts, "tex": len(tex),
            "maxtex": max((t["width"] * t["height"] for t in tex), default=0),
            "std": std["kind"] if std else "",
            "kind": ninja.kind(buf, rel),
            "family": ninja.family_of(rel)[0],
            "cast": ninja.cast(buf),
            "name": next(iter(ninja.names(buf, 1)), ""),
        })
    fam = {}
    for d, _glob, f, what in ninja.families():
        fam.setdefault(f, what or fam.get(f, ""))
    write("models.json", {"rows": index, "families": fam})
    tot = sum(r["tex"] for r in index)
    print(f"{len(index)} containers, {tot} GVR textures, "
          f"{sum(sum(r['counts'].values()) for r in index)} chunks")


def cmd_sound():
    """The streamed audio: 310 stereo tracks in `files/sound/`, the sample banks,
    and the sequenced score (the m0 MusyX banks).  Only the index is generated --
    WAV is decoded or rendered on request by serve.py; the streams alone would be
    700 MB on disk and the score over a gigabyte."""
    tracks = dsp.tracks()
    banks = []
    root = dsp.SOUND
    if os.path.isdir(root):
        for fn in sorted(os.listdir(root)):
            if fn.endswith(".samp"):
                info = fn[:-5] + ".info"
                banks.append({
                    "name": fn[:-5],
                    "samp": os.path.getsize(os.path.join(root, fn)),
                    "info": os.path.getsize(os.path.join(root, info))
                            if os.path.exists(os.path.join(root, info)) else 0,
                })
    # the score: every m0 bank is a MusyX song group (tools/gamedata/musyx.py);
    # songs are rendered on request by serve.py, so only ids go in the index
    bgm = []
    for name, _n in musyx.banks("m0"):
        bk = musyx.Bank(name)
        bgm.append({"name": name, "group": bk.group,
                    "songs": [sid for sid, _ch in bk.setups[:len(bk.songs)]],
                    "samples": len(bk.samples),
                    "bytes": len(bk.info) + len(bk.samp),
                    "cues": musyx.CUES.get(name)})
    linked = gamesounds.collect()
    write("sound.json", {"tracks": tracks, "banks": banks, "bgm": bgm,
                         "cue_rules": musyx.CUE_RULES, **linked})
    print(f"{len(tracks)} streamed tracks "
          f"({sum(t['seconds'] for t in tracks) / 60:.1f} min), "
          f"{len(banks)} sample banks, "
          f"{sum(len(b['songs']) for b in bgm)} songs in {len(bgm)} music banks")


def cmd_actors():
    """The characters, with their copies collapsed.

    Reads the cache `tools/gamedata/actors.py scan` leaves in .cache/, so this step is
    a re-cluster, not a second walk of the disc.  The per-copy container lists are
    trimmed to a count plus one example -- the page needs to say "223 copies" and
    open one, not list all 223.
    """
    if not os.path.exists(actors.CACHE):
        print("reading every model once, about two minutes")
        os.makedirs(os.path.dirname(actors.CACHE), exist_ok=True)
        actors.scan()
    rows = actors.build(actors.load())
    for a in rows:
        for m in a["meshes"]:
            m["copies"] = len(m["where"])
            del m["where"]
        for side in ("skins", "faces"):
            for _n, sigs in a[side].items():
                for _sig, v in sigs.items():
                    v["copies"] = len(v["where"])
                    del v["where"]
        a["motions"] = [{"sig": k, "copies": len(v), "at": v[0]}
                        for k, v in a["motions"].items()]
    n = write("actors.json", {"rows": rows})
    chars = sum(1 for a in rows if a["class"] == "character")
    print(f"{len(rows)} actors ({chars} characters), "
          f"{sum(len(a['containers']) for a in rows)} copies collapsed, {n} bytes")


def cmd_scripts():
    """Decode every event script into .cache/, which the sounds, the maps and the story flags read."""
    sctdis.warm()
    print("scripts decoded")


def cmd_lengths():
    """Optional: play every sound effect once, silently, to learn its length and which ones hold nothing.  About half an
    hour of one core's work, shared between the cores; the page then hides the empty ones."""
    import multiprocessing
    with open(os.path.join(OUTDIR, "sound.json"), encoding="utf-8") as f:
        sounds = [s for s in json.load(f)["sounds"] if "_" in s]
    out = {}
    with multiprocessing.Pool(min(60, max(1, (os.cpu_count() or 2) * 2 // 3))) as pool:
        for n, (sound, seconds) in enumerate(pool.imap_unordered(sfx.length, sounds, 4), 1):
            out[sound] = seconds
            if n % 1000 == 0:
                print(f"{n} of {len(sounds)}", flush=True)
    write("lengths.json", out)
    print(f"{len(out)} sounds, {sum(not v for v in out.values())} of them empty")


COMMANDS = {"tables": cmd_tables, "scripts": cmd_scripts, "enemies": cmd_enemies, "enemy_ai": cmd_enemy_ai,
            "actors": cmd_actors,
            "areas": cmd_areas, "messages": cmd_messages, "models": cmd_models,
            "sound": cmd_sound,
            "lengths": cmd_lengths}

if __name__ == "__main__":
    want = sys.argv[1:] or [c for c in COMMANDS if c != "lengths"]
    for w in want:
        if w not in COMMANDS:
            sys.exit(f"unknown section {w!r}; have: {', '.join(COMMANDS)}")
    for w in want:
        COMMANDS[w]()
