#!/usr/bin/env python3
"""Record-table index for main.dol: discover, dump and resolve.

Much of the game's static data is stored as fixed-stride records with the entry
name inline at offset 0. This tool finds those tables, writes them to CSV, and
resolves an arbitrary address back to "table / record / field offset" so a
reference seen in disassembly can be read at a glance.

    tools/gamedata/datatab.py discover              # scan .rodata/.data for tables
    tools/gamedata/datatab.py dump                  # write tables/*.tsv
    tools/gamedata/datatab.py lookup 0x802AD518 ... # what is at this address?
    tools/gamedata/datatab.py samples [--all]       # sample names per table (for labelling)
    tools/gamedata/datatab.py find "Name" "Name2"   # locate names anywhere, infer a stride
    tools/gamedata/datatab.py ptrtables             # tables of pointers to name strings
    tools/gamedata/datatab.py strings               # name-like strings outside any table
    tools/gamedata/datatab.py grep Pyri             # find records by name

Discovered tables are cached in names/data_tables.tsv, which is also the curation
point: any row carrying a label is kept verbatim by `discover`, because the
heuristic can still pick a half- or multiple-stride on an awkward table.

`dump` writes tables/*.tsv so the extracted tables are browsable on GitHub
(which renders TSV as a table) without checking out or building anything.
"""
import csv, math, os, re, struct, sys

ROOT = os.path.abspath(__file__)
while not os.path.exists(os.path.join(ROOT, "viewer", "serve.py")):
    ROOT = os.path.dirname(ROOT)
os.chdir(ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paths  # noqa: E402

DOL = paths.DOL
REGISTRY = "names/data_tables.tsv"
FIELDS = "names/data_fields.tsv"

# ---------------------------------------------------------------- DOL access
_raw = open(DOL, "rb").read()
_toff = struct.unpack(">7I", _raw[0x00:0x1C])
_doff = struct.unpack(">11I", _raw[0x1C:0x48])
_tadr = struct.unpack(">7I", _raw[0x48:0x64])
_dadr = struct.unpack(">11I", _raw[0x64:0x90])
_tsz = struct.unpack(">7I", _raw[0x90:0xAC])
_dsz = struct.unpack(">11I", _raw[0xAC:0xD8])
SECTIONS = [(a, o, s) for o, a, s in zip(_toff, _tadr, _tsz) if s and a]
DATA_SECTIONS = [(a, o, s) for o, a, s in zip(_doff, _dadr, _dsz) if s and a]
SECTIONS += DATA_SECTIONS


def read(addr, n):
    for a, o, s in SECTIONS:
        if a <= addr < a + s:
            return _raw[o + addr - a: o + addr - a + min(n, a + s - addr)]
    return None


def name_at(addr, namelen=22):
    """Decode an inline name occupying `namelen` bytes; None if implausible.

    The name field is NUL-padded to its full width; bytes past it belong to the
    record's other fields and must not be inspected.

    A name that fills the field exactly carries NO terminator -- the padding is
    what a terminator would be, and there is no room for one. Requiring a NUL
    inside the field would drop the longest names ("Leather Crescent",
    "MoonStone Cannon", ...), so the bound is `<=`.
    """
    b = read(addr, namelen)
    if not b or len(b) < namelen:
        return None
    z = b.split(b"\0")[0]
    if not (1 <= len(z) <= namelen):
        return None
    if any(c != 0 for c in b[len(z):namelen]):
        return None
    if all(0x20 <= c < 0x7F for c in z):
        return z.decode()
    try:                                   # devs left Shift-JIS entries in
        return z.decode("shift_jis")
    except UnicodeDecodeError:
        return None


def cstr_at(addr, maxlen=40):
    """A plain NUL-terminated C string (no padding requirement) -- what a
    pointer into a string pool points at, unlike the padded inline names."""
    b = read(addr, maxlen)
    if not b:
        return None
    z = b.split(b"\0")[0]
    if not (3 <= len(z) < maxlen) or len(z) == len(b):
        return None
    if not all(0x20 <= c < 0x7F for c in z):
        return None
    return z.decode()


# ------------------------------------------------------------ symbol table
def data_symbols():
    out = []
    pat = re.compile(r"(\S+) = \.(rodata|data|sdata|sbss|bss):0x([0-9A-Fa-f]+); "
                     r"// type:object size:0x([0-9A-Fa-f]+)")
    for line in open(os.environ["SOA_SYMBOLS"], encoding="utf-8"):     # symbols.txt of a decompilation
        m = pat.match(line.strip())
        if m:
            out.append((m.group(1), m.group(2), int(m.group(3), 16),
                        int(m.group(4), 16)))
    return out


STRIDES = [0x10, 0x14, 0x18, 0x1C, 0x20, 0x24, 0x28, 0x2C, 0x30, 0x34,
           0x38, 0x3C, 0x40, 0x44, 0x48, 0x4C, 0x50, 0x54, 0x58, 0x5C, 0x60,
           0x64, 0x68, 0x70, 0x78, 0x80, 0x88, 0x90, 0x98, 0xA0, 0xB0, 0xC0,
           0xD0, 0xE0, 0xF0, 0x100, 0x120, 0x140]


NAMELENS = [8, 12, 16, 20, 22, 24, 28, 32, 40, 48]


def named_indices(base, size, stride, namelen):
    n = size // stride
    return [i for i in range(n) if name_at(base + i * stride, namelen)], n


def _looks_like_string_pool(names):
    """A run of consecutive C strings mis-read as records: the stride lands
    mid-string, so most 'names' are suffixes of an earlier one.

    Judged by proportion, not by any single hit -- real tables legitimately
    contain e.g. both "Crystal" and "Sacri Crystal".
    """
    if len(names) < 3:
        return False
    suffix = 0
    for i, a in enumerate(names):
        if any(len(a) < len(b) and b.endswith(a) for b in names[:i]):
            suffix += 1
    return suffix / len(names) > 0.3


def discover(min_frac=0.5):
    found = []
    for sym, sec, addr, size in data_symbols():
        if sec not in ("rodata", "data") or size < 0x80:
            continue
        best = None
        for st in STRIDES:                      # ascending
            # For this stride pick the name-field width that explains the most
            # slots; on a tie take the wider one (it is the more constrained fit).
            cand = []
            for nl in NAMELENS:
                if nl > st:
                    continue
                idx, n = named_indices(addr, size, st, nl)
                cand.append((len(idx), nl, idx, n))
            if not cand:
                continue
            _, nl, idx, n = max(cand)
            for _once in (0,):
                frac = len(idx) / n if n else 0.0
                if frac < min_frac or n < 5 or len(idx) < 6:
                    continue
                # If every named slot sits at a multiple of g, the real record is
                # g times wider -- this is a sub-stride, skip it and let the true
                # stride be found later in the ascending scan.
                g = 0
                for i in idx:
                    g = math.gcd(g, i)
                if g > 1:
                    continue
                names = [name_at(addr + i * st, nl) for i in idx]
                if _looks_like_string_pool(names):
                    continue
                # first (smallest) surviving stride wins
                if best is None:
                    best = (st, frac, n, nl)
        if best:
            st, frac, n, nl = best
            found.append((sym, addr, size, st, n, frac, nl))
    return found


# ------------------------------------------------------------------ registry
def load_registry():
    if not os.path.exists(REGISTRY):
        return []
    rows = []
    with open(REGISTRY, encoding="utf-8") as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            sym, addr, size, stride, count, namelen, label = \
                line.rstrip("\n").split("\t")
            rows.append((sym, int(addr, 16), int(size, 16), int(stride, 16),
                         int(count), int(namelen), label))
    return rows


def save_registry(rows):
    with open(REGISTRY, "w", encoding="utf-8") as f:
        f.write("# record tables in main.dol (addresses/shapes only, no game text)\n")
        f.write("# symbol\taddress\tsize\tstride\tcount\tnamelen\tlabel\n")
        for sym, addr, size, stride, count, namelen, label in rows:
            f.write(f"{sym}\t0x{addr:08X}\t0x{size:X}\t0x{stride:X}\t{count}"
                    f"\t{namelen}\t{label}\n")


# -------------------------------------------------------------------- actions
def cmd_discover():
    """Propose tables. Rows already carrying a label are *curated* -- their
    stride/name-width were confirmed by hand and are kept verbatim, because the
    heuristic can still pick a half- or multiple-stride on an awkward table."""
    curated = {r[0]: r for r in load_registry() if r[6] != "?"}
    rows = list(curated.values())
    for sym, a, sz, st, n, fr, nl in discover():
        if sym not in curated:
            rows.append((sym, a, sz, st, n, nl, "?"))
    rows.sort(key=lambda r: r[1])
    save_registry(rows)
    print(f"{len(rows)} candidate record tables -> {REGISTRY}\n")
    print(f"{'symbol':22}{'address':12}{'size':9}{'stride':7}{'count':>6}  sample")
    for sym, addr, size, stride, count, namelen, label in rows:
        names = [name_at(addr + i * stride, namelen) for i in range(3)]
        sample = ", ".join(n for n in names if n)
        print(f"{sym:22}0x{addr:08X}  0x{size:<7X}0x{stride:<5X}{count:6}  {sample[:56]}")


SIZES = {"u8": 1, "s8": 1, "u16": 2, "s16": 2, "u32": 4, "s32": 4, "f32": 4}


def load_fields():
    """table -> [(offset, type, name)], sorted by offset."""
    out = {}
    if not os.path.exists(FIELDS):
        return out
    for line in open(FIELDS, encoding="utf-8"):
        if line.startswith("#") or not line.strip():
            continue
        tbl, off, typ, nm = line.rstrip("\n").split("\t")
        out.setdefault(tbl, {})[int(off, 16)] = (typ, nm)
    # keyed by offset, so a second row for the same offset replaces the first
    # rather than emitting the column twice, which would read as a real second
    # field in the TSV.
    return {t: sorted((o, typ, nm) for o, (typ, nm) in d.items())
            for t, d in out.items()}


def decode(b, off, typ):
    n = SIZES[typ]
    if typ == "f32":
        v = struct.unpack_from(">f", b, off)[0]
        # these are authored decimals (0.32, 4.6); round off the binary32 noise
        return round(v, 4)
    v = int.from_bytes(b[off:off + n], "big")
    if typ.startswith("s") and v >= 1 << (8 * n - 1):
        v -= 1 << (8 * n)
    return v


def columns_for(label, namelen, stride, fields):
    """Named fields where defined, raw +0xNN bytes everywhere else."""
    spec = fields.get(label, [])
    taken = {o for off, typ, _ in spec for o in range(off, off + SIZES[typ])}
    cols = list(spec)
    cols += [(o, "u8", f"+0x{o:02X}") for o in range(namelen, stride)
             if o not in taken]
    cols.sort()
    return cols


# ------------------------------------------------------------------ the other two versions
# Every record is given in the American layout.  The Japanese one is the same.  In the European one a pointer stands in the place
# of the name (its text is in the language file), the columns follow at the next place that suits their size, and so a record is
# shorter.  Below: the list of names in the language file, and the columns after the name, by size; x is a filler of one byte,
# 2 and 4 stand where a part of the record begins at a multiple of that.
EUROPEAN = {
    "actions": ("EnspatkDataTable", "bbbhhbbbbbbxx"),
    "magic": ("MagicDataTable", "bhbbbbbbxxhbbbxxxbxhbbhbxxx"),
    "weapons": ("WeaponDataTable", "bbbbbhhhbxh"),
    "armor": ("ArmorDataTable", "bbbbh" + "bxh" * 4),
    "accessories": ("AccessDataTable", "bbbbh" + "bxh" * 4),
    "items": ("IppanItemDataTable", "bbbbbbbhxxhbbhh"),
    "key_items": ("ClearItemDataTable", "bbbh"),
    "vyse_titles": ("OtokogiDataTable", "bhhhh"),
    "player_ships": ("PlShipInitParamP", "i" + "h" * 6 + "h" * 6 + "h" * 8 + "iii" + "h" * 6 + "x" * 12),
    "ships": ("EnShipInitParamP", "i" + "h" * 6 + "h" * 6 + "h" * 20 + "x" * 12 + "ii" + "h" * 6),
    "ship_weapons": ("ShipWeaponParamP", "bbbhhbbbxhhbbbx"),
    "ship_parts": ("ShipAccessParamP", "b2" + "bxh" * 4 + "hbbbx"),
    "ship_items": ("ShipItemParamP", "bbbbhbbbx4hbbhh"),
    "crew": ("ShipCrewParamP", "b2bxhbbbxxxhbbxxxx"),
    "bounties": ("ln_chara", "hhhh"),
}
NAME_ENDS = {"actions": 21, "vyse_titles": 25, "player_ships": 20, "ships": 20, "bounties": 32}       # else 17


def _places(columns, at):
    """[(offset, size)] of the columns that start at `at`, and where the record ends."""
    out = []
    for c in columns:
        if c in "24":
            at = -(-at // int(c)) * int(c)
            continue
        size = {"x": 1, "b": 1, "h": 2, "i": 4}[c]
        at = -(-at // size) * size
        out.append((at, size))
        at += size
    return out, at


def european(label, stride):
    """(list of names, stride there, [(offset here, offset there, size)]) or None when the table is the same."""
    if paths.VERSION != paths.EUROPE or label not in EUROPEAN:
        return None
    names, columns = EUROPEAN[label]
    american, end = _places(columns, NAME_ENDS.get(label, 17))
    there, length = _places(columns, 4)
    align = 4
    length = -(-length // align) * align
    assert -(-end // 2) * 2 == stride, (label, end, stride)
    return names, length, [(a, b, n) for (a, n), (b, _) in zip(american, there)]


def here():
    """The tables this version has: the rows of load_registry() with its own addresses."""
    out = []
    for sym, addr, size, stride, count, namelen, label in load_registry():
        try:
            out.append((sym, paths.at(addr), size, stride, count, namelen, label))
        except LookupError:
            pass
    return out


def american(table, column):
    """{row: text} from the American version's table in the repository; {} when this is that version."""
    if paths.VERSION != paths.JAPAN:
        return {}
    with open(os.path.join(ROOT, "tables", table + ".tsv"), encoding="utf-8") as f:
        rows = [[c.strip() for c in ln.rstrip("\n").split("\t")] for ln in f]
    col = rows[0].index(column)
    return {int(r[0]): r[col] for r in rows[1:] if len(r) > col}


def both(name, english):
    """The Japanese name with the English one, so that both can be searched."""
    return "%s (%s)" % (name, english) if name and english and english != name else name


_english = {}


def record(label, addr, stride, namelen, i):
    """(address, name, bytes in the American layout) of row i of a table of here()"""
    other = european(label, stride)
    if other:
        import sot
        names, length, places = other
        a = addr + i * length
        there, raw = read(a, length), bytearray(stride)
        for to, at, n in places:
            raw[to:to + n] = there[at:at + n]
        texts = sot.strings(names)
        return a, texts[i].strip() if i < len(texts) else "", bytes(raw)
    a = addr + i * stride
    if label not in _english:
        known = label != "?" and os.path.exists(os.path.join(ROOT, "tables", label + ".tsv"))
        _english[label] = american(label, "name") if known and namelen and label != "fld_obj_classes" else {}
    if label == "party_chars":              # one Japanese name runs on into the free bytes after it
        namelen = 11
    return a, both(name_at(a, namelen) or "", _english[label].get(i)), read(a, stride)


def names(label):
    for _sym, addr, _size, stride, count, namelen, lab in here():
        if lab == label:
            return [record(label, addr, stride, namelen, i)[1] for i in range(count)]
    raise KeyError(label)


def cmd_dump():
    fields = load_fields()
    for sym, addr, size, stride, count, namelen, label in here():
        if label == "?":                     # meaning unknown
            continue
        path = paths.made("crew_stats.tsv" if label == "crew" else label + ".tsv")     # crew.tsv: collectibles.py
        cols = columns_for(label, namelen, stride, fields)
        rows = [["index", "address", "name"] + [nm for _, _, nm in cols]]
        for i in range(count):
            a, name, b = record(label, addr, stride, namelen, i)
            rows.append([str(i), f"0x{a:08X}", name] +
                        [str(decode(b, o, t)) for o, t, _ in cols])
        write_tsv(path, rows)
        named = sum(1 for r in rows[1:] if r[2])
        print(f"  {path}  ({count} records, {named} named)")


def write_tsv(path, rows):
    """Tab-separated, but space-padded so the columns line up in a raw view.

    Still parses as plain TSV: split on TAB and strip. TSV rather than CSV
    because names legitimately contain quotes and commas (`3"Cannon`,
    `Vyse, King of Rogues`) which CSV would have to escape, and none contains a
    tab.
    """
    widths = [max(len(r[c]) for r in rows) for c in range(len(rows[0]))]
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write("\t".join(v.ljust(widths[c]) for c, v in enumerate(r))
                    .rstrip() + "\n")


def resolve(addr):
    for sym, base, size, stride, count, namelen, label in load_registry():
        if base <= addr < base + size:
            i = (addr - base) // stride
            off = (addr - base) % stride
            nm = name_at(base + i * stride, namelen)
            return (label, sym, i, off, nm, base + i * stride)
    return None


def cmd_lookup(args):
    for s in args:
        a = int(s, 16) if s.lower().startswith("0x") else int(s, 16)
        r = resolve(a)
        if not r:
            nm = name_at(a, 32)
            print(f"0x{a:08X}  not in a known table" +
                  (f"  (string: {nm!r})" if nm else ""))
            continue
        label, sym, i, off, nm, rec = r
        print(f"0x{a:08X}  {label} [{sym}]  record #{i} @0x{rec:08X} "
              f"({nm!r})  field +0x{off:02X}")


def cmd_samples(only_unlabelled=True):
    rows = [r for r in load_registry()
            if not only_unlabelled or r[6] == "?"]
    print(f"{len(rows)} tables\n")
    for n, (sym, addr, size, stride, count, namelen, label) in enumerate(rows, 1):
        names = []
        for i in range(count):
            v = name_at(addr + i * stride, namelen)
            if v:
                names.append(v)
        print(f"[{n:2}] {sym}  0x{addr:08X}  stride=0x{stride:X}  "
              f"slots={count}  named={len(names)}  label={label}")
        for v in names[:10]:
            print(f"       - {v!r}")
        if len(names) > 10:
            print(f"       ... +{len(names) - 10} more")
        print()


def cmd_show(names):
    reg = {r[6]: r for r in load_registry()}
    reg.update({r[0]: r for r in load_registry()})
    for key in names:
        r = reg.get(key)
        if not r:
            print(f"-- {key}: unknown"); continue
        sym, addr, size, stride, count, namelen, label = r
        print(f"-- {label} [{sym}] 0x{addr:08X} stride=0x{stride:X} n={count}")
        for i in range(count):
            v = name_at(addr + i * stride, namelen)
            print(f"   {i:3}  0x{addr+i*stride:08X}  {v!r}" if v else
                  f"   {i:3}  0x{addr+i*stride:08X}  --")
        print()


def cmd_ptrtables(minrun=8):
    """Tables of *pointers* to name strings -- the shape `discover` cannot see."""
    print("pointer arrays resolving to strings:\n")
    for a, o, size in SECTIONS:
        i = 0
        while i < size - 4:
            run, j = [], i
            while j < size - 4:
                ptr = int.from_bytes(_raw[o + j:o + j + 4], "big")
                t = cstr_at(ptr) if 0x80000000 <= ptr < 0x80400000 else None
                if t is None:
                    break
                run.append(t)
                j += 4
            if len(run) >= minrun:
                print(f"  0x{a + i:08X}  {len(run):3} ptrs -> " +
                      ", ".join(repr(t) for t in run[:6]))
                i = j
            else:
                i += 4


def cmd_strings(minrun=6):
    """Name-like strings that fall outside every registered table, clustered by
    address -- how the discovery/shop/location lists were found."""
    known = [(r[1], r[1] + r[2]) for r in load_registry()]
    rx = re.compile(r"^[A-Z][A-Za-z' .\-]{3,24}$")
    hits = []
    for a, o, size in DATA_SECTIONS:
        i = 0
        while i < size:
            j = i
            while j < size and 0x20 <= _raw[o + j] < 0x7F:
                j += 1
            if j - i >= 4 and j < size and _raw[o + j] == 0:
                t = _raw[o + i:o + j].decode()
                addr = a + i
                if rx.match(t) and not any(lo <= addr < hi for lo, hi in known):
                    hits.append((addr, t))
            i = max(j + 1, i + 1)
    clusters, cur = [], [hits[0]]
    for prev, nxt in zip(hits, hits[1:]):
        if nxt[0] - prev[0] <= 0x40:
            cur.append(nxt)
        else:
            clusters.append(cur); cur = [nxt]
    clusters.append(cur)
    for c in sorted((c for c in clusters if len(c) >= minrun), key=lambda c: -len(c)):
        print(f"  0x{c[0][0]:08X}..0x{c[-1][0]:08X}  {len(c):3} strings")
        print("      " + " | ".join(t for _, t in c[:8]))


def cmd_find(names):
    """Search the whole image for literal names, then infer a record layout.

    More sensitive than `discover`, which only sees specific record shapes: this
    finds a name wherever it sits. Give it several names from the same category
    (enemies, spells, ...) and the spacing between hits reveals the stride.
    """
    hits = {}
    for nm in names:
        found, seen = [], set()
        for enc, tag in (("ascii", ""), ("shift_jis", " [sjis]")):
            try:
                pat = nm.encode(enc)
            except UnicodeEncodeError:
                continue
            start = 0
            while True:
                k = _raw.find(pat, start)
                if k < 0:
                    break
                if k not in seen:          # ASCII also matches as Shift-JIS
                    seen.add(k)
                    found.append((k, tag))
                start = k + 1
        hits[nm] = found

    def to_addr(off):
        for a, o, sz in SECTIONS:
            if o <= off < o + sz:
                return a + off - o
        return None

    located = []
    for nm, found in hits.items():
        if not found:
            print(f"  {nm!r}: NOT FOUND")
            continue
        for off, tag in found:
            addr = to_addr(off)
            where = resolve(addr) if addr else None
            desc = (f"{where[0]} #{where[2]} field +0x{where[3]:02X}"
                    if where else "outside every known table")
            print(f"  {nm!r}{tag}: 0x{addr:08X}  {desc}"
                  if addr else f"  {nm!r}{tag}: file+0x{off:X} (not in a section)")
            if addr:
                located.append((addr, nm))

    if len(located) < 3:
        print("\n  too few hits to infer a layout")
        return
    located.sort()
    gaps = [b[0] - a[0] for a, b in zip(located, located[1:])]
    from collections import Counter
    common = Counter(g for g in gaps if 0 < g <= 0x400).most_common(5)
    print(f"\n  {len(located)} located; gaps between consecutive hits:")
    print("   ", ", ".join(f"0x{g:X}" for g in gaps[:20]))
    if common:
        print("  most common gaps (candidate strides / multiples):")
        for g, c in common:
            print(f"    0x{g:<4X} x{c}")
        st = common[0][0]
        base = located[0][0]
        print(f"\n  assuming stride 0x{st:X} from 0x{base:08X}:")
        for i in range(-2, 8):
            a = base + i * st
            b = read(a, st)
            if not b:
                continue
            z = b.split(b"\0")[0]
            try:
                t = z.decode("ascii") if all(0x20 <= c < 0x7F for c in z) else ""
            except Exception:
                t = ""
            print(f"    0x{a:08X}  {t!r}")


def cmd_grep(pat):
    rx = re.compile(pat, re.I)
    for sym, base, size, stride, count, namelen, label in load_registry():
        for i in range(count):
            a = base + i * stride
            nm = name_at(a, namelen)
            if nm and rx.search(nm):
                print(f"0x{a:08X}  {label:20} #{i:<4} {nm}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "discover"
    if cmd == "discover":
        cmd_discover()
    elif cmd == "dump":
        cmd_dump()
    elif cmd == "lookup":
        cmd_lookup(sys.argv[2:])
    elif cmd == "find":
        cmd_find(sys.argv[2:])
    elif cmd == "ptrtables":
        cmd_ptrtables()
    elif cmd == "strings":
        cmd_strings()
    elif cmd == "show":
        cmd_show(sys.argv[2:])
    elif cmd == "samples":
        cmd_samples(only_unlabelled="--all" not in sys.argv)
    elif cmd == "grep":
        cmd_grep(sys.argv[2])
    else:
        print(__doc__)
