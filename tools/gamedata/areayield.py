#!/usr/bin/env python3
"""What can a field area (or a walkthrough area group) give the player?  Chests, script rewards, bits set, enemies + loot.

    tools/gamedata/areayield.py a101b                    # one area, readable
    tools/gamedata/areayield.py --group "Valuan Battleship"   # the six areas of a names/guide.tsv group, merged
    tools/gamedata/areayield.py a101b --json             # the dict below (the viewer's /api/level/yield serves the same)
    tools/gamedata/areayield.py --groups                 # the groups names/guide.tsv names, with their areas

API (used by viewer/levelapi.py):
    area_yield(area, bitinfo=None) -> {area, script, name, chests, rewards, bits, forced, random, notes}
    group_yield(group)             -> {group, areas:[...], <the same sections merged, every row tagged with its area>}
    groups()                       -> {group: [area, ...]}  (names/guide.tsv `group` x `maps` / `refs` me028e:a07)

Everything is joined from the other decoders -- nothing is re-parsed here:

  * **chests**  -- the area's `field/a<area>.mld` records of kind `treasure` (mldarea.py; params[8] = the chest number, proven:
                   flag 0x800 + n is the opened bit its script tests), contents from tables/chests.tsv (the DOL table
                   TreasureKind, chests.py), position from the record, the label `M%05d` = its objId and the scptTREASURE
                   site in it (sctdis).
  * **rewards** -- every script instruction that hands the player something, decoded from `field/me<area>.sct` with its
                   operands (sctdis.Insn.args / Expr.const): 20 AddItem (one of the item), 21 DelItem (taken), 244
                   TreasureFlag, 233 ChamGet (Cham / Abirik Cham / Chom + flag 0xA00+n), 177 GetHakken (discovery index
                   -> tables/discoveries.tsv), 157 PartyJoin / 158 + 227 PartyLeave, 218 CrewJoin (crew.tsv), 222
                   ShipInstall.  154 TREASURE is not repeated here when its chest resolved (it is in `chests`).  Each carries
                   its label, the engine's trigger for it, its own path condition and the GOSUB/Goto chain from the entry
                   label (`via`: the gate of the call sites, which sctdis `cond` does not include).
  * **bits**    -- the flags / event bytes the area's reachable labels set or clear (sctdis writes, deduped), plus the chest
                   bits the TREASURE handler sets.  Names/categories come from the `bitinfo(kind, id, map)` callback (the
                   viewer passes scriptapi's); without one only the names/flags.tsv name is given.
  * **forced**  -- opcode 112 `scptEncountForce a, party, stage, kind` (scpt_op_main.c, src/game/field/fld_encounter.c,
                   btl_unit.c): a != 0 -> `party` indexes the 0x25-byte formation records at +0x640
                   of `battle/epevent.evp` (enemy ids at slots 4..10); a == 0 -> `party` is a row of the area's own
                   `_ep.enp` (10 bytes at +0x2A0: u8 formation, u8 ?, 8 x enemy id).  `stage` = the battle background
                   (`btlStageResList`).  Enemy records come from the same file (BattleGetEnemyRecord, btl_unit.c).
  * **random**  -- `field/a<area>.ect` blocks (disc.parse_ect) x `_ep.enp`: block b is encounter zone b+1 (fldEncountRoll indexes
                   `fldEncEctCur + zone` then steps back one), `rate_pct`, and per party slot a weight (out of 100); a slot is a
                   row of the `.enp` party table as above.  Each enemy: the area copy of its record (id -> offset header),
                   with exp, gold and the 4-slot drop table.

What it does not prove:
  * which random zone a given spot of the map is in (the ground node's zone id, fldGroundAttr, is not decoded), and whether
    a script switches random battles off (the alarm switch in a101b): `random` lists every zone's table;
  * that a reward label is ever reached: `via` is the static call chain and its gates, flags are not evaluated;
  * labels with no entry path (trigger "unreferenced" / message blocks) are left out of `rewards` and `bits`;
  * GetHakken ids >= 0x1194 index the placed object's own list (not decoded: the row says so), and PartyJoin's
    operand is a party slot (names from party_chars.tsv);
  * drop percentages are the record's raw {pct, count, item}; exp and gold are the record fields (0x1E / 0x20), not
    modified by anything the battle code does at the end (level scaling, Vyse title bonuses are not applied);
  * an enemy whose English name is not in names/enemy_names.tsv shows its Japanese record name only (the global
    `ecinit` copy of the same id may carry a different name: `alt`).
Needs the decompressed disc mirror (`aklz.py unpack`).
"""
import argparse
import json
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz  # noqa: E402
import disc  # noqa: E402
import mldarea  # noqa: E402
import paths  # noqa: E402
import sctdis  # noqa: E402

ROOT = disc.ROOT
GUIDE_TSV = os.path.join(ROOT, "names", "guide.tsv")

OP_ADDITEM, OP_DELITEM, OP_TREASURE, OP_TREASUREFLAG, OP_CHAM, OP_HAKKEN = 20, 21, 154, 244, 233, 177
OP_JOIN, OP_LEAVE_NR, OP_LEAVE, OP_CREW, OP_SHIP, OP_ENCOUNT = 157, 158, 227, 218, 222, 112
REWARD_OPS = {OP_ADDITEM, OP_DELITEM, OP_TREASURE, OP_TREASUREFLAG, OP_CHAM, OP_HAKKEN, OP_JOIN, OP_LEAVE_NR, OP_LEAVE,
              OP_CREW, OP_SHIP}
CHAM_ITEMS = {0: 0x121, 1: 0x103, 2: 0x122}             # collectibles.py (scptChamGet)
CHAM_FLAG = 0xA00
CHEST_FLAG = 0x800
HAKKEN_DIRECT = 0x1194
EVP = os.path.join(disc.DECOMP, "battle", "epevent.evp")
EVP_PAIRS, EVP_FORM_AT, EVP_FORM_LEN = 0xC8, 0x640, 0x25
ENP_PAIRS, ENP_ROWS_AT, ENP_ROW_LEN = 0x54, 0x2A0, 10
ENTRY_LABELS = ("init", "loop", "Fship", "Item1", "Item2", "Hazure", "Effect", "Crane")
SKIP_TRIGGERS = ("unreferenced", "message block", "marker", "none:")


# --------------------------------------------------------------------------- #
# small tables

def _tsv(name):
    path = paths.table(name + ".tsv")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    head = lines[0].split("\t")
    return [dict(zip(head, (ln.split("\t") + [""] * len(head)))) for ln in lines[1:] if ln.strip()]


_cache = {}


def _once(key, fn):
    if key not in _cache:
        _cache[key] = fn()
    return _cache[key]


def item_names():
    import saveedit
    return _once("items", saveedit.item_names)


def party_names():
    import saveedit
    return _once("party", saveedit.party_names)


def chest_rows():
    return _once("chests", lambda: {int(r["chest"]): r for r in _tsv("chests")})


def discovery_rows():
    return _once("disc", lambda: {int(r["index"]): r for r in _tsv("discoveries")})


def crew_rows():
    return _once("crew", lambda: {int(r["number"]): r for r in _tsv("crew")})


def item_name(i):
    return item_names().get(i) or "item %d" % i


# --------------------------------------------------------------------------- #
# groups (names/guide.tsv)

def groups():
    """{group: [area, ...]} in the order the guide first names them: its `maps` column, and the `meNNNx:` of a ref."""
    def build():
        out = {}
        with open(GUIDE_TSV, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        head = lines[0].split("\t")
        for ln in lines[1:]:
            if not ln.strip() or ln.startswith("#"):
                continue
            c = dict(zip(head, ln.split("\t") + [""] * len(head)))
            g = c.get("group", "")
            if not g:
                continue
            lst = out.setdefault(g, [])
            names = c.get("maps", "").split() + ["a" + r[2:r.index(":")] for r in c.get("refs", "").split()
                                                  if re.match(r"^me\d{3}[a-z]:", r)]
            for a in names:
                if re.match(r"^a\d{3}[a-z]$", a) and a not in lst:
                    lst.append(a)
        return out
    return _once("groups", build)


# --------------------------------------------------------------------------- #
# enemies

def _enemy_dict(rec, eid, source, glob_names, en):
    p = disc.parse_record(rec)
    nm = p["name"]
    items = item_names()
    alt = glob_names.get(eid, "")
    return {"id": eid, "name": nm, "en": en.get(nm, ""), "alt": alt if alt and alt != nm else "",
            "altEn": en.get(alt, "") if alt and alt != nm else "", "source": source,
            "level": p["level"], "hp": p["hp"], "exp": p["exp"], "gold": p["gold"], "element": disc.ELEMENTS.get(p["element"], ""),
            "drops": [{"pct": pc, "count": cn, "item": it, "name": items.get(it) or "item %d" % it}
                      for pc, cn, it in disc.parse_drops(rec)]}


def _pairs(buf, n):
    out = {}
    for i in range(n):
        if (i + 1) * 8 > len(buf):
            break
        eid, off = struct.unpack_from(">II", buf, i * 8)
        if eid == 0xFFFFFFFF or off == 0xFFFFFFFF or not 0 < off < len(buf):
            break
        out.setdefault(eid, off)
    return out


def _evp():
    def load():
        if not os.path.exists(EVP):
            return None
        buf = aklz.load(EVP)
        return buf, _pairs(buf, EVP_PAIRS)
    return _once("evp", load)


def _enp(area):
    def load():
        p = os.path.join(disc.DECOMP, "field", area + "_ep.enp")
        if not os.path.exists(p):
            return None
        buf = aklz.load(p)
        return buf, _pairs(buf, ENP_PAIRS)
    return _once("enp:" + area, load)


def _ect(area):
    p = os.path.join(disc.DECOMP, "field", area + ".ect")
    if not os.path.exists(p):
        return None, "no encounter table"
    blocks = disc.parse_ect(aklz.load(p))
    if blocks is None:
        return None, "not the 1056-byte table format"
    return blocks, ""


def _enemies_of(buf, pairs, ids, source, glob_names, en):
    out = {}
    for eid in sorted(set(ids)):
        off = pairs.get(eid)
        if off is None:
            out[eid] = {"id": eid, "name": "", "en": "", "alt": "", "altEn": "", "source": source, "unresolved": True,
                        "level": None, "hp": None, "exp": None, "gold": None, "element": "", "drops": []}
            continue
        out[eid] = _enemy_dict(buf[off:off + disc.REC_LEN], eid, source, glob_names, en)
    return out


def _count(ids):
    out, seen = [], {}
    for i in ids:
        if i not in seen:
            seen[i] = {"id": i, "count": 0}
            out.append(seen[i])
        seen[i]["count"] += 1
    return out


# --------------------------------------------------------------------------- #
# script side

class ScriptView:
    """sctdis.get_script (operands) joined with sctdis.load (trigger, cond, callers) by instruction offset."""

    def __init__(self, name):
        self.name = name
        self.dec = sctdis.get_script(name)
        self.d = sctdis.load(name)
        self.lab = {l["name"]: l for l in self.d["labels"]}
        self.row_at = {}
        for l in self.d["labels"]:
            for r in l["insns"]:
                self.row_at[r["off"]] = (l["name"], r)

    def entry(self, name):
        return name in ENTRY_LABELS or bool(re.match(r"^M\d{5}$", name))

    def reachable(self, name):
        t = self.lab[name]["trigger"] if name in self.lab else ""
        return not t.startswith(SKIP_TRIGGERS)

    def chains(self, name, seen=(), depth=0):
        """[[ (label, gate-at-its-call-site-or-''), ... ]] from an entry label down to `name` (the last element is `name`
        itself with gate '')."""
        lab = self.lab.get(name)
        if lab is None:
            return [[(name, "")]]
        if self.entry(name) or depth > 6:
            return [[(name, "")]]
        out = []
        seen_sites = set()
        for c in lab["callers"]:
            if c["from"] in seen or (c["from"], c["off"]) in seen_sites:
                continue
            seen_sites.add((c["from"], c["off"]))
            site = self.row_at.get(c["off"])
            gate = site[1]["cond"] if site else ""
            for ch in self.chains(c["from"], seen + (name,), depth + 1):
                ch = list(ch)
                ch[-1] = (ch[-1][0], gate)
                out.append(ch + [(name, "")])
        return out or [[(name, "")]]

    def via(self, name, limit=3):
        """the call chains as dicts: {entry, trigger, path:[{label, gate}]}, shortest first, at most `limit`."""
        res = []
        for ch in sorted(self.chains(name), key=len)[:limit]:
            e = ch[0][0]
            res.append({"entry": e, "trigger": (self.lab.get(e) or {}).get("trigger", ""),
                        "path": [{"label": lb, "gate": g} for lb, g in ch[:-1]]})
        return res


def _const(ex):
    return ex.const() if ex is not None else None


def _walk_insns(dec):
    for i in sorted(dec.insns):
        ins = dec.insns[i]
        yield ins, ins
        if ins.sub is not None:
            yield ins.sub, ins


def reward_what(op, ex):
    """-> {kind, text, ...} for one reward instruction; `ex` = its E operands."""
    c = [_const(e) for e in ex]
    t = [e.text() for e in ex]
    if op == OP_ADDITEM:
        if c and c[0] is not None:
            return {"kind": "item", "item": c[0], "name": item_name(c[0]), "count": 1}
        return {"kind": "item", "text": "item %s" % (t[0] if t else "?"), "unresolved": True}
    if op == OP_DELITEM:
        if c and c[0] is not None:
            return {"kind": "taken", "item": c[0], "name": item_name(c[0]), "count": 1}
        return {"kind": "taken", "text": "item %s" % (t[0] if t else "?"), "unresolved": True}
    if op == OP_TREASURE:
        return {"kind": "chest", "obj": c[0] if c else None, "text": "chest (object %s)" % (t[0] if t else "?")}
    if op == OP_TREASUREFLAG:
        if len(c) >= 2 and c[0] is not None and c[1] is not None:
            if c[0] < 0x200:
                return {"kind": "item", "item": c[0], "name": item_name(c[0]), "count": 1, "flag": c[1]}
            return {"kind": "gold", "count": 1, "flag": c[1], "text": "gold"}
        return {"kind": "item", "text": "TreasureFlag %s" % ", ".join(t), "unresolved": True}
    if op == OP_CHAM:
        if len(c) >= 2 and c[0] in CHAM_ITEMS and c[1] is not None:
            it = CHAM_ITEMS[c[0]]
            return {"kind": "cham", "item": it, "name": item_name(it), "count": 1, "flag": CHAM_FLAG + c[1], "number": c[1]}
        return {"kind": "cham", "text": "ChamGet %s" % ", ".join(t), "unresolved": True}
    if op == OP_HAKKEN:
        i = c[0] if c else None
        if i is not None and 0 <= i < HAKKEN_DIRECT:
            r = discovery_rows().get(i, {})
            return {"kind": "discovery", "index": i, "name": r.get("name", "discovery %d" % i), "flag": 0xB54 + i,
                    "subtitle": r.get("subtitle", "")}
        return {"kind": "discovery", "text": "discovery chosen from object %s's list (not decoded)" % (t[0] if t else "?"),
                "unresolved": True}
    if op in (OP_JOIN, OP_LEAVE_NR, OP_LEAVE):
        who = c[0] if c else None
        nm = party_names()[who] if who is not None and 0 <= who < len(party_names()) else "slot %s" % (t[0] if t else "?")
        return {"kind": "party", "who": who, "name": nm, "action": "joins" if op == OP_JOIN else "leaves"}
    if op == OP_CREW:
        who = c[0] if c else None
        r = crew_rows().get(who)
        return {"kind": "crew", "who": who, "name": r["name"] if r else "crew %s" % (t[0] if t else "?"),
                "post": r["post"] if r else ""}
    if op == OP_SHIP:
        n = c[0] if c else None
        return {"kind": "ship", "id": n, "text": "ship install %s%s" % (n, " (reset the ship record)" if n is not None and n < 0 else "")}
    return {"kind": "other", "text": ", ".join(t)}


def script_rewards(sv, area):
    """every reward instruction of the reachable labels -> [{op, opname, label, trigger, cond, via, what, off}], deduped
    on (label, op, operands): the same call in the two arms of an If is listed once with `conds`."""
    out = {}
    order = []
    for ins, outer in _walk_insns(sv.dec):
        if ins.op not in REWARD_OPS:
            continue
        row = sv.row_at.get(outer.off)
        if row is None:
            continue
        lname, r = row
        if not sv.reachable(lname):
            continue
        ex = [a[1] for a in ins.args if a[0] == "E"]
        key = (lname, ins.op, tuple(e.text() for e in ex))
        if key in out:
            if r["cond"] not in out[key]["conds"]:
                out[key]["conds"].append(r["cond"])
            continue
        w = {"op": ins.op, "opname": sctdis.op_name(ins.op), "label": lname, "off": outer.off,
             "trigger": sv.lab[lname]["trigger"], "cond": r["cond"], "conds": [r["cond"]],
             "what": reward_what(ins.op, ex), "via": sv.via(lname)}
        w["record"] = _record_of(area, w["via"], lname)
        out[key] = w
        order.append(key)
    return [out[k] for k in order]


def script_bits(sv, area, bitinfo, chest_flags):
    """{(kind, id): {kind, id, name, cat, noise, sets:[labels], clears:[labels], values:[...]}} from the decoded writes
    (`values`: event bytes only -- the value or expression each write assigns)."""
    acc = {}
    skipped = 0
    for l in sv.d["labels"]:
        if not l["insns"]:
            continue
        if not sv.reachable(l["name"]):
            skipped += sum(1 for r in l["insns"] if r["writes"])
            continue
        for r in l["insns"]:
            for k, v, act, det in r["writes"]:
                if v is None or r["op"] == OP_TREASURE:       # chest bits: only this area's chests (chest_flags below);
                    continue                                   # the script's sctdis writes cover every variant's chests
                kind = "event" if k == "event" else "flag"
                e = acc.setdefault((kind, v), {"kind": kind, "id": v, "sets": [], "clears": []})
                side = "clears" if act in ("clear", "toggle") else "sets"
                if l["name"] not in e[side]:
                    e[side].append(l["name"])
                if kind == "event" and side == "sets" and det != "":
                    vals = e.setdefault("values", [])          # an event byte is a value, not a bit: what the labels write
                    if str(det) not in vals:
                        vals.append(str(det))
    for fl, lab in chest_flags:
        e = acc.setdefault(("flag", fl), {"kind": "flag", "id": fl, "sets": [], "clears": []})
        if lab not in e["sets"]:
            e["sets"].append(lab)
    out = []
    mp = area
    for (kind, v), e in sorted(acc.items()):
        info = bitinfo(kind, v, mp) if bitinfo else _plain_bit(kind, v, mp)
        out.append(dict(e, **info))
    return out, skipped


def _plain_bit(kind, i, map_id):
    import saveedit_map as M
    loc = M.local_name(i, map_id) if kind == "flag" and map_id else None
    name = ("%s [%s]" % (loc["name"], loc["status"])) if loc else (M.flag_label(i) if kind == "flag" else M.event_label(i))
    return {"name": name, "cat": "", "noise": False}


# --------------------------------------------------------------------------- #
# one area

def _doc(area):
    return _once("mld:" + area, lambda: mldarea.load(area))


def _record_of(area, via, label):
    """index of the placed object that starts this label's chain: the first M%05d label among the chain's entry label and
    the label itself that has a record in the area (objId == the label number, proven in mldarea.py)."""
    by = {r["label"]: r["index"] for r in _doc(area)["records"] if r["label"]}
    for lb in [v["entry"] for v in via] + [label]:
        if lb in by:
            return by[lb]
    return None


def _chests(area, sv):
    """the area's chest records -> contents; the TREASURE sites of the script resolve each one's label."""
    rows = chest_rows()
    doc = _doc(area)
    t_sites = {}
    if sv is not None:
        for ins, outer in _walk_insns(sv.dec):
            if ins.op == OP_TREASURE:
                ex = [a[1] for a in ins.args if a[0] == "E"]
                obj = _const(ex[0]) if ex else None
                row = sv.row_at.get(outer.off)
                if row and obj is not None and obj not in t_sites:
                    t_sites[obj] = row
    out, flags, used = [], [], set()
    for r in doc["records"]:
        if r["kind"] != "chest":
            continue
        n = r["params"][8] if len(r["params"]) > 8 else None
        row = rows.get(n) if n is not None else None
        site = t_sites.get(r["objId"])
        used.add(r["objId"])
        d = {"chest": n, "flag": CHEST_FLAG + n if n is not None else None, "obj": r["objId"], "label": r["label"],
             "pos": [round(v) for v in r["pos"]], "index": r["index"]}
        if row:
            d.update({"contents": row["contents"], "item": int(row["item_id"]) if row["item_id"] else None,
                      "count": int(row["count"]), "gold": not row["item_id"]})
            if row["stage"] and row["stage"] != area[1:4]:
                d["note"] = "chests.tsv places chest %s in stage %s (%s)" % (n, row["stage"], row["area"])
        else:
            d.update({"contents": "?", "unresolved": True})
        if site:
            d["trigger"] = sv.lab[site[0]]["trigger"]
            d["cond"] = site[1]["cond"]
            d["scripted"] = True
            flags.append((CHEST_FLAG + n, site[0])) if n is not None else None
        else:
            d["scripted"] = False
        out.append(d)
    unmatched = [o for o in t_sites if o not in used]
    return out, flags, unmatched, t_sites


def _enemy_table(buf_pairs, ids, source, glob, en):
    if not buf_pairs:
        return _enemies_of(b"", {}, ids, source, glob, en)
    return _enemies_of(buf_pairs[0], buf_pairs[1], ids, source, glob, en)


def _forced(area, sv, glob, en):
    if sv is None:
        return []
    out, seen = [], set()
    evp, enp = _evp(), _enp(area)
    for ins, outer in _walk_insns(sv.dec):
        if ins.op != OP_ENCOUNT:
            continue
        row = sv.row_at.get(outer.off)
        if row is None or not sv.reachable(row[0]):
            continue
        ex = [a[1] for a in ins.args if a[0] == "E"]
        c = [_const(e) for e in ex]
        key = (row[0], tuple(e.text() for e in ex))
        if key in seen:
            continue
        seen.add(key)
        d = {"label": row[0], "trigger": sv.lab[row[0]]["trigger"], "cond": row[1]["cond"], "via": sv.via(row[0]),
             "args": [e.text() for e in ex]}
        d["record"] = _record_of(area, d["via"], row[0])
        if len(c) < 4 or any(v is None for v in c):
            d.update({"unresolved": True, "note": "operands are not constants"})
            out.append(d)
            continue
        a, party, stage, kind = c
        d.update({"stage": stage, "kind": kind, "party": party})
        if a != 0:
            d["table"] = "epevent.evp formation %d" % party
            if evp is None:
                d.update({"unresolved": True, "note": "battle/epevent.evp not in the mirror"})
            else:
                buf, pairs = evp
                at = EVP_FORM_AT + party * EVP_FORM_LEN
                rec = buf[at:at + EVP_FORM_LEN]
                if len(rec) < EVP_FORM_LEN:
                    d.update({"unresolved": True, "note": "formation index past the table"})
                else:
                    ids = [rec[13 + 3 * k] for k in range(7) if rec[13 + 3 * k] != 0xFF]
                    d["enemies"] = _count(ids)
                    d["roster"] = list(_enemies_of(buf, pairs, ids, "epevent.evp", glob, en).values())
        else:
            d["table"] = "%s_ep.enp party row %d" % (area, party)
            if enp is None:
                d.update({"unresolved": True, "note": "no %s_ep.enp" % area})
            else:
                buf, pairs = enp
                at = ENP_ROWS_AT + party * ENP_ROW_LEN
                rec = buf[at:at + ENP_ROW_LEN]
                ids = [x for x in rec[2:] if x != 0xFF]
                d["enemies"] = _count(ids)
                d["roster"] = list(_enemies_of(buf, pairs, ids, area + "_ep.enp", glob, en).values())
        out.append(d)
    return out


def _random(area, glob, en):
    blocks, why = _ect(area)
    if blocks is None:
        return {"zones": [], "roster": [], "why": why}
    enp = _enp(area)
    if enp is None:
        return {"zones": [], "roster": [], "why": "no %s_ep.enp" % area}
    buf, pairs = enp
    ids_all = set()
    zones = []
    for b in blocks:
        parties = []
        for slot, w in b["slots"]:
            at = ENP_ROWS_AT + slot * ENP_ROW_LEN
            rec = buf[at:at + ENP_ROW_LEN]
            ids = [x for x in rec[2:] if x != 0xFF]
            ids_all.update(ids)
            parties.append({"party": slot, "weight": w, "formation": rec[0] if rec else None, "enemies": _count(ids)})
        zones.append({"zone": b["block"] + 1, "rate_pct": b["rate_pct"], "stage": b["set"], "parties": parties})
    return {"zones": zones, "why": "",
            "roster": list(_enemies_of(buf, pairs, ids_all, area + "_ep.enp", glob, en).values())}


def area_yield(area, bitinfo=None):
    if not re.match(r"^a\d{3}[a-z]\w*$", area) or not os.path.exists(mldarea.path_of(area)):
        raise KeyError("no area %r" % area)
    sname = mldarea.script_of(area)
    sv = ScriptView(sname) if sname else None
    glob = _once("glob", disc.global_index)
    en = _once("en", disc.english_names)
    notes = []
    chests, chest_flags, unmatched, t_sites = _chests(area, sv)
    rewards = []
    if sv:
        for w in script_rewards(sv, area):
            if w["op"] == OP_TREASURE and w["what"].get("obj") in {c["obj"] for c in chests}:
                continue                      # a chest: listed under `chests`
            rewards.append(w)
        if unmatched:
            notes.append("TREASURE sites with no chest record in this area: %s" % ", ".join(
                "M%05d" % o for o in sorted(unmatched)))
    bits, skipped = script_bits(sv, area, bitinfo, chest_flags) if sv else ([], 0)
    if skipped:
        notes.append("%d flag writes in unreachable labels (dead library code) left out" % skipped)
    forced = _forced(area, sv, glob, en)
    rnd = _random(area, glob, en)
    return {"area": area, "script": sname, "name": sv.d["area"] if sv else "", "chests": chests, "rewards": rewards,
            "bits": bits, "forced": forced, "random": rnd, "notes": notes}


# --------------------------------------------------------------------------- #
# groups

def group_yield(group, bitinfo=None, areas=None):
    """a names/guide.tsv group, or (areas= given) any named list of areas -- the viewer passes a zone's areas."""
    g = {group: list(areas)} if areas is not None else groups()
    if group not in g:
        raise KeyError("no group %r (have: %s)" % (group, ", ".join(sorted(g))))
    parts = [area_yield(a, bitinfo) for a in g[group]]
    out = {"group": group, "areas": g[group], "chests": [], "rewards": [], "bits": [], "forced": [],
           "random": {"areas": []}, "notes": []}
    bymerge = {}
    for p in parts:
        a = p["area"]
        for k in ("chests", "rewards", "forced"):
            out[k] += [dict(x, area=a) for x in p[k]]
        for b in p["bits"]:
            e = bymerge.setdefault((b["kind"], b["id"]), dict(b, sets=[], clears=[], areas=[]))
            e["values"] = sorted(set(e.get("values", [])) | set(b.get("values", [])))
            e["sets"] += ["%s:%s" % (a, l) for l in b["sets"]]
            e["clears"] += ["%s:%s" % (a, l) for l in b["clears"]]
            if a not in e["areas"]:
                e["areas"].append(a)
        if p["random"]["zones"]:
            out["random"]["areas"].append(dict(p["random"], area=a))
        out["notes"] += ["%s: %s" % (a, n) for n in p["notes"]]
    out["bits"] = [bymerge[k] for k in sorted(bymerge)]
    return out


# --------------------------------------------------------------------------- #
# CLI

def _en(e):
    nm = e.get("en") or e.get("name") or "id %d" % e["id"]
    if e.get("alt"):
        nm += " (global: %s)" % (e.get("altEn") or e["alt"])
    return nm


def _drops(e):
    return "; ".join("%d%% %dx %s" % (d["pct"], d["count"], d["name"]) for d in e["drops"]) or "no drops"


def _via(w):
    v = w["via"][0] if w.get("via") else None
    if not v or not v["path"]:
        return ""
    return "  via " + " > ".join(p["label"] + (" [%s]" % p["gate"] if p["gate"] else "") for p in v["path"]) + " > " + w["label"]


def render(y):
    L = []
    if "group" in y:
        L.append("== %s: %s" % (y["group"], " ".join(y["areas"])))
    else:
        L.append("== %s (%s)  %s" % (y["area"], y["script"] or "no script", y["name"]))
    pre = lambda x: ("[%s] " % x["area"]) if "area" in x else ""
    L.append("-- chests (%d)" % len(y["chests"]))
    for c in y["chests"]:
        L.append("  %s%s  chest %s (flag %s)  %s  obj %s %s%s" % (pre(c), c["contents"], c["chest"], c["flag"], c.get("label") or "-",
                                                                   c["obj"], c["pos"], "" if c["scripted"] else "  [no TREASURE site]"))
    L.append("-- script rewards (%d)" % len(y["rewards"]))
    for w in y["rewards"]:
        wt = w["what"]
        what = wt.get("name") or wt.get("text") or wt["kind"]
        if wt["kind"] in ("item", "taken", "cham") and wt.get("name"):
            what = "%s x%d" % (wt["name"], wt.get("count", 1))
        L.append("  %s%-9s %s  [%s] %s%s%s" % (pre(w), wt["kind"], what, w["label"], w["trigger"][:48],
                                                (" when " + w["cond"]) if w["cond"] else "", _via(w)))
    nb = y["bits"]
    L.append("-- bits set / cleared (%d)" % len(nb))
    L.append("  " + " ".join(("ev 0x%02X" % b["id"] + (" = " + "/".join(b["values"]) if b.get("values") else "")
                              if b["kind"] == "event" else "%d" % b["id"]) + ("-" if b["clears"] and not b["sets"] else "")
                             for b in nb))
    L.append("-- forced battles")
    for f in y["forced"]:
        L.append("  %s%s [%s] %s%s  -> stage %s, %s" % (pre(f), f["label"], "/".join(f["args"]), f["trigger"][:40],
                                                         (" when " + f["cond"]) if f["cond"] else "", f.get("stage"), f.get("table", "?")))
        for e in f.get("roster", []):
            n = next((x["count"] for x in f["enemies"] if x["id"] == e["id"]), 0)
            L.append("      %dx %s  lv%s exp %s gold %s  drops: %s" % (n, _en(e), e["level"], e["exp"], e["gold"], _drops(e)))
    L.append("-- random encounters")
    rs = y["random"]["areas"] if "areas" in y["random"] else [dict(y["random"], area=y.get("area"))]
    for r in rs:
        if not r["zones"]:
            L.append("  %s%s" % (("[%s] " % r["area"]) if "area" in r else "", r["why"]))
            continue
        empty = [z["zone"] for z in r["zones"] if not z["parties"]]
        if empty:
            L.append("  %szones %s: no parties (no encounters)" % (("[%s] " % r["area"]) if r.get("area") else "", " ".join(map(str, empty))))
        for z in (z for z in r["zones"] if z["parties"]):
            L.append("  %szone %d: %d%% rate, stage %s" % (("[%s] " % r["area"]) if r.get("area") else "", z["zone"], z["rate_pct"], z["stage"]))
            for p in z["parties"]:
                L.append("      party %2d  %3d%%  %s" % (p["party"], p["weight"], " + ".join(
                    "%dx %s" % (e["count"], next((_en(x) for x in r["roster"] if x["id"] == e["id"]), e["id"])) for e in p["enemies"])))
        for e in r["roster"]:
            L.append("    enemy %s  lv%s exp %s gold %s  drops: %s" % (_en(e), e["level"], e["exp"], e["gold"], _drops(e)))
    for n in y["notes"]:
        L.append("note: " + n)
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("area", nargs="?")
    ap.add_argument("--group")
    ap.add_argument("--groups", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.groups:
        for g, ar in groups().items():
            print("%-28s %s" % (g, " ".join(ar)))
        return 0
    if a.group:
        y = group_yield(a.group)
    elif a.area:
        y = area_yield(a.area)
    else:
        ap.error("an area, --group NAME or --groups")
    print(json.dumps(y, indent=1) if a.json else render(y))
    return 0


if __name__ == "__main__":
    sys.exit(main())
