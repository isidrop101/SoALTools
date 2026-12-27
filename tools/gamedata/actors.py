#!/usr/bin/env python3
"""Actors: the disc's characters, collapsed to one entry each.

    tools/gamedata/actors.py scan    # walk every container -> .cache/<version>/actors_cache.json
    tools/gamedata/actors.py build   # cluster the cache -> tables/actors*.tsv

The problem this solves: a field container ships a copy of every
actor in its cutscenes, so Vyse's mesh is in 241 `.mld` files and a browser that
lists containers lists him 241 times.  Worse, the copies are not byte-identical --
padding, resolutions and which animations were bundled all vary -- so "the same
model" has to be decided on content, which is what `ident.py` hashes.

**Identity comes from the texture names, not the geometry.**  A character has more
than one mesh (Vyse: a field mesh, a lower-poly battle mesh, and a 107-bone variant
in one scene), so clustering by geometry splits an actor; but the texture names carry
who it is -- `tm000NNN` is party member 0's body, `tk000NNN` their face -- and those
survive every mesh variant.  So:

    an actor is a body key plus the face keys that share its id,
    joined only where the two appear together in one NJ block.

Only faces are joined, and that is deliberate.  Joining any two keys that share an
id and a first letter would merge Aika (`tm001`) into crew member 1 (`tc001`)
through a single block where both appear, and Vyse's cutlasses (`tw000`, 190
triangles) into Vyse.  Body prefixes are their own actors --
`tm` party, `hi` event cast, `te`/`tg` enemies and bosses, `tc` crew, `tw` weapons,
`ob` props -- and `tk`/`tx`/`ht` faces attach to whichever body they ship beside.
Everything else -- meshes, skins, faces, motions -- is then a list of variants under the
actor, which is the form a modder needs: whoever replaces a mesh also has to cover its animations and
faces.
"""
import collections
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz   # noqa: E402
import ident  # noqa: E402
import ninja  # noqa: E402
import paths  # noqa: E402

ROOT = os.path.abspath(__file__)
while not os.path.exists(os.path.join(ROOT, "viewer", "serve.py")):
    ROOT = os.path.dirname(ROOT)
CACHE = os.path.join(paths.CACHE, "actors_cache.json")

# Face textures are a separate 64x64/128x128 image per expression, swapped into one
# slot: rendering `bchara/ma000.mld`'s bank shows 22 Vyse faces (eyes closed, angry,
# shouting, ...) under `tk`/`tx`, and the `hi`-family characters carry theirs under
# `ht`.  Most of them are not in any model's NJTL -- they sit in the container's
# texture bank and the game swaps the bank entry -- so they can only be found by
# scanning the bank, never by walking the mesh.
FACE_PREFIXES = {"tk", "tx", "ht"}

# A rule of thumb: background NPCs come in around
# 600 triangles, named/important NPCs 900-1400, playable characters 1400-1800.
NPC_TRIS = 700

# Where the disc's own triangle distribution has its one sharp trough: 132 actors
# sit at 400-699 and only 9 at 300-399.  Below it a mesh is a prop or a hand
# (Vyse's are 190), above it a body.
BODY_TRIS = 400

# `bchara/` is keyed by the same ids as the DOL and disc record tables,
# so an actor that ships a copy into one of those containers can be named from the
# tables instead of by its texture prefix.
PARTY = ninja.PARTY


def curated():
    """actor id -> name, from the hand-written names/actor_labels.tsv."""
    out = {}
    path = os.path.join(ROOT, "names", "actor_labels.tsv")
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 2 and parts[1].strip():
                out[parts[0].strip()] = parts[1].strip()
    return out


def labels():
    """container path -> what the game calls the thing in it."""
    out = {}
    for i, who in enumerate(PARTY):
        out["bchara/ma%03d.mld" % i] = who
    for i in range(10, 26):
        out["bchara/ma%03d.mld" % i] = "Cupil, stage %d" % (i - 9)
    enemies = paths.table("enemies.tsv")
    if os.path.exists(enemies):
        with open(enemies, encoding="utf-8") as f:
            head = f.readline().rstrip("\n").split("\t")
            col = {n.strip(): i for i, n in enumerate(head)}
            for line in f:
                r = [c.strip() for c in line.rstrip("\n").split("\t")]
                kind, slot = r[col["table"]], r[col["slot"]]
                name = r[col["en_name"]] or r[col["name"]]
                if kind == "common":
                    out["bchara/mb%03d.mld" % int(slot)] = name
                elif kind == "boss":
                    out["bchara/mg%03d.mld" % int(slot)] = name
    crew = paths.table("crew.tsv")
    if os.path.exists(crew):
        with open(crew, encoding="utf-8") as f:
            head = f.readline().rstrip("\n").split("\t")
            col = {n.strip(): i for i, n in enumerate(head)}
            for line in f:
                r = [c.strip() for c in line.rstrip("\n").split("\t")]
                out["bchara/cr%03d.mld" % (int(r[col["number"]]) + 1)] = r[col["name"]]
    return out


def scan(root=None, out=CACHE):
    """One pass over every container: per block, the content hashes; per container,
    the texture bank.  ~2 minutes for the 2,976 containers."""
    root = root or ninja.DECOMP
    containers = []
    for p in ninja.iter_containers(root):
        try:
            buf = aklz.load(p)
        except Exception:
            continue
        rel = os.path.relpath(p, root).replace(os.sep, "/")
        try:
            bank = ninja.texture_bank(buf)
        except (ValueError, struct.error, IndexError):
            bank = []
        by_name = {t["name"]: t for t in bank}
        blocks = []
        for i, b in enumerate(ninja.blocks(buf)):
            try:
                rec = ident.block_record(buf, b, by_name)
            except (ValueError, struct.error, IndexError, RecursionError):
                rec = None
            if rec:
                rec["block"] = i
                blocks.append(rec)
        bank_out = []
        for t in bank:
            try:
                sig, w, h, fmt = ident.tex_sig(buf, t["gvrt"])
            except (ValueError, struct.error, IndexError):
                continue
            bank_out.append({"name": t["name"], "sig": sig, "w": w, "h": h,
                             "fmt": fmt, "off": t["gvrt"]})
        if blocks or bank_out:
            containers.append({"path": rel, "blocks": blocks, "bank": bank_out,
                               "family": list(ninja.family_of(rel))})
        print(f"\r{len(containers)} containers", end="", file=sys.stderr)
    print(file=sys.stderr)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"containers": containers}, f, separators=(",", ":"))
    return containers


class Union:
    def __init__(self):
        self.up = {}

    def find(self, x):
        self.up.setdefault(x, x)
        while self.up[x] != x:
            self.up[x] = self.up[self.up[x]]
            x = self.up[x]
        return x

    def join(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.up[max(ra, rb)] = min(ra, rb)


def cluster(containers):
    """key -> the key that names its actor.  Faces attach to the body they ship with.

    Ties are broken by how often a key is referenced disc-wide, so a component is
    named after its body texture (`tm000`, 11,500 references) and not after the face
    that joined it (`tk000`, 1,011)."""
    u = Union()
    weight = collections.Counter()
    for c in containers:
        for b in c["blocks"]:
            keys = [k for k in (ident.tex_key(n) for n in b["names"]) if k]
            weight.update(keys)
            here = collections.Counter(keys)
            bodies = collections.Counter({k: n for k, n in here.items()
                                          if k[0] not in FACE_PREFIXES})
            for f in [k for k in here if k[0] in FACE_PREFIXES]:
                u.find(f)
                # One edge, to the block's dominant body of the same id.  Joining a
                # face to every body it sits beside would merge the event-cast Aika
                # (`hi001`) into the party Aika (`tm001`) through a block that
                # happens to carry both.
                same = [k for k in bodies if k[1] == f[1]]
                if same:
                    u.join(f, max(same, key=lambda k: (bodies[k], weight[k])))
        for t in c["bank"]:
            k = ident.tex_key(t["name"])
            if k:
                u.find(k)
    groups = collections.defaultdict(list)
    for k in u.up:
        groups[u.find(k)].append(k)
    return {k: max(g, key=lambda x: (weight[x], x[0] not in FACE_PREFIXES))
            for g in groups.values() for k in g}


def assign(containers, root):
    """[(container, block, actor key)] -- who each block of geometry belongs to.

    Two stages, because one identity rule does not cover the disc.  A block's actor
    is normally its dominant texture key.  But some ids are pools, not actors:
    `tc900` is 21 different townsfolk meshes sharing one texture-id space, and
    collapsing them gives one 99-copy "actor" with 208 skins.  A pool is recognised
    by its shape -- no single skeleton accounts for half its copies -- and is then
    re-keyed by bone topology, which is the only identity those NPCs have.
    """
    def owner(names):
        """(prefix, id, person) for a block, or None.

        The person digit is what separates characters that share a texture id --
        `tc002` is six Yafutoma townsfolk and splitting it by bone topology alone
        would call five of them "parts" of the sixth.  It is taken from the body names
        only: a face sheet numbers its own sets (`tk000101` is a Vyse expression,
        not person 1).
        """
        hits = collections.Counter()
        for n in names:
            k = ident.tex_key(n)
            if not k:
                continue
            # Count (id, person) together, not the id first: a block whose names are
            # mostly `tc0016NN` plus two `tc0022NN` is person 6 of id 001, and
            # deciding the id alone first would file it under whichever id happens
            # to be commoner and then pick a digit inside that.
            hits[root[k] + ("" if k[0] in FACE_PREFIXES else ident.person(n),)] += 1
        if not hits:
            return None
        body = collections.Counter({w: n for w, n in hits.items() if w[2]})
        return (body or hits).most_common(1)[0][0]

    rough = []
    for c in containers:
        for b in c["blocks"]:
            who = owner(b["names"])
            if who is None:
                continue
            big = max((m for m in b["meshes"] if m), key=lambda m: m["tris"],
                      default=None)
            rough.append((c, b, who, big))

    # A pool is judged on an actor's body-sized meshes.  Judging it at > NPC_TRIS
    # (700) would miss `tc080` completely: its 14 Yafutoma townsfolk are 597-636
    # triangles each, all under the line, so the id would look like one actor with
    # fourteen "parts" -- and inherit the name of the one crew model that shares its
    # texture space.  BODY_TRIS is the trough in the disc's own distribution,
    # which separates props and hands from people.
    topos = collections.defaultdict(collections.Counter)
    for _c, _b, who, big in rough:
        if big and big["tris"] >= BODY_TRIS:
            topos[who][big["topo"]] += 1
    pools = {who for who, t in topos.items()
             if len(t) >= 3 and t.most_common(1)[0][1] < sum(t.values()) / 2}

    out = []
    for c, b, who, big in rough:
        if who in pools and big:
            who = who + (big["topo"][:6],)
        out.append((c, b, who))
    return out, pools


def build(containers):
    """[actor] -- one entry per character, each with its variance lists."""
    root = cluster(containers)
    placed, pools = assign(containers, root)
    actors = collections.defaultdict(lambda: {
        "keys": set(), "meshes": {}, "skins": {}, "faces": {}, "motions": {},
        "containers": set(), "families": collections.Counter(), "used": set()})
    where = collections.defaultdict(set)     # actor -> containers it appears in

    for c, b, who in placed:
        a = actors[who]
        a["keys"].update(k for k in (ident.tex_key(n) for n in b["names"])
                         if k and root.get(k) == who[:2])
        a["containers"].add(c["path"])
        a["used"].update(b["names"])
        where[c["path"]].add(who)
        a["families"][tuple(c["family"])] += 1
        for m in b["meshes"]:
            if not m:
                continue
            e = a["meshes"].setdefault(m["geom"], {
                "bones": m["bones"], "tris": m["tris"], "corners": m["corners"],
                "groups": m.get("groups", 0), "volumes": m.get("volumes", 0),
                "skel": m["skel"], "topo": m["topo"], "where": [],
                "at": [c["path"], m["njcm"]], "motions": -1})
            e["where"].append(c["path"])
            # The example copy is the one with the most animations, not the first
            # found: `player.mld` holds the canonical Vyse mesh and no motion at all,
            # which would open the 3-D view on a model that cannot move.
            if len(b["motions"]) > e["motions"]:
                e["motions"], e["at"] = len(b["motions"]), [c["path"], m["njcm"]]
        for s in b["motions"]:
            a["motions"].setdefault(s, []).append(c["path"])

    # Faces and alternate skins live in the container's texture BANK, not in any
    # model's NJTL -- `bchara/ma000.mld` references 14 names and ships 36, the extra
    # 22 being Vyse's expressions, which the game swaps into the face slot at
    # runtime.  They can only be found by scanning the bank.
    for c in containers:
        here = where[c["path"]]
        for t in c["bank"]:
            k = ident.tex_key(t["name"])
            if not k:
                continue
            for who in here:
                if root.get(k) != who[:2]:
                    continue
                a = actors[who]
                # A body texture belongs to exactly one person of a shared id, and
                # its own name says which -- `tc002302` is person 3's.  Faces cannot
                # be attributed that way (a face sheet numbers its own sets), so
                # they stay id-wide; that is what the `pooled` column warns about.
                if k[0] not in FACE_PREFIXES and who[2] \
                        and ident.person(t["name"]) != who[2]:
                    continue
                if len(who) > 3 and k[0] not in FACE_PREFIXES \
                        and t["name"] not in a["used"]:
                    continue
                side = "faces" if k[0] in FACE_PREFIXES else "skins"
                e = a[side].setdefault(t["name"], {})
                v = e.setdefault(t["sig"], {"w": t["w"], "h": t["h"],
                                            "fmt": t["fmt"], "where": [],
                                            "at": [c["path"], t.get("off", 0)]})
                v["where"].append(c["path"])

    named, by_hand = labels(), curated()
    # The person digit only earns a place in the id when the texture id actually
    # holds more than one person -- Vyse stays `tm000`, the Yafutoma townsfolk
    # become `tc080.3`, `tc080.7`, ...  The 900-odd single-person
    # actors keep the plain id.
    people = collections.defaultdict(set)
    for who in actors:
        people[who[:2]].add(who[2])
    out = []
    for who, a in actors.items():
        meshes = sorted(a["meshes"].items(), key=lambda kv: -len(kv[1]["where"]))
        big = meshes[0][1] if meshes else {"tris": 0, "bones": 0, "topo": None}
        # A mesh under an actor is one of three things, and without telling them apart
        # Vyse would look like 26 models: the same character (a re-posed or
        # lower-poly copy -- the battle model shares the field model's bone
        # topology), a real alternate mesh (untied hair, an event costume), or a
        # part -- a prop that merely borrows one of the actor's textures, like the
        # 190-triangle one-bone object in a dozen field containers.
        # Two of those "parts" are not models at all, and both render as nothing:
        # a hit box (its only polygons are the untextured 8-corner collision box,
        # which the viewer hides by default) and an empty one (an NJCM with a bone
        # tree and no polygon chunks -- the mesh API drops it entirely).  Called parts,
        # they would be eight blank entries in Vyse's picker.
        for _g, m in meshes:
            m["role"] = ("empty" if not m["groups"] else
                         "hit box" if m["tris"] == 0 else
                         "main" if m["topo"] == big["topo"] else
                         "variant" if m["tris"] > NPC_TRIS else "part")
        aid = "%s%s" % who[:2] \
              + ("." + who[2] if who[2] and len(people[who[:2]]) > 1 else "") \
              + ("#" + who[3] if len(who) > 3 else "")
        label = by_hand.get(aid, "")
        for c in sorted(a["containers"]):
            if label:
                break
            if c in named:
                label = named[c]
        out.append({
            "id": aid,
            "label": label, "pooled": who[:3] in pools,
            "keys": sorted("%s%s" % k for k in a["keys"]),
            "family": a["families"].most_common(1)[0][0][1] if a["families"] else "",
            "tris": big["tris"], "bones": big["bones"],
            "class": ("prop" if big["tris"] == 0 else
                      "background" if big["tris"] <= NPC_TRIS else "character"),
            "meshes": [dict(geom=g, **v) for g, v in meshes],
            "variants": sum(1 for _g, m in meshes if m["role"] == "variant"),
            "parts": sum(1 for _g, m in meshes if m["role"] == "part"),
            "blank": sum(1 for _g, m in meshes if m["role"] in ("empty", "hit box")),
            "skins": a["skins"], "faces": a["faces"],
            "motions": {k: v for k, v in sorted(a["motions"].items(),
                                                key=lambda kv: -len(kv[1]))},
            "containers": sorted(a["containers"]),
        })
    out.sort(key=lambda x: (-len(x["containers"]), x["id"]))
    return out


def n_variants(d):
    return sum(len(v) for v in d.values())


def write_tsv(actors, outdir=None):
    outdir = outdir or paths.MADE
    os.makedirs(outdir, exist_ok=True)
    p1 = os.path.join(outdir, "actors.tsv")
    with open(p1, "w", encoding="utf-8") as f:
        f.write("actor\tlabel\tclass\tpooled\tcopies\ttris\tbones\tmesh_variants\tparts\tblank\t"
                "skins\tskin_variants\tfaces\tface_variants\tmotions\tkeys\texample\n")
        for a in actors:
            f.write("\t".join(str(x) for x in [
                a["id"], a["label"], a["class"], "yes" if a["pooled"] else "",
                len(a["containers"]),
                a["tris"], a["bones"], a["variants"], a["parts"], a["blank"],
                len(a["skins"]), n_variants(a["skins"]),
                len(a["faces"]), n_variants(a["faces"]), len(a["motions"]),
                ",".join(a["keys"]),
                a["containers"][0] if a["containers"] else ""]) + "\n")
    p2 = os.path.join(outdir, "actor_meshes.tsv")
    with open(p2, "w", encoding="utf-8") as f:
        f.write("actor\tlabel\trole\tgeom\tbones\ttris\tcorners\tskel\ttopo\t"
                "copies\texample\n")
        for a in actors:
            for m in a["meshes"]:
                f.write("\t".join(str(x) for x in [
                    a["id"], a["label"], m["role"], m["geom"], m["bones"], m["tris"],
                    m["corners"], m["skel"], m["topo"], len(m["where"]),
                    m["at"][0]]) + "\n")
    p3 = os.path.join(outdir, "actor_textures.tsv")
    with open(p3, "w", encoding="utf-8") as f:
        f.write("actor\tlabel\trole\tname\tsig\tw\th\tformat\tcopies\texample\n")
        for a in actors:
            for role in ("skin", "face"):
                for name, sigs in sorted(a[role + "s"].items()):
                    for sig, v in sorted(sigs.items(),
                                         key=lambda kv: -len(kv[1]["where"])):
                        f.write("\t".join(str(x) for x in [
                            a["id"], a["label"], role, name, sig, v["w"], v["h"],
                            v["fmt"], len(v["where"]), v["where"][0]]) + "\n")
    p4 = os.path.join(outdir, "actor_motions.tsv")
    with open(p4, "w", encoding="utf-8") as f:
        f.write("actor\tlabel\tmotion\tcopies\texample\n")
        for a in actors:
            for sig, wh in a["motions"].items():
                f.write("\t".join(str(x) for x in [
                    a["id"], a["label"], sig, len(wh), wh[0]]) + "\n")
    return p1, p2, p3, p4


def load(path=CACHE):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["containers"]


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "build"
    if cmd == "scan":
        scan()
    elif cmd == "build":
        actors = build(load())
        for p in write_tsv(actors):
            print(p)
        chars = [a for a in actors if a["class"] == "character"]
        print(f"{len(actors)} actors, {len(chars)} characters, "
              f"{sum(len(a['containers']) for a in actors)} copies collapsed")
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
