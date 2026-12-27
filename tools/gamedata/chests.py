#!/usr/bin/env python3
"""Every treasure chest: number, story flag, contents, area and position.

    tools/gamedata/chests.py            # -> tables/chests.tsv
    tools/gamedata/chests.py --check    # regenerate in memory and diff against the file

Three sources, joined on the chest number:

  - **flag**: `fldAct_treasure` (src/game/field/actor/fld_act_treasure.c) shows a chest opened when gGameFlags bit
    `0x800 + n` is set, n = word 8 of the chest's placement args (`FldObjRec.args->e[8]`, n < 0x180).
  - **contents**: `scptTreasureFlag` (src/game/script/scpteve.c) gives `TreasureKind[n]` =
    {s32 item, s32 count} from the table at `scptHakkenTextPool + 0x3A0` (0x802D59E8): item < 0x200 is a global
    item id, otherwise the chest holds `count` gold.  119 entries (0..118); entry 119 is string data.
  - **where**: the field files' placement records (`FldObjRec`, 0x68 bytes, include/game/field/object/fld_obj.h) with
    class name "treasure" at +0x24; +0x10 is the args NJPTR (a file offset in the decompressed `.mld`),
    +0x44 the position.  File `field/aNNNx.mld` = stage NNN, variant x; the stage name comes from the debug
    stage-select table `fldStageNames` (0x802E4780, {s16 stage, s8 letter, char* sjis_name}).

What it does not prove: the English area names are a hand translation of the debug table (STAGE_EN below,
'?' where unsure); a chest placed in several variants of one stage (a002a/b/c) is one chest -- the
variants are the same map at different story points; a chest number placed in an unrelated stage too
(chest 0 also in a019b) is listed under `also` and not explained; when several stages carry one number,
`pick_stage` chooses by the neighbouring numbers (a heuristic: check the `also` column).  Stage 398 is a debug copy of stage 2.
Needs the decompressed disc mirror (`aklz.py unpack`) and the disc's sys/main.dol.
"""
import argparse
import collections
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz  # noqa: E402
import paths  # noqa: E402

ROOT = os.path.abspath(__file__)
while not os.path.exists(os.path.join(ROOT, "viewer", "serve.py")):
    ROOT = os.path.dirname(ROOT)
DECOMP = os.path.join(aklz.DEFAULT_ROOT, "decomp")
DOL = paths.DOL
OUT = paths.made("chests.tsv")

TREASURE_TBL = paths.at(0x802D59E8)      # scptHakkenTextPool + 0x3A0
N_CHESTS = 119
STAGE_TBL, STAGE_N = paths.at(0x802E4780), 0x4F0 // 8
CHEST_FLAG_BASE = 0x800
GOLD_MIN = 0x200

# stage number -> English (hand translation of fldStageNames; the JP name stays in the TSV)
STAGE_EN = {
    2: "Pirate Isle", 4: "Sailors' Island", 5: "Valua Lower City", 8: "Maramba", 10: "Horteka",
    13: "Nasr (Nasrad)", 17: "Crescent Isle (base)", 18: "Esperanza", 19: "Yafutoma", 28: "Great Silver Temple?",
    34: "Delphinus", 35: "Delphinus?", 101: "Valuan Battleship", 103: "Shrine Island", 106: "Catacombs / execution grounds",
    109: "Temple of Pyrynn", 111: "Moonstone Mine", 112: "Rixis (ancient city)?", 115: "Daccat's Island",
    116: "Grand Fortress", 121: "Mt. Kazai", 122: "Sargasso", 123: "Glacia", 125: "Yellow Moon Temple?",
    126: "Dangral Island", 130: "Galcian's flagship", 131: "Soltis (final dungeon)", 398: "debug copy of Pirate Isle",
}


class Dol:
    def __init__(self, path):
        self.b = open(path, "rb").read()
        self.secs = list(zip(*(struct.unpack_from(">18I", self.b, o) for o in (0, 0x48, 0x90))))

    def read(self, va, n):
        for off, addr, size in self.secs:
            if addr <= va < addr + size:
                return self.b[off + va - addr: off + va - addr + n]
        raise KeyError(hex(va))

    def sjis(self, va):
        raw = self.read(va, 96)
        return raw[:raw.index(b"\0")].decode("cp932", "replace")


def item_namer():
    import saveedit
    return saveedit.item_name


def contents(dol):
    out = []
    for n in range(N_CHESTS):
        item, cnt = struct.unpack(">ii", dol.read(TREASURE_TBL + 8 * n, 8))
        out.append((item, cnt))
    return out


def stage_names(dol):
    """(stage, letter) -> JP name, and stage -> the first JP name listed for it."""
    exact, first = {}, {}
    for k in range(STAGE_N):
        st, le, _, p = struct.unpack(">hbBI", dol.read(STAGE_TBL + 8 * k, 8))
        name = dol.sjis(p) if p else ""
        exact[(st, chr(le))] = name
        first.setdefault(st, name)
    return exact, first


FILE_RE = re.compile(r"a(\d{3})([a-z])")


def scan_disc():
    """chest number -> [(file, stage, letter, obj id, x, y, z)] from every 'treasure' placement record."""
    hits = collections.defaultdict(list)
    fdir = os.path.join(DECOMP, "field")
    for fn in sorted(os.listdir(fdir)):
        m = FILE_RE.match(fn)
        if not m:
            continue
        b = open(os.path.join(fdir, fn), "rb").read()
        p = 0
        while True:
            p = b.find(b"treasure\0", p)
            if p < 0:
                break
            r, p = p - 0x24, p + 1
            if r < 0:
                continue
            a = struct.unpack_from(">I", b, r + 0x10)[0]
            if a + 40 > len(b):
                continue
            n_args = struct.unpack_from(">i", b, a)[0]
            if not 9 <= n_args <= 64:
                continue
            num = struct.unpack_from(">i", b, a + 4 + 8 * 4)[0]
            oid = struct.unpack_from(">i", b, r + 4)[0]
            x, y, z = struct.unpack_from(">3f", b, r + 0x44)
            hits[num].append((fn, int(m.group(1)), m.group(2), oid, x, y, z))
    return hits


def pick_stage(n, stages):
    """The chest's own stage.  Chests are numbered area by area, so when one number is placed in several stages
    (a reused placement: chest 50 in Nasr 013f and Pyrynn 109c) the stage shared with a neighbouring number
    wins; otherwise the first in file order."""
    cand = stages[n]
    if len(cand) <= 1:
        return cand[0] if cand else None
    for d in range(1, 6):
        for m in (n - d, n + d):
            if 0 <= m < N_CHESTS and len(stages[m]) == 1 and stages[m][0] in cand:
                return stages[m][0]
    return cand[0]


def build_rows():
    dol = Dol(DOL)
    name = item_namer()
    exact, first = stage_names(dol)
    hits = scan_disc()
    stages = {n: [s for s in dict.fromkeys(h[1] for h in hits.get(n, [])) if s != 398] for n in range(N_CHESTS)}
    rows = []
    for n, (item, cnt) in enumerate(contents(dol)):
        hs = hits.get(n, [])
        by_stage = collections.OrderedDict()
        for h in hs:
            by_stage.setdefault(h[1], []).append(h)
        main_st = pick_stage(n, stages)
        if main_st is None and by_stage:
            main_st = next(iter(by_stage))
        main = by_stage.get(main_st, [])
        also = [s for s in by_stage if s not in (main_st, 398)]
        h0 = main[0] if main else None
        letters = "".join(sorted({h[2] for h in main}))
        if item < GOLD_MIN:
            what, iid = re.sub(r" \[\d+\]$", "", name(item)), str(item)
        else:
            what, iid = "Gold", ""
        rows.append({
            "chest": n, "flag": CHEST_FLAG_BASE + n, "contents": "%s x%d" % (what, cnt) if what != "Gold" else "%d gold" % cnt,
            "item_id": iid, "count": cnt,
            "area": STAGE_EN.get(main_st, "?") if main_st is not None else "(not placed)",
            "stage": "%03d" % main_st if main_st is not None else "", "variants": letters,
            "area_jp": exact.get((main_st, h0[2]), first.get(main_st, "")) if h0 else "",
            "x": "%.0f" % h0[4] if h0 else "", "y": "%.0f" % h0[5] if h0 else "", "z": "%.0f" % h0[6] if h0 else "",
            "obj_id": h0[3] if h0 else "",
            "also": " ".join("a%03d%s" % (s, "".join(sorted({h[2] for h in by_stage[s]}))) for s in also),
        })
    return rows


COLS = ["chest", "flag", "contents", "item_id", "count", "area", "stage", "variants", "area_jp", "x", "y", "z", "obj_id", "also"]


def render(rows):
    lines = ["\t".join(COLS)]
    for r in rows:
        lines.append("\t".join(str(r[c]) for c in COLS))
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="diff against tables/chests.tsv, write nothing")
    a = ap.parse_args(argv)
    text = render(build_rows())
    if a.check:
        old = open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else ""
        print("chests.tsv: %s" % ("up to date" if old == text else "STALE (re-run without --check)"))
        return 0 if old == text else 1
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(text)
    print("wrote %s (%d chests)" % (os.path.relpath(OUT, ROOT), text.count("\n") - 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
