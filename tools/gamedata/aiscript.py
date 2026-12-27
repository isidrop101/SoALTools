#!/usr/bin/env python3
"""Enemy AI script -> a simplified, human-readable decision tree.

    tools/gamedata/aiscript.py ID          # one enemy (global record), as text
    tools/gamedata/aiscript.py --all       # translate every distinct script, report coverage

The script format is the one the interpreter in the game reads (btlAiDecide),
decoded by disc.py (`parse_actions`, AI_CONDITIONS, AI_TARGETS).  This module
only re-presents that decode:

* the flow is walked from entry 1: `if COND -> N` jumps to N when COND holds and
  falls through otherwise; the first action entry reached is the round's action;
* the dice conditions (21-29) are folded into probabilities, so `if 20% -> A;
  if 10% -> A; B` becomes A 28% / B 72%;
* state conditions (HP, round, Spirit gauge, head counts, AI-memory bits) stay
  labelled branches; a condition already decided on the current path is not
  asked again (with a few implications: HP <= 1/4 implies HP <= 1/2, ...);
* identical outcomes are merged, and a sub-tree that recurs in several places is
  hoisted once as a named "pattern";
* a jump back onto the current path (a loop) or out of the script is not
  simplified: that sub-branch becomes a raw listing.  Evaluation has a step
  budget, so no script can hang it.

What this does not prove: probabilities use the nominal percentages.  The game
rolls `rand() % 100 <= N` (btlAiCondChance*), so each "N%" is really (N+1)%.
Condition wording is read off the predicate bodies (btlAiConditions); some
(`unit0==0`, the six `charged!` variants) are not fully understood.
"""
import json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import disc  # noqa: E402

DICE = {21 + i: (i + 1) / 10 for i in range(9)}     # 21 = 10% ... 29 = 90%
ALWAYS = 30
SELF = 0xFFFF

# (positive phrase, negative phrase or None, one-shot?)
_C = {
    0: ("its HP is full", "its HP is not full"),
    1: ("its HP is at or below 1/2", "its HP is above 1/2"),
    2: ("its HP is at or below 1/4", "its HP is above 1/4"),
    3: ("its HP is at or below 1/10", "its HP is above 1/10"),
    4: ("it has taken damage", "it has not taken damage"),
    5: ("it has been hit by magic", "it has not been hit by magic"),
    6: ("no party member is within 30 units", None),
    7: ("no party member is within 45 units", None),
    8: ("a party member is 30+ units away", None),
    9: ("a party member is 45+ units away", None),
    10: ("no party member is within 45 units", None),
    11: ("it is round 1", None), 12: ("it is round 2", None),
    13: ("it is round 3", None), 14: ("it is round 4", None),
    15: ("it is round 8", None),
    16: ("it is silenced", "it is not silenced"),
    17: ("it is the last enemy standing", "other enemies are still standing"),
    18: ("your party's Spirit gauge is full", "your Spirit gauge is not full"),
    19: ("your party's Spirit is at or below 1/2", "your Spirit is above 1/2"),
    20: ("your party's Spirit is at or below 1/4", "your Spirit is above 1/4"),
    31: ("it has cast a healing spell", "it has not cast a healing spell yet"),
    32: ("it has cast healing spells twice", "it has cast fewer than two healing spells"),
    33: ("it has cast an attack spell", "it has not cast an attack spell yet"),
    34: ("it has cast attack spells twice", "it has cast fewer than two attack spells"),
    35: ("it has cast a status spell", "it has not cast a status spell yet"),
    36: ("it has cast status spells twice", "it has cast fewer than two status spells"),
    37: ("it is round 5 or later", "it is before round 5"),
    38: ("an ally's HP is at or below 1/2", None),
    39: ("an ally's HP is at or below 1/4", None),
    40: ("it has charged up (A)", None), 41: ("it has charged up (B)", None),
    42: ("it has used a healing move", "it has not used a healing move yet"),
    43: ("it has used healing moves twice", "it has used fewer than two healing moves"),
    44: ("the party leader is 4+ levels above it", None),
    45: ("the party leader is 8+ levels above it", None),
    46: ("it has used HP Absorb", "it has not used HP Absorb yet"),
    47: ("it has used HP Absorb twice", "it has used HP Absorb fewer than twice"),
    48: ("it has locked on (Target Search / Engage)", None),
    49: ("it has cast a spell", "it has not cast a spell yet"),
    50: ("it has used a special move", "it has not used a special move yet"),
    51: ("it has charged up (C)", None), 52: ("it has charged up (D)", None),
    53: ("it has locked on (B)", None),
    54: ("3 or fewer enemies remain", "more than 3 enemies remain"),
    55: ("it has charged up (E)", None),
    56: ("every party member is under Driln", None),
    57: ("a party member has Increm", "no party member has Increm"),
    58: ("a party member has Quika", "no party member has Quika"),
    59: ("a party member other than character 0 is standing", None),
    60: ("it has used its finisher", "it has not used its finisher yet"),
    61: ("unit+0 == 0 (condition 61, not decoded)", None),
    62: ("only 1 party member is standing", None),
    63: ("exactly 2 party members are standing", None),
    64: ("exactly 3 party members are standing", None),
    65: ("all 4 party members are standing", None),
    66: ("exactly 3 enemies remain", None),
    67: ("it has charged up (F)", None),
    68: ("it has locked on (C)", None),
    69: ("there is room to call allies", "there is no room to call allies"),
}
# one-shot tests clear their bit when they fire (`!` in disc.AI_CONDITIONS)
ONESHOT = {i for i, n in enumerate(disc.AI_CONDITIONS) if n.endswith("!")}

# "a is true" -> the facts it implies.  Contrapositives are derived.
_IMPLIES = [(3, 2), (2, 1), (20, 19), (15, 37), (32, 31), (34, 33), (36, 35),
            (43, 42), (47, 46), (39, 38), (45, 44)]
_EXCLUDES = [(0, 1), (18, 19)] + \
    [(a, b) for g in ([11, 12, 13, 14, 15], [62, 63, 64, 65])
     for a in g for b in g if a < b] + [(a, 37) for a in (11, 12, 13, 14)]
_SAME = [(7, 10)]

TARGETS = [
    "the farthest party member", "the nearest party member",
    "a random party member", "the party member with the most HP",
    "the party member with the least HP", "a random ally",
    "the ally with the most HP", "the ally with the least HP",
    "the ally with the highest Attack", "the ally with the highest Defence",
    "the ally with the highest Quick", "an ally (unit+0x0E filter, mode 11)",
    "the nearest combatant (either side)",
    "a party member who isn't petrified", "a party member who isn't confused",
    "a party member who isn't silenced", "a party member who isn't asleep",
    "a party member who isn't under Driln", "a party member who isn't weakened",
    "a party member who isn't poisoned",
    "the non-silenced party member with the highest Will",
    "the party member with the highest Attack not under Driln",
    "no one", "Aika", "its locked-on target (else a random party member)",
]
# gActionTable target_shape, from the caster's side
SHAPES = {1: "one party member", 2: "the party (area)", 3: "an ally",
          4: "all allies", 5: "itself", 200: "everyone around it",
          201: "everyone around it"}


def cond_text(i):
    if i in _C:
        return _C[i][0]
    return "condition %d (%s)" % (i, disc.AI_CONDITIONS[i]
                                  if i < len(disc.AI_CONDITIONS) else "?")


def cond_neg(i):
    return _C.get(i, (None, None))[1]


def closure(facts):
    """facts: dict cond -> bool; add what they imply (to a fixpoint)."""
    f = dict(facts)
    changed = True
    while changed:
        changed = False

        def put(k, v):
            nonlocal changed
            if k not in f:
                f[k] = v
                changed = True
        for a, b in _IMPLIES:
            if f.get(a) is True:
                put(b, True)
            if f.get(b) is False:
                put(a, False)
        for a, b in _EXCLUDES:
            if f.get(a) is True:
                put(b, False)
            if f.get(b) is True:
                put(a, False)
        for a, b in _SAME:
            if a in f:
                put(b, f[a])
            if b in f:
                put(a, f[b])
    return f


# --------------------------------------------------------------------------- #
# action naming

_SHAPE_CACHE = None


def action_shapes():
    """gActionTable row -> target_shape, from tables/actions.tsv."""
    global _SHAPE_CACHE
    if _SHAPE_CACHE is None:
        _SHAPE_CACHE = {}
        path = disc.paths.table("actions.tsv")
        if os.path.exists(path):
            rows = [l.rstrip("\n").split("\t") for l in open(path, encoding="utf-8")]
            hdr = [h.strip() for h in rows[0]]
            col = hdr.index("target_shape") if "target_shape" in hdr else None
            for r in rows[1:]:
                if col is not None and r[0].strip():
                    try:
                        _SHAPE_CACHE[int(r[0])] = int(r[col])
                    except ValueError:
                        pass
    return _SHAPE_CACHE


def describe_action(aid, mode, names):
    """(move name, kind, target phrase) for one op-1 entry."""
    if aid == 550:
        kind = "attack"
    elif aid == 551:
        kind = "guard"
    elif aid == 552:
        kind = "flee"
    elif disc.ACTION_MAGIC_BASE <= aid <= disc.ACTION_MAGIC_BASE + 35:
        kind = "spell"
    else:
        kind = "special"
    move = names.get(aid, "action %d" % aid)
    if kind in ("guard", "flee"):
        return move, kind, ""
    if mode not in (SELF, 22):
        tgt = TARGETS[mode] if mode < len(TARGETS) else "targeting mode %d" % mode
        return move, kind, tgt
    # self / "none" (22) placeholders: spells and specials are re-targeted from the move's
    # own target class when they execute (btlAiRecheckCmdTarget), so say what that is
    row = aid - disc.ACTION_MAGIC_BASE if kind == "spell" else aid + disc.ACTION_SKILL_SHIFT
    shape = action_shapes().get(row)
    if kind == "attack":
        return move, kind, "itself"
    if shape in SHAPES:
        return move, kind, SHAPES[shape]
    if shape is not None and 96 <= shape <= 199:
        return move, kind, "the party (area)"
    return move, kind, ""


# --------------------------------------------------------------------------- #
# evaluation: script -> raw tree

class Budget(Exception):
    pass


def _leaf(outs):
    return {"t": "do", "out": outs}


def evaluate(entries, names, budget=20000):
    n = len(entries)
    steps = [0]

    def ev(pc, facts, stack):
        steps[0] += 1
        if steps[0] > budget:
            raise Budget()
        if pc < 1 or pc > n:
            return {"t": "raw", "from": pc, "why": "jumps outside the script (entry %d)" % pc}
        if pc in stack:
            return {"t": "raw", "from": pc, "why": "loops back to entry %d" % pc}
        op, a, b = entries[pc - 1]
        st = stack | {pc}
        if op == 1:
            move, kind, tgt = describe_action(a, b, names)
            return _leaf([{"p": 1.0, "move": move, "kind": kind, "target": tgt,
                           "e": [pc]}])
        if op != 0:
            return {"t": "raw", "from": pc, "why": "unknown opcode %d" % op}
        if a == ALWAYS:
            return ev(b, facts, st)
        if a in DICE:
            p = DICE[a]
            return {"t": "mix", "arms": [{"p": p, "node": ev(b, facts, st)},
                                         {"p": 1 - p, "node": ev(pc + 1, facts, st)}]}
        known = facts.get(a)
        if known is True:
            f2 = dict(facts)
            if a in ONESHOT:
                f2[a] = False
            return ev(b, f2, st)
        if known is False:
            return ev(pc + 1, facts, st)
        t_f = closure({**facts, a: True})
        if a in ONESHOT:
            t_f[a] = False          # the test cleared the bit
        t = ev(b, t_f, st)
        f = ev(pc + 1, closure({**facts, a: False}), st)
        return {"t": "if", "arms": [{"c": a, "node": t}], "else": f}

    return ev(1, {}, frozenset())


# --------------------------------------------------------------------------- #
# simplification

def key(node):
    return json.dumps(_strip(node), sort_keys=True)


def _strip(node):
    """The node without entry numbers and with rounded probabilities."""
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if k != "e"}
    if isinstance(node, list):
        return [_strip(v) for v in node]
    if isinstance(node, float):
        return round(node, 6)
    return node


def _merge_outs(outs):
    m = {}
    for o in outs:
        k = (o["move"], o["kind"], o["target"])
        if k in m:
            m[k]["p"] += o["p"]
            m[k]["e"] = sorted(set(m[k]["e"]) | set(o["e"]))
        else:
            m[k] = dict(o, e=list(o["e"]))
    return sorted(m.values(), key=lambda o: -o["p"])


def simplify(node):
    t = node["t"]
    if t in ("do", "raw", "ref", "next"):
        return node
    if t == "if":
        arms = [dict(a, node=simplify(a["node"])) for a in node["arms"]]
        els = simplify(node["else"])
        # flatten an else that is itself an if-chain
        if els["t"] == "if":
            arms += els["arms"]
            els = els["else"]
        # adjacent arms that do the same thing: "if A or B"
        merged = []
        for a in arms:
            if merged and key(merged[-1]["node"]) == key(a["node"]):
                merged[-1] = dict(merged[-1], also=merged[-1].get("also", [])
                                  + [a["c"]] + a.get("also", []))
            else:
                merged.append(a)
        arms = merged
        # drop trailing arms that do the same as the else
        while arms and key(arms[-1]["node"]) == key(els):
            arms.pop()
        if not arms:
            return els
        # "if X: 30% A, else carry on" -- the 70% arm repeats the rest of the
        # ladder verbatim; say so instead of printing it again
        for i in range(len(arms) - 1, -1, -1):
            a = arms[i]
            if a["node"]["t"] != "mix":
                continue
            rest = els if i + 1 == len(arms) else \
                {"t": "if", "arms": arms[i + 1:], "else": els}
            rk = key(rest)
            for m in a["node"]["arms"]:
                if key(m["node"]) == rk:
                    m["node"] = {"t": "next"}
        return {"t": "if", "arms": arms, "else": els}
    if t == "mix":
        flat = []

        def add(p, nd):
            nd = simplify(nd)
            if nd["t"] == "mix":
                for o in nd.get("out", []):
                    flat.append((p * o["p"], _leaf([dict(o, p=1.0)])))
                for a in nd["arms"]:
                    add(p * a["p"], a["node"])
            else:
                flat.append((p, nd))
        for o in node.get("out", []):          # already-simplified mix
            flat.append((o["p"], _leaf([dict(o, p=1.0)])))
        for a in node["arms"]:
            add(a["p"], a["node"])
        outs, rest = [], {}
        for p, nd in flat:
            if p <= 1e-12:
                continue
            if nd["t"] == "do":
                outs += [dict(o, p=p * o["p"]) for o in nd["out"]]
            else:
                k = key(nd)
                if k in rest:
                    rest[k][0] += p
                else:
                    rest[k] = [p, nd]
        outs = _merge_outs(outs)
        arms = [{"p": p, "node": nd} for p, nd in rest.values()]
        if not arms:
            return _leaf(outs)
        if not outs and len(arms) == 1:
            return arms[0]["node"]
        return {"t": "mix", "out": outs, "arms": arms}
    raise ValueError(t)


def _size(node):
    t = node["t"]
    if t == "if":
        return 1 + sum(_size(a["node"]) for a in node["arms"]) + _size(node["else"])
    if t == "mix":
        return 1 + sum(_size(a["node"]) for a in node["arms"])
    return 1


def _children(node):
    if node["t"] == "if":
        return [a["node"] for a in node["arms"]] + [node["else"]]
    if node["t"] == "mix":
        return [a["node"] for a in node["arms"]]
    return []


def hoist(tree, min_size=4):
    """Name every sub-tree that recurs (and is not tiny) once as a pattern."""
    counts, sample = {}, {}

    def walk(nd):
        if nd["t"] in ("if", "mix") and _size(nd) >= min_size:
            k = key(nd)
            counts[k] = counts.get(k, 0) + 1
            sample.setdefault(k, nd)
        for c in _children(nd):
            walk(c)
    walk(tree)
    want = {k for k, c in counts.items() if c >= 2}
    if not want:
        return tree, {}
    names, pats = {}, {}

    def label(i):
        s = ""
        i += 1
        while i:
            i, r = divmod(i - 1, 26)
            s = chr(65 + r) + s
        return s

    def rep(nd, top=False):
        k = key(nd) if nd["t"] in ("if", "mix") else None
        if not top and k in want:
            if k not in names:
                names[k] = label(len(names))
                pats[names[k]] = None
                pats[names[k]] = rep(nd, top=True)
            return {"t": "ref", "pat": names[k]}
        out = dict(nd)
        if nd["t"] == "if":
            out["arms"] = [dict(a, node=rep(a["node"])) for a in nd["arms"]]
            out["else"] = rep(nd["else"])
        elif nd["t"] == "mix":
            out["arms"] = [{"p": a["p"], "node": rep(a["node"])} for a in nd["arms"]]
        return out
    tree = rep(tree, top=True)

    # a child counted twice only because its parent recurs is used once now:
    # inline every pattern referenced a single time
    while True:
        uses = {}

        def cnt(nd):
            if nd["t"] == "ref":
                uses[nd["pat"]] = uses.get(nd["pat"], 0) + 1
            for c in _children(nd):
                cnt(c)
        cnt(tree)
        for p in pats.values():
            cnt(p)
        single = [p for p in pats if uses.get(p, 0) < 2]
        if not single:
            break

        def inl(nd):
            if nd["t"] == "ref" and nd["pat"] in single:
                return inl(pats[nd["pat"]])
            out = dict(nd)
            if nd["t"] == "if":
                out["arms"] = [dict(a, node=inl(a["node"])) for a in nd["arms"]]
                out["else"] = inl(nd["else"])
            elif nd["t"] == "mix":
                out["arms"] = [{"p": a["p"], "node": inl(a["node"])} for a in nd["arms"]]
            return out
        tree = inl(tree)
        pats = {k: inl(v) for k, v in pats.items() if k not in single}
    # renumber A, B, C... in order of first use
    order = []

    def first(nd):
        if nd["t"] == "ref" and nd["pat"] not in order:
            order.append(nd["pat"])
            first(pats[nd["pat"]])
        for c in _children(nd):
            first(c)
    first(tree)
    ren = {old: label(i) for i, old in enumerate(order)}

    def rn(nd):
        if nd["t"] == "ref":
            return {"t": "ref", "pat": ren[nd["pat"]]}
        out = dict(nd)
        if nd["t"] == "if":
            out["arms"] = [dict(a, node=rn(a["node"])) for a in nd["arms"]]
            out["else"] = rn(nd["else"])
        elif nd["t"] == "mix":
            out["arms"] = [{"p": a["p"], "node": rn(a["node"])} for a in nd["arms"]]
        return out
    return rn(tree), {ren[k]: rn(pats[k]) for k in order}


# --------------------------------------------------------------------------- #
# annotation: condition text into the tree, for the page

def annotate(nd):
    t = nd["t"]
    if t == "if":
        out = {"t": "if", "arms": [dict(a, when=" or ".join(
                   cond_text(c) for c in [a["c"]] + a.get("also", [])),
                   node=annotate(a["node"])) for a in nd["arms"]],
               "else": annotate(nd["else"])}
        if len(nd["arms"]) == 1 and not nd["arms"][0].get("also") \
                and cond_neg(nd["arms"][0]["c"]):
            out["otherwise"] = cond_neg(nd["arms"][0]["c"])
        return out
    if t == "mix":
        return {"t": "mix", "out": nd["out"],
                "arms": [{"p": a["p"], "node": annotate(a["node"])} for a in nd["arms"]]}
    return nd


def _raw_nodes(nd, pats, seen=None):
    seen = seen if seen is not None else set()
    if nd["t"] == "raw":
        yield nd
    if nd["t"] == "ref" and nd["pat"] not in seen:
        seen.add(nd["pat"])
        yield from _raw_nodes(pats[nd["pat"]], pats, seen)
    for c in _children(nd):
        yield from _raw_nodes(c, pats, seen)


# --------------------------------------------------------------------------- #
# one-line summary

def verb(o):
    k, m, t = o["kind"], o["move"], o["target"]
    if k == "attack":
        return "attacks " + t if t else "attacks"
    if k == "guard":
        return "guards"
    if k == "flee":
        return "tries to flee"
    if t == "itself":
        return "uses %s on itself" % m
    return "uses %s on %s" % (m, t) if t else "uses " + m


def pct(p):
    v = p * 100
    return "%d%%" % round(v) if abs(v - round(v)) < 0.05 else "%.1f%%" % v


def _dist_phrase(outs, lead=True):
    if len(outs) == 1 and lead:
        return "always " + verb(outs[0])
    if len(outs) == 1:
        return "%s %s" % (verb(outs[0]), pct(outs[0]["p"]))
    top = outs[0]
    s = "%s %s" % (verb(top), pct(top["p"]))
    rest = outs[1:3]
    s += ", " + ", ".join("%s %s" % (verb(o), pct(o["p"])) for o in rest)
    if len(outs) > 3:
        s += ", ..."
    return s


def _when(a):
    return " or ".join(cond_text(c) for c in [a["c"]] + a.get("also", []))


def summary(tree, pats):
    def dominant(nd):
        return nd["out"] if nd["t"] == "do" else None
    if tree["t"] == "do":
        s = _dist_phrase(tree["out"])
        return s[0].upper() + s[1:] + "."
    if tree["t"] == "if":
        de = dominant(tree["else"])
        base = verb(de[0]) if de else None
        groups = {}                        # clause -> [conditions], in order
        for a in tree["arms"][:4]:
            d = dominant(a["node"])
            if d and d[0]["p"] >= 0.5 and verb(d[0]) != base:
                cl = verb(d[0]) if len(d) == 1 else "mostly " + verb(d[0])
                groups.setdefault(cl, []).append(_when(a))
        parts = ["%s when %s" % (cl, " or ".join(cs)) for cl, cs in groups.items()]
        if de and parts:
            parts.append("otherwise " + ("mostly " if len(de) > 1 else "") + base)
        elif de:
            parts.append("%s%s (the odds change when %s)" % (
                "mostly " if len(de) > 1 else "", base,
                " / ".join(_when(a) for a in tree["arms"][:2])))
        if parts:
            s = "; ".join(parts)
            return s[0].upper() + s[1:] + "."
        return "Depends on whether %s." % " / ".join(_when(a) for a in tree["arms"][:3])
    if tree["t"] == "mix" and tree["out"]:
        s = _dist_phrase(tree["out"], lead=False)
        return s[0].upper() + s[1:] + "; otherwise it depends on the battle state."
    return ""


def moves_of(tree, pats):
    seen = {}

    def walk(nd, done):
        if nd["t"] == "ref":
            if nd["pat"] in done:
                return
            done.add(nd["pat"])
            walk(pats[nd["pat"]], done)
            return
        for o in nd.get("out", []):
            seen.setdefault(o["move"], o["kind"])
        for c in _children(nd):
            walk(c, done)
    walk(tree, set())
    return [{"move": m, "kind": k} for m, k in seen.items()]


# --------------------------------------------------------------------------- #

def raw_listing(entries, names):
    out = []
    for i, (op, a, b) in enumerate(entries, 1):
        if op == 0:
            if a in DICE:
                txt = "if %d%% chance -> %d" % (round(DICE[a] * 100), b)
            elif a == ALWAYS:
                txt = "go to %d" % b
            else:
                txt = "if %s -> %d" % (cond_text(a), b)
            out.append({"n": i, "op": 0, "a": a, "b": b, "raw": disc.AI_CONDITIONS[a]
                        if a < len(disc.AI_CONDITIONS) else "cond%d" % a, "text": txt})
        elif op == 1:
            move, kind, tgt = describe_action(a, b, names)
            rawt = "self" if b == SELF else (disc.AI_TARGETS[b] if b < len(disc.AI_TARGETS)
                                             else "mode%d" % b)
            out.append({"n": i, "op": 1, "a": a, "b": b, "raw": "%s@%s" % (move, rawt),
                        "text": "%s -> %s" % (move, tgt) if tgt else move})
        else:
            out.append({"n": i, "op": op, "a": a, "b": b, "raw": "op%d" % op,
                        "text": "op%d(%d, %d)" % (op, a, b)})
    return out


def translate(entries, names=None):
    """entries: [(op, a, b)] -> {tree, patterns, summary, full, raw, loops}."""
    if names is None:
        names = disc.action_names()
    raw = raw_listing(entries, names)
    try:
        tree = simplify(evaluate(entries, names))
    except (Budget, RecursionError):
        return {"tree": {"t": "raw", "from": 1, "why": "too many paths to simplify"},
                "patterns": {}, "summary": "", "full": False, "raw": raw,
                "moves": [], "problems": ["too many paths"]}
    tree, pats = hoist(tree)
    problems = sorted({r["why"] for r in _raw_nodes(tree, pats)})
    res = {"tree": annotate(tree),
           "patterns": {k: annotate(v) for k, v in pats.items()},
           "summary": summary(tree, pats), "full": not problems,
           "raw": raw, "moves": moves_of(tree, pats), "problems": problems}
    return res


# --------------------------------------------------------------------------- #
# text rendering (the CLI; the page renders the same tree itself)

def _outline(o):
    k, m, t = o["kind"], o["move"], o["target"]
    if k in ("guard", "flee"):
        return m
    return "%s -> %s" % (m, t) if t else m


def render(res, ind="  "):
    lines = []

    def node(nd, d):
        pad = ind * d
        t = nd["t"]
        if t == "do":
            for o in nd["out"]:
                lines.append("%s%s  %s" % (pad, pct(o["p"]).rjust(6), _outline(o)))
        elif t == "if":
            for i, a in enumerate(nd["arms"]):
                lines.append("%s%s %s:" % (pad, "If" if i == 0 else "Else if", a["when"]))
                node(a["node"], d + 1)
            lines.append("%sOtherwise%s:" % (pad, " (%s)" % nd["otherwise"]
                                             if nd.get("otherwise") else ""))
            node(nd["else"], d + 1)
        elif t == "mix":
            for o in nd["out"]:
                lines.append("%s%s  %s" % (pad, pct(o["p"]).rjust(6), _outline(o)))
            for a in nd["arms"]:
                lines.append("%s%s  then:" % (pad, pct(a["p"]).rjust(6)))
                node(a["node"], d + 1)
        elif t == "ref":
            lines.append("%s-> pattern %s" % (pad, nd["pat"]))
        elif t == "next":
            lines.append("%s-> carry on with the checks below" % pad)
        elif t == "raw":
            lines.append("%s[raw from entry %d: %s]" % (pad, nd["from"], nd["why"]))
    if res["summary"]:
        lines.append("Summary: " + res["summary"])
    node(res["tree"], 0)
    for k, p in res["patterns"].items():
        lines.append("Pattern %s:" % k)
        node(p, 1)
    return "\n".join(lines)


def main(argv):
    names = disc.action_names()
    recs = disc.init_files() + disc.enp_files()
    if argv and argv[0] == "--all":
        scripts = {}
        for e in recs:
            ent = tuple(disc.parse_actions(e["buf"]))
            scripts.setdefault(ent, []).append(e)
        full = 0
        for ent, es in scripts.items():
            r = translate(list(ent), names)
            full += r["full"]
            if not r["full"]:
                e = es[0]
                print("raw: id %d %s: %s" % (e["id"], disc.decode_name(e["buf"]),
                                              "; ".join(r["problems"])))
        print("%d of %d distinct scripts fully simplified" % (full, len(scripts)))
        return
    eid = int(argv[0])
    for e in disc.init_files():
        if e["id"] == eid:
            print("%d %s" % (eid, disc.decode_name(e["buf"])))
            print(render(translate(disc.parse_actions(e["buf"]), names)))
            return
    sys.exit("no record with id %d" % eid)


if __name__ == "__main__":
    main(sys.argv[1:])
