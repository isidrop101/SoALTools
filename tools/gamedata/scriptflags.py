#!/usr/bin/env python3
"""Every gGameFlags bit and event byte the field scripts set, clear or test -- with where and the dialogue around it.

    tools/gamedata/scriptflags.py                   # -> tables/script_flags.tsv (one row per flag / event byte)
    tools/gamedata/scriptflags.py --check           # regenerate in memory, diff against the file
    tools/gamedata/scriptflags.py flag 22           # every site of flag 22: label, trigger, condition, dialogue
    tools/gamedata/scriptflags.py event 0x0C9       # the same for an event byte
    tools/gamedata/scriptflags.py file me002a       # every flag site in one script, in decode order
    tools/gamedata/scriptflags.py stats             # coverage counters (what was found, what was not)

Every site is a decoded instruction: the rows come from tools/gamedata/sctdis.py (`sctdis.load`), the field-script
disassembler that walks every label of all 258 `field/me*.sct` with the VM's own operand layouts (0 desyncs, every
branch target on an instruction start).  Per instruction it gives:

  - **writes** (`insn.writes`): 17 FlagSet / 18 FlagClr / 19 FlagRev + the flag-number expression, 5 SetBVar
    (`ev[n] <value> =`), and the writes a handler does itself (sctdis.HANDLER_WRITES: ChamGet 0xA00+n, GetHakken
    discovery flags, TREASURE's chest bit 0x800 + the placed chest's params[8] (resolved through the area's .mld,
    mldarea.chest_flags), PartyJoin / PartyLeave, CrewJoin, CamEntity / CamRelease's camera-busy bit 1089, SkillToFlag
    -- a set/clear site is listed once as each), including a write inside a WWW (129) delayed record;
  - **tests** (`insn.reads`): every flag / event fetch in the instruction's expressions (one site per instruction
    and bit; SetBVar's assigned byte is not a read).  For an If, `gated` is the dialogue its then-block prints;
  - `cond`: the If / else / Switch-case path condition inside the site's own label; `trigger`: what starts the
    label (map load, the main loop, an A-button / walk-into event number, a caller label) -- both from sctdis.

Do not search the file for opcode words instead: data inside other instructions' operand lists looks like
FlagSet / FlagRev (me131i l15cut5 0x2E98 "toggle flag 0" inside a scptVibPattern list; me126f _k06cut2Vmw 0x17CC
"set flag 1" inside a scptMVCA list).

What it does not prove:
  - a flag number that is computed (from VM variables, or from placement data: GetHakken ids >= 0x1194; a TREASURE
    whose objId has no placement record would be too, none on the disc) is counted (`stats` write_computed*), never guessed and never a row;
  - flags written by game code rather than scripts (minimap cells, world-map/discovery bits from the field code,
    chests opened via `fldAct_treasure`) are not here; handler callees beyond
    sctdis.HANDLER_WRITES (ShipInstall, KmapChange, BountyShop ...) are not traced;
  - `cond` is the gate inside the site's own label only: a label reached by GOSUB / Goto from a gated site
    inherits that gate at run time (`trigger` names the callers, `cond` does not include their gates);
  - `event` / `scene` are a file-order attribution (the nearest preceding code label -- an `M%05d` event
    entry point counts as code -- and the event id in its name); `trigger` is the execution-side answer;
  - `before` / `after` are the dialogue the site's own label prints (PRINTMES / SELECTCHOSE at their call
    position, inline message blocks) just before / after the site, in decode order -- a label that prints
    nothing has none, even when the label it GOSUBs does;
  - which placed object / NPC carries an `M%05d` event number is placement data (the range gives the kind of
    contact only);
  - upper-case `ME*.sct` are developer debug scripts (ME355A = the "jump to each part" menu): their writes go to
    `debug_set`, not to the game's counts.
Outputs: tables/script_flags.tsv (one row per flag / event byte, no dialogue: game text stays out of the repo)
and tables/flag_zones.tsv (runs of flags by area); both generated, never hand-edited.
Area names come from the debug stage-select table (`chests.stage_names`) and chests.STAGE_EN.
"""
import argparse
import bisect
import collections
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz  # noqa: E402
import chests  # noqa: E402
import disc  # noqa: E402
import paths  # noqa: E402
import sctdis  # noqa: E402

ROOT = os.path.abspath(__file__)
while not os.path.exists(os.path.join(ROOT, "viewer", "serve.py")):
    ROOT = os.path.dirname(ROOT)
FIELD = os.path.join(aklz.DEFAULT_ROOT, "decomp", "field")
OUT = paths.made("script_flags.tsv")
ZONES_OUT = paths.made("flag_zones.tsv")

CONTEXT_CHARS = 140
FILE_RE = re.compile(r"me(\d{3})([a-z])\.sct$", re.I)
MSG_LABEL = re.compile(r"^M(s\d{3}[a-z])?[A-Za-z]{0,2}\d{3,}[a-z]?$")      # M04000, MA0250002, Ms002a000, Mp1234567
EVENT_ID = re.compile(r"^(?:eve_|me\d{3}[a-z])?([a-zA-Z])(\d{2})(?:_?cut|main|end|meschk|mes|$)", re.I)
LIB_PREFIX = ("LIG_", "VIB_")
INT_RE = re.compile(r"^-?\d+$")


def is_message_label(nm):
    """a message-list label (MA0250002, Ms002a000 ...), not an `M%05d` event entry point (M04101: code the
    engine starts by event number, sctdis.EVENT_LABEL)."""
    return bool(MSG_LABEL.match(nm)) and not sctdis.EVENT_LABEL.match(nm)


_STAGES = None


def load_stages():
    global _STAGES
    if _STAGES is None:
        _STAGES = chests.stage_names(chests.Dol(chests.DOL))
    return _STAGES


def op_names():
    return sctdis.op_names()


def _event_pat(event):
    """the message labels of event `a25`: `eve_a25` and `MA025nnnn` / `MA25nnnn`."""
    return re.compile(r"^(eve_%s|M%s0?%s\d{4})$" % (event, event[0], event[1:]), re.I)


class Script:
    """One field script as sctdis decodes it, plus its dialogue in decode order (read from the disc mirror, never
    stored).  `d` is the sctdis.load() dict; `spans` its labels without the same-offset aliases."""

    def __init__(self, name):
        self.d = d = sctdis.load(name)
        self.base = d["file"]
        self.name = self.base + ".sct"
        self.path = sctdis.script_path(name)
        self.buf = buf = open(self.path, "rb").read()
        nw = len(buf) // 4
        self.w = struct.unpack(">%dI" % nw, buf[:nw * 4])
        self.debug = d["debug"]
        m = FILE_RE.search(self.name)
        self.stage, self.letter = (int(m.group(1)), m.group(2).lower()) if m else (None, None)
        self.spans = [lab for lab in d["labels"] if not lab["alias_of"]]
        self.span_starts = [lab["offset"] for lab in self.spans]
        self.labels = [(lab["name"], lab["offset"]) for lab in d["labels"] if lab["name"] != sctdis.HEAD]
        self._triggers = collections.defaultdict(list)
        self.aliases = collections.defaultdict(list)
        for lab in d["labels"]:
            self._triggers[lab["offset"]].append(lab["trigger"])
            if lab["alias_of"]:
                self.aliases[lab["offset"]].append(lab["name"])
        self._event_lines = {}
        # dialogue: [{pos (the printing instruction), offset (the string), label, text, inline}] in decode order
        self.say = []
        for lab in self.spans:
            for r in lab["insns"]:
                if r["name"] == "TEXT":
                    for p in r["prints"]:
                        self.say.append(self._line(r["off"], p["off"], lab["name"], True))
                else:
                    for p in r["prints"]:
                        for o, e in self.text_block(p["off"]):
                            self.say.append(self._line(r["off"], o, lab["name"], False, e))
        if paths.VERSION == paths.EUROPE:       # every message is there in four languages
            at = sorted((lab["offset"], lab["name"]) for lab in d["labels"])
            starts = [o for o, _ in at]
            self.say = [t for t in self.say if disc.language_of(at[max(bisect.bisect_right(starts, t["offset"]) - 1, 0)][1]) in ("", paths.LANG)]
        self.say_pos = [t["pos"] for t in self.say]

    def _line(self, pos, off, label, inline, end=None):
        e = end or sctdis.str_end(self.buf, off, len(self.buf)) or len(self.buf)
        raw = self.buf[off:e].split(b"\0")[0]
        return {"pos": pos, "offset": off, "label": label, "inline": inline,
                "text": paths.text(raw)}

    def text_block(self, off):
        """[(offset, end)] strings of the message block a print operand points at (skips the `9 .. 1D` header;
        sctdis.Script.text_block without the full decode)."""
        w, i = self.w, off // 4
        if 0 <= i < len(w) and w[i] == sctdis.OP_SKIP:
            k = i + 1
            while k < len(w) and w[k] != sctdis.END:
                k += 1
            off = (k + 1) * 4
        out = []
        while True:
            e = sctdis.str_end(self.buf, off, len(self.buf))
            if not e:
                break
            out.append((off, e))
            off = e
        return out

    def span_at(self, off):
        k = bisect.bisect_right(self.span_starts, off) - 1
        return self.spans[k] if k >= 0 else None

    def trigger(self, off):
        """what starts the label at `off` (every name at that offset; 'unreferenced' only when nothing else)."""
        ts = list(dict.fromkeys(self._triggers.get(off, [])))
        real = [t for t in ts if not t.startswith("unreferenced")]
        return " | ".join(real or ts)

    def lines(self, lo, hi):
        """dialogue printed by the instructions in [lo, hi), in decode order."""
        return self.say[bisect.bisect_left(self.say_pos, lo):bisect.bisect_left(self.say_pos, hi)]

    def context(self, off, lab):
        """(dialogue before, dialogue after): the lines the site's own label prints just before / after it."""
        pb, pa = self.lines(lab["offset"], off), self.lines(off + 1, lab["end"])
        return (pb[-1]["text"] if pb else ""), (pa[0]["text"] if pa else "")

    def scene_at(self, off):
        """The nearest preceding label (file order) that is code, not a message entry or the LIG_/VIB_ library."""
        lab = ""
        for nm, lo in self.labels:
            if lo > off:
                break
            if not is_message_label(nm) and not nm.startswith(LIB_PREFIX):
                lab = nm
        return lab

    def event_texts(self, event):
        """the physical strings of event `a25`'s message labels, in file order."""
        pat = _event_pat(event)
        return [t for t in self.say if t["inline"] and (pat.match(t["label"]) or (
            EVENT_ID.match(t["label"]) and _ev(EVENT_ID.match(t["label"])) == event))]

    def event_line(self, event):
        """The first dialogue line of event `event` (a25): text under its `eve_a25` label or its MA025nnnn messages."""
        if event not in self._event_lines:
            pat = _event_pat(event)
            hit = next((t["text"] for t in self.say if t["inline"] and pat.match(t["label"])), "")
            self._event_lines[event] = hit
        return self._event_lines[event]


def _ev(m):
    return m.group(1).lower() + m.group(2)


def clean(text):
    t = re.sub(r"\\h\(《([^》]*)》\)", lambda m: m.group(1).strip() + ": ", text)    # \h(《Aika》) -> "Aika: "
    t = t.replace("\\h", "").replace("\\e", "").replace("\\c", " ").replace("\\n", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t[:CONTEXT_CHARS] + ("…" if len(t) > CONTEXT_CHARS else "")


def _test_expr(r):
    """the tested expression: an If's condition, a Switch's selector, else the instruction's operand list."""
    t = r["text"].lstrip("+")
    if r["op"] == sctdis.OP_IF and t.startswith("If "):
        return t[3:].rsplit(" else-> ", 1)[0]
    if t.startswith(r["name"] + " "):
        t = t[len(r["name"]) + 1:]
    if r["op"] == sctdis.OP_SWITCH:
        t = t.split(", #", 1)[0]
    return t


def _value(det):
    return int(det) if INT_RE.match(det) else det


def sites(sc, stats):
    """yield one site dict per (decoded instruction, bit, action) of one script."""
    for lab in sc.spans:
        trig = sc.trigger(lab["offset"])
        insns = lab["insns"]
        for k, r in enumerate(insns):
            if not r["writes"] and not r["reads"]:
                continue
            nxt = insns[k + 1]["off"] if k + 1 < len(insns) else lab["end"]
            for kind, ident, act, det in r["writes"]:
                if ident is None:
                    stats["write_computed"] += 1
                    stats["write_computed: %s" % r["name"]] += 1
                    continue
                if kind == "event":
                    stats["event_write_sites"] += 1
                elif not det:                   # FlagSet / FlagClr / FlagRev, also inside a WWW delayed record
                    stats["write_sites"] += 1
                else:
                    stats["handler_write_sites"] += 1
                for a in (("set", "clear") if act == "set/clear" else (act,)):
                    yield _site(sc, lab, trig, r, kind, ident, a, None,
                                value=_value(det) if kind == "event" else "",
                                detail=det if kind != "event" else "")
            seen = set()
            for kind, ident in r["reads"]:
                if (kind, ident) in seen:
                    continue
                seen.add((kind, ident))
                gated = None
                if r["op"] == sctdis.OP_IF and r.get("targets") and r["targets"][0][1] > r["off"]:
                    gated = (nxt, r["targets"][0][1])
                stats["test_sites"] += 1
                yield _site(sc, lab, trig, r, kind, ident, "test", gated, expr=_test_expr(r))


def _site(sc, lab, trig, r, kind, ident, action, gated, value="", expr="", detail=""):
    off = r["off"]
    before, after = sc.context(off, lab)
    gtxt = ""
    if gated:
        g = sc.lines(*gated)
        gtxt = clean(g[0]["text"]) if g else ""
    scene = sc.scene_at(off)
    m = EVENT_ID.match(scene)
    event = _ev(m) if m else ""
    return {
        "kind": kind, "id": ident, "action": action, "file": sc.base, "debug": sc.debug,
        "area": area_name(sc.stage, sc.letter), "event": event, "scene": scene,
        "label": lab["name"], "offset": off, "opcode": r["op"], "value": value, "expr": expr,
        "before": clean(before), "after": clean(after), "gated": gtxt,
        "event_line": clean(sc.event_line(event)) if event else "",
        "gated_span": gated, "cond": r["cond"], "trigger": trig, "insn": r["text"], "detail": detail,
    }


# --------------------------------------------------------------------------- #
# area names
# --------------------------------------------------------------------------- #

# stages the debug stage-select table does not name in English (chests.STAGE_EN covers the chest stages)
AREA_EXTRA = {
    32: "Albatross", 33: "Little Jack", 99: "world map (sky)", 107: "Valua Upper City / railway", 114: "deserted island",
    125: "Yellow Moon temple?",
}
DEBUG_NOTE = "upper-case ME*.sct: developer debug scripts (ME355A = the 'jump to each part' menu)"


SHIP_BATTLES = {        # the debug table's Japanese names in English
    500: "Baltor", 501: "Valuan fleet 1", 503: "Black Pirates 1", 504: "Valuan fleet 2", 506: "Recumen", 507: "Belleza",
    509: "De Loco A", 510: "Valuan fleet 4", 513: "Roc", 514: "De Loco B", 515: "Grendel", 518: "Valuan fleet 8", 519: "Fortress gate",
    520: "Valuan fleet 9", 521: "Valuan fleet 10", 522: "Gregorio's flagship", 523: "Giant squid", 524: "Giant moray",
    525: "Yafutoman pirates 1", 527: "Giant looper", 530: "Vigoro", 531: "Bluheim", 532: "Horned creature", 535: "Yeligar",
    537: "Deep Sky enemy 1", 538: "Deep Sky enemy 2", 540: "De Loco C", 541: "De Loco D", 542: "Valuan fleet 13",
    543: "Valuan fleet 14", 544: "Valuan fleet 15", 545: "Galcian's flagship", 547: "Zelos"}
ENGLISH = {"\u30c6\u30f3\u30b3\u30a6\u306e\u5cf6": "Tenkou Island", 127: "Deep Sky dungeon", 28: "Great Silver Shrine", 35: "Delphinus",
           112: "Rixis", 125: "Yellow Moon Temple"}


def area_name(stage, letter):
    if stage in SHIP_BATTLES:
        return "Ship battle: " + SHIP_BATTLES[stage]
    if stage in ENGLISH:
        return ENGLISH[stage]
    name = _area_name(stage, letter)
    return ENGLISH.get(name, name)


def _area_name(stage, letter):
    """English area name for a script's stage: the hand map, else the debug table's JP name, else a class."""
    if stage is None:
        return "?"
    if stage in chests.STAGE_EN:
        return chests.STAGE_EN[stage]
    if stage in AREA_EXTRA:
        return AREA_EXTRA[stage]
    exact, first = load_stages()
    jp = exact.get((stage, letter)) or first.get(stage, "")
    if 500 <= stage < 600:
        return "Ship battle %d%s" % (stage, (" " + jp) if jp else "")
    if 200 <= stage < 300:
        return "Cutscene stage %d" % stage
    return jp or "stage %d" % stage


# --------------------------------------------------------------------------- #
# summaries
# --------------------------------------------------------------------------- #

PARTS = "abcdefghijkl"      # story parts: event ids a01.. l99; flags 50*k .. 50*k+49 (see `story`)
PART_SIZE = 50
STORY_END = PART_SIZE * len(PARTS)
LIST_CAP = 8


def part_of(flag):
    return PARTS[flag // PART_SIZE].upper() if flag < STORY_END else ""


def where(r):
    tag = r["event"] or r["scene"] or r["label"]
    return "%s:%s" % (r["file"], tag) if tag else r["file"]


def capped(items, cap=LIST_CAP):
    items = list(dict.fromkeys(items))
    return " ".join(items[:cap]) + (" +%d" % (len(items) - cap) if len(items) > cap else "")


def summarize(rows):
    """one row per (kind, id): who sets / clears / tests it, in which areas.  No dialogue text (game data)."""
    by = collections.defaultdict(list)
    for r in rows:
        by[(r["kind"], r["id"])].append(r)
    out = []
    for (kind, ident), rs in sorted(by.items()):
        game = [r for r in rs if not r["debug"]]
        wr = [r for r in game if r["action"] in ("set", "write", "toggle")]
        cl = [r for r in game if r["action"] == "clear"]
        te = [r for r in game if r["action"] == "test"]
        vals = sorted({str(r["value"]) for r in wr if kind == "event" and r["value"] != ""},
                      key=lambda v: (not v.isdigit(), int(v) if v.isdigit() else 0, v))
        out.append({
            "kind": kind, "id": ident, "part": part_of(ident) if kind == "flag" else "",
            "zone": zone_of(game),
            "set_in": capped(where(r) for r in wr), "cleared_in": capped(where(r) for r in cl),
            "n_set": len(wr), "n_clear": len(cl), "n_test": len(te),
            "tested_in": capped(r["file"] for r in te),
            "areas": capped((r["area"] for r in (wr or cl or te)), 5),
            "values": capped(vals, 12),
            "debug_set": capped(where(r) for r in rs if r["debug"] and r["action"] in ("set", "write")),
        })
    return out


def zone_of(rs):
    """The area a flag belongs to: the one stage that writes it (tests count once, writes three times), else
    'shared' when no stage has the majority."""
    c = collections.Counter()
    for r in rs:
        c[r["file"][2:5]] += 3 if r["action"] != "test" else 1
    if not c:
        return ""
    st, n = c.most_common(1)[0]
    return st if n * 2 > sum(c.values()) or len(c) == 1 else "shared"


SUM_COLS = ["kind", "id", "part", "zone", "areas", "n_set", "n_clear", "n_test", "set_in", "cleared_in", "tested_in",
            "values", "debug_set"]


def render_summary(summ):
    out = ["\t".join(SUM_COLS)]
    for r in summ:
        r = dict(r, id=("0x%03X" % r["id"]) if r["kind"] == "event" else str(r["id"]))
        out.append("\t".join(str(r[c]) for c in SUM_COLS))
    return "\n".join(out) + "\n"


def zones(summ):
    """Runs of consecutive flags that belong together: one zone (same stage), or a per-place array (each flag a
    different single stage), or a story part.  Gaps of up to ZONE_GAP unused flags stay inside a run."""
    flags = [r for r in summ if r["kind"] == "flag" and r["zone"]]
    runs = []
    for r in flags:
        f, z = r["id"], r["zone"]
        kind = "story part %s" % r["part"] if r["part"] else ("shared" if z == "shared" else "zone")
        last = runs[-1] if runs else None
        if last and f - last["hi"] <= ZONE_GAP:
            if last["kind"] == kind and (kind != "zone" or last["zones"][-1] == z):
                last["hi"] = f; last["used"] += 1; last["zones"].append(z)
                continue
            if kind == "zone" and last["kind"] in ("zone", "per-place") and z not in last["zones"] \
                    and (last["kind"] == "per-place" or last["used"] == 1):
                last.update(hi=f, kind="per-place"); last["used"] += 1; last["zones"].append(z)
                continue
        runs.append({"lo": f, "hi": f, "kind": kind, "used": 1, "zones": [z]})
    # second pass: a per-place array broken by one repeated stage (two maps of one place) or a lone flag is one run
    merged = []
    for r in runs:
        last = merged[-1] if merged else None
        small = lambda x: x["kind"] == "per-place" or (x["kind"] == "zone" and x["used"] == 1)
        if last and r["lo"] - last["hi"] <= ZONE_GAP and small(last) and small(r) \
                and "per-place" in (last["kind"], r["kind"]):
            last.update(hi=r["hi"], kind="per-place", used=last["used"] + r["used"])
            last["zones"] += r["zones"]
            continue
        merged.append(r)
    runs = merged
    out = []
    for r in runs:
        zs = list(dict.fromkeys(r["zones"]))
        if r["kind"] == "zone":
            what = area_name(int(zs[0]), "a")
        elif r["kind"] == "per-place":
            what = " ".join(r["zones"])
        else:
            what = capped(zs, 6)
        out.append({"lo": r["lo"], "hi": r["hi"], "used": r["used"], "kind": r["kind"],
                    "stage": zs[0] if r["kind"] == "zone" else "", "what": what})
    return out


ZONE_GAP = 4
ZONE_COLS = ["lo", "hi", "used", "kind", "stage", "what"]


def render_zones(zs):
    return "\n".join(["\t".join(ZONE_COLS)] + ["\t".join(str(z[c]) for c in ZONE_COLS) for z in zs]) + "\n"


def event_openers():
    """{"me002a:a25": first dialogue line of that event} for every event in every script -- for a viewer that
    has the disc mirror (the lines are game data: never written into the repo)."""
    out = {}
    for f in sorted(os.listdir(FIELD), key=str.lower):
        if not f.lower().endswith(".sct"):
            continue
        buf = open(os.path.join(FIELD, f), "rb").read()
        for t in disc.parse_sct_text(buf):
            m = re.match(r"^(?:eve_([a-z])(\d{2})|M([A-L])0?(\d{2})\d{4})$", t["label"], re.I)
            if m:
                ev = ((m.group(1) or m.group(3)).lower() + (m.group(2) or m.group(4)))
                out.setdefault("%s:%s" % (f[:-4], ev), clean(t["text"]))
    return out


# --------------------------------------------------------------------------- #
# driver
# --------------------------------------------------------------------------- #

def scripts():
    for nm in sctdis.all_names():
        yield Script(nm)


def build(keep=None):
    """-> (sites, stats).  `keep`: a dict that receives every Script by file name (for `Index`)."""
    load_stages()
    stats = collections.Counter()
    rows = []
    for sc in scripts():
        stats["files"] += 1
        if keep is not None:
            keep[sc.base] = sc
        rows.extend(sites(sc, stats))
    rows.sort(key=lambda r: (r["kind"], r["id"], r["file"].lower(), r["offset"], r["action"]))
    return rows, stats


# --------------------------------------------------------------------------- #
# full context of one flag, for a viewer (dialogue = game text: served from the disc, never stored)
# --------------------------------------------------------------------------- #

SPEAKER_HEAD = re.compile(r"^\\h\(《([^》]*)》\)")
CTX_LINES = 80          # dialogue lines shown per block
CTX_SITES = 60          # sites listed per action


def dialogue_line(t):
    """{speaker, text, offset, label} from a dialogue string: `\\h(《Aika》)...\\n...\\e` -> Aika / multi-line."""
    raw = t["text"]
    m = SPEAKER_HEAD.match(raw)
    who = m.group(1).strip() if m else ""
    body = raw[m.end():] if m else raw
    body = body.replace("\\e", "").replace("\\h", "").replace("\\n", "\n").replace("\\c", "\n")
    return {"speaker": who, "text": body.strip(), "offset": t["offset"], "label": t["label"]}


class Index:
    """Every site + every decoded script, built once (~3 s from sctdis' disk cache) and queried per flag."""

    def __init__(self):
        self.scripts = {}
        self.rows, self.stats = build(keep=self.scripts)
        self.by = collections.defaultdict(list)
        for r in self.rows:
            self.by[(r["kind"], r["id"])].append(r)

    def block(self, r):
        """(title, [dialogue lines]) around one site: the whole event when the site is in one (the strings of
        every label whose event id matches: eve_a25, MA0250000 ...), else what the site's own label prints in
        decode order, else the lines of its scene (the code labels up to the next one, file order)."""
        sc = self.scripts[r["file"]]
        ev = r["event"]
        pos = r["offset"]
        if ev:
            texts = sc.event_texts(ev)
            title = "event %s" % ev
            pos = None
        else:
            lab = sc.span_at(r["offset"])
            texts = sc.lines(lab["offset"], lab["end"])
            title = "%s (scene %s)" % (r["label"], r["scene"]) if r["label"] != r["scene"] else "scene %s" % r["scene"]
            if not texts:
                lo, hi = self._scene_span(sc, r["offset"])
                texts = sc.lines(lo, hi)
                title = "scene %s (lines around it)" % (r["scene"] or r["label"] or "(top)")
        cap = CTX_LINES if ev else CTX_LINES // 4
        if len(texts) > cap:            # keep the window around the site
            k = bisect.bisect_left([t["offset"] if pos is None else t["pos"] for t in texts],
                                   r["offset"] if pos is None else pos)
            a = max(0, min(k - cap // 2, len(texts) - cap))
            texts = texts[a:a + cap]
        # a printed line is placed at the instruction that prints it, so a write marker (an instruction offset)
        # lands between the lines printed before and after it; an event block keeps its strings' file offsets
        return title, [dialogue_line(t if ev else dict(t, offset=t["pos"])) for t in texts]

    @staticmethod
    def _scene_span(sc, off):
        lo, hi = 0, sc.d["labels"][-1]["end"] if sc.d["labels"] else 0
        for nm, o in sc.labels:
            if is_message_label(nm) or nm.startswith(LIB_PREFIX):
                continue
            if o <= off:
                lo = o
            elif o > off:
                hi = o
                break
        return lo, hi

    def context(self, kind, ident, names=None, prefer=None):
        """`prefer`: script names whose sites are listed first, so the 8-block / 60-read caps never drop them (the
        level viewer passes the open area's / guide group's scripts); without it the order is the index order."""
        names = names or op_names()
        rs = self.by.get((kind, ident), [])
        if prefer:
            rs = sorted(rs, key=lambda r: r["file"] not in prefer)
        out = {"kind": kind, "id": ident, "counts": collections.Counter(r["action"] for r in rs if not r["debug"]),
               "blocks": [], "tests": [], "debug": sorted({where(r) for r in rs if r["debug"]})}
        seen = set()
        for r in rs:
            if r["debug"] or r["action"] == "test":
                continue
            key = (r["file"], r["event"] or (r["scene"], self._scene_span(self.scripts[r["file"]], r["offset"])))
            if key in seen or len(out["blocks"]) >= 8:
                continue
            seen.add(key)
            title, lines = self.block(r)
            same = [x for x in rs if x["file"] == r["file"] and not x["debug"] and x["action"] != "test"
                    and (x["event"] == r["event"] if r["event"] else x["scene"] == r["scene"])]
            out["blocks"].append({
                "file": r["file"], "area": r["area"], "event": r["event"], "scene": r["scene"], "title": title,
                "opens": r["event_line"], "trigger": r["trigger"],
                "writes": [{"action": x["action"], "offset": x["offset"], "label": x["label"], "value": x["value"],
                            "cond": x["cond"], "trigger": x["trigger"]} for x in same],
                "lines": lines})
        for r in rs:
            if r["action"] == "test" and not r["debug"] and len(out["tests"]) < CTX_SITES:
                out["tests"].append({"file": r["file"], "area": r["area"], "event": r["event"], "scene": r["scene"],
                                     "label": r["label"], "offset": r["offset"], "expr": r["expr"],
                                     "op": names.get(r["opcode"], str(r["opcode"])), "gated": r["gated"],
                                     "gated_lines": [dialogue_line(t) for t in
                                                     self.scripts[r["file"]].lines(*r["gated_span"])[:12]]
                                     if r["gated_span"] else [],
                                     "before": r["before"], "after": r["after"],
                                     "cond": r["cond"], "trigger": r["trigger"]})
        out["counts"] = dict(out["counts"])
        return out


def show(rows, pred, names):
    for r in rows:
        if not pred(r):
            continue
        ident = ("ev 0x%03X" % r["id"]) if r["kind"] == "event" else ("flag %d" % r["id"])
        extra = ""
        if r["action"] == "test":
            extra = "  in %s: %s" % (names.get(r["opcode"], r["opcode"]), r["expr"])
        elif r["value"] != "":
            extra = "  = %s" % r["value"]
        elif r["detail"]:
            extra = "  by %s" % names.get(r["opcode"], r["opcode"])
        print("%-9s %-6s %s %-4s %-12s %-12s 0x%-6X %s%s%s" % (ident, r["action"], r["file"], r["event"], r["scene"],
                                                           r["label"], r["offset"], r["area"],
                                                           "  [debug]" if r["debug"] else "", extra))
        if r["cond"]:
            print("      %-10s %s" % ("when", r["cond"]))
        print("      %-10s %s" % ("trigger", r["trigger"][:200]))
        for k in ("event_line", "before", "after", "gated"):
            if r[k] and (k != "event_line" or r["action"] != "test"):
                print("      %-10s %s" % (k.replace("_line", ""), r[k]))


def story(rows, part):
    """Every story flag of one part, in flag order: the event that sets it, its opening line and the line before."""
    k = PARTS.index(part.lower())
    lo, hi = k * PART_SIZE, (k + 1) * PART_SIZE
    sets = collections.defaultdict(list)
    for r in rows:
        if r["kind"] == "flag" and lo <= r["id"] < hi and r["action"] == "set" and not r["debug"]:
            sets[r["id"]].append(r)
    for f in range(lo, hi):
        rs = sets.get(f)
        if not rs:
            print("%4d  (no script sets it)" % f)
            continue
        r = rs[0]
        more = " +%d more" % (len(rs) - 1) if len(rs) > 1 else ""
        print("%4d  %-4s %s %-14s %s%s" % (f, r["event"], r["file"], r["scene"], r["area"], more))
        if r["event_line"]:
            print("        opens:  %s" % r["event_line"])
        if r["before"]:
            print("        before: %s" % r["before"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", nargs="?", default="write", choices=["write", "flag", "event", "file", "story", "zones", "stats"])
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    rows, stats = build()
    names = op_names()
    if a.cmd == "write":
        summ = summarize(rows)
        outs = {OUT: render_summary(summ), ZONES_OUT: render_zones(zones(summ))}
        stale = []
        for path, text in outs.items():
            old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
            if a.check:
                if old != text:
                    stale.append(path)
                continue
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            print("%s: %d rows" % (os.path.relpath(path, ROOT), text.count("\n") - 1))
        if a.check:
            print("STALE: " + " ".join(os.path.relpath(p, ROOT) for p in stale) if stale else "up to date")
            return 1 if stale else 0
    elif a.cmd == "flag":
        show(rows, lambda r: r["kind"] == "flag" and r["id"] == int(a.arg, 0), names)
    elif a.cmd == "event":
        show(rows, lambda r: r["kind"] == "event" and r["id"] == int(a.arg, 0), names)
    elif a.cmd == "file":
        sel = sorted((r for r in rows if r["file"].lower() == a.arg.lower()), key=lambda r: r["offset"])
        show(sel, lambda r: True, names)
    elif a.cmd == "story":
        story(rows, a.arg or "a")
    elif a.cmd == "zones":
        for z in zones(summarize(rows)):
            print("%5d-%-5d %3d  %-13s %s" % (z["lo"], z["hi"], z["used"], z["kind"], z["what"]))
    if a.cmd in ("stats", "write") and not a.check:
        for k in sorted(stats):
            print("  %-34s %d" % (k, stats[k]))
        by = collections.Counter((r["kind"], r["action"]) for r in rows)
        for k in sorted(by):
            print("  %-34s %d sites, %d distinct" % ("/".join(k), by[k],
                                                     len({r["id"] for r in rows if (r["kind"], r["action"]) == k})))
    return 0


if __name__ == "__main__":
    sys.exit(main())
