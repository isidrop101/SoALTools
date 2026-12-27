#!/usr/bin/env python3
"""Structural check of a .glb written by gltf.py -- stdlib only, no glTF validator.

    tools/gamedata/gltfcheck.py FILE.glb [...]                  # structure
    tools/gamedata/gltfcheck.py FILE.glb --pose CONTAINER [NJCM]  # + pose vs the viewer

Structure: GLB framing, buffer views and accessors inside the buffer, accessor
min/max against the data, index and joint ranges, weights summing to 1, every
node / skin joint / material / texture / image / animation target existing, the
node graph a forest, inverse bind matrices that really invert the joints' rest world
matrices, animation inputs strictly increasing and quaternions unit, PNGs that
open.  It is not the Khronos validator and checks nothing about
how a given importer reads the file.

`--pose` is the behavioural check: for each animation, at whole frames (the game's 30 fps
ticks; between two keys whose Euler triples jump, a half-frame is a glitch in the
Euler lerp that a quaternion slerp does not reproduce), it poses the exported file
(node TRS from the animation, then linear blend skinning with the file's own
joints / weights / inverse bind matrices) and compares every vertex with the
viewer's pose of the same model (mesh.js `pose()` re-expressed over
`njcm.parse_skinned` + `parse_motion`), at several frames.  The report is the worst
distance, in game units.
"""
import json
import math
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

COMP = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4),
        5126: ("f", 4)}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}


def read_glb(path):
    data = open(path, "rb").read()
    magic, ver, length = struct.unpack_from("<III", data, 0)
    assert magic == 0x46546C67 and ver == 2, "not a glTF 2.0 GLB"
    assert length == len(data), f"length {length} != file {len(data)}"
    o, js, binb = 12, None, b""
    while o < length:
        n, kind = struct.unpack_from("<II", data, o)
        body = data[o + 8:o + 8 + n]
        assert n % 4 == 0, "chunk not 4-aligned"
        if kind == 0x4E4F534A:
            js = json.loads(body)
        elif kind == 0x004E4942:
            binb = body
        o += 8 + n
    assert js is not None, "no JSON chunk"
    return js, binb


class G:
    def __init__(self, js, binb):
        self.js, self.bin = js, binb

    def acc(self, i):
        """The values of accessor i as a list of tuples (or scalars)."""
        a = self.js["accessors"][i]
        bv = self.js["bufferViews"][a["bufferView"]]
        fmt, size = COMP[a["componentType"]]
        w = WIDTH[a["type"]]
        stride = bv.get("byteStride") or size * w
        base = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
        assert base + stride * (a["count"] - 1) + size * w <= len(self.bin), \
            f"accessor {i} overruns the buffer"
        out = []
        for k in range(a["count"]):
            row = struct.unpack_from("<%d%s" % (w, fmt), self.bin, base + k * stride)
            out.append(row[0] if w == 1 else row)
        return out


def check(path, log=print):
    js, binb = read_glb(path)
    g = G(js, binb)
    err = []

    def bad(msg):
        err.append(msg)

    nodes = js["nodes"]
    N = len(nodes)
    # the BIN chunk may carry up to 3 bytes of padding past the buffer's byteLength
    assert 0 <= len(binb) - js["buffers"][0]["byteLength"] < 4, "buffer length mismatch"
    for i, bv in enumerate(js.get("bufferViews", [])):
        if bv["byteOffset"] + bv["byteLength"] > len(binb):
            bad(f"bufferView {i} outside the buffer")
        if bv["byteOffset"] % 4:
            bad(f"bufferView {i} not 4-aligned")

    # accessors: count, bounds, min/max
    for i, a in enumerate(js.get("accessors", [])):
        try:
            vals = g.acc(i)
        except Exception as e:
            bad(f"accessor {i}: {e}")
            continue
        if "min" in a:
            w = WIDTH[a["type"]]
            cols = list(zip(*[(v if w > 1 else (v,)) for v in vals])) if vals else []
            for k, col in enumerate(cols):
                if not (math.isclose(min(col), a["min"][k], rel_tol=1e-5, abs_tol=1e-5)
                        and math.isclose(max(col), a["max"][k], rel_tol=1e-5,
                                         abs_tol=1e-5)):
                    bad(f"accessor {i} min/max wrong in component {k}")
                    break
        for v in vals if a["componentType"] == 5126 else []:
            for x in (v if isinstance(v, tuple) else (v,)):
                if not math.isfinite(x):
                    bad(f"accessor {i} has a non-finite value")
                    break

    # node graph
    parent = {}
    for i, n in enumerate(nodes):
        for c in n.get("children", []):
            if not 0 <= c < N:
                bad(f"node {i}: child {c} missing")
            elif c in parent:
                bad(f"node {c} has two parents")
            parent[c] = i
    for i in range(N):                       # cycles
        seen, j = set(), i
        while j in parent:
            if j in seen:
                bad(f"cycle through node {i}")
                break
            seen.add(j)
            j = parent[j]
    for s in js["scenes"]:
        for n in s["nodes"]:
            if not 0 <= n < N or n in parent:
                bad(f"scene root {n} invalid / not a root")

    # world matrices at rest (for the IBM check)
    def trs(n):
        t = n.get("translation", [0, 0, 0])
        x, y, z, w = n.get("rotation", [0, 0, 0, 1])
        s = n.get("scale", [1, 1, 1])
        R = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
             [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
             [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
        return [[R[r][c] * s[c] for c in range(3)] + [t[r]] for r in range(3)] \
            + [[0, 0, 0, 1]]

    def mm(a, b):
        return [[sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)]
                for r in range(4)]

    wm = {}

    def world(i):
        if i not in wm:
            m = trs(nodes[i])
            wm[i] = mm(world(parent[i]), m) if i in parent else m
        return wm[i]

    # meshes
    for mi, m in enumerate(js.get("meshes", [])):
        for pi, p in enumerate(m["primitives"]):
            at = p["attributes"]
            nv = js["accessors"][at["POSITION"]]["count"]
            for k, ai in at.items():
                if js["accessors"][ai]["count"] != nv:
                    bad(f"mesh {mi} prim {pi}: {k} count != POSITION")
            idx = g.acc(p["indices"])
            if idx and max(idx) >= nv:
                bad(f"mesh {mi} prim {pi}: index {max(idx)} >= {nv}")
            if len(idx) % 3:
                bad(f"mesh {mi} prim {pi}: index count not a multiple of 3")
            if "material" in p and p["material"] >= len(js.get("materials", [])):
                bad(f"mesh {mi} prim {pi}: material missing")
            if "JOINTS_0" in at:
                joints = g.acc(at["JOINTS_0"])
                weights = g.acc(at["WEIGHTS_0"])
                skin_ok = [n.get("skin") for n in nodes if n.get("mesh") == mi]
                if not skin_ok or skin_ok[0] is None:
                    bad(f"mesh {mi}: JOINTS_0 but no node carries a skin")
                else:
                    nj = len(js["skins"][skin_ok[0]]["joints"])
                    if joints and max(max(j) for j in joints) >= nj:
                        bad(f"mesh {mi}: joint index out of range")
                for v, (j, w) in enumerate(zip(joints, weights)):
                    if abs(sum(w) - 1) > 1e-3:
                        bad(f"mesh {mi}: weights of vertex {v} sum to {sum(w)}")
                        break
    for ni, n in enumerate(nodes):
        if "mesh" in n and n["mesh"] >= len(js.get("meshes", [])):
            bad(f"node {ni}: mesh missing")
        if "skin" in n and "mesh" not in n:
            bad(f"node {ni}: skin without mesh")

    # skins
    for si, s in enumerate(js.get("skins", [])):
        for j in s["joints"]:
            if not 0 <= j < N:
                bad(f"skin {si}: joint {j} missing")
        ibm = g.acc(s["inverseBindMatrices"])
        if len(ibm) != len(s["joints"]):
            bad(f"skin {si}: {len(ibm)} IBMs for {len(s['joints'])} joints")
            continue
        worst = 0.0
        for j, m in zip(s["joints"], ibm):
            inv = [[m[c * 4 + r] for c in range(4)] for r in range(4)]
            prod = mm(inv, world(j))
            worst = max(worst, max(abs(prod[r][c] - (r == c)) for r in range(4)
                                   for c in range(4)))
        if worst > 1e-3:
            bad(f"skin {si}: inverseBindMatrices * rest world = identity off by {worst:.2g}")
        if "skeleton" in s and not 0 <= s["skeleton"] < N:
            bad(f"skin {si}: skeleton missing")

    # textures
    for ti, t in enumerate(js.get("textures", [])):
        if not 0 <= t["source"] < len(js.get("images", [])):
            bad(f"texture {ti}: image missing")
        if "sampler" in t and not 0 <= t["sampler"] < len(js.get("samplers", [])):
            bad(f"texture {ti}: sampler missing")
    for ii, im in enumerate(js.get("images", [])):
        bv = js["bufferViews"][im["bufferView"]]
        png = binb[bv["byteOffset"]:bv["byteOffset"] + bv["byteLength"]]
        if png[:8] != b"\x89PNG\r\n\x1a\n":
            bad(f"image {ii}: not a PNG")
        else:                                       # walk the chunk CRCs
            o = 8
            while o < len(png):
                n, = struct.unpack_from(">I", png, o)
                tag, body = png[o + 4:o + 8], png[o + 8:o + 8 + n]
                crc, = struct.unpack_from(">I", png, o + 8 + n)
                if zlib.crc32(tag + body) != crc:
                    bad(f"image {ii}: bad CRC in {tag}")
                    break
                o += 12 + n
    for mi, m in enumerate(js.get("materials", [])):
        bt = m.get("pbrMetallicRoughness", {}).get("baseColorTexture")
        if bt and bt["index"] >= len(js.get("textures", [])):
            bad(f"material {mi}: texture missing")
        if m.get("alphaMode", "OPAQUE") not in ("OPAQUE", "MASK", "BLEND"):
            bad(f"material {mi}: bad alphaMode")

    # animations
    for ai, an in enumerate(js.get("animations", [])):
        for ci, c in enumerate(an["channels"]):
            tgt = c["target"]
            if not 0 <= tgt["node"] < N:
                bad(f"animation {ai} channel {ci}: node {tgt['node']} missing")
            sm = an["samplers"][c["sampler"]]
            t = g.acc(sm["input"])
            v = g.acc(sm["output"])
            if len(t) != len(v):
                bad(f"animation {ai} channel {ci}: {len(t)} times, {len(v)} values")
            if any(b <= a for a, b in zip(t, t[1:])):
                bad(f"animation {ai} channel {ci}: times not strictly increasing")
            if tgt["path"] == "rotation":
                for q in v:
                    if abs(math.sqrt(sum(x * x for x in q)) - 1) > 1e-3:
                        bad(f"animation {ai} channel {ci}: non-unit quaternion")
                        break
    summary = {k: len(js.get(k, [])) for k in ("nodes", "meshes", "skins", "materials",
                                               "textures", "images", "animations")}
    summary["bytes"] = os.path.getsize(path)
    log(f"{path}: " + " ".join(f"{k}={v}" for k, v in summary.items())
        + ("  OK" if not err else f"  {len(err)} PROBLEMS"))
    for e in err[:20]:
        log("   - " + e)
    return err


# --------------------------------------------------------------------------- #
# pose comparison

def _sample(keys, f, fallback):
    if not keys:
        return fallback
    if f <= keys[0][0]:
        return keys[0][1:4]
    if f >= keys[-1][0]:
        return keys[-1][1:4]
    for i in range(1, len(keys)):
        if f <= keys[i][0]:
            a, b = keys[i - 1], keys[i]
            t = (f - a[0]) / max(b[0] - a[0], 1e-6)
            return [a[k] + (b[k] - a[k]) * t for k in (1, 2, 3)]
    return fallback


def viewer_pose(sk, corners, motion, frame):
    """mesh.js pose(): per-corner positions for a motion at a frame (motion=None: rest)."""
    import gltf
    bones = []
    W = []
    for i, b in enumerate(sk.bones):
        k = (motion["nodes"][i] if motion and i < len(motion["nodes"]) else {})
        pos = _sample(k.get("pos"), frame, b["pos"])
        rot = _sample(k.get("rot"), frame, [r * gltf.BAMS for r in b["rot"]])
        scl = _sample(k.get("scl"), frame, b["scl"])
        L = gltf.local_matrix(pos, rot, scl)
        p = b["parent"]
        W.append(gltf.concat(W[p], L) if p is not None else L)
        bones.append(L)
    out = []
    for c in corners:
        x = y = z = 0.0
        # Weights are stored as n/255 and often sum to 254/255, which the viewer
        # applies as-is (a 0.4% pull toward the world origin: 1.4 units on a
        # character 360 units from it).  The export normalises, so compare like with like.
        tot = sum(w for (_b, _p, _n, w) in c["skin"]) or 1.0
        for (bi, p, n, w) in c["skin"]:
            w = w / tot
            M = W[bi]
            x += w * (M[0] * p[0] + M[1] * p[1] + M[2] * p[2] + M[3])
            y += w * (M[4] * p[0] + M[5] * p[1] + M[6] * p[2] + M[7])
            z += w * (M[8] * p[0] + M[9] * p[1] + M[10] * p[2] + M[11])
        out.append((x, y, z))
    return out


def file_pose(js, g, anim, t):
    """Pose the exported skinned mesh at time t: list of vertex positions of mesh 0 (prim 0
    attributes, the shared vertex arrays)."""
    N = len(js["nodes"])
    local = [dict(n) for n in js["nodes"]]
    if anim is not None:
        for c in js["animations"][anim]["channels"]:
            sm = js["animations"][anim]["samplers"][c["sampler"]]
            ts, vs = g.acc(sm["input"]), g.acc(sm["output"])
            if t <= ts[0]:
                v = vs[0]
            elif t >= ts[-1]:
                v = vs[-1]
            else:
                k = next(i for i in range(1, len(ts)) if t <= ts[i])
                u = (t - ts[k - 1]) / (ts[k] - ts[k - 1])
                a, b = vs[k - 1], vs[k]
                if c["target"]["path"] == "rotation":
                    d = sum(x * y for x, y in zip(a, b))
                    b2 = b if d >= 0 else tuple(-x for x in b)
                    d = abs(d)
                    if d > 0.9995:
                        v = tuple(x + (y - x) * u for x, y in zip(a, b2))
                    else:
                        th = math.acos(d)
                        s0 = math.sin((1 - u) * th) / math.sin(th)
                        s1 = math.sin(u * th) / math.sin(th)
                        v = tuple(s0 * x + s1 * y for x, y in zip(a, b2))
                    nn = math.sqrt(sum(x * x for x in v))
                    v = tuple(x / nn for x in v)
                else:
                    v = tuple(x + (y - x) * u for x, y in zip(a, b))
            key = {"translation": "translation", "rotation": "rotation",
                   "scale": "scale"}[c["target"]["path"]]
            local[c["target"]["node"]][key] = list(v)
    parent = {c: i for i, n in enumerate(js["nodes"]) for c in n.get("children", [])}
    wm = {}

    def mm(a, b):
        return [[sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)]
                for r in range(4)]

    def trs(n):
        tt = n.get("translation", [0, 0, 0])
        x, y, z, w = n.get("rotation", [0, 0, 0, 1])
        s = n.get("scale", [1, 1, 1])
        R = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
             [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
             [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
        return [[R[r][c] * s[c] for c in range(3)] + [tt[r]] for r in range(3)] \
            + [[0, 0, 0, 1]]

    def world(i):
        if i not in wm:
            m = trs(local[i])
            wm[i] = mm(world(parent[i]), m) if i in parent else m
        return wm[i]

    mesh_node = next(i for i, n in enumerate(js["nodes"]) if "skin" in n)
    skin = js["skins"][js["nodes"][mesh_node]["skin"]]
    prim = js["meshes"][js["nodes"][mesh_node]["mesh"]]["primitives"][0]["attributes"]
    ibm = g.acc(skin["inverseBindMatrices"])
    P = g.acc(prim["POSITION"])
    J = g.acc(prim["JOINTS_0"])
    Wt = g.acc(prim["WEIGHTS_0"])
    jm = []
    for j, m in zip(skin["joints"], ibm):
        inv = [[m[c * 4 + r] for c in range(4)] for r in range(4)]
        jm.append(mm(world(j), inv))
    out = []
    for p, js_, ws in zip(P, J, Wt):
        v = [0.0, 0.0, 0.0]
        for jk, wk in zip(js_, ws):
            if wk == 0:
                continue
            M = jm[jk]
            for r in range(3):
                v[r] += wk * (M[r][0] * p[0] + M[r][1] * p[1] + M[r][2] * p[2] + M[r][3])
        out.append(tuple(v))
    return out


def pose_compare(path, container, njcm_off=None, frames_per_anim=6, log=print):
    import ninja
    import njcm
    import gltf
    js, binb = read_glb(path)
    g = G(js, binb)
    _rel, buf = gltf.load(container)
    off = gltf.pick_model(buf, njcm_off)[0]
    blk = next(b for b in ninja.blocks(buf) if off in b["models"])
    sk = njcm.parse_skinned(buf, off)
    corners = sk.resolve()
    # The exported vertex arrays are the used corners in index order; rebuild that list.
    used = sorted({c for gp in sk.groups if not gp.get("volume") for t in gp["tris"]
                   for c in t})
    mesh_node = next((n for n in js["nodes"] if "skin" in n), None)
    if mesh_node is None:
        log("   pose: model is rigid / has no skin, nothing to compare")
        return 0.0
    worst_all = 0.0
    motions = [None] + list(range(len(js.get("animations", []))))
    for a in motions:
        mo = None
        if a is not None:
            mi = int(js["animations"][a]["name"].split("_")[1])
            mo = njcm.parse_motion(buf, blk["motions"][mi], len(sk.bones))
            nfr = max(mo["frames"], 1)
        else:
            nfr = 1
        worst = 0.0
        for k in range(frames_per_anim if a is not None else 1):
            f = round((nfr - 1) * k / max(frames_per_anim - 1, 1)) if a is not None else 0
            ref = viewer_pose(sk, corners, mo, f)
            got = file_pose(js, g, a, f / gltf.FPS)
            for ci, gp in zip(used, got):
                r = ref[ci]
                d = math.dist(r, gp)
                worst = max(worst, d)
        worst_all = max(worst_all, worst)
        if worst > 0.05 or a is None:
            log(f"   pose {'rest' if a is None else js['animations'][a]['name']}: "
                f"max vertex distance {worst:.4f}")
    log(f"   pose vs viewer: worst distance over {len(motions) - 1} animations "
        f"= {worst_all:.4f} game units")
    return worst_all


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    pose = None
    if "--pose" in argv:
        i = argv.index("--pose")
        pose = argv[i + 1:i + 3]
        argv = argv[:i]
    if not argv:
        sys.exit(__doc__)
    bad = 0
    for p in argv:
        bad += bool(check(p))
        if pose:
            pose_compare(p, pose[0], pose[1] if len(pose) > 1 else None)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
