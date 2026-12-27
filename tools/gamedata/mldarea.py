#!/usr/bin/env python3
"""Field-area scene decoder: `field/a<area>.mld` read as a list of placed objects (`MldRec`), each joined to the
`M%05d` label of the area script `field/me<area>.sct` that it triggers.

    tools/gamedata/mldarea.py list a101b        # one line per record: kind, objId, label, pos, rot, ids
    tools/gamedata/mldarea.py json a101b        # the whole decode as JSON (collision = chunk offsets only)
    tools/gamedata/mldarea.py hits [GLOB]       # objId -> script-label hit rate per area / per kind

API (viewer/levelapi.py calls these):
    load(area)                 -> {area, path, count, header, records:[...], textures:[names]}
    bake(buf, njcm_offset)     -> the rest-pose world-space triangles of one NJCM (see below)
    area_ids()                 -> every area with a field/a*.mld
    label_of(rec)              -> 'M04110' or None
    chest_flags(script, obj)   -> the flag(s) scptTREASURE sets for placed object `obj` of an area script (below)

Layout (include/game/field/map/fld_map.h MldImage / MldRec; AKLZ-compressed on disc, `aklz.load`):

    header   {s32 count; u32 recOff; u32 metaOff; u32 chunkOff; u32 texBankOff; 'NMLD'}  (recOff 0x18, or 0x14
             when the magic is absent)
    record   0x68 bytes x count at recOff, big-endian:
             +00 s32 id            +04 u32 objId         +08 ground  +0C visible  +10 params  +14 models
             +18 collision         +1C motions           +20 texGroup  (+24 name[0x14]  +38 work/unk3C/unk40 = 0)
             +44 f32 pos[3]        +50 f32 rot[3]        +5C f32 scale[3]
             The seven pointers are file offsets into the meta region (metaOff..chunkOff).  ground / visible /
             models / collision / motions are `{s32 n; u32 ids[n]}`; params is `{s32 n; s32 v[n]}` (kept raw).
             texGroup is `{u32 list; s32 n}` -> n x `{char* name; u32; u32}`: the names of the texture sets the
             record draws (kmp101b0, pointer, ...).

PROVEN (read off a101b and checked against ~1,900 containers; see `hits`):
  * **objId == the script label number**: the record with objId 4110 is label `M04110` of `me101b.sct`
    (chests 4110-4113, doors 4100/4101, alarm switch 4011, Alfonso's touch zone goscript 6500/6501).  This is the
    link from a label to its placed object, which the script alone does not give.  Not every record has a label (a
    wall or a ground cell needs none) and not every M%05d label has a record (the other callers pass ids from
    placement data); `hits` prints both rates.
  * **rot is f32 degrees, not BAMS** (180.0 / 91.05 / -90.0 occur; no value is anywhere near 0x10000).
    Multi-axis records (~9 %) compose Ry.Rx.Rz as the game's collision node does (rec_matrix);
    single-axis records do not depend on the order.
  * models[i] is the id of a 16-byte header `{u32 njcmRel, u32 motionRel, u32 njtlRel, u32 0}` (relative to the
    header): NJCM chunk at id+njcmRel, NJTL at id+njtlRel (0 = none), the NMDM motion at id+motionRel (== the
    motions[] entry).  An id of 0 means "no model" (kmap / ground cells have none).  Texture ids of the NJCM index
    its NJTL; the NJTL names resolve through the container's texture bank (ninja.texture_bank), so a GVRT offset
    can go straight to /api/texture?path=field/<area>.mld&off=...
  * collision[i] is the file offset of a `GRND` or `GOBJ` chunk header (4-byte tag, u32 size, ...).
  * The record's own transform places the model: world = T(pos) * Ry*Rx*Rz(rot deg) * S(scale) * (NJCM bone tree)
    (the order the game uses for the walk-mesh node of the same record, gndmesh.py; inferred for visible models).
    kmap / ground records carry pos 0 and no model; the visible geometry is the `wall*` / `motscpt` /
    `treasure` / `man` ... records (a101b: ship hull pieces, doors, chests).

INFERRED (named by the record's name string, not by code): the `kind` column.  kmap = camera/map region, ground
= walk cell (collision only), wall / walluv / wallmot = static / scrolling-UV / moving scenery, treasure = chest,
motscpt = motion-script object (door, switch, lift), goscript = invisible touch zone (a model-less box, scale =
its size), hasigo1/2 = ladder ends, man = NPC / actor, Eff_* / eff_man = effect emitters, append = id -0x3C4C
scratch, house / hload = building entrance, sb_* = ship-battle parts, fld* = world-map controllers.  Whether
`params` mean anything beyond what is visible (e.g. params[5] == 0x5001 on every motscpt) is open.

CHEST FLAGS (`chest_flags`, used by sctdis.py to resolve the write of op 154 scptTREASURE; sctdis imports this
module lazily, so it still works without the disc extract): scptTREASURE (scpteve.c) takes one operand,
the placed object's number, resolves it with fldEntFromNo -> the entity -> its record's `params`, and sets flag
`0x800 + kind`, `kind = params[8]` when the params list has more than 8 words, else 0 (the same word
fldAct_treasure tests, fld_act_treasure.c).  The object is looked up in the current map, so the lookup here is
the script's area `a<stage><letter>.mld` (`me101b` -> `a101b`), then its variant files `a<stage><letter>*.mld`
(`a002a` -> `a002aa`, `a002aa09`, ...: the same map at other story points; `me002a` serves them all) when the base has
no such record.  The record's NAME is not checked (the game does not look at it); only the objId and params count.
What it does not prove: that a script is never loaded for a map other than the one named by its file name (none
seen: 0 conflicts over the disc), and which variant is live when several carry different kinds (if they ever did,
every kind is returned).  TreasureFlag (244) needs none of this:
its flag is its second operand.

NOT DECODED here: the collision geometry (GRND / GOBJ chunks; `collision` holds only their offsets and tag;
tools/gamedata/gndmesh.py decodes a chunk from its offset), `visible` (the per-ground-cell active set,
[inferred] in fld_map.h), the motion data, the meaning of `ground` links, and `bake()` ignores NJS_OBJECT eval
flags (skip / unit-scale bits) and hit-box volumes are dropped by heuristic (njcm.tag_volumes).
"""
import argparse
import fnmatch
import json
import math
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz    # noqa: E402
import ninja   # noqa: E402
import njcm    # noqa: E402

FIELD_DIR = os.path.join(aklz.DEFAULT_ROOT, "files", "field")
REC_SIZE = 0x68
MAX_LIST = 4096

# record name (lower-cased) -> kind.  Inferred from names (see docstring).
KINDS = [
    ("kmap", "kmap"), ("ground", "ground"), ("wallmot", "wall"), ("walluv", "wall"), ("wall", "wall"),
    ("treasure", "chest"), ("motscpt", "motscpt"), ("goscript", "touch"), ("hasigo", "ladder"),
    ("man", "npc"), ("eff", "effect"), ("doorwall", "wall"), ("house", "house"), ("hload", "house"),
    ("sb_", "ship"), ("fld", "world"), ("moonfish", "moonfish"), ("append", "other"),
]
KIND_ORDER = ["chest", "motscpt", "touch", "ladder", "npc", "house", "moonfish", "wall", "ground", "kmap", "effect",
              "ship", "world", "other"]


def kind_of(name):
    n = name.lower()
    for prefix, kind in KINDS:
        if n.startswith(prefix):
            return kind
    return "other"


def path_of(area):
    return os.path.join(FIELD_DIR, area + ".mld")


def area_ids():
    """Every `field/a*.mld` (variants such as a002aa09 included), sorted."""
    return sorted(f[:-4] for f in os.listdir(FIELD_DIR) if re.match(r"^a\d{3}[a-z]\w*\.mld$", f))


def script_of(area):
    """The area's script name (`a101b` -> `me101b`) if that file exists, else None."""
    m = re.match(r"^a(\d{3}[a-z])", area)
    if not m:
        return None
    name = "me" + m.group(1)
    return name if os.path.exists(os.path.join(FIELD_DIR, name + ".sct")) else None


def variants_of(script):
    """`me101b` / `a101b` -> the area mld files that belong to the script's map, base first: [`a101b`, `a101ba04`,
    ...].  Only files that exist on the disc; [] when the extract is missing or the name is not an area script."""
    m = re.match(r"^(?:[Mm][Ee]|a)(\d{3}[a-z])", script, re.I)
    if not m:
        return []
    base = "a" + m.group(1).lower()
    try:
        ids = area_ids()
    except OSError:
        return []
    return ([base] if base in ids else []) + [a for a in ids if a != base and a.startswith(base)]


def label_of(rec):
    """The script label this record triggers: objId as `M%05d`, or None.  Ids above 9999 or negative are not
    labels (`append` carries 0xFFFFC3B4)."""
    o = rec["objId"]
    return "M%05d" % o if 0 < o < 100000 else None


# --------------------------------------------------------------------------- #

def _idlist(d, p, signed=False):
    if not p or p + 4 > len(d):
        return None
    (n,) = struct.unpack_from(">i", d, p)
    if n < 0 or n > MAX_LIST or p + 4 + 4 * n > len(d):
        return None
    return list(struct.unpack_from(">%d%s" % (n, "i" if signed else "I"), d, p + 4))


def _cstr(b):
    return b.split(b"\0")[0].decode("latin1")


def header(d):
    count, rec_off, meta, chunk, tex = struct.unpack_from(">5I", d, 0)
    return {"count": count, "recOff": rec_off, "metaOff": meta, "chunkOff": chunk, "texBankOff": tex,
            "magic": d[0x14:0x18].decode("latin1") if d[0x14:0x18] == b"NMLD" else ""}


def _model_ref(d, ident):
    """models[] entry -> {ref, njcm, njtl, nmdm} (file offsets), or None for the 'no model' id 0."""
    if not ident or ident + 16 > len(d):
        return None
    njcm_rel, mot_rel, njtl_rel, _ = struct.unpack_from(">4I", d, ident)
    out = {"ref": ident, "njcm": ident + njcm_rel, "njtl": ident + njtl_rel if njtl_rel else None,
           "nmdm": ident + mot_rel if mot_rel else None}
    if d[out["njcm"]:out["njcm"] + 4] != b"NJCM":
        out["bad"] = True
    return out


def _tag(d, off):
    return d[off:off + 4].decode("latin1") if 0 <= off <= len(d) - 4 else ""


def records(d):
    h = header(d)
    out = []
    for i in range(h["count"]):
        o = h["recOff"] + i * REC_SIZE
        if o + REC_SIZE > len(d):
            break
        r = d[o:o + REC_SIZE]
        rid, obj, p_ground, p_vis, p_par, p_mod, p_col, p_mot, p_tex = struct.unpack_from(">iI7I", r, 0)
        name = _cstr(r[0x24:0x38])
        pos = struct.unpack_from(">3f", r, 0x44)
        rot = struct.unpack_from(">3f", r, 0x50)
        scl = struct.unpack_from(">3f", r, 0x5C)
        models = [m for m in (_model_ref(d, x) for x in (_idlist(d, p_mod) or [])) if m]
        col = [{"offset": x, "tag": _tag(d, x), "size": struct.unpack_from(">I", d, x + 4)[0] if x + 8 <= len(d)
                else 0} for x in (_idlist(d, p_col) or []) if x]
        mot = [({"offset": x, "tag": _tag(d, x)} if x else None) for x in (_idlist(d, p_mot) or [])]
        tex = []
        if p_tex and p_tex + 8 <= len(d):
            lst, n = struct.unpack_from(">Ii", d, p_tex)
            for k in range(min(max(n, 0), 64)):
                if lst + k * 12 + 4 <= len(d):
                    (np_,) = struct.unpack_from(">I", d, lst + k * 12)
                    if np_ and np_ < len(d):
                        tex.append(_cstr(d[np_:np_ + 32]))
        rec = {"index": i, "id": rid, "objId": obj, "name": name, "kind": kind_of(name),
               "pos": [round(x, 4) for x in pos], "rot": [round(x, 4) for x in rot],
               "scale": [round(x, 4) for x in scl],
               "ground": _idlist(d, p_ground) or [], "visible": _idlist(d, p_vis) or [],
               "params": _idlist(d, p_par, signed=True) or [],
               "models": models, "collision": col, "motions": mot, "texGroup": tex}
        rec["label"] = label_of(rec)
        out.append(rec)
    return out


_cache = {}
_placed = {}


def buffer(area):
    if area not in _cache:
        _cache[area] = aklz.load(path_of(area))
    return _cache[area]


def placed(area):
    """{objId: [(name, n_params, params[8] or None)]} for one area file -- the cheap decode the chest lookup needs
    (no models / collision).  Raises OSError when the file is missing."""
    if area not in _placed:
        d = buffer(area)
        h = header(d)
        out = {}
        for i in range(h["count"]):
            o = h["recOff"] + i * REC_SIZE
            if o + REC_SIZE > len(d):
                break
            _, obj, _, _, p_par = struct.unpack_from(">iI3I", d, o)
            par = _idlist(d, p_par, signed=True) or []
            out.setdefault(obj, []).append((_cstr(d[o + 0x24:o + 0x38]), len(par), par[8] if len(par) > 8 else None))
        _placed[area] = out
    return _placed[area]


def chest_kind(n_params, p8):
    """scptTREASURE's `kind`: params[8] when the list has > 8 words, else 0 (scpteve.c)."""
    return p8 if n_params > 8 and p8 is not None else 0


def chest_flags(script, obj):
    """The flag(s) scptTREASURE sets for placed object `obj` in the script's map.

    -> {"flags": sorted [0x800 + kind, ...], "areas": {flag: [area files]}, "name": record name, "reason": ""}; flags is
    empty and `reason` says why when nothing resolves ("unresolved: ..."): no area files, or no record with that objId
    in the base file nor in any variant.  The base file wins; variants are consulted only when it has no record."""
    areas = variants_of(script)
    if not areas:
        return {"flags": [], "areas": {}, "name": "", "reason": "unresolved: no field/a*.mld for %s (disc extract "
                "missing?)" % script}
    for pool in ([areas[0]], areas[1:]) if len(areas) > 1 else ([areas[0]],):
        by, name = {}, ""
        for a in pool:
            for nm, n, p8 in placed(a).get(obj, []):
                by.setdefault(0x800 + chest_kind(n, p8), []).append(a)
                name = name or nm
        if by:
            return {"flags": sorted(by), "areas": by, "name": name, "reason": ""}
    return {"flags": [], "areas": {}, "name": "", "reason": "unresolved: objId %d has no record in %s%s" % (
        obj, areas[0], " or its %d variant file(s)" % (len(areas) - 1) if len(areas) > 1 else "")}


def load(area):
    d = buffer(area)
    h = header(d)
    return {"area": area, "path": "field/%s.mld" % area, "size": len(d), "count": h["count"], "header": h,
            "script": script_of(area), "records": records(d),
            "textures": [t["name"] for t in ninja.texture_bank(d)]}


# --------------------------------------------------------------------------- #
# Geometry: one NJCM, baked to rest pose in its own space (the record's transform is applied by the caller).

def _mul(a, b):
    """3x4 * 3x4 (row-major lists of 3 rows of 4)."""
    return [[a[r][0] * b[0][c] + a[r][1] * b[1][c] + a[r][2] * b[2][c] + (a[r][3] if c == 3 else 0.0)
             for c in range(4)] for r in range(3)]


def _xf(m, p):
    return (m[0][0] * p[0] + m[0][1] * p[1] + m[0][2] * p[2] + m[0][3],
            m[1][0] * p[0] + m[1][1] * p[1] + m[1][2] * p[2] + m[1][3],
            m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2] + m[2][3])


def _xn(m, n):
    return (m[0][0] * n[0] + m[0][1] * n[1] + m[0][2] * n[2],
            m[1][0] * n[0] + m[1][1] * n[1] + m[1][2] * n[2],
            m[2][0] * n[0] + m[2][1] * n[1] + m[2][2] * n[2])


def bake(buf, njcm_offset, names=None, bank=None):
    """NJCM -> {pos:[x,y,z...], nrm:[...], uv:[u,v...], groups:[{tex, name, idx:[...]}], bones, triangles}.

    Every bone's world matrix is accumulated down the NJS_OBJECT tree (Ninja ZYX, njcm.matrix); each corner is the
    weight-blended sum of its contributions (the same data /api/mesh sends as `skin`, resolved at rest pose).
    `names` = the NJTL names, `bank` = ninja.texture_bank(buf): a group's `tex` is then the GVRT file offset (or
    None when the name is not in the container's bank).  Hit-box volumes are dropped."""
    sk = njcm.parse_skinned(buf, njcm_offset)
    world = []
    for b in sk.bones:
        m = njcm.matrix({"pos": b["pos"], "rot": b["rot"], "scl": b["scl"]})
        world.append(_mul(world[b["parent"]], m) if b["parent"] is not None else m)
    by_name = {t["name"]: t["gvrt"] for t in (bank or [])}
    corners = sk.resolve()
    pos, nrm, uv = [], [], []
    for c in corners:
        sx = sy = sz = nx = ny = nz = 0.0
        tw = 0.0
        for (bone, p, n, w) in c["skin"]:
            q = _xf(world[bone], p)
            v = _xn(world[bone], n)
            sx += q[0] * w
            sy += q[1] * w
            sz += q[2] * w
            nx += v[0] * w
            ny += v[1] * w
            nz += v[2] * w
            tw += w
        if tw > 0 and abs(tw - 1.0) > 1e-3:        # unnormalised weights: renormalise instead of shrinking
            sx, sy, sz, nx, ny, nz = (x / tw for x in (sx, sy, sz, nx, ny, nz))
        ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        pos += [sx, sy, sz]
        nrm += [nx / ln, ny / ln, nz / ln]
        uv += [c["uv"][0], c["uv"][1]]
    groups = []
    for g in sk.groups:
        if g.get("volume"):
            continue
        idx = [i for t in g["tris"] for i in t]
        if not idx:
            continue
        tid = g["texture"]
        nm = names[tid] if names and tid is not None and tid < len(names) else None
        groups.append({"tid": tid, "name": nm, "tex": by_name.get(nm) if nm else None, "idx": idx})
    return {"pos": pos, "nrm": nrm, "uv": uv, "groups": groups,
            "triangles": sum(len(g["idx"]) // 3 for g in groups), "bones": len(sk.bones)}


def rec_matrix(rec):
    """The record's world matrix (3x4): T(pos) . Ry . Rx . Rz . S(scale), angles in degrees.

    This is the order the game itself applies to a record's placement when it builds the walk-mesh node
    (gndObjPushMatrix, ground.c / XformRotateXYZ: a point is turned Z, then X, then Y;
    tools/gamedata/gndmesh.py).  It differs from njcm.matrix's ZYX (the NJS_OBJECT bone order) only for records with
    two or more non-zero angles (~9 % of records).  That the visible models use the same order as the collision
    node is inferred (same record fields, same placement code path), not read from the draw code."""
    px, py, pz = rec["pos"]
    sx, sy, sz = rec["scale"]
    rx, ry, rz = [math.radians(a) for a in rec["rot"]]
    cx, sxr, cy, syr, cz, szr = math.cos(rx), math.sin(rx), math.cos(ry), math.sin(ry), math.cos(rz), math.sin(rz)
    # Ry . Rx . Rz
    m = [[cy * cz + syr * sxr * szr, -cy * szr + syr * sxr * cz, syr * cx, px],
         [cx * szr, cx * cz, -sxr, py],
         [-syr * cz + cy * sxr * szr, syr * szr + cy * sxr * cz, cy * cx, pz]]
    for r in range(3):
        for c, s_ in enumerate((sx, sy, sz)):
            m[r][c] *= s_
    return m


# --------------------------------------------------------------------------- #

def _short(r):
    return {k: r[k] for k in ("index", "id", "objId", "name", "kind", "label", "pos", "rot", "scale")}


def cmd_list(area):
    doc = load(area)
    print("%s: %d records, script %s" % (area, doc["count"], doc["script"]))
    for r in doc["records"]:
        ref = r["models"][0] if r["models"] else None
        print("%3d %-8s %-18s obj=%-6d %-7s pos=(%8.1f %8.1f %8.1f) rot=(%6.1f %6.1f %6.1f) scl=(%5.2f %5.2f %5.2f)"
              " mdl=%s col=%s mot=%d gnd=%s" % (
                  r["index"], r["kind"], r["name"], r["objId"] if r["objId"] < 0x80000000 else -1,
                  r["label"] or "-", *r["pos"], *r["rot"], *r["scale"],
                  "0x%X" % ref["njcm"] if ref else "-",
                  ",".join(c["tag"] for c in r["collision"]) or "-", sum(1 for m in r["motions"] if m),
                  r["ground"] or "-"))


def cmd_json(area):
    doc = load(area)
    print(json.dumps(doc, indent=1))


def hit_rates(areas):
    """{area: {kind: [records, with label in script]}, ...} + the reverse (labels with a record)."""
    import sctdis
    out = {}
    for a in areas:
        s = script_of(a)
        if not s:
            continue
        try:
            labs = {l["name"] for l in sctdis.load(s)["labels"] if re.match(r"^M\d{5}$", l["name"])}
            recs = records(buffer(a))
        except Exception as e:                                   # noqa: BLE001
            print("skip", a, e, file=sys.stderr)
            continue
        ids = {r["label"] for r in recs if r["label"]}
        kinds = {}
        for r in recs:
            k = kinds.setdefault(r["kind"], [0, 0])
            k[0] += 1
            k[1] += 1 if r["label"] in labs else 0
        out[a] = {"kinds": kinds, "labels": len(labs), "labels_with_rec": len(labs & ids),
                  "records": len(recs), "records_hit": sum(v[1] for v in kinds.values())}
    return out


def cmd_hits(pattern):
    areas = [a for a in area_ids() if fnmatch.fnmatch(a, pattern)]
    res = hit_rates(areas)
    tot = {}
    tl = tw = 0
    for a, r in res.items():
        kk = " ".join("%s %d/%d" % (k, v[1], v[0]) for k, v in sorted(r["kinds"].items()) if v[1])
        print("%-10s labels %3d/%3d have a record | recs hitting a label %3d/%3d | %s" % (
            a, r["labels_with_rec"], r["labels"], r["records_hit"], r["records"], kk))
        tl += r["labels"]
        tw += r["labels_with_rec"]
        for k, v in r["kinds"].items():
            t = tot.setdefault(k, [0, 0])
            t[0] += v[0]
            t[1] += v[1]
    print("TOTAL labels M%%05d with a record: %d/%d" % (tw, tl))
    for k, v in sorted(tot.items()):
        print("  %-8s records %5d, with a label in the script %5d (%.0f%%)" % (k, v[0], v[1], 100.0 * v[1] / v[0]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("list", "json"):
        sub.add_parser(n).add_argument("area")
    sub.add_parser("hits").add_argument("glob", nargs="?", default="a*")
    a = ap.parse_args(argv)
    {"list": cmd_list, "json": cmd_json, "hits": cmd_hits}[a.cmd](a.area if a.cmd != "hits" else a.glob)


if __name__ == "__main__":
    main()
