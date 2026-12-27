#!/usr/bin/env python3
"""guide: a walkthrough of the game as data -- Main story by area, Side quests by quest, step by step, and for
every step the flags it sets (from the decoded field scripts), the chests, forced battles, items, party changes,
save points and map changes it involves.

    python3 tools/gamedata/guide.py build         # names/guide.tsv + sctdis + chests.tsv -> tables/guide.json
    python3 tools/gamedata/guide.py               # print it (one area / quest after another)
    python3 tools/gamedata/guide.py free          # per area: what its scripts can set that no step claims yet
    python3 tools/gamedata/guide.py world         # the discoveries: deadline milestone, position, `after`

names/guide.tsv (hand-kept: the steps are hand-written, the flags are the tool's), one row per step, in play order:
    section    main | side
    group      the area ("Valuan Battleship") or the side quest ("Moonfish") the step belongs to
    step       short unique id (vb03)
    title      what happens, in walkthrough words
    maps       the maps it happens on: a101b a101c (the scripts are me101b me101c)
    refs       the script blocks that are the step, space-separated: `a04` (an event: the label me101ba04 / eve_a04 /
               A04*), `M04101` (an object's handler: A button 3000-4999, touch 6000-6999), `loop`, or `me101c:a05` for
               another map's script; `flag:1557` / `event:0x05` claims one write wherever the step's maps make it
               (for a write inside a big block such as `loop`).  The block's callees (GOSUB / Goto / Switch targets in the same script) are
               followed, so a step gets everything its block actually runs.
    checkpoint optional: a tables/walkthrough.json checkpoint id -- the world-flag state to copy onto a save there
    note       free text (walkthrough notes, a choice, what is missable ...)

What the build adds per step (sctdis, decoded instructions only): flag / event-byte writes with their condition and
the block's trigger; chests (scptTREASURE + tables/chests.tsv obj_id), forced battles (scptEncountForce), items
(scptAddItem), party joins, save screens, warps.  Per area: every write its maps' scripts can make, marked with the
step that claims it or as unclaimed.  The world map (a099*) is sailed in
every area: a step can use its blocks, but its whole content is listed only under a group named "World map ...".  Noise (the cutscene bracket and the
camera-busy bit) is dropped; per-map scratch bits are kept but tagged `scratch`.

The world map: every discovery (its `after` = the `during` part of its found flag in names/flags.tsv, edited in the
viewer's bits page; names/guide_world.tsv holds per-discovery notes): from tables/discoveries.tsv with its handler M045NN in me099a (the handlers are the same
in every world-map variant and carry no story condition: reachability is geography and ship upgrades, hence the hand-written
`after`), its position (GetHakken x, altitude, z), what else the handler sets / gives, and its deadline -- the game's
own milestone (StoryProgress, 20 entries {progress, story flag} at 0x802D5940): found after that milestone = "late".

What it does not prove: "a step sets X" means the step's blocks contain the write -- under its condition, which may
be false on a given play (an `If` branch, a switch case).  A block reached from several places (a shared subroutine)
is credited to every step that lists a caller of it.  Conditions are the block's own, not its callers'.
"""
import csv
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import saveedit as SE  # noqa: E402
import saveedit_map as M  # noqa: E402
import sctdis as D  # noqa: E402
import paths  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
SKELETON = os.path.join(ROOT, "names", "guide.tsv")
OUT = paths.made("guide.json")
NOISE_FLAGS = {1024, 1087, 1089, 1094}            # cutscene bracket + camera busy: in every script
SHARED_MAP = re.compile(r"^a099")                   # the world map: every area sails it; it is its own group, not theirs
CAT_OF_BLOCK = {"story": "story", "places": "places", "world": "world", "worldgrid": "world", "chests": "collect",
                "collectible": "collect", "system": "system", "scratch": "scratch", "minimap": "minimap",
                "unknown": "other", "unused": "other"}


def block_group(i):
    for b in M.FLAG_BLOCKS:
        if int(b["lo"]) <= i <= int(b["hi"]):
            return b["group"]
    return "unknown"


def cat_of(kind, i):
    if kind == "event":
        return "story" if M.EVENT_INFO.get(i, {}).get("category") == "story" else "events"
    return CAT_OF_BLOCK.get(block_group(i), "other")


def script_of(map_id):
    return "me" + map_id[1:]


def load_skeleton(path=SKELETON):
    with open(path, encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f, delimiter="\t") if (r.get("step") or "").strip()]
    seen = set()
    for r in rows:
        if r["section"] not in ("main", "side"):
            raise ValueError("%s: step %s: section %r (main|side)" % (path, r["step"], r["section"]))
        if r["step"] in seen:
            raise ValueError("%s: step %s twice" % (path, r["step"]))
        seen.add(r["step"])
        r["maps"] = (r.get("maps") or "").split()
        r["refs"] = (r.get("refs") or "").split()
    return rows


_CHESTS = None


def chest_of(stage, obj):
    """tables/chests.tsv row for the chest object `obj` on stage `stage`, or None."""
    global _CHESTS
    if _CHESTS is None:
        _CHESTS = {}
        for c in M.CHESTS:
            try:
                _CHESTS[(int(c["stage"]), int(c["obj_id"]))] = c
            except (KeyError, ValueError):
                pass
    return _CHESTS.get((stage, obj))


class Script:
    """One decoded script with label lookup by name / offset and callee expansion."""

    def __init__(self, name):
        self.name = name
        self.d = D.load(name)
        self.labels = self.d["labels"]
        self.by_name = {L["name"]: L for L in self.labels}
        self.starts = sorted((L["offset"], L["name"]) for L in self.labels)
        m = re.match(r"me(\d{3})([a-z])", name)
        self.stage = int(m.group(1)) if m else None

    def label_at(self, off):
        lo, hi, best = 0, len(self.starts) - 1, None
        while lo <= hi:
            mid = (lo + hi) // 2
            if self.starts[mid][0] <= off:
                best, lo = self.starts[mid][1], mid + 1
            else:
                hi = mid - 1
        return best

    def resolve(self, ref):
        """A ref (`a04`, `M04101`, `loop`) -> label names in this script."""
        if ref in self.by_name:
            return [ref]
        m = re.match(r"^([a-l])(\d{2})$", ref, re.I)
        if m:
            ev = (m.group(1) + m.group(2)).lower()
            pat = re.compile(r"^(%s%s|eve_%s|%s\w*)$" % (self.name, ev, ev, ev.upper()), re.I)
            hits = [L["name"] for L in self.labels if pat.match(L["name"])]
            if hits:
                return hits
        raise ValueError("%s: no label for ref %r" % (self.name, ref))

    def expand(self, names):
        """names + every label their instructions branch / call into (same script), transitively."""
        todo, done = list(names), []
        while todo:
            n = todo.pop()
            if n in done or n not in self.by_name:
                continue
            done.append(n)
            for i in self.by_name[n]["insns"]:
                for _how, off in i.get("targets", []):
                    t = self.label_at(off)
                    if t and t not in done:
                        todo.append(t)
        return done


def facts(sc, names):
    """Everything the labels `names` of script `sc` do that a walkthrough cares about."""
    out = {"writes": [], "chests": [], "battles": [], "items": [], "party": [], "saves": [], "warps": []}
    for n in names:
        L = sc.by_name[n]
        for i in L["insns"]:
            base = {"script": sc.name, "label": n, "trigger": L["trigger"], "cond": i.get("cond", ""), "off": i["off"]}
            for w in i.get("writes", []):
                kind, ident, action = w[0], w[1], w[2]
                if ident is None:
                    continue                                # computed (TREASURE: handled as a chest below)
                if kind == "flag" and ident in NOISE_FLAGS:
                    continue
                out["writes"].append(dict(base, kind=kind, id=ident, action=action,
                                          value=w[3] if kind == "event" and len(w) > 3 else "",
                                          cat=cat_of(kind, ident), by=i["name"] if i["op"] not in (5, 17, 18, 19) else ""))
            name, text = i["name"], i["text"]
            if name == "scptTREASURE":
                m = re.search(r"(\d+)", text)
                c = chest_of(sc.stage, int(m.group(1))) if m and sc.stage is not None else None
                if c and not any(x["flag"] == int(c["flag"]) for x in out["chests"]):
                    out["chests"].append(dict(base, flag=int(c["flag"]), chest=int(c["chest"]), contents=c["contents"],
                                              obj=int(c["obj_id"])))
            elif name == "scptEncountForce":
                out["battles"].append(dict(base, text=text))
            elif name == "scptAddItem":
                m = re.search(r"(-?\d+)", text)
                out["items"].append(dict(base, item=SE.item_name(int(m.group(1))) if m else text))
            elif name in ("scptPartyJoin", "scptPartyLeave", "scptPartyOut", "scptPartyIn"):
                m = re.search(r"(-?\d+)", text)
                who = M.CHARA_NAMES[int(m.group(1))] if m and 0 <= int(m.group(1)) < len(M.CHARA_NAMES) else text
                out["party"].append(dict(base, text="%s %s" % (name.replace("scptParty", "").lower(), who)))
            elif name == "scptSaveScreenOpen":
                out["saves"].append(base)
            elif "Warp" in name and i.get("chain"):
                out["warps"].append(dict(base, to=str(i["chain"])))
            elif name == "scptWarp":
                m = re.search(r'"([^"]+)"', text)
                out["warps"].append(dict(base, to=m.group(1) if m else text))
    return out


def build():
    rows = load_skeleton()
    scripts = {}

    def get(name):
        if name not in scripts:
            scripts[name] = Script(name)
        return scripts[name]

    sections = {"main": [], "side": []}
    groups = {}
    claimed = {}                                       # (script, label) -> [step ids]
    for r in rows:
        key = (r["section"], r["group"])
        if key not in groups:
            groups[key] = {"name": r["group"], "section": r["section"], "maps": [], "steps": []}
            sections[r["section"]].append(groups[key])
        g = groups[key]
        for m in r["maps"]:
            if m not in g["maps"]:
                g["maps"].append(m)
        default = script_of(r["maps"][0]) if r["maps"] else None
        labels, single = [], []
        for ref in r["refs"]:
            if ref.startswith(("flag:", "event:")):          # one write, wherever the step's maps make it
                kind, _, n = ref.partition(":")
                single.append((kind, int(n, 0)))
                continue
            scn, _, lab = ref.rpartition(":")
            sc = get(scn or default)
            for n in sc.expand(sc.resolve(lab)):
                labels.append((sc.name, n))
        f = {"writes": [], "chests": [], "battles": [], "items": [], "party": [], "saves": [], "warps": []}
        for scn in dict.fromkeys(s for s, _ in labels):
            part = facts(get(scn), [n for s, n in labels if s == scn])
            for k in f:
                f[k].extend(part[k])
        for kind, n in single:
            for m in r["maps"]:
                sc = get(script_of(m))
                for w in facts(sc, [L["name"] for L in sc.labels])["writes"]:
                    if w["kind"] == kind and w["id"] == n:
                        f["writes"].append(w)
        for w in f["writes"]:
            claimed.setdefault(("w", w["script"], w["off"], w["kind"], w["id"]), []).append(r["step"])
        for k in ("chests", "battles", "items", "party", "saves", "warps"):
            for x in f[k]:
                claimed.setdefault((k, x["script"], x["off"]), []).append(r["step"])
        g["steps"].append({"id": r["step"], "title": r["title"], "maps": r["maps"], "refs": r["refs"],
                           "labels": ["%s:%s" % x for x in labels], "checkpoint": r.get("checkpoint") or "",
                           "note": r.get("note") or "", **f})
    # per area: everything its maps' scripts can do, claimed or not
    for g in groups.values():
        allf = {"writes": [], "chests": [], "battles": [], "items": [], "party": [], "saves": [], "warps": []}
        for m in g["maps"]:
            if SHARED_MAP.match(m) and not g["name"].lower().startswith("world map"):
                continue
            try:
                sc = get(script_of(m))
            except Exception:
                continue
            part = facts(sc, [L["name"] for L in sc.labels if not L["trigger"].startswith("unreferenced")])
            for k in allf:
                for x in part[k]:
                    key = ("w", x["script"], x["off"], x["kind"], x["id"]) if k == "writes" else (k, x["script"], x["off"])
                    x["steps"] = claimed.get(key, [])
                    allf[k].append(x)
        g["all"] = allf
    return {"sections": [{"id": k, "title": {"main": "Main story", "side": "Side quests"}[k], "groups": v}
                         for k, v in sections.items()],
            "world": world(),
            "milestones": [{"value": v, "flag": f} for v, f in milestones()],
            "source": "names/guide.tsv + names/guide_world.tsv + tools/gamedata/sctdis.py + tables/chests.tsv"}


# ---- the world map: discoveries, placed after the story area that makes them reachable
WORLD_FILE = os.path.join(ROOT, "names", "guide_world.tsv")
MILESTONES_ADDR, MILESTONES_N = paths.at(0x802D5940), 20      # StoryProgress's table (scpteve.c): {s32 value; u32 flag}


def milestones():
    """The game's own story milestones: [(progress value, story flag)] -- StoryProgress returns the value of the
    highest entry whose flag is set; a discovery found when progress > its `point` is 'found late'."""
    import struct
    dol = open(SE.find_dol(), "rb").read()
    offs, addrs, sizes = (struct.unpack_from(">18I", dol, o) for o in (0, 0x48, 0x90))
    for o, a, n in zip(offs, addrs, sizes):
        if a <= MILESTONES_ADDR < a + n:
            b = o + MILESTONES_ADDR - a
            return [struct.unpack_from(">iI", dol, b + 8 * i) for i in range(MILESTONES_N)]
    return []


def _nums(text):
    """The leading numeric operands of a rendered instruction ('scptGetHakken 4502, -2131.03, ...')."""
    out = []
    for part in text.split(" ", 1)[1].split(","):
        part = part.strip()
        try:
            out.append(float(part))
        except ValueError:
            m = re.match(r"^(-?[\d.]+)", part)          # '360.71 - 135': keep the first term
            out.append(float(m.group(1)) if m else None)
    return out


def world():
    """Every discovery: name, the game's deadline milestone, where it is (GetHakken x / altitude / z in me099a's
    handler M045NN), what else its handler sets or gives, the hand-written `after` (names/flags.tsv `during`)
    and the note (names/guide_world.tsv)."""
    hand = {}
    if os.path.exists(WORLD_FILE):
        with open(WORLD_FILE, encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter="\t"):
                hand[int(r["index"])] = r
    sc = Script("me099a")
    out = []
    for d in M.DISCOVERIES:
        i = int(d["index"])
        L = sc.by_name.get("M%05d" % (4500 + i))
        pos, extra = None, {"writes": [], "items": []}
        if L:
            gh = next((x for x in L["insns"] if x["name"] == "scptGetHakken"), None)
            if gh:
                n = _nums(gh["text"])
                pos = {"x": n[1], "alt": n[2], "z": n[3]} if len(n) > 3 else None
            f = facts(sc, sc.expand([L["name"]]))
            extra = {"writes": [w for w in f["writes"] if w["id"] not in (2900 + i, 2990 + i)], "items": f["items"]}
        h = hand.get(i, {})
        info = M.FLAG_INFO.get(int(d["flag"]), {})
        out.append({"index": i, "name": d["name"], "subtitle": d["subtitle"], "flag": int(d["flag"]),
                    "late_flag": int(d["late_flag"]), "deadline": int(d["deadline"]),
                    "handler": L["name"] if L else "", "pos": pos, "after": info.get("during", ""), "note": h.get("note", ""),
                    **extra})
    return {"discoveries": out}


def load(path=None):
    with open(path or paths.table("guide.json"), encoding="utf-8") as f:
        return json.load(f)


def _flagline(w):
    nm = M.flag_label(w["id"]) if w["kind"] == "flag" else M.event_label(w["id"])
    what = ("flag %d" % w["id"]) if w["kind"] == "flag" else ("byte 0x%03X = %s" % (w["id"], w["value"]))
    return "%-6s %-16s %-8s %s%s" % (w["action"], what, w["cat"], nm[:70], ("   when " + w["cond"]) if w["cond"] else "")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else ""
    if cmd == "build":
        g = build()
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(g, f, indent=1, sort_keys=True)
            f.write("\n")
        n = sum(len(gr["steps"]) for s in g["sections"] for gr in s["groups"])
        print("%d steps -> %s" % (n, os.path.relpath(OUT)))
        return 0
    g = load()
    if cmd == "world":
        ms = {m["value"]: m["flag"] for m in g["milestones"]}
        for d in g["world"]["discoveries"]:
            p = d["pos"] or {}
            print("%2d %-24s deadline %2d (flag %4s)  alt %7s  after %-14s %s" % (
                d["index"], d["name"][:24], d["deadline"], ms.get(d["deadline"], "?"),
                "%.0f" % p["alt"] if p.get("alt") is not None else "?", d["after"] or "-", d["note"][:40]))
        return 0
    for s in g["sections"]:
        for gr in s["groups"]:
            print("== %s / %s  (%s)" % (s["title"], gr["name"], " ".join(gr["maps"])))
            if cmd == "free":
                for w in gr["all"]["writes"]:
                    if not w["steps"] and w["cat"] != "scratch":  # noqa: E501
                        print("   unclaimed  %s:%-12s %s" % (w["script"], w["label"], _flagline(w)))
                for c in gr["all"]["chests"]:
                    if not c["steps"]:
                        print("   unclaimed  chest #%d flag %d %s (%s)" % (c["chest"], c["flag"], c["contents"], c["label"]))
                continue
            for st in gr["steps"]:
                print("  [%s] %s%s" % (st["id"], st["title"], ("   (checkpoint %s)" % st["checkpoint"]) if st["checkpoint"] else ""))
                for w in st["writes"]:
                    if w["cat"] != "scratch":
                        print("       " + _flagline(w))
                for c in st["chests"]:
                    print("       chest  #%d flag %d: %s" % (c["chest"], c["flag"], c["contents"]))
                for b in st["battles"]:
                    print("       battle %s" % b["text"])
                for x in st["items"]:
                    print("       item   %s" % x["item"])
                for x in st["party"]:
                    print("       party  %s" % x["text"])
                for x in st["saves"]:
                    print("       SAVE POINT (%s)" % x["label"])
                for x in st["warps"]:
                    print("       -> %s" % x["to"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
