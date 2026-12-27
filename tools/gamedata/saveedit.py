#!/usr/bin/env python3
"""Skies of Arcadia Legends save editor / inspector (GameCube .gci of the American, Japanese and European version).  Stdlib only.

    saveedit.py list   [--card DIR]                       # every save on the card (slot, place, level, play time)
    saveedit.py show   FILE|N  [--raw] [--card DIR]       # party, stats, equipment, gold, inventory, ship
    saveedit.py set    FILE|N  --out F|--out-dir D  KEY=VALUE ...
    saveedit.py diff   A B  [--card DIR]                  # field-level diff; unnamed bytes by offset; flags by bit
    saveedit.py fields                                    # the field map with the evidence for each field

FILE is a .gci path, or a number N = the file suffix (`.001` -> `1`) looked up on --card, or `A1` / `B3` = that
suffix on Dolphin's Card A / Card B.  `--card` takes a dir or the letter A / B.  Without --card, `list` shows
both of Dolphin's cards and a plain N is looked up on Card A, then Card B.  Nothing is ever written in place unless `--in-place` is
given (a timestamped backup is made first); the usual form is `--out FILE` / `--out-dir DIR`.  These two refuse the
original itself, and back up any other file they replace.

`set` keys (names are case-insensitive; item / equipment by NAME or by global id, `#123` also works):
    vyse.level=50  vyse.exp=100000  vyse.hp=3000  vyse.hpmax=3000  vyse.mp=40  vyse.mpmax=40
    vyse.power=300  (will vigor agile quick)  vyse.maglevel_red=6  vyse.magexp_red=2000
    vyse.weapon="Sky Cutlass"  vyse.armor=...  vyse.accessory=...
    gold=999999    area=18    play_seconds=3600    cur.party0=0  (party slots 0..3, -1 empty)
    item."Sacri Crystal"=99      (count 0 removes; the right category is chosen by the item id)
    saved.item.NAME=N            (the split-party copy of the inventory)
    ship=Delphinus  ship.hp=36000  ship.weapon0="Standard Cannon"  ship.part0=...
    raw:0x16B0:i=18   (any unnamed offset: B b H h I i f)     flag.1032=1     event.0x38=5
Run `saveedit.py fields` for every named path.  `level` only writes the level byte: the exp-per-level
curve lives on the disc (gPartyTables), not in the DOL, so keep level and exp consistent by hand.

What this tool does not prove: the meaning of the fields `show --raw` lists as unk*, the `counter*`
fields, ship `hp`, the event block and every gGameFlags bit / event byte not named in names/flags.tsv.  It validates
the checksum and the GCI wrapper, not the game's own semantics (a hand-edited save the game's
saveDataUnpack accepts can still be nonsensical: e.g. an armor id in the weapon slot is refused here
but a character who cannot equip an item only gets a warning).
"""
import argparse
import datetime
import glob
import os
import shutil
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import saveedit_map as M  # noqa: E402
import paths  # noqa: E402
import sot  # noqa: E402

ROOT = paths.ROOT
CARD_FOLDERS = {paths.AMERICA: "USA", paths.JAPAN: "JAP", paths.EUROPE: "EUR"}


def dolphin():
    """Dolphin's folder with the memory cards: the first that exists of the usual places on Linux, macOS and Windows."""
    home = os.path.expanduser("~")
    places = [os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"), "dolphin-emu", "GC"),
              os.path.join(home, ".var", "app", "org.DolphinEmu.dolphin-emu", "data", "dolphin-emu", "GC"),
              os.path.join(home, "Library", "Application Support", "Dolphin", "GC"),
              os.path.join(os.environ.get("APPDATA") or home, "Dolphin Emulator", "GC"),
              os.path.join(home, "Documents", "Dolphin Emulator", "GC")]
    return next((p for p in places if os.path.isdir(p)), places[0])


def card(version, slot):
    return os.path.join(dolphin(), CARD_FOLDERS[version], "Card " + slot)


DEFAULT_CARD, DEFAULT_CARD_B = card(paths.VERSION, "A"), card(paths.VERSION, "B")        # of the version of the disc
DOLPHIN_CARDS = {"A": DEFAULT_CARD, "B": DEFAULT_CARD_B}


def card_dirs(card):
    """--card value -> the card dirs to look in: None = Dolphin's Card A then Card B; `A` / `B` = that card; else a dir."""
    if card is None:
        return [DEFAULT_CARD, DEFAULT_CARD_B]
    return [DOLPHIN_CARDS.get(card.upper(), card) if len(card) == 1 else card]
GCI_HDR = 0x40
PAYLOAD_AT = GCI_HDR + 0x1440          # in the .gci file
GCI_SIZE = GCI_HDR + 0x6000
MAGIC = b"EA_LEGEND v1.01\0"
PROTECTED_DIR_MARK = "soa-dolphin-saves-backup"   # a backup of real saves: never write there


class SaveError(Exception):
    pass


# ------------------------------------------------------------------ name tables
def _load_tsv(name):
    path = paths.table(name + ".tsv")
    names = []
    try:
        with open(path, encoding="utf-8") as fh:
            rows = [ln.rstrip("\n").split("\t") for ln in fh]
    except OSError:
        return [], []
    hdr = [h.strip() for h in rows[0]]
    ni = hdr.index("name") if "name" in hdr else 2
    for r in rows[1:]:
        r = [c.strip() for c in r]
        if len(r) > ni:
            names.append(r)
    return names, hdr


def _col(rows_hdr, col):
    rows, hdr = rows_hdr
    ci = hdr.index(col)
    return [r[ci] if len(r) > ci else "" for r in rows]


_ITEM_TABLES = [("weapons", 0, "weapon"), ("armor", 80, "armor"), ("accessories", 160, "accessory"),
                ("items", 240, "item"), ("key_items", 320, "key_item"), ("ship_weapons", 400, "ship_weapon"),
                ("ship_parts", 440, "ship_part"), ("ship_items", 480, "ship_item")]
_cache = {}


def item_names():
    """global item id -> name ('' when the table has a dummy slot)."""
    if "items" not in _cache:
        d = {}
        for tbl, base, _cat in _ITEM_TABLES:
            rows, hdr = _load_tsv(tbl) or ([], [])
            ni = hdr.index("name") if "name" in hdr else 2
            for k, r in enumerate(rows):
                d[base + k] = r[ni]
        _cache["items"] = d
    return _cache["items"]


def item_table(cat):
    for tbl, base, c in _ITEM_TABLES:
        if c == cat:
            return tbl, base
    raise KeyError(cat)


def item_category(gid):
    """ItemGetCategory: 0..7 by id range (party_items.c)."""
    for lim, c in ((80, 0), (160, 1), (240, 2), (320, 3), (400, 4), (440, 5), (480, 6), (510, 7)):
        if 0 <= gid < lim:
            return c
    return -1


def item_name(gid):
    if gid == -1:
        return "(none)"
    n = item_names().get(gid, "")
    return "%s [%d]" % (n, gid) if n else "item#%d" % gid


def find_item(text, cats=None):
    """Resolve 'Name', 'Name [id]', '#id', or a bare integer to a global item id."""
    t = text.strip()
    if t in ("-1", "none", "(none)", ""):
        return -1
    if t.startswith("#"):
        t = t[1:]
    try:
        gid = int(t, 0)
        if gid not in item_names() and not (0 <= gid < 510):
            raise SaveError("item id %d out of range" % gid)
        return gid
    except ValueError:
        pass
    key = t.lower()
    if "[" in key:
        key = key.split("[")[0].strip()
    hits = [g for g, n in item_names().items() if n.lower() == key and (cats is None or item_category(g) in cats)]
    if not hits:
        hits = [g for g, n in item_names().items() if key and key in n.lower() and (cats is None or item_category(g) in cats)]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise SaveError("no item named %r%s" % (text, " in categories %s" % sorted(cats) if cats else ""))
    raise SaveError("item name %r is ambiguous: %s" % (text, ", ".join("%s [%d]" % (item_names()[g], g) for g in hits[:8])))


def party_names():
    if "party" not in _cache:
        rows, hdr = _load_tsv("party_chars") or ([], [])
        _cache["party"] = [r[2] for r in rows] or [n.capitalize() for n in M.CHARA_NAMES]
    return _cache["party"]


def ship_names():
    if "ships" not in _cache:
        rows, hdr = _load_tsv("player_ships") or ([], [])
        _cache["ships"] = [r[2] for r in rows]
    return _cache["ships"]


def find_dol():
    return paths.DOL if os.path.exists(paths.DOL) else None


def place_names():
    """savePlaceNames (75 string pointers) read from the DOL; {} if no DOL is around."""
    if "places" in _cache:
        return _cache["places"]
    names = {}
    if paths.VERSION == paths.EUROPE:
        _cache["places"] = dict(enumerate(sot.strings("savecommentTbl")))
        return _cache["places"]
    p = find_dol()
    if p:
        raw = open(p, "rb").read()
        offs = struct.unpack(">18I", raw[0:0x48])
        adrs = struct.unpack(">18I", raw[0x48:0x90])
        sizes = struct.unpack(">18I", raw[0x90:0xD8])

        def rd(addr, n):
            for o, a, s in zip(offs, adrs, sizes):
                if s and a <= addr < a + s:
                    return raw[o + addr - a:o + addr - a + n]
            return b""
        for i in range(75):
            ptr = rd(paths.at(0x802B9428) + 4 * i, 4)
            if len(ptr) < 4:
                break
            s = rd(struct.unpack(">I", ptr)[0], 40).split(b"\0")[0]
            try:
                names[i] = s.decode("shift_jis")
            except UnicodeDecodeError:
                names[i] = s.decode("latin-1")
    _cache["places"] = names
    return names


# ------------------------------------------------------------------ GCI
class Save:
    def __init__(self, raw, path=None):
        if len(raw) != GCI_SIZE:
            raise SaveError("%s: size %d, expected %d (a 3-block GCI)" % (path, len(raw), GCI_SIZE))
        self.version = bytes(raw[:6]).decode("ascii", "replace")
        if self.version not in paths.VERSIONS:
            raise SaveError("%s: not a Skies of Arcadia Legends save (game %r maker %r)" % (path, raw[:4], raw[4:6]))
        self.raw = bytearray(raw)
        self.path = path

    @classmethod
    def load(cls, path):
        with open(path, "rb") as fh:
            return cls(fh.read(), path)

    @property
    def p(self):
        return memoryview(self.raw)[PAYLOAD_AT:PAYLOAD_AT + M.PAYLOAD_SIZE]

    @property
    def name(self):
        return bytes(self.raw[8:0x28]).split(b"\0")[0].decode("ascii", "replace")

    def magic_ok(self):
        return bytes(self.p[:16]) == MAGIC

    def checksum(self):
        x = 0
        for (w,) in struct.iter_unpack(">I", bytes(self.p[:M.CHECKSUM_OFF])):
            x ^= w
        return x

    def stored_checksum(self):
        return struct.unpack_from(">I", self.p, M.CHECKSUM_OFF)[0]

    def checksum_ok(self):
        return self.checksum() == self.stored_checksum()

    def fix_checksum(self):
        struct.pack_into(">I", self.p, M.CHECKSUM_OFF, self.checksum())

    # ---- raw typed access
    def get(self, off, fmt):
        return struct.unpack_from(">" + fmt, self.p, off)[0]

    def put(self, off, fmt, v):
        struct.pack_into(">" + fmt, self.p, off, v)

    def bytes_at(self, off, n):
        return bytes(self.p[off:off + n])

    # ---- inventory
    def inv(self, base, cat_info):
        """[(slot, id, count)] of the non-empty slots of one category array."""
        _c, _n, rel, n, _first = cat_info
        out = []
        for k in range(n):
            o = base + rel + 4 * k
            gid, cnt = struct.unpack_from(">hb", self.p, o)
            if gid != -1:
                out.append((k, gid, cnt))
        return out

    def inv_all(self, base):
        d = {}
        for ci in M.INV_CATS:
            for _k, gid, cnt in self.inv(base, ci):
                d[gid] = cnt
        return d

    def inv_set(self, base, gid, count):
        cat = item_category(gid)
        ci = [c for c in M.INV_CATS if c[0] == cat]
        if not ci:
            raise SaveError("item id %d has no inventory category" % gid)
        _c, _n, rel, n, first = ci[0]
        if not 0 <= count <= 99:
            raise SaveError("count must be 0..99")
        free = None
        for k in range(n):
            o = base + rel + 4 * k
            cur = self.get(o, "h")
            if cur == gid:
                if count == 0:
                    struct.pack_into(">hbb", self.p, o, -1, 0, 0)
                else:
                    struct.pack_into(">hbb", self.p, o, gid, count, 0)
                return
            if cur == -1 and free is None:
                free = o
        if count == 0:
            return
        if free is None:
            raise SaveError("category %s is full (%d slots)" % (ci[0][1], n))
        struct.pack_into(">hbb", self.p, free, gid, count, 0)

    # ---- flags / events
    def flag(self, i):
        w = self.get(M.FLAGS_OFF + 4 * (i >> 5), "I")
        return (w >> (i & 31)) & 1

    def set_flag(self, i, v):
        if not 0 <= i < M.FLAGS_SIZE * 8:
            raise SaveError("flag %d out of range 0..%d" % (i, M.FLAGS_SIZE * 8 - 1))
        o = M.FLAGS_OFF + 4 * (i >> 5)
        w = self.get(o, "I")
        w = (w | (1 << (i & 31))) if v else (w & ~(1 << (i & 31)))
        self.put(o, "I", w & 0xFFFFFFFF)

    def flags_set(self):
        s = set()
        for wi in range(M.FLAGS_SIZE // 4):
            w = self.get(M.FLAGS_OFF + 4 * wi, "I")
            for b in range(32):
                if w >> b & 1:
                    s.add(wi * 32 + b)
        return s

    # ---- derived
    def stamp(self):
        y, mo, d, h, mi, s, wd = struct.unpack_from(">HBBBBBB", self.p, M.STAMP_OFF)
        return "%04d-%02d-%02d %02d:%02d:%02d" % (y, mo, d, h, mi, s)

    def lead_level(self):
        return self.get(M.chara_off(0) + 0x0B, "B")

    def play_time(self):
        s = self.get(0x31EC, "I")
        return "%d:%02d" % (s // 3600, s // 60 % 60)

    def place(self):
        pid = self.get(0x31E8, "H")
        return place_names().get(pid, "place#%d" % pid)

    def party_ids(self):
        return [self.get(M.BLOCK_CUR + k, "b") for k in range(4)]

    def write(self, path):
        self.fix_checksum()
        guard_out(path)
        with open(path, "wb") as fh:
            fh.write(self.raw)


def guard_out(path):
    """Refuse to write anywhere under a backup of real saves (by path and by symlink target)."""
    for ap in (os.path.abspath(path), os.path.realpath(path)):
        if PROTECTED_DIR_MARK in ap:
            raise SaveError("refusing to write into %s (a backup of real saves)" % ap)


def backup(path):
    """Copy a save next to itself, under a name that nothing has yet.  Returns that name."""
    base = "%s.bak-%s" % (path, datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    bak, n = base, 0
    while os.path.lexists(bak):
        n += 1
        bak = "%s-%d" % (base, n)
    shutil.copy2(path, bak)
    return bak


def prepare_out(src, out):
    """Before an edited copy of `src` is written to `out`: never the original, and a backup of any other file there."""
    guard_out(out)
    if os.path.exists(out):
        if os.path.samefile(src, out):
            raise SaveError("%s is the original save: give another name" % out)
        print("backup -> " + backup(out))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)


def resolve(arg, card):
    if os.path.isfile(arg):
        return arg
    dirs, num = card_dirs(card), arg
    if len(arg) > 1 and arg[0].upper() in DOLPHIN_CARDS and arg[1:].isdigit():   # A1 / B3: that card's suffix
        dirs, num = [DOLPHIN_CARDS[arg[0].upper()]], arg[1:]
    if num.isdigit():
        for d in dirs:
            hits = sorted(glob.glob(os.path.join(d, "8P-GEA[EJP]-*A_LEGEND*.%03d.gci" % int(num))))
            if hits:
                return hits[0]
    raise SaveError("%s: not a file, and no save .%s on %s" % (arg, num, " or ".join(dirs)))


def card_files(card):
    out = []
    for f in sorted(glob.glob(os.path.join(card, "*.gci"))):
        try:
            out.append((f, Save.load(f)))
        except (SaveError, OSError):
            pass
    return out


# ------------------------------------------------------------------ field access by path
def fields_by_path():
    if "fields" not in _cache:
        _cache["fields"] = {f.path: f for f in M.all_fields()}
    return _cache["fields"]


def fmt_value(s, f):
    v = s.get(f.off, f.fmt)
    if f.kind == "item":
        want = {"armor": 1, "accessory": 2}.get(f.path.split(".")[-1])
        if want is not None and v != -1 and item_category(v) != want:
            return "(none; raw %d)" % v           # an unrecruited character's record holds 0 here
        return item_name(v)
    if f.kind == "ship":
        return "(none)" if v < 0 else "%s [%d]" % (ship_names()[v] if v < len(ship_names()) else "?", v)
    if f.kind == "chara":
        return "(empty)" if v < 0 else "%s [%d]" % (party_names()[v] if v < 6 else "?", v)
    if f.kind == "place":
        return "%s [%d]" % (place_names().get(v, "?"), v)
    if f.kind == "hex":
        return "0x%X" % (v & ((1 << (8 * M._SZ[f.fmt])) - 1))
    if f.kind == "colour":
        return M.COLOURS[v] if 0 <= v < len(M.COLOURS) else "INVALID 0x%X (valid 0-5)" % v
    if f.kind == "float":
        return "%.4g" % v
    return str(v)


def coerce(f, text):
    if f.kind in ("item", ):
        if f.path.startswith("ship."):
            cats = {5, 6} if f.path.endswith(("weapon0", "weapon1", "weapon2", "weapon3", "special")) else {6}
            if f.path.endswith(("weapon0", "weapon1", "weapon2", "weapon3", "special")):
                cats = {5}
        else:
            cats = {"weapon": {0}, "armor": {1}, "accessory": {2}, "cupil_weapon": {0}}[f.path.split(".")[1]]
        gid = find_item(text, cats)
        if gid != -1 and item_category(gid) not in cats:
            raise SaveError("%s takes categories %s, %s is category %d" % (f.path, sorted(cats), item_name(gid), item_category(gid)))
        return gid
    if f.kind == "ship":
        t = text.strip().lower()
        if t in ("-1", "none"):
            return -1
        try:
            return int(t, 0)
        except ValueError:
            pass
        hits = [i for i, n in enumerate(ship_names()) if n.lower() == t]
        if len(hits) != 1:
            raise SaveError("ship %r: %s (rows: %s)" % (text, "ambiguous (Little Jack/Delphinus have several rows)" if hits else "unknown",
                                                        ", ".join("%d=%s" % (i, n) for i, n in enumerate(ship_names()))))
        return hits[0]
    if f.kind == "chara":
        t = text.strip().lower()
        if t in ("-1", "none"):
            return -1
        if t in M.CHARA_NAMES:
            return M.CHARA_NAMES.index(t)
        return int(t, 0)
    if f.kind == "colour":
        t = text.strip().lower()
        return M.COLOURS.index(t) if t in M.COLOURS else int(t, 0)
    if f.kind == "float":
        return float(text)
    return int(text, 0)


def check_range(f, v):
    if f.kind == "float":
        return
    if f.kind == "colour" and not 0 <= v < len(M.COLOURS):
        raise SaveError("%s=%d is not a weapon colour (0-5 or %s)" % (f.path, v, "/".join(M.COLOURS)))
    n = M._SZ[f.fmt]
    signed = f.fmt.islower()
    lo, hi = (-(1 << (8 * n - 1)), (1 << (8 * n - 1)) - 1) if signed else (0, (1 << (8 * n)) - 1)
    if not lo <= v <= hi:
        raise SaveError("%s=%d outside %d..%d" % (f.path, v, lo, hi))


def equip_warning(s, f, gid):
    """Warn (never refuse) when the character cannot use the item per the data tables."""
    cn = f.path.split(".")[0]
    if cn not in M.CHARA_NAMES or gid < 0:
        return None
    ci = M.CHARA_NAMES.index(cn)
    cat = item_category(gid)
    if cat == 0:
        rows, hdr = _load_tsv("weapons")
        who = _col((rows, hdr), "character")[gid]
        if who.isdigit() and int(who) != ci:
            return "%s is a weapon for %s" % (item_name(gid), party_names()[int(who)])
    elif cat in (1, 2):
        rows, hdr = _load_tsv("armor" if cat == 1 else "accessories")
        k = gid - (80 if cat == 1 else 160)
        mask = _col((rows, hdr), "equip_mask")[k]
        if mask.isdigit() and not int(mask) & (1 << (5 - ci)):
            return "%s's equip mask %s excludes %s" % (item_name(gid), mask, party_names()[ci])
    return None


def apply_set(s, key, val, warn):
    kl = key.strip()
    low = kl.lower()
    if low.startswith("raw:"):
        _, off, fmt = kl.split(":")
        fmt = fmt.strip()
        if fmt not in M._SZ:
            raise SaveError("raw format %r: use one of %s" % (fmt, "".join(M._SZ)))
        v = float(val) if fmt == "f" else int(val, 0)
        s.put(int(off, 0), fmt, v)
        return
    if low.startswith("flag."):
        s.set_flag(int(low[5:], 0), int(val, 0))
        return
    if low.startswith("event."):
        o = int(low[6:], 0)
        if not 0 <= o < M.EVENTS_SIZE:
            raise SaveError("event offset 0..0x%X" % (M.EVENTS_SIZE - 1))
        s.put(M.EVENTS_OFF + o, "B", int(val, 0))
        return
    for pfx, base in (("saved.item.", M.BLOCK_SAVED), ("cur.item.", M.BLOCK_CUR), ("item.", M.BLOCK_CUR)):
        if low.startswith(pfx):
            gid = find_item(kl[len(pfx):])
            s.inv_set(base, gid, int(val, 0))
            return
    if low.startswith("skill."):
        ci, bit = low[6:].split(".")
        i = M.CHARA_NAMES.index(ci) if ci in M.CHARA_NAMES else int(ci)
        b = int(bit, 0)
        if not 0 <= b < 64:
            raise SaveError("skill bit 0..63")
        o = M.chara_off(i) + M.SKILL_OFF + b // 8
        cur = s.get(o, "B")
        s.put(o, "B", (cur | (1 << (b % 8))) if int(val, 0) else (cur & ~(1 << (b % 8))))
        return
    path = M.ALIASES.get(low, low)
    f = fields_by_path().get(path)
    if f is None:
        # allow numeric character index: 0.level
        head, _, rest = path.partition(".")
        if head.isdigit() and int(head) < 6:
            f = fields_by_path().get(M.CHARA_NAMES[int(head)] + "." + rest)
    if f is None:
        raise SaveError("unknown key %r (see `saveedit.py fields`)" % key)
    v = coerce(f, val)
    check_range(f, v)
    w = equip_warning(s, f, v) if f.kind == "item" else None
    if w:
        warn.append(w)
    s.put(f.off, f.fmt, v)


# ------------------------------------------------------------------ library API
# Everything below returns plain dicts/lists (JSON-able) so viewer/saveapi.py can use this file as a
# library; the CLI commands further down keep their own text output.
def is_proven(f):
    """False for the fields whose meaning the field map itself marks as a guess / unknown."""
    ev = f.evidence
    return not (ev.startswith("guess") or "unproven" in ev or "role unknown" in ev)


def save_slot(path):
    """Card-slot number (1-based, as the in-game list shows) from '...SA_LEGENDS.NNN.gci', else None."""
    parts = os.path.basename(path or "").rsplit(".", 2)
    if len(parts) == 3 and parts[1].isdigit():
        return int(parts[1]) + 1
    return None


def summary(s):
    """One line of the in-game file list, as data."""
    party = [party_names()[i] for i in s.party_ids() if 0 <= i < 6]
    return {"name": s.name, "place": s.place(), "place_id": s.get(0x31E8, "H"), "level": s.lead_level(),
            "play_time": s.play_time(), "play_seconds": s.get(0x31EC, "I"), "saved": s.stamp(),
            "party": party, "ship": bool(s.get(0x31EA, "H") & 1),
            "slot": save_slot(s.path), "checksum_ok": s.checksum_ok(), "magic_ok": s.magic_ok(),
            "stored_checksum": "0x%08X" % s.stored_checksum(), "computed_checksum": "0x%08X" % s.checksum()}


def _frec(s, f):
    v = s.get(f.off, f.fmt)
    return {"path": f.path, "off": f.off, "fmt": f.fmt, "kind": f.kind, "label": f.label,
            "v": v, "text": fmt_value(s, f), "proven": is_proven(f), "evidence": f.evidence}


def _inv_json(s, base):
    cats = []
    for ci in M.INV_CATS:
        ents = s.inv(base, ci)
        cats.append({"cat": ci[0], "name": ci[1], "slots": ci[3], "first": ci[4],
                     "items": [{"slot": k, "id": g, "name": item_names().get(g, "") or "item#%d" % g, "count": c}
                               for k, g, c in ents]})
    return cats


def describe(s):
    """The whole save as JSON: summary, party/stats/equipment/magic, gold, inventory, ship, flags, raw."""
    by = {}
    for f in M.all_fields():
        by[f.path] = _frec(s, f)
    in_party = s.party_ids()
    chars = []
    for i, cn in enumerate(M.CHARA_NAMES):
        sfx = "%s." % cn
        fl = {k[len(sfx):]: v for k, v in by.items() if k.startswith(sfx)}
        sk = s.bytes_at(M.chara_off(i) + M.SKILL_OFF, M.SKILL_LEN)
        chars.append({"index": i, "key": cn, "name": party_names()[i], "met": bool(s.flag(0x402 + i)),
                      "in_party": i in in_party, "flag_met": 0x402 + i, "fields": fl,
                      "unlock": "0x" + int.from_bytes(sk, "little").to_bytes(8, "big").hex(),
                      "unlock_off": M.chara_off(i) + M.SKILL_OFF})
    blocks = {}
    for pfx, base in (("cur", M.BLOCK_CUR), ("saved", M.BLOCK_SAVED)):
        sfx = pfx + "."
        blocks[pfx] = {"base": base, "fields": {k[len(sfx):]: v for k, v in by.items() if k.startswith(sfx)},
                       "inventory": _inv_json(s, base)}
    ship = {"fields": {k[5:]: v for k, v in by.items() if k.startswith("ship.")},
            "present": s.get(M.SHIP_BASE, "b") >= 0}
    top = {k[4:]: v for k, v in by.items() if k.startswith("top.")}
    covered = set()
    for f in M.all_fields():
        covered.update(range(f.off, f.off + M._SZ[f.fmt]))
    runs = [{"off": r[0], "hex": r[1].hex(" ")} for r in unnamed_runs(s, covered)]
    ev = [{"off": o, "abs": M.EVENTS_OFF + o, "v": s.p[M.EVENTS_OFF + o]}
          for o in range(M.EVENTS_SIZE) if s.p[M.EVENTS_OFF + o]]
    flags = sorted(s.flags_set())
    return {"summary": summary(s), "chars": chars, "blocks": blocks, "ship": ship, "top": top,
            "flags": {"set": flags, "count": len(flags), "total": M.FLAGS_SIZE * 8,
                      "known": {str(i): M.KNOWN_FLAGS[i] for i in flags if i in M.KNOWN_FLAGS}},
            "events": {"nonzero": ev, "size": M.EVENTS_SIZE, "off": M.EVENTS_OFF},
            "unnamed": runs, "payload_size": M.PAYLOAD_SIZE}


def catalog():
    """Static lookup data for a GUI: item names per category, who can equip what, ships, places."""
    names = item_names()
    cats = []
    for ci in M.INV_CATS:
        _c, nm, _rel, nslots, first = ci
        tbl, base = None, first
        items = [{"id": g, "name": names[g]} for g in sorted(names)
                 if item_category(g) == ci[0] and names[g]]
        cats.append({"cat": ci[0], "name": nm, "slots": nslots, "first": first, "items": items})
    equip = {}      # gid -> list of character indices that may use it (absent = unrestricted/unknown)
    rows, hdr = _load_tsv("weapons")
    for k, who in enumerate(_col((rows, hdr), "character")):
        if who.isdigit() and int(who) < 6:
            equip[str(k)] = [int(who)]
    for tbl, base in (("armor", 80), ("accessories", 160)):
        rows, hdr = _load_tsv(tbl)
        for k, mask in enumerate(_col((rows, hdr), "equip_mask")):
            if mask.isdigit():
                m = int(mask)
                equip[str(base + k)] = [ci for ci in range(6) if m & (1 << (5 - ci))]
    return {"chars": [{"index": i, "key": c, "name": party_names()[i]} for i, c in enumerate(M.CHARA_NAMES)],
            "categories": cats, "equip": equip, "ships": ship_names(),
            "places": {str(k): v for k, v in place_names().items()},
            "colours": M.COLOURS, "known_flags": {str(k): v for k, v in M.KNOWN_FLAGS.items()},
            "known_events": {str(k): v for k, v in M.KNOWN_EVENTS.items()},
            "flag_info": {str(k): v for k, v in M.FLAG_INFO.items()},
            "event_info": {str(k): v for k, v in M.EVENT_INFO.items()},
            "flag_categories": list(M.FLAG_CATEGORIES), "chests": M.CHESTS,
            "flag_bits": M.FLAGS_SIZE * 8}


def diff_data(A, B):
    """Field-level diff of two saves as data (the CLI `diff` prints exactly this)."""
    out = {"a": summary(A), "b": summary(B), "fields": [], "skills": [], "inventory": [], "flags": [],
           "events": [], "unnamed": []}
    for f in M.all_fields():
        va, vb = A.get(f.off, f.fmt), B.get(f.off, f.fmt)
        if va != vb:
            out["fields"].append({"path": f.path, "off": f.off, "label": f.label, "a": fmt_value(A, f),
                                  "b": fmt_value(B, f), "av": va, "bv": vb, "proven": is_proven(f)})
    for i, cn in enumerate(M.CHARA_NAMES):
        b = M.chara_off(i) + M.SKILL_OFF
        ba, bb = A.bytes_at(b, M.SKILL_LEN), B.bytes_at(b, M.SKILL_LEN)
        if ba != bb:
            na, nb = int.from_bytes(ba, "little"), int.from_bytes(bb, "little")
            out["skills"].append({"path": cn + ".skill", "off": b,
                                  "gained": [k for k in range(64) if nb >> k & 1 and not na >> k & 1],
                                  "lost": [k for k in range(64) if na >> k & 1 and not nb >> k & 1]})
    for pfx, base in (("cur", M.BLOCK_CUR), ("saved", M.BLOCK_SAVED)):
        ia, ib = A.inv_all(base), B.inv_all(base)
        for g in sorted(set(ia) | set(ib)):
            if ia.get(g, 0) != ib.get(g, 0):
                out["inventory"].append({"block": pfx, "id": g, "name": item_name(g), "a": ia.get(g, 0), "b": ib.get(g, 0)})
    fa, fb = A.flags_set(), B.flags_set()
    for i in sorted(fa ^ fb):
        out["flags"].append({"index": i, "word": i >> 5, "bit": i & 31, "state": "set" if i in fb else "cleared",
                             "name": M.flag_label(i)})
    for o in range(M.EVENTS_SIZE):
        x, y = A.p[M.EVENTS_OFF + o], B.p[M.EVENTS_OFF + o]
        if x != y:
            out["events"].append({"off": o, "abs": M.EVENTS_OFF + o, "a": x, "b": y, "name": M.event_label(o)})
    cov = named_cover()
    o = 0
    while o < M.PAYLOAD_SIZE:
        if o not in cov and A.p[o] != B.p[o]:
            e = o
            while e + 1 < M.PAYLOAD_SIZE and (e + 1) not in cov and A.p[e + 1] != B.p[e + 1]:
                e += 1
            out["unnamed"].append({"from": o, "to": e, "a": bytes(A.p[o:e + 1]).hex(" "), "b": bytes(B.p[o:e + 1]).hex(" ")})
            o = e
        o += 1
    out["n"] = (len(out["fields"]) + len(out["skills"]) + len(out["inventory"]) + len(out["flags"])
                + len(out["events"]) + len(out["unnamed"]))
    return out


def edit_save(s, assigns):
    """Apply KEY=VALUE assignments (the CLI `set` syntax) to `s` in place.

    Returns {"errors": [{"key", "error"}], "warnings": [{"key", "warning"}], "notes": [str]}.  Every
    assignment is tried, so a form with two bad fields reports both; when `errors` is non-empty the caller
    must discard `s` (some assignments may have applied)."""
    errors, warnings = [], []
    for kv in assigns:
        try:
            if "=" not in kv:
                raise SaveError("%r is not KEY=VALUE" % kv)
            k, v = kv.rsplit("=", 1) if kv.startswith("raw:") else kv.split("=", 1)
            w = []
            apply_set(s, k, v, w)
            warnings.extend({"key": k, "warning": x} for x in w)
        except (SaveError, ValueError, KeyError, IndexError, TypeError, struct.error) as e:
            errors.append({"key": kv.split("=", 1)[0], "error": str(e.args[0]) if isinstance(e, KeyError) else str(e)})
    notes = []
    if not errors:
        try:
            notes = sync_equipped(s, assigns)
        except SaveError as e:
            errors.append({"key": "inventory", "error": str(e)})
    return {"errors": errors, "warnings": warnings, "notes": notes}


# ------------------------------------------------------------------ commands
def cmd_list(a):
    found = 0
    for card in card_dirs(a.card):
        if a.card is None and card == DEFAULT_CARD_B and not os.path.isdir(card):
            continue
        found += _list_card(card, len(card_dirs(a.card)) > 1)
    return 0 if found else 1


def _list_card(card, heading):
    files = card_files(card)
    if heading:
        print("== %s" % card)
    if not files:
        print("no Skies of Arcadia Legends saves on %s" % card)
        return 0
    print("%-30s %-3s %-22s %5s %8s  %-19s  %-24s %s" % ("file", "#", "place", "Lv", "time", "saved", "party", "chk"))
    for f, s in files:
        num = os.path.basename(f).rsplit(".", 2)[-2]
        nn = int(num) + 1 if num.isdigit() else 0
        party = ",".join(party_names()[i] for i in s.party_ids() if 0 <= i < 6)
        ship = " [ship]" if s.get(0x31EA, "H") & 1 else ""
        print("%-30s #%02d %-22s %5d %8s  %-19s  %-24s %s" % (
            os.path.basename(f), nn, s.place() + ship, s.lead_level(), s.play_time(), s.stamp(), party,
            "ok" if s.checksum_ok() and s.magic_ok() else "BAD"))
    return len(files)


def _gci_summary(s):
    print("File      %s (%s)" % (s.name, s.path or "-"))
    print("Place     %s   Play time %s   Saved %s   Checksum %s%s" % (
        s.place(), s.play_time(), s.stamp(), "ok" if s.checksum_ok() else "BAD (stored 0x%08X, computed 0x%08X)" % (s.stored_checksum(), s.checksum()),
        "" if s.magic_ok() else "   MAGIC BAD"))
    area = s.get(0x16B0, "i")
    print("Area      %d (sub %d)   on-foot pos (%.1f, %.1f, %.1f)   ship pos (%.1f, %.1f, %.1f)%s" % (
        area, s.get(0x16B4, "B"), s.get(0x16E8, "f"), s.get(0x16EC, "f"), s.get(0x16F0, "f"),
        s.get(0x1704, "f"), s.get(0x1708, "f"), s.get(0x170C, "f"), "  <- live (world map)" if area == 99 else ""))


def cmd_show(a):
    s = Save.load(resolve(a.file, a.card))
    _gci_summary(s)
    print()
    in_party = s.party_ids()
    print("PARTY  (active: %s)" % ", ".join(party_names()[i] for i in in_party if 0 <= i < 6))
    fp = fields_by_path()
    for i, cn in enumerate(M.CHARA_NAMES):
        g = lambda suf: fp["%s.%s" % (cn, suf)]
        v = lambda suf: s.get(g(suf).off, g(suf).fmt)
        lvl = v("level")
        mark = "*" if i in in_party else " "
        met = "" if s.flag(0x402 + i) else "  [not met yet: flag %d clear]" % (0x402 + i)
        print(" %s %-8s Lv %-3d EXP %-9d HP %d/%d  MP %d/%d  Spirit +%d/turn, share %d%s" % (
            mark, party_names()[i], lvl, v("exp"), v("hp"), v("hpmax"), v("mp"), v("mpmax"), v("spirit_turn"), v("spirit_max"), met))
        print("      Power %d  Will %d  Vigor %d  Agile %d  Quick %d" % (v("power"), v("will"), v("vigor"), v("agile"), v("quick")))
        print("      Weapon: %s (colour %s) | Armor: %s | Accessory: %s" % (fmt_value(s, g("weapon")), fmt_value(s, g("weapon_colour")), fmt_value(s, g("armor")), fmt_value(s, g("accessory"))))
        print("      Magic (level / exp):  " + "  ".join("%s %d/%d" % (c, v("maglevel_" + c), v("magexp_" + c)) for c in M.COLOURS))
        sk = s.bytes_at(M.chara_off(i) + M.SKILL_OFF, M.SKILL_LEN)
        print("      Unlock bits (spells 0-35 / moves 36-59): 0x%s" % int.from_bytes(sk, "little").to_bytes(8, "big").hex())
        if a.raw:
            print("      raw: " + "  ".join("%s=%s" % (suf, fmt_value(s, g(suf))) for suf in ("unk16", "unk20", "unk22")))
    print()
    for pfx, base, title in (("cur", M.BLOCK_CUR, "LIVE BLOCK"), ("saved", M.BLOCK_SAVED, "SAVED (second-party) BLOCK")):
        gold = s.get(base + 0x24, "i")
        inv = s.inv_all(base)
        if pfx == "saved" and not inv and gold == 0 and not a.raw:
            continue
        print("%s   Gold %d   Swashbuckler %d   Cupil: %s, fed %d, level %d%s" % (
            title, gold, s.get(base + 0x20, "h"), item_name(s.get(base + 6, "B")), s.get(base + 7, "B"), s.get(base + 8, "B"),
            "   counters %d/%d/%d" % (s.get(base + 0x1C, "h"), s.get(base + 0x1E, "h"), s.get(base + 0x28, "i")) if a.raw else ""))
        for ci in M.INV_CATS:
            ents = s.inv(base, ci)
            if not ents:
                continue
            print("  %-12s (%d/%d): %s" % (ci[1], len(ents), ci[3], ", ".join("%s x%d" % (item_names().get(g, "item#%d" % g) or "item#%d" % g, c) for _k, g, c in ents)))
        print()
    sid = s.get(M.SHIP_BASE, "b")
    if sid >= 0:
        print("SHIP   %s [row %d]  HP? %d" % (ship_names()[sid] if sid < len(ship_names()) else "?", sid, s.get(M.SHIP_BASE + 0x14, "I")))
        for suf in ("weapon0", "weapon1", "weapon2", "weapon3", "special", "part0", "part1", "part2"):
            f = fp["ship." + suf]
            print("   %-8s %s" % (f.label, fmt_value(s, f)))
    else:
        print("SHIP   (none yet)")
    nf = len(s.flags_set())
    print()
    print("FLAGS  %d of %d global flag bits set; event block: %d non-zero bytes of %d (use `diff` to compare)" % (
        nf, M.FLAGS_SIZE * 8, sum(1 for b in s.bytes_at(M.EVENTS_OFF, M.EVENTS_SIZE) if b), M.EVENTS_SIZE))
    if a.raw:
        shown = set()
        for f in M.all_fields():
            shown.update(range(f.off, f.off + M._SZ[f.fmt]))
        print("\nUNNAMED non-zero payload bytes (offset: bytes), excluding the flag/event blocks and chara names:")
        for r in unnamed_runs(s, shown):
            print("  +0x%04X: %s" % (r[0], r[1].hex(" ")))
    return 0


def named_cover():
    if "cover" not in _cache:
        c = set(range(0, 0x10))                                  # magic
        c.update(range(M.CHECKSUM_OFF, M.CHECKSUM_OFF + 4))
        for f in M.all_fields():
            c.update(range(f.off, f.off + M._SZ[f.fmt]))
        for i in range(M.N_CHARA):
            b = M.chara_off(i)
            c.update(range(b + M.SKILL_OFF, b + M.SKILL_OFF + M.SKILL_LEN))
            c.update(range(b, b + 0x0B))                         # name (strcpy'd from the table on load)
        for base in (M.BLOCK_CUR, M.BLOCK_SAVED):
            for ci in M.INV_CATS:
                c.update(range(base + ci[2], base + ci[2] + 4 * ci[3]))
            c.update(range(base + 9, base + 0x1C))               # Cupil name area
        c.update(range(M.SHIP_BASE + M.SHIP_NAME_OFF, M.SHIP_BASE + M.SHIP_NAME_OFF + M.SHIP_NAME_LEN))
        c.update(range(M.STAMP_OFF, M.STAMP_OFF + 10))
        c.update(range(M.FLAGS_OFF, M.FLAGS_OFF + M.FLAGS_SIZE))
        c.update(range(M.EVENTS_OFF, M.EVENTS_OFF + M.EVENTS_SIZE))
        _cache["cover"] = c
    return _cache["cover"]


def unnamed_runs(s, extra=None, only_diff_against=None):
    cov = named_cover()
    p = s.p
    runs, cur = [], None
    for o in range(M.PAYLOAD_SIZE):
        if o in cov:
            cur = None
            continue
        if only_diff_against is not None:
            if p[o] == only_diff_against.p[o]:
                cur = None
                continue
        elif p[o] == 0:
            cur = None
            continue
        if cur is not None and cur[0] + len(cur[1]) == o:
            cur[1] += bytes([p[o]])
        else:
            cur = [o, bytes([p[o]])]
            runs.append(cur)
    return runs


def cmd_diff(a):
    A = Save.load(resolve(a.a, a.card))
    B = Save.load(resolve(a.b, a.card))
    d = diff_data(A, B)
    for tag, s in (("A", A), ("B", B)):
        print("%s: %s  (%s, Lv %d, %s, saved %s)" % (tag, s.path, s.place(), s.lead_level(), s.play_time(), s.stamp()))
    print("\n-- named fields")
    for r in d["fields"]:
        print("  %-22s +0x%04X  %s -> %s   (%s)" % (r["path"], r["off"], r["a"], r["b"], r["label"]))
    for r in d["skills"]:
        print("  %-22s +0x%04X  unlock bits +%s -%s" % (r["path"], r["off"], r["gained"], r["lost"]))
    print("\n-- inventory (id: count, order ignored)")
    for r in d["inventory"]:
        print("  %-6s %-24s %d -> %d" % (r["block"], r["name"], r["a"], r["b"]))
    print("\n-- flag bits (index = word*32+bit; set: + / cleared: -)")
    for r in d["flags"]:
        i = r["index"]
        print("  %s flag %-5d (0x%03X: word %d bit %d)%s" % ("+" if r["state"] == "set" else "-", i, i, r["word"], r["bit"],
                                                              "  " + r["name"] if r["name"] else ""))
    print("\n-- event block bytes (offset within the block: old -> new)")
    for r in d["events"]:
        print("  event[0x%03X] (+0x%04X)  0x%02X -> 0x%02X%s" % (r["off"], r["abs"], r["a"], r["b"],
                                                         "  " + r["name"] if r["name"] else ""))
    print("\n-- unnamed payload bytes that differ (+offset: A -> B)")
    for r in d["unnamed"]:
        print("  +0x%04X..+0x%04X  %s -> %s" % (r["from"], r["to"], r["a"], r["b"]))
    print("\n%d difference group(s)" % d["n"])
    return 0


def cmd_fields(a):
    print("%-26s %-8s %-3s %-6s %s" % ("path", "offset", "fmt", "kind", "label -- evidence"))
    for f in M.all_fields():
        if f.path.split(".")[0] in M.CHARA_NAMES[1:]:
            continue    # one character is enough; the rest repeat at +0x5C
        print("%-26s +0x%04X  %-3s %-6s %s -- %s" % (f.path, f.off, f.fmt, f.kind, f.label, f.evidence))
    print("\n(vyse.* repeats for aika/fina/drachma/enrique/gilder at +0x5C each; cur.* repeats as saved.* at +0x920)")
    print("inventory: item.NAME=N; categories (offset in the block): " + ", ".join("%s +0x%X x%d" % (c[1], c[2], c[3]) for c in M.INV_CATS))
    return 0


def sync_equipped(s, assigns):
    """The game keeps every equipped piece inside the inventory array too (count >= users): when `set`
    changed an equipment slot, top the live inventory up so the item is not 'equipped but not owned'."""
    notes = []
    touched = any(kv.split("=", 1)[0].lower().rsplit(".", 1)[-1] in ("weapon", "armor", "accessory")
                  and kv.split(".", 1)[0].lower() in M.CHARA_NAMES for kv in assigns)
    if not touched:
        return notes
    need = {}
    for cn in M.CHARA_NAMES:
        for suf in ("weapon", "armor", "accessory"):
            f = fields_by_path()[cn + "." + suf]
            g = s.get(f.off, f.fmt)
            if g >= 0 and item_category(g) == {"weapon": 0, "armor": 1, "accessory": 2}[suf] and s.flag(0x402 + M.CHARA_NAMES.index(cn)):
                need[g] = need.get(g, 0) + 1
    inv = s.inv_all(M.BLOCK_CUR)
    for g, n in sorted(need.items()):
        if inv.get(g, 0) < n:
            s.inv_set(M.BLOCK_CUR, g, n)
            notes.append("inventory: %s raised to x%d (equipped pieces are also counted in the inventory)" % (item_name(g), n))
    return notes


def cmd_set(a):
    path = resolve(a.file, a.card)
    s = Save.load(path)
    res = edit_save(s, a.assign)
    if res["errors"]:
        raise SaveError("; ".join("%s: %s" % (e["key"], e["error"]) for e in res["errors"]))
    for w in res["warnings"]:
        print("warning: " + w["warning"], file=sys.stderr)
    for note in res["notes"]:
        print("note: " + note)
    if a.in_place:
        guard_out(path)
        print("backup -> " + backup(path))
        out = path
    elif a.out:
        out = a.out
        prepare_out(path, out)
    elif a.out_dir:
        out = os.path.join(a.out_dir, os.path.basename(path))
        prepare_out(path, out)
    else:
        raise SaveError("refusing to write in place: give --out FILE, --out-dir DIR or --in-place")
    s.write(out)
    chk = Save.load(out)
    print("wrote %s (checksum 0x%08X %s)" % (out, chk.stored_checksum(), "ok" if chk.checksum_ok() else "BAD"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--card", default=None, help="card dir, or A / B for Dolphin's Card A / Card B (default: both, A first)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    p = sub.add_parser("show")
    p.add_argument("file")
    p.add_argument("--raw", action="store_true", help="also list unproven fields and unnamed non-zero bytes")
    p.set_defaults(fn=cmd_show)
    p = sub.add_parser("diff")
    p.add_argument("a")
    p.add_argument("b")
    p.set_defaults(fn=cmd_diff)
    p = sub.add_parser("set")
    p.add_argument("file")
    p.add_argument("assign", nargs="+")
    p.add_argument("--out")
    p.add_argument("--out-dir")
    p.add_argument("--in-place", action="store_true")
    p.set_defaults(fn=cmd_set)
    sub.add_parser("fields").set_defaults(fn=cmd_fields)
    # allow --card after the subcommand too
    for sp in sub.choices.values():
        sp.add_argument("--card", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    try:
        return a.fn(a) or 0
    except SaveError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
