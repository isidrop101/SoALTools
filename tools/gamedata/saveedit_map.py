"""Field map of the 0x3200-byte Skies of Arcadia Legends save payload.

This module is data: offsets, widths, names, and the evidence for each. `saveedit.py`
(read / show / set / diff) uses it; add a `Field(...)` row with an `evidence` string rather
than hard-coding an offset elsewhere.

Offsets are into the payload (card-file +0x1440; the GCI wrapper adds 0x40 + 0x1440), which is
the GameCube memory image: big-endian, so every multi-byte field is read with '>'.  The game's
own structs are in the decompilation (SoALDecomp): include/game/save/save.h (SaveData) and
include/game/party/party_work.h (PartyMember = CharaStat below, PartyBlock with the 8 category
arrays, ShipState = ShipSave below); the widths were checked against how the game reads the
same image.

Evidence tags used below
  code   = a decompiled function reads/writes it with that meaning (file named)
  save   = confirmed against 7 real saves (values plausible for the story point)
  table  = value indexes a table in tables/ (names come from there)
  guess  = not proven: shown raw, never labelled in `show` beyond "unk"

Anything not in this map is shown raw (offset + bytes) by `show --raw` and `diff`.
"""
import os
from collections import namedtuple
import paths  # noqa: E402

PAYLOAD_SIZE = 0x3200
CHECKSUM_OFF = 0x31FC           # u32 XOR of the BE words 0x0000..0x31F8 (saveCardImageBuild)
CHARA_BASE = 0x10               # SaveData.party = gCharaWork (0x16A0 bytes)
CHARA_SIZE = 0x5C
N_CHARA = 6
BLOCK_CUR = CHARA_BASE + 0x328  # PartyBlock "cur" (live party / inventory), 0x82C bytes
BLOCK_SAVED = CHARA_BASE + 0xC48  # PartyBlock "saved" (second-party copy: split-party sequences)
SHIP_BASE = CHARA_BASE + 0x1568  # ShipSave
FLAGS_OFF = 0x2370              # gGameFlags: 0xD58 bytes = 854 BE u32 words, bit i = word i>>5, bit i&31
FLAGS_SIZE = 0xD58
EVENTS_OFF = 0x30C8             # event block: 0x120 bytes (script variables; byte-addressed)
EVENTS_SIZE = 0x120

# `kind` drives display/edit: int, float, item (a global item id), ship (ship row id), area,
# bytes (raw), hex.  `grp` is the heading `show` prints it under.
Field = namedtuple("Field", "path off fmt kind label evidence")

_SZ = {"B": 1, "b": 1, "H": 2, "h": 2, "I": 4, "i": 4, "f": 4}


def fsize(f):
    return _SZ[f.fmt]


CHARA_NAMES = ["vyse", "aika", "fina", "drachma", "enrique", "gilder"]   # party_chars.tsv order

# ---- per-character record (0x5C bytes at CHARA_BASE + 0x5C * i) ---------------------------
# (suffix, rel offset, fmt, kind, label, evidence)
CHARA_FIELDS = [
    ("knockouts", 0x0C, "B", "int", "Times knocked out",
     "code: the Hamachou Hermit's stats (scptSenninCaption, scpteve.c; me239a) prints it per character ('the number of times that any of you has been knocked unconscious'; "
     "gCharaWork+0xC + 0x5C*n); real saves hold 0..1"),
    ("level", 0x0B, "B", "int", "Level",
     "code party_items.c chr->level; the file list reads chara[0xB] (w_memdrv.c case 3); save"),
    ("mp", 0x0D, "B", "int", "MP", "code PartySetExp chr->mp; save"),
    ("mpmax", 0x0E, "B", "int", "MP max", "code PartySetExp chr->mpMax (cap 99); save"),
    ("weapon_colour", 0x0F, "B", "colour", "Weapon colour",
     "runtime probe: the equipped weapon's moon-stone colour, the magic-array enum 0 green 1 red 2 purple 3 blue 4 yellow 5 silver; "
     "menuEquipListCommit stores the colour picked on the equip screen (stb r3,0xF), the shop's WshopSetMemberMoonStone the same; a value > 5 is corrupt "
     "(repair: pick the colour again)"),
    ("weapon", 0x10, "h", "item", "Weapon", "code PartyAddMemberDefaultEquip chr->weapon (global item id 0..79); save"),
    ("armor", 0x12, "h", "item", "Armor", "code PartyAddMemberDefaultEquip chr->armor (80..159); save"),
    ("accessory", 0x14, "h", "item", "Accessory", "code PartyAddMemberDefaultEquip chr->accessory (160..239); save"),
    ("hp", 0x18, "h", "int", "HP", "code PartySetExp chr->hp; save"),
    ("hpmax", 0x1A, "h", "int", "HP max", "code PartySetExp chr->hpMax (cap 9999); save"),
    ("spirit_turn", 0x1C, "h", "int", "Spirit/turn", "code PartySetExp chr->unk1C = curve->unk0 (gCharaLevelCurve col 0)"),
    ("spirit_max", 0x1E, "h", "int", "Spirit max (share)", "code PartySetExp chr->unk1E = curve->unk1 (col 1)"),
    ("exp", 0x24, "i", "int", "EXP", "code PartySetExp chr->exp (cap 99,999,999); save"),
    ("mp_grow", 0x28, "f", "float", "MP growth acc.", "code PartySetExp chr->mpGrow (float, cap 99.0)"),
    ("power", 0x3A, "h", "int", "Power", "code PartySetExp chr->stat[0]; order Power/Will/Vigor/Agile/Quick: party_chars 0x60"),
    ("will", 0x3C, "h", "int", "Will", "code chr->stat[1]"),
    ("vigor", 0x3E, "h", "int", "Vigor", "code chr->stat[2] (the HP roll multiplies it)"),
    ("agile", 0x40, "h", "int", "Agile", "code chr->stat[3]; never grows (agile_grow 0)"),
    ("quick", 0x42, "h", "int", "Quick", "code chr->stat[4]"),
]
COLOURS = ["green", "red", "purple", "blue", "yellow", "silver"]
for _i, _c in enumerate(COLOURS):
    CHARA_FIELDS.append(("maglevel_" + _c, 0x34 + _i, "B", "int", "Magic level " + _c,
                         "code PartySetMagicExp chr->magicLevel[element] (0..6); colour order green/red/purple/blue/yellow/silver"))
for _i, _c in enumerate(COLOURS):
    CHARA_FIELDS.append(("magexp_" + _c, 0x44 + 4 * _i, "i", "int", "Magic exp " + _c,
                         "code PartySetMagicExp chr->magicExp[element] (cap 9999)"))
# unproven / raw
CHARA_RAW = [
    ("unk16", 0x16, "h", "hex", "?", "guess: s16, 9 for most lead characters, 4/0xC on others; role unknown"),
    ("unk20", 0x20, "h", "hex", "?", "guess: s16 written x2 read x1; role unknown"),
    ("unk22", 0x22, "h", "hex", "?", "guess: s16 written x2 read x1; role unknown"),
]
# 0x2C..0x33: skill-unlock bitmask (8 bytes). bit i (i<36) = magic unlock i (element, level) of
# gPartyTables->unlock[], 36..59 = per-character moves: party_items.c (PartySetMagicExp / PartyRecalcLevels)
SKILL_OFF, SKILL_LEN = 0x2C, 8

# ---- PartyBlock (live and saved copies; relative offsets) -----------------------------------
# bytes 0..3 party[4] (character ids, ascending, -1 empty), see party_items.c
BLOCK_FIELDS = [
    ("unk04", 0x04, "b", "int", "byte @04", "code PartyBlock.unk004 (-1 in every real save); PartyInitInventory seeds p[4] = -1; role unknown"),
    ("unk05", 0x05, "B", "int", "byte @05", "code PartyBlock.unusedCount: 0 in every real save, nothing raises it and no script reads its copy (int variable 72)"),
    ("cupil_weapon", 0x06, "B", "item", "Cupil form (weapon id)", "code PartyBlock.cupilForm; table: PartyInitInventory seeds it from gPartyCharTable+0x142 = 32 (weapons.tsv 'Cupil'); the saves hold 32..47 (47 = Final Cupil)"),
    ("cupil_fed", 0x07, "B", "int", "Cupil fed", "code PartyBlock.cupilFed"),
    ("cupil_level", 0x08, "B", "int", "Cupil level", "code PartyBlock.cupilLevel"),
    ("battles", 0x1C, "h", "int", "Battles fought", "code: the Hamachou Hermit's stats (scptSenninCaption, scpteve.c; me239a) prints it as 'the number of times you've engaged in battles' (gCharaWork+0x344); seen in the game: +1 per battle, boss included"),
    ("escapes", 0x1E, "h", "int", "Battles run away from", "code: the Hamachou Hermit's stats (scptSenninCaption, scpteve.c; me239a) prints it as 'the number of times you've run away from battle' (gCharaWork+0x346); 0 in the saves checked"),
    ("swashbuckler", 0x20, "h", "int", "Swashbuckler points", "save: confirmed in the game (the 'right' answer to Vyse's father raises the rating); measured: +2 for the 'right' answer to Vyse's father (neutral: +0); +2 for the 'right' answer on the Albatross (not for the boss win), +1 after a sky battle"),
    ("gold", 0x24, "i", "int", "Gold", "code PartyBlock.gold, sb_act_turn_end.c gCharaWork+0x34C; save"),
    ("enemies_defeated", 0x28, "i", "int", "Enemies defeated", "code: the Hamachou Hermit's stats (scptSenninCaption, scpteve.c; me239a) prints 'you defeated %s enemies' (gCharaWork+0x350); seen in the game: +2 first fight, +1 at the one-enemy boss"),
    ("cupil_result", 0x827, "B", "int", "Cupil result", "code party_items.c PartyWork.cupilResult (gCharaWork+0xB4F); meaning unproven"),
    ("flags", 0x828, "B", "hex", "Party flags", "code party_items.c gCharaWork.flags (+0xB50): |= 4 when member 2 (Fina) joins; other bits unproven"),
]
# inventory arrays: {s16 id; s8 count; s8 pad} x n; empty slot id = -1; id is a global item id.
# (category, name, relative offset, slots, first global id)  -- InventoryAdd's `cat` switch
INV_CATS = [
    (0, "weapon", 0x02C, 80, 0),
    (1, "armor", 0x16C, 80, 80),
    (2, "accessory", 0x2AC, 80, 160),
    (3, "item", 0x3EC, 80, 240),
    (4, "key_item", 0x52C, 80, 320),
    (7, "ship_item", 0x66C, 30, 480),
    (5, "ship_weapon", 0x6E4, 40, 400),
    (6, "ship_part", 0x784, 40, 440),
]
# ---- ShipSave at SHIP_BASE ------------------------------------------------------------------
SHIP_FIELDS = [
    ("id", 0x00, "b", "ship", "Ship", "code ShipSave.rank = player_ships row id (-1 = no ship yet); save"),
    ("level", 0x01, "B", "int", "Ship level", "code ship_install.c writes gCharaWork[0x1569] = 0 for 'level := 0'; the saves hold 0..12 (0 Little Jack, 4/11/12 Delphinus)"),
    ("hp", 0x14, "I", "int", "Ship HP", "guess (strong): save: Little Jack 10000 (= player_ships hp) vs Delphinus 46000 > 36000 base; ShipSave.unk14"),
    ("weapon0", 0x18, "h", "item", "Cannon 1", "code ShipSave.weapon[0] (gCharaWork+0x1580); ship_weapons ids 400..439; save"),
    ("weapon1", 0x1A, "h", "item", "Cannon 2", "code weapon[1]"),
    ("weapon2", 0x1C, "h", "item", "Cannon 3", "code weapon[2]"),
    ("weapon3", 0x1E, "h", "item", "Cannon 4", "code weapon[3]"),
    ("special", 0x20, "h", "item", "Special weapon", "code weapon[4], ship_weapons (430 Harpoon / 431 Moon Stone Cannon); save"),
    ("part0", 0x22, "h", "item", "Ship part 1", "code ShipSave.part[0]; ship_parts ids 440..479"),
    ("part1", 0x24, "h", "item", "Ship part 2", "code part[1]"),
    ("part2", 0x26, "h", "item", "Ship part 3", "code part[2]"),
]
SHIP_NAME_OFF, SHIP_NAME_LEN = 0x02, 0x12     # strcpy'd from player_ships[id].name on load (not authoritative)

# ---- top level ------------------------------------------------------------------------------
TOP_FIELDS = [
    ("area", 0x16B0, "i", "int", "Area id", "code saveDataPack d->unk16B0 = fldAreaCur.unk04; save"),
    ("area_sub", 0x16B4, "B", "int", "Area sub", "code d->unk16B4 = fldAreaCur.unk08"),
    ("pos_x", 0x16E8, "f", "float", "On-foot pos X", "code saveDataPack d->posX = fldShipSave.posX -- the last on-foot position; nothing refreshes it at save time"),
    ("pos_y", 0x16EC, "f", "float", "On-foot pos Y", "code posY"),
    ("pos_z", 0x16F0, "f", "float", "On-foot pos Z", "code posZ"),
    ("ang_x", 0x16F4, "i", "int", "On-foot ang X", "code angX"),
    ("ang_y", 0x16F8, "i", "int", "On-foot ang Y", "code angY"),
    ("ang_z", 0x16FC, "i", "int", "On-foot ang Z", "code angZ"),
    ("pos2_x", 0x1704, "f", "float", "Ship pos X (world map)", "code pos2X (restored into fldPlayerSavedPos[3..5]) -- the current world-map ship position (fldShipStep writes it every frame)"),
    ("pos2_y", 0x1708, "f", "float", "Ship pos Y (world map)", "code pos2Y"),
    ("pos2_z", 0x170C, "f", "float", "Ship pos Z (world map)", "code pos2Z"),
    ("ang2_x", 0x1710, "i", "int", "Ship ang X (world map)", "code ang2X"),
    ("ang2_y", 0x1714, "i", "int", "Ship ang Y (world map)", "code ang2Y"),
    ("ang2_z", 0x1718, "i", "int", "Ship ang Z (world map)", "code ang2Z"),
    ("place", 0x31E8, "H", "place", "Place", "code file list: place = d->pad31E8; indexes savePlaceNames (75 entries); save"),
    ("sflags", 0x31EA, "H", "hex", "Save flags", "code file list: flags = d->unk31EA; bit0 picks the ship icon (save.h SaveFile.flags); = gameEventBlock[0x32]"),
    ("play_seconds", 0x31EC, "I", "int", "Play seconds", "code playTimeSet(d->unk31EC); the list prints h:mm"),
]
# the 10-byte stamp (ResDate): u16 year, mon, mday, hour, min, sec, wday, 2 pad: save_data.c copies memdrvStamp
STAMP_OFF = 0x31F2

# gGameFlags bit names and event-block byte names live in names/flags.tsv.
# bit index = word*32 + bit, word read BE: gGameFlags[i >> 5] |= 1 << (i & 31).
# The shown name carries the row's status tag ([proven] code, [confirmed] isolated action, [likely], [candidate]).
FLAGS_TSV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "names", "flags.tsv")
FLAG_STATUSES = ("proven", "confirmed", "likely", "candidate")
# the GUI's section order; a row's `category` must be one of these
FLAG_CATEGORIES = ("story", "chest", "party", "location", "world map", "minimap", "area-local", "scene", "system")


CHESTS_TSV = paths.table("chests.tsv")


def load_chests(path=CHESTS_TSV):
    """tables/chests.tsv (tools/gamedata/chests.py) -> [row dict], index = chest number."""
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        head = f.readline().rstrip("\n").split("\t")
        return [dict(zip(head, ln.rstrip("\n").split("\t"))) for ln in f if ln.strip()]


CHESTS = load_chests()


def load_flag_names(path=FLAGS_TSV):
    """names/flags.tsv -> (KNOWN_FLAGS {bit: text}, KNOWN_EVENTS {offset: text}, FLAG_INFO, EVENT_INFO), the
    *_INFO dicts mapping id -> {"name", "status", "category", "scope"} for the GUI.  `id` is one number or LO-HI;
    a range's name may use {off} (id - LO), {row}/{col} (16-bit rows), {chara} (CHARA_NAMES[off]) and {chest}
    (tables/chests.tsv row `off`: contents + area, or "unused").
    A single-id row overrides a range row covering it (the chest block has a row for each chest seen in the game).
    Optional `group` column: rows with the same group name are one thing set together (edited together).
    Optional `part` / `during`: the playthrough part the bit belongs to (a main part from names/parts.tsv, or a side
    thread: World map, Chams, Moonfish ...) and, for a side-thread bit, the main part it is done during.
    kind `local`: a per-map meaning of an area-local scratch bit, `scope` = the map(s) "a101b a032a"; the same
    bit may have one local row per map (LOCAL_INFO)."""
    flags, events, finfo, einfo = {}, {}, {}, {}
    LOCAL_INFO.clear()
    GROUPS.clear()
    from_range = set()
    if not os.path.exists(path):
        return flags, events, finfo, einfo
    with open(path, encoding="utf-8") as f:
        head = f.readline().rstrip("\n").split("\t")
        for ln, line in enumerate(f, 2):
            if not line.strip():
                continue
            r = dict(zip(head, line.rstrip("\n").split("\t")))
            if r["status"] not in FLAG_STATUSES:
                raise ValueError("%s:%d: status %r not in %s" % (path, ln, r["status"], FLAG_STATUSES))
            if r["category"] not in FLAG_CATEGORIES:
                raise ValueError("%s:%d: category %r not in %s" % (path, ln, r["category"], FLAG_CATEGORIES))
            lo, _, hi = r["id"].partition("-")
            lo = int(lo, 0)
            hi = int(hi, 0) if hi else lo
            if r["kind"] == "local":
                for i in range(lo, hi + 1):
                    for m in r["scope"].split():
                        LOCAL_INFO.setdefault(i, []).append({"map": m, "name": r["name"], "status": r["status"],
                                                             "evidence": r.get("evidence", "")})
                continue
            dst = flags if r["kind"] == "flag" else events if r["kind"] == "event" else None
            info = finfo if r["kind"] == "flag" else einfo
            if dst is None:
                raise ValueError("%s:%d: kind %r (flag|event|local)" % (path, ln, r["kind"]))
            for i in range(lo, hi + 1):
                key = (r["kind"], i)
                if i in dst and (hi == lo) == (key not in from_range):
                    raise ValueError("%s:%d: %s %d named twice" % (path, ln, r["kind"], i))
                if i in dst and hi != lo:
                    continue                    # a single row already named it
                if hi != lo:
                    from_range.add(key)
                else:
                    from_range.discard(key)
                o = i - lo
                ch = CHESTS[o] if o < len(CHESTS) else None
                name = r["name"].format(off=o, row=o // 16, col=o % 16,
                                        chara=CHARA_NAMES[o] if o < len(CHARA_NAMES) else "?",
                                        chest="%s -- %s" % (ch["contents"], ch["area"]) if ch else "unused (no table entry)")
                dst[i] = "%s [%s]" % (name, r["status"])
                info[i] = {"name": name, "status": r["status"], "category": r["category"], "scope": r["scope"],
                           "evidence": r.get("evidence", ""), "group": r.get("group", ""),
                           "part": r.get("part", ""), "during": r.get("during", ""),
                           "meaning": r.get("meaning", ""), "beat": r.get("beat", ""), "story_part": r.get("story_part", ""),
                           "needs": [int(x) for x in r.get("needs", "").split()],
                           "follows": [int(x) for x in r.get("follows", "").split()]}
                if r.get("group") and r["kind"] == "flag":
                    GROUPS.setdefault(r["group"], []).append(i)
    return flags, events, finfo, einfo


LOCAL_INFO = {}     # bit -> [{"map", "name", "status", "evidence"}]: kind `local` rows (area-local scratch, per map)
GROUPS = {}         # group name -> [bit]: flags.tsv `group` column
KNOWN_FLAGS, KNOWN_EVENTS, FLAG_INFO, EVENT_INFO = load_flag_names()


def local_name(i, map_id):
    """The per-map meaning of an area-local bit on map `map_id` ("a101b"; a row for "a101" covers every
    variant letter), or None."""
    for r in LOCAL_INFO.get(i, []):
        if r["map"] == map_id or (len(r["map"]) == 4 and map_id.startswith(r["map"])):
            return r
    return None

# What the field scripts do with each flag / event byte (tools/gamedata/scriptflags.py -> tables/script_flags.tsv):
# a lead, not a name -- used where names/flags.tsv has no row.
SCRIPT_FLAGS_TSV = paths.table("script_flags.tsv")


def load_script_flags(path=SCRIPT_FLAGS_TSV):
    """-> ({flag: row}, {event offset: row}) from tables/script_flags.tsv (empty when it is missing)."""
    flags, events = {}, {}
    if not os.path.exists(path):
        return flags, events
    with open(path, encoding="utf-8") as f:
        head = f.readline().rstrip("\n").split("\t")
        for line in f:
            r = dict(zip(head, line.rstrip("\n").split("\t")))
            (flags if r["kind"] == "flag" else events)[int(r["id"], 0)] = r
    return flags, events


SCRIPT_FLAGS, SCRIPT_EVENTS = load_script_flags()


def script_hint(kind, i):
    """'[script] part A · set in me002a:a25 (Pirate Isle)' -- what the scripts do with an unnamed flag/event."""
    r = (SCRIPT_FLAGS if kind == "flag" else SCRIPT_EVENTS).get(i)
    if r is None:
        return ""
    bits = []
    if r["part"]:
        bits.append("part " + r["part"])
    if r["set_in"]:
        bits.append("set in " + r["set_in"].split(" ")[0] + (" +%d" % (int(r["n_set"]) - 1) if int(r["n_set"]) > 1 else ""))
    elif r["cleared_in"]:
        bits.append("cleared in " + r["cleared_in"].split(" ")[0])
    else:
        bits.append("only tested (%s)" % r["n_test"])
    if r["zone"] == "shared":
        bits.append("shared by several areas")
    elif r["areas"]:
        bits.append("(%s)" % r["areas"].split(" +")[0])
    return "[script] " + " · ".join(bits)


# The flag array's block map (names/flag_blocks.tsv, hand-edited with evidence) and the minimap blocks
# (tables/minimaps.tsv, tools/gamedata/minimaps.py): what a bit is when nothing names it.
FLAG_BLOCKS_TSV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "names", "flag_blocks.tsv")
MINIMAPS_TSV = paths.table("minimaps.tsv")


def _load_rows(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        head = f.readline().rstrip("\n").split("\t")
        return [dict(zip(head, ln.rstrip("\n").split("\t"))) for ln in f if ln.strip()]


FLAG_BLOCKS = _load_rows(FLAG_BLOCKS_TSV)
MINIMAPS = [r for r in _load_rows(MINIMAPS_TSV) if r.get("kind", "").startswith("minimap")]


# Collectibles (tools/gamedata/collectibles.py): discoveries, Moonfish, Chams -- flag -> rows.
def _by_flag(rows, key="flag"):
    out = {}
    for r in rows:
        out.setdefault(int(r[key]), []).append(r)
    return out


DISCOVERIES = _load_rows(paths.table("discoveries.tsv"))
MOONFISH = _load_rows(paths.table("moonfish.tsv"))
CHAMS = _load_rows(paths.table("chams.tsv"))
_DISC, _DISC_LATE = _by_flag(DISCOVERIES), _by_flag(DISCOVERIES, "late_flag")
_FISH, _CHAM = _by_flag(MOONFISH), _by_flag(CHAMS)
CREW = _load_rows(paths.table("crew.tsv"))
_CREW_J, _CREW_A = _by_flag(CREW, "joined_flag"), _by_flag(CREW, "active_flag")
# World map exploration grid (src/game/field/map/fld_map_world.c): wmapLand[i][j] = flag 0x520 + n, n counting from i = 11, j = 13
# down to i = 0, j = 0 -> flag = 0x520 + (11 - i) * 14 + (13 - j); 12 rows x 14 columns.
WMAP_BASE, WMAP_ROWS, WMAP_COLS = 0x520, 12, 14


def wmap_cell(i):
    """(row, col) of world-map grid flag i (wmapLand[row][col] in fld_map_world.c), or None."""
    n = i - WMAP_BASE
    if not 0 <= n < WMAP_ROWS * WMAP_COLS:
        return None
    return WMAP_ROWS - 1 - n // WMAP_COLS, WMAP_COLS - 1 - n % WMAP_COLS


def collectible_hint(i):
    """'[discovery #17] Name' / '[moonfish] a004a (Sailors' Island)' / '[cham #12] Cham, me235a' or ''."""
    if i in _DISC:
        r = _DISC[i][0]
        return "[discovery #%s found] %s -- %s" % (r["index"], r["name"], r["subtitle"])
    if i in _DISC_LATE:
        r = _DISC_LATE[i][0]
        return "[discovery #%s found late] %s (past its story deadline %s)" % (r["index"], r["name"], r["deadline"])
    if i in _FISH:
        return "[moonfish] %s" % ", ".join("%s (%s)" % (r["map"], r["area"]) for r in _FISH[i])
    if i in _CREW_J:
        r = _CREW_J[i][0]
        return "[crew #%s joined] %s (shares a post with %s)" % (r["number"], r["name"], r["post_partner"])
    if i in _CREW_A:
        r = _CREW_A[i][0]
        return "[crew #%s active] %s (on duty; partner %s off)" % (r["number"], r["name"], r["post_partner"])
    if wmap_cell(i):
        return "[world map explored] grid row %d col %d (of 12 x 14)" % wmap_cell(i)
    if i in _CHAM:
        r = _CHAM[i][0]
        return "[cham #%s] %s -- %s" % (r["number"], r["item"], ", ".join(sorted({x["area"] for x in _CHAM[i]})))
    return ""


def block_hint(i):
    """'[minimap] a101b floor 0 (Valuan Battleship) row 15 col 5' or '[block] Discoveries ...' or ''."""
    for r in MINIMAPS:
        lo = int(r["base"])
        if lo <= i < lo + 256:
            o = i - lo
            return "[minimap] %s floor %s (%s) row %d col %d" % (r["maps"], r["floor"], r["area"], o // 16, o % 16)
    for r in FLAG_BLOCKS:
        if int(r["lo"]) <= i <= int(r["hi"]) and r["group"] not in ("story", "chests"):
            return "[block %s-%s] %s (%s)" % (r["lo"], r["hi"], r["block"], r["status"])
    return ""


def _label(known, info, kind, i):
    if kind == "flag" and i not in known and collectible_hint(i):
        return collectible_hint(i)
    name, hint = known.get(i, ""), script_hint(kind, i) or (block_hint(i) if kind == "flag" else "")
    if name and hint and info.get(i, {}).get("status") in ("likely", "candidate"):
        return "%s  | %s" % (name, hint)        # a guess: show what the scripts say next to it
    return name or hint


def flag_label(i):
    """names/flags.tsv name (plus the script lead while it is only likely/candidate), else the lead, else ''."""
    return _label(KNOWN_FLAGS, FLAG_INFO, "flag", i)


def event_label(o):
    return _label(KNOWN_EVENTS, EVENT_INFO, "event", o)


def chara_off(i):
    return CHARA_BASE + CHARA_SIZE * i


def all_fields():
    """Every named scalar field as Field(path, abs offset, ...), in payload order."""
    out = []
    for i, cn in enumerate(CHARA_NAMES):
        b = chara_off(i)
        for suf, rel, fmt, kind, label, ev in CHARA_FIELDS + CHARA_RAW:
            out.append(Field(cn + "." + suf, b + rel, fmt, kind, label, ev))
    for pfx, b in (("cur", BLOCK_CUR), ("saved", BLOCK_SAVED)):
        for suf, rel, fmt, kind, label, ev in BLOCK_FIELDS:
            out.append(Field(pfx + "." + suf, b + rel, fmt, kind, label, ev))
        for k in range(4):
            out.append(Field("%s.party%d" % (pfx, k), b + k, "b", "chara", "Party slot %d" % (k + 1),
                             "code party_items.c gCharaWork.party[4]: character ids ascending, -1 empty"))
    for suf, rel, fmt, kind, label, ev in SHIP_FIELDS:
        out.append(Field("ship." + suf, SHIP_BASE + rel, fmt, kind, label, ev))
    for suf, off, fmt, kind, label, ev in TOP_FIELDS:
        out.append(Field("top." + suf, off, fmt, kind, label, ev))
    out.sort(key=lambda f: f.off)
    return out


# aliases accepted by `set` (key -> path)
ALIASES = {"gold": "cur.gold", "area": "top.area", "play_seconds": "top.play_seconds",
           "ship": "ship.id"}
