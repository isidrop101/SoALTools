#!/usr/bin/env python3
"""Collectibles other than chests: discoveries, Moonfish, Chams, crew -- each one's flag, name and where it is.

    tools/gamedata/collectibles.py            # -> tables/discoveries.tsv, moonfish.tsv, chams.tsv, crew.tsv
    tools/gamedata/collectibles.py --check    # regenerate in memory and diff against the files

(Chests: tools/gamedata/chests.py.)  Every flag here comes from code, the numbers from the DOL / disc:

  - **Discoveries** (scptGetHakken, src/game/script/scpteve.c): finding discovery `i` sets flag
    `0xB54 + i` (2900 + i); the code counts flags 0xB54..0xB54+0x57 (88) into event byte 0x33.  When the
    story is already past the discovery's `point` (StoryProgress, the table at scptHakkenTextPool + 0x2F8) it also
    sets `0xBAE + i` (2990 + i): found late.  Names: `hakkenRecs` (0x802ED258, 0x28-byte records:
    {char* list_name, char* name, char* subtitle, u16 point, ...}); record 88 is a dummy.
  - **Moonfish** (fldAct_moonfish, src/game/field/actor/fld_act_moonfish.c): a `moonfish` placement record per
    spot; catching it sets the absolute flag at its args + 0x3C (`MfParam.flag`).  Map, position from the
    record (as chests.py).  One fish can be placed in several variants of a map (a002a/b/c): one row each map.
  - **Chams** (scptChamGet, opcode 233, src/game/script/scpteve.c): `233 <kind> <n>` sets flag
    `0xA00 + n` (2560 + n) and gives item kind 0 = 0x121 Abirik Cham, 1 = 0x103 Cham, 2 = 0x122 Chom.
    Rows = every constant call site in the game's scripts (debug ME*.sct skipped).
  - **Crew** (crewJoin, src/game/party/crew_flags.c): 22 members n = 0..0x15; joining sets
    `0x40F + n` (1039 + n, "has joined") and, unless the pair partner `n ^ 1` is active, `0x425 + n`
    (1061 + n, "active": one member per post).  Names: `gCrewTable` (0x802D8E64, 0x24-byte records, name at
    +0); post names: the string run at 0x802E98A0 (Helmsman, Engineer ... Delegate), post k = members 2k, 2k+1
    (Merida's script: "joined your crew as a [Jester.]" = post 9 = Pow / Merida).  Hiring Pow
    sets 1057 + 1079 = #18.

What this does not prove: Cham numbers with no script call site (0, 3, 29, 31-33) -- given another way or
unused; the discovery records' other fields (rewards / prices?) are not decoded; the English area names are
the hand map in chests.STAGE_EN / scriptflags.area_name.
"""
import argparse
import collections
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chests  # noqa: E402
import datatab  # noqa: E402
import paths  # noqa: E402
import sot  # noqa: E402
import scriptflags as SF  # noqa: E402
import sctdis  # noqa: E402

ROOT = chests.ROOT
OUT = {k: paths.made(k + ".tsv") for k in ("discoveries", "moonfish", "chams", "crew")}
FIELD = os.path.join(chests.DECOMP, "field")
FILE_RE = re.compile(r"a(\d{3})([a-z])\.mld$")

HAKKEN_RECS, HAKKEN_N, HAKKEN_STRIDE = 0x802ED258, 88, 0x28
DISC_FLAG, DISC_LATE = 0xB54, 0xBAE
CHAM_FLAG, OP_CHAM = 0xA00, 233
CHAM_ITEMS = {0: 0x121, 1: 0x103, 2: 0x122}
CREW_N = 22
CREW_JOINED, CREW_ACTIVE = 0x40F, 0x425
CREW_POSTS = 0x802E98A0     # 11 NUL-terminated post names in a row, post k = crew 2k and 2k+1 ("Helmsman" ...)


def crew(dol):
    if paths.VERSION == paths.EUROPE:
        posts = sot.strings("STACMD_CREWJOB")
    else:
        posts = [paths.text(dol.read(paths.at(CREW_POSTS) + 9 * k, 9).split(b"\0")[0]) for k in range(CREW_N // 2)]
    names = datatab.names("crew")
    rows = []
    for n in range(CREW_N):
        rows.append({"number": n, "name": names[n], "post": posts[n // 2], "joined_flag": CREW_JOINED + n,
                     "active_flag": CREW_ACTIVE + n, "post_partner": n ^ 1})
    for r in rows:
        r["post_partner"] = rows[r["post_partner"]]["name"]
    return rows


def discoveries(dol):
    rows = []
    english = datatab.american("discoveries", "name")
    for i in range(HAKKEN_N):
        r = dol.read(paths.at(HAKKEN_RECS) + i * HAKKEN_STRIDE, HAKKEN_STRIDE)
        _p0, p1, p2 = struct.unpack(">3I", r[:12])
        point = struct.unpack(">H", r[12:14])[0]
        if paths.VERSION == paths.EUROPE:
            name, subtitle = sot.strings("guildDataTbl")[3 * i + 1:3 * i + 3]
        else:
            name, subtitle = dol.sjis(p1), dol.sjis(p2)
        rows.append({"index": i, "flag": DISC_FLAG + i, "late_flag": DISC_LATE + i, "name": datatab.both(name.strip(), english.get(i)),
                     "subtitle": subtitle.strip(), "deadline": point})
    return rows


def moonfish():
    rows = []
    for fn in sorted(os.listdir(FIELD)):
        m = FILE_RE.match(fn)
        if not m:
            continue
        b = open(os.path.join(FIELD, fn), "rb").read()
        p = 0
        while True:
            p = b.find(b"moonfish\0", p)
            if p < 0:
                break
            r, p = p - 0x24, p + 1
            if r < 0 or r % 4:
                continue
            a = struct.unpack_from(">I", b, r + 0x10)[0]
            if a + 0x40 > len(b):
                continue
            flag = struct.unpack_from(">I", b, a + 0x3C)[0]
            x, y, z = struct.unpack_from(">3f", b, r + 0x44)
            st = int(m.group(1))
            rows.append({"flag": flag, "map": fn[:-4], "area": SF.area_name(st, m.group(2)),
                         "x": round(x), "y": round(y), "z": round(z)})
    rows.sort(key=lambda r: (r["flag"], r["map"]))
    return rows


def chams(names):
    """every decoded 233 ChamGet (sctdis) with two constant operands: kind, number -> flag 0xA00 + number."""
    rows = []
    for nm in sctdis.all_names():
        d = sctdis.load(nm)
        if d["debug"] or not any(r["op"] == OP_CHAM for lab in d["labels"] for r in lab["insns"]):
            continue
        dec, sc = sctdis.get_script(nm), SF.Script(nm)
        for i in sorted(dec.insns):
            ins = dec.insns[i]
            if ins.op != OP_CHAM:
                continue
            ex = [a[1] for a in ins.args if a[0] == "E"]
            kind, num = ex[0].const(), ex[1].const()
            if kind is None or num is None:
                continue
            item = CHAM_ITEMS.get(kind, -1)
            rows.append({"number": num, "flag": CHAM_FLAG + num, "item": names.get(item, "?"), "item_id": item,
                         "script": sc.base, "scene": sc.scene_at(ins.off + (4 if ins.chain else 0)),
                         "area": SF.area_name(sc.stage, sc.letter)})
    rows.sort(key=lambda r: (r["number"], r["script"]))
    return rows


COLS = {"discoveries": ["index", "flag", "late_flag", "name", "subtitle", "deadline"],
        "moonfish": ["flag", "map", "area", "x", "y", "z"],
        "chams": ["number", "flag", "item", "item_id", "script", "scene", "area"],
        "crew": ["number", "name", "post", "joined_flag", "active_flag", "post_partner"]}


def build():
    dol = chests.Dol(chests.DOL)
    SF.load_stages()
    import saveedit
    names = saveedit.item_names()
    return {"discoveries": discoveries(dol), "moonfish": moonfish(), "chams": chams(names), "crew": crew(dol)}


def render(kind, rows):
    return "\n".join(["\t".join(COLS[kind])] + ["\t".join(str(r[c]) for c in COLS[kind]) for r in rows]) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    stale = []
    for kind, rows in build().items():
        text, path = render(kind, rows), OUT[kind]
        if a.check:
            old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
            if old != text:
                stale.append(path)
            continue
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print("%s: %d rows" % (os.path.relpath(path, ROOT), len(rows)))
    if a.check:
        print("STALE: " + " ".join(os.path.relpath(p, ROOT) for p in stale) if stale else "up to date")
        return 1 if stale else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
