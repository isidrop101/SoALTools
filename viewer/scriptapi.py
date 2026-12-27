"""Script explorer + bit explorer API for the viewer's `scripts` and `bits` views (save mode).

Read-only.  Everything comes from the field scripts on your extracted disc through
tools/gamedata/sctdis.py (the disassembler: every label decoded instruction by instruction, with its trigger,
callers and per-instruction path conditions) and tools/gamedata/scriptflags.py (`Index`: every flag / event-byte
site, each one a decoded instruction), and from the committed name tables (names/flags.tsv, names/flag_blocks.tsv,
tables/walkthrough.json).  Dialogue is read from the disc at request time and never written anywhere.

What it does not prove: a label's listing is its decode order (the order the VM runs it, branches aside); `cond`
is the If / Switch gate inside the label only (a label reached by GOSUB inherits its caller's gate -- `callers`
names them); which placed object carries an `M%05d` event number is placement data (the trigger gives the kind of
contact: A button / walk into / other).
"""
import collections
import os
import re

import bitclass
import saveapi
import saveedit_map as M

def _sf():
    import scriptflags
    return scriptflags


def _map_id(sc):
    return "a%03d%s" % (sc.stage, sc.letter) if sc.stage is not None else ""


def bit_name(kind, i, map_id=""):
    """(name, is_local): a per-map flags.tsv `local` row on this map first, then the global label."""
    if kind == "flag":
        loc = M.local_name(i, map_id) if map_id else None
        if loc:
            return "%s [%s]" % (loc["name"], loc["status"]), True
        return M.flag_label(i), False
    return M.event_label(i), False


def _block(i):
    for b in M.FLAG_BLOCKS:
        if int(b["lo"]) <= i <= int(b["hi"]):
            return b["group"]
    return "unknown"


# ---- categories and noise (the explorers' filters)
# cat: what kind of bit it is, from names/flag_blocks.tsv (flags) or the flags.tsv category (event bytes).
CAT_OF_BLOCK = {"story": "story", "places": "places", "world": "world", "worldgrid": "world", "chests": "collect",
                "collectible": "collect", "system": "system", "scratch": "scratch", "minimap": "minimap",
                "unknown": "other", "unused": "other"}
SCENE_BITS = {1024, 1087, 1094}          # the cutscene bracket: in nearly every script
NOISE_SPREAD = 40                        # a system / scratch / work bit touched by this many scripts is bookkeeping
_SPREAD = None


def spread():
    """{(kind, id): number of game scripts (debug ones excluded) that write or read it}."""
    global _SPREAD
    if _SPREAD is None:
        f = collections.defaultdict(set)
        for r in saveapi._index().rows:
            if not r["debug"]:
                f[(r["kind"], r["id"])].add(r["file"])
        _SPREAD = {k: len(v) for k, v in f.items()}
    return _SPREAD


def cat_of(kind, i):
    if kind == "event":
        c = M.EVENT_INFO.get(i, {}).get("category", "")
        return "story" if c == "story" else "events"
    return CAT_OF_BLOCK.get(_block(i), "other")


def is_noise(kind, i):
    """Bookkeeping, not meaning: the cutscene bracket, and any system / scratch / unnamed work bit or byte that
    dozens of scripts touch (story flags are never noise, however widely they are tested)."""
    if kind == "flag" and i in SCENE_BITS:
        return True
    c = cat_of(kind, i)
    return c in ("system", "scratch", "events", "other") and spread().get((kind, i), 0) >= NOISE_SPREAD


def tags(kind, i):
    return {"cat": cat_of(kind, i), "noise": is_noise(kind, i), "spread": spread().get((kind, i), 0)}


def scripts():
    """One row per script: area, labels, and how many flag / event sites it has."""
    ix = saveapi._index()
    per = collections.defaultdict(collections.Counter)
    touched = collections.defaultdict(set)
    for r in ix.rows:
        per[r["file"]][r["action"]] += 1
        if r["action"] != "test":
            touched[r["file"]].add((r["kind"], r["id"]))
    out = []
    sf = _sf()
    for name, sc in sorted(ix.scripts.items(), key=lambda kv: kv[0].lower()):
        c = per.get(name, {})
        out.append({"name": name, "area": sf.area_name(sc.stage, sc.letter), "map": _map_id(sc), "stage": sc.stage,
                    "debug": sc.debug, "labels": len(sc.labels), "lines": sum(1 for t in sc.say if t["inline"]),
                    "sets": c.get("set", 0) + c.get("write", 0), "clears": c.get("clear", 0) + c.get("toggle", 0),
                    "tests": c.get("test", 0), "writes_bits": len(touched.get(name, ()))})
    return {"scripts": out}


def script(name):
    """One script as a listing built from sctdis.load(name): per label, its trigger and callers, then its flag /
    event sites (each with its path condition) and its dialogue at the instruction that prints it, in decode
    order; plus the script's memory summary (every bit it writes and reads)."""
    ix = saveapi._index()
    sc = ix.scripts.get(name)
    if sc is None:
        raise saveapi.ApiError("no script %r" % name)
    sf = _sf()
    mp = _map_id(sc)
    rows = [r for r in ix.rows if r["file"] == name]
    at = collections.defaultdict(list)
    for r in rows:
        at[r["offset"]].append(r)
    names = sf.op_names()

    def site(r):
        nm, loc = bit_name(r["kind"], r["id"], mp)
        return {"t": "site", "off": r["offset"], "action": r["action"], "kind": r["kind"], "id": r["id"],
                "name": nm, "local": loc, "value": r["value"], "expr": r["expr"], **tags(r["kind"], r["id"]),
                "op": names.get(r["opcode"], str(r["opcode"])) if r["action"] == "test" or r["detail"] else "",
                "gated": r["gated"], "cond": r["cond"]}

    def line(t):
        d = sf.dialogue_line(t)
        return {"t": "line", "off": t["pos"], "speaker": d["speaker"], "text": d["text"]}

    labels = []
    for lab in sc.spans:
        items = []
        for ins in lab["insns"]:
            rs = at.get(ins["off"], [])
            items += [site(r) for r in rs if r["action"] != "test"] + [site(r) for r in rs if r["action"] == "test"]
            items += [line(t) for t in sc.lines(ins["off"], ins["off"] + 1)]
        nm = lab["name"]
        kind = "message" if sf.is_message_label(nm) else "library" if nm.startswith(sf.LIB_PREFIX) else "code"
        m = sf.EVENT_ID.match(nm)
        ev = (m.group(1).lower() + m.group(2)) if m else ""
        labels.append({"name": nm, "offset": lab["offset"], "size": lab["end"] - lab["offset"], "kind": kind,
                       "event": ev, "opens": sf.clean(sc.event_line(ev)) if ev else "",
                       "aliases": sc.aliases.get(lab["offset"], []),
                       "trigger": sc.trigger(lab["offset"]), "callers": lab["callers"],
                       "items": items, "n_sites": sum(1 for x in items if x["t"] == "site")})
    summary = {}
    for r in rows:
        key = "%s:%d" % (r["kind"], r["id"])
        s = summary.setdefault(key, {"kind": r["kind"], "id": r["id"], "set": 0, "clear": 0, "test": 0,
                                     "values": set(), "labels": set()})
        s[{"toggle": "clear", "write": "set"}.get(r["action"], r["action"])] += 1
        if r["value"] != "":
            s["values"].add(str(r["value"]))
        s["labels"].add(r["label"])
    mem = []
    for s in summary.values():
        nm, loc = bit_name(s["kind"], s["id"], mp)
        mem.append(dict(s, name=nm, local=loc, values=sorted(s["values"]), labels=sorted(s["labels"]),
                        **tags(s["kind"], s["id"]), block=_block(s["id"]) if s["kind"] == "flag" else "event"))
    mem.sort(key=lambda s: (s["kind"], s["id"]))
    chains = sorted({re.sub(r"\.sct$", "", c["target"], flags=re.I) for c in sc.d["chains"] if c["kind"] == "warp"}
                    - {name})
    return {"name": name, "area": sf.area_name(sc.stage, sc.letter), "map": mp, "debug": sc.debug,
            "labels": labels, "memory": mem, "chains": chains}


def bits(kind="flag"):
    """Every flag (or event byte) a script touches or names/flags.tsv names: the explorer's index."""
    kind = "event" if kind == "event" else "flag"
    src = M.SCRIPT_FLAGS if kind == "flag" else M.SCRIPT_EVENTS
    info = M.FLAG_INFO if kind == "flag" else M.EVENT_INFO
    ids = set(src) | set(info) | (set(M.LOCAL_INFO) if kind == "flag" else set())
    out = []
    for i in sorted(ids):
        r = src.get(i, {})
        n = info.get(i, {})
        out.append({"id": i, "name": M.flag_label(i) if kind == "flag" else M.event_label(i),
                    "status": n.get("status", ""), "block": _block(i) if kind == "flag" else "event",
                    "n_set": int(r.get("n_set") or 0), "n_clear": int(r.get("n_clear") or 0),
                    "n_test": int(r.get("n_test") or 0), "areas": r.get("areas", ""),
                    "locals": len(M.LOCAL_INFO.get(i, [])) if kind == "flag" else 0, **tags(kind, i),
                    "part": n.get("part", ""), "during": n.get("during", "")})
    return {"kind": kind, "bits": out, "blocks": M.FLAG_BLOCKS, **edit_meta()}


def bit(kind, ident, prefer=None):
    """flag_context (writers with dialogue, readers with the gated lines) + per-map names + where the walkthrough
    saw it change.  `prefer` (script names): their sites are listed first, ahead of the caps."""
    kind = "event" if kind == "event" else "flag"
    i = int(str(ident), 0)
    out = saveapi.flag_context(kind, i, prefer=set(prefer) if prefer else None)
    out["locals"] = M.LOCAL_INFO.get(i, []) if kind == "flag" else []
    out["class"] = bitclass.classify(kind, i)                 # {cls, conf, why}: tools/gamedata/bitclass.py
    out["edit"] = edit_meta()
    out["walk"] = []
    try:
        import walkthrough as W
        w = W.load()
        for sg in w["segments"]:
            for c in sg["changes"]:
                if c["kind"] == kind and c["id"] == i:
                    out["walk"].append({"from": sg["from"], "to": sg["to"], "note": c["step_note"],
                                        "on": c.get("on"), "value": c.get("to")})
        out["walk_state"] = [cp["id"] for cp in w["checkpoints"] if kind == "flag" and i in cp["flags"]]
    except Exception:
        pass
    return out


# ---- editing names/flags.tsv from the bits page (hand data: your names, parts, statuses)
PARTS_TSV = os.path.join(os.path.dirname(M.FLAGS_TSV), "parts.tsv")
EDIT_FIELDS = ("name", "status", "category", "scope", "part", "during", "group", "evidence")
_EDIT_LOCK = __import__("threading").Lock()


def parts():
    """names/parts.tsv: [{kind: main|side, name, note}] in order (main parts = story order)."""
    if not os.path.exists(PARTS_TSV):
        return []
    with open(PARTS_TSV, encoding="utf-8") as f:
        head = f.readline().rstrip("\n").split("\t")
        return [dict(zip(head, ln.rstrip("\n").split("\t"))) for ln in f if ln.strip()]


def edit_meta():
    return {"parts": parts(), "statuses": list(M.FLAG_STATUSES), "categories": list(M.FLAG_CATEGORIES)}


def _clean(v):
    return " ".join(str(v or "").replace("\t", " ").split())


def edit_flag(req):
    """Set the hand fields of one flag / event byte in names/flags.tsv: the bit's own row is updated, or a new
    single-id row is added (it overrides a range row covering the bit).  A new part name is appended to
    names/parts.tsv (`new_part_kind` main|side).  Names reload at once."""
    kind = "event" if req.get("kind") == "event" else "flag"
    i = int(str(req.get("id")), 0)
    vals = {k: _clean(req.get(k, "")) for k in EDIT_FIELDS if k in req}
    if "status" in vals and vals["status"] not in M.FLAG_STATUSES:
        raise saveapi.ApiError("status must be one of %s" % ", ".join(M.FLAG_STATUSES))
    if "category" in vals and vals["category"] not in M.FLAG_CATEGORIES:
        raise saveapi.ApiError("category must be one of %s" % ", ".join(M.FLAG_CATEGORIES))
    known = {p["name"] for p in parts()}
    with _EDIT_LOCK:
        for fld in ("part", "during"):
            v = vals.get(fld, "")
            if v and v not in known:
                pk = req.get("new_part_kind") if fld == "part" else "main"
                if pk not in ("main", "side"):
                    raise saveapi.ApiError("%r is not in names/parts.tsv: pick it, or add it as a new main / side part" % v)
                with open(PARTS_TSV, "a", encoding="utf-8", newline="\n") as f:
                    f.write("%s\t%s\t\n" % (pk, v))
                known.add(v)
        with open(M.FLAGS_TSV, encoding="utf-8") as f:
            lines = f.read().splitlines()
        head = lines[0].split("\t")
        ident = ("0x%03X" % i) if kind == "event" else str(i)
        row_i = None
        for k, ln in enumerate(lines[1:], 1):
            c = ln.split("\t")
            if c[0] == kind and c[1] in (ident, str(i)) and "-" not in c[1]:
                row_i = k
                break
        if row_i is None:
            base = (M.FLAG_INFO if kind == "flag" else M.EVENT_INFO).get(i, {})
            r = {h: "" for h in head}
            r.update(kind=kind, id=ident, category=base.get("category") or "story", status=base.get("status") or "candidate",
                     name=base.get("name") or "", scope=base.get("scope") or "global")
            lines.append("\t".join(r[h] for h in head))
            row_i = len(lines) - 1
        c = lines[row_i].split("\t")
        c += [""] * (len(head) - len(c))
        r = dict(zip(head, c))
        r.update(vals)
        if not r["name"]:
            raise saveapi.ApiError("a row needs a name")
        lines[row_i] = "\t".join(r[h] for h in head)
        tmp = M.FLAGS_TSV + ".part"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        try:
            M.load_flag_names(tmp)                  # a bad row must never reach the real file
        except ValueError as e:
            os.remove(tmp)
            raise saveapi.ApiError(str(e).replace(tmp, "names/flags.tsv"))
        os.replace(tmp, M.FLAGS_TSV)
        M.KNOWN_FLAGS, M.KNOWN_EVENTS, M.FLAG_INFO, M.EVENT_INFO = M.load_flag_names()
    return {"ok": True, "kind": kind, "id": i, "row": r}
