"""Who makes which sound, and what to call it, read from the game's own tables and scripts.

    gamesounds.collect() -> {"sounds": {name: {...}}, "enemies": {id: [...]}}

A sound's name is that of its file ("ko0036", "b7025512", "141") or bank and number ("b7000000_50").  Each has
  title   what to call it
  basis   "code"   the game's program says who or what plays it
          "scene"  a script plays it: named after the place or the story event
          "guess"  neither says; the title is a description
  uses    [{who, id, does}]   people and enemies in battle; `id` of an enemy is the one in the enemy list
  places  [{area, name, event}]  the maps whose scripts load it

Where a fight's sounds come from.  Beside each fighter's model are two tables; <model>0.std lists what happens in a step (4 is
the attack, 14 going down) and in which 30th of a second.  Order 54 there starts a noise: a number that goes through
sndVoiceIdTable to a sound of bank b7000000, or of one of the voice banks stvNN, of which a fight loads one pair.  Order 59 waits
for spoken words, a recording: 5500 + n when boss n comes, 5600 + n when it goes down, and one for each special move.
"""
import collections
import functools
import os
import re
import struct

import datatab
import disc
import dsp
import saveedit_map
import scriptflags
import sctdis
import sfx
import aklz
import paths
import sot

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GUESSES = os.path.join(ROOT, "names", "sound_guesses.tsv")
MODELS = os.path.join(aklz.DEFAULT_ROOT, "decomp", "bchara")

NUMBERS = (paths.at(0x802DE630), 190)                 # sndVoiceIdTable
LIKE_SPELLS = (paths.at(0x802ACF38), 10)              # btlEff1DMap: special move -> the spell whose words it borrows
FPS = 30.0
SOUND, WORDS = 54, 59
SYSTEM, VOICES, NOISES = 1, 3, 7
KEEPS_THE_SET, ONE_OF = 1, 6
SPECIAL, OTHER, ENTRANCE = 29, 30, 0
DOES = {4: "attack", 5: "ranged attack", 8: "critical hit", 11: "hurt", 32: "hurt badly", 14: "defeated", 15: "gets up",
        23: "uses an item", 20: "runs away", 21: "gets ready"}
BLOWS = ["attack", "ranged attack", "dodge", "critical hit", "guard"]
COMMON_SET = {"attack": 0x21, "ranged attack": 0x27, "dodge": 0x39, "critical hit": 0x28, "guard": 0x19}
HEROES = ["Vyse", "Aika", "Fina", "Drachma", "Enrique", "Gilder"]
FIRST_VOICE = [0, 0, 0, 0, 2, 4]            # the last place in the party is shared by three, each with a pair of banks
SPOKEN = {41: "focus", 50: "uses an item", 51: "gets ready for a move", 52: "runs away", 53: "wins alone", 54: "wins", 55: "wins",
          56: "wins", 57: "wins, badly hurt", 61: "calls the crew"}
SYSTEM_SOUNDS = {0: "Menu: move", 2: "Menu: choose", 3: "Menu: not possible", 7: "Menu: back", 22: "Menu: change moonstone colour"}
# sndStvBankBaseFromEnemies, sndTrackForSoundId (snd_voice.c)
VOICE_BANK = {132: 6, 151: 6, 155: 12, 145: 12, 146: 12, 147: 14, 140: 18, 152: 18, 153: 18, 157: 24, 141: 26, 149: 28, 158: 34,
              163: 34, 168: 34, 173: 34, 178: 40, 183: 40, 188: 40, 193: 46, 198: 52, 208: 52, 213: 58, 218: 58, 223: 58, 233: 64, 238: 70}
MOVE_WORDS = {
    0: 3900, 1: 1400, 2: 5200, 4: 2200, 5: 4700, 7: 4300, 8: 4301, 9: 2600, 11: 5100, 12: 1800, 13: 800, 15: 1300, 17: 3000,
    19: 2701, 20: 300, 21: 2700, 22: 503, 23: 4500, 24: 4600, 25: 5000, 26: 1900, 27: 3200, 28: 600, 29: 600, 30: 4100, 31:
    2201, 32: 2202, 33: 2202, 34: 2602, 36: 4400, 37: 300, 38: 1700, 39: 900, 40: 200, 41: 2400, 42: 4200, 43: 3300, 44:
    2300, 45: 3500, 46: 4801, 47: 302, 48: 3400, 49: 600, 50: 600, 51: 1004, 52: 1300, 53: 1001, 54: 4000, 55: 2603, 56: 901,
    57: 2301, 58: 2604, 59: 4000, 60: 4900, 61: 2203, 62: 600, 63: 301, 64: 201, 65: 4800, 66: 1001, 67: 604, 68: 600, 69:
    600, 70: 500, 71: 501, 72: 2500, 73: 600, 74: 602, 75: 901, 76: 5400, 77: 5800, 78: 600, 79: 2501, 80: 2501, 81: 2500,
    82: 600, 83: 3600, 84: 3700, 86: 4802, 87: 600, 88: 600, 89: 600, 90: 3300, 92: 1100, 93: 1100, 94: 3500, 96: 701, 97:
    700, 98: 601, 99: 2900, 100: 2800, 106: 601, 107: 601, 108: 601, 109: 601, 110: 601, 111: 601, 113: 601, 114: 605, 115:
    601, 119: 5100, 160: 2601, 162: 502, 170: 1200, 180: 1000, 181: 1003, 182: 1002, 183: 1001, 184: 1001, 190: 2100, 191:
    1500, 200: 600, 201: 600, 210: 100, 211: 100, 212: 100, 213: 100, 220: 3100, 230: 5300, 250: 1600, 251: 1600, 260: 2000,
    270: 400, 271: 400, 280: 6600, 281: 6100, 282: 6101, 283: 6400, 284: 6000, 285: 6001, 286: 6002, 287: 6003, 288: 6800,
    289: 6801, 290: 6700, 291: 6702, 292: 6500, 293: 6501, 294: 6502, 295: 6502, 296: 6502, 297: 6200, 298: 6201, 299: 6202,
    300: 6203, 301: 6204, 302: 6300, 303: 6301, 304: 6302, 305: 6303, 306: 6304, 308: 6101
}
NAMES_OF_HITS, BY_HIT = paths.at(0x802E6F68), (paths.at(0x802E6ACC), 25)         # ship battles: the names of spells, and what each plays


# ------------------------------------------------------------------------------------------------ the tables of a fighter

@functools.lru_cache(None)
def _files():
    return {name.lower(): name for name in os.listdir(MODELS)}


@functools.lru_cache(None)
def cues(name):
    """[(order, step, number, data)] of <name>.std"""
    if name + ".std" not in _files():
        return []
    buf = aklz.load(os.path.join(MODELS, _files()[name + ".std"]))
    out, at = [], 16
    while at + 16 <= len(buf):
        order, kind, _link, size, offset = struct.unpack_from(">hhIII", buf, at)
        if order < 0:
            break
        if kind == 3:
            data = buf[16 + offset:16 + offset + size]
            step, _, number = struct.unpack_from(">3h", data)
            out.append((order, step, number, data))
        at += 16
    return out


def model_of(number, names):
    """An enemy's own model; without one, that of the level before it, or of another with the same name."""
    def own(n):
        stem = "mb%03d" % n if n < 128 else "mg%03d" % (n - 128)
        return stem if stem + ".mld" in _files() else None

    n = number
    while n >= (128 if number >= 128 else 0):
        if own(n):
            return own(n)
        n -= 1
        if names.get(n) != names[number] and number >= 128:
            break
    return next((own(o) for o, name in sorted(names.items()) if name == names[number] and own(o)), None)


class Voice:
    """Turns the numbers of a table into sounds, as they are for one fighter."""

    def __init__(self, numbers, bank):
        self.numbers, self.bank = numbers, bank

    def of(self, place, which):
        number = self.numbers[which] if 0 <= which < len(self.numbers) else -1
        if number < 0:
            return []
        if place == VOICES:                    # two takes of each; a few numbers are not in their fight's bank
            return ["%s_%d" % (b, number) for b in ("stv%02d" % (self.bank + take) for take in (0, 1)) if number < sfx.count(b)]
        bank = "s1000000" if place == SYSTEM else "b7000000"
        return ["%s_%d" % (bank, number)] if number < sfx.count(bank) else []


def noises(table, voice, special_names):
    """[(what it does, sound)]"""
    out = []
    for order, step, number, data in cues(table):
        if order != SOUND:
            continue
        does = DOES.get(step)
        if step == SPECIAL and number in special_names:
            does = special_names[number]
        elif (step, number) == (OTHER, ENTRANCE):
            does = "enters"
        way, _at, _limit, place, first, _level, second, third = struct.unpack_from(">8h", data, 0x18)
        if not does or way == KEEPS_THE_SET:
            continue
        for which in [first] + ([w for w in (second, third) if w] if way == ONE_OF else []):
            out += [(does, s) for s in voice.of(place, which)]
    return out


def blows(table, voice):
    """[(what it does, sound)]: what this one's blows, dodges and guard sound like"""
    which = dict(COMMON_SET)
    for order, step, _number, data in cues(table):
        if order == SOUND and step == 0:
            hit, guard, far = struct.unpack_from(">3h", data, 0x24)
            which.update({"attack": hit, "critical hit": hit + 1, "guard": guard, "ranged attack": far})
            break
    return [(does + " lands" if does in ("attack", "ranged attack", "critical hit") else does, s)
            for does, n in which.items() for s in voice.of(NOISES, n)]


def speaks(table, step):
    return any(order == WORDS and at == step for order, at, _n, _d in cues(table))


def _names(table):
    with open(paths.table(table + ".tsv"), encoding="utf-8") as f:
        head = [h.strip() for h in f.readline().rstrip("\n").split("\t")]
        return [dict(zip(head, (c.strip() for c in ln.rstrip("\n").split("\t")))) for ln in f if ln.strip()]


def battle(there):
    """(uses {sound: [{who, id, does}]}, enemies {id: [{does, sound}]})"""
    numbers = struct.unpack(">%dh" % NUMBERS[1], datatab.read(NUMBERS[0], NUMBERS[1] * 2))
    actions = {int(r["index"]): r["name"] for r in _names("actions")}
    special_names = {row - disc.ACTION_SKILL_SHIFT: name for row, name in actions.items() if row >= disc.ACTION_SKILL_SHIFT and name}
    borrowed = dict(struct.iter_unpack(">2i", datatab.read(LIKE_SPELLS[0], LIKE_SPELLS[1] * 8)))
    files = {e["id"]: e for e in disc.init_files()}
    english = disc.english_names()
    names = {}
    for number, e in files.items():
        jp = disc.decode_name(e["buf"])
        names[number] = english.get(jp) or jp
    uses, enemies = collections.defaultdict(list), {}

    def add(who, number, found):
        seen, mine = set(), []
        for does, sound in found:
            if (does, sound) in seen or (sfx_free(sound) and sound not in there):
                continue
            seen.add((does, sound))
            mine.append({"does": does, "sound": sound})
            uses[sound].append({"who": who, "id": number, "does": does})
        return mine

    def words_of(action):
        """The recording of a special move."""
        return "ko%04d" % borrowed[action] if action in borrowed else "b702%04d" % MOVE_WORDS[action] if action in MOVE_WORDS else None

    for number, who in enumerate(HEROES):
        voice = Voice(numbers, FIRST_VOICE[number])
        found = noises("ma%03d0" % number, voice, {})
        found += [(does, str((number + 1) * 100 + n)) for n, does in SPOKEN.items()]
        found += [(does + " lands" if k in (0, 1, 3) else does, s) for k, does in enumerate(BLOWS)
                  for s in voice.of(NOISES, 0x18 if does == "guard" else number * 4 + k)]
        add(who, None, found)
    for number, e in sorted(files.items()):
        model = model_of(number, names)
        voice = Voice(numbers, VOICE_BANK.get(number, 0))
        mine = {a for op, a, _b in disc.parse_actions(e["buf"]) if op == 1}
        found = noises(model + "0", voice, {n: special_names[n] for n in mine if n in special_names}) if model else []
        found += [(special_names[a], words_of(a)) for a in sorted(mine) if a in special_names and words_of(a)]
        if number >= 128 and model:
            for step, first, does in ((OTHER, 5500, "enters"), (14, 5600, "defeated")):
                if speaks(model + "0", step):
                    found.append((does, "b702%04d" % (first + number - 128)))
        found += blows(model + "0", voice) if model else []
        found += [("casts " + actions[a - disc.ACTION_MAGIC_BASE], "ko%04d" % (a - disc.ACTION_MAGIC_BASE)) for a in sorted(mine)
                  if disc.ACTION_MAGIC_BASE <= a < disc.ACTION_MAGIC_BASE + 36]
        enemies[number] = add(names[number], number, found)
    return uses, enemies, special_names, words_of


def sfx_free(sound):
    """A recording, not a sound out of a bank."""
    return "_" not in sound


# ------------------------------------------------------------------------------------------------ the scripts

def script_uses(there):
    """{bank or recording: [{area, name, event}]} from every script that loads it"""
    out = collections.defaultdict(dict)
    for name in sctdis.all_names():
        s = sctdis.load(name)
        if s["debug"]:
            continue
        m = re.match(r"me(\d+)(\w)", s["file"], re.I)
        area = "a%s%s" % (m[1], m[2].lower())
        place = scriptflags.area_name(int(m[1]), m[2].lower())
        for label in s["labels"]:
            event = re.search(r"me\w{4}([a-z]\d\d)$", label["name"], re.I)
            for i in label["insns"]:
                for word in re.findall(r'"([A-Za-z]\w{2,9})(?:\.[pP]\d\d)?"', i["text"]):
                    word = word.lower()
                    word = word if word in there else word[:-1] if word[-1] == "s" and word[:-1] in there else None
                    if word:
                        out[word].setdefault((area, event[1].lower() if event else ""),
                                             {"area": area, "name": place, "event": event[1].lower() if event else ""})
    return {k: sorted(v.values(), key=lambda p: (p["area"], p["event"])) for k, v in out.items()}


def story_events():
    """{"a05": [name of the story flag that event sets]}"""
    out = collections.defaultdict(list)
    for i, r in saveedit_map.SCRIPT_FLAGS.items():
        info = saveedit_map.FLAG_INFO.get(i)
        if info and info.get("beat"):
            for where in r["set_in"].split():
                m = re.search(r"([a-l]\d\d)$", where.split(":")[-1])
                if m and info["name"] not in out[m[1]]:
                    out[m[1]].append(info["name"])
    return out


def guesses():
    out = {}
    with open(GUESSES, encoding="utf-8") as f:
        for ln in f:
            if ln.strip() and not ln.startswith("#"):
                c = [x.strip() for x in ln.rstrip("\n").split("\t")]
                out[c[0]] = {"title": c[1], "why": c[2] if len(c) > 2 else ""}
    return out


# ------------------------------------------------------------------------------------------------ names

def _battle_title(uses):
    """"Soldier: attack", or what most of them do and how many share it"""
    who = list(dict.fromkeys(u["who"] for u in uses))
    does = collections.Counter(u["does"] for u in uses).most_common(1)[0][0]
    if len(who) == 1:
        return "%s: %s" % (who[0], ", ".join(list(dict.fromkeys(u["does"] for u in uses))[:2]))
    if len(who) == 2:
        return "%s and %s: %s" % (who[0], who[1], does)
    return "%s (%d fighters)" % (does[0].upper() + does[1:], len(who))


def _ship_spells():
    out = {}
    pointers = lambda at, n: struct.unpack(">%dI" % n, datatab.read(at, n * 4))
    if paths.VERSION == paths.EUROPE:
        spells = sot.strings("SbMagicOrder")
    else:
        spells = [paths.text(datatab.read(p, 24).split(b"\0")[0]) if p else "" for p in pointers(NAMES_OF_HITS, BY_HIT[1])]
    for name, at in zip(spells, pointers(*BY_HIT)):
        name = name.strip()
        if not name or not at:
            continue
        voice, effect = struct.unpack(">2b", datatab.read(at + 5, 2))
        noise = struct.unpack(">b", datatab.read(at + 10, 1))[0]
        sound = "f7000000_%d" % noise if noise >= 0 else "f71000%02d" % voice if voice >= 0 else "f30000%02d_0" % effect if effect >= 0 else None
        if sound and name:
            out.setdefault(sound, name)
    return out


def collect():
    there = {re.sub(r"_[lr]$", "", f.rsplit(".", 1)[0].lower()) for f in os.listdir(dsp.SOUND)}
    uses, enemies, special_names, words_of = battle(there)
    places, events, said = script_uses(there), story_events(), guesses()
    magic = {int(r["index"]): r["name"] for r in _names("magic")}
    crew = {int(r["number"]) + 1: r["name"] for r in _names("crew")}
    ship = _ship_spells()
    moves = collections.defaultdict(list)
    for a, name in special_names.items():
        if words_of(a) and words_of(a).startswith("b702") and name not in moves[words_of(a)]:
            moves[words_of(a)].append(name)
    pairs = collections.defaultdict(list)
    names = {n: u for n, u in ((x["id"], x["who"]) for v in uses.values() for x in v) if n is not None}
    for number, base in VOICE_BANK.items():
        if names.get(number) and names[number] not in pairs[base]:
            pairs[base].append(names[number])
    grunts = {}                             # the first three heroes' are at the same place in every pair of banks
    for n in range(sfx.count("stv00")):
        does = ["%s: %s" % (u["who"], u["does"]) for u in uses.get("stv00_%d" % n, []) if u["id"] is None and u["who"] in HEROES[:3]]
        if does:
            grunts[n] = does[0]
    owners = collections.defaultdict(list)  # b702RRnn: RR is one speaker
    for sound, who in uses.items():
        if re.fullmatch(r"b702\d{4}", sound) and int(sound[4:6]) < 55:
            owners[sound[4:6]] += [u["who"] for u in who if u["who"] not in owners[sound[4:6]]]

    def title(sound):
        bank, _, n = sound.partition("_")
        n = int(n) if n else None
        part = "" if n is None or sfx.count(bank) == 1 else ", part %d" % (n + 1)
        if sound in said or bank in said:
            return said.get(sound, said.get(bank))["title"], "guess"
        if bank.startswith("ko"):
            return "Spell or move: " + magic.get(int(bank[2:]), "?"), "code"
        if sound in moves:
            return "Special move: " + ", ".join(moves[sound][:3]), "code"
        if uses.get(sound):
            return _battle_title(uses[sound]), "code"
        if sound in ship:
            return "Ship battle: " + ship[sound], "code"
        if bank == "s1000000":
            return SYSTEM_SOUNDS.get(n, "Common sound %d" % n), "code" if n in SYSTEM_SOUNDS else "guess"
        if re.fullmatch(r"cr\d{3}", bank):
            return "Crew: %s%s" % (crew.get(int(bank[2:]), "attack %s" % bank[2:]), part), "code"
        m = re.fullmatch(r"e6([a-z])(\d{3})", bank)
        if m:
            event = "%s%02d" % (m[1], int(m[2]))
            flag = saveedit_map.FLAG_INFO.get(scriptflags.PARTS.index(m[1]) * scriptflags.PART_SIZE + int(m[2]) if int(m[2]) < 50 and m[1] in scriptflags.PARTS else -1, {})
            about = events.get(event) or ([flag["name"]] if flag.get("beat") else [])
            where = (places.get(bank) or [{"name": ""}])[0]["name"]
            what = about[0] if about else "%s, event %s" % (where, event) if where else "event %s" % event
            return "Scene: %s%s" % (what, part), "scene"
        if bank.startswith("stv"):
            number = int(bank[3:])
            who = pairs.get(number - number % 2)
            if n in grunts:
                return "%s (voice set %d)" % (grunts[n], number), "code"
            return "Voice in the fight with %s, %d" % (" or ".join(who[:2]), n + 1) if who else "Voice set %d, voice %d" % (number, n + 1), "code" if who else "guess"
        found = places.get(bank)
        if found:
            where = list(dict.fromkeys(p["name"] for p in found if p["name"]))
            kind = {"m0": "Music", "m5": "Sounds", "k8": "Sounds", "f3": "Ship battle effect", "f7": "Ship battle scene"}.get(bank[:2], "Sounds")
            return "%s: %s%s%s" % (kind, " and ".join(where[:2]), " and %d more" % (len(where) - 2) if len(where) > 2 else "", part), "scene"
        if bank == "b7000000":
            return "Battle noise %d" % n, "guess"
        if re.fullmatch(r"b702\d{4}", bank):
            number = int(bank[4:])
            if 5500 <= number < 5700 and names.get(number % 100 + 128):
                return "%s: %s" % (names[number % 100 + 128], "enters" if number < 5600 else "defeated"), "code"
            who = owners.get(bank[4:6])
            return ("%s: battle voice %d" % (" or ".join(who[:2]), number % 100 + 1) if who else "Battle voice %d" % number), "guess"
        if bank[0] == "f":
            return ("Ship battle noise %d" % n if bank == "f7000000" else "Ship battle %s %s%s" % ("effect" if bank[1] == "3" else "scene", bank[-3:].lstrip("0") or "0", part)), "guess"
        if bank[0] == "k":
            return "Place sounds %s%s" % (bank[1:4], part), "guess"
        return "Not named yet", "guess"

    everything = sorted(b for b in there if b != "tone")
    out = {}
    for bank in everything:
        recording = os.path.exists(os.path.join(dsp.SOUND, bank + ".info")) is False
        for n in [None] if recording or bank.startswith("m0") else range(sfx.count(bank)):
            sound = bank if n is None else "%s_%d" % (bank, n)
            name, basis = title(sound)
            out[sound] = {"title": name, "basis": basis, "bank": bank, "uses": uses.get(sound, []), "places": places.get(bank, []),
                          "events": sorted({(events.get(p["event"]) or [""])[0] for p in places.get(bank, [])} - {""})}
            why = said.get(sound, said.get(bank, {})).get("why")
            if why:
                out[sound]["why"] = why
    return {"sounds": out, "enemies": enemies}
