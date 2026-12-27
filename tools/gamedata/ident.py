#!/usr/bin/env python3
"""Canonical identity hashes for the disc's assets -- what makes two copies "the same".

A field container is self-contained: a scene ships a copy of
every actor that appears in it, so Vyse's mesh sits in 241 different `.mld` files.
Finding the copies means hashing them, and **hashing the stored bytes is wrong** --
it over-splits.  Measured on Vyse's 245 field blocks:

    hair texture `tm000014`, hashed as stored        12 "variants"
    the same texture, hashed to its declared size     1
    the same texture, decoded to pixels               1  (all 12 byte-identical)

The 11 extra variants are trailing padding after the GVRT's own length field: the
container aligns each texture to a boundary that differs per file.  The same applies
to geometry, where the raw NJCM additionally carries file-relative pointers.

So every hash here is over *content*:

    geom_sig     the parsed bone tree, strips, skin weights and UVs -- never bytes
    skel_sig     the bone tree alone (rest pose), the part a motion binds to
    topo_sig     the bone tree's shape alone -- survives a re-posed rest skeleton,
                 which is what links a character's battle model to its field model
    tex_sig      the GVRT chunk truncated to its declared data length
    motion_sig   the NMDM chunk, likewise

`tex_key` is the other half: texture names carry who the asset is (`tm000001` is
party member 0's body, `tk000000` their face), so a (prefix, id) pair is an identity
claim independent of the geometry.  See `actors.py` for how the two are joined.
"""
import hashlib
import re
import struct
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ninja  # noqa: E402
import njcm   # noqa: E402

# `tm000001` -- two letters, a three-digit asset id, a three-digit slot.  36,332 of
# the disc's 79,000 NJTL names are exactly this shape; the rest (`tt02a001`,
# `s0103d00`, `bg_cldT6`) are scenery and effects with no per-actor numbering.
NAME_RE = re.compile(r"([a-z]{2})(\d{3})(\d{3})$")


def _h(*parts):
    h = hashlib.sha1()
    for p in parts:
        h.update(p if isinstance(p, bytes) else str(p).encode())
        h.update(b"\x1f")
    return h.hexdigest()[:16]


def tex_key(name):
    """(prefix, id) for a texture name that carries one, else None."""
    m = NAME_RE.match(name or "")
    return (m.group(1), m.group(2)) if m else None


def person(name):
    """The digit that says which character inside a shared texture id, or None.

    The three-digit slot of `<prefix><id><slot>` is itself `<person><slot>`:
    `tc002` is six different Yafutoma townsfolk and their textures run `tc0020NN`,
    `tc0021NN`, `tc0022NN`, `tc0023NN`, `tc0024NN`, `tc0027NN` -- one leading digit
    each.  Vyse's `tm000001`-`tm000014` are all person 0, which is why the digit is
    invisible until an id holds more than one character.

    Measured over the disc: 63 ids carry more than one person digit, and of the 402
    (id, bone topology) pairs among them **only 13 mix digits** -- so the digit and
    the geometry agree 97 % of the time, while the digit additionally keeps one
    person's several meshes together.
    """
    m = NAME_RE.match(name or "")
    return m.group(3)[0] if m else None


def tex_sig(buf, gvrt):
    """(hash, width, height, format) for one GVRT, hashed to its declared length.

    GVR's length is little-endian where the NJ chunks' is big-endian; the bytes past
    it are container padding and are what makes one texture look like twelve.
    """
    size = struct.unpack_from("<I", buf, gvrt + 4)[0]
    fmt = buf[gvrt + 0x0B]
    w, h = struct.unpack_from(">HH", buf, gvrt + 0x0C)
    return _h(buf[gvrt:gvrt + 8 + size]), w, h, ninja.GVR_FORMATS.get(fmt, f"0x{fmt:02X}")


def motion_sig(buf, nmdm):
    size = struct.unpack_from(">I", buf, nmdm + 4)[0]
    return _h(buf[nmdm:nmdm + 8 + size])


def geom_sig(buf, njcm_offset):
    """Canonical identity of one NJCM: hashes plus the counts worth reporting.

    Triangles are counted without the collision volumes njcm.tag_volumes() marks --
    an eight-corner untextured box is not art, and whether a copy ships one varies.
    """
    sk = njcm.parse_skinned(buf, njcm_offset)
    corners = sk.resolve()

    bones = [(b["depth"], 1 if b["model"] else 0) for b in sk.bones]
    topo = _h(bones)
    skel = _h(bones, [(b["depth"], ["%.3f" % v for v in b["pos"]], list(b["rot"]),
                       ["%.3f" % v for v in b["scl"]]) for b in sk.bones])

    tris = 0
    parts = []
    for g in sk.groups:
        if g.get("volume"):
            continue
        tris += len(g["tris"])
        parts.append((g["texture"], len(g["tris"]), g["tris"]))
    verts = [(["%.3f" % x for s in c["skin"] for x in s[1]],
              ["%.4f" % u for u in c["uv"]]) for c in corners]
    return {"geom": _h(skel, parts, verts), "skel": skel, "topo": topo,
            "njcm": njcm_offset,
            "bones": len(sk.bones), "tris": tris, "corners": len(corners),
            "groups": len(sk.groups),
            "volumes": sum(1 for g in sk.groups if g.get("volume"))}


def block_record(buf, block, bank_by_name):
    """Everything identity-bearing about one NJ block, or None if it has no geometry."""
    if not block["models"]:
        return None
    meshes = []
    for off in block["models"]:
        try:
            meshes.append(geom_sig(buf, off))
        except (ValueError, struct.error, IndexError, RecursionError):
            meshes.append(None)
    tex = []
    for n in block["names"]:
        t = bank_by_name.get(n)
        if not t:
            continue
        sig, w, h, fmt = tex_sig(buf, t["gvrt"])
        tex.append({"name": n, "sig": sig, "w": w, "h": h, "fmt": fmt})
    return {"meshes": meshes, "names": list(block["names"]), "tex": tex,
            "motions": [motion_sig(buf, o) for o in block["motions"]]}
