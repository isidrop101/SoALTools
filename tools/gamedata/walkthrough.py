#!/usr/bin/env python3
"""walkthrough: the story as flags -- checkpoint to checkpoint, only what changes the world (story, places,
world map, NPC / area progress), never characters, inventory, chests or collectibles.

    python3 tools/gamedata/walkthrough.py            # print it: each checkpoint's state size, each segment's changes

tables/walkthrough.json was read from saves made along one route through the start of the game; the script that made it
is not in this repository.  It holds ids only (the names are looked up live from names/flags.tsv):
  * per checkpoint: every world flag set (below) and every story event byte's value -- the state to copy;
    the party there (read-only information: party membership is character state, applied by the editor's
    party controls or a story preset, not here);
  * per segment (checkpoint -> next): the net change in world flags / story bytes -- a cutscene bit set and
    cleared inside the segment is not in it -- each with what was happening when it took its final value.

World flags = names/flag_blocks.tsv groups story / places / world / system / unknown / unused, minus the cutscene
bracket (1024 1087 1094) and the party bits 1026-1037.  Left out on purpose: scratch (wiped per map), minimap,
chests, collectibles (crew, discoveries, chams, moonfish), the world-map exploration grid -- the save editor's own
tabs handle those.  Story event bytes = flags.tsv category `story`, plus every event byte without a row (shown as
unclassified until named).

What it does not prove: a segment's flags are the ones this route set; another route through the same segment
(different side trips, the other dialogue answer) can set more or fewer.  `system`/`unknown` blocks may hold
bits that are not story at all.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import saveedit_map as M  # noqa: E402
import paths  # noqa: E402

WORLD_BLOCKS = ("story", "places", "world", "system", "unknown", "unused")
SCENE_BITS = {1024, 1087, 1094}          # cutscene bracket: never carried into another save
PARTY_BITS = set(range(1026, 1038))
SKIP_EVENTS = {0x02C, 0x032}             # place of the last save screen, save flags: written by saving itself


def block_of(i):
    for b in M.FLAG_BLOCKS:
        if int(b["lo"]) <= i <= int(b["hi"]):
            return b
    return None


def block_group(i):
    b = block_of(i)
    return b["group"] if b else "unknown"


def is_world_flag(i):
    return block_group(i) in WORLD_BLOCKS and i not in SCENE_BITS and i not in PARTY_BITS


def story_events():
    """Event offsets the walkthrough carries: category story, or no flags.tsv row at all."""
    out = []
    for o in range(M.EVENTS_SIZE):
        info = M.EVENT_INFO.get(o)
        if o in SKIP_EVENTS:
            continue
        if info is None or info.get("category") == "story":
            out.append(o)
    return out


def load(path=None):
    with open(path or paths.table("walkthrough.json"), encoding="utf-8") as f:
        return json.load(f)


def apply_assigns(cp, target):
    """KEY=VALUE edits that give `target` checkpoint `cp`'s world state: every world flag set / cleared to match,
    every carried story event byte set; everything else (characters, items, chests, collectibles) untouched."""
    want = set(cp["flags"])
    have = target.flags_set()
    out = []
    for i in sorted(want ^ {i for i in have if is_world_flag(i)}):
        out.append("flag.%d=%d" % (i, int(i in want)))
    ev = {int(k, 16): v for k, v in cp["events"].items()}
    for o in story_events():
        v = ev.get(o, 0)
        if target.p[M.EVENTS_OFF + o] != v:
            out.append("event.0x%03X=%d" % (o, v))
    return out


def main():
    w = load()
    cps = {c["id"]: c for c in w["checkpoints"]}
    first = w["checkpoints"][0]
    print("== %s: %s -- %d world flags" % (first["id"], first["title"], len(first["flags"])))
    for sg in w["segments"]:
        print("   %d changes:" % len(sg["changes"]))
        for c in sg["changes"]:
            if c["kind"] == "flag":
                print("     %s flag %-5d %-60s  (%s)" % ("+" if c["on"] else "-", c["id"], M.flag_label(c["id"])[:60], c["step_note"]))
            else:
                print("       event 0x%03X %d -> %d  %-50s  (%s)" % (c["id"], c["from"], c["to"], M.event_label(c["id"])[:50], c["step_note"]))
        c = cps[sg["to"]]
        print("== %s: %s -- %d world flags" % (c["id"], c["title"], len(c["flags"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
