#!/usr/bin/env python3
"""Every minimap's fog-of-war block in gGameFlags: 256 bits (16 x 16 tiles) per minimap, by map.

    tools/gamedata/minimaps.py            # -> tables/minimaps.tsv
    tools/gamedata/minimaps.py --check    # regenerate in memory and diff against the file

**Proof** (src/game/field/map/fld_map_area.c): a minimap is a `kmap` placement record in the map file
(`FldObjRec`, class name at +0x24, args NJPTR at +0x10 -> {s32 n; u32 v[n]}, as chests.py reads `treasure`).
`fldKmapRevealAtPlayer` sets bit `v[15] + 16*row + col` (row, col clamped to 0..15) of gGameFlags as the player
walks; `fldKmapRevealApply` uncovers the texture tile per set bit.  So each record owns bits
[v[15], v[15] + 256).  A map with several floors has several records (Mt. Kazai a121b: six).  Checked: a walk
on the Valuan battleship set 21429-21431 = a101b's block 21184 + 245..247; an end-game save has
3,541 of its 3,629 set bits in 3072..23039 inside these blocks.

The towns' records all point at 24000: past every bit any save sets (no fog in towns -- their bits are never
written in practice; 24000 lies in the unused tail).  What this does not prove: which floor of a multi-record
map is which (listed in file order as floor 0, 1, ...); the 88 bits 3170-3257 that end-game save sets are in
no block (something else).  Needs the decompressed disc mirror (`aklz.py unpack`).
"""
import argparse
import collections
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chests  # noqa: E402
import paths  # noqa: E402

ROOT = chests.ROOT
OUT = paths.made("minimaps.tsv")
FIELD = os.path.join(chests.DECOMP, "field")
FILE_RE = re.compile(r"a(\d{3})([a-z])\.mld$")
TILES = 256
TOWN_BASE = 24000


def scan():
    """base bit -> [(map, floor index in its file)] for every kmap record."""
    out = collections.defaultdict(list)
    for fn in sorted(os.listdir(FIELD)):
        if not FILE_RE.match(fn):
            continue
        b = open(os.path.join(FIELD, fn), "rb").read()
        p, floor = 0, 0
        while True:
            p = b.find(b"kmap\0", p)
            if p < 0:
                break
            r, p = p - 0x24, p + 1
            if r < 0 or r % 4:
                continue
            a = struct.unpack_from(">I", b, r + 0x10)[0]
            if a + 0x44 > len(b):
                continue
            n = struct.unpack_from(">i", b, a)[0]
            if not 16 <= n <= 64:            # KPRM(p, 15) needs n > 15
                continue
            base = struct.unpack_from(">i", b, a + 4 + 15 * 4)[0]
            out[base].append((fn[:-4], floor))
            floor += 1
    return out


def build_rows():
    exact, first = chests.stage_names(chests.Dol(chests.DOL))
    rows = []
    for base, users in sorted(scan().items()):
        maps = sorted({m for m, _ in users})
        stages = list(dict.fromkeys(int(m[1:4]) for m in maps))
        floors = sorted({f for _, f in users})
        town = base == TOWN_BASE
        rows.append({
            "base": base, "last": base + TILES - 1,
            "kind": "town (no fog: bits unused)" if town else "minimap" if len(stages) == 1 else "minimap (shared)",
            "maps": " ".join(maps), "floor": " ".join(str(f) for f in floors),
            "area": "towns" if town else " / ".join(chests.STAGE_EN.get(st, "stage %d" % st) for st in stages),
            "area_jp": "" if town else " / ".join(exact.get((int(m[1:4]), m[4])) or first.get(int(m[1:4]), "") for m in maps),
        })
    return rows


COLS = ["base", "last", "kind", "maps", "floor", "area", "area_jp"]


def render(rows):
    return "\n".join(["\t".join(COLS)] + ["\t".join(str(r[c]) for c in COLS) for r in rows]) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    text = render(build_rows())
    if a.check:
        old = open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else ""
        print("up to date" if old == text else "STALE: %s differs" % OUT)
        return 0 if old == text else 1
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(text)
    print("%s: %d blocks" % (os.path.relpath(OUT, ROOT), text.count("\n") - 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
