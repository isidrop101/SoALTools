#!/usr/bin/env python3
"""Export a Ninja model -- mesh, textures, skeleton, skin and motions -- as glTF 2.0 (.glb).

    tools/gamedata/gltf.py CONTAINER [MODEL] -o OUT.glb [--motions all|none|0,3,5]
    tools/gamedata/gltf.py CONTAINER --list                 # the models in a container
    tools/gamedata/gltf.py CONTAINER all -o OUT.glb         # every model of the container
    tools/gamedata/gltf.py --actor tm000 [--mesh N] -o OUT.glb
    tools/gamedata/gltf.py --actors character --outdir DIR  # batch, one .glb per actor

CONTAINER is a path under the extracted disc's `decomp/` ("bchara/mb024.mld") or an
absolute path.  MODEL is an NJCM offset (decimal or 0x..), `#N` for the Nth model in
the container (see --list), or `all`; the default is the model with the most
triangles.  Blender reads the result with File > Import > glTF 2.0.

This module decodes nothing itself: geometry is `njcm.parse_skinned` (the same walk
`/api/mesh` serves), textures are `gvr.decode` (the same decode `/api/texture` does),
motions are `njcm.parse_motion`, and the texture join is `ninja.blocks` +
`texture_bank` + `block_textures`.  What it adds is the translation into glTF.

Choices:

* **Units and axes: unchanged.**  Ninja is Y-up, right-handed, counter-clockwise front
  faces and a top-left UV origin -- exactly glTF's conventions -- so vertices, normals,
  UVs and winding go out as stored.  One game unit is one glTF "metre" (a character
  is ~30 units tall; scale it in Blender if wanted).
* **Skeleton.**  Every Ninja object (node) becomes a glTF node with its TRS.  Ninja
  composes `R = Rz * Ry * Rx` (BAMS: 0x10000 = 360 degrees) and scales the columns
  (`R * S`), the same as glTF's `T * R * S`, so rest transforms need no conversion
  beyond BAMS -> quaternion.
* **Skin.**  A model that draws from more than one bone is one skinned mesh: the
  vertex pool is baked to the bind pose (`sum(w * World_bone * local_pos)`), with
  JOINTS_0 / WEIGHTS_0 from the weighted contributions and inverseBindMatrices from
  the bones' rest world matrices.  A model that uses a single bone is a rigid mesh
  parented to that bone's node, in bone-local coordinates.
* **Motions.**  Every NMDM of the model's NJ block (the viewer's positional pairing)
  becomes a glTF animation at **30 fps** (what mesh.js plays: `frame * 1/30`).
  Position / scale keys are exported as stored (linear).  Rotation keys are
  interpolated as Euler angles by the game and the viewer, which is not what a
  quaternion slerp does, so a rotation track is re-sampled (every ~3 degrees of
  change) and written as quaternions; the result matches the viewer's pose to the
  sampling error, not the stored keys one-for-one.
* **Materials** (one primitive per material).  Wrap comes from the tiny chunk
  (`njCnkSetTexId`: clamp wins over mirror, default repeat), filter from its texid
  word (point sampled -> NEAREST).  **Alpha follows `njCnkNormalPlistU4a`: a strip
  with the Use-Alpha bit (0x08) is drawn in the translucent pass with the texture's
  alpha, so it is BLEND; every other strip ignores texture alpha (constant alpha in
  TEV), so it is OPAQUE** -- even if the texture has transparent texels.  The blend
  factors in force are kept in the material's `extras` (glTF can only express the
  usual src-alpha / inv-src-alpha one).  Material diffuse becomes the base colour
  factor; vertex colour types (D8888: baked lighting, which replaces the lit material
  in the game) go out as COLOR_0 and ignore the material diffuse.
* **Not exported**: hit boxes (untextured 8-corner volumes; `hit_boxes=True` to keep),
  `NSSM` shape motion, `NCAM` cameras, `NLIM`/`NJCA` (not on the disc), lighting
  (Blender lights the scene; `unlit=True` adds KHR_materials_unlit), and the
  game's per-frame effects.  Exporting several models of a container together
  (`all`) puts each at its own origin (a field container's actors all sit on it) and
  names their animations `<container>_<offset>:motion_NN`.

The module is the library the viewer's `/api/export.glb` calls.
"""
import argparse
import json
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz    # noqa: E402
import gvr     # noqa: E402
import paths  # noqa: E402
import ninja   # noqa: E402
import njcm    # noqa: E402

FPS = 30.0                       # mesh.js: `frame + dt * 30` -- "Ninja runs at 30fps"
ROT_STEP = 0.05                  # radians of Euler change per rotation sample (~3 deg)
BAMS = 2.0 * math.pi / 65536.0

# glTF constants
F32, U16, U32, U8 = 5126, 5123, 5125, 5121
ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 34962, 34963
WRAP = {0: 33071, 1: 10497, 2: 33648}      # GX clamp / repeat / mirror -> glTF sampler
NEAREST, LINEAR = 9728, 9729
LINEAR_MIPMAP_LINEAR = 9987


class ExportError(Exception):
    pass


# --------------------------------------------------------------------------- #
# small 3x4 / quaternion maths (Ninja convention: column vectors, R = Rz*Ry*Rx)

def local_matrix(pos, rot, scl):
    """3x4 row-major local transform; the same expression as mesh.js `local()`."""
    rx, ry, rz = rot
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    m = [cy * cz, cz * sx * sy - cx * sz, cx * cz * sy + sx * sz, pos[0],
         cy * sz, cx * cz + sx * sy * sz, -cz * sx + cx * sy * sz, pos[1],
         -sy, cy * sx, cx * cy, pos[2]]
    for r in range(3):
        for c in range(3):
            m[r * 4 + c] *= scl[c]
    return m


def concat(a, b):
    """3x4 * 3x4."""
    o = [0.0] * 12
    for r in range(3):
        for c in range(4):
            o[r * 4 + c] = (a[r * 4] * b[c] + a[r * 4 + 1] * b[4 + c]
                            + a[r * 4 + 2] * b[8 + c] + (a[r * 4 + 3] if c == 3 else 0.0))
    return o


def invert(m):
    """Inverse of a 3x4 affine matrix (3x3 by cofactors; singular -> identity linear)."""
    a, b, c, d, e, f, g, h, i = (m[0], m[1], m[2], m[4], m[5], m[6], m[8], m[9], m[10])
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-12:
        inv = [1, 0, 0, 0, 1, 0, 0, 0, 1]
    else:
        k = 1.0 / det
        inv = [(e * i - f * h) * k, (c * h - b * i) * k, (b * f - c * e) * k,
               (f * g - d * i) * k, (a * i - c * g) * k, (c * d - a * f) * k,
               (d * h - e * g) * k, (b * g - a * h) * k, (a * e - b * d) * k]
    t = (m[3], m[7], m[11])
    return [inv[0], inv[1], inv[2], -(inv[0] * t[0] + inv[1] * t[1] + inv[2] * t[2]),
            inv[3], inv[4], inv[5], -(inv[3] * t[0] + inv[4] * t[1] + inv[5] * t[2]),
            inv[6], inv[7], inv[8], -(inv[6] * t[0] + inv[7] * t[1] + inv[8] * t[2])]


def col_major(m):
    """3x4 row-major -> 16 floats, glTF column-major 4x4."""
    return [m[0], m[4], m[8], 0.0, m[1], m[5], m[9], 0.0,
            m[2], m[6], m[10], 0.0, m[3], m[7], m[11], 1.0]


def quat_mul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def euler_quat(rx, ry, rz):
    """Quaternion (x, y, z, w) of Ninja's R = Rz * Ry * Rx."""
    qx = (math.sin(rx / 2), 0.0, 0.0, math.cos(rx / 2))
    qy = (0.0, math.sin(ry / 2), 0.0, math.cos(ry / 2))
    qz = (0.0, 0.0, math.sin(rz / 2), math.cos(rz / 2))
    q = quat_mul(qz, quat_mul(qy, qx))
    n = math.sqrt(sum(v * v for v in q)) or 1.0
    return tuple(v / n for v in q)


def srgb_to_linear(v):
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def sane(v, lim=1e6):
    return v if math.isfinite(v) and abs(v) < lim else 0.0


# --------------------------------------------------------------------------- #
# the glTF document

class Doc:
    """A glTF 2.0 document under construction, with its single binary buffer."""

    def __init__(self, generator="tools/gamedata/gltf.py"):
        self.bin = bytearray()
        self.g = {"asset": {"version": "2.0", "generator": generator},
                  "scene": 0, "scenes": [{"nodes": []}], "nodes": [], "buffers": [],
                  "bufferViews": [], "accessors": [], "meshes": [], "materials": [],
                  "textures": [], "images": [], "samplers": [], "skins": [],
                  "animations": []}
        self._img, self._smp, self._tex, self._mat = {}, {}, {}, {}
        self.used_ext = set()

    # -- binary
    def view(self, data, target=None):
        while len(self.bin) % 4:
            self.bin.append(0)
        bv = {"buffer": 0, "byteOffset": len(self.bin), "byteLength": len(data)}
        if target:
            bv["target"] = target
        self.bin += data
        self.g["bufferViews"].append(bv)
        return len(self.g["bufferViews"]) - 1

    def accessor(self, values, ctype, kind, target=None, minmax=False, normalized=False):
        """Pack `values` (flat list) as an accessor of `kind` (SCALAR/VEC3/...)."""
        width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}[kind]
        fmt = {F32: "f", U16: "H", U32: "I", U8: "B"}[ctype]
        data = struct.pack("<%d%s" % (len(values), fmt), *values)
        acc = {"bufferView": self.view(data, target), "componentType": ctype,
               "count": len(values) // width, "type": kind}
        if normalized:
            acc["normalized"] = True
        if minmax and values:
            cols = [values[k::width] for k in range(width)]
            acc["min"] = [min(c) for c in cols]
            acc["max"] = [max(c) for c in cols]
        self.g["accessors"].append(acc)
        return len(self.g["accessors"]) - 1

    # -- shared resources
    def image(self, key, png, name):
        if key not in self._img:
            self.g["images"].append({"bufferView": self.view(png),
                                     "mimeType": "image/png", "name": name})
            self._img[key] = len(self.g["images"]) - 1
        return self._img[key]

    def sampler(self, wrap, filt):
        key = (wrap, filt)
        if key not in self._smp:
            mag = NEAREST if filt == 0 else LINEAR
            self.g["samplers"].append({"wrapS": WRAP[wrap[0]], "wrapT": WRAP[wrap[1]],
                                       "magFilter": mag,
                                       "minFilter": NEAREST if filt == 0 else LINEAR})
            self._smp[key] = len(self.g["samplers"]) - 1
        return self._smp[key]

    def texture(self, image, sampler):
        key = (image, sampler)
        if key not in self._tex:
            self.g["textures"].append({"source": image, "sampler": sampler})
            self._tex[key] = len(self.g["textures"]) - 1
        return self._tex[key]

    def material(self, key, build):
        if key not in self._mat:
            self.g["materials"].append(build())
            self._mat[key] = len(self.g["materials"]) - 1
        return self._mat[key]

    # -- output
    def glb(self):
        g = {k: v for k, v in self.g.items() if v != [] or k in ("scenes", "nodes")}
        g["buffers"] = [{"byteLength": len(self.bin)}]
        if self.used_ext:
            g["extensionsUsed"] = sorted(self.used_ext)
        js = json.dumps(g, separators=(",", ":"), allow_nan=False).encode()
        js += b" " * (-len(js) % 4)
        data = bytes(self.bin) + b"\0" * (-len(self.bin) % 4)
        total = 12 + 8 + len(js) + 8 + len(data)
        return (struct.pack("<III", 0x46546C67, 2, total)
                + struct.pack("<II", len(js), 0x4E4F534A) + js
                + struct.pack("<II", len(data), 0x004E4942) + data)


# --------------------------------------------------------------------------- #
# containers: which models are in one, and which motions go with them

def load(path, local=True):
    """(rel, bytes) of a container named relative to decomp/ -- or, if `local`, by a
    path on disk (the CLI; the HTTP API passes local=False and gets decomp/ only)."""
    if local and (os.path.isabs(path) or os.path.exists(path)):
        return path, aklz.load(path)
    if ".." in path or path.startswith("/") or "\\" in path or ":" in path:
        raise ExportError("bad path")
    return path, aklz.load(os.path.join(ninja.DECOMP, path))


def models(buf):
    """[{index, block, njcm, name, who, tris, bones, motions}] for every model, in
    container order.  `tris` is a cheap count from the same parse the exporter uses."""
    out = []
    blocks = ninja.blocks(buf)
    for bi, blk in enumerate(blocks):
        for off in blk["models"]:
            try:
                sk = njcm.parse_skinned(buf, off)
                tris = sum(len(g["tris"]) for g in sk.groups)
            except Exception:
                continue
            out.append({"index": len(out), "block": bi, "njcm": off,
                        "name": (blk["names"] or [""])[0],
                        "who": ninja.party_of(blk["names"]), "tris": tris,
                        "bones": len(sk.bones), "motions": len(blk["motions"])})
    return out


def pick_model(buf, spec):
    """Resolve MODEL: None -> biggest, 'all', '#N', or an NJCM offset -> list of offsets."""
    offs = [o for b in ninja.blocks(buf) for o in b["models"]]
    if not offs:
        raise ExportError("no models in this container")
    spec = "" if spec is None else str(spec)
    if spec == "":
        return [max(models(buf), key=lambda m: m["tris"])["njcm"]]
    if spec == "all":
        return offs
    if spec.startswith("#"):
        i = int(spec[1:])
        if not 0 <= i < len(offs):
            raise ExportError(f"model #{i}: container has {len(offs)}")
        return [offs[i]]
    off = int(spec, 0)
    if off not in offs:
        raise ExportError(f"no NJCM at offset {off} (0x{off:X})")
    return [off]


def _png_default(buf, off):
    w, h, rgba = gvr.decode(buf, off)
    return gvr.png(w, h, rgba), any(p[3] < 255 for p in rgba)


# --------------------------------------------------------------------------- #
# one model

def _norm3(v):
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    return (v[0] / n, v[1] / n, v[2] / n) if n > 1e-9 else (0.0, 1.0, 0.0)


class _Opts:
    def __init__(self, **kw):
        self.hit_boxes = kw.get("hit_boxes", False)
        self.double_sided = kw.get("double_sided", False)
        self.unlit = kw.get("unlit", False)
        self.material_colors = kw.get("material_colors", True)
        self.vertex_colors = kw.get("vertex_colors", True)
        # callable (buf, gvrt_offset) -> PNG bytes; /api/export.glb passes the
        # server's cached /api/texture decode
        self.png = kw.get("png") or (lambda b, off: _png_default(b, off)[0])
        self.name = kw.get("name")


def _bind(sk, corners, used, W):
    """Per used corner: bind-pose position / normal and the (<=4) joint weights.

    Returns (pos, nrm, infl, spread) where `infl[c]` is [(bone, weight)] and `spread`
    is the largest distance between one vertex's per-bone rest positions.  Linear
    blend skinning is exact only when that is ~0 (every bone's local copy of a vertex
    is the same point at rest, which is how Ninja writes weighted vertices).
    """
    pos, nrm, infl = {}, {}, {}
    spread = 0.0
    for c in used:
        contrib = corners[c]["skin"]
        merged = {}
        for (b, p, n, w) in contrib:
            m = merged.setdefault(b, [0.0, p, n])
            m[0] += w
        tot = sum(m[0] for m in merged.values())
        if not merged or tot <= 1e-6:
            pos[c], nrm[c], infl[c] = (0.0, 0.0, 0.0), (0.0, 1.0, 0.0), [(0, 1.0)]
            continue
        items = sorted(((b, m[0] / tot, m[1], m[2]) for b, m in merged.items()),
                       key=lambda t: -t[1])[:4]
        s = sum(t[1] for t in items)
        px = py = pz = nx = ny = nz = 0.0
        pts = []
        for (b, w, p, n) in items:
            w /= s
            M = W[b]
            q = (M[0] * p[0] + M[1] * p[1] + M[2] * p[2] + M[3],
                 M[4] * p[0] + M[5] * p[1] + M[6] * p[2] + M[7],
                 M[8] * p[0] + M[9] * p[1] + M[10] * p[2] + M[11])
            pts.append(q)
            px += w * q[0]
            py += w * q[1]
            pz += w * q[2]
            nx += w * (M[0] * n[0] + M[1] * n[1] + M[2] * n[2])
            ny += w * (M[4] * n[0] + M[5] * n[1] + M[6] * n[2])
            nz += w * (M[8] * n[0] + M[9] * n[1] + M[10] * n[2])
        for q in pts[1:]:
            spread = max(spread, math.dist(q, pts[0]))
        pos[c] = (px, py, pz)
        nrm[c] = _norm3((nx, ny, nz))
        infl[c] = [(b, w / s) for (b, w, _p, _n) in items]
    return pos, nrm, infl, spread


def add_model(doc, buf, rel, njcm_off, motions="all", opts=None, prefix=""):
    """Add one NJCM (skeleton, mesh, skin, motions) to `doc`; returns its root node."""
    opts = opts or _Opts()
    blocks = ninja.blocks(buf)
    blk = next((b for b in blocks if njcm_off in b["models"]), None)
    if blk is None:
        raise ExportError(f"no NJCM at 0x{njcm_off:X}")
    bank = ninja.texture_bank(buf)
    tmap = ninja.block_textures(blk, bank)
    sk = njcm.parse_skinned(buf, njcm_off)
    corners = sk.resolve()
    nb = len(sk.bones)
    base = os.path.splitext(os.path.basename(rel))[0]
    label = opts.name or f"{base}_{njcm_off:X}"

    # ---- skeleton: rest transforms, world matrices
    rest = [(tuple(sane(v) for v in b["pos"]),
             tuple(sane(r * BAMS, 1e3) for r in b["rot"]),
             tuple(sane(v) if v else 0.0 for v in b["scl"])) for b in sk.bones]
    W = []
    for i, b in enumerate(sk.bones):
        L = local_matrix(*rest[i])
        p = b["parent"]
        W.append(concat(W[p], L) if p is not None and p < i else L)

    # ---- triangles -> (material key, triangle list), skipping hit boxes
    tris_by_mat = {}          # material key -> [(a, b, c)]
    tex_name = {}             # material key -> texture name
    used = set()
    for g in sk.groups:
        if g.get("volume") and not opts.hit_boxes:
            continue
        gtris = g["tris"]
        if not gtris:
            continue
        tid = g["texture"]
        off = tmap.get(tid) if tid is not None else None
        runs = g.get("runs") or [(0, {"wrap": (1, 1), "filt": 1, "ua": False,
                                      "dbl": False, "blend": None, "dif": None})]
        for ri, (start, at) in enumerate(runs):
            stop = runs[ri + 1][0] if ri + 1 < len(runs) else len(gtris)
            for t in gtris[start:stop]:
                vc = opts.vertex_colors and all(corners[c]["col"] is not None for c in t)
                # vertex colours replace the lit material in the game, and a UA strip's
                # alpha is the raster alpha, so neither keeps the material diffuse
                key = (off, at["wrap"], at["filt"], at["ua"],
                       None if vc else at["dif"], at["blend"] if at["ua"] else None, vc)
                tris_by_mat.setdefault(key, []).append(t)
                if tid is not None and tid < len(blk["names"]):
                    tex_name.setdefault(key, blk["names"][tid])
                used.update(t)
    if not tris_by_mat:
        raise ExportError("model has no drawable triangles")

    # ---- nodes
    root = len(doc.g["nodes"])
    doc.g["nodes"].append({"name": label, "children": [],
                           "extras": {"container": rel, "njcm": njcm_off,
                                      "fps": FPS, "units": "game units, Y-up"}})
    node_of = []
    for i, b in enumerate(sk.bones):
        pos, rot, scl = rest[i]
        n = {"name": f"n{i:03d}", "extras": {"ninja_offset": b["offset"]}}
        if any(abs(v) > 1e-9 for v in pos):
            n["translation"] = list(pos)
        q = euler_quat(*rot)
        if max(abs(q[0]), abs(q[1]), abs(q[2])) > 1e-9:
            n["rotation"] = list(q)
        if any(abs(v - 1.0) > 1e-9 for v in scl):
            n["scale"] = list(scl)
        node_of.append(len(doc.g["nodes"]))
        doc.g["nodes"].append(n)
    for i, b in enumerate(sk.bones):
        p = b["parent"]
        host = root if p is None or p >= i else node_of[p]
        doc.g["nodes"][host].setdefault("children", []).append(node_of[i])

    # ---- which bones the mesh uses -> rigid or skinned
    bones_used = {b for c in used for (b, _p, _n, _w) in corners[c]["skin"]}
    rigid = len(bones_used) <= 1
    order = sorted(used)
    remap = {c: k for k, c in enumerate(order)}
    if rigid:
        host_bone = next(iter(bones_used), 0)
        ident = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0]
        Wb = [ident for _ in range(nb)]      # local space: positions stay as stored
        bpos, bnrm, infl, spread = _bind(sk, corners, used, Wb)
    else:
        bpos, bnrm, infl, spread = _bind(sk, corners, used, W)

    # ---- vertex accessors, shared by every primitive of the mesh
    P, N, T, J, WT, C = [], [], [], [], [], []
    for c in order:
        P += [sane(v) for v in bpos[c]]
        N += list(bnrm[c])
        uv = corners[c]["uv"]
        T += [sane(uv[0], 1e4), sane(uv[1], 1e4)]
        if not rigid:
            ij = infl[c] + [(0, 0.0)] * (4 - len(infl[c]))
            J += [b for b, _w in ij]
            WT += [w for _b, w in ij]
    any_col = any(corners[c]["col"] is not None for c in order) and opts.vertex_colors
    if any_col:
        for c in order:
            col = corners[c]["col"] or (255, 255, 255, 255)
            C += [v / 255.0 for v in col]
    attrs = {"POSITION": doc.accessor(P, F32, "VEC3", ARRAY_BUFFER, minmax=True),
             "NORMAL": doc.accessor(N, F32, "VEC3", ARRAY_BUFFER),
             "TEXCOORD_0": doc.accessor(T, F32, "VEC2", ARRAY_BUFFER)}
    if not rigid:
        attrs["JOINTS_0"] = doc.accessor(J, U16, "VEC4", ARRAY_BUFFER)
        attrs["WEIGHTS_0"] = doc.accessor(WT, F32, "VEC4", ARRAY_BUFFER)
    if any_col:
        attrs["COLOR_0"] = doc.accessor(C, F32, "VEC4", ARRAY_BUFFER)

    # ---- materials + primitives
    prims = []
    for key, tl in tris_by_mat.items():
        off, wrap, filt, ua, dif, blend, vc = key
        tname = tex_name.get(key)

        def build(off=off, wrap=wrap, filt=filt, ua=ua, dif=dif, blend=blend, vc=vc,
                  tname=tname):
            m = {"name": ("%s%s%s" % (tname or "untextured", "|blend" if ua else "",
                                      "|vc" if vc else "")),
                 "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 1.0},
                 "doubleSided": bool(opts.double_sided)}
            pbr = m["pbrMetallicRoughness"]
            r = g = b = 1.0
            a = 1.0
            if dif is not None and opts.material_colors:
                r, g, b = (srgb_to_linear(v / 255.0) for v in dif[:3])
                a = dif[3] / 255.0 if ua else 1.0
            pbr["baseColorFactor"] = [r, g, b, a]
            if off is not None:
                img = doc.image((rel, off), opts.png(buf, off), tname or f"tex_{off:X}")
                pbr["baseColorTexture"] = {
                    "index": doc.texture(img, doc.sampler(wrap, filt)), "texCoord": 0}
            if ua:
                m["alphaMode"] = "BLEND"
            ex = {"use_alpha": bool(ua)}
            if blend is not None:
                ex["blend_src"], ex["blend_dst"] = (blend >> 3) & 7, blend & 7
            m["extras"] = {"ninja": ex}
            if opts.unlit:
                m["extensions"] = {"KHR_materials_unlit": {}}
                doc.used_ext.add("KHR_materials_unlit")
            return m

        mi = doc.material((rel, key, opts.material_colors, opts.double_sided, opts.unlit),
                          build)
        idx = [remap[c] for t in tl for c in t]
        big = len(order) > 65535
        ib = doc.accessor(idx, U32 if big else U16, "SCALAR", ELEMENT_ARRAY_BUFFER)
        prims.append({"attributes": dict(attrs), "indices": ib, "material": mi,
                      "mode": 4})
    # per-material ordering: opaque first, blends last (Blender sorts by itself)
    prims.sort(key=lambda p: doc.g["materials"][p["material"]].get("alphaMode") == "BLEND")
    doc.g["meshes"].append({"name": label + "_mesh", "primitives": prims})
    mesh_i = len(doc.g["meshes"]) - 1
    mnode = {"name": label + "_mesh", "mesh": mesh_i,
             "extras": {"bind_spread": round(spread, 4), "rigid": rigid}}
    mn = len(doc.g["nodes"])
    doc.g["nodes"].append(mnode)
    if rigid:
        doc.g["nodes"][node_of[host_bone]].setdefault("children", []).append(mn)
    else:
        roots = [node_of[i] for i, b in enumerate(sk.bones)
                 if b["parent"] is None or b["parent"] >= i]
        doc.g["skins"].append({
            "name": label + "_skin", "joints": list(node_of),
            "inverseBindMatrices": doc.accessor(
                [v for i in range(nb) for v in col_major(invert(W[i]))], F32, "MAT4"),
            **({"skeleton": roots[0]} if len(roots) == 1 else {})})
        mnode["skin"] = len(doc.g["skins"]) - 1
        doc.g["nodes"][root]["children"].append(mn)
    doc.g["scenes"][0]["nodes"].append(root)

    # ---- motions
    if motions != "none" and blk["motions"]:
        want = (range(len(blk["motions"])) if motions in ("all", None)
                else [int(i) for i in motions])
        for mi_ in want:
            if not 0 <= mi_ < len(blk["motions"]):
                raise ExportError(f"motion #{mi_}: block has {len(blk['motions'])}")
            try:
                mo = njcm.parse_motion(buf, blk["motions"][mi_], nb)
            except Exception:
                mo = None
            if not mo:
                continue
            dropped = []
            anim = _animation(doc, mo, node_of, rest, f"{prefix}motion_{mi_:02d}", dropped)
            if anim:
                anim["extras"] = {"nmdm_offset": blk["motions"][mi_],
                                  "frames": mo["frames"], "fps": FPS}
                if dropped:
                    anim["extras"]["dropped_tracks"] = [f"n{i:03d}.{c}" for i, c in dropped]
                doc.g["animations"].append(anim)
    return root


def _animation(doc, mo, node_of, rest, name, dropped):
    chans, samplers = [], []
    last_frame = max(mo["frames"] - 1, 0)

    def emit(node, path, times, values, kind):
        samplers.append({"input": doc.accessor(times, F32, "SCALAR", minmax=True),
                         "output": doc.accessor(values, F32, kind),
                         "interpolation": "LINEAR"})
        chans.append({"sampler": len(samplers) - 1,
                      "target": {"node": node, "path": path}})

    for i, nd in enumerate(mo["nodes"]):
        if i >= len(node_of):
            break
        for path, ch in (("translation", "pos"), ("scale", "scl"), ("rotation", "rot")):
            keys = nd.get(ch)
            if not keys:
                continue
            # A real track has strictly increasing frames inside [0, nbFrame) -- all
            # 5,854 tracks of a sample did, and every one ends at nbFrame - 1.  A motion
            # that does not belong to this model (parse_motion reads whatever bytes
            # follow) gives frames in the billions, and exporting those would be a
            # nine-million-key animation.  Drop the track and say so.
            fr = [k[0] for k in keys]
            if (fr[0] < 0 or fr[-1] > max(mo["frames"], 1)
                    or any(b <= a for a, b in zip(fr, fr[1:]))):
                dropped.append((i, ch))
                continue
            ks = {int(k[0]): k[1:4] for k in keys}
            frames = sorted(ks)
            if path == "rotation":
                f2, vals = _rot_samples(frames, ks)
                vals = [v for q in vals for v in q]
                kind = "VEC4"
            else:
                f2 = frames
                vals = [sane(v) for f in frames for v in ks[f]]
                kind = "VEC3"
            f2 = list(f2)
            n_comp = 4 if path == "rotation" else 3
            # a constant track is one key; otherwise hold the end to the last frame
            rows = [tuple(vals[j * n_comp:(j + 1) * n_comp]) for j in range(len(f2))]
            if len(set(rows)) == 1:
                f2, vals = [f2[0]], list(rows[0])
            elif f2[-1] < last_frame:
                f2.append(last_frame)
                vals = vals + list(rows[-1])
            emit(node_of[i], path, [f / FPS for f in f2], vals, kind)
    if not chans:
        return None
    return {"name": name, "channels": chans, "samplers": samplers}


def _rot_samples(frames, ks):
    """Euler keys -> quaternion samples that follow the Euler lerp the game plays."""
    out_f, out_q = [], []

    def push(f, e):
        q = euler_quat(*e)
        if out_q and sum(a * b for a, b in zip(q, out_q[-1])) < 0:
            q = tuple(-v for v in q)          # stay in one hemisphere: no 360 flips
        out_f.append(f)
        out_q.append(q)

    for ki, f in enumerate(frames):
        e = [sane(v, 1e3) for v in ks[f]]
        if ki:
            f0 = frames[ki - 1]
            e0 = [sane(v, 1e3) for v in ks[f0]]
            span = f - f0
            steps = min(span, max(1, math.ceil(max(abs(a - b)
                                                   for a, b in zip(e, e0)) / ROT_STEP)))
            for s in range(1, steps):
                fs = f0 + round(span * s / steps)
                if f0 < fs < f and (not out_f or fs > out_f[-1]):
                    t = (fs - f0) / span
                    push(fs, [a + (b - a) * t for a, b in zip(e0, e)])
        push(f, e)
    return out_f, out_q


# --------------------------------------------------------------------------- #
# public entry points

def export(path, model=None, motions="all", local=True, **kw):
    """-> (glb bytes, info dict).  `model`: see pick_model.  `motions`: 'all', 'none'
    or a list of motion indices.  kw: hit_boxes, double_sided, unlit, material_colors,
    vertex_colors, png (callable (buf, gvrt_offset) -> PNG bytes), name.  `local`: also
    accept paths outside decomp/ (off for the HTTP API)."""
    rel, buf = load(path, local)
    offs = pick_model(buf, model)
    doc = Doc()
    opts = _Opts(**kw)
    skipped = []
    base = os.path.splitext(os.path.basename(rel))[0]
    for off in offs:
        try:
            add_model(doc, buf, rel, off, motions, opts,
                      prefix="" if len(offs) == 1 else f"{base}_{off:X}:")
        except ExportError as e:
            if len(offs) == 1:
                raise
            skipped.append((off, str(e)))
    if not doc.g["scenes"][0]["nodes"]:
        raise ExportError("nothing to export")
    data = doc.glb()
    info = {"path": rel, "models": len(offs) - len(skipped), "skipped": skipped,
            "nodes": len(doc.g["nodes"]), "meshes": len(doc.g["meshes"]),
            "materials": len(doc.g["materials"]), "images": len(doc.g["images"]),
            "skins": len(doc.g["skins"]), "animations": len(doc.g["animations"]),
            "bytes": len(data)}
    return data, info


def actor_target(actor_id, mesh=0):
    """(container, njcm offset) of an actor's Nth mesh, from the built actors.json."""
    p = os.path.join(paths.DATA, "actors.json")
    if not os.path.exists(p):
        raise ExportError("no actors.json: run viewer/build.py")
    rows = json.load(open(p, encoding="utf-8"))["rows"]
    a = next((r for r in rows if r["id"] == actor_id), None)
    if a is None:
        raise ExportError(f"no actor {actor_id!r}")
    if not 0 <= mesh < len(a["meshes"]):
        raise ExportError(f"actor {actor_id} has {len(a['meshes'])} meshes")
    m = a["meshes"][mesh]
    return m["at"][0], m["at"][1], a


def _safe(s):
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in s)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Export Ninja models as glTF 2.0 (.glb)")
    ap.add_argument("container", nargs="?", help="path under decomp/ (or absolute)")
    ap.add_argument("model", nargs="?", help="NJCM offset, #N, or all (default: biggest)")
    ap.add_argument("-o", "--out", help="output .glb (single export)")
    ap.add_argument("--outdir", help="output directory (batch exports)")
    ap.add_argument("--list", action="store_true", help="list the models and exit")
    ap.add_argument("--motions", default="all", help="all | none | comma list of indices")
    ap.add_argument("--all-motions", action="store_true",
                    help="every motion of the model's block (the default)")
    ap.add_argument("--actor", help="export an actor (id from the built actors.json)")
    ap.add_argument("--mesh", type=int, default=0, help="with --actor: which mesh")
    ap.add_argument("--actors", help="batch: all actors of a class (character, ...) or 'all'")
    ap.add_argument("--hit-boxes", action="store_true", help="keep the collision volumes")
    ap.add_argument("--double-sided", action="store_true")
    ap.add_argument("--unlit", action="store_true", help="KHR_materials_unlit")
    ap.add_argument("--no-material-colors", action="store_true")
    ap.add_argument("--no-vertex-colors", action="store_true")
    a = ap.parse_args(argv)
    kw = {"hit_boxes": a.hit_boxes, "double_sided": a.double_sided, "unlit": a.unlit,
          "material_colors": not a.no_material_colors,
          "vertex_colors": not a.no_vertex_colors}
    motions = "all" if a.all_motions else a.motions
    if motions not in ("all", "none"):
        motions = [int(x) for x in motions.split(",") if x != ""]

    if a.list:
        _rel, buf = load(a.container)
        for m in models(buf):
            print(f"#{m['index']:<3} njcm 0x{m['njcm']:<7X} {m['tris']:>6} tris "
                  f"{m['bones']:>4} bones {m['motions']:>3} motions "
                  f"{m['who'] or ''} {m['name']}")
        return 0

    if a.actors:
        if not a.outdir:
            sys.exit("--actors needs --outdir")
        rows = json.load(open(os.path.join(paths.DATA, "actors.json"), encoding="utf-8"))["rows"]
        os.makedirs(a.outdir, exist_ok=True)
        done = fail = 0
        for r in rows:
            if a.actors != "all" and r["class"] != a.actors:
                continue
            if not r["meshes"] or r["meshes"][0].get("role") in ("empty", "hit box"):
                continue
            try:
                path, off, _ = actor_target(r["id"], 0)
                data, info = export(path, off, motions,
                                    name=_safe(r["label"] or r["id"]), **kw)
            except Exception as e:             # one bad actor must not stop a batch
                print(f"{r['id']}: {e}", file=sys.stderr)
                fail += 1
                continue
            out = os.path.join(a.outdir, _safe(f"{r['id']}_{r['label'] or ''}") + ".glb")
            open(out, "wb").write(data)
            print(f"{out}  {info['animations']} anims  {info['bytes']} bytes")
            done += 1
        print(f"{done} exported, {fail} failed")
        return 1 if fail and not done else 0

    if a.actor:
        path, off, row = actor_target(a.actor, a.mesh)
        kw["name"] = _safe(row["label"] or row["id"])
    elif a.container:
        path, off = a.container, a.model
    else:
        ap.error("give a CONTAINER, --actor or --actors")
    data, info = export(path, off, motions, **kw)
    if not a.out:
        sys.exit("give -o OUT.glb (exports are game data: nothing is written "
                 "by default)")
    with open(a.out, "wb") as fh:
        fh.write(data)
    print(f"{a.out}: " + ", ".join(f"{k}={v}" for k, v in info.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
