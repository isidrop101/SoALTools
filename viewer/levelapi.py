"""Level viewer API (`level` mode, view `area`): a field area as a 3-D scene of placed objects, each joined to its script.

Read-only.  Everything is decoded from your extracted disc at request time and never written anywhere:

  * tools/gamedata/mldarea.py  -- `field/a<area>.mld` -> MldRec list (name, objId, pos / rot / scale, model and
                                  collision chunk offsets) and the rest-pose geometry of each NJCM;
  * tools/gamedata/gndmesh.py  -- the walk mesh / collision chunks (GRND / GOBJ), walk-node links, surface ids;
  * viewer/scriptapi.py        -- `field/me<area>.sct` per label: trigger, flags set / cleared / tested, dialogue;
  * names/guide.tsv            -- the walkthrough steps that name the area or an `M%05d` label;
  * tools/gamedata/bitclass.py  -- tables/bit_classes.tsv: every bit / event byte as story | side | collectible | nonperm |
                                  tempstory | system (`cls` / `clsConf` / `clsWhy` on each bit; `bitclasses` = the whole table);
  * tools/gamedata/areayield.py -- `yield?id=` / `yield?group=`: chests, script rewards, bits set, forced + random battles
                                  with their drops (what it does not prove is in that module's docstring).

The join is `objId == M%05d` (proven, mldarea.py docstring).  What it does not prove: that a label without a record is
unplaced (the three other callers of scptRunEventNo pass ids from placement data, so some labels are driven by code
or by another area's record), that a `wall` / `ground` record without a label is inert, and anything about collision
geometry beyond what gndmesh.py proves (bind pose only: doors / lifts move their nodes at runtime; chunk 0 of each
record is drawn, the other chunks are alternates; what a surface id means is not decoded).
"""
import json
import os
import re
import struct
import threading

import areayield
import bitclass
import gndmesh
import mldarea
import ninja
import aklz
import scriptapi
import saveapi

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDE_TSV = os.path.join(ROOT, "names", "guide.tsv")

PURE = re.compile(r"^a\d{3}[a-z]$")


class ApiError(Exception):
    pass


# --------------------------------------------------------------------------- #
# list

_counts = {}


def _count(area):
    """Record count from the first bytes of the file: AKLZ is a stream, so patching the declared size to 32 bytes
    and decoding only the head gives the header without decompressing the (up to several MB) container."""
    if area in _counts:
        return _counts[area]
    n = None
    try:
        with open(mldarea.path_of(area), "rb") as fh:
            head = fh.read(256)
        if aklz.is_aklz(head):
            head = head[:12] + struct.pack(">I", 32) + head[16:]
            out = aklz.decompress(head, strict=False)
        else:
            out = head
        n = struct.unpack_from(">i", out, 0)[0]
        if not 0 <= n < 5000:
            n = None
    except Exception:
        n = None
    _counts[area] = n
    return n


_guide = None


def guide_steps():
    """names/guide.tsv -> [{group, step, title, maps:[...], refs:[...], note}]  (read on first use; the file is hand-edited)."""
    global _guide
    if _guide is None:
        rows = []
        try:
            with open(GUIDE_TSV, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            head = lines[0].split("\t")
            for ln in lines[1:]:
                if not ln.strip() or ln.startswith("#"):
                    continue
                c = dict(zip(head, ln.split("\t") + [""] * len(head)))
                rows.append({"section": c.get("section", ""), "group": c.get("group", ""), "step": c.get("step", ""),
                             "title": c.get("title", ""), "maps": c.get("maps", "").split(),
                             "refs": c.get("refs", "").split(), "note": c.get("note", "")})
        except OSError:
            pass
        _guide = rows
    return _guide


def _steps_for_area(area):
    out = []
    for s in guide_steps():
        refs_here = [r for r in s["refs"] if r.startswith("me%s" % area[1:])]
        if area in s["maps"] or refs_here:
            out.append(s)
    return out


def areas():
    ids = mldarea.area_ids()
    guide = guide_steps()
    n_guide = {}
    for s in guide:
        for m in s["maps"]:
            n_guide[m] = n_guide.get(m, 0) + 1
    out = []
    for a in ids:
        sc = mldarea.script_of(a)
        out.append({"id": a, "records": _count(a), "script": sc, "guide": n_guide.get(a, 0),
                    "variant": not PURE.match(a)})
    return {"areas": out, "groups": areayield.groups()}


# --------------------------------------------------------------------------- #
# one area

_docs = {}
_scripts = {}


def _script(name):
    if name not in _scripts:
        _scripts[name] = scriptapi.script(name)
    return _scripts[name]


def _label_info(sd, rec):
    """The script side of one record: the label named by its objId."""
    lab = rec["label"]
    if not lab or sd is None:
        return None
    L = next((x for x in sd["labels"] if x["name"] == lab), None)
    if L is None:
        return None
    flags = {"set": [], "clear": [], "test": []}
    seen = set()
    noise = []                                  # bookkeeping bits left out of `flags` (see scriptapi.is_noise)
    nseen = set()
    lines = []
    for it in L["items"]:
        if it["t"] == "site":
            act = {"set": "set", "write": "set", "clear": "clear", "toggle": "clear", "test": "test"}.get(it["action"])
            key = (act, it["kind"], it["id"])
            if act and key not in seen and not it.get("noise"):
                seen.add(key)
                flags[act].append({"kind": it["kind"], "id": it["id"], "name": it["name"], "values": [],
                                   **bitclass.tag(it["kind"], it["id"])})
            if act == "set" and it["kind"] == "event" and it["value"] != "" and not it.get("noise"):
                # an event byte is a counter / value, not a bit: the value(s) the label writes (an int or an expression)
                vals = next(f for f in flags["set"] if f["kind"] == "event" and f["id"] == it["id"])["values"]
                if str(it["value"]) not in vals:
                    vals.append(str(it["value"]))
            elif act and it.get("noise") and key not in nseen:
                nseen.add(key)
                noise.append({"kind": it["kind"], "id": it["id"], "name": it["name"], "act": act,
                              **bitclass.tag(it["kind"], it["id"])})
        elif it["t"] == "line" and len(lines) < 6:
            lines.append({"speaker": it["speaker"], "text": it["text"]})
    return {"label": lab, "trigger": L["trigger"], "event": L["event"], "opens": L["opens"], "size": L["size"],
            "callers": [c["from"] if isinstance(c, dict) else c for c in L["callers"]],
            "flags": flags, "noise": noise, "lines": lines, "sites": L["n_sites"]}


def area(area_id):
    if not re.match(r"^a\d{3}[a-z]\w*$", area_id) or not os.path.exists(mldarea.path_of(area_id)):
        raise ApiError("no area %r" % area_id)
    if area_id in _docs:
        return _docs[area_id]
    doc = mldarea.load(area_id)
    sname = doc["script"]
    sd = None
    err = ""
    if sname:
        try:
            sd = _script(sname)
        except Exception as e:                                       # noqa: BLE001
            err = str(e)
    walk = {}
    try:
        walk = _walk(area_id)
    except Exception as e:                                           # noqa: BLE001
        err = (err + "; " if err else "") + "walk mesh: " + str(e)
    steps = _steps_for_area(area_id)
    by_ref = {}
    for s in steps:
        for r in s["refs"]:
            by_ref.setdefault(r, []).append(s)
    labels_in_script = {x["name"] for x in sd["labels"]} if sd else set()
    placed = set()
    for r in doc["records"]:
        r["script"] = _label_info(sd, r)
        r["inScript"] = bool(r["script"])
        if r["script"]:
            placed.add(r["label"])
        r["guide"] = [{"step": s["step"], "title": s["title"], "group": s["group"]} for s in by_ref.get(r["label"], [])]
        r["models"] = [m["njcm"] for m in r["models"]]
        r["kindsOfCollision"] = [c["tag"] for c in r["collision"]]
        r["walk"] = walk.get(r["index"])
    unplaced = []
    if sd:
        for x in sd["labels"]:
            if re.match(r"^M\d{5}$", x["name"]) and x["name"] not in placed:
                unplaced.append({"label": x["name"], "trigger": x["trigger"].split("(")[0].strip(),
                                 "guide": [s["step"] for s in by_ref.get(x["name"], [])]})
    doc.update({"scriptData": bool(sd), "scriptError": err, "area_name": sd["area"] if sd else "",
                "guide": [{"step": s["step"], "title": s["title"], "group": s["group"], "refs": s["refs"],
                           "note": s["note"]} for s in steps],
                "unplaced": unplaced, "kinds": _kind_counts(doc["records"])})
    _docs[area_id] = doc
    return doc


def _kind_counts(recs):
    out = {}
    for r in recs:
        out[r["kind"]] = out.get(r["kind"], 0) + 1
    return out


# --------------------------------------------------------------------------- #
# geometry

_geoms = {}
_geom_lock = threading.Lock()


def _r(xs, n):
    return [round(x, n) for x in xs]


def geometry(area_id):
    """The scene geometry: every distinct NJCM baked once (rest pose, model space), plus each record's world matrix.
    Textures are the GVRT offsets of field/<area>.mld, fetched through /api/texture."""
    with _geom_lock:
        if area_id in _geoms:
            return _geoms[area_id]
        doc = area(area_id)
        buf = mldarea.buffer(area_id)
        bank = ninja.texture_bank(buf)
        refs = {}
        for r in mldarea.records(buf):
            for m in r["models"]:
                refs.setdefault(m["njcm"], m)
        meshes = {}
        for off, m in refs.items():
            names = ninja.njtl_names(buf, m["njtl"]) if m["njtl"] else []
            try:
                b = mldarea.bake(buf, off, names, bank)
            except Exception as e:                                   # noqa: BLE001
                meshes[str(off)] = {"error": str(e), "triangles": 0, "pos": [], "nrm": [], "uv": [], "groups": []}
                continue
            meshes[str(off)] = {"triangles": b["triangles"], "bones": b["bones"], "pos": _r(b["pos"], 3),
                                "nrm": _r(b["nrm"], 2), "uv": _r(b["uv"], 4),
                                "groups": [{"tex": g["tex"], "name": g["name"], "idx": g["idx"]} for g in b["groups"]]}
        recs = []
        for r, full in zip(doc["records"], mldarea.records(buf)):
            recs.append({"index": r["index"], "m": _r([v for row in mldarea.rec_matrix(full) for v in row], 5),
                         "models": r["models"]})
        out = {"area": area_id, "meshes": meshes, "records": recs,
               "textures": sorted({g["tex"] for m in meshes.values() for g in m["groups"] if g["tex"] is not None})}
        _geoms[area_id] = out
        return out


# --------------------------------------------------------------------------- #
# yield: what an area (or a names/guide.tsv area group) can give the player (tools/gamedata/areayield.py)

_yields = {}


def _bitinfo(kind, i, map_id):
    """name / category / bookkeeping flag of one bit, from the same tables the bits page uses."""
    nm, loc = scriptapi.bit_name(kind, i, map_id)
    return dict(name=nm, local=loc, **scriptapi.tags(kind, i), **bitclass.tag(kind, i))


def yield_of(area_id=None, group=None, zone=None):
    key = ("z", zone) if zone else ("g", group) if group else ("a", area_id)
    if key not in _yields:
        if zone:
            _yields[key] = areayield.group_yield(zone, _bitinfo, areas=zone_areas(zone))
        elif group:
            _yields[key] = areayield.group_yield(group, _bitinfo)
        else:
            if not re.match(r"^a\d{3}[a-z]\w*$", area_id or "") or not os.path.exists(mldarea.path_of(area_id)):
                raise ApiError("no area %r" % area_id)
            _yields[key] = areayield.area_yield(area_id, _bitinfo)
    return _yields[key]


_zones = {"mtime": None, "data": None}


def zones_data():
    """tables/zones.json without the warp graph / full clock: the three orderings of
    the area list.  raw = alphabetical ids, zones = [{zone, kind, areas, ...}], playthrough = ordered entries."""
    path = saveapi.SE.paths.table("zones.json")
    try:
        mt = os.stat(path).st_mtime
    except OSError:
        raise ApiError("tables/zones.json is missing")
    if _zones["mtime"] != mt:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        have = set(mldarea.area_ids())
        raw = sorted(have)
        _zones["data"] = {
            "raw": raw,
            "zones": [dict(z, areas=[a for a in z["areas"]]) for z in d["zones"] if z["kind"] in ("place", "world", "cutscene")
                      or z["zone"] in ("Ship battles",)],
            "playthrough": d["playthrough"], "unnamed": d["unnamed"], "unplaced": d["unplaced"],
            "stats": d["stats"], "ev6": d["clock"]["ev6"], "checks": [c for c in d["validation"]["checks"] if not c["ok"]],
            "mismatches": d["validation"]["mismatches"]}
        _zones["mtime"] = mt
    return _zones["data"]


def zone_areas(zone):
    """pure areas of one zone that have a placed-object file (the level viewer can open them)"""
    for z in zones_data()["zones"]:
        if z["zone"] == zone:
            return [a for a in z["areas"] if os.path.exists(mldarea.path_of(a))]
    raise ApiError("no zone %r" % zone)


def dispatch(route, q):
    one = lambda k: q[k][0]
    if route == "/api/level/areas":
        return areas()
    if route == "/api/level/zones":
        return zones_data()
    if route == "/api/level/bitclasses":
        return bitclass.table()
    if route == "/api/level/area":
        return area(one("id"))
    if route == "/api/level/geom":
        return geometry(one("id"))
    if route == "/api/level/collision":
        return collision(one("id"))
    if route == "/api/level/yield":
        if "zone" in q:
            return yield_of(zone=one("zone"))
        return yield_of(group=one("group")) if "group" in q else yield_of(area_id=one("id"))
    raise ApiError("no route %s" % route)


# --------------------------------------------------------------------------- collision / walk mesh

_walks = {}
HUGE = 1500.0           # a record whose collision is wider than this is a catch plane (a106a rec 1: 2,841 units)


def _decoded(area_id):
    if area_id not in _walks:
        _walks[area_id] = gndmesh.decode_area(mldarea.buffer(area_id))
    return _walks[area_id]


def _walk(area_id):
    """{record index: {node, id, links:[objId], linkRecs:[record index], bad:[tags], chunks:[{kind, offset, tris}]}}
    from gndmesh.decode_area (every record with a non-null collision chunk is a walk node: gndBuildSet)."""
    ar = _decoded(area_id)
    nodes = ar["walk"]["nodes"]
    out = {}
    for r in ar["records"]:
        n = nodes[r["nodeIndex"]] if r["nodeIndex"] is not None else None
        chunks = []
        for c in r["chunks"]:
            if c is None:
                chunks.append(None)
                continue
            tris = (sum(len(m["tris"]) // 3 for m in c["meshes"]) if c["kind"] == "GRND"
                    else sum(len(m["tris"]) // 3 for m in c["models"]))
            chunks.append({"kind": c["kind"], "offset": c["off"], "tris": tris})
        out[r["rec"]] = {"node": r["nodeIndex"], "id": r["objId"], "chunks": chunks,
                         "links": n["links"] if n else [], "linkRecs": n["linkRecs"] if n else [],
                         "bad": n["badLinks"] if n else []}
    return out


def collision(area_id):
    """The walk mesh in world space (the record + GOBJ node transforms applied, disc bind pose), per record, chunk 0
    (the model the node displays; the other chunks are alternates the game swaps in at runtime).  Each record:
    {rec, objId, name, kind, node, huge, tris: flat x,y,z * 3 per triangle, surf: per triangle}."""
    if not re.match(r"^a\d{3}[a-z]\w*$", area_id) or not os.path.exists(mldarea.path_of(area_id)):
        raise ApiError("no area %r" % area_id)
    ar = _decoded(area_id)
    out = []
    for r in ar["records"]:
        tri = gndmesh.world_triangles(r, 0)
        if not tri:
            continue
        flat, surf = [], []
        lo = [1e18] * 3
        hi = [-1e18] * 3
        for sf, pts in tri:
            surf.append(sf)
            for p in pts:
                flat += [round(p[0], 2), round(p[1], 2), round(p[2], 2)]
                for k in range(3):
                    lo[k] = min(lo[k], p[k])
                    hi[k] = max(hi[k], p[k])
        diag = sum((hi[k] - lo[k]) ** 2 for k in range(3)) ** 0.5
        out.append({"rec": r["rec"], "objId": r["objId"], "name": r["name"], "kind": mldarea.kind_of(r["name"]),
                    "node": r["nodeIndex"], "huge": diag > HUGE, "diag": round(diag, 1),
                    "tris": flat, "surf": surf})
    return {"area": area_id, "records": out, "huge": HUGE}
