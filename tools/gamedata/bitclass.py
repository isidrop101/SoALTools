#!/usr/bin/env python3
"""Bit classes: what kind of thing every flag bit / event byte is -> tables/bit_classes.tsv (the level viewer colours by it).

    tools/gamedata/bitclass.py --write          # -> tables/bit_classes.tsv (needs the disc mirror: it decodes every script, ~15 s)
    tools/gamedata/bitclass.py --check          # regenerate in memory, diff against the file
    tools/gamedata/bitclass.py flag 2556        # one bit: class, confidence, the rule that fired
    tools/gamedata/bitclass.py event 0xC9
    tools/gamedata/bitclass.py                  # class counts + a sample per class (flags, event bytes)

API: classify(kind, id) -> {"cls", "conf", "why"} (reads the TSV, no decode); CLASSES (legend: id, label, hint);
     table() -> compressed rows for the viewer; build() -> the rows --write stores.

The six classes (ids as stored):
  story        permanent; marks main-story advancement                              (deep blue)
  side         permanent + global, not needed to finish the game: side quests, NPC progress, optional scenes, places seen
  collectible  chests, discoveries, Moonstone Chams, moonfish, crew, fish, map exploration  (green)
  nonperm      not permanent: erased at every map change (per-map scratch)              (orange)
  tempstory    saved, but a script clears it again later (alarm on/off, "cutscene running")   (amber)
  system       system / unknown / unused                                                 (grey)
Confidence: proven (a decompiled function or a hand row at proven/confirmed status), derived (inferred from structure that
holds for every bit it covers), guess (an absence of evidence, or one weak signal).

The C proof of `nonperm`:
    fldLeave (src/game/field/fld_state.c) sets fldLeaving = 1 and calls fldModeTerm (same file), which calls
    scptUnload (src/game/script/scpt_flow.c) whenever a field script is loaded.  scptUnload, `if (fldLeaving != 0)`:
      gGameFlags[0x3A..0x3F] = 0              -> flags 1856-2047 (192 bits: words 58..63)
      gameEventBlock[0x80 + i] = 0, i < 128     -> event bytes 0x80-0xFF (the event block is gameEventBlock)
      gGameFlags[0x20] &= ~2                  -> flag 1025
      gGameFlags[0x21] &= ~0x80000000         -> flag 1087 (script running)
      gGameFlags[0x22] &= ~{1,2,4,0x2000,0x20000,0x80000000} -> flags 1088, 1089, 1090, 1101, 1105, 1119
    (+ the script task state it resets).  fldLeaving is cleared again when the next field starts (fld_state.c, state 9)
    and set by scptWarpReset (opcode 214).  Every map change, sub-map changes included, goes through fldLeave.

Second-level non-permanence (derived): a bit that scripts clear/set unconditionally in the `init` label of two or more maps is
re-initialised at map entry by the scripts themselves (flag 1094 in 88 inits, the world-map handover 1795-1814 ...).

What this does not prove:
  * `side` vs `story` is an approximation.  `story` = inside the story blocks (50 flags per part, flag_blocks.tsv), or tested by a gate
    the main path walks (zones.json playthrough gates + the within-place warp gates) or by the path condition of a script site
    that sets a story flag.  `side` = permanent + global and nothing of the sort tests it.  A door / switch that only gates a
    room inside a main dungeon, or a flag read by code (not by a script), lands in `side` with confidence `guess`.
  * `tempstory` = "a script both sets and clears it"; it does not say that the clear comes later in play order.
  * a hand category in names/flags.tsv is believed (read-only here), except where scptUnload contradicts it (`nonperm`
    wins, the TSV `why` says so) and the bounty override below (bounties are side quests).
  * confidence of a hand row = its status: proven/confirmed -> proven, likely -> derived, candidate -> guess.
"""
import argparse
import bisect
import collections
import csv
import json
import os
import re
import sys
import paths  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
ROOT = os.path.dirname(os.path.dirname(HERE))
OUT = paths.made("bit_classes.tsv")

CLASSES = [
    {"id": "story", "label": "story", "hint": "permanent; marks main-story advancement"},
    {"id": "side", "label": "side", "hint": "permanent + global, not needed to finish the game (side quests, NPC progress, optional scenes)"},
    {"id": "collectible", "label": "collectible", "hint": "chests, discoveries, Chams, moonfish, crew, fish, map exploration"},
    {"id": "nonperm", "label": "non-permanent", "hint": "erased at every map change (scptUnload clears flags 1856-2047, event bytes 0x80-0xFF and a few system bits)"},
    {"id": "tempstory", "label": "temporary story", "hint": "saved, but a script clears it again later (alarm, cutscene running, control handed back)"},
    {"id": "system", "label": "system / unknown", "hint": "system state, unused bits, bits nothing touches"},
]
CLS_IDS = [c["id"] for c in CLASSES]
CONFS = ("proven", "derived", "guess")

N_FLAGS = 27328                  # the id space names/flag_blocks.tsv covers (0-27327)
N_EVENTS = 0x120

# ---- the C proof (scptUnload), see the docstring
UNLOAD_FLAG_RANGE = (1856, 2047)
UNLOAD_FLAGS = {1025: "gGameFlags[0x20] &= ~2", 1087: "gGameFlags[0x21] &= ~0x80000000", 1088: "gGameFlags[0x22] &= ~1",
                1089: "gGameFlags[0x22] &= ~2", 1090: "gGameFlags[0x22] &= ~4", 1101: "gGameFlags[0x22] &= ~0x2000",
                1105: "gGameFlags[0x22] &= ~0x20000", 1119: "gGameFlags[0x22] &= ~0x80000000"}
UNLOAD_EVENT_RANGE = (0x80, 0xFF)
C_PROOF = "scptUnload (scpt_flow.c) runs on every field exit (fldLeave -> fldModeTerm) and zeroes "

# hand categories (names/flags.tsv) -> class; None = no class of its own, keep going down the rules
HAND_CLASS = {"story": "story", "chest": "collectible", "party": "story", "system": "system", "scene": "tempstory",
              "area-local": "nonperm", "location": None, "world map": None, "minimap": "collectible"}
# explicit choices, ahead of the hand row
BOUNTY_EVENTS = range(0x64, 0x6D)               # Wanted List: ev 0x64-0x6B the 8 bounties, 0x6C = bounties paid out
FISH_EVENTS = range(0x4E, 0x56)                 # fish count 0x4E-0x51 + total value 0x52-0x55 (the Hamachou Hermit, proven)
SIDE_THREADS = {"Piastol", "Bounties", "Hamachou Hermit", "World map"}
COLLECT_THREADS = {"Chams", "Moonfish", "Crew"}

# a story event label: a09, c19, k22, or with the script prefix me004ab05 (event ids are <part letter><2 digits>; a00 = New Game setup)
STORY_LABEL = re.compile(r"^(me\d{3}[a-z])?[a-l](?!00)\d\d($|_)")
SETUP_LABEL = re.compile(r"^(me\d{3}[a-z])?a00($|_)")             # a00 = the New Game setup event
SIDE_LABEL = re.compile(r"^(me\d{3}[a-z])?[qQ]\d\d")             # a side-quest event: q17, Q21_end
FLAG_RE = re.compile(r"flag\[(\d+)\]")
EV_RE = re.compile(r"ev\[0x([0-9A-Fa-f]+)\]")


# --------------------------------------------------------------------------- #
# facts

def _tsv(path):
    with open(path, encoding="utf-8") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def _hand_conf(status):
    return {"proven": "proven", "confirmed": "proven", "likely": "derived"}.get(status, "guess")


def _share(sets, pat):
    """fraction of the set / write sites [(file, label, event)] whose label (or event id) matches `pat`"""
    return sum(1 for _, lb, ev in sets if pat.match(lb) or pat.match(ev or "")) / len(sets) if sets else 0.0


def _fmt(kind, i):
    return "ev 0x%02X" % i if kind == "event" else str(i)


class Facts:
    """Everything the rules read.  Built once by build(); the viewer never builds it (it reads the TSV)."""

    def __init__(self):
        import saveedit_map as M
        self.M = M
        self.sf = {}
        for r in _tsv(paths.table("script_flags.tsv")):
            k = ("event" if r["kind"] == "event" else "flag", int(r["id"], 0))
            self.sf[k] = {"n_set": int(r["n_set"] or 0), "n_clear": int(r["n_clear"] or 0), "n_test": int(r["n_test"] or 0),
                          "part": r["part"], "zone": r["zone"], "areas": r["areas"], "set_in": r["set_in"].split()}
        self.blocks = []
        for b in _tsv(os.path.join(ROOT, "names", "flag_blocks.tsv")):
            self.blocks.append((int(b["lo"]), int(b["hi"]), b))
        self.side_parts = {r["name"] for r in _tsv(os.path.join(ROOT, "names", "parts.tsv")) if r["kind"] == "side"}
        self.mp = {}                   # ("flag"|"event", id) -> why it is on the main path
        self.init_reset = {}           # (kind, id) -> number of scripts whose `init` sets/clears it unconditionally
        self.setters = collections.defaultdict(list)    # (kind, id) -> [(file, label, event)] of non-debug set/write sites
        self._main_path()
        self._decode()

    def block(self, i):
        for lo, hi, b in self.blocks:
            if lo <= i <= hi:
                return b
        return None

    # -- main-path evidence from zones.json (playthrough gates + within-place warp gates)
    def _main_path(self):
        d = json.load(open(paths.table("zones.json"), encoding="utf-8"))
        for p in d["playthrough"]:
            why = "playthrough gate of %s (part %s)" % (p["zone"], p["part"])
            for f in p["gate"]["flags"]:
                self.mp.setdefault(("flag", f["id"]), why)
            for m in EV_RE.finditer(p["gate"]["text"]):
                self.mp.setdefault(("event", int(m.group(1), 16)), why)
        in_entry = []
        for p in d["playthrough"]:
            in_entry.append((set(p["areas"]), p["zone"], p["part"]))
        for e in d["graph"]:
            if e["kind"] not in ("warp", "request") or not e.get("gate"):
                continue
            for areas, zone, part in in_entry:
                if e["from"] in areas and e["to"] in areas:
                    why = "warp gate %s->%s inside %s (part %s)" % (e["from"], e["to"], zone, part)
                    for m in FLAG_RE.finditer(e["gate"]):
                        self.mp.setdefault(("flag", int(m.group(1))), why)
                    for m in EV_RE.finditer(e["gate"]):
                        self.mp.setdefault(("event", int(m.group(1), 16)), why)
                    break

    # -- script sites: who sets a bit, what a story setter requires, what `init` resets
    def _decode(self):
        import scriptflags
        ix = scriptflags.Index()
        inits = collections.defaultdict(set)
        story_set = set()
        for r in ix.rows:
            if r["debug"]:
                continue
            k = (r["kind"], r["id"])
            if r["action"] in ("set", "write"):
                self.setters[k].append((r["file"], r["label"], r["event"]))
                if r["kind"] == "flag" and 1 <= r["id"] <= 579 or (r["kind"] == "event" and r["id"] in (3, 5, 6, 7, 0x0B, 0x2D)):
                    why = "condition of %s in %s:%s" % (_fmt(*k), r["file"], r["label"])
                    for m in FLAG_RE.finditer(r["cond"] or ""):
                        self.mp.setdefault(("flag", int(m.group(1))), why)
                    for m in EV_RE.finditer(r["cond"] or ""):
                        self.mp.setdefault(("event", int(m.group(1), 16)), why)
            if r["label"] == "init" and not r["cond"] and r["action"] in ("set", "clear", "write", "toggle"):
                inits[k].add(r["file"])
        self.init_reset = {k: len(v) for k, v in inits.items()}


# --------------------------------------------------------------------------- #
# the rules.  Each returns (class, confidence, why).

def _unload_flag(i):
    if UNLOAD_FLAG_RANGE[0] <= i <= UNLOAD_FLAG_RANGE[1]:
        w = (i - 1856) >> 5
        return C_PROOF + "gGameFlags[0x%02X] (flags %d-%d, the area-local / per-map block 1856-2047)" % (0x3A + w, 1856 + 32 * w, 1887 + 32 * w)
    if i in UNLOAD_FLAGS:
        return C_PROOF + UNLOAD_FLAGS[i] + " (flag %d)" % i
    return None


def _flag_rule(F, i):
    M = F.M
    hand = M.FLAG_INFO.get(i)
    st = F.sf.get(("flag", i), {"n_set": 0, "n_clear": 0, "n_test": 0, "part": "", "set_in": []})
    note = ""
    # 1. the C proof beats everything
    w = _unload_flag(i)
    if w:
        if hand and HAND_CLASS.get(hand["category"]) not in (None, "nonperm"):
            note = "; hand row says %s" % hand["category"]
        return "nonperm", "proven", w + note
    # 2. hand rows
    if hand:
        cat = hand["category"]
        nm = hand["name"]
        if nm.startswith("'name tag'"):
            return "system", "derived", "world-map name-tag (nafuda) bit stored in the chest block, set on map entry (hand row: chest number with no chest)"
        if cat == "party":
            if 1032 <= i <= 1037:
                return "system", _hand_conf(hand["status"]), "hand row: party membership state (in party now)"
            return "story", _hand_conf(hand["status"]), "hand row: party member met / recruited"
        c = HAND_CLASS.get(cat)
        if cat == "area-local" and c:
            c = None                     # outside the cleared range: scptUnload does not clear it -> fall through
            pass
        if c:
            if cat == "scene":
                return c, _hand_conf(hand["status"]), "hand row: scene / cutscene temporary (set, then cleared by a later scene)"
            return c, _hand_conf(hand["status"]), "hand row: category %s" % cat
    # 3. proven code ranges (flag_blocks.tsv: collectible blocks) + the story / side blocks
    b = F.block(i)
    grp = b["group"] if b else "unused"
    if grp == "chests":
        return "collectible", "proven", "chest block 2048-2431: fldAct_treasure tests 0x800 + chest number (fld_act_treasure.c)"
    if 1039 <= i <= 1082:
        return "collectible", "proven", "crew block: crewJoin 1039+n / crewActivate 1061+n (crew_flags.c)"
    if 2560 <= i <= 2596:
        return "collectible", "proven", "Cham block: scptChamGet sets 2560 + n (scpteve.c)"
    if 2800 <= i <= 2823:
        return "collectible", "proven", "moonfish block: fldAct_moonfish sets its placement flag (fld_act_moonfish.c)"
    if 2900 <= i <= 2987:
        return "collectible", "proven", "discovery found: scptGetHakken sets 2900 + i (scpteve.c)"
    if 2990 <= i <= 3077:
        return "collectible", "proven", "discovery found late: scptGetHakken sets 2990 + i (scpteve.c)"
    if 1312 <= i <= 1479:
        return "collectible", "derived", "world-map explored grid 12 x 14: 0x520 + (11-i)*14 + (13-j) (fld_map_world.c), map completion"
    if grp == "minimap":
        return "collectible", "derived", "minimap fog of war (fld_map_area.c): permanent exploration state"
    if hand:
        if hand.get("part") in COLLECT_THREADS:
            return "collectible", _hand_conf(hand["status"]), "hand row: thread %s" % hand["part"]
        if hand.get("part") in F.side_parts and hand["category"] != "story":
            return "side", _hand_conf(hand["status"]), "hand row: side thread %s" % hand["part"]
    if grp == "unused" or (b and b["group"] == "unknown" and not st["n_set"] and not st["n_test"]):
        if st["n_set"] or st["n_clear"] or st["n_test"]:
            pass                          # a script uses it: classed below
        else:
            return "system", "guess", "free / unused bit: no script site, block map says unused"
    # 4. dynamics from the scripts: cleared by map-entry init, set + cleared
    ni = F.init_reset.get(("flag", i), 0)
    if ni >= 2:
        return "nonperm", "derived", "set/cleared unconditionally in the init of %d maps (re-initialised at map entry)" % ni
    # 5. story / side blocks by id
    if i <= 579:
        if st["n_set"] and st["n_clear"]:
            return "tempstory", "derived", "story-block bit that scripts both set (%d sites) and clear (%d sites)" % (st["n_set"], st["n_clear"])
        part = chr(ord("A") + i // 50) if i < 600 else "?"
        return "story", "derived", "story block: flags %d-%d are part %s's (50 per part, flag_blocks.tsv)" % (i // 50 * 50, i // 50 * 50 + 49, part)
    if 580 <= i <= 649:
        return "side", "derived", "side-quest block 580-649 (q-events set them; flag_blocks.tsv)"
    # 6. structure of everything else
    if st["n_set"] and st["n_clear"]:
        return "tempstory", "derived", "permanent range; scripts both set (%d) and clear (%d) it" % (st["n_set"], st["n_clear"])
    mp = F.mp.get(("flag", i))
    if mp:
        return "story", "derived", "tested on the main path: " + mp
    sets = F.setters.get(("flag", i), [])
    if sets and _share(sets, SETUP_LABEL) == 1:
        return "system", "derived", "set only by the New Game setup event a00 (me201aa00)"
    if sets and _share(sets, STORY_LABEL) > 0.5:
        return "story", "derived", "set mostly inside story events (%s)" % ", ".join(sorted({lb for _, lb, ev in sets if STORY_LABEL.match(lb) or SIDE_LABEL.match(lb)})[:3])
    if sets and _share(sets, SIDE_LABEL) > 0.5:
        return "side", "derived", "set mostly inside side-quest events (%s)" % ", ".join(sorted({lb for _, lb, ev in sets if STORY_LABEL.match(lb) or SIDE_LABEL.match(lb)})[:3])
    if grp == "system":
        return "system", "derived", "system block 1024-1150 (flag_blocks.tsv), no main-path test"
    if st["n_set"] or st["n_test"] or st["n_clear"]:
        return "side", "guess", "permanent + global; nothing on the main path tests it (first cut: a gate read by code, or a room switch inside a main dungeon, would also land here)"
    if grp in ("world", "places"):
        return "system", "guess", "%s block, but no script site and no hand row: written by code or unused" % grp
    return "system", "guess", "no script site, no hand row (block: %s)" % (b["block"][:40] if b else "none")


def flag_rule(F, i):
    cls, conf, why = _flag_rule(F, i)
    hand = F.M.FLAG_INFO.get(i)
    if hand and hand["category"] == "area-local" and cls != "nonperm":
        why = "hand row says area-local but scptUnload does not clear it; " + why
    return cls, conf, why


def event_rule(F, i):
    M = F.M
    hand = M.EVENT_INFO.get(i)
    st = F.sf.get(("event", i), {"n_set": 0, "n_clear": 0, "n_test": 0, "part": "", "set_in": []})
    if UNLOAD_EVENT_RANGE[0] <= i <= UNLOAD_EVENT_RANGE[1]:
        return "nonperm", "proven", C_PROOF + "gameEventBlock[0x80..0xFF] (event bytes 0x80-0xFF, 128 bytes)"
    if i in BOUNTY_EVENTS:
        return "side", "proven" if hand and hand["status"] == "proven" else "derived", \
            "Wanted List bounty state (me004a wanted_guild; ev 0x64-0x6B bounties, 0x6C paid out): a side quest"
    if i in FISH_EVENTS:
        return "collectible", "proven", "fish caught count / total value (Hamachou Hermit, scptSenninCaption; scpteve.c)"
    if hand:
        cat = hand["category"]
        if cat == "world map":
            if i == 0x33:
                return "collectible", "proven", "hand row: discoveries found (count of flags 2900-2987)"
            return "collectible", _hand_conf(hand["status"]), "hand row: world map / collection counter"
        c = HAND_CLASS.get(cat)
        if cat == "scene":
            return "tempstory", _hand_conf(hand["status"]), "hand row: scene variable (set during a scene, reset by another)"
        if c:
            return c, _hand_conf(hand["status"]), "hand row: category %s" % cat
    if i >= 0x100:
        return "system", "guess", "event bytes 0x100-0x11F: not cleared by scptUnload, written by ship-battle code, only tested by scripts"
    ni = F.init_reset.get(("event", i), 0)
    if ni >= 2:
        return "nonperm", "derived", "set unconditionally in the init of %d maps (re-initialised at map entry)" % ni
    mp = F.mp.get(("event", i))
    if mp:
        return "story", "derived", "tested on the main path: " + mp
    sets = F.setters.get(("event", i), [])
    if sets and _share(sets, STORY_LABEL) > 0.5:
        return "story", "derived", "written mostly inside story events (%s)" % ", ".join(sorted({lb for _, lb, ev in sets if STORY_LABEL.match(lb) or SIDE_LABEL.match(lb)})[:3])
    if sets and _share(sets, SIDE_LABEL) > 0.5:
        return "side", "derived", "written mostly inside side-quest events (%s)" % ", ".join(sorted({lb for _, lb, ev in sets if STORY_LABEL.match(lb) or SIDE_LABEL.match(lb)})[:3])
    if st["n_set"] or st["n_test"]:
        return "side", "guess", "permanent event byte (< 0x80); nothing on the main path tests it (first cut)"
    return "system", "guess", "event byte nothing sets or tests"


# --------------------------------------------------------------------------- #
# build / table

def build():
    """-> {"flag": [(lo, hi, cls, conf, why)], "event": [...]} compressed: adjacent ids with the same triple merge."""
    F = Facts()
    out = {}
    for kind, n, rule in (("flag", N_FLAGS, flag_rule), ("event", N_EVENTS, event_rule)):
        rows = []
        for i in range(n):
            c = rule(F, i)
            if rows and rows[-1][1] == i - 1 and rows[-1][2:] == c:
                rows[-1] = (rows[-1][0], i) + c
            else:
                rows.append((i, i) + c)
        out[kind] = rows
    return out


def _id_text(kind, lo, hi):
    if kind == "event":
        return "0x%02X" % lo if lo == hi else "0x%02X-0x%02X" % (lo, hi)
    return str(lo) if lo == hi else "%d-%d" % (lo, hi)


def render(tab):
    lines = ["kind\tid\tclass\tconfidence\treason"]
    for kind in ("flag", "event"):
        for lo, hi, cls, conf, why in tab[kind]:
            lines.append("\t".join([kind, _id_text(kind, lo, hi), cls, conf, why]))
    return "\n".join(lines) + "\n"


_TABLE = {"mtime": None, "rows": None, "index": None}


def _load():
    try:
        mt = os.stat(paths.table("bit_classes.tsv")).st_mtime
    except OSError:
        return {"flag": [], "event": []}
    if _TABLE["mtime"] != mt:
        rows = {"flag": [], "event": []}
        with open(paths.table("bit_classes.tsv"), encoding="utf-8") as fh:
            next(fh)
            for ln in fh:
                c = ln.rstrip("\n").split("\t")
                if len(c) < 5:
                    continue
                lo, _, hi = c[1].partition("-")
                lo = int(lo, 0)
                hi = int(hi, 0) if hi else lo
                rows[c[0]].append((lo, hi, c[2], c[3], c[4]))
        _TABLE["rows"] = rows
        _TABLE["index"] = {k: [r[0] for r in v] for k, v in rows.items()}
        _TABLE["mtime"] = mt
    return _TABLE["rows"]


def classify(kind, ident):
    """{"cls", "conf", "why"} of one bit.  `kind` "event" or anything else (= flag).  A bit the table does not cover
    (an id past the block map) is system / guess."""
    kind = "event" if kind == "event" else "flag"
    i = int(str(ident), 0)
    rows = _load()[kind]
    k = bisect.bisect_right(_TABLE["index"][kind], i) - 1
    if k >= 0 and rows[k][0] <= i <= rows[k][1]:
        return {"cls": rows[k][2], "conf": rows[k][3], "why": rows[k][4]}
    return {"cls": "system", "conf": "guess", "why": "outside the bit-class table"}


def tag(kind, ident):
    """the three fields the level APIs add to every bit they return"""
    c = classify(kind, ident)
    return {"cls": c["cls"], "clsConf": c["conf"], "clsWhy": c["why"]}


def table():
    """compressed table for the viewer: {"classes": [...], "why": [unique reasons], "flag": [[lo, hi, cls, conf, whyIndex]], "event": [...]}"""
    rows = _load()
    why, wi = [], {}
    out = {"classes": CLASSES}
    for kind in ("flag", "event"):
        lst = []
        for lo, hi, cls, conf, w in rows[kind]:
            if w not in wi:
                wi[w] = len(why)
                why.append(w)
            lst.append([lo, hi, CLS_IDS.index(cls), CONFS.index(conf), wi[w]])
        out[kind] = lst
    out["why"] = why
    out["confs"] = list(CONFS)
    return out


# --------------------------------------------------------------------------- #
# CLI

def _counts(tab):
    res = {}
    for kind in ("flag", "event"):
        c = collections.Counter()
        cc = collections.Counter()
        for lo, hi, cls, conf, _ in tab[kind]:
            c[cls] += hi - lo + 1
            cc[(cls, conf)] += hi - lo + 1
        res[kind] = (c, cc)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("what", nargs="*", help="flag N | event 0xNN")
    ap.add_argument("--write", action="store_true", help="regenerate tables/bit_classes.tsv")
    ap.add_argument("--check", action="store_true", help="regenerate in memory, diff against the file")
    a = ap.parse_args(argv)
    if a.what:
        kind = "event" if a.what[0].startswith("e") else "flag"
        c = classify(kind, a.what[1])
        print("%s %s: %s (%s)\n  %s" % (kind, a.what[1], c["cls"], c["conf"], c["why"]))
        return 0
    tab = build()
    text = render(tab)
    if a.check:
        old = open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else ""
        print("bit_classes.tsv:", "OK" if old == text else "STALE (run --write)")
        return 0 if old == text else 1
    if a.write:
        with open(OUT, "w", encoding="utf-8") as fh:
            fh.write(text)
        _TABLE["mtime"] = None
        print("wrote %s (%d rows)" % (os.path.relpath(OUT, ROOT), text.count("\n") - 1))
    for kind, (c, cc) in _counts(tab).items():
        print("\n%s: %d ids" % (kind, sum(c.values())))
        for cid in CLS_IDS:
            print("  %-12s %6d   (proven %d, derived %d, guess %d)" % (cid, c[cid], cc[(cid, "proven")], cc[(cid, "derived")], cc[(cid, "guess")]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
