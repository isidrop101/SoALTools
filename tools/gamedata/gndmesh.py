#!/usr/bin/env python3
"""gndmesh -- the field walk mesh / collision chunks (GRND / GOBJ) of an .mld.

    tools/gamedata/gndmesh.py info   AREA|FILE [--chunks]   # summary (a101b, a101b.mld, ...)
    tools/gamedata/gndmesh.py json   AREA|FILE [-o OUT]     # the full decode as JSON
    tools/gamedata/gndmesh.py survey [--root DIR] [-v]      # every GRND/GOBJ on the disc, 0 failures expected

    from gndmesh import decode, decode_chunk, decode_area, world_triangles, load_mld

AREA is a name like ``a101b`` (looked up under ``<extract>/decomp`` and ``<extract>/files``; the
decompressed mirror is ~50x faster than re-running the pure-python AKLZ) or a path.

What the data is (read from the C source in SoALDecomp; the function or file is in brackets)
-------------------------------------------------------------------------------------------
A map is a flat array of 0x68-byte MldRec (include/game/field/map/fld_map.h).  ``rec.collision`` (+0x18) is a
count-prefixed list of file offsets, each pointing at a **G chunk** header:

    +0x00 char[4]  'GRND' | 'GOBJ'  (relocated at runtime to 'gRND'/'gOBJ': nj_chunk_reloc.c)
    +0x04 u32      payload size (== bytes up to the next chunk; the runtime overwrites this
                   word with a model index, gndBuildSet, ground.c)
    +0x08 s32      self-relative ptr to a "ground node tree" (njChunkRelocate);
                   0 on every chunk on the disc (survey), no reader is known
    +0x0C u32      0 on every chunk on the disc
    +0x10 ...      payload (what the runtime calls ``obj``: gndBuildSet stores chunk+4 words)

    The declared size == the structures' end (vlist terminator word included) + 16 on all 1,421
    chunks.  Those 16 bytes are zeros, up to the 16-aligned start of whatever the exporter put next
    (often the next chunk's header, so declared sizes can overlap the neighbour): the size word is
    advisory (the runtime overwrites it, gndBuildSet) and nothing reads it as a length.

Every pointer inside the payload is self-relative: target = address_of_the_slot + s32 value
(njObjectRelocate and njGroundRelocate, nj_chunk_reloc.c).  All values are
big-endian.  A null slot is 0.

GOBJ payload = a tree of ``GpNode`` (include/game/collision/gp_pick.h GpNode; gpPickTree, gp_pick.c)
    node 0x34: +00 model slot | +04 u16 unk04 | +06 s16 id | +08 f32 pos[3] | +14 s32 ang[3]
               | +20 f32 scl[3] | +2C child slot | +30 sibling slot
    The walk is node, model, child (nested inside the node's transform), then sibling (outside
    it): gp_pick.c (gpPickSegTree: XformPushEx ... recurse child ... XformPopEx ...
    recurse sibling).  Node transform = T(pos) . Rz.Ry.Rx(ang) . S(scl)
    (XformTranslateV; XformRotateEx(ang, 0) = Z,Y,X concat order; XformScaleV).
    Angles are BAMS (65536 = a turn).  A model slot may be null (pure transform node).
    model 0x58+: +00 f32 center[3] | +0C f32 r2 (bounding radius squared, XZ test, gpPickTree)
               | +10 points slot | +14 s32 nbStrip | +18 u8[0x40] runtime matrix cache (0 on disc)
               | +58 strips.
    strips: nbStrip x ( u16 n, u16 pad, n x {u16 idx, s16 flags} ); strip i has n-2 triangles
    (v[i],v[i+1],v[i+2]) -- gp_pick.c ``n = s->idx - 2; s++; do{...s++}while(--n>0);
    s += 2``.  The vertex of an entry is ``points_float_array + idx`` (``b = pts + i1``, an f32*), so
    ``idx`` is a float index.  The triangle's attribute is the third entry's flags:
    ``flags & 0x7FFF`` = surface id (GpHit.flags), ``flags < 0`` (bit 15) = reverse the
    winding (a = pts+i2, c = pts+i0).  decode() returns the triangle already in (a,b,c) order.
    points = a vertex list: chunks ``{u16 size_words, u16 type, u16 nverts, u16 first}`` +
    nverts*stride bytes (njcm.py _vertices), ending in a ``0xFF`` terminator word.  Types seen on the
    whole disc (stride = (size*4-4)/nverts): 34 = x,y,z (12) | 41 = + normal (24) | 42 = + normal +
    ARGB word (28) | 43 = + normal + one more word (28, 0 on disc).  Position is always the first 3
    floats; the normals/colours are not used by any picker and are dropped from the JSON.
    ``idx`` counts f32 slots from the points slot, header included (vertex j of the first chunk is idx
    2 + j*stride/4) -- proven by the survey: every idx lands on a vertex slot.

GRND payload = a ``GpGrid`` (gpPickGrid and gpPickGridHeight, gp_pick.c)
    +00 meshes slot | +04 cells slot | +08 f32 ox | +0C f32 oz | +10 s16 nx | +12 s16 nz
    | +14 s16 cw | +16 s16 ch | +18 s16 nMesh | +1A s16 nCell  (counts: njGroundRelocate)
    mesh 0x18: f32 pos[3] | points slot | strips slot | u32 unk14   (njGroundRelocate: stride 0x18,
                  slots at +0C/+10)
    cell 8: s32 count | list slot; list = count x {s16 mesh, s16 tri}   (stride 8, slot +4)
    cell index = ix + nx*iz with ix = int(x-ox)/cw, iz = int(z-oz)/ch of the point in the
    record's local space (gpPickGridHeight); the triangle is ``strips[tri], strips[tri+1],
    strips[tri+2]`` of mesh ``mesh`` -- ``tri`` indexes the {idx,flags} entries (headers counted),
    pointing at a strip's first entry of that triangle -- and its vertices are in mesh-local space:
    the probe is compared at ``q - mesh.pos`` and the hit is ``v + mesh.pos``.
    There is no node transform inside a GRND: the only transform is the record's.
    Mesh strips use the same strip format as GOBJ.  unk14 == the number of strips in the mesh
    (INFERRED: it is the count that reproduces the strip array exactly on the whole disc; no reader).

Which records are walk-mesh nodes (gndLoadSet and gndBuildSet, ground.c)
    gndLoadSet receives the whole MldImage.  gndBuildSet makes one ``GndNode`` per record whose
    collision list has >= 1 non-null entry (any record NAME: ground, wall, goscript, house ...),
    node id = rec.objId (``node->id = src->no``, GndSrc+4), placement = rec.pos,
    rec.scale and rec.rot*(65536/360) as BAMS (182.0444f).  Every chunk
    of the list becomes a model; the node displays list entry 0 (``mdlIdx`` = the model index of
    items[0]); the other entries are alternates the game selects at runtime (door open
    states).  Kind 1 = GRND (type 7), kind 2 = GOBJ (type 5).
    Links: rec.ground (+8) is a list of record tags (rec.id); gndLoadSet
    emits a link only when the record has a non-empty ``ground`` list AND a non-empty collision list,
    resolves each tag t with gndFindTag (``list[t]`` if its tag == t else a linear scan; t >= n
    fails), and stores the neighbour's objId.  gndLinkNode maps ids to node
    indices; max GND_LINK_MAX = 16 per node.  A failed tag is "False GrdLink".
    Node transform at query time (gndProbeObj -> gndObjPushMatrix, ground.c):
        M = T(pos) . Ry.Rx.Rz(ang) . S(scale)       (XformRotateXYZ:
                                                      m = m*Ry*Rx*Rz, a point is turned Z, X, Y)
    and the GOBJ tree nests inside it.  world = M . (GOBJ node chain) . vertex, or
    world = M . (vertex + mesh.pos) for GRND.  The pos/ang the game uses are the record's at load;
    doors/lifts move them at runtime (GndObj.dirty), and GOBJ nodes are animated (njObjectGetMatrices,
    nj_object_matrices.c): the disc values are the bind pose.

Surface attribute: the 15-bit ``surf`` is decimal-digit coded: hitMaskFromNumber (hit_object.c) re-encodes
it into the runtime ``attr`` word (one bit group per digit, tables hitDigitOnes ... hitDigitThousands).  ``attr_encode`` ports
it (tables read from the DOL; returns None without a DOL).  The low nibble of attr is the surf's tens
digit, the next nibble its hundreds digit (tables hold d, d<<4 ...); the ones digit and thousands become
flag bits (0x6800, 0x7800 ... / 0x8000 ...).  Known readers: ``attr & 0xF`` (fldShipGndProbe,
fld_ship_main.c), ``(attr & 0xFF00) == 0x8300`` (same).  What a given surf id means (floor
material / sound / slope / wall) is not decoded here.

JSON shape (stable; version 1)
-------------------------------
decode_area(d) -> {
  "version": 1,
  "count": N records, "records": [ {                       # only records that have a non-null chunk
      "rec": i, "tag": rec.id, "objId": ..., "name": "ground",
      "pos": [x,y,z], "rot": [x,y,z] (degrees, as stored), "scale": [x,y,z],
      "ang": [x,y,z]   (BAMS s32 the game derives, = int(rot*182.0444)),
      "nodeIndex": k | null,            # index into walk.nodes (the GndNode)
      "chunks": [ chunk | null, ... ]   # one per collision-list entry; null = null entry
  } ],
  "walk": { "nodes": [ { "rec", "id" (objId), "name", "links": [node ids], "linkRecs": [rec idx],
                          "badLinks": [tags that did not resolve] } ],
            "linkMax": 16 }
}
chunk (GRND) = { "kind": "GRND", "off", "size",
   "grid": {"ox","oz","nx","nz","cw","ch","cells": [[ [mesh, tri], ... ] x nx*nz]},   # tri = triangle number in meshes[mesh]
   "meshes": [ {"pos":[x,y,z], "nStrips", "unk14", "verts":[x,y,z,x,y,z..], "tris":[a,b,c,...] (vertex indices),
                "surf":[per tri], "normals" omitted} ] }
chunk (GOBJ) = { "kind": "GOBJ", "off", "size",
   "nodes": [ {"i","parent" (-1 root),"id","unk04","pos","ang" (BAMS),"scl","model": index|null} ],  # DFS order
   "models": [ {"center","r2","nStrips","verts","tris","surf"} ] }
verts/tris are flat lists.  Triangles are in local space (GRND: mesh-local, add mesh.pos; GOBJ: model
space under its node chain).  ``world_triangles(rec_dict, chunk_index=0)`` yields [(surf, (p0,p1,p2) world)].

What is proven / inferred / NOT decoded
---------------------------------------
PROVEN (C + survey): every offset above; the strip format and float indexing; triangle flag semantics;
the grid cell indexing and the node/record transform orders.  ``survey`` parses all 1,421 distinct
GRND/GOBJ chunks of the 1,791 .mld on the disc (836 GRND + 585 GOBJ; 1,471 list entries, 50 shared)
with 0 failures: every pointer in range, every strip index on a vertex slot, every cell ref on a
triangle's first entry, GRND mesh tables closed by an all-zero / 0xFFFFFFFF terminator entry, and the
structures tile each payload exactly (0 unclaimed bytes, 0 overlaps, trailing 16 as above).
INFERRED: GRND mesh ``unk14`` = strip count; GpNode ``unk04`` (kept raw); vertex normals not used by any
picker (omitted from the JSON; the vertex type's trailing 3 floats).
NOT DECODED: the chunk+8 ground-node tree (never present on the disc); the meaning of surface ids
(attr); the runtime animation / alternate-model selection that moves nodes; non-zero chunk+0xC.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz  # noqa: E402
import paths  # noqa: E402

GND_LINK_MAX = 16
PAD = 16  # zero bytes closing every G chunk
ANG_PER_DEG = 182.04444885253906  # f32 65536/360
_f32 = struct.Struct(">f")
_u32 = struct.Struct(">I")
_s32 = struct.Struct(">i")


class GndError(Exception):
    pass


def f32(x):
    return _f32.unpack(_f32.pack(x))[0]


# ------------------------------------------------------------------ the MLD container

def load_mld(arg):
    """Bytes of a decompressed .mld from a path or an area name."""
    if os.path.exists(arg):
        return aklz.load(arg)
    name = arg if arg.endswith(".mld") else arg + ".mld"
    root = aklz.DEFAULT_ROOT
    for sub in ("decomp", "files"):
        for dirpath, _d, names in os.walk(os.path.join(root, sub)):
            if name in names:
                return aklz.load(os.path.join(dirpath, name))
    raise FileNotFoundError(arg)


def _be(d, o, fmt):
    return struct.unpack_from(">" + fmt, d, o)


def mld_records(d):
    """The MldRec table of a decompressed .mld (map.h MldImage / MldRec)."""
    count, rec_off = _be(d, 0, "II")
    if rec_off + count * 0x68 > len(d):
        raise GndError("record table outside the file")
    recs = []
    for i in range(count):
        o = rec_off + i * 0x68
        rid, obj = _be(d, o, "iI")
        ground, visible, params, models, collision, motions = _be(d, o + 8, "6I")
        name = d[o + 0x24:o + 0x38].split(b"\0")[0].decode("latin1")
        recs.append(dict(
            rec=i, tag=rid, objId=obj, name=name, ground=ground, collision=collision,
            pos=list(_be(d, o + 0x44, "3f")), rot=list(_be(d, o + 0x50, "3f")),
            scale=list(_be(d, o + 0x5C, "3f"))))
    return recs


def id_list(d, p, what="list"):
    if p == 0:
        return []
    if p + 4 > len(d):
        raise GndError(f"{what} outside the file")
    n = _be(d, p, "i")[0]
    if n < 0 or p + 4 + 4 * n > len(d):
        raise GndError(f"{what}: bad count {n}")
    return list(_be(d, p + 4, "%dI" % n))


# ------------------------------------------------------------------ coverage tracking

class Cover:
    """Byte ranges consumed by structure walks, to prove the chunk is consumed exactly."""

    def __init__(self, lo, hi):
        self.lo, self.hi, self.iv = lo, hi, []
        self.vtypes = set()

    def add(self, a, b, what):
        if a < self.lo or b > self.hi or a > b:
            raise GndError(f"{what} [{a:#x},{b:#x}) outside the chunk [{self.lo:#x},{self.hi:#x})")
        self.iv.append((a, b))

    def gaps(self):
        pos, out = self.lo, []
        for a, b in sorted(set(self.iv)):
            if a > pos:
                out.append((pos, a))
            pos = max(pos, b)
        if pos < self.hi:
            out.append((pos, self.hi))
        return out

    def overlap(self):
        pos, n = self.lo, 0
        for a, b in sorted(set(self.iv)):
            if a < pos:
                n += pos - a
            pos = max(pos, b)
        return n


def _slot(d, a, cov, what, lo, hi):
    """Resolve the self-relative slot at address a -> target address or None (null)."""
    v = _be(d, a, "i")[0]
    if v == 0:
        return None
    t = a + v
    if not (lo <= t < hi):
        raise GndError(f"{what}: slot {a:#x} -> {t:#x} outside the chunk")
    return t


# ------------------------------------------------------------------ vertex lists and strips

def read_vlist(d, p, cov, lo, hi):
    """A vertex list at p.  Returns {f32 slot index (from p) -> (x,y,z)}, bytes consumed."""
    slots = {}
    q = p
    while True:
        if q + 4 > hi:
            raise GndError("vlist runs off the chunk")
        size, typ = _be(d, q, "HH")
        t = typ & 0xFF
        if t == 0xFF or t == 0:
            cov.add(q, q + 4, "vlist terminator")
            return slots
        nb, first = _be(d, q + 4, "HH")
        if nb == 0 or size < 1 or (size * 4 - 4) % nb:
            raise GndError(f"vlist chunk at {q:#x}: size {size} nb {nb}")
        stride = (size * 4 - 4) // nb
        if stride < 12 or stride % 4 or q + 4 + size * 4 > hi:
            raise GndError(f"vlist chunk at {q:#x}: stride {stride}")
        for j in range(nb):
            a = q + 8 + j * stride
            slots[(a - p) // 4] = _be(d, a, "3f")
        cov.add(q, q + 4 + size * 4, "vlist")
        cov.vtypes.add((t, stride))
        q += 4 + size * 4


def read_strips(d, a, nstrip, cov, hi):
    """nstrip strips at a.  Returns (list of strips [(pad, [(idx, flags)...])], end address)."""
    strips = []
    for _ in range(nstrip):
        if a + 4 > hi:
            raise GndError("strip header off the chunk")
        n, pad = _be(d, a, "HH")
        if n < 3 or a + 4 + 4 * n > hi:
            raise GndError(f"strip at {a:#x}: n={n}")
        ents = [(_be(d, a + 4 + 4 * k, "H")[0], _be(d, a + 6 + 4 * k, "h")[0]) for k in range(n)]
        strips.append((pad, ents))
        a += 4 + 4 * n
    cov.add(a - sum(4 + 4 * len(s[1]) for s in strips), a, "strips")
    return strips, a


def build_mesh(strips, slots, pos=None, extra=None):
    """Strips + the vertex slot map -> compact verts/tris/surf, plus entry-position -> triangle number."""
    verts, vmap, tris, surf, entry_tri = [], {}, [], [], {}
    e = 0
    for _pad, ents in strips:
        e += 1  # the {n, pad} header counts as one entry position
        for i in range(len(ents) - 2):
            (i0, _f0), (i1, _f1), (i2, f2) = ents[i], ents[i + 1], ents[i + 2]
            if f2 < 0:
                tri = (i2, i1, i0)
            else:
                tri = (i0, i1, i2)
            out = []
            for idx in tri:
                if idx not in slots:
                    raise GndError(f"strip index {idx} is not a vertex slot")
                if idx not in vmap:
                    vmap[idx] = len(verts) // 3
                    verts.extend(slots[idx])
                out.append(vmap[idx])
            entry_tri[e + i] = len(tris) // 3
            tris.extend(out)
            surf.append(f2 & 0x7FFF)
        e += len(ents)
    return dict(verts=verts, tris=tris, surf=surf), entry_tri


# ------------------------------------------------------------------ chunk decoders

def _decode_gobj(d, c, size, cov):
    lo, hi = c + 16, c + 16 + size
    nodes, models, model_at = [], [], {}
    seen = set()

    def model(a):
        if a in model_at:
            return model_at[a]
        if a + 0x58 > hi:
            raise GndError("model off the chunk")
        cx, cy, cz, r2 = _be(d, a, "4f")
        pts = _slot(d, a + 0x10, cov, "model points", lo, hi)
        nb = _be(d, a + 0x14, "i")[0]
        if nb <= 0 or nb > 0x10000:
            raise GndError(f"model nbStrip {nb}")
        if any(d[a + 0x18:a + 0x58]):
            raise GndError("model runtime cache is not zero")
        cov.add(a, a + 0x58, "model")
        strips, _end = read_strips(d, a + 0x58, nb, cov, hi)
        if pts is None:
            raise GndError("model without points")
        slots = read_vlist(d, pts, cov, lo, hi)
        m, _ = build_mesh(strips, slots)
        m.update(center=[cx, cy, cz], r2=r2, nStrips=nb)
        models.append(m)
        model_at[a] = len(models) - 1
        return model_at[a]

    def walk(a, parent):
        while True:
            if a in seen:
                raise GndError("node visited twice")
            seen.add(a)
            if a + 0x34 > hi:
                raise GndError("node off the chunk")
            cov.add(a, a + 0x34, "node")
            m = _slot(d, a, cov, "node model", lo, hi)
            unk04, nid = _be(d, a + 4, "Hh")
            pos = list(_be(d, a + 8, "3f"))
            ang = list(_be(d, a + 0x14, "3i"))
            scl = list(_be(d, a + 0x20, "3f"))
            idx = len(nodes)
            nodes.append(dict(i=idx, parent=parent, id=nid, unk04=unk04, pos=pos, ang=ang, scl=scl,
                              model=model(m) if m is not None else None))
            ch = _slot(d, a + 0x2C, cov, "node child", lo, hi)
            sib = _slot(d, a + 0x30, cov, "node sibling", lo, hi)
            if ch is not None:
                walk(ch, idx)
            if sib is None:
                return
            a = sib

    walk(lo, -1)
    return dict(kind="GOBJ", nodes=nodes, models=models)


def _decode_grnd(d, c, size, cov):
    lo, hi = c + 16, c + 16 + size
    if lo + 0x1C > hi:
        raise GndError("GpGrid off the chunk")
    meshes_a = _slot(d, lo, cov, "meshes", lo, hi)
    cells_a = _slot(d, lo + 4, cov, "cells", lo, hi)
    ox, oz = _be(d, lo + 8, "2f")
    nx, nz, cw, ch, nmesh, ncell = _be(d, lo + 0x10, "6h")
    cov.add(lo, lo + 0x1C, "grid header")
    if nx <= 0 or nz <= 0 or cw <= 0 or ch <= 0 or nmesh < 0 or ncell != nx * nz:
        raise GndError(f"grid header: nx={nx} nz={nz} cw={cw} ch={ch} nMesh={nmesh} nCell={ncell}")
    if cells_a is None or (nmesh and meshes_a is None):
        raise GndError("grid without cells/meshes")
    meshes, entry_tris = [], []
    pool = {}
    for m in range(nmesh):
        a = meshes_a + m * 0x18
        if a + 0x18 > hi:
            raise GndError("mesh off the chunk")
        cov.add(a, a + 0x18, "mesh")
        pos = list(_be(d, a, "3f"))
        pts = _slot(d, a + 0xC, cov, "mesh points", lo, hi)
        st = _slot(d, a + 0x10, cov, "mesh strips", lo, hi)
        unk14 = _be(d, a + 0x14, "I")[0]
        if pts is None or st is None:
            if pts is not None or st is not None or unk14:
                raise GndError("half-empty mesh")
            meshes.append(dict(pos=pos, nStrips=0, unk14=unk14, verts=[], tris=[], surf=[]))
            entry_tris.append({})
            continue
        if unk14 <= 0 or unk14 > 0x10000:
            raise GndError(f"mesh strip count {unk14}")
        strips, _ = read_strips(d, st, unk14, cov, hi)
        if pts not in pool:
            pool[pts] = read_vlist(d, pts, cov, lo, hi)
        mesh, et = build_mesh(strips, pool[pts])
        mesh.update(pos=pos, nStrips=unk14, unk14=unk14)
        meshes.append(mesh)
        entry_tris.append(et)
    term = meshes_a + nmesh * 0x18
    if term + 0x18 > hi or d[term:term + 0x14] != bytes(0x14) or _be(d, term + 0x14, "I")[0] != 0xFFFFFFFF:
        raise GndError("mesh table has no terminator entry")
    cov.add(term, term + 0x18, "mesh terminator")
    cells = []
    for k in range(ncell):
        a = cells_a + k * 8
        if a + 8 > hi:
            raise GndError("cell off the chunk")
        cov.add(a, a + 8, "cell")
        n = _be(d, a, "i")[0]
        lst = _slot(d, a + 4, cov, "cell list", lo, hi)
        if n < 0 or (n and lst is None) or (lst is not None and lst + 4 * n > hi):
            raise GndError(f"cell {k}: count {n}")
        refs = []
        if n:
            cov.add(lst, lst + 4 * n, "cell list")
        for j in range(n):
            m, t = _be(d, lst + 4 * j, "hh")
            if not (0 <= m < nmesh) or t not in entry_tris[m]:
                raise GndError(f"cell {k}: ref ({m},{t}) is not a triangle start")
            refs.append([m, entry_tris[m][t]])
        cells.append(refs)
    return dict(kind="GRND", grid=dict(ox=ox, oz=oz, nx=nx, nz=nz, cw=cw, ch=ch, cells=cells),
                meshes=meshes)


def decode_chunk(d, c, max_gap=0):
    """Decode one G chunk at file offset c.  Raises GndError on any inconsistency.

    ``max_gap``: bytes of unclaimed payload tolerated (alignment padding); the survey asks for 0..15
    and reports the distribution."""
    if c + 16 > len(d):
        raise GndError("chunk header outside the file")
    magic = d[c:c + 4]
    size, node, unk0c = _be(d, c + 4, "III")
    if magic not in (b"GRND", b"GOBJ"):
        raise GndError(f"bad magic {magic!r}")
    if c + 16 + size > len(d) or size % 4:
        raise GndError(f"bad size {size:#x}")
    if node or unk0c:
        raise GndError(f"chunk+8/+0xC non-zero ({node:#x},{unk0c:#x}) -- undecoded ground-node tree")
    cov = Cover(c + 16, c + 16 + size)
    out = (_decode_gobj if magic == b"GOBJ" else _decode_grnd)(d, c, size, cov)
    gaps = cov.gaps()
    pad = 0
    if gaps and gaps[-1][1] == cov.hi:
        a, b = gaps[-1]
        # Every chunk's declared size is the structural end (vlist terminator word included) + 16.
        # Those 16 bytes are zero padding, or zero padding up to the 16-aligned start of the next
        # chunk (or of whatever 16-aligned item the exporter put next, e.g. an NJCM ref) followed by
        # its first bytes (the exporter packs chunks 16-aligned, so the declared sizes can overlap
        # the neighbour).  The size word is advisory: the runtime overwrites it (gndBuildSet) and
        # nothing reads it as a length.
        blob = d[a:b]
        nz = next((i for i, x in enumerate(blob) if x), None)
        if b - a == PAD and (nz is None or ((a + nz) & ~3) % 16 == 0):
            pad = b - a
            gaps = gaps[:-1]
    waste = sum(b - a for a, b in gaps)
    if cov.overlap():
        raise GndError(f"structures overlap by {cov.overlap()} bytes")
    if waste > max_gap:
        raise GndError(f"{waste} payload bytes not claimed by any structure: "
                       + ", ".join(f"[{a - c - 16:#x},{b - c - 16:#x})" for a, b in gaps[:4]))
    out.update(off=c, size=size, unclaimed=waste, pad=pad, vtypes=sorted(cov.vtypes))
    return out


# ------------------------------------------------------------------ records, nodes, links

def _find_tag(recs, t):
    """gndFindTag (ground.c)."""
    n = len(recs)
    if t >= n:
        return None
    if recs[t]["tag"] == t:
        return recs[t]
    for r in recs:
        if r["tag"] == t:
            return r
    return None


def decode_area(d, max_gap=0, cache=None):
    """Decode every collision chunk of an .mld plus the walk-mesh node graph (see module docstring)."""
    recs = mld_records(d)
    cache = {} if cache is None else cache
    out_recs, node_of = [], {}
    for r in recs:
        items = id_list(d, r["collision"], "collision list")
        chunks = []
        for c in items:
            if c == 0:
                chunks.append(None)
                continue
            if c not in cache:
                cache[c] = decode_chunk(d, c, max_gap)
            chunks.append(cache[c])
        r["_items"] = items
        if any(chunks):
            r["chunks"] = chunks
    nodes = []
    for r in recs:
        if "chunks" in r:
            if r["_items"][0] == 0:
                raise GndError(f"rec {r['rec']}: collision entry 0 is null but a later one is not")
            node_of[r["rec"]] = len(nodes)
            nodes.append(dict(rec=r["rec"], id=r["objId"], name=r["name"], links=[], linkRecs=[], badLinks=[]))
    for r in recs:
        if "chunks" not in r:
            continue
        links = id_list(d, r["ground"], "ground list")
        nd = nodes[node_of[r["rec"]]]
        if not links:
            continue  # gndLoadSet: a record without links never calls gndLinkNode
        if len(links) > GND_LINK_MAX:
            nd["overMax"] = len(links)
        for t in links:
            f = _find_tag(recs, t)
            if f is None:
                nd["badLinks"].append(t & 0x7FFFFFFF)
                break  # gndLoadSet truncates the list at the first failure
            nd["linkRecs"].append(f["rec"])
            nd["links"].append(f["objId"])
    out = []
    for r in recs:
        if "chunks" not in r:
            continue
        out.append(dict(
            rec=r["rec"], tag=r["tag"], objId=r["objId"], name=r["name"], pos=r["pos"], rot=r["rot"],
            scale=r["scale"], ang=[int(f32(ANG_PER_DEG * f32(v))) for v in r["rot"]],
            nodeIndex=node_of[r["rec"]], chunks=r["chunks"]))
    return dict(version=1, count=len(recs), records=out, walk=dict(nodes=nodes, linkMax=GND_LINK_MAX))


def decode(d, rec, max_gap=0):
    """decode(mld_bytes, rec) -> the record dict of decode_area for record index ``rec``
    (``rec`` may also be an MldRec dict from mld_records)."""
    idx = rec["rec"] if isinstance(rec, dict) else rec
    area = decode_area(d, max_gap)
    for r in area["records"]:
        if r["rec"] == idx:
            return r
    raise KeyError(idx)


# ------------------------------------------------------------------ geometry helpers

def _mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _t(p):
    return [[1, 0, 0, p[0]], [0, 1, 0, p[1]], [0, 0, 1, p[2]], [0, 0, 0, 1]]


def _s(p):
    return [[p[0], 0, 0, 0], [0, p[1], 0, 0], [0, 0, p[2], 0], [0, 0, 0, 1]]


def _r(axis, bams):
    th = bams * (2 * math.pi / 65536)
    c, s = math.cos(th), math.sin(th)
    if axis == "x":
        m = [[1, 0, 0], [0, c, -s], [0, s, c]]
    elif axis == "y":
        m = [[c, 0, s], [0, 1, 0], [-s, 0, c]]
    else:
        m = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
    return [m[0] + [0], m[1] + [0], m[2] + [0], [0, 0, 0, 1]]


def _chain(*ms):
    out = ms[0]
    for m in ms[1:]:
        out = _mat_mul(out, m)
    return out


def rec_matrix(rec):
    """Record placement (gndObjPushMatrix): T(pos) . Ry . Rx . Rz . S(scale)."""
    a = rec["ang"]
    return _chain(_t(rec["pos"]), _r("y", a[1]), _r("x", a[0]), _r("z", a[2]), _s(rec["scale"]))


def node_matrix(n):
    """GpNode local transform (gpPickTree): T(pos) . Rz . Ry . Rx . S(scl)."""
    a = n["ang"]
    return _chain(_t(n["pos"]), _r("z", a[2]), _r("y", a[1]), _r("x", a[0]), _s(n["scl"]))


def _apply(m, v):
    return tuple(m[i][0] * v[0] + m[i][1] * v[1] + m[i][2] * v[2] + m[i][3] for i in range(3))


def world_triangles(rec, chunk_index=0):
    """[(surf, (p0, p1, p2))] of one chunk of a decoded record, in world space (disc placement)."""
    ch = rec["chunks"][chunk_index]
    if ch is None:
        return []
    base = rec_matrix(rec)
    out = []

    def emit(m, mat, shift=(0, 0, 0)):
        v, t = m["verts"], m["tris"]
        for k in range(0, len(t), 3):
            pts = []
            for i in t[k:k + 3]:
                p = (v[3 * i] + shift[0], v[3 * i + 1] + shift[1], v[3 * i + 2] + shift[2])
                pts.append(_apply(mat, p))
            out.append((m["surf"][k // 3], tuple(pts)))

    if ch["kind"] == "GRND":
        for m in ch["meshes"]:
            emit(m, base, m["pos"])
    else:
        mats = []
        for n in ch["nodes"]:
            local = node_matrix(n)
            mats.append(_mat_mul(base if n["parent"] < 0 else mats[n["parent"]], local))
            if n["model"] is not None:
                emit(ch["models"][n["model"]], mats[-1])
    return out


# ------------------------------------------------------------------ surface attribute

_ATTR_TABLE = None


def attr_encode(n, dol=None):
    """Port of hitMaskFromNumber (hit_object.c): surface id -> runtime attr word.  Needs the DOL's
    hitDigitOnes ... hitDigitThousands tables (0x58 bytes at 0x802F8A20); returns None if no DOL is found."""
    global _ATTR_TABLE
    if _ATTR_TABLE is None:
        path = dol or paths.DOL
        at = paths.at(0x802F8A20)
        try:
            b = open(path, "rb").read()
            off, addr, sz = struct.unpack(">18I", b[0:72]), struct.unpack(">18I", b[72:144]), struct.unpack(">18I", b[144:216])
            for o, a, s in zip(off, addr, sz):
                if s and a <= at < a + s:
                    t = b[o + at - a:o + at - a + 0x58]
                    _ATTR_TABLE = struct.unpack(">44H", t)
                    break
        except OSError:
            _ATTR_TABLE = False
    if not _ATTR_TABLE:
        return None
    t = _ATTR_TABLE
    # u16 hitDigitOnes[10], Tens[12], Hundreds[8], Thousands[14], back to back -- indexed d % 10 even
    # past an array's end (Hundreds[8], [9] read Thousands[0..1]), so index the flat table
    def dig(base, d):
        return t[base + d % 10]
    r = dig(0, n)
    d = n // 10
    if d == 0:
        return r
    r |= dig(10, d)
    d = n // 100
    if d == 0:
        return r
    r |= dig(22, d)
    d = n // 1000
    if d == 0:
        return r
    return (r + dig(30, d)) & 0xFFFF


# ------------------------------------------------------------------ CLI

def _summary(a):
    kinds = {"GRND": 0, "GOBJ": 0}
    tris = 0
    seen = set()
    for r in a["records"]:
        for c in r["chunks"]:
            if c and c["off"] not in seen:
                seen.add(c["off"])
                kinds[c["kind"]] += 1
                tris += _tri_count(c)
    return kinds, tris


def _tri_count(c):
    return sum(len(m["tris"]) // 3 for m in (c["meshes"] if c["kind"] == "GRND" else c["models"]))


def cmd_info(args):
    a = decode_area(load_mld(args.area))
    kinds, tris = _summary(a)
    nodes = a["walk"]["nodes"]
    print(f"{args.area}: {a['count']} records, {len(a['records'])} with collision, {len(nodes)} walk nodes, "
          f"{kinds['GRND']} GRND + {kinds['GOBJ']} GOBJ chunks, {tris} triangles")
    for r in a["records"]:
        desc = []
        for c in r["chunks"]:
            if c is None:
                desc.append("null")
            elif c["kind"] == "GRND":
                g = c["grid"]
                desc.append(f"GRND {g['nx']}x{g['nz']} cells {g['cw']}x{g['ch']} @({g['ox']:g},{g['oz']:g}) "
                            f"{len(c['meshes'])} meshes {_tri_count(c)} tris")
            else:
                desc.append(f"GOBJ {len(c['nodes'])} nodes {len(c['models'])} models {_tri_count(c)} tris")
        nd = a["walk"]["nodes"][r["nodeIndex"]]
        print(f"  rec {r['rec']:3} {r['name']:12} obj={r['objId']:#06x} links={nd['links']} "
              f"pos=({r['pos'][0]:g},{r['pos'][1]:g},{r['pos'][2]:g}) " + "; ".join(desc))


def cmd_json(args):
    a = decode_area(load_mld(args.area))
    s = json.dumps(a, separators=(",", ":"))
    if args.o:
        with open(args.o, "w", encoding="utf-8") as fh:
            fh.write(s)
    else:
        print(s)


def cmd_survey(args):
    root = args.root or aklz.DEFAULT_ROOT
    base = os.path.join(root, "decomp")
    if not os.path.isdir(base):
        base = os.path.join(root, "files")
    files = []
    for dirpath, _d, names in os.walk(base):
        files += [os.path.join(dirpath, n) for n in names if n.endswith(".mld")]
    files.sort()
    st = dict(files=0, recs=0, withcol=0, nullentries=0, GRND=0, GOBJ=0, tris=0, verts=0, fail=0, dup=0,
              nodes=0, links=0, badlinks=0, overmax=0, strips=0, cells=0, gobjnodes=0, models=0, meshes=0,
              unclaimed=0, filefail=0)
    surf = {}
    vt, pads, unk04, nodedepth = {}, {}, {}, {}
    fails = []
    kind_by_name = {}
    for f in files:
        try:
            d = aklz.load(f)
            recs = mld_records(d)
        except Exception as e:  # not a record-table .mld
            st["filefail"] += 1
            fails.append((f, "load", str(e)))
            continue
        st["files"] += 1
        st["recs"] += len(recs)
        seen = {}
        try:
            for r in recs:
                for c in id_list(d, r["collision"]):
                    if c == 0:
                        st["nullentries"] += 1
                        continue
                    if c in seen:
                        st["dup"] += 1
                        continue
                    try:
                        ch = decode_chunk(d, c, max_gap=args.max_gap)
                    except GndError as e:
                        st["fail"] += 1
                        fails.append((f, f"rec {r['rec']} {r['name']} chunk {c:#x}", str(e)))
                        seen[c] = None
                        continue
                    seen[c] = ch
                    st[ch["kind"]] += 1
                    st["unclaimed"] += ch["unclaimed"]
                    pads[ch["pad"]] = pads.get(ch["pad"], 0) + 1
                    for v in ch["vtypes"]:
                        vt[v] = vt.get(v, 0) + 1
                    for nn in ch.get("nodes", []):
                        unk04[nn["unk04"]] = unk04.get(nn["unk04"], 0) + 1
                    kind_by_name[(r["name"], ch["kind"])] = kind_by_name.get((r["name"], ch["kind"]), 0) + 1
                    ms = ch["meshes"] if ch["kind"] == "GRND" else ch["models"]
                    if ch["kind"] == "GRND":
                        st["meshes"] += len(ms)
                        st["cells"] += len(ch["grid"]["cells"])
                    else:
                        st["gobjnodes"] += len(ch["nodes"])
                        st["models"] += len(ms)
                    for m in ms:
                        st["tris"] += len(m["tris"]) // 3
                        st["verts"] += len(m["verts"]) // 3
                        st["strips"] += m["nStrips"]
                        for s in m["surf"]:
                            surf[s] = surf.get(s, 0) + 1
            if any(seen.values()):
                try:
                    a = decode_area(d, args.max_gap)
                    st["withcol"] += 1
                    st["nodes"] += len(a["walk"]["nodes"])
                    for nd in a["walk"]["nodes"]:
                        st["links"] += len(nd["links"])
                        st["badlinks"] += len(nd["badLinks"])
                        st["overmax"] += "overMax" in nd
                        if nd["badLinks"] and args.v:
                            print(f"{f}: node {nd['id']} bad links {nd['badLinks']}")
                except GndError as e:
                    st["fail"] += 1
                    fails.append((f, "area", str(e)))
        except GndError as e:
            st["fail"] += 1
            fails.append((f, "lists", str(e)))
    for f, w, e in fails[:40]:
        print(f"FAIL {os.path.relpath(f, base)} {w}: {e}")
    print(json.dumps(st))
    print("vertex (type, stride):", sorted(vt.items()), " trailing pad bytes:", sorted(pads.items()),
          " GpNode.unk04:", sorted(unk04.items()))
    print("surface ids:", len(surf), "distinct; top:", sorted(surf.items(), key=lambda kv: -kv[1])[:12])
    print("by record name:", sorted(kind_by_name.items(), key=lambda kv: -kv[1])[:12])
    return 1 if (fails or st["fail"]) else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info")
    p.add_argument("area")
    p.set_defaults(fn=cmd_info)
    p = sub.add_parser("json")
    p.add_argument("area")
    p.add_argument("-o")
    p.set_defaults(fn=cmd_json)
    p = sub.add_parser("survey")
    p.add_argument("--root")
    p.add_argument("-v", action="store_true")
    p.add_argument("--max-gap", type=int, default=0, help="unclaimed payload bytes tolerated per chunk")
    p.set_defaults(fn=cmd_survey)
    args = ap.parse_args(argv)
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
