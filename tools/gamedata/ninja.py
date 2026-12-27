#!/usr/bin/env python3
"""What is inside the disc's model containers -- the Ninja chunks and GVR textures.

The 3-D formats are Sega's Ninja library, not something bespoke:
`.mld`, `.mlk` and the two battle-stage extensions are containers holding NJ chunks
(`NJCM` chunk model, `NJTL` texture list, `NMDM` motion, ...) and, for some families,
GameCube GVR textures (`GCIX` + `GVRT`).  This module inventories them;
`njcm.py` decodes the geometry.

    tools/gamedata/ninja.py scan FILE...    # chunks and textures of one container
    tools/gamedata/ninja.py survey          # every container on the disc, by family

Two length conventions live side by side and both are load-bearing:
**NJ chunks carry a big-endian u32 length; GVR's `GCIX`/`GVRT` carry a little-endian
one.**  Reading either with the wrong endianness makes the walk run off the file, so
the scanner validates every candidate against the file size and drops what does not
fit -- which is also what keeps random 4-letter byte sequences (`UUUU`, `CACA`, and
several thousand others in a 1.7 GiB mirror) out of the inventory.
"""
import collections
import fnmatch
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz  # noqa: E402

ROOT = os.path.abspath(__file__)
while not os.path.exists(os.path.join(ROOT, "viewer", "serve.py")):
    ROOT = os.path.dirname(ROOT)
DECOMP = os.path.join(aklz.DEFAULT_ROOT, "decomp")

# The magics `main.dol` itself carries, in one string,
# plus the container and pointer-table chunks that show up beside them.
NJ_MAGICS = ["NJCM", "NMDM", "NSSM", "NCAM", "NLIM", "NJCA", "NJLI", "NJTL",
             "NJBM", "NMLD", "POF0"]
GVR_MAGICS = ["GCIX", "GVRT"]
MAGICS = NJ_MAGICS + GVR_MAGICS

# GVR data formats (the GameCube texture enum).
GVR_FORMATS = {0x00: "I4", 0x01: "I8", 0x02: "IA4", 0x03: "IA8", 0x04: "RGB565",
               0x05: "RGB5A3", 0x06: "ARGB8888", 0x08: "INDEX4", 0x09: "INDEX8",
               0x0A: "INDEX14X2", 0x0E: "CMPR"}

CONTAINER_EXTS = (".mld", ".mlk", ".mll", ".sml", ".sst", ".gvr", ".std")


def scan(buf):
    """[{magic, offset, size}] -- every chunk whose length field fits the file."""
    out = []
    for m in re.finditer(b"|".join(s.encode() for s in MAGICS), buf):
        off = m.start()
        if off % 4:                       # every chunk in these files is aligned
            continue
        magic = m.group().decode()
        end = "<" if magic in GVR_MAGICS else ">"
        (size,) = struct.unpack_from(end + "I", buf, off + 4)
        if off + 8 + size > len(buf):
            continue
        out.append({"magic": magic, "offset": off, "size": size})
    return out


def textures(buf):
    """[{offset, format, width, height, size}] for each GVRT in the file."""
    out = []
    for c in scan(buf):
        if c["magic"] != "GVRT":
            continue
        o = c["offset"] + 8
        fmt, w, h = buf[o + 3], *struct.unpack_from(">HH", buf, o + 4)
        out.append({"offset": c["offset"], "size": c["size"],
                    "format": GVR_FORMATS.get(fmt, f"0x{fmt:02X}"),
                    "width": w, "height": h})
    return out


def names(buf, limit=64):
    """The ASCII names a container carries: its `.nj` source file, the texture-set
    name and the per-texture names of the `NJTL` list.  They are the only
    human-readable thing in these files, and they join a model to its textures."""
    out = []
    for m in re.finditer(rb"[A-Za-z][A-Za-z0-9_.\-]{4,31}\x00", buf):
        s = m.group()[:-1].decode()
        # Compressed geometry throws off plenty of ASCII-looking runs; a real name
        # here is a filename or an asset id, never a repeating byte pattern.
        if s in out or s in MAGICS or s.isdigit():
            continue
        if re.search(r"(..)\1{2,}", s) or not re.search(r"[0-9.]", s):
            continue
        out.append(s)
        if len(out) >= limit:
            break
    return out


# `.std` comes in two shapes, 221 and 217 files of the 438:
#
#   table  {u32 1, u32 ptr, u32 count, u32 ptr} + count x 24-byte records
#   blob   {u32 x, u32 0, u32 0, u32 size} + `size` bytes, always the `<model>0.std`
#          companion of a `<model>.std` table
#
# **The two pointer fields of a table still hold Dreamcast addresses**: 368 of them
# across the 221 files, every one in 0x8C000000-0x8CFFFFFF, which is the Dreamcast's
# 16 MiB main RAM (the GameCube's is 0x80000000-0x81800000).  Skies of Arcadia was a
# Dreamcast game first, and these files were never re-serialised for the GameCube -- the
# loader must be fixing them up on load.  A pointer that survives into shipped data
# is a dating tool: it says which files came across untouched.
BANK_STRIDE = 0x2C
STD_STRIDE = 24
DC_RAM = (0x8C000000, 0x8D000000)


def njtl_names(buf, off):
    """The texture names of one `NJTL` -- `{ NJS_TEXNAME* list; u32 count }`, each
    entry `{ char* name; u32 attr; u32 addr }`, all pointers relative to the chunk
    data."""
    base = off + 8
    ptr, count = struct.unpack_from(">II", buf, base)
    out = []
    for i in range(min(count, 512)):
        o = base + ptr + i * 12
        if o + 12 > len(buf):
            break
        (name_ptr,) = struct.unpack_from(">I", buf, o)
        if not name_ptr:
            out.append("")
            continue
        s = base + name_ptr
        e = buf.find(b"\0", s)
        out.append(buf[s:e].decode("ascii", "replace") if 0 < e - s < 64 else "")
    return out


def blocks(buf):
    """Split a container into NJ blocks: a texture list, its models, its textures.

    A `.mld` is not one model -- some hold **dozens** of independent NJ files, each
    with its own `NJTL` and its own `GCIX`/`GVRT` textures, and a model's texture ids
    index its own list.  Showing a container's whole texture set beside one model is
    therefore wrong, and so is mapping ids against the file-wide texture order.
    A new block starts at every `NJTL`.
    """
    out = []
    cur = None
    for c in scan(buf):
        if c["magic"] == "NJTL" or cur is None:
            cur = {"njtl": None, "names": [], "models": [], "textures": [],
                   "motions": []}
            out.append(cur)
        if c["magic"] == "NJTL":
            cur["njtl"] = c["offset"]
            cur["names"] = njtl_names(buf, c["offset"])
        elif c["magic"] == "NJCM":
            cur["models"].append(c["offset"])
        elif c["magic"] == "GVRT":
            cur["textures"].append(c["offset"])
        elif c["magic"] == "NMDM":
            cur["motions"].append(c["offset"])
    return [b for b in out if b["models"] or b["textures"] or b["motions"]]


def texture_bank(buf):
    """[{name, gcix, gvrt, size}] -- the container's texture directory, in order.

    Textures are named, and the names are what a model resolves against.  A
    directory sits immediately before the texture data:

        {u32 flags; u32 count}                  flags is 0 or 0x80000000
        count x {char name[0x28]; u32 size}     size = the GCIX and GVRT together
        count x (GCIX, GVRT)

    **A container can hold several of these, not one.**  A field `.mld` usually has
    a single bank of everything at the end, but a battle stage (`.sml`) or an effect
    (`.mlk`) ships one bank per NJ block -- `battle/s005.sml` has 51 textures in 11
    banks.  Assuming one bank loses every texture after the first group, and those
    stages and weapons render untextured.

    The header cannot be recognised by its first word (it is 0 in most containers
    and 0x80000000 in others), so a bank is identified by its **size chain**: each
    record's trailing u32 is the byte span of its own GCIX plus GVRT.  Geometry does
    not reproduce that by accident.
    """
    gcix = [c for c in scan(buf) if c["magic"] == "GCIX"]
    gvrt = [c for c in scan(buf) if c["magic"] == "GVRT"]
    if not gcix or len(gcix) != len(gvrt):
        return []
    totals = [8 + g["size"] + 8 + v["size"] for g, v in zip(gcix, gvrt)]

    def read(hdr, i, count):
        """The records of the bank at `hdr`, if its size chain matches textures
        i..i+count-1; else None."""
        out = []
        for k in range(count):
            o = hdr + 8 + k * BANK_STRIDE
            if o + BANK_STRIDE > len(buf):
                return None
            if struct.unpack_from(">I", buf, o + 0x28)[0] != totals[i + k]:
                return None
            out.append({"name": buf[o:o + 0x28].split(b"\0")[0]
                                 .decode("ascii", "replace"),
                        "gcix": gcix[i + k]["offset"],
                        "gvrt": gvrt[i + k]["offset"], "size": totals[i + k]})
        return out

    out = []
    i = 0
    while i < len(gcix):
        found = None
        # the bank abuts its own texture run, but the run is padded to an alignment
        # that varies by container, so search a small window for the header
        for pad in range(0, 64, 4):
            for count in range(1, len(gcix) - i + 1):
                hdr = gcix[i]["offset"] - pad - 8 - count * BANK_STRIDE
                if hdr < 0:
                    break
                if struct.unpack_from(">I", buf, hdr + 4)[0] != count:
                    continue
                found = read(hdr, i, count)
                if found:
                    break
            if found:
                break
        if not found:
            break
        out.extend(found)
        i += len(found)
    return out


def block_textures(block, bank):
    """texture id -> GVRT offset for one block, resolved through the name bank.

    A model's polygon chunks carry an id into its own `NJTL`; the `NJTL` entry is a
    name; the name is a key into the container-wide bank.  Ids whose name is missing
    from the bank (a model whose textures live in another file) resolve to nothing
    rather than to the wrong picture.
    """
    by_name = {t["name"]: t["gvrt"] for t in bank}
    return {i: by_name[n] for i, n in enumerate(block["names"]) if n in by_name}


def disc_texture_index(root=None):
    """name -> [container, GVRT offset] for every named texture on the disc.

    A cross-reference, not a fallback: **every one of the 91,963 `NJTL` names on the
    disc resolves inside its own container's banks**, so nothing needs this to
    render.  It answers the other direction -- which containers ship a texture of a
    given name, i.e. which assets share art.  One pass over the mirror, ~25 s.
    """
    out = {}
    for p in iter_containers(root or DECOMP):
        try:
            buf = aklz.load(p)
        except Exception:
            continue
        rel = os.path.relpath(p, root or DECOMP).replace(os.sep, "/")
        for t in texture_bank(buf):
            out.setdefault(t["name"], [rel, t["gvrt"]])
    return out


def std_shape(buf):
    """{"kind": "table"|"blob", ...} for a `.std`, or None if neither shape fits."""
    if len(buf) < 16:
        return None
    a, b, count, d = struct.unpack_from(">4I", buf, 0)
    if a == 1 and len(buf) == 16 + count * STD_STRIDE:
        ptrs = [p for p in (b, d) if DC_RAM[0] <= p < DC_RAM[1]]
        return {"kind": "table", "count": count, "stride": STD_STRIDE,
                "dc_pointers": [f"0x{p:08X}" for p in ptrs]}
    if b == 0 and count == 0 and abs(len(buf) - 16 - d) <= 48:
        return {"kind": "blob", "payload": d}
    return None


FAMILIES = os.path.join(ROOT, "names", "asset_families.tsv")
_families = None


def families():
    """[(dir, glob, family, what)] from names/asset_families.tsv, in file order.

    Written by hand, not derived: that `mb027.mld` is an enemy, for example, and
    `cr012.mlk` a crew member's attack effect.  First match wins.
    """
    global _families
    if _families is None:
        _families = []
        if os.path.exists(FAMILIES):
            with open(FAMILIES, encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("#") or not line.strip():
                        continue
                    parts = [c for c in line.rstrip("\n").split("  ") if c.strip()]
                    if len(parts) >= 3:
                        _families.append(tuple(p.strip() for p in parts[:4])
                                         + ("",) * (4 - min(len(parts), 4)))
    return _families


def family_of(rel):
    """("family", "what") for a container path, or ("", "") if nothing matches."""
    d, _, base = rel.rpartition("/")
    for fd, glob, fam, what in families():
        if fd == (d or ".") and fnmatch.fnmatch(base, glob):
            return fam, what
    return "", ""


# Texture names carry the character: `tm00N……`, `tk00N……`, `tx00N……` all belong to
# party member N, in the same order as the DOL character enum.  Verified on
# bchara/ma000..ma005, where every one of the six banks is dominated by its own N.
PARTY = ["Vyse", "Aika", "Fina", "Drachma", "Enrique", "Gilder"]
_PARTY_TEX = re.compile(r"t[mkx](00[0-5])")


def party_of(names):
    """Which party member a block's `NJTL` names belong to, or None.

    A field container is self-contained -- it carries a copy of every actor that
    appears in its cutscenes -- so a quarter of the field `.mld` files hold Vyse or
    Aika beside the scenery, and the block picker is mostly cast, not map.  This is
    what lets the viewer say "Aika" instead of "tk001000".
    """
    hits = collections.Counter(m.group(1) for n in names
                               for m in [_PARTY_TEX.match(n)] if m)
    if not hits:
        return None
    who, n = hits.most_common(1)[0]
    return PARTY[int(who)] if n >= max(2, len(names) // 2) else None


def cast(buf):
    """The party members a container carries a model of, in party order."""
    seen = set()
    for b in blocks(buf):
        if b["models"] and b["names"]:
            who = party_of(b["names"])
            if who:
                seen.add(who)
    return [p for p in PARTY if p in seen]


def kind(buf, rel):
    """What a container actually IS -- the models grid is 2,976 files and only
    2,198 of them hold geometry.

        model       2,194  NJ models, with their textures
        std table     221  the `.std` action tables (see std_shape)
        std blob      217  their `<model>0.std` companions
        textures      194  a texture set with no geometry: title screens, UI, the
                           shared banks a field's actors draw from
        archive       136  `.sst` (one per battle stage) and `hrs_wmap.mll`:
                           {u16 id, u16 -1, u16 count, u16 -1} then `count` records
                           of {u32 index, u32 offset, u32 size, u32 -1}.  A
                           directory of sub-files; what they contain is not decoded
        scene           9  an `NMLD` scene list and nothing else -- placement that
                           refers to models in other files
        model, no textures  4
        empty           1  `field/test.mld`
    """
    if rel.endswith(".std"):
        sh = std_shape(buf)
        return f"std {sh['kind']}" if sh else "std"
    ch = collections.Counter(c["magic"] for c in scan(buf))
    if ch["NJCM"]:
        return "model" if ch["GVRT"] else "model, no textures"
    if ch["GVRT"]:
        return "textures"
    if ch["NMDM"] or ch["NSSM"]:
        return "motion"
    if ch["NMLD"]:
        return "scene"
    if len(buf) >= 8 and struct.unpack_from(">HHHH", buf, 0)[1::2] == (0xFFFF, 0xFFFF):
        return "archive"
    return "empty"


def inventory(path):
    buf = aklz.load(path)
    chunks = scan(buf)
    rel = os.path.relpath(path, DECOMP).replace(os.sep, "/")
    inv = {"path": rel, "size": len(buf),
           "chunks": collections.Counter(c["magic"] for c in chunks),
           "textures": textures(buf), "names": names(buf, 24)}
    if rel.endswith(".std"):
        inv["std"] = std_shape(buf)
    return inv


def iter_containers(root=DECOMP):
    for d, sub, files in os.walk(root, followlinks=False):
        sub.sort()             # the same order on every computer: how the copies are grouped depends on it
        for fn in sorted(files):
            if fn.lower().endswith(CONTAINER_EXTS):
                yield os.path.join(d, fn)


def cmd_scan(paths):
    for p in paths:
        full = p if os.path.exists(p) else os.path.join(DECOMP, p)
        buf = aklz.load(full)
        print(f"{p}  {len(buf)} bytes")
        for c in scan(buf):
            extra = ""
            if c["magic"] == "GVRT":
                t = next(t for t in textures(buf) if t["offset"] == c["offset"])
                extra = f"   {t['format']} {t['width']}x{t['height']}"
            print(f"  0x{c['offset']:08X}  {c['magic']}  {c['size']:>9}{extra}")
        nm = names(buf, 8)
        if nm:
            print("  names: " + ", ".join(nm))
        if p.endswith(".std"):
            print(f"  std shape: {std_shape(buf)}")


def cmd_survey():
    if not os.path.isdir(DECOMP):
        sys.exit(f"no decompressed mirror at {DECOMP}\n"
                 f"run: tools/gamedata/aklz.py unpack")
    per_dir = collections.Counter()
    chunks = collections.Counter()
    fmts = collections.Counter()
    dims = collections.Counter()
    stds = collections.Counter()
    ntex = dcptr = 0
    for p in iter_containers():
        inv = inventory(p)
        per_dir[inv["path"].split("/")[0] + "/" + inv["path"].split(".")[-1]] += 1
        chunks.update(inv["chunks"])
        for t in inv["textures"]:
            fmts[t["format"]] += 1
            dims[f"{t['width']}x{t['height']}"] += 1
            ntex += 1
        if inv.get("std"):
            stds[inv["std"]["kind"]] += 1
            dcptr += len(inv["std"].get("dc_pointers", []))
    print("containers by directory and extension")
    for k, v in sorted(per_dir.items()):
        print(f"  {k:22}{v:6}")
    print("\nNinja chunks")
    for k, v in chunks.most_common():
        print(f"  {k:8}{v:8}")
    print(f"\n{ntex} GVR textures")
    for k, v in fmts.most_common():
        print(f"  {k:12}{v:7}")
    print("  dimensions: " + ", ".join(f"{k} x{v}" for k, v in dims.most_common(8)))
    if stds:
        print("\n.std shapes: " + ", ".join(f"{k} x{v}" for k, v in stds.most_common())
              + f";  {dcptr} leftover Dreamcast pointers")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("scan", "survey"):
        sys.exit(__doc__)
    if argv[0] == "survey":
        cmd_survey()
    else:
        cmd_scan(argv[1:])
    return 0


if __name__ == "__main__":
    sys.exit(main())
