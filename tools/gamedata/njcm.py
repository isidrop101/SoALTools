#!/usr/bin/env python3
"""Decode `NJCM` chunk models into triangles.

    tools/gamedata/njcm.py info FILE        # object tree, chunks, triangle counts

The viewer renders models through `parse_skinned` + /api/mesh; `gltf.py` exports a
rigged model for Blender.

Sega Ninja chunk model, as this game serialises it.  Pointers inside the block are
offsets from the **start of the NJCM chunk data** (i.e. its 8-byte header excluded).

    NJS_OBJECT   52 bytes  u32 flags, u32 model, f32 pos[3], s32 rot[3], f32 scl[3],
                           u32 child, u32 sibling
    NJS_MODEL    24 bytes  u32 vlist, u32 plist, f32 center[3], f32 radius

**The vertex-chunk header has its u16 fields pairwise transposed** relative to the
published Ninja layout: this game writes `{u16 size, u16 head, u16 nbVertex,
u16 indexOffset}` where the spec says `{head, size, indexOffset, nbVertex}`.  The
polygon chunks are not transposed -- they read in the documented order.  Both were
established the same way, by walking real data until it terminated exactly on its
own 0xFF marker with every index inside the vertex count.
Whether the transposition is a leftover of the Dreamcast-to-GameCube conversion (the
`.std` files still carry Dreamcast pointers) is a guess; the layout is not.

Chunk kinds, by head & 0xFF:
    0        null            1-7    bits (blend, mipmap, exponent, cache/draw)
    8-15     tiny            16-31  material      32-50  vertex
    56-63    volume          64-75  strip         255    end
"""
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz    # noqa: E402
import ninja   # noqa: E402

OBJECT_SIZE = 52

# Vertex chunks: the stride is derived, not tabulated -- (size * 4 - 4) / nbVertex
# is exact for every chunk on the disc, and it saves maintaining a table of the
# dozen NJD_CV_* variants and their padding.  A stride of 24 or more carries a
# normal after the position; `_vertices` does not read the rest (weights, colours),
# `parse_skinned` does.
VERTEX_TYPES = range(32, 51)
# ...but which type it is still matters: only these carry `{u16 weight, u16 index}`
# after the normal.  Type 42 has the same 28-byte stride and ends in a u32 *diffuse
# colour*; reading that as a weight sends every vertex of the chunk to a nonsense
# pool slot, and the model renders as nothing at all -- collapsed on the origin,
# silently, because the walk itself stays in step.  Four types exist on the disc:
#   35 / 16  position + diffuse            41 / 24  position + normal
#   42 / 28  position + normal + diffuse   44 / 28  position + normal + weight
WEIGHTED_VERTEX_TYPES = {32, 33, 44, 47, 50}
DIFFUSE_VERTEX_TYPES = {35, 42}      # NJD_CV_D8 / NJD_CV_VN_D8: a trailing D8888 colour
# The texture id of a tiny chunk is the low 13 bits, not 14: in
# njCnkSetTexId (0x8029D0F4) only 0x1FFF reaches the texture lookup.  Masking with
# 0x3FFF can give id + 0x2000, which resolves to nothing and renders that surface
# untextured.
TEX_ID_MASK = 0x1FFF

# strip chunk type -> u16 slots per index entry (index, then UV / normal / colour)
STRIP_SLOTS = {64: 1, 65: 3, 66: 3, 67: 4, 68: 6, 69: 6, 70: 2, 71: 4, 72: 4,
               73: 5, 74: 7, 75: 7}
UV_DIVISOR = {65: 256.0, 66: 1024.0, 68: 256.0, 69: 1024.0, 71: 256.0, 72: 1024.0,
              74: 256.0, 75: 1024.0}


class Model:
    """One NJS_MODEL: a vertex pool, and triangles grouped by texture.

    UVs live on the *strip entries*, not on the vertices, so one pooled vertex can
    carry different UVs in different strips.  Corners are therefore keyed by
    (vertex index, u, v) and de-duplicated into `pos`/`nrm`/`uv` -- skipping that
    step does not fail loudly, it just smears the seams.
    """

    def __init__(self):
        self.vpos = []         # the chunk vertex pool
        self.vnrm = []
        self.pos = []          # de-indexed render vertices
        self.nrm = []
        self.uv = []
        self.groups = []       # [{texture, tris: [(a, b, c)]}]
        self._corner = {}

    @property
    def tris(self):
        return [t for g in self.groups for t in g["tris"]]

    def corner(self, idx, uv):
        key = (idx, uv)
        c = self._corner.get(key)
        if c is None:
            c = len(self.pos)
            self._corner[key] = c
            self.pos.append(self.vpos[idx] if idx < len(self.vpos) else (0.0, 0.0, 0.0))
            self.nrm.append(self.vnrm[idx] if idx < len(self.vnrm) else (0.0, 1.0, 0.0))
            self.uv.append(uv)
        return c


def _u16(buf, o):
    return struct.unpack_from(">H", buf, o)[0]


def _vertices(buf, base, off, model):
    """Walk a vlist.  Returns the highest index written, for sanity checks."""
    p = base + off
    while True:
        size, head = struct.unpack_from(">HH", buf, p)      # transposed, see above
        t = head & 0xFF
        if t == 255 or t == 0:
            return
        if t not in VERTEX_TYPES:
            raise ValueError(f"vertex chunk type {t} not handled")
        nb, idx0 = struct.unpack_from(">HH", buf, p + 4)
        if not nb:
            p += 4 + size * 4
            continue
        stride = (size * 4 - 4) // nb
        has_n = stride >= 24
        need = idx0 + nb
        while len(model.vpos) < need:
            model.vpos.append((0.0, 0.0, 0.0))
            model.vnrm.append((0.0, 1.0, 0.0))
        for i in range(nb):
            v = p + 8 + i * stride
            model.vpos[idx0 + i] = struct.unpack_from(">3f", buf, v)
            if has_n:
                model.vnrm[idx0 + i] = struct.unpack_from(">3f", buf, v + 12)
        p += 4 + size * 4


def _strips(buf, base, off, model):
    """Walk a plist into per-texture triangle groups.

    A **tiny chunk is 4 bytes** -- `{u16 head, u16 tex}`, texture id in the low 13
    bits -- and it is what assigns a texture to everything drawn after it.  Reading
    it as 2 bytes (as the "chunks below 16 are two bytes" shorthand suggests) shifts
    the whole stream by one u16 and turns the next strip header into garbage.
    """
    p = base + off
    tex = None
    group = None
    while True:
        head = _u16(buf, p)
        t = head & 0xFF
        if t == 255:
            return
        if 8 <= t <= 15:                              # tiny: head + texture id
            tex = _u16(buf, p + 2) & TEX_ID_MASK
            group = None
            p += 4
            continue
        if t < 8:                                     # null / bits: 2 bytes
            p += 2
            continue
        size = _u16(buf, p + 2)
        if 64 <= t <= 75:
            slots = STRIP_SLOTS[t]
            div = UV_DIVISOR.get(t)
            n_strip = _u16(buf, p + 4) & 0x3FFF
            q = p + 6
            if group is None:
                group = {"texture": tex, "tris": []}
                model.groups.append(group)
            for _ in range(n_strip):
                n = struct.unpack_from(">h", buf, q)[0]
                q += 2
                rev = n < 0
                strip = []
                for k in range(abs(n)):
                    idx = _u16(buf, q)
                    uv = (0.0, 0.0)
                    if div is not None:
                        uv = (struct.unpack_from(">h", buf, q + 2)[0] / div,
                              struct.unpack_from(">h", buf, q + 4)[0] / div)
                    strip.append((idx, model.corner(idx, uv)))
                    q += slots * 2
                for k in range(len(strip) - 2):
                    (ia, a), (ib, b), (ic, c) = strip[k], strip[k + 1], strip[k + 2]
                    if (k % 2 == 1) != rev:
                        b, c = c, b
                        ib, ic = ic, ib
                    if ia != ib and ib != ic and ia != ic:
                        group["tris"].append((a, b, c))
        p += 4 + size * 2


def objects(buf, base, off=0, seen=None, depth=0, parent=None):
    """Flatten the object tree: [{offset, depth, model, pos, rot, scl}]."""
    seen = set() if seen is None else seen
    out = []
    while True:
        if off in seen:
            break
        seen.add(off)
        o = base + off
        flags, mdl = struct.unpack_from(">II", buf, o)
        pos = struct.unpack_from(">3f", buf, o + 8)
        rot = struct.unpack_from(">3i", buf, o + 20)
        scl = struct.unpack_from(">3f", buf, o + 32)
        child, sib = struct.unpack_from(">II", buf, o + 44)
        out.append({"offset": off, "depth": depth, "flags": flags, "model": mdl,
                    "pos": pos, "rot": rot, "scl": scl, "parent": parent})
        if child:
            out += objects(buf, base, child, seen, depth + 1, off)
        if not sib:
            break
        off = sib
    return out


# --------------------------------------------------------------------------- #
# Skinned parse: one shared vertex pool for the whole tree
#
# A chunk model is not a bag of independent meshes.  Every object writes its
# vertices into one pool at its own `indexOffset`, transformed by that object's
# world matrix, and the polygon chunks index that pool -- so a mesh is routinely
# drawn from vertices several other objects wrote.  Parsing objects in isolation
# (as `parse()` does) is right only for rigid models; on a character it drops every
# part whose vertices came from elsewhere, which reads as "the model collapsed".
#
# Weighted vertices (chunk stride 28) carry a trailing u32 of `{u16 weight,
# u16 index}`: weight is n/255 and the index is relative to the chunk's
# `indexOffset`.  A pool slot is written by up to three bones whose weights sum to
# 1, and the chunk flags carry the weight status -- bits 0-1: 0 start (overwrite),
# 1 middle, 2 end (both accumulate).
#
# Contributions are kept unresolved -- (bone, local position, weight) -- rather
# than baked, because that is exactly what an animation needs: re-pose the bones,
# re-evaluate the sum.
#
# The pool is a scratch buffer, not a vertex array: later objects reuse the same
# slots for unrelated body parts (slot 79 of ma000 is written by four different
# bones).  So the walk is immediate-mode -- write this object's vertices, draw this
# object's polygons, move on -- and each drawn corner keeps a snapshot of the slot
# it read.  Collecting every write first and then drawing (the obvious two-pass
# reading) silently renders each part with the last writer's geometry.

WEIGHT_STATUS_START = 0


class Skinned:
    """One NJCM: a bone tree, a skinned vertex pool, and textured triangles."""

    def __init__(self):
        self.bones = []        # [{offset, parent, pos, rot, scl, depth}]
        self.pool = []         # slot -> [generation lists of (bone, pos, nrm, weight)]
        self.groups = []       # [{texture, tris}] with corner indices
        self.corners = []      # [{skin: [(bone, pos, nrm, weight)], uv}]
        self._corner = {}
        # Draw state the glTF exporter needs and the viewer does not (nothing above
        # reads these).  Vertex diffuse colours, keyed (slot, generation) like
        # `pool`; and each group's `runs`, see _skin_strips.
        self.vcolor = {}

    def slot(self, i):
        """The generations of one pool slot.  A slot keeps its history because a
        corner drawn from generation 2 must not follow a later overwrite -- and
        conversely, weights added after the draw (a bone chain ends after the mesh
        that uses it was emitted) still belong to the generation it read."""
        while len(self.pool) <= i:
            self.pool.append([])
        return self.pool[i]

    def corner(self, pool_idx, uv):
        gens = self.slot(pool_idx)
        # A few draws reference slots nothing has written yet (the cached-DList
        # chunks, poly types 4/5, defer the write).  Binding those to generation 0 --
        # the first write that does land -- recovers the part; without it a fifth of
        # a character's corners come out empty and the piece disappears.
        gen = len(gens) - 1
        if gen < 0:
            gen = -1               # pending: resolved to the slot's final write
        key = (pool_idx, gen, uv)
        c = self._corner.get(key)
        if c is None:
            c = len(self.corners)
            self._corner[key] = c
            self.corners.append({"slot": pool_idx, "gen": gen, "uv": uv})
        return c

    def tag_volumes(self):
        """Mark the hit/bounding boxes so a viewer can hide them.

        A character's first "mesh" is often 8 corners at (+-x, y0/y1, +-z) with no
        texture and zero UVs -- an axis-aligned box, i.e. a collision volume, not
        art.  Rendered, it is a grey slab across the model's chest.
        """
        resolved = self.resolve()
        for g in self.groups:
            idx = {i for t in g["tris"] for i in t}
            g["volume"] = False
            if g["texture"] is not None or len(idx) != 8:
                continue
            pts = [resolved[i] for i in idx]
            if any(c["uv"] != (0.0, 0.0) for c in pts):
                continue
            pos = [p["skin"][0][1] for p in pts if p["skin"]]
            if len(pos) != 8:
                continue
            g["volume"] = all(len({round(p[a], 3) for p in pos}) == 2 for a in range(3))

    def resolve(self):
        """corner -> {skin, uv}, after the whole tree has been walked."""
        out = []
        for c in self.corners:
            gens = self.pool[c["slot"]] if c["slot"] < len(self.pool) else []
            if c["gen"] == -1:
                skin = gens[-1] if gens else []
            else:
                skin = gens[c["gen"]] if 0 <= c["gen"] < len(gens) else []
            gen = c["gen"] if c["gen"] != -1 else len(gens) - 1
            out.append({"skin": skin, "uv": c["uv"],
                        "col": self.vcolor.get((c["slot"], gen))})
        return out


def _skin_vertices(buf, base, off, sk, bone):
    p = base + off
    while True:
        size, head = struct.unpack_from(">HH", buf, p)
        t, flags = head & 0xFF, head >> 8
        if t == 255 or t == 0:
            return
        if t not in VERTEX_TYPES:
            raise ValueError(f"vertex chunk type {t} not handled")
        nb, idx0 = struct.unpack_from(">HH", buf, p + 4)
        if nb:
            stride = (size * 4 - 4) // nb
            weighted = t in WEIGHTED_VERTEX_TYPES
            for i in range(nb):
                v = p + 8 + i * stride
                pos = struct.unpack_from(">3f", buf, v)
                nrm = (struct.unpack_from(">3f", buf, v + 12) if stride >= 24
                       else (0.0, 1.0, 0.0))
                if weighted:
                    extra = struct.unpack_from(">I", buf, v + 24)[0]
                    w = (extra >> 16) / 255.0
                    slot = idx0 + (extra & 0xFFFF)
                else:
                    w, slot = 1.0, idx0 + i
                gens = sk.slot(slot)
                if not gens or not weighted or (flags & 3) == WEIGHT_STATUS_START:
                    gens.append([])                   # a new generation of this slot
                gens[-1].append((bone, pos, nrm, w))
                if t in DIFFUSE_VERTEX_TYPES:
                    # u32 D8888 at the end of the vertex: bytes R,G,B,A in file
                    # order (it is copied verbatim into the GX_RGBA8 pool slot).
                    sk.vcolor[(slot, len(gens) - 1)] = tuple(buf[v + stride - 4:v + stride])
        p += 4 + size * 4


def _wrap(flip, clamp):
    """GX wrap of one axis: 0 clamp, 1 repeat, 2 mirror (clamp wins, as in the game)."""
    return 0 if clamp else 2 if flip else 1


def _skin_strips(buf, base, off, sk, state):
    """`state` carries the current texture id across objects: Ninja's texture state
    is global for the whole traversal, so a polygon list with no tiny chunk of its
    own keeps whatever the previous object set."""
    p = base + off
    group = None
    while True:
        head = _u16(buf, p)
        t = head & 0xFF
        if t == 255:
            return
        if 8 <= t <= 15:
            word = _u16(buf, p + 2)
            state["tex"] = word & TEX_ID_MASK
            # wrap + filter, from njCnkSetTexId (0x8029D0F4): the HEAD's high byte
            # carries clamp (0x20/0x10 = U/V, wins) and flip=mirror (0x80/0x40);
            # the id word's bits 15-14 are the filter mode (0 = point sampled).
            state["wrap"] = (_wrap(head & 0x8000, head & 0x2000),
                             _wrap(head & 0x4000, head & 0x1000))
            state["filt"] = word >> 14
            group = None
            p += 4
            continue
        if t == 1:                     # blend factors: src = bits 13-11, dst = 10-8
            state["blend"] = head >> 8
            p += 2
            continue
        if 16 <= t < 32:              # material: [ARGB][NRGB][ERGB] by the type's bits
            size = _u16(buf, p + 2)
            if (t - 16) & 1:           # diffuse; file bytes are B,G,R,A (see
                b, g, r, a = buf[p + 4:p + 8]  # njCnkSetMaterial's dif[] shuffle)
                state["dif"] = (r, g, b, a)
            state["blend"] = head >> 8
            p += 4 + size * 2
            continue
        if t == 4:                     # CachePolygonList: keep, do not draw
            state.setdefault("cache", {})[head >> 8] = p + 2
            return
        if t == 5:                     # DrawPolygonList: draw a kept one, here
            keep = state.get("cache", {}).get(head >> 8)
            if keep is not None:
                _skin_strips(buf, 0, keep, sk, state)
            p += 2
            continue
        if t < 8:
            p += 2
            continue
        size = _u16(buf, p + 2)
        if 64 <= t <= 75:
            slots = STRIP_SLOTS[t]
            div = UV_DIVISOR.get(t)
            n_strip = _u16(buf, p + 4) & 0x3FFF
            q = p + 6
            if group is None:
                group = {"texture": state["tex"], "tris": []}
                sk.groups.append(group)
            # Draw state at this strip chunk, for the exporter.  `runs` is parallel
            # to `tris` (a new entry only where the state changes), so the groups
            # themselves -- which ident.py hashes -- do not depend on the draw state.
            flags = head >> 8
            attrs = {"wrap": state.get("wrap", (1, 1)), "filt": state.get("filt", 1),
                     "ua": bool(flags & 0x08), "dbl": bool(flags & 0x10),
                     "blend": state.get("blend"), "dif": state.get("dif")}
            runs = group.setdefault("runs", [])
            if not runs or runs[-1][1] != attrs:
                runs.append((len(group["tris"]), attrs))
            for _ in range(n_strip):
                n = struct.unpack_from(">h", buf, q)[0]
                q += 2
                rev = n < 0
                strip = []
                for k in range(abs(n)):
                    idx = _u16(buf, q)
                    uv = (0.0, 0.0)
                    if div is not None:
                        uv = (struct.unpack_from(">h", buf, q + 2)[0] / div,
                              struct.unpack_from(">h", buf, q + 4)[0] / div)
                    strip.append((idx, sk.corner(idx, uv)))
                    q += slots * 2
                for k in range(len(strip) - 2):
                    (ia, a), (ib, b), (ic, c) = strip[k], strip[k + 1], strip[k + 2]
                    if (k % 2 == 1) != rev:
                        b, c = c, b
                        ib, ic = ic, ib
                    if ia != ib and ib != ic and ia != ic:
                        group["tris"].append((a, b, c))
        p += 4 + size * 2


def parse_skinned(buf, njcm_offset):
    """Walk the tree once, in Ninja's own draw order: write, then draw."""
    base = njcm_offset + 8
    sk = Skinned()
    state = {"tex": None}
    obs = objects(buf, base)
    index = {o["offset"]: i for i, o in enumerate(obs)}
    for i, o in enumerate(obs):
        sk.bones.append({"offset": o["offset"], "depth": o["depth"],
                         "parent": index.get(o["parent"]) if o["parent"] is not None
                                   else None,
                         "pos": list(o["pos"]), "rot": list(o["rot"]),
                         "scl": list(o["scl"]), "model": bool(o["model"])})
    for i, o in enumerate(obs):
        if not o["model"]:
            continue
        vlist, plist = struct.unpack_from(">II", buf, base + o["model"])
        if vlist:
            _skin_vertices(buf, base, vlist, sk, i)
        if plist:
            _skin_strips(buf, base, plist, sk, state)
    sk.tag_volumes()
    return sk


def parse(buf, njcm_offset):
    """[(object, Model)] for every object in the NJCM at `njcm_offset` that has one."""
    base = njcm_offset + 8
    out = []
    for ob in objects(buf, base):
        if not ob["model"]:
            continue
        vlist, plist = struct.unpack_from(">II", buf, base + ob["model"])
        m = Model()
        if vlist:
            _vertices(buf, base, vlist, m)
        if plist:
            _strips(buf, base, plist, m)
        out.append((ob, m))
    return out


def models(buf):
    """Every NJCM in a container, parsed."""
    out = []
    for c in ninja.scan(buf):
        if c["magic"] != "NJCM":
            continue
        try:
            out += parse(buf, c["offset"])
        except (ValueError, struct.error) as e:
            print(f"  NJCM at 0x{c['offset']:X}: {e}", file=sys.stderr)
    return out


# --------------------------------------------------------------------------- #
# NMDM -- Ninja motion
#
#     u32 mdata      per-node key arrays, offset from the chunk data
#     u32 nbFrame
#     u16 type       channel mask: 1 position, 2 rotation, 4 scale
#     u16 inp_fn     interpolation
#
# `mdata` is one entry per node **in tree order**, sized by how many channels the
# mask sets: the pointers first, then the counts (`{void* p[n]; u32 nb[n]}`).  A
# position/scale key is `{s32 frame; float x, y, z}`, a rotation key
# `{s32 frame; s32 x, y, z}` in BAMS.  Keys are sparse -- a node that never moves
# has none -- so a player interpolates between the surrounding keys and falls back
# to the object's rest pose.

# Which model a motion belongs to is positional, by block.  The `.mld` carries a
# prebuilt index that `mldImageRelocate` only rebases: 0x68-byte blocks holding four `{count, entries[]}` arrays, and the
# motion array is told apart by its fixup (`njRelocatePof0` plus `entry += 8`, i.e.
# past the NJ chunk header).  `btlResGetModel` always takes `models[0]` -- there is
# no index term in the instruction -- while `btlResGetMotion` takes `motions[N]`, and the
# callers pass the same block index to both.
#
# Pairing by node count is wrong: whenever a block holds several models it reads the
# key arrays at the wrong stride and produces non-finite keys (36 motions in 16
# containers).  parse_motion() rejects a non-finite key rather than emitting it, but
# a caller that wants the real pairing should use the block index, not the model.
MOTION_CHANNELS = [(1, "pos"), (2, "rot"), (4, "scl")]


def parse_motion(buf, offset, nb_nodes):
    """{frames, type, nodes: [{pos|rot|scl: [(frame, x, y, z)]}]} for one NMDM."""
    base = offset + 8
    mdata, frames = struct.unpack_from(">II", buf, base)
    mtype, inp = struct.unpack_from(">HH", buf, base + 8)
    chans = [name for bit, name in MOTION_CHANNELS if mtype & bit]
    if not chans:
        return None
    stride = len(chans) * 8
    nodes = []
    for i in range(nb_nodes):
        o = base + mdata + i * stride
        if o + stride > len(buf):
            break
        ptrs = struct.unpack_from(">%dI" % len(chans), buf, o)
        counts = struct.unpack_from(">%dI" % len(chans), buf, o + 4 * len(chans))
        node = {}
        for c, (name, p, n) in enumerate(zip(chans, ptrs, counts)):
            if not p or not n or n > 0x1000:
                continue
            keys = []
            for k in range(n):
                q = base + p + k * 16
                if q + 16 > len(buf):
                    break
                frame = struct.unpack_from(">i", buf, q)[0]
                if name == "rot":
                    v = [a / 65536.0 * 2 * math.pi
                         for a in struct.unpack_from(">3i", buf, q + 4)]
                else:
                    v = list(struct.unpack_from(">3f", buf, q + 4))
                    # A misread key array reads whatever bytes follow as floats and
                    # produces NaN and 1e+22 coordinates.  No motion legitimately
                    # holds a non-finite key, so treat one as proof the walk is
                    # wrong and drop the channel rather than emit it.
                    if not all(math.isfinite(x) for x in v):
                        keys = []
                        break
                keys.append([frame] + v)
            if keys:
                node[name] = keys
        nodes.append(node)
    return {"frames": frames, "type": mtype, "inp": inp, "nodes": nodes}


# --------------------------------------------------------------------------- #
# world transform: Ninja rotations are BAMS (0x10000 = 360 degrees), ZYX order

def matrix(ob):
    px, py, pz = ob["pos"]
    sx, sy, sz = ob["scl"]
    rx, ry, rz = [r / 65536.0 * 2 * math.pi for r in ob["rot"]]
    cx, sxr = math.cos(rx), math.sin(rx)
    cy, syr = math.cos(ry), math.sin(ry)
    cz, szr = math.cos(rz), math.sin(rz)
    m = [[cy * cz, cz * sxr * syr - cx * szr, cx * cz * syr + sxr * szr, px],
         [cy * szr, cx * cz + sxr * syr * szr, -cz * sxr + cx * syr * szr, py],
         [-syr, cy * sxr, cx * cy, pz]]
    for r in range(3):
        for c, s in enumerate((sx, sy, sz)):
            m[r][c] *= s
    return m


def cmd_info(paths):
    for path in paths:
        full = path if os.path.exists(path) else os.path.join(ninja.DECOMP, path)
        buf = aklz.load(full)
        ms = models(buf)
        nv = sum(len(m.pos) for _, m in ms)
        nt = sum(len(m.tris) for _, m in ms)
        print(f"{path}: {len(ms)} meshes, {nv} vertices, {nt} triangles")
        for ob, m in ms[:12]:
            tex = ", ".join(f"{g['texture']}:{len(g['tris'])}" for g in m.groups[:6])
            print(f"   obj 0x{ob['offset']:04X} depth {ob['depth']}  "
                  f"{len(m.pos):5} verts {len(m.tris):5} tris  tex→tris {tex}")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] != "info":
        sys.exit(__doc__)
    cmd_info(argv[1:])
    return 0


if __name__ == "__main__":
    sys.exit(main())
