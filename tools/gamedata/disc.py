#!/usr/bin/env python3
"""The disc side of the game data, as `datatab.py` is the `main.dol` side.

Weapons, armour, magic, items, ships, crew and bounties all live in the DOL,
but the *enemies* do not.  They are here: the filesystem carries one 524-byte record per enemy under `files/battle/`, plus
per-area copies embedded in the field encounter files.

    tools/gamedata/disc.py map            # what is on the disc, by family, and what loads it
    tools/gamedata/disc.py enemies        # -> tables/enemies.tsv
    tools/gamedata/disc.py show FILE      # one enemy record, field by field
    tools/gamedata/disc.py ai ID          # one enemy's AI script, decoded

Everything on the disc except audio, TPLs and the font is wrapped in AKLZ; see
`tools/gamedata/aklz.py`, which must have been run (`aklz.py unpack`) so that the
decompressed mirror exists.

The enemy record
----------------
A 21-byte Shift-JIS name followed by fields.  It is the *same idea* as the DOL's
0x24-byte records (name inline at offset 0), but padded with 0xFF rather than NUL
and much wider.  Offsets below are from the start of the name.

The id space is the filename, with bit 7 selecting the table: id 42 is
`ecinit042.dat`, id 150 is `ebinit022.dat` (150 - 128).  The field files refer to
enemies by that id, which is how a record gets back to the code.  265 of the 267
records embedded in field files carry the id whose global record has the same
name; the two that do not are enemies that exist only in one area.
"""
from __future__ import annotations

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
RAW = os.path.join(aklz.DEFAULT_ROOT, "files")
DOL = paths.DOL

NAME_LEN = 0x15
REC_LEN = 524

# Enemy ids are one space with bit 7 selecting the table.  Proven by replaying
# every field-file reference against both global tables: under this rule 265 of
# 267 embedded records carry the id of the global record with the same name,
# against 262 if ids are read as ecinit numbers alone.  The clincher is id 150,
# which no ecinit file can serve (they stop at 121) and which is ebinit022.
BOSS_ID_BASE = 128

ELEMENTS = {0: "Green", 1: "Red", 2: "Purple", 3: "Blue",
            4: "Yellow", 5: "Silver", 6: "none"}

# Field map.  (offset, type, name, confidence)
#
# u16 means big-endian.  "solid" = pinned by independent evidence, "likely" =
# consistent across all 245 records but not cross-checked against the game,
# "raw" = dumped so it is not lost, meaning unknown.
#
# Evidence for the solid ones:
#   0x17 element   distribution over the 245 records is Green 45, Purple 20,
#                  Silver 16 -- three exact matches against the community
#                  enemy list's attribute counts.
#   0x5C level     it steps 55,58,63,68 across ebinit111-114, a single enemy
#                  the game re-issues at rising difficulty.
#   0x26 hp        58 for a common soldier, 565 for Antonio (the first boss),
#                  and it rises monotonically across that same ladder.
#   0x2C..0x37     six consecutive u16 that read 10 by default -- tenths of a
#                  damage multiplier, one per colour, exactly the unit and the
#                  ordering derived for equipment resistance.
FIELDS = [
    (0x15, "u8",  "kind_a",        "raw"),
    (0x16, "u8",  "kind_b",        "likely"),   # 1 = common, 3 = boss-ish
    (0x17, "u8",  "element",       "solid"),
    (0x1A, "u8",  "unk1A",         "raw"),
    (0x1B, "u8",  "unk1B",         "raw"),
    (0x1C, "u16", "counter_pct",   "solid"),   # not the level; level is at 0x5C
    (0x1E, "u16", "exp",           "solid"),
    (0x20, "u16", "gold",          "solid"),
    (0x26, "u16", "hp",            "solid"),
    (0x28, "f32", "unk28",         "raw"),      # always 18.0
    (0x2C, "u16", "res_green",     "solid"),
    (0x2E, "u16", "res_red",       "solid"),
    (0x30, "u16", "res_purple",    "solid"),
    (0x32, "u16", "res_blue",      "solid"),
    (0x34, "u16", "res_yellow",    "solid"),
    (0x36, "u16", "res_silver",    "solid"),
    (0x38, "u16", "res_poison",     "solid"),   # ids 48..56 of the DOL status enum
    (0x3A, "u16", "res_death",      "solid"),
    (0x3C, "u16", "res_stone",      "solid"),
    (0x3E, "u16", "res_sleep",      "solid"),
    (0x40, "u16", "res_confusion",  "solid"),
    (0x42, "u16", "res_silence",    "solid"),
    (0x44, "u16", "res_fatigue",    "likely"),
    (0x46, "u16", "sres55",         "raw"),
    (0x48, "u16", "res_weak",       "solid"),
    (0x4A, "u16", "unk4A",         "raw"),
    (0x4C, "u16", "unk4C",         "raw"),
    (0x4E, "u16", "unk4E",         "raw"),
    (0x50, "u16", "unk50",         "raw"),
    (0x52, "u16", "unk52",         "raw"),
    (0x54, "u16", "unk54",         "raw"),
    (0x56, "u16", "unk56",         "raw"),
    (0x5C, "u16", "level",         "solid"),   # the stat block, order confirmed
    (0x5E, "u16", "will",           "solid"),
    (0x60, "u16", "vigor",          "solid"),
    (0x62, "u16", "agile",          "solid"),
    (0x64, "u16", "quick",          "solid"),
    (0x66, "u16", "attack",         "solid"),
    (0x68, "u16", "defense",        "solid"),
    (0x6A, "u16", "magdef",         "solid"),
    (0x6C, "u16", "hit_pct",        "solid"),
    (0x6E, "u16", "dodge_pct",      "solid"),
    (0x70, "u16", "unk70",          "raw"),      # 0xFFFF in all 512 records
    (0x72, "u16", "drop0_pct",      "solid"),    # the drop table, 4 fixed slots
    (0x74, "u16", "drop0_count",    "solid"),
    (0x76, "u16", "drop0_item",     "solid"),
    (0x78, "u16", "drop1_pct",      "solid"),
    (0x7A, "u16", "drop1_count",    "solid"),
    (0x7C, "u16", "drop1_item",     "solid"),
    (0x7E, "u16", "drop2_pct",      "solid"),
    (0x80, "u16", "drop2_count",    "solid"),
    (0x82, "u16", "drop2_item",     "solid"),
    (0x84, "u16", "drop3_pct",      "solid"),
    (0x86, "u16", "drop3_count",    "solid"),
    (0x88, "u16", "drop3_item",     "solid"),
]

# The drop table: 4 slots of {u16 dropPct, u16 count, u16 globalItemId} at 0x72,
# an unused slot being 0xFFFF 0xFFFF 0xFFFF.  Item ids are the global, category-
# partitioned id space.
#
# Validated against the 152 wiki rows that join on the 14-field stat vector:
# 151 of 152 reproduce the wiki's drop list exactly (count, percent and
# multiplicity), and 286 of 287 item names agree.  Over all 512 records every
# percentage is a round number (0,1,2,3,4,5,6,8,10,20,25,30,33,40,50,100), every
# count is 1/2/4/5/10/20/30, every item id is inside 0..509, and no record has a
# used slot after an empty one.
DROP_BASE = 0x72
DROP_SLOTS = 4

# The list at 0x8A is the enemy's AI script:
# 6-byte entries {s16 op, s16 a, s16 b}, read by btlAiDecide (0x8008A424) at
# +0x8A of the record the combatant keeps at BtlUnit+0x110.  Only op 1 holds
# an action id; in op 0, a is the index of a condition:
#   op 0  CONDITION: call btlAiConditions[a] (70 predicates, AI_CONDITIONS
#         below); true -> continue at entry b (1-based), false -> next entry.
#   op 1  ACTION: command a, targeting mode b (btlAiTargetModes[b], 25 modes,
#         AI_TARGETS below; 0xFFFF -> 0xFF = the enemy itself).  Ends the run.
# The interpreter never reads the 0xFFFF terminator; every path through the
# conditions falls into the first op-1 entry, the default action.  Checked on
# all 512 records: every op-0 `a` is 0..68, every `b` lands inside the list,
# every op-1 mode is 0..24 or 0xFFFF.
#
# The op-1 command id is a partitioned space over the 345-entry gActionTable
# (tables/actions.tsv); btlAiDecide confirms its three specials:
#   id <  500        -> gActionTable[id + 36]   special attack (slot kind 0xC)
#   500 <= id <= 535 -> gActionTable[id - 500]  spell (slot kind 1)
#   550 = 0x226 attack, 551 = 0x227 guard, 552 = 0x228 flee (kinds 3/4/6)
# What this does not prove: the condition/target names below are read off the
# predicate bodies and the setters of the BtlUnit+0x10 memory bits
# (btlEnemyActSkill); `!` marks a one-shot test that clears its bit.
ACTION_BASE = 0x8A
ACTION_MAGIC_BASE = 500
ACTION_SKILL_SHIFT = 36
ACTION_SPECIAL = {550: "Attack", 551: "Guard", 552: "Flee"}

# btlAiConditions (0x802DFB10), by index -- the predicate each op-0 entry runs.
AI_CONDITIONS = [
    "hp==max", "hp<=1/2", "hp<=1/4", "hp<=1/10",
    "was-damaged", "was-hit-by-magic",
    "no-party-within-30", "no-party-within-45",
    "party-member-30+away", "party-member-45+away", "no-party-within-45",
    "round==1", "round==2", "round==3", "round==4", "round==8",
    "self-silenced", "last-enemy-standing",
    "party-SP-full", "party-SP<=1/2", "party-SP<=1/4",
    "10%", "20%", "30%", "40%", "50%", "60%", "70%", "80%", "90%", "always",
    "healed-once", "healed-twice", "cast-attack-once", "cast-attack-twice",
    "cast-status-once", "cast-status-twice",
    "round>=5", "an-enemy-hp<=1/2", "an-enemy-hp<=1/4",
    "charged!", "charged!", "heal-move-once", "heal-move-twice",
    "party-lv>=mine+4", "party-lv>=mine+8",
    "absorbed-once", "absorbed-twice", "locked-on!", "cast-a-spell",
    "used-a-special",
    "charged!", "charged!", "locked-on!", "<=3-enemies", "charged!",
    "all-party-debuffed", "party-has-Increm", "party-has-Quika",
    "party-member-id>0", "used-finisher", "unit0==0",
    "1-party-alive", "2-party-alive", "3-party-alive", "4-party-alive",
    "3-enemies-alive", "charged!", "locked-on-B!", "room-to-summon",
]

# btlAiTargetModes (0x802DFC28), by index -- how an op-1 entry picks its victim.
AI_TARGETS = [
    "farthest-party", "nearest-party", "any-party",
    "party-max-HP", "party-min-HP", "any-enemy", "enemy-max-HP",
    "enemy-min-HP", "enemy-max-Attack", "enemy-max-Defence",
    "enemy-max-Quick", "enemy-unflagged", "nearest-anyone",
    "party-not-stone", "party-not-confused", "party-not-silenced",
    "party-not-asleep", "party-not-debuffed", "party-not-weak",
    "party-not-poisoned", "party-max-Will-not-silenced",
    "party-max-Attack-not-debuffed", "none", "Aika",
    "fixed-or-party-not-stone",
]


# --------------------------------------------------------------------------- #
# record parsing
# --------------------------------------------------------------------------- #

def decode_name(buf, off=0):
    raw = buf[off:off + NAME_LEN].split(b"\x00")[0].rstrip(b"\xff")
    try:
        return raw.decode("shift_jis")
    except UnicodeDecodeError:
        return raw.decode("shift_jis", "replace")


def read_field(buf, off, typ):
    if off + (4 if typ == "f32" else 2 if typ == "u16" else 1) > len(buf):
        return ""
    if typ == "u8":
        return buf[off]
    if typ == "u16":
        return struct.unpack_from(">H", buf, off)[0]
    return round(struct.unpack_from(">f", buf, off)[0], 3)


def parse_drops(buf):
    """[(pct, count, itemId)] -- the used slots of the drop table at 0x72."""
    out = []
    for i in range(DROP_SLOTS):
        off = DROP_BASE + i * 6
        if off + 6 > len(buf):
            break
        pct, count, item = struct.unpack_from(">HHH", buf, off)
        if pct == 0xFFFF:
            break
        out.append((pct, count, item))
    return out


def parse_actions(buf):
    """[(op, a, b)] -- the AI script at 0x8A (see the block comment above)."""
    out = []
    off = ACTION_BASE
    while off + 6 <= REC_LEN and off + 6 <= len(buf):
        op, a, b = struct.unpack_from(">HHH", buf, off)
        if op == 0xFFFF:
            break
        out.append((op, a, b))
        off += 6
    return out


# --------------------------------------------------------------------------- #
# name lookups for the two id spaces the record references
# --------------------------------------------------------------------------- #

# item ids are global and partitioned by category.
ITEM_CATEGORIES = [("weapons", 0), ("armor", 80), ("accessories", 160),
                   ("items", 240), ("key_items", 320), ("ship_weapons", 400),
                   ("ship_parts", 440), ("ship_items", 480)]


def _tsv_names(name, col=2):
    path = paths.table(name + ".tsv")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        rows = [l.rstrip("\n").split("\t") for l in fh][1:]
    return {int(r[0].strip()): r[col].strip() for r in rows if r[0].strip()}


def item_names():
    """global item id -> name, from the generated tables."""
    out = {}
    for cat, base in ITEM_CATEGORIES:
        tab = _tsv_names(cat)
        if tab:
            out.update({base + i: n for i, n in tab.items()})
    return out


def action_names():
    """record actionId -> gActionTable name, through the partitioned id space."""
    tab = _tsv_names("actions")
    if not tab:
        return {}
    out = {}
    for i in range(1024):
        if i in ACTION_SPECIAL:
            out[i] = ACTION_SPECIAL[i]
        elif i >= ACTION_MAGIC_BASE:
            nm = tab.get(i - ACTION_MAGIC_BASE)
            if nm:
                out[i] = nm
        else:
            nm = tab.get(i + ACTION_SKILL_SHIFT)
            if nm:
                out[i] = nm
    return out


def format_ai_script(buf, actions=None, sep="; "):
    """The AI script as text: `3:if 50%->9` for a condition, `9:Attack@any-party`
    for an action (entry numbers are the 1-based jump targets)."""
    if actions is None:
        actions = action_names()
    out = []
    for i, (op, a, b) in enumerate(parse_actions(buf), 1):
        if op == 0:
            cond = AI_CONDITIONS[a] if a < len(AI_CONDITIONS) else "cond%d" % a
            out.append("%d:if %s->%d" % (i, cond, b))
        elif op == 1:
            tgt = "self" if b == 0xFFFF else (
                AI_TARGETS[b] if b < len(AI_TARGETS) else "mode%d" % b)
            out.append("%d:%s@%s" % (i, actions.get(a, "action%d" % a), tgt))
        else:
            out.append("%d:op%d(%d,%d)" % (i, op, a, b))
    return sep.join(out)


def parse_record(buf):
    rec = {"name": decode_name(buf)}
    for off, typ, nm, _conf in FIELDS:
        rec[nm] = read_field(buf, off, typ)
    return rec


def looks_like_record(buf):
    """Cheap sanity filter for a record found at an arbitrary offset."""
    if len(buf) < 0x70:
        return False
    if buf[0] in (0x00, 0xFF):          # a record always starts with a name
        return False
    if buf[0x17] > 6:                   # element enum
        return False
    lvl = struct.unpack_from(">H", buf, 0x1C)[0]
    return 0 < lvl <= 99


# --------------------------------------------------------------------------- #
# sources of enemy records
# --------------------------------------------------------------------------- #

def init_files():
    """battle/ebinit%03d.dat and battle/ecinit%03d.dat -- the global tables.

    The DOL builds those paths with its own format strings, so the number in the
    filename *is* the enemy id the code passes around.
    """
    out = []
    d = os.path.join(DECOMP, "battle")
    for fn in sorted(os.listdir(d)):
        m = re.fullmatch(r"(eb|ec)init(\d{3})\.dat", fn)
        if not m:
            continue
        with open(os.path.join(d, fn), "rb") as fh:
            buf = fh.read()
        slot = int(m.group(2))
        boss = m.group(1) == "eb"
        out.append({
            "table": "boss" if boss else "common",
            "id": slot + BOSS_ID_BASE if boss else slot,
            "slot": slot,
            "path": f"battle/{fn}",
            "offset": 0,
            "buf": buf,
        })
    return out


def global_index():
    """id -> name, for checking what a field file's id refers to."""
    return {e["id"]: decode_name(e["buf"]) for e in init_files()}


def enp_files():
    """field/*_ep.enp -- per-area parties, each embedding its own record copies.

    Header is an array of (u32 enemyId, u32 offset) pairs terminated by 0xFF
    padding; the offset points at the name of a record laid out exactly like an
    ecinit file.  Verified on a017a_ep.enp, whose two pairs are id 0x63 at
    0x2DC and id 0x2A at 0x548 -- and ecinit099.dat is indeed the record named
    at 0x2DC, ecinit042.dat the one at 0x548.
    """
    out = []
    d = os.path.join(DECOMP, "field")
    if not os.path.isdir(d):
        return out
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".enp"):
            continue
        with open(os.path.join(d, fn), "rb") as fh:
            buf = fh.read()
        for i in range(0, 64):
            p = i * 8
            if p + 8 > len(buf):
                break
            eid, off = struct.unpack_from(">II", buf, p)
            if eid == 0xFFFFFFFF or off == 0xFFFFFFFF:
                break
            if not (0 <= eid < 1000 and 0 < off < len(buf)):
                break
            rec = buf[off:off + REC_LEN]
            if not looks_like_record(rec):
                break
            out.append({
                "table": "area",
                "id": eid,
                "slot": eid - BOSS_ID_BASE if eid >= BOSS_ID_BASE else eid,
                "path": f"field/{fn}",
                "offset": off,
                "buf": rec,
            })
    return out


# --------------------------------------------------------------------------- #
# `map` -- what is on the disc
# --------------------------------------------------------------------------- #

FAMILY_RULES = [
    (r"battle/ebinit\d{3}\.dat",      "enemy record (boss / event)"),
    (r"battle/ecinit\d{3}\.dat",      "enemy record (common)"),
    (r"battle/s\d{3}\.(sml|sst)",     "battle stage"),
    (r"battle/epevent\.evp",          "battle event script"),
    (r"battle/.*",                    "battle UI"),
    (r"field/.*_ep\.enp",             "enemy party table ('Paty Table')"),
    (r"field/.*\.ect",                "encounter table"),
    (r"field/[Mm][Ee]\w+\.sct",       "message script (the English text)"),
    (r"field/.*\.sct",                "field script"),
    (r"field/r\d{3}\w*\.tec",         "field ? (tec, one per area)"),
    (r"field/hakken\d+\..*",          "Discovery model (hakken)"),
    (r"field/wanted.*",               "Wanted List / bounty model"),
    (r"field/sekai\d+\..*",           "world map (sekai)"),
    (r"field/sora\d+\..*",            "sky (sora)"),
    (r"field/sbe\d+\..*",             "ship-battle enemy ship model"),
    (r"field/sbp_\w+\..*",            "ship-battle player ship model"),
    (r"field/a\d{3}\w*\.mld",         "area model"),
    (r"field/fiel\d+\w*\.mld",        "field model (fiel)"),
    (r"field/.*\.mld",                "field model (other)"),
    (r"field/list2\.txt",             "developer directory listing"),
    (r"bchara/mb\d+\..*",             "battle model, common enemy (id -> mb%03d)"),
    (r"bchara/mg\d+\..*",             "battle model, boss"),
    (r"bchara/cr\d+\..*",             "battle model, crew member (22)"),
    (r"bchara/ma\d+\..*",             "battle model, party character"),
    (r"bchara/.*",                    "battle character model (other)"),
    (r"beff/.*",                      "battle effect"),
    (r"sound/.*\.dsp",                "audio, GC ADPCM stream"),
    (r"sound/.*\.(samp|info)",        "audio, sample bank + index"),
    (r"(title|ending)/.*",            "title / ending"),
    (r".*\.mll",                      "Ninja scene list (mll)"),
    (r".*\.mld",                      "model"),
    (r".*\.gvr",                      "texture (GVR/GCIX)"),
    (r".*\.tpl",                      "texture (TPL)"),
    (r"FontData\.US",                 "font (AFNT)"),
    (r"opening\.bnr",                 "disc banner"),
]


def classify(rel):
    for pat, desc in FAMILY_RULES:
        if re.fullmatch(pat, rel):
            return desc
    return "?"


def dol_format_strings():
    """Which DOL strings name disc files -- the code side of every family.

    These are the join between `main.dol` and the filesystem: the game never
    hardcodes a full path, it sprintf()s one, so finding the format string finds
    the loader.
    """
    if not os.path.exists(DOL):
        return []
    with open(DOL, "rb") as fh:
        dol = fh.read()
    exts = (b".dat", b".enp", b".ect", b".sct", b".mld", b".evp", b".std",
            b".gvr", b".tec", b".mlk", b".sml", b".sst")
    found = []
    for m in re.finditer(rb"[ -~]{6,64}", dol):
        s = m.group()
        if any(e in s for e in exts) and (b"%" in s or b"/" in s):
            found.append((m.start(), s.decode("ascii")))
    return found


def cmd_map():
    if not os.path.isdir(DECOMP):
        sys.exit(f"no decompressed mirror at {DECOMP}\n"
                 f"run: tools/gamedata/aklz.py unpack")

    per_dir = collections.Counter()
    per_dir_bytes = collections.Counter()
    fam = collections.Counter()
    fam_bytes = collections.Counter()
    fam_sizes = collections.defaultdict(set)
    aklz_n = raw_n = 0
    comp_bytes = real_bytes = 0

    for path, rel in aklz.iter_files(aklz.DEFAULT_ROOT):
        if rel.startswith("decomp/"):
            continue
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            head = fh.read(16)
        top = rel.split("/")[0] if "/" in rel else "(root)"
        per_dir[top] += 1
        per_dir_bytes[top] += size
        desc = classify(rel)
        fam[desc] += 1
        if aklz.is_aklz(head):
            aklz_n += 1
            real = aklz.declared_size(head)
            comp_bytes += size
            real_bytes += real
            fam_bytes[desc] += real
            fam_sizes[desc].add(real)
        else:
            raw_n += 1
            fam_bytes[desc] += size
            fam_sizes[desc].add(size)

    total = aklz_n + raw_n
    print(f"# Disc filesystem: {total} files\n")
    print(f"AKLZ-compressed : {aklz_n} files, "
          f"{comp_bytes/2**20:.0f} MiB -> {real_bytes/2**20:.0f} MiB "
          f"({real_bytes/max(comp_bytes,1):.2f}x)")
    print(f"stored plain    : {raw_n} files (audio, TPL, font, banner)\n")

    print("## By directory\n")
    print(f"{'dir':10} {'files':>7} {'MiB':>8}")
    for d, n in per_dir.most_common():
        print(f"{d:10} {n:7} {per_dir_bytes[d]/2**20:8.1f}")

    print("\n## By family (size = decompressed)\n")
    print(f"{'family':36} {'files':>6} {'MiB':>8}  record size")
    for d, n in sorted(fam.items(), key=lambda kv: -kv[1]):
        sizes = sorted(fam_sizes[d])
        shape = (f"all {sizes[0]}" if len(sizes) == 1
                 else f"{len(sizes)} sizes {sizes[0]}..{sizes[-1]}")
        print(f"{d:36} {n:6} {fam_bytes[d]/2**20:8.1f}  {shape}")

    print("\n## Disc paths named by main.dol\n")
    print("The game sprintf()s every path, so these format strings are the code")
    print("side of each family.\n")
    by_ext = collections.defaultdict(list)
    for _off, s in dol_format_strings():
        by_ext[os.path.splitext(s)[1]].append(s)
    for ext in sorted(by_ext):
        names = by_ext[ext]
        # A dozen near-identical literals (sekai200.mld ... sekai211.mld) say
        # nothing extra; the templated ones are what point at a loader.
        shown = [n for n in names if "%" in n] or names
        extra = len(names) - len(shown)
        print(f"  {ext:6} {', '.join(shown[:8])}"
              + (f"  (+{extra} literal)" if extra else ""))

    print("\n## Known loaders\n")
    for desc, fns in (
        ("battle/eb|ecinit%03d.dat  (enemy records)", "btlSetupUnits, BattleGetEnemyRecord"),
        ("field/*_ep.enp + *.ect    (parties, encounters)", "fldEncountSelect"),
    ):
        print(f"  {desc:48} {fns}")


# --------------------------------------------------------------------------- #
# `enemies` -- the TSV
# --------------------------------------------------------------------------- #

def english_names():
    """Japanese record name -> English name, from names/enemy_names.tsv.

    That file is optional: without it the en_name column is simply blank.
    """
    path = os.path.join(ROOT, "names", "enemy_names.tsv")
    out = {}
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("#") or not line.strip():
                continue
            parts = [c.strip() for c in line.rstrip("\n").split("\t")]
            if len(parts) >= 3 and parts[2]:
                out[parts[1]] = parts[2]
    return out


def cmd_enemies():
    if not os.path.isdir(DECOMP):
        sys.exit(f"no decompressed mirror at {DECOMP}\nrun: tools/gamedata/aklz.py unpack")

    entries = init_files() + enp_files()
    if not entries:
        sys.exit("no enemy records found")
    glob = global_index()

    names_en = english_names()
    items = item_names()
    actions = action_names()
    cols = (["id", "table", "slot", "file", "offset", "name", "en_name",
             "global_name"] + [f[2] for f in FIELDS] + ["drops", "ai_script"])
    rows = [cols]
    for e in sorted(entries, key=lambda e: (e["id"], e["table"], e["path"])):
        rec = parse_record(e["buf"])
        drops = "; ".join(
            "%d%% %dx %s" % (p, c, items.get(i, "item%d" % i))
            for p, c, i in parse_drops(e["buf"]))
        acts = format_ai_script(e["buf"], actions)
        rec["element"] = ELEMENTS.get(rec["element"], rec["element"])
        # For an area copy, what the same id names in the global table -- blank
        # when they agree, so a non-blank cell flags an area-only enemy.
        gn = glob.get(e["id"], "?")
        marker = "" if e["table"] != "area" or gn == rec["name"] else gn
        rows.append([str(e["id"]), e["table"], str(e["slot"]), e["path"],
                     f"0x{e['offset']:X}", rec["name"],
                     names_en.get(rec["name"], ""), marker] +
                    [str(rec[f[2]]) for f in FIELDS] + [drops, acts])

    path = paths.made("enemies.tsv")
    write_tsv(path, rows)

    by_table = collections.Counter(e["table"] for e in entries)
    area = [e for e in entries if e["table"] == "area"]
    agree = sum(1 for e in area if glob.get(e["id"]) == decode_name(e["buf"]))
    print(f"{path}: {len(entries)} records "
          f"({', '.join(f'{k} {v}' for k, v in sorted(by_table.items()))})")
    print(f"global ids: {len(glob)};  area copies agreeing with their global "
          f"id: {agree}/{len(area)}")

    el = collections.Counter(parse_record(e["buf"])["element"]
                             for e in entries if e["table"] != "area")
    print("element split (global tables): " +
          ", ".join(f"{ELEMENTS.get(k, k)} {v}" for k, v in sorted(el.items())))


def cmd_ai(enemy_id):
    names = english_names()
    for e in init_files():
        if e["id"] == enemy_id:
            nm = decode_name(e["buf"])
            print("%d %s %s (%s)" % (enemy_id, nm, names.get(nm, ""), e["path"]))
            print(format_ai_script(e["buf"], sep="\n"))
            return
    sys.exit("no record with id %d" % enemy_id)


def write_tsv(path, rows):
    """Same convention as datatab.py: TSV, space-padded so raw views line up.

    Names are Shift-JIS text, which is wide in a terminal; pad on character
    count anyway, matching the DOL tables' files.
    """
    widths = [max(len(r[c]) for r in rows) for c in range(len(rows[0]))]
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write("\t".join(v.ljust(widths[c]) for c, v in enumerate(r))
                    .rstrip() + "\n")


# --------------------------------------------------------------------------- #
# `field/*.ect` -- the encounter table
# --------------------------------------------------------------------------- #
#
# 1056 bytes = 8 blocks of 132:
#
#     u16 set          the battle stage; 0 in an unused block
#     u16 rate_pct     encounter rate
#     32 x {u16 slot, u16 weight_pct}   slot is always its own index, 0..31
#
# The weights of a used block sum to exactly 100 in every used block of all 34
# well-formed files, and the slot column is 0..31 in every block of every file
# -- that pair of invariants is the format's own checksum, and it passes.
#
# `set` runs 2..150, and two areas can share one.  A slot is not an entry of the
# area's own `_ep.enp` enemy list -- a017a uses 6 slots but its .enp carries 2
# enemies -- but a row of that file's party table (tools/gamedata/areayield.py).
#
# `field/a099a.ect` is 146,888 bytes and is not this format: it opens with a list
# of other .ect/.dam filenames, so it is some kind of index.  It is not parsed.

ECT_SIZE = 1056
ECT_BLOCKS = 8
ECT_SLOTS = 32


def parse_ect(buf):
    """[{set, rate_pct, slots: [(slot, weight_pct)]}] for the used blocks.

    Returns None for a file that is not the 1056-byte format.
    """
    if len(buf) != ECT_SIZE:
        return None
    out = []
    for blk in range(ECT_BLOCKS):
        o = blk * 132
        st, rate = struct.unpack_from(">HH", buf, o)
        slots = [(i, w) for i, w in
                 (struct.unpack_from(">HH", buf, o + 4 + i * 4)
                  for i in range(ECT_SLOTS)) if w]
        if not st and not slots:
            continue
        out.append({"block": blk, "set": st, "rate_pct": rate, "slots": slots})
    return out


# --------------------------------------------------------------------------- #
# `field/*.sct` -- scripts, and the English text inside them
# --------------------------------------------------------------------------- #
#
#     u16 year, u16 month, u16 day    build stamp (2002)
#     u16
#     u32 count                       label count, at +8
#     count x { u32 offset; char name[16] }   offsets are from the table's end
#
# The bodies are bytecode for the 266-opcode script VM (tables/script_opcodes.tsv);
# sctdis.py disassembles it, this file does not.  The text is recovered by
# scanning for Shift-JIS/ASCII runs and attributing each to the nearest preceding
# label, which is a scan, not a parse -- a run is text because it decodes as text.
#
# Message encoding: **0x7F is the space**, `\h` `\e` `\n`
# are literal backslash escapes, and the speaker is wrapped in Shift-JIS <<>>.

SCT_LABEL_LEN = 20          # u32 offset + char[16]
SCT_LABELS = 0xC            # the table follows the u32 count at +8 (scptLoad, src/game/script/scpt_flow.c)
SCT_MIN_RUN = 6

# The pool is the trailing run of NUL-terminated names.  A name never carries a
# space (0x7F) or a backslash escape, which is what separates it from dialogue.
SCT_NAME_BYTE = re.compile(rb"[0-9A-Za-z_]")
SCT_POOL_MIN = 2            # tokens


def parse_sct_labels(buf):
    """[(name, absolute offset)] -- the script's label table, in file order.

    Entry = `{u32 off; char name[16]}` at 0xC + 20*i, `off` relative to the code that follows the table, low
    two bits masked (ScptFindLabel, include/game/script/scpt_task.h).  The offset stands before its name: the
    word after a name belongs to the next entry."""
    n = struct.unpack_from(">I", buf, 8)[0]
    base = SCT_LABELS + n * SCT_LABEL_LEN
    if base > len(buf):
        return []
    out = []
    for i in range(n):
        o = SCT_LABELS + i * SCT_LABEL_LEN
        nm = buf[o + 4:o + 20].split(b"\0")[0]
        try:
            nm = nm.decode("ascii")
        except UnicodeDecodeError:
            continue
        out.append((nm, base + (struct.unpack_from(">I", buf, o)[0] & ~3)))
    return out


def sct_pool_start(buf):
    """Offset of the trailing asset-name pool, or len(buf) if the script has none.

    The tail of most scripts (250 of the 255 `me*.sct`) is a run of NUL-terminated
    names -- the `.mld` models to load, the `me*.sct` scripts to chain into, event
    and message ids, and the `.p04` audio cues -- that the bytecode's operands
    index.  It is data, not code, and it sits *past the last label*, so the
    nearest-preceding-label rule in `parse_sct_text` would otherwise stamp the
    whole pool with whatever label happens to come last: in 208 of these files
    that is `CAMloop`, a 28-byte idle camera coroutine (`00 00 00 1d | 00 00 00 10
    | push 1.0f | 00 00 00 1d | 00 00 00 0a | -28`, i.e. a branch back onto
    itself) that has nothing to do with the names attributed to it.

    Found by scanning back over text bytes from EOF, then stepping forward past
    a partial first token: the branch operand that ends the code is
    `ff ff ff e4` and 0xE4 is a valid Shift-JIS lead byte, and in ~140 scripts
    the last thing before the pool is an inline dialogue string the backward
    scan walks into.  Dialogue *inside* the pool -- untranslated Japanese choice
    menus survive there in a handful of files -- is kept, because only leading
    tokens are skipped.  5,411 of the 30,780 recovered runs are pool names.
    """
    i = len(buf)
    while i and (buf[i - 1] == 0 or 0x20 <= buf[i - 1] < 0x7F
                 or 0x81 <= buf[i - 1] <= 0x9F or 0xA1 <= buf[i - 1] <= 0xFC):
        i -= 1
    while i < len(buf):
        while i < len(buf) and not SCT_NAME_BYTE.match(buf[i:i + 1]):
            i += 1
        e = buf.find(b"\0", i)
        if e < 0:
            e = len(buf)
        if 0x7F in buf[i:e] or 0x5C in buf[i:e]:    # a space or a `\` -- dialogue
            i = e + 1
            continue
        break
    ntok = sum(1 for t in buf[i:].split(b"\0") if t)
    return i if ntok >= SCT_POOL_MIN else len(buf)


# what the European text uses beyond ASCII: \x85 is "...", \x91-\x97 quotes and dashes, from \xA1 on accents and signs
WESTERN = re.compile(rb"[\x20-\x7F\x82\x84\x85\x8C\x91-\x97\x9C\xA1\xA8\xAA\xAB\xB0\xBA\xBB\xBF-\xFF]{%d,}" % SCT_MIN_RUN)


def _text_runs(buf, start, end=None):
    """Offsets and bytes of every run that decodes as Shift-JIS/ASCII text (European version: Western text)."""
    end = len(buf) if end is None else end
    if paths.VERSION == paths.EUROPE:
        return [(m.start(), m[0]) for m in WESTERN.finditer(buf, start, end)
                if sum(c == 0x7F or chr(c).isalnum() for c in m[0] if c < 0x80) * 2 > len(m[0])]
    out, i = [], start
    while i < end:
        c = buf[i]
        if not (0x20 <= c <= 0x7F or 0x81 <= c <= 0x9F or 0xE0 <= c <= 0xEF):
            i += 1
            continue
        j, s = i, bytearray()
        while j < end:
            d = buf[j]
            if 0x81 <= d <= 0x9F or 0xE0 <= d <= 0xEF:      # Shift-JIS lead
                if j + 1 < end and 0x40 <= buf[j + 1] <= 0xFC \
                        and buf[j + 1] != 0x7F:
                    s += buf[j:j + 2]
                    j += 2
                    continue
                break
            if 0x20 <= d <= 0x7F:                            # 0x7F is a space
                s.append(d)
                j += 1
                continue
            break
        if len(s) >= SCT_MIN_RUN:
            out.append((i, bytes(s)))
        i = max(j, i + 1)
    return out


def language_of(label):
    """The language of a message of the European version, by its label: M01010003 is English, MF01010003 French, MG.. German,
    MS.. Spanish.  A letter that belongs to the event itself (MF0230000: event f) leaves one digit less."""
    m = re.fullmatch(r"M([FGS])((?:s\d{3}[a-z])?(?:opt|[A-Za-z]?))(\d+)", label)
    if m and (m[2] or len(m[3]) >= 8):
        return {"F": "french", "G": "german", "S": "spanish"}[m[1]]
    return "english" if re.match(r"M(?:opt|[A-Za-z]?)\d", label) else ""


def parse_sct_text(buf):
    """[{label, offset, text}] -- every text run, tagged with its script label."""
    labels = sorted(parse_sct_labels(buf), key=lambda l: l[1])
    n = struct.unpack_from(">I", buf, 8)[0]
    pool = sct_pool_start(buf)
    out = []
    # Scan the two regions apart, so a run cannot straddle the boundary: the
    # branch operand that ends the code is `ff ff ff e4`, and 0xE4 is a valid
    # Shift-JIS lead byte that would otherwise glue itself to the first name.
    runs = ([(o, r, False) for o, r in
             _text_runs(buf, SCT_LABELS + n * SCT_LABEL_LEN, pool)]
            + [(o, r, True) for o, r in _text_runs(buf, pool)])
    for off, raw, in_pool in runs:
        label = "(pool)"
        if not in_pool:
            label = ""
            for nm, lo in labels:
                if lo > off:
                    break
                label = nm
        out.append({"label": label, "offset": off,
                    "text": paths.text(raw)})
        if paths.VERSION == paths.EUROPE:
            out[-1]["lang"] = language_of(label)
    return out


# --------------------------------------------------------------------------- #
# `show` -- one record
# --------------------------------------------------------------------------- #

def cmd_show(path, offset):
    full = path if os.path.exists(path) else os.path.join(DECOMP, path)
    buf = aklz.load(full)[offset:offset + REC_LEN]
    print(f"{path} +0x{offset:X}: {decode_name(buf)!r}\n")
    for off, typ, nm, conf in FIELDS:
        v = read_field(buf, off, typ)
        if nm == "element":
            v = f"{v} ({ELEMENTS.get(v, '?')})"
        print(f"  +0x{off:02X} {typ:4} {nm:12} {str(v):>10}   {conf}")
    items = item_names()
    print("\n  drops (0x72, 4 slots of {pct, count, globalItemId}):")
    for p, c, i in parse_drops(buf):
        print(f"    {p:3}%  {c:2}x  {items.get(i, '?')} (id {i})")
    actions = action_names()
    print("\n  AI script (0x8A, {op, a, b} until 0xFFFF):")
    for g, a, p in parse_actions(buf):
        par = "" if p == 0xFFFF else f"  param {p}"
        print(f"    group {g}  {actions.get(a, '?'):18} (id {a}){par}")


def _load(path):
    return aklz.load(path if os.path.exists(path) else os.path.join(DECOMP, path))


def cmd_ect(path):
    blocks = parse_ect(_load(path))
    if blocks is None:
        sys.exit(f"{path}: not the 1056-byte encounter-table format")
    for b in blocks:
        print(f"  block {b['block']}  set {b['set']:3}  rate {b['rate_pct']:3}%  "
              + "  ".join(f"{s}:{w}%" for s, w in b["slots"])
              + f"   (sum {sum(w for _, w in b['slots'])})")


def cmd_text(path):
    for r in parse_sct_text(_load(path)):
        print(f"  {r['label']:10} 0x{r['offset']:06X}  {r['text']}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("map", help="survey the disc filesystem and its loaders")
    sub.add_parser("enemies", help="write tables/enemies.tsv")
    p = sub.add_parser("show", help="dump one enemy record field by field")
    p.add_argument("path")
    p.add_argument("offset", nargs="?", default="0")
    p = sub.add_parser("ai", help="print one enemy's AI script, one entry a line")
    p.add_argument("id", type=int, help="enemy id (>= 128 = ebinit boss table)")
    p = sub.add_parser("ect", help="decode an encounter table")
    p.add_argument("path")
    p = sub.add_parser("text", help="the text runs of a script, by label")
    p.add_argument("path")

    args = ap.parse_args(argv)
    if args.cmd == "map":
        cmd_map()
    elif args.cmd == "enemies":
        cmd_enemies()
    elif args.cmd == "show":
        cmd_show(args.path, int(args.offset, 0))
    elif args.cmd == "ai":
        cmd_ai(args.id)
    elif args.cmd == "ect":
        cmd_ect(args.path)
    elif args.cmd == "text":
        cmd_text(args.path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
