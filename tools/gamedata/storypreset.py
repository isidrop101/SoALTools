#!/usr/bin/env python3
"""Story presets: put a save at the start of story part B..L, the way the developers' debug script does it.

    tools/gamedata/storypreset.py                  # -> tables/story_presets.json (from the disc + tables)
    tools/gamedata/storypreset.py --check          # regenerate in memory, diff against the file
    tools/gamedata/storypreset.py show D           # what part D's preset sets
    tools/gamedata/storypreset.py apply FILE D --out OUT.gci [--add-only] [--debug-items]   # a copy of FILE at part D

**The source** is `field/ME355A.sct`, a debug script left on the disc (upper-case `ME` = debug):
a menu "jump to each part" (各パートに飛びたい) whose choices B, C, next -> D, E, next ... -> L each

  1. GOSUB the part subroutines in order -- `a` (part A's story flags 1-23, the location-arrival array
     1280-1307, Shrine Island 1643-1655, key items 326-331), then `b` (part B's 50-64), `c`, ... -- so
     part D = a + b + c.  Each subroutine is FlagSet / SetBVar (event bytes 0x006/0x007/0x02D/...) /
     AddItem, ending in Return.
  2. set the party with PartyJoin / PartyLeaveNoReturn per character (fldPartyJoin: a never-met member
     gets the default equipment, PartyAddMemberDefaultEquip; flags 0x402+i met, 0x408+i in party),
  3. install the ships in order with ShipInstall (-1 clears; 1 = Little Jack with its default guns,
     0 = adds the Harpoon special, 2 = Delphinus with its defaults (the Harpoon item removed), 3/4 =
     upgrades: id only -- src/game/party/ship_install.c),
  4. Warp to a map script (`me004a.sct` -> area 4, sub 'a').

**Position**: a save load restores the stored position unconditionally (saveDataUnpack), so the preset puts
the player on the target map's first `scptPlPlace(0, x, y, z, ang)` (opcode 77) -- in its `init` label when
there is one there (me099a), else the first in the file, which for the town maps sits in `loop` -- the
spot the map itself uses for an entrance.  Checked against a save made in Esperanza: (-333, -130, 91) vs me018b's
placement (-334.8, -130, 81.8).  The world map (area 99) gets the placement as the SHIP position
too.  Part G's target `me230a` (an event stage) has no placement: (0, 0, 0), the scene places the player.

What this does not prove: that every preset plays (the debug menu ran from a New Game in the developers'
build); that flags the debug script does not set (side quests, discoveries, crew,
chests, world-map bits) are not needed later; ship HP / weapon inventory counts (the install functions' own
inventory side effects beyond the Harpoon are not modelled); the `scptRet` 10 / 1002 / 3000 messages the
menu sends (scene objects, not save state).  `--add-only` keeps every flag already set; the default also
clears story flags 0-599 the preset does not set, so a late save can be moved back.  The debug menu's key
items (part A's subroutine gives all six Moon Stones) are only given with `--debug-items`.  Character levels
are not touched (the debug menu does not level anyone): raise them by hand for a late part.
"""
import argparse
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scriptflags as SF  # noqa: E402
import sctdis  # noqa: E402
import paths  # noqa: E402

ROOT = SF.ROOT
OUT = paths.made("story_presets.json")
DEBUG = "ME355A"
MENUS = ["bc", "de", "fg", "hi", "jk", "l"]              # each: choices 0, 1 = two parts, 2 = next menu
PART_LABELS = list("abcdefghijk") + ["lpart"]             # GOSUB chain order; chain length n -> part PARTS[n]
OP = {"GOTO": 10, "GOSUB": 11, "RETURN": 12, "CHAIN": 0xD, "WAIT": 16, "FLAGSET": 17, "FLAGCLR": 18,
      "ADDITEM": 20, "SETBVAR": 5, "SWITCH": 3, "RET": 41, "WARP": 43, "FADEIN": 60, "PLPLACE": 77,
      "JOIN": 157, "LEAVE": 158, "SHIPINSTALL": 222, "SKIP": 9}
N_STORY = SF.STORY_END
HARPOON = 0x1AE


def _tsv(name):
    with open(paths.table(name), encoding="utf-8") as f:
        head = [h.strip() for h in f.readline().rstrip("\n").split("\t")]
        return [dict(zip(head, (c.strip() for c in ln.rstrip("\n").split("\t")))) for ln in f if ln.strip()]


def _expr(w, i, n):
    ex = sctdis.parse_expr(w, i, n)
    if not ex.ok:
        raise ValueError("no expression at 0x%X" % (i * 4))
    v = ex.const()
    if v is None and len(ex.toks) == 1 and ex.toks[0][0] == "const":
        v = int(ex.toks[0][1])
    return ex.end, v, ex.toks


def part_body(sc, label):
    """flags / events / items one part subroutine sets, in order."""
    w, n = sc.w, len(sc.w)
    i = dict(sc.labels)[label] // 4
    while w[i] != sctdis.END:                          # past the label's `9 1.0 1D` no-op header
        i += 1
    i += 1
    out = {"flags": [], "clear": [], "events": [], "items": []}
    while True:
        t = w[i]
        if t == OP["RETURN"]:
            return out
        if t in (OP["FLAGSET"], OP["FLAGCLR"], OP["ADDITEM"]):
            i, v, _ = _expr(w, i + 1, n)
            out[{OP["FLAGSET"]: "flags", OP["FLAGCLR"]: "clear", OP["ADDITEM"]: "items"}[t]].append(v)
        elif t == OP["SETBVAR"]:
            i, _, toks = _expr(w, i + 1, n)
            out["events"].append((toks[0][1], int(toks[1][1])))
        else:
            raise ValueError("%s %s: unexpected opcode %d at 0x%X" % (sc.name, label, t, i * 4))


def menu_choices(sc, menu):
    """[(chain, joins/leaves, ships, warp)] for choices 0 and 1 of one menu."""
    w, n = sc.w, len(sc.w)
    labels = sorted(sc.labels, key=lambda l: l[1])
    by_off = {o: nm for nm, o in labels}
    lo = dict(labels)[menu] // 4
    i = lo
    while not (w[i] == OP["SWITCH"] and w[i + 1] == 0x50000009):
        i += 1
    count = w[i + 3]
    cases = {w[i + 4 + 2 * k]: (i + 5 + 2 * k) * 4 + w[i + 5 + 2 * k] for k in range(count)}
    out = []
    for case in (0, 1):
        j = cases[case] // 4
        ch = {"chain": [], "party": [], "ships": [], "warp": None}
        while ch["warp"] is None:
            t = w[j]
            if t == OP["GOSUB"]:
                tgt = (j + 1) * 4 + w[j + 1]
                name = by_off.get(tgt)
                ch["chain"].append(name)
                j += 2
            elif t == OP["CHAIN"]:
                j += 1
            elif t in (OP["FADEIN"], OP["WAIT"], OP["RET"]):
                j, _, _ = _expr(w, j + 1, n)
            elif t in (OP["JOIN"], OP["LEAVE"]):
                j, v, _ = _expr(w, j + 1, n)
                ch["party"].append(("join" if t == OP["JOIN"] else "leave", v))
            elif t == OP["SHIPINSTALL"]:
                j, v, _ = _expr(w, j + 1, n)
                ch["ships"].append(v)
            elif t == OP["GOTO"]:                   # a choice that leaves the menu without warping: not a part
                break
            elif t == OP["WARP"]:
                p = (j + 1) * 4 + w[j + 1]
                ch["warp"] = sc.buf[p:sc.buf.index(b"\0", p)].decode("ascii")
            else:
                raise ValueError("%s %s case %d: unexpected opcode %d at 0x%X" % (sc.name, menu, case, t, j * 4))
        if ch["warp"] is not None:
            out.append(ch)
    return out


def placement(script_name):
    """(x, y, z, ang, where) of the first player placement in the map script's init (else anywhere), or None:
    every decoded 77 PlPlace (sctdis), also inside a WWW delayed record, with five constant operands."""
    dec = sctdis.get_script(script_name)
    sc = SF.Script(script_name)
    best = None
    for i in sorted(dec.insns):
        for ins in (dec.insns[i], dec.insns[i].sub):
            if ins is None or ins.op != OP["PLPLACE"]:
                continue
            ex = [a[1] for a in ins.args if a[0] == "E"]
            if len(ex) != 5 or any(len(e.toks) != 1 or e.toks[0][0] != "const" for e in ex):
                continue
            vals = [e.toks[0][1] for e in ex]
            if vals[0] != 0:
                continue
            off = ins.off + (4 if ins.chain else 0)      # the opcode word
            hit = (round(vals[1], 3), round(vals[2], 3), round(vals[3], 3), round(vals[4], 3),
                   "%s %s +0x%X" % (script_name, sc.scene_at(off) or "-", off))
            if sc.scene_at(off) == "init":
                return hit
            best = best or hit
    return best


def build():
    sc = SF.Script(DEBUG)
    bodies = {lab: part_body(sc, lab) for lab in PART_LABELS}
    presets = {}
    for menu in MENUS:
        for ch in menu_choices(sc, menu):
            k = len(ch["chain"])
            if ch["chain"] != PART_LABELS[:k]:
                raise ValueError("%s: chain %s is not a, b, c ... in order" % (menu, ch["chain"]))
            # chain a (A's flags) -> part B ... a..j -> K; the last choice runs a..lpart (12 labels: `lpart`
            # only bumps the event counters into part L, there is no a..k choice) -> L
            part = (SF.PARTS[k] if k < len(PART_LABELS) - 1 else "l").upper()
            flags, clear, events, items = [], [], {}, []
            for lab in ch["chain"]:
                b = bodies[lab]
                flags += [f for f in b["flags"] if f not in flags]
                clear += b["clear"]
                for off, v in b["events"]:
                    events["0x%03X" % off] = v
                items += b["items"]
            m = SF.FILE_RE.search(ch["warp"])
            area, sub = int(m.group(1)), m.group(2).lower()
            pl = placement(ch["warp"])
            presets[part] = {
                "part": part, "debug_menu": menu, "chain": ch["chain"],
                "flags": sorted(flags), "clear": sorted(set(clear)), "events": events, "items": items,
                "party": ch["party"], "ships": ch["ships"],
                "warp": ch["warp"], "area": area, "area_sub": sub, "area_name": SF.area_name(area, sub),
                "pos": list(pl[:3]) if pl else [0.0, 0.0, 0.0], "pos_from": pl[4] if pl else "none (event stage)",
            }
    chars = [{"weapon": int(r["default_weapon"]), "armor": int(r["default_armor"]),
              "accessory": int(r["default_accessory"])} for r in _tsv("party_chars.tsv")]
    ships = []
    for r in _tsv("player_ships.tsv"):
        parts = [int(r["+0x%02X" % o]) << 8 | int(r["+0x%02X" % (o + 1)]) for o in (0x3A, 0x3C, 0x3E)]
        ships.append({"name": r["name"], "hp": int(r["hp"]),
                      "weapons": [_s16(int(r["weapon%d" % k])) for k in range(4)] + [_s16(int(r["special_weapon"]))],
                      "parts": [_s16(p) for p in parts]})
    return {"source": "field/%s.sct (developer debug menu) -- tools/gamedata/storypreset.py" % DEBUG,
            "presets": presets, "chars": chars, "ships": ships}


def _s16(v):
    return v - 0x10000 if v >= 0x8000 else v


def render(data):
    return json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True) + "\n"


def load(path=None):
    with open(path or paths.table("story_presets.json"), encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------- #
# applying a preset to a save: the same assignments `saveedit.py set` takes
# --------------------------------------------------------------------------- #

def assigns(save, part, add_only=False, debug_items=False, data=None):
    """-> (["key=value", ...], [notes]) that put `save` at the start of `part`, emulating the debug menu
    on top of the save's current party / ship / flags.  Keys and value formats are the viewer's."""
    import saveedit_map as M
    data = data or load()
    p = data["presets"][part.upper()]
    out, notes = {}, []
    flags = set(save.flags_set())

    def flag(i, v):
        if (i in flags) != bool(v):
            out["flag.%d" % i] = "1" if v else "0"
        if v:
            flags.add(i)
        else:
            flags.discard(i)

    want = set(p["flags"])
    if not add_only:
        for i in sorted(f for f in flags if f < N_STORY and f not in want):
            flag(i, 0)
    for i in p["flags"]:
        flag(i, 1)
    for i in p["clear"]:
        flag(i, 0)
    for off, v in p["events"].items():
        o = int(off, 16)
        if save.p[M.EVENTS_OFF + o] != v:
            out["event.0x%02X" % o] = str(v)

    inv = dict(save.inv_all(M.BLOCK_CUR))
    def give(gid, n=1):
        inv[gid] = min(99, inv.get(gid, 0) + n)
        out["item.#%d" % gid] = str(inv[gid])

    for gid in p["items"] if debug_items else []:     # the debug menu's six Moon Stones at once: opt-in
        if inv.get(gid, 0) < 1:
            give(gid)

    # party: fldPartyJoin / fldPartyLeaveNoReturn on the save's current roster
    import saveedit as SE
    party_off = SE.fields_by_path()["cur.party0"].off       # four s8 slots, ascending ids, -1 empty
    party = [x for x in (save.get(party_off + k, "b") for k in range(4)) if x >= 0]
    for act, c in p["party"]:
        live, met = (0x408 + c) in flags, (0x402 + c) in flags
        if act == "join" and not live:
            if not met:                                 # PartyAddMemberDefaultEquip
                d = data["chars"][c]
                for slot in ("weapon", "armor", "accessory"):
                    out["%s.%s" % (M.CHARA_NAMES[c], slot)] = "#%d" % d[slot]
                    give(d[slot])
            if len(party) < 4:
                party = sorted(party + [c])
            flag(0x408 + c, 1)
            flag(0x402 + c, 1)
        elif act == "leave" and live:
            party = [x for x in party if x != c]
            flag(0x408 + c, 0)
            flag(0x402 + c, 1)
    for k in range(4):
        v = party[k] if k < len(party) else -1
        if save.get(party_off + k, "b") != v:
            out["cur.party%d" % k] = str(v)

    # ships: shipInstall in order
    sh = {"id": save.get(M.SHIP_BASE, "b"), "weapons": None, "parts": None, "level": save.get(M.SHIP_BASE + 1, "B")}
    for sid in p["ships"]:
        if sid < 0:                                     # shipRecordClear
            sh = {"id": -1, "weapons": [-1] * 5, "parts": [-1] * 3, "level": 0}
        elif sid == 1:                                  # shipInstallNew: level 0 + the record's defaults
            rec = data["ships"][1]
            sh = {"id": 1, "weapons": list(rec["weapons"]), "parts": list(rec["parts"]), "level": 0}
        elif sid == 0:
            sh["id"] = 0
            sh["weapons"] = sh["weapons"] or [-1] * 5
            sh["weapons"][4] = data["ships"][0]["weapons"][4]
            give(sh["weapons"][4])
        elif sid == 2:
            rec = data["ships"][2]
            sh.update(id=2, weapons=list(rec["weapons"]), parts=list(rec["parts"]))
            if inv.get(HARPOON, 0):
                inv[HARPOON] = 0
                out["item.#%d" % HARPOON] = "0"
        else:
            sh["id"] = sid
    if p["ships"]:
        out["ship.id"] = str(sh["id"])
        names = ["weapon0", "weapon1", "weapon2", "weapon3", "special"]
        for k, nm in enumerate(names):
            v = sh["weapons"][k] if sh["weapons"] else -1
            out["ship.%s" % nm] = "#%d" % v if v >= 0 else "-1"
        for k in range(3):
            v = sh["parts"][k] if sh["parts"] else -1
            out["ship.part%d" % k] = "#%d" % v if v >= 0 else "-1"
        out["ship.level"] = str(sh["level"])
        if sh["id"] >= 0:
            out["ship.hp"] = str(data["ships"][sh["id"]]["hp"])

    # location
    out["top.area"] = str(p["area"])
    out["top.area_sub"] = str(ord(p["area_sub"]))
    x, y, z = p["pos"]
    for k, v in zip(("x", "y", "z"), (x, y, z)):
        out["top.pos_%s" % k] = repr(float(v))
        if p["area"] == 99:
            out["top.pos2_%s" % k] = repr(float(v))
    notes.append("part %s: %s -> %s (area %d%s), position %s" % (
        p["part"], " + ".join(p["chain"]), p["area_name"], p["area"], p["area_sub"], p["pos_from"]))
    # drop no-ops against the save (fields equal to the current value)
    return ["%s=%s" % kv for kv in out.items()], notes


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", nargs="?", default="write", choices=["write", "show", "apply"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--add-only", action="store_true")
    ap.add_argument("--debug-items", action="store_true", help="also give the debug menu's key items (all six Moon Stones)")
    a = ap.parse_args(argv)
    if a.cmd == "write":
        text = render(build())
        if a.check:
            old = open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else ""
            print("up to date" if old == text else "STALE: %s differs" % OUT)
            return 0 if old == text else 1
        with open(OUT, "w", encoding="utf-8") as f:
            f.write(text)
        d = json.loads(text)
        for k, p in sorted(d["presets"].items()):
            print("part %s: %2d labels, %3d flags, %d events, party %s, ships %s -> %s (%s) at %s" % (
                k, len(p["chain"]), len(p["flags"]), len(p["events"]),
                [c for act, c in p["party"] if act == "join"], p["ships"], p["warp"], p["area_name"], p["pos_from"]))
        print("%s written" % os.path.relpath(OUT, ROOT))
    elif a.cmd == "show":
        p = load()["presets"][a.args[0].upper()]
        print(json.dumps(p, indent=1, ensure_ascii=False))
    elif a.cmd == "apply":
        import saveedit as SE
        src, part = a.args
        s = SE.Save(open(src, "rb").read(), src)
        lst, notes = assigns(s, part, add_only=a.add_only, debug_items=a.debug_items)
        warn = []
        for kv in lst:
            k, v = kv.split("=", 1)
            SE.apply_set(s, k, v, warn)
        for n in notes + warn:
            print("note:", n)
        if not a.out:
            print("\n".join(lst))
            print("(dry run: give --out to write)")
            return 0
        try:
            SE.prepare_out(src, a.out)
        except SE.SaveError as e:
            sys.exit("error: %s" % e)
        s.write(a.out)
        print("%d assignments -> %s" % (len(lst), a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
