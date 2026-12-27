"""Save-editor API for the viewer's `save` mode.

A thin, safe wrapper over `tools/gamedata/saveedit.py` used AS A LIBRARY (describe / diff_data /
edit_save / catalog); this module adds only what a web page needs and the CLI does not:

  * **roots** -- the page never sends a filesystem path.  It sends a *ref* `<root-id>/<relative file>`
    and the server resolves it inside one of a small configured set of directories (`--save-roots`,
    `$SOA_SAVE_ROOTS`, else the defaults below), refusing `..`, absolute paths, non-`.gci` names and
    anything whose real path leaves its root (a symlink out is refused too).
  * **write safety** -- the default is "save as" into the `edited` root (`~/Documents/soa-edited/`).
    Replacing an existing file (including the original: "overwrite") copies it to
    `<file>.bak-YYYYmmdd-HHMMSS` first, in the same directory.  Anything under a path containing
    `soa-dolphin-saves-backup` -- by name or by symlink target -- is read-only, always, and so is any
    root marked read-only.  The checksum is recomputed by saveedit's own `Save.write`.
  * **opened files** -- a save picked in the page has the ref `open/<n>`.  It is kept in memory, never written to
    disk, and its edited copy goes back to the browser as a download.
  * **soft warnings** the CLI does not give: a value above the cap the game's own code applies
    (`PartySetExp`: HP 9999, MP 99, EXP 99,999,999, magic exp 9999).  Warnings, never refusals.

What this does NOT prove: the same list as `saveedit.py`'s docstring (unk* fields, counters, ship hp,
the event block, every flag bit not named in names/flags.tsv).  The game does load an edited save: tried with
a level-99 edit and with a chest item added to an end-game save.
"""
import base64
import datetime
import glob
import os
import re
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools", "gamedata"))
import saveedit as SE            # noqa: E402
import saveedit_map as M         # noqa: E402

HOME = os.path.expanduser("~")
PROTECTED = SE.PROTECTED_DIR_MARK
NAME_RE = re.compile(r"^[A-Za-z0-9._ +()-]{1,80}\.gci$")

# id -> (label, path, writable).  `edited` is where "save as" goes by default.
DEFAULT_ROOTS = [
    ("card", "Dolphin memory card A", SE.DEFAULT_CARD, True),
    ("cardb", "Dolphin memory card B", SE.DEFAULT_CARD_B, True),
] + [
    ("card%s%s" % (slot.lower(), SE.CARD_FOLDERS[v].lower()), "Dolphin memory card %s (%s)" % (slot, SE.paths.VERSIONS[v]), SE.card(v, slot), True)
    for v in SE.paths.VERSIONS if v != SE.paths.VERSION for slot in "AB" if glob.glob(os.path.join(SE.card(v, slot), "8P-GEA?-*A_LEGEND*.gci"))
] + [
    ("edited", "Edited saves", os.path.join(HOME, "Documents", "soa-edited"), True),
]
DEFAULT_OUT_ROOT = "edited"

# Saves opened with the page's file picker.  The browser sends their bytes, not where they are, so they live in memory only
# and an edited one goes back as a download.  n -> {file, raw, edited}; the page calls one "open/<n>".
OPENED = ("open", "Opened files", "", False)
OPENED_MAX = 50
_opened = {}

_roots = None
_write_lock = threading.Lock()


class ApiError(Exception):
    pass


def configure(spec=None):
    """Set the roots from `id=path,id=path` (the `--save-roots` / `$SOA_SAVE_ROOTS` form), else defaults.
    An id of `backup`, or any path containing the protected mark, is read-only.  Without an `edited` id
    the output root is the first writable one, so a test pointing the server at scratch copies never
    reaches ~/Documents."""
    global _roots
    spec = spec if spec is not None else os.environ.get("SOA_SAVE_ROOTS")
    roots = []
    if spec:
        for part in spec.split(","):
            part = part.strip()
            if not part:
                continue
            rid, sep, path = part.partition("=")
            if not sep or not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", rid.strip()):
                raise SystemExit("--save-roots: %r is not id=path (id: letters, digits, _ -)" % part)
            path = os.path.abspath(os.path.expanduser(path.strip()))
            ro = rid.strip() == "backup" or PROTECTED in path or PROTECTED in os.path.realpath(path)
            labels = {d[0]: d[1] for d in DEFAULT_ROOTS}
            roots.append((rid.strip(), labels.get(rid.strip(), rid.strip()), path, not ro))
        if len({r[0] for r in roots} | {OPENED[0]}) != len(roots) + 1:
            raise SystemExit("--save-roots: an id is there twice, or is 'open'")
    else:
        roots = [r for r in DEFAULT_ROOTS if r[2]]
        roots += [("backup" if i == 0 else "backup%d" % (i + 1), "Backup of real saves", p, False)
                  for i, p in enumerate(sorted(glob.glob(os.path.join(HOME, "Documents", PROTECTED + "*"))))]
    _roots = roots
    return roots


def roots():
    if _roots is None:
        configure()
    return _roots


def out_root():
    ids = [r[0] for r in roots()]
    if DEFAULT_OUT_ROOT in ids:
        return DEFAULT_OUT_ROOT
    for r in roots():
        if r[3]:
            return r[0]
    return None


def _root(rid):
    for r in roots():
        if r[0] == rid:
            return r
    raise ApiError("unknown save root %r" % rid)


def _inside(path, base):
    path, base = os.path.realpath(path), os.path.realpath(base)
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


def split_ref(ref):
    """'card/8P-GEAE-SA_LEGENDS.001.gci' or 'edited/sub/x.gci' -> (root, absolute path).  Validates only."""
    if not isinstance(ref, str) or "/" not in ref:
        raise ApiError("bad save reference %r" % ref)
    rid, rel = ref.split("/", 1)
    r = _root(rid)
    parts = rel.split("/")
    if rel.startswith("/") or any(p in ("", ".", "..") for p in parts) or "\0" in rel or "\\" in rel:
        raise ApiError("bad save reference %r" % ref)
    if not rel.endswith(".gci"):
        raise ApiError("%s: only .gci files" % ref)
    path = os.path.join(r[2], *parts)
    if not _inside(path, r[2]):
        raise ApiError("%s: resolves outside the %s root" % (ref, rid))
    return r, path


def resolve_ref(ref):
    r, path = split_ref(ref)
    if not os.path.isfile(path):
        raise ApiError("%s: no such file" % ref)
    return r, path


def dir_path(d):
    """'card' or 'edited/sub' -> (root, absolute dir)."""
    rid, _, rel = (d or "").partition("/")
    r = _root(rid)
    parts = [p for p in rel.split("/") if p]
    if any(p in (".", "..") for p in parts) or "\\" in rel:
        raise ApiError("bad directory %r" % d)
    path = os.path.join(r[2], *parts)
    if not _inside(path, r[2]):
        raise ApiError("%s: resolves outside the %s root" % (d, rid))
    return r, path


def dolphin_running():
    """True when Dolphin runs (it only looks at the list of programs).  False when that list cannot be read."""
    if not os.path.isdir("/proc"):              # Windows, macOS
        cmd = ["tasklist", "/fo", "csv", "/nh"] if os.name == "nt" else ["ps", "-axco", "comm"]
        try:
            names = subprocess.run(cmd, capture_output=True, timeout=5).stdout.lower().splitlines()
        except (OSError, subprocess.SubprocessError):
            return False
        return any(n.lstrip(b'" ').startswith(b"dolphin") for n in names)
    try:
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    with open("/proc/%s/comm" % pid) as fh:
                        if fh.read().strip().startswith("dolphin-emu"):
                            return True
                except OSError:
                    pass
    except OSError:
        pass
    return False


def _is_soa(fp):
    """Header says Skies of Arcadia Legends, any version (a card also holds other games' .gci files: skip those)."""
    try:
        with open(fp, "rb") as fh:
            return fh.read(6) in {v.encode() for v in SE.paths.VERSIONS}
    except OSError:
        return False


def _gcis(path):
    try:
        return sorted(f for f in os.listdir(path)
                      if f.endswith(".gci") and os.path.isfile(os.path.join(path, f)) and _is_soa(os.path.join(path, f)))
    except OSError:
        return []


def locations():
    """Every directory the page can pick: each root, plus its immediate subdirectories that hold saves."""
    out = []
    if _opened:
        out.append({"id": "open", "root": "open", "label": OPENED[1], "path": "", "writable": False, "exists": True, "count": len(_opened)})
    for rid, label, path, writable in roots():
        out.append({"id": rid, "root": rid, "label": label, "path": path, "writable": writable,
                    "exists": os.path.isdir(path), "count": len(_gcis(path))})
        if os.path.isdir(path):
            for sub in sorted(os.listdir(path)):
                sp = os.path.join(path, sub)
                if os.path.isdir(sp) and not os.path.islink(sp) and _gcis(sp):
                    out.append({"id": rid + "/" + sub, "root": rid, "label": "%s / %s" % (label, sub), "path": sp,
                                "writable": writable, "exists": True, "count": len(_gcis(sp))})
    return out


def roots_json():
    return {"locations": locations(), "out_root": out_root(), "dolphin_running": dolphin_running(),
            "protected_mark": PROTECTED, "api": "save"}


def list_dir(d):
    if d == "open":
        return {"dir": d, "path": "", "writable": False, "exists": True, "saves": _opened_rows()}
    r, path = dir_path(d)
    saves = []
    if os.path.isdir(path):
        for f in _gcis(path):
            fp = os.path.join(path, f)
            ref = d.rstrip("/") + "/" + f
            try:
                s = SE.Save.load(fp)
            except (SE.SaveError, OSError) as e:
                saves.append({"ref": ref, "file": f, "error": str(e).replace(fp + ": ", "")})
                continue
            row = SE.summary(s)
            row.update({"ref": ref, "file": f, "mtime": datetime.datetime.fromtimestamp(os.path.getmtime(fp)).strftime("%Y-%m-%d %H:%M:%S")})
            saves.append(row)
    return {"dir": d, "path": path, "writable": r[3], "exists": os.path.isdir(path), "saves": saves}


def _keep(name, raw, edited=False):
    n = max(_opened, default=0) + 1
    _opened[n] = {"file": name, "raw": bytes(raw), "edited": edited}
    while len(_opened) > OPENED_MAX:
        del _opened[min(_opened)]
    return "open/%d" % n


def open_file(req):
    """A save picked in the page: {name, data: base64}.  Returns its ref; the same file opened again keeps the one it has."""
    name = os.path.basename(str(req.get("name") or "").replace("\\", "/"))
    try:
        raw = base64.b64decode(req.get("data") or "", validate=True)
    except ValueError:
        raise ApiError("%s: could not be read" % name) from None
    if len(raw) >= 0x80000 and len(raw) % 0x2000 == 0:
        raise ApiError("%s is a whole memory card. Export the save from it first: in Dolphin, Tools, Memory Card Manager" % name)
    if len(raw) != SE.GCI_SIZE:
        raise ApiError("%s is not a Skies of Arcadia Legends save (a .gci file of %s bytes)" % (name, format(SE.GCI_SIZE, ",")))
    try:
        SE.Save(raw, name)
    except SE.SaveError:
        raise ApiError("%s is a save of another game" % name) from None
    stem = re.sub(r"[^A-Za-z0-9._ +()-]", "_", os.path.splitext(name)[0]).lstrip(".")[:76] or "save"
    with _write_lock:
        for n, o in _opened.items():
            if o["raw"] == raw and o["file"] == stem + ".gci":
                return {"ok": True, "ref": "open/%d" % n}
        return {"ok": True, "ref": _keep(stem + ".gci", raw)}


def _opened_rows():
    rows = []
    for n, o in list(_opened.items()):
        row = SE.summary(SE.Save(o["raw"], o["file"]))
        row.update({"ref": "open/%d" % n, "file": o["file"], "edited": o["edited"]})
        rows.append(row)
    return rows


def load_save(ref):
    if isinstance(ref, str) and ref.startswith("open/"):
        o = _opened.get(int(ref[5:])) if ref[5:].isdecimal() else None
        if o is None:
            raise ApiError("this file is no longer open: open it again")
        return OPENED, o["file"], SE.Save(o["raw"], o["file"])
    r, path = resolve_ref(ref)
    s = SE.Save.load(path)
    return r, path, s


def show(ref):
    r, path, s = load_save(ref)
    j = SE.describe(s)
    j.update({"ref": ref, "file": os.path.basename(path), "writable": r[3], "root": r[0]})
    return j


def diff(a, b):
    _ra, _pa, A = load_save(a)
    _rb, _pb, B = load_save(b)
    j = SE.diff_data(A, B)
    j.update({"a_ref": a, "b_ref": b})
    return j


_OPENERS = None


def _openers():
    """First dialogue line of every script event, read from your extracted disc once (game text: never in the repo)."""
    global _OPENERS
    if _OPENERS is None:
        try:
            import scriptflags
            _OPENERS = scriptflags.event_openers()
        except Exception:           # no disc mirror: the page shows the leads without the lines
            _OPENERS = {}
    return _OPENERS


_INDEX = None
_INDEX_LOCK = threading.Lock()


def _index():
    """scriptflags.Index (every flag site + every parsed script), built once per server (~10 s)."""
    global _INDEX
    with _INDEX_LOCK:
        if _INDEX is None:
            import scriptflags
            import sctdis
            if not sctdis.is_warm():
                sctdis.warm()
            _INDEX = scriptflags.Index()
    return _INDEX


def warm_index():
    threading.Thread(target=lambda: _try(_index), daemon=True).start()


def _try(fn):
    try:
        fn()
    except Exception:
        pass


def flag_context(kind, ident, prefer=None):
    """Everything known about one flag / event byte for the side pane: the flags.tsv row, the script summary, the
    zone run it sits in, and (when the disc mirror is there) every script site with its full dialogue."""
    kind = "event" if kind == "event" else "flag"
    i = int(str(ident), 0)
    info = (M.FLAG_INFO if kind == "flag" else M.EVENT_INFO).get(i)
    summ = (M.SCRIPT_FLAGS if kind == "flag" else M.SCRIPT_EVENTS).get(i)
    out = {"kind": kind, "id": i, "named": info, "summary": summ, "zone": None, "scripts": None, "error": ""}
    if kind == "flag":
        for z in _zones():
            if int(z["lo"]) <= i <= int(z["hi"]):
                out["zone"] = z
                break
        out["collectible"] = M.collectible_hint(i)
        out["block"] = next((b for b in M.FLAG_BLOCKS if int(b["lo"]) <= i <= int(b["hi"])), None)
        mm = next((m for m in M.MINIMAPS if int(m["base"]) <= i < int(m["base"]) + 256), None)
        if mm:
            o = i - int(mm["base"])
            out["minimap"] = dict(mm, row=o // 16, col=o % 16)
        if 0x800 <= i < 0x800 + len(M.CHESTS):
            out["chest"] = M.CHESTS[i - 0x800]
    try:
        out["scripts"] = _index().context(kind, i, prefer=prefer)
    except Exception as e:      # no disc mirror: the page shows the committed summary only
        out["error"] = "script context unavailable: %s" % e
    return out


def story_presets():
    """tables/story_presets.json, trimmed for the picker."""
    import storypreset
    d = storypreset.load()
    names = SE.party_names()
    ships = SE.ship_names()
    out = []
    for k, p in sorted(d["presets"].items()):
        party = [names[c] for act, c in p["party"] if act == "join"]
        sid = p["ships"][-1] if p["ships"] else -1
        out.append({"part": k, "area": p["area_name"], "map": "a%03d%s" % (p["area"], p["area_sub"]),
                    "party": party, "ship": ships[sid] if 0 <= sid < len(ships) else "none",
                    "flags": len(p["flags"]), "chain": p["chain"]})
    return {"presets": out}


def story_preset(ref, part, add_only=False, debug_items=False):
    """The assignments that put the save `ref` at the start of `part` (storypreset.assigns)."""
    import storypreset
    _r, _path, s = load_save(ref)
    lst, notes = storypreset.assigns(s, part, add_only=add_only, debug_items=debug_items)
    return {"assigns": lst, "notes": notes}


_ZONES = None


def _zones():
    global _ZONES
    if _ZONES is None:
        path = SE.paths.table("flag_zones.tsv")
        _ZONES = []
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                head = f.readline().rstrip("\n").split("\t")
                _ZONES = [dict(zip(head, ln.rstrip("\n").split("\t"))) for ln in f if ln.strip()]
    return _ZONES


def catalog():
    c = SE.catalog()
    c["script_flags"] = {str(k): {f: r[f] for f in ("part", "zone", "areas", "set_in", "cleared_in", "n_set", "n_test")}
                         for k, r in M.SCRIPT_FLAGS.items()}
    c["event_openers"] = _openers()
    c["flag_blocks"] = M.FLAG_BLOCKS
    c["minimaps"] = M.MINIMAPS
    c["discoveries"], c["moonfish"], c["chams"], c["crew"] = M.DISCOVERIES, M.MOONFISH, M.CHAMS, M.CREW
    warm_index()                # the side pane's flag context is ready by the first click
    return c


# ------------------------------------------------------------------ editing
SOFT_CAPS = [   # (key suffix, max, why) -- the game's own clamps (saveedit_map evidence); warnings only
    ("hp", 9999, "PartySetExp caps HP at 9999"), ("hpmax", 9999, "PartySetExp caps max HP at 9999"),
    ("mp", 99, "PartySetExp caps MP at 99"), ("mpmax", 99, "PartySetExp caps max MP at 99"),
    ("exp", 99999999, "PartySetExp caps EXP at 99,999,999"),
]


def _soft(assigns):
    out = []
    for kv in assigns:
        if "=" not in kv:
            continue
        k, v = kv.split("=", 1)
        k = k.strip().lower()
        try:
            n = int(v, 0)
        except ValueError:
            continue
        head, _, suf = k.partition(".")
        if head in M.CHARA_NAMES:
            for s_, mx, why in SOFT_CAPS:
                if suf == s_ and n > mx:
                    out.append({"key": k, "warning": "%d is above the game's cap %d (%s)" % (n, mx, why)})
            if suf == "level" and not 1 <= n <= 99:
                out.append({"key": k, "warning": "level %d is outside 1..99" % n})
            if suf.startswith("maglevel_") and not 0 <= n <= 6:
                out.append({"key": k, "warning": "magic level %d is outside 0..6" % n})
            if suf.startswith("magexp_") and n > 9999:
                out.append({"key": k, "warning": "magic exp %d is above the game's cap 9999" % n})
    return out


def _apply(s, assigns):
    if not isinstance(assigns, list) or not all(isinstance(x, str) for x in assigns):
        raise ApiError("assigns must be a list of 'key=value' strings")
    if len(assigns) > 4000:
        raise ApiError("too many assignments")
    res = SE.edit_save(s, assigns)
    res["warnings"].extend(_soft(assigns))
    res["warnings"].extend(_story_gaps(s, assigns))
    return res


def _story_gaps(s, assigns):
    """A story flag switched on whose earlier flags are off, or off while a later one that needs it is on."""
    out, on = [], None
    for kv in assigns:
        m = re.fullmatch(r"flag\.(\d+)=([01])", kv.strip())
        info = M.FLAG_INFO.get(int(m[1])) if m else None
        if not info or not info.get("beat"):
            continue
        on = s.flags_set() if on is None else on
        name = lambda i: "%d %s" % (i, M.FLAG_INFO.get(i, {}).get("name", ""))
        if m[2] == "1":
            lost = [i for i in info["needs"] if i not in on]
            if lost:
                out.append({"key": "flag." + m[1], "warning": "needs " + ", ".join(name(i) for i in lost[:3])})
        else:
            later = [i for i in sorted(on) if int(m[1]) in M.FLAG_INFO.get(i, {}).get("needs", ())]
            if later:
                out.append({"key": "flag." + m[1], "warning": "still needed by " + ", ".join(name(i) for i in later[:3])})
    return out


def check(ref, assigns):
    """Validate without writing: the same code path `write` uses, on an in-memory copy."""
    _r, _path, s = load_save(ref)
    res = _apply(s, assigns)
    res["ok"] = not res["errors"]
    res["would_change"] = bool(assigns)
    return res


def write(req):
    with _write_lock:
        return _write(req)


def _out_name(req, src_path):
    name = req.get("out_name") or os.path.basename(src_path)
    if not NAME_RE.match(name) or name.startswith("."):
        raise ApiError("output name %r: letters, digits, . _ - + ( ) space, ending in .gci" % name)
    return name


def _write(req):
    """Apply `assigns` to the save `ref` and write it.

    mode 'saveas' (default): into `out_dir` (a location id; default the edited root) as `out_name`
      (default: the source file name).  A destination that already exists needs `replace: true`, and is
      backed up first.  The destination being the source itself is refused here: that is 'overwrite'.
    mode 'overwrite': back up the source to <file>.bak-<stamp>, then write it in place.
    mode 'download': write nothing; the edited save goes back in `data` (base64) for the browser to download, and stays open.
    """
    ref = req.get("ref")
    mode = req.get("mode", "saveas")
    if mode not in ("saveas", "overwrite", "download"):
        raise ApiError("mode must be saveas, overwrite or download")
    src_root, src_path, s = load_save(ref)
    res = _apply(s, req.get("assigns", []))
    if res["errors"]:
        res["ok"] = False
        return res
    if mode == "download":
        name = _out_name(req, src_path)
        s.fix_checksum()
        return {"ok": True, "mode": mode, "file": name, "data": base64.b64encode(s.raw).decode(), "ref": _keep(name, s.raw, True),
                "checksum_ok": s.checksum_ok(), "warnings": res["warnings"], "notes": res["notes"], "errors": []}
    if src_root is OPENED:
        raise ApiError("an opened file can only be downloaded")
    backup = None
    if mode == "overwrite":
        if not src_root[3]:
            raise ApiError("%s root is read-only" % src_root[0])
        dest_root, dest = src_root, src_path
        d_ref = ref
    else:
        out_dir = req.get("out_dir") or out_root()
        if not out_dir:
            raise ApiError("no writable output directory is configured")
        dest_root, dest_dir = dir_path(out_dir)
        if not dest_root[3]:
            raise ApiError("%s is read-only" % dest_root[0])
        name = _out_name(req, src_path)
        dest = os.path.join(dest_dir, name)
        d_ref = out_dir.rstrip("/") + "/" + name
        if os.path.realpath(dest) == os.path.realpath(src_path):
            raise ApiError("that is the original file: use 'overwrite original' (which makes a backup first)")
        if os.path.lexists(dest) and not req.get("replace"):
            return {"ok": False, "errors": [{"key": "out_name", "error": "%s already exists" % name}],
                    "warnings": res["warnings"], "notes": res["notes"], "exists": True}
    # the hard stops, evaluated on the final destination
    SE.guard_out(dest)
    if PROTECTED in os.path.realpath(os.path.dirname(dest)):
        raise ApiError("refusing to write under the save backup")
    if not _inside(dest, dest_root[2]):
        raise ApiError("destination leaves its root (a symlink?)")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.lexists(dest):
        backup = SE.backup(dest)
    s.path = dest
    s.fix_checksum()
    tmp = dest + ".part"               # a half-written file must never carry the .gci name
    with open(tmp, "wb") as fh:
        fh.write(s.raw)
    os.replace(tmp, dest)
    chk = SE.Save.load(dest)
    if chk.raw != s.raw or not chk.checksum_ok() or not chk.magic_ok():
        raise ApiError("%s: read-back check failed (file written but does not verify)" % dest)
    return {"ok": True, "mode": mode, "path": dest, "ref": d_ref, "backup": backup,
            "checksum": "0x%08X" % chk.stored_checksum(), "checksum_ok": chk.checksum_ok(),
            "warnings": res["warnings"], "notes": res["notes"], "errors": [],
            "summary": SE.summary(chk), "dolphin_running": dolphin_running()}


# ------------------------------------------------------------------ the walkthrough (tools/gamedata/walkthrough.py)
def walkthrough():
    """tables/walkthrough.json with every flag / event / group named from the current names/flags.tsv."""
    import walkthrough as W
    if not os.path.exists(SE.paths.table("walkthrough.json")):
        raise ApiError("tables/walkthrough.json is missing")
    w = W.load()
    names, blocks = {}, {}
    for c in w["checkpoints"]:
        for i in c["flags"]:
            names[i] = M.flag_label(i)
            blocks[i] = W.block_group(i)
    for sg in w["segments"]:
        for ch in sg["changes"]:
            if ch["kind"] == "flag":
                names[ch["id"]] = M.flag_label(ch["id"])
                blocks[ch["id"]] = W.block_group(ch["id"])
            else:
                ch["name"] = M.event_label(ch["id"])
    for c in w["checkpoints"]:
        c["event_names"] = {k: M.event_label(int(k, 16)) for k in c["events"]}
    for gid, g in w["groups"].items():
        tsv = sorted({M.FLAG_INFO.get(i, {}).get("group", "") for i in g["flags"]} - {""})
        g["name"] = " / ".join(tsv) if tsv else "changed together"
        g["named"] = bool(tsv)
    w["names"] = {str(k): v for k, v in names.items()}
    w["blocks"] = {str(k): v for k, v in blocks.items()}
    return w


def walkthrough_assigns(ref, cp_id):
    import walkthrough as W
    w = W.load()
    cp = next((c for c in w["checkpoints"] if c["id"] == cp_id), None)
    if cp is None:
        raise ApiError("no checkpoint %r" % cp_id)
    _r, _path, s = load_save(ref)
    lst = W.apply_assigns(cp, s)
    return {"assigns": lst, "notes": ["world state of checkpoint '%s': %d flag / story-byte edits; characters, items, "
                                      "chests and collectibles stay as they are" % (cp["title"], len(lst))]}


# ------------------------------------------------------------------ the guide (tools/gamedata/guide.py): walkthrough by area / quest
def guide():
    """tables/guide.json with names resolved live and the explorers' cat / noise tags on every write, plus the
    walkthrough checkpoints (for "copy this checkpoint's world state onto a save")."""
    import guide as G
    import scriptapi
    if not os.path.exists(SE.paths.table("guide.json")):
        raise ApiError("tables/guide.json is missing: python3 tools/gamedata/guide.py build")
    g = G.load()

    def tag(w):
        w["name"] = M.flag_label(w["id"]) if w["kind"] == "flag" else M.event_label(w["id"])
        loc = M.local_name(w["id"], "a" + w["script"][2:]) if w["kind"] == "flag" else None
        if loc:
            w["name"], w["local"] = "%s [%s]" % (loc["name"], loc["status"]), True
        w.update(scriptapi.tags(w["kind"], w["id"]))

    for sec in g["sections"]:
        for gr in sec["groups"]:
            for st in gr["steps"]:
                for w in st["writes"]:
                    tag(w)
            for w in gr["all"]["writes"]:
                tag(w)
    for d in g["world"]["discoveries"]:          # placement is hand data, edited live in the bits page
        d["after"] = M.FLAG_INFO.get(d["flag"], {}).get("during", "")
    g["parts"] = scriptapi.parts()
    try:
        import walkthrough as W
        g["checkpoints"] = {c["id"]: c for c in W.load()["checkpoints"]}
    except Exception:
        g["checkpoints"] = {}
    return g
