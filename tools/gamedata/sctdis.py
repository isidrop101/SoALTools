#!/usr/bin/env python3
"""Field-script disassembler: every `field/me*.sct` decoded instruction by instruction, with control flow,
path conditions, flag/event reads and writes, and how the engine starts each label.

    tools/gamedata/sctdis.py me101b             # readable listing (dialogue inline: read from your disc mirror)
    tools/gamedata/sctdis.py me101b --label loop # one label
    tools/gamedata/sctdis.py --check            # decode all 258 scripts, validate, print coverage (exit 1 on errors)
    tools/gamedata/sctdis.py flag 1553          # every read/write site of flag 1553: label, trigger, condition
    tools/gamedata/sctdis.py event 0x05         # the same for an event byte
    tools/gamedata/sctdis.py ops                # the operand-layout table (opcode, name, spec, handler file)

API (the viewer server calls these; parsed scripts are cached in memory):
    load(name)              -> {file, area, debug, labels:[{name, offset, trigger, callers, insns:[...]}],
                                chains, stats}; insn = {off, op, name, text, reads, writes, cond, prints, ...}
    flag_sites(kind, id)    -> [{file, label, trigger, off, op, name, action, cond, text}] across all scripts
    check()                 -> the --check validation result (dict)

The VM (src/game/script/) as this tool models it -- every rule below is cited to the C in LAYOUT
below:

  * file   : u32 label count at +8; labels at +0xC, 20 bytes each `{u32 off; char name[16]}` (off is CODE-relative,
             low 2 bits are flags, ScptFindLabel masks them); code = everything after the table (scptLoad,
             scpt_flow.c; ScptFindLabel, include/game/script/scpt_task.h).  Offsets printed here are FILE offsets.
  * insn   : `[0xD] op operands...`, u32 big-endian.  0xD is the chain prefix (run the next record in the same
             tick, scptOpExec, scpt_vm.c); an opcode word > 0x10000 is a little-endian leftover the VM
             byte-swaps in place before dispatching (stwbrx), and so does this decoder.
  * expr   : scptAnarize (scpt_flow.c): a first word 0x7F7FFFFF / 0x00800000 / 0x7FFFFFFF / 0x7FFFFFFE is a
             one-word "omitted" operand, else RPN tokens up to the terminator 0x1D.  The arg helpers (ScptArgInt,
             scptArg ...) all test the same FLT_MAX sentinel first, so they consume exactly what
             scptAnarize does: every one of them is an `E` operand here.
  * flow   : 0 If `0 E size` (size measured from the size word, the block skipped when E == 0.0); 10 Goto `10 off`;
             11 GOSUB `11 off` (returns to the word after off); 12 RET; 3 Switch `3 E n {case off}*n` (case
             0xFFFFFFFF = default); 9 SkipBlock skips to the next 0x1D word -- `9 E 1D` is a no-op that heads every
             message block (the text follows it) and every M%05d event label (its E = the enable condition that
             scptEventEnabled evaluates).

What it does not prove:
  * a write whose number is computed from VM variables or from actor placement data (GetHakken's discovery
    index) is reported with id None and the operand text;
  * TREASURE (154) is resolved through the area's placement files (mldarea.chest_flags): the operand is the placed
    object's objId, the game sets flag 0x800 + that record's params[8] (scptTREASURE, scpteve.c).  Resolved when
    the script's own area file (or, failing that, one of its variant files) has a record with that objId; else
    id None with detail "unresolved: ...".  Needs the disc extract (without it every TREASURE write is None);
    the record's name is not checked and a variant map that put a different chest under the same objId would
    list every flag.  TreasureFlag (244) is the second operand (unused on the disc);
  * handler-internal effects through callees are listed only where traced (party/crew/chest/cham flags);
  * path conditions are the If/Switch regions of the instruction's own label -- a label reached by GOSUB/Goto
    from a gated site inherits that gate at run time, which `callers` shows but `cond` does not include;
  * triggers: init / loop / M%05d / the six sonar labels are proven from the C; which actor or zone carries a
    given M%05d number lives in placement data the tool does not read (the range tells the kind).
Game text is never written to the repo: listings print dialogue from the disc mirror only.
"""
import argparse
import bisect
import collections
import functools
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz  # noqa: E402
import disc  # noqa: E402
import paths  # noqa: E402

ROOT = os.path.abspath(__file__)
while not os.path.exists(os.path.join(ROOT, "viewer", "serve.py")):
    ROOT = os.path.dirname(ROOT)
FIELD = os.path.join(aklz.DEFAULT_ROOT, "decomp", "field")
OPCODES = os.path.join(ROOT, "tables", "script_opcodes.tsv")
N_OPS = 266
END = 0x1D
CHAIN = 0xD
OMIT_WORDS = (0x7F7FFFFF, 0x00800000)            # scptAnarize: returned as-is (FLT_MAX / FLT_MIN), one word
OMIT_INTS = (0x7FFFFFFF, 0x7FFFFFFE)             # scptAnarize: returns FLT_MAX, one word
N_FLAGS = 0xD58 * 8
N_EVENTS = 0x120
FILE_RE = re.compile(r"^me(\d{3})([a-z])\.sct$", re.I)

# --------------------------------------------------------------------------- #
# The operand-layout table.  One row per handler; spec tokens:
#   E  one expression (scptAnarize or an arg helper)     X  an expression whose token scan starts at the opcode
#   W  a raw word                                        C  a count word (the next [...] repeats that many times)
#   R  a relative pointer: word address + s32 (text block or pool name)
#   M  a relative pointer: word address + (u32 & ~3)    (PRINTMES / SELECTCHOSE / PrintFameList text blocks)
#   B  If size / GOSUB offset (word address + (u32 & ~3)) G  Goto offset (same, after the LE repair)
#   [..] repeated C times            !  the handler never advances pc (a stub; the VM would stall on it)
# special handlers: SWITCH (3), SKIP (9), DELAY (129), CL (42/118/119: E C[E], count 0x10000 = broadcast)
# Every row was read off the handler's `flags & 1` path (the only one that moves pc; wait phases `flags & 2`
# never touch it).  File = src/game/script/<file> in SoALDecomp.
# --------------------------------------------------------------------------- #
_S = "scpt_flow.c"
LAYOUT = {
    0: ("EB", _S, "If: E then size; false -> skip to size word + size"),
    1: ("!", _S, "STUB"), 2: ("!", _S, "STUB"), 4: ("!", _S, "STUB"), 8: ("!", _S, "STUB"),
    13: ("!", _S, "STUB (0xD is consumed as the chain prefix by scptOpExec before dispatch)"),
    14: ("!", _S, "STUB"), 182: ("!", _S, "STUB"), 189: ("!", _S, "STUB"), 200: ("!", _S, "STUB"),
    3: ("SWITCH", _S, "E n {case off}*n, off from its own word, case 0xFFFFFFFF = default"),
    5: ("E", _S, "SetBVar: one assign expression `ev[n] <value> = 1D`, writes event byte n"),
    6: ("E", _S, "SetIVar: `iv[n] <value> =`"),
    7: ("E", _S, "SetFVar: `fv[n] <value> =`"),
    9: ("SKIP", _S, "SkipBlock: scan to the next 0x1D word"),
    10: ("G", "scpt_flow.c", "Goto (offset byte-swapped in place when 0x10000 < v < 0xFFFF0000)"),
    11: ("B", "scpt_flow.c", "GOSUB: push pc+8, jump"),
    12: ("", "scpt_flow.c", "Return: pop, or end the script at depth 0"),
    15: ("", "scpt_flow.c", "Yield: pc+4, clears the chain bit"),
    16: ("E", "scpt_flow.c", "Wait frames"),
    17: ("E", "scpt_flow.c", "FlagSet"), 18: ("E", "scpt_flow.c", "FlagClr"),
    19: ("E", "scpt_flow.c", "FlagRev"),
    20: ("E", "scpt_flow.c", "AddItem"), 21: ("E", "scpt_flow.c", "DelItem"),
    22: ("!", "scpt_flow.c", "returns 1, pc untouched"),
    23: ("R", "scpt_op_main.c", "ObjLoad: pool .mld name"),
    24: ("R", "scpt_op_main.c", "PRINT: text"),
    25: ("ER", "scpt_op_main.c", "SELECT1: n, text"),
    26: ("E", "scpt_op_main.c", "Enter: object id"),
    27: ("E", "scpt_op_main.c", "LetsTalk: object id"),
    28: ("EEEE", "scpt_op_move.c", ""), 29: ("EEEE", "scpt_op_move.c", ""),
    30: ("EE", "scpt_op_main.c", ""), 31: ("E" * 8, "scpt_op_main.c", ""),
    32: ("E" * 8, "scpt_op_main.c", ""),
    33: ("C[EEEEEEE]", "scpt_op_main.c", "MVCB2: n keys {pos xyz, at xyz, frames}"),
    34: ("EC[EEEEEEEEE]", "scpt_op_move.c", ""), 35: ("EC[EEEEEEEEE]", "scpt_op_move.c", ""),
    36: ("E" * 8, "scpt_op_move.c", ""), 37: ("E" * 8, "scpt_op_move.c", ""),
    38: ("EEEEE", "scpt_op_main.c", ""), 39: ("EE", "scpt_op_main.c", ""),
    40: ("EEE", "scpt_op_main.c", "CamEntity (sets gGameFlags word 0x22 bit 1)"),
    41: ("E", "scpt_op_main.c", ""),
    42: ("CL", "scpt_op_main.c", "Cl: E C[E]; count 0x10000 = all objects, pc NOT advanced"),
    43: ("R", "scpt_op_main.c", "Warp: pool me*.sct name (fldWarpToNoRestore)"),
    44: ("!", "scpt_op_main.c", "Halt: returns 1, pc untouched"),
    45: ("", "scpt_op_main.c", ""), 46: ("EEEE", "scpt_op_main.c", ""),
    47: ("EEEE", "scpt_op_main.c", ""), 48: ("E", "scpt_op_main.c", ""),
    49: ("E", "scpt_op_main.c", ""), 50: ("E" * 6, "scpt_op_main.c", ""),
    51: ("EEEE", "scpt_op_move.c", ""), 52: ("E" * 6, "scpt_op_main.c", ""),
    53: ("E" * 20, "scpt_op_move.c", ""), 54: ("ER", "scpt_op_move.c", "SeqBankLoad: key, pool name"),
    55: ("EEE", "scpt_op_move.c", ""), 56: ("E", "scpt_op_move.c", ""),
    57: ("!", "scpt_op_main.c", "InsBg: empty"), 58: ("!", "scpt_op_main.c", "DellBg: empty"),
    59: ("E", "scpt_op_main.c", ""), 60: ("E", "scpt_op_main.c", ""),
    61: ("EEE", "scpt_op_main.c", ""), 62: ("EE", "scpt_op_main.c", ""),
    63: ("EE", "scpt_op_main.c", ""), 64: ("E", "scpt_op_main.c", ""),
    65: ("E", "scpt_op_main.c", ""), 66: ("EEE", "scpt_op_move.c", ""),
    67: ("!", "scpt_op_main.c", "Kill: empty"), 68: ("", "scpt_op_main.c", ""),
    69: ("R", "scpt_op_move.c", "SndBankLoad: pool name"),
    70: ("EEEE", "scpt_op_main.c", ""), 71: ("EEEE", "scpt_op_main.c", ""),
    72: ("E" * 9, "scpt_op_main.c", ""), 73: ("E" * 10, "scpt_op_main.c", ""),
    74: ("E" * 7, "scpt_op_main.c", ""), 75: ("E" * 12, "scpt_op_main.c", ""),
    76: ("E", "scpt_op_main.c", "CamRelease (clears gGameFlags word 0x22 bit 1)"),
    77: ("EEEEE", "scpt_op_main.c", ""), 78: ("EEEE", "scpt_op_move.c", ""),
    79: ("E" * 7, "scpt_op_main.c", ""), 80: ("", "scpt_op_main.c", ""),
    81: ("E" * 9, "scpt_op_main.c", ""), 82: ("EEEE", "scpt_op_main.c", ""),
    83: ("E" * 7, "scpt_op_main.c", ""), 84: ("E" * 10, "scpt_op_main.c", ""),
    85: ("EC[E]", "scpteve.c", ""), 86: ("EC[E]", "scpteve.c", ""),
    87: ("EC[E]", "scpteve.c", ""), 88: ("EC[E]", "scpteve.c", ""),
    89: ("EC[EEEEEEEEE]", "scpt_op_move.c", ""), 90: ("EC[EEEEEEEEE]", "scpt_op_move.c", ""),
    91: ("EE", "scpteve.c", ""), 92: ("E", "scpt_op_main.c", ""),
    93: ("E", "scpt_op_main.c", ""), 94: ("E", "scpt_op_main.c", ""),
    95: ("E" * 7, "scpt_op_main.c", ""), 96: ("E" * 7, "scpt_op_main.c", ""),
    97: ("EEE", "scpt_op_main.c", ""), 98: ("C[E]", "scpt_op_main.c", ""),
    99: ("C[E]", "scpt_op_main.c", ""), 100: ("EE", "scpt_op_main.c", ""),
    101: ("E", "scpt_op_move.c", ""), 102: ("E", "scpt_op_move.c", ""),
    103: ("", "scpt_op_move.c", ""), 104: ("EEE", "scpt_op_move.c", ""),
    105: ("E", "scpt_op_move.c", ""), 106: ("E" * 9, "scpt_op_move.c", ""),
    107: ("EE", "scpt_op_move.c", ""), 108: ("EC[EEEEEEEEE]", "scpt_op_move.c", ""),
    109: ("E" * 9, "scpt_op_main.c", ""), 110: ("R", "scpt_op_main.c", "ObjUnload: pool name"),
    111: ("EE", "scpt_op_main.c", ""), 112: ("EEEE", "scpt_op_main.c", "EncountForce"),
    113: ("R", "scpt_op_main.c", "ObjLoadWait: pool name"), 114: ("EE", "scpt_op_main.c", ""),
    115: ("", "scpt_op_main.c", ""), 116: ("E" * 7, "scpt_op_move.c", ""),
    117: ("EE", "scpt_op_main.c", ""),
    118: ("CL", "scpt_op_main.c", "Fin: as Cl"), 119: ("CL", "scpt_op_main.c", "ClF: as Cl"),
    120: ("E" * 7, "scpt_op_move.c", ""), 121: ("C[EEEEEEE]", "scpt_op_main.c", "MVCA"),
    122: ("XEEEE", "scpt_op_main.c", "CamAutoYaw: cur = pc (no +4): the 1st scan starts at the opcode"),
    123: ("EE", "scpt_op_main.c", "TrackUp: frames 0/1 return before pc is stored"),
    124: ("EE", "scpt_op_main.c", ""), 125: ("", "scpt_op_main.c", ""),
    126: ("C[E]", "scpt_op_main.c", ""), 127: ("C[E]", "scpt_op_main.c", ""),
    128: ("E" * 6, "scpt_op_move.c", ""),
    129: ("DELAY", "scpt_flow.c", "WWW: frames E, byte count W, then that many bytes = one record run "
                                       "later from the delay table (scptDelayAdd, scpt_vm.c)"),
    130: ("EC[EEEEEEE]", "scpt_op_move.c", ""), 131: ("C[EEEE]", "scpt_op_main.c", ""),
    132: ("C[EEEEEEE]", "scpt_op_main.c", ""),
    133: ("CE[EEEEEEEEE]", "scpt_op_main.c", "count word BEFORE the light index"),
    134: ("E" * 7, "scpt_op_main.c", ""),
    135: ("EC[E]", "scpt_op_main.c", "a missing entity stores pc mid-list (runtime only)"),
    136: ("E" * 5, "scpt_op_main.c", ""), 137: ("E", "scpt_op_main.c", ""),
    138: ("", "scpt_op_main.c", ""), 139: ("C[EEEEEEE]", "scpt_op_main.c", "MVCALP"),
    140: ("E", "scpt_op_main.c", ""), 141: ("E", "scpt_op_main.c", ""),
    142: ("E" * 5, "scpt_op_main.c", ""), 143: ("!", "scpt_op_main.c", "empty"),
    144: ("ME", "scpt_op_main.c", "PRINTMES: text block (masked), E"),
    145: ("E", "scpt_op_main.c", ""), 146: ("E", "scpt_op_main.c", ""),
    147: ("E" * 10, "scpt_op_move.c", ""), 148: ("C[EEEEEEEEE]", "scpt_op_main.c", ""),
    149: ("E", "scpt_op_main.c", ""), 150: ("E", "scpt_op_main.c", ""),
    151: ("EE", "scpt_op_main.c", ""), 152: ("C[E]", "scpteve.c", ""),
    153: ("C[EEE]", "scpt_op_main.c", ""),
    154: ("E", "scpteve.c", "TREASURE: actor id; sets flag 0x800+chest kind, GOSUBs a DOL script"),
    155: ("EME", "scpt_op_main.c", "SELECTCHOSE: E, text block (masked), E"),
    156: ("", "scpt_op_main.c", ""), 157: ("E", "scpt_op_main.c", "PartyJoin"),
    158: ("E", "scpt_op_main.c", "PartyLeaveNoReturn"),
    159: ("C[EEEEEEEE]", "scpt_op_main.c", "MVCA3"), 160: ("E" * 7, "scpt_op_main.c", ""),
    161: ("EC[EEEEEEEEE]", "scpt_op_move.c", ""),
    162: ("X", "scpt_op_main.c", "CamRail: cur = pc (no +4)"),
    163: ("XEEEEEEEE", "scpt_op_main.c", "CamFraming: cur = pc (no +4)"),
    164: ("EE", "scpt_op_main.c", ""), 165: ("E" * 19, "scpt_op_shipbattle.c", ""),
    166: ("EE", "scpt_op_shipbattle.c", ""), 167: ("", "scpt_op_shipbattle.c", ""),
    168: ("E", "scpt_op_main.c", ""), 169: ("EEEE", "scpt_op_main.c", ""),
    170: ("", "scpt_op_shipbattle.c", ""), 171: ("", "scpt_op_shipbattle.c", ""),
    172: ("E", "scpt_op_shipbattle.c", ""), 173: ("E", "scpt_op_shipbattle.c", ""),
    174: ("E", "scpt_op_shipbattle.c", ""), 175: ("EE", "rdt_scriptact.c", ""),
    176: ("E" * 6, "scpt_op_main.c", ""),
    177: ("E" * 13, "scpteve.c", "GetHakken: discovery; sets discovery flags (computed)"),
    178: ("E" * 8, "scpt_op_main.c", ""), 179: ("EEEE", "scpt_op_main.c", ""),
    180: ("E", "scpt_op_main.c", ""), 181: ("E", "scpt_op_main.c", ""),
    183: ("E", "scpt_op_main.c", ""), 184: ("EE", "scpt_op_main.c", ""),
    185: ("E", "scpteve.c", ""), 186: ("E", "scpteve.c", ""),
    187: ("E", "scpteve.c", ""), 188: ("E", "scpteve.c", ""),
    190: ("EEE", "scpt_op_main.c", ""), 191: ("E", "scpt_op_shipbattle.c", ""),
    192: ("E", "scpt_op_shipbattle.c", ""), 193: ("E", "scpt_op_shipbattle.c", ""),
    194: ("EE", "scpt_op_shipbattle.c", ""), 195: ("EE", "scpt_op_main.c", ""),
    196: ("", "scpt_op_main.c", ""), 197: ("EE", "scpt_op_shipbattle.c", ""),
    198: ("EE", "scpt_op_main.c", ""), 199: ("E", "scpt_op_main.c", ""),
    201: ("", "scpt_op_main.c", ""), 202: ("", "scpt_op_main.c", ""),
    203: ("E", "scpt_op_move.c", ""), 204: ("EE", "scpt_op_shipbattle.c", ""),
    205: ("E", "scpt_op_shipbattle.c", ""), 206: ("", "scpt_op_shipbattle.c", ""),
    207: ("EEE", "scpteve.c", ""), 208: ("", "scpt_op_shipbattle.c", ""),
    209: ("", "scpt_op_shipbattle.c", ""), 210: ("R", "scpt_op_shipbattle.c", "SbWarpEnter: pool name"),
    211: ("", "scpt_op_shipbattle.c", ""), 212: ("E" * 5, "scpt_op_shipbattle.c", ""),
    213: ("E" * 17, "scpt_op_shipbattle.c", "id + 8 x {a, b}"),
    214: ("R", "scpt_op_main.c", "WarpReset: pool me*.sct name"),
    215: ("ER", "scpt_op_main.c", "StreamPlay: E, pool .p04 name"), 216: ("E", "scpt_op_main.c", ""),
    217: ("E", "scpteve.c", ""), 218: ("E", "scpteve.c", "CrewJoin"),
    219: ("E", "scpt_op_main.c", ""), 220: ("E" * 9, "scpt_op_main.c", ""),
    221: ("EE", "scpt_op_main.c", ""), 222: ("E", "scpteve.c", ""),
    223: ("E" * 25, "scpt_op_shipbattle.c", ""), 224: ("E" * 25, "scpt_op_shipbattle.c", ""),
    225: ("E" * 7, "scpt_op_shipbattle.c", ""), 226: ("EE", "scpt_op_shipbattle.c", ""),
    227: ("E", "scpt_op_main.c", "PartyLeave"), 228: ("", "scpt_op_main.c", ""),
    229: ("", "scpt_op_main.c", ""), 230: ("E" * 7, "scpt_op_main.c", ""),
    231: ("E", "scpt_op_main.c", ""), 232: ("E" * 14, "scpt_op_shipbattle.c", ""),
    233: ("EE", "scpteve.c", "ChamGet: kind, n -> sets flag 0xA00+n, GOSUBs a DOL script"),
    234: ("", "scpt_op_main.c", ""), 235: ("E", "scpteve.c", ""),
    236: ("E" * 6, "scpteve.c", ""), 237: ("", "scpt_op_main.c", ""),
    238: ("EEE", "scpt_op_main.c", ""), 239: ("E", "scpt_op_main.c", ""),
    240: ("E" * 6, "scpt_op_move.c", ""), 241: ("", "scpt_op_move.c", ""),
    242: ("EEE", "scpt_op_main.c", "SkillToFlag: who, skill, flag -> sets / clears flag"),
    243: ("E" * 10, "scpt_op_move.c", ""),
    244: ("EE", "scpteve.c", "TreasureFlag: item, flag -> sets flag, GOSUBs a DOL script"),
    245: ("C[E]", "scpt_op_main.c", ""), 246: ("C[E]", "scpt_op_main.c", ""),
    247: ("", "scpt_op_move.c", ""), 248: ("R", "scpt_op_move.c", "SndBankLoadPost: pool name"),
    249: ("EE", "scpt_op_main.c", ""), 250: ("R", "scpt_op_move.c", "SndBankLoadWait: pool name"),
    251: ("EE", "scpt_op_main.c", ""), 252: ("EE", "scpt_op_main.c", ""),
    253: ("EEE", "scpt_op_main.c", ""), 254: ("", "scpt_op_shipbattle.c", ""),
    255: ("", "scpt_op_shipbattle.c", ""), 256: ("E", "scpt_op_main.c", ""),
    257: ("R", "scpt_op_shipbattle.c", "SbWarpTo: pool name"), 258: ("C[E]", "scpt_op_main.c", ""),
    259: ("E", "scpteve.c", ""), 260: ("", "scpt_op_main.c", ""),
    261: ("", "scpteve.c", "SENNIN: pc+4; scptSenninCaption reads the save, not the stream"),
    262: ("E" * 5, "scpt_op_main.c", ""), 263: ("C[E]", "scpt_op_shipbattle.c", ""),
    264: ("E" * 8, "scpt_op_move.c", ""), 265: ("EM", "scpteve.c", "PrintFameList: E, text block"),
}
assert sorted(LAYOUT) == list(range(N_OPS)), sorted(set(range(N_OPS)) - set(LAYOUT))

OP_IF, OP_SWITCH, OP_SETBVAR, OP_SETIVAR, OP_SETFVAR, OP_SKIP, OP_GOTO, OP_GOSUB, OP_RET = 0, 3, 5, 6, 7, 9, 10, 11, 12
OP_FLAGSET, OP_FLAGCLR, OP_FLAGREV = 17, 18, 19
PRINT_OPS = {24, 25, 144, 155, 265}
POOL_OPS = {23, 43, 54, 69, 110, 113, 210, 214, 215, 248, 250, 257}
WARP_OPS = {43, 214}

# Writes that live in the handler (or a traced callee), not in an expression: op -> (operand index, base, action,
# cite).  The flag number is `base + value of operand[index]`; index None = not resolvable from the stream.
HANDLER_WRITES = {
    154: (None, 0x800, "set", "scptTREASURE: flag 0x800 + the placed object's chest kind (params[8], "
                              "mldarea.chest_flags)"),
    233: (1, 0xA00, "set", "scptChamGet: flag 0xA00 + operand 2, only when not already set"),
    242: (2, 0, "set/clear", "scptSkillToFlag: set when the character has the skill, else clear"),
    244: (1, 0, "set", "scptTreasureFlag: set when not already set and the item fits"),
    157: (0, 0x408, "set", "fldPartyJoin (fld_state.c): 0x408+slot in party, 0x402+slot met"),
    227: (0, 0x408, "clear", "fldPartyLeave (fld_state.c): clears 0x408+slot, sets 0x402+slot"),
    158: (0, 0x408, "clear", "fldPartyLeaveNoReturn (fld_state.c): clears 0x408+slot, sets 0x402+slot"),
    218: (0, 0x40F, "set", "crewJoin (crew_flags.c): flag 0x40F + crew id"),
    40: ("const", 0x22 * 32 + 1, "set", "scptCamEntity: gGameFlags word 0x22 |= 2 (camera-busy bit)"),
    76: ("const", 0x22 * 32 + 1, "clear", "scptCamRelease: gGameFlags word 0x22 &= ~2 (wait phase)"),
    177: (None, 0xB54, "set", "scptGetHakken: discovery flags 0xB54 + index (0xBAE + index when found late, "
                              "collectibles.py); word 0x22 bit 15 set during, cleared at the end"),
}
EXTRA_WRITES = {157: (0, 0x402, "set"), 227: (0, 0x402, "set"), 158: (0, 0x402, "set")}

OPS_TXT = {0: "<", 1: "<=", 2: ">", 3: ">=", 4: "==", 5: "!=", 6: "&", 7: "|", 8: "&&", 9: "||", 10: "=",
           11: "*", 12: "/", 13: "%", 14: "+", 15: "-", 16: "&", 17: "|", 18: "*", 19: "/", 20: "%", 21: "+", 22: "-"}
PREC = {8: 1, 9: 0, 10: -1}


def bswap(v):
    return struct.unpack("<I", struct.pack(">I", v))[0]


def s32(v):
    return v - (1 << 32) if v & 0x80000000 else v


def f32(w):
    return struct.unpack(">f", struct.pack(">I", w))[0]


@functools.lru_cache(maxsize=1)
def op_names():
    names = {}
    try:
        with open(OPCODES, encoding="utf-8") as f:
            next(f)
            for line in f:
                c = line.rstrip("\n").split("\t")
                names[int(c[0])] = c[3]
    except OSError:
        pass
    return names


def op_name(op):
    return op_names().get(op, "op%d" % op)


# --------------------------------------------------------------------------- #
# expressions
# --------------------------------------------------------------------------- #

class Expr:
    """One scptAnarize operand: toks = [(kind, value, word index)], kinds const/flag/event/fvar/ivar/op/junk/omit."""
    __slots__ = ("start", "end", "toks", "ok")

    def __init__(self, start, end, toks, ok):
        self.start, self.end, self.toks, self.ok = start, end, toks, ok

    def fetches(self, skip_first=False):
        out = []
        for i, (k, v, _) in enumerate(self.toks):
            if k in ("flag", "event") and not (skip_first and i == 0):
                out.append((k, v))
        return out

    def const(self):
        """The value when the expression is one integral constant, else None."""
        if len(self.toks) == 1 and self.toks[0][0] == "const":
            v = self.toks[0][1]
            if v == int(v):
                return int(v)
        return None

    def omitted(self):
        return len(self.toks) == 1 and self.toks[0][0] == "omit"

    def text(self):
        return render(self.toks)


def parse_expr(w, i, hi, at_op=False):
    """scptAnarize at word i (exactly the VM's consumption).  -> Expr, or raises Desync."""
    if i >= hi:
        raise Desync("expression runs past the code end", i)
    t = w[i]
    if not at_op and (t in OMIT_WORDS or t in OMIT_INTS):
        return Expr(i, i + 1, [("omit", t, i)], True)
    toks, depth, ok, j = [], 0, True, i
    while j < hi and w[j] != END:
        t = w[j]
        if t <= 0x16:
            if t == 10:
                ok &= depth >= 2
            else:
                ok &= depth >= 2
                depth -= 1
            toks.append(("op", t, j))
        elif t >= 0x50000000:
            toks.append(("ivar", t & 0xFFFFFF, j)); depth += 1
        elif t >= 0x40000000:
            toks.append(("fvar", t & 0xFFFFFF, j)); depth += 1
        elif t >= 0x20000000:
            toks.append(("flag", t & 0xFFFFFF, j)); depth += 1
            ok &= (t & 0xFFFFFF) < N_FLAGS
        elif t >= 0x10000000:
            toks.append(("event", t & 0xFFFFFF, j)); depth += 1
            ok &= (t & 0xFFFFFF) < N_EVENTS
        elif t >= 0x08000000:
            v = (t >> 8) & 0xFFFF
            toks.append(("const", (v - 0x10000 if v & 0x8000 else v) + (t & 0xFF) / 255.0, j)); depth += 1
        elif t >= 0x04000000:
            j += 1
            if j >= hi:
                raise Desync("f32 constant runs past the code end", i)
            toks.append(("const", f32(w[j]), j - 1)); depth += 1
        else:
            if not (at_op and j == i):
                toks.append(("junk", t, j))     # the VM ignores it (no push, no pop)
                ok = False
        j += 1
    if j >= hi:
        raise Desync("expression has no 0x1D terminator", i)
    ok &= depth == 1 or (depth == 2 and toks and toks[-1][:2] == ("op", 10)) or (at_op and depth == 1)
    return Expr(i, j + 1, toks, ok)


def _tok_text(k, v):
    if k == "const":
        return ("%d" % v) if v == int(v) else ("%g" % v)
    if k == "flag":
        return "flag[%d]" % v
    if k == "event":
        return "ev[0x%02X]" % v
    if k in ("fvar", "ivar"):
        return "%sv%d" % (k[0], v)
    if k == "omit":
        return "-"
    return "?0x%X" % v


def render(toks):
    """infix; falls back to RPN when the stack does not reduce."""
    st = []
    try:
        for k, v, _ in toks:
            if k == "junk":
                continue
            if k != "op":
                st.append((_tok_text(k, v), 9))
                continue
            (b, pb), (a, pa) = st.pop(), st.pop()
            p = PREC.get(v, 5 if v <= 5 else 7)
            if v == 10:      # assign keeps the depth: `lhs = rhs` and the lhs stays
                st.append((a, pa)); st.append(("%s = %s" % (a, b), p)); continue
            wa = "(%s)" % a if pa < p else a
            wb = "(%s)" % b if pb <= p and v not in (8, 9) or pb < p else b
            st.append(("%s %s %s" % (wa, OPS_TXT[v], wb), p))
        if not st:
            return "<empty>"
        return st[-1][0]
    except IndexError:
        return " ".join(OPS_TXT.get(v, "?") if k == "op" else _tok_text(k, v) for k, v, _ in toks)


# --------------------------------------------------------------------------- #
# script file
# --------------------------------------------------------------------------- #

class Desync(Exception):
    def __init__(self, msg, word):
        Exception.__init__(self, msg)
        self.word = word


WESTERN = paths.VERSION == paths.EUROPE
TEXT_LEAD = set(range(0x20, 0x7F)) | {0x7F} | set(range(0x81, 0xA0)) | set(range(0xA1, 0xE0)) | set(range(0xE0, 0xFD))


def str_end(buf, i, lim):
    """End (4-aligned, after the NUL padding) of a Shift-JIS/ASCII string at byte i, or 0
    (at least 2 characters, so a little-endian opcode word `2A 00 00 00` is not a string)."""
    j = i
    if j >= lim or buf[j] not in TEXT_LEAD:
        return 0
    while j < lim and buf[j] != 0:
        c = buf[j]
        if WESTERN and c >= 0x80:       # European version: one byte a character
            j += 1
            continue
        if 0x81 <= c <= 0x9F or 0xE0 <= c <= 0xFC:
            if j + 1 < lim and 0x40 <= buf[j + 1] <= 0xFC and buf[j + 1] != 0x7F:
                j += 2
                continue
            return 0
        if 0x20 <= c <= 0x7F or 0xA1 <= c <= 0xDF or c in (0x0A, 0x0D, 0x09):
            j += 1
            continue
        return 0
    if j >= lim or j - i < 2:
        return 0
    e = (j + 4) & ~3
    if e > lim or any(buf[k] for k in range(j, e)):
        return 0
    return e


class Insn:
    __slots__ = ("off", "word", "op", "chain", "le", "args", "end", "targets", "kind", "texts", "pool", "sub",
                 "note", "label")

    def __init__(self, word, op):
        self.word, self.op = word, op
        self.off = word * 4
        self.chain = self.le = False
        self.args = []          # [("E", Expr) | ("W", int) | ("R", target byte off) | ("C", n) | ...]
        self.targets = []       # [(kind, byte offset)] kind: if/goto/gosub/case/default
        self.kind = "op"        # op / text / skip
        self.texts = []         # text block: [(offset, end)]
        self.pool = None        # pool name for POOL_OPS
        self.sub = None         # DELAY: the embedded Insn
        self.note = ""
        self.label = ""


def _rec_ok(ins, lo=None, hi=None):
    """a record decoded cleanly: every expression is stack-valid with no ignored tokens, no stub opcode, every
    branch target inside the code."""
    if LAYOUT[ins.op][0] == "!":
        return False
    if lo is not None and any(not (lo <= t <= hi) for _, t, _ in ins.targets):
        return False
    for a in ins.args:
        if a[0] == "E" and not a[1].ok:
            return False
    return ins.sub is None or _rec_ok(ins.sub)


class Script:
    """One .sct: header, labels, and the linear decode of every label."""

    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.base = self.name[:-4]
        self.debug = self.name[:2] == "ME"
        buf = self.buf = open(path, "rb").read()
        n = struct.unpack_from(">I", buf, 8)[0]
        self.code = 0xC + n * 20
        self.labels = []        # (name, file offset, flags)
        for i in range(n):
            o = 0xC + i * 20
            off = struct.unpack_from(">I", buf, o)[0]
            nm = buf[o + 4:o + 20].split(b"\0")[0].decode("ascii", "replace")
            self.labels.append((nm, self.code + (off & ~3), off & 3))
        nw = len(buf) // 4
        self.w = list(struct.unpack(">%dI" % nw, buf[:nw * 4]))
        self.wle = list(struct.unpack("<%dI" % nw, buf[:nw * 4]))
        m = FILE_RE.match(self.name)
        self.stage, self.letter = (int(m.group(1)), m.group(2).lower()) if m else (None, None)
        self.code_end = nw * 4
        self.code_end_how = ""
        # pass 1: decode to EOF, then fix the code end (see find_code_end); pass 2: decode inside it
        self.errors, self.insns = [], {}
        self.text_targets = set()
        self.decode()
        self.find_code_end()
        self.text_targets = {a[1] for ins in self.insns.values() if ins.op in PRINT_OPS
                             for a in ins.args if a[0] in ("R", "M")}
        self.errors, self.insns = [], {}
        self.decode()
        self.check_tail()

    # ---- decoding
    def spans(self):
        """[(start, end, [names])] -- one per distinct label offset, in file order (cached per code end)."""
        key = self.code_end
        if getattr(self, "_spans_key", None) != key:
            self._spans = self._make_spans()
            self._spans_key = key
            self._span_starts = [s for s, _, _ in self._spans]
            self._name_at = {}
            for nm, o, _ in reversed(self.labels):
                self._name_at[o] = nm
            self._label_off = {names[0]: s for s, _, names in self._spans}
        return self._spans

    def _make_spans(self):
        offs = sorted({o for _, o, _ in self.labels})
        names = collections.defaultdict(list)
        for nm, o, _ in self.labels:
            names[o].append(nm)
        out = []
        if offs and offs[0] > self.code:
            out.append((self.code, offs[0], [HEAD]))      # bytes before the first label: no name reaches them
        for k, o in enumerate(offs):
            end = offs[k + 1] if k + 1 < len(offs) else self.code_end
            out.append((o, end, names[o]))
        return out

    def decode(self):
        hi = self.code_end // 4
        self.stop = None
        sp = self.spans()
        for n, (start, end, names) in enumerate(sp):
            if start >= self.code_end:
                self.errors.append((names[0], start, "label starts past the code end (0x%X)" % self.code_end))
                continue
            i, e = start // 4, end // 4
            while i < e:
                if i * 4 in self.text_targets and self.w[i] != OP_SKIP and str_end(self.buf, i * 4, hi * 4):
                    ins = self.bare_text(i, hi)
                    ins.label = names[0]
                    self.insns[i] = ins
                    i = ins.end
                    continue
                try:
                    ins = self.decode_one(i, hi)
                except Desync as d:
                    if n == len(sp) - 1:
                        self.stop = (i, str(d))       # the last label runs into the pool: pass 1 uses this
                    self.errors.append((names[0], d.word * 4, str(d)))
                    break
                ins.label = names[0]
                self.insns[i] = ins
                i = ins.end
            else:
                if i != e:
                    self.errors.append((names[0], i * 4, "decode ran past the next label (0x%X) by %d bytes"
                                        % (end, (i - e) * 4)))
                elif n == len(sp) - 1:
                    self.stop = (i, "")

    def bare_text(self, i, hi):
        """strings with no `9 .. 1D` header, reached directly by a PRINT/SELECT pointer (debug menus)."""
        ins = Insn(i, OP_SKIP)
        ins.kind = "text"
        b = i * 4
        while True:
            e = str_end(self.buf, b, hi * 4)
            if not e:
                break
            ins.texts.append((b, e))
            b = e
        ins.end = b // 4
        ins.note = "header-less text, reached by a print operand"
        return ins

    def find_code_end(self):
        """The VM loads the whole tail as code (scptLoad); the asset pool is the byte data after the last
        instruction.  Code end = the lowest pool-name operand target (or PRINT/SELECT1 string target: the debug
        scripts keep their menus in the pool) when the script has one (a pool name is only reached by such an
        operand), else where pass 1's decode of the last
        label stopped -- check_tail() then proves the rest holds no instruction bytes."""
        pool_t = [ins.pool for ins in self.insns.values() if ins.pool is not None and ins.pool >= self.code]
        # PRINT / SELECT1 (24/25, used by the debug scripts only) point at unpadded strings in the pool
        pool_t += [a[1] for ins in self.insns.values() if ins.op in (24, 25) for a in ins.args
                   if a[0] == "R" and a[1] >= self.code]
        if pool_t:
            self.code_end = min(pool_t) & ~3
            self.code_end_how = "lowest pool operand"
        elif self.stop is not None:
            self.code_end = self.stop[0] * 4
            self.code_end_how = "end of the last label's decode"

    def check_tail(self):
        tail = self.buf[self.code_end:]
        if any(0 < c < 0x20 and c not in (9, 10, 13) for c in tail):
            self.errors.append(("(pool)", self.code_end, "bytes after the code end hold control bytes: "
                                                         "code end 0x%X (%s) is not proven" %
                                (self.code_end, self.code_end_how)))

    def decode_one(self, i, hi, nested=False):
        """one record at word i: big-endian operands (the VM's semantics) unless the record is a whole
        little-endian leftover (opcode AND operands byte-swapped), which is decoded swapped and marked."""
        w = self.w
        le_op = w[i] > 0x10000 and w[i] != CHAIN or (w[i] == 0x0D000000)
        try:
            ins = self._decode(w, i, hi, nested)
            if not le_op or _rec_ok(ins, self.code, self.code_end):
                return ins
            be_err = None
        except Desync as d:
            if not le_op:
                raise
            be_err, ins = d, None
        try:
            ins2 = self._decode(self.wle, i, hi, nested)
        except Desync:
            ins2 = None
        if ins2 is not None and _rec_ok(ins2, self.code, self.code_end):
            ins2.le = "record"
            ins2.note = (ins2.note + "; " if ins2.note else "") + \
                "little-endian record (Dreamcast leftover): the GC VM swaps only the opcode word and " \
                "would misread these operands"
            return ins2
        if ins is not None:
            return ins
        raise be_err

    def _decode(self, w, i, hi, nested=False):
        ins_start = i
        chain = False
        if w[i] == CHAIN:
            chain = True
            i += 1
            if i >= hi:
                raise Desync("chain prefix at the code end", ins_start)
        op = w[i]
        le = False
        if op > 0x10000:
            op = bswap(op)
            le = True
        if op >= N_OPS:
            raise Desync("unknown opcode 0x%X" % w[i], i)
        ins = Insn(ins_start, op)
        ins.chain, ins.le = chain, ("op" if le else "")
        spec = LAYOUT[op][0]
        j = i + 1
        if spec == "!":
            ins.note = "handler never advances pc"
        elif spec == "SKIP":
            k = j
            while k < hi and w[k] != END:
                k += 1
            if k >= hi:
                raise Desync("SkipBlock without 0x1D", i)
            try:
                ex = parse_expr(w, j, hi)
                if ex.end == k + 1:
                    ins.args.append(("E", ex))
                else:
                    ins.args.append(("raw", list(w[j:k])))
            except Desync:
                ins.args.append(("raw", list(w[j:k])))
            j = k + 1
            ins.kind = "skip"
            # a message block: the strings follow the `9 tag 1D` header
            b = j * 4
            lim = hi * 4
            while True:
                e = str_end(self.buf, b, lim)
                if not e:
                    break
                ins.texts.append((b, e))
                b = e
            if ins.texts:
                ins.kind = "text"
                j = b // 4
        elif spec == "SWITCH":
            ex = parse_expr(w, j, hi)
            ins.args.append(("E", ex))
            j = ex.end
            if j >= hi:
                raise Desync("switch runs past the code end", i)
            n = w[j]
            ins.args.append(("C", n))
            j += 1
            if n > 0x400 or j + 2 * n > hi:
                raise Desync("switch count %d" % n, i)
            for _ in range(n):
                c, r = w[j], w[j + 1]
                tgt = (j + 1) * 4 + s32(r & ~3)
                ins.targets.append(("default" if c == 0xFFFFFFFF else "case", tgt, c))
                j += 2
        elif spec == "DELAY":
            ex = parse_expr(w, j, hi)
            ins.args.append(("E", ex))
            j = ex.end
            if j >= hi:
                raise Desync("delay runs past the code end", i)
            nb = w[j]
            n = nb >> 2
            ins.args.append(("W", nb))
            if j + 1 + n > hi or n == 0:
                raise Desync("delayed record of %d bytes" % nb, i)
            sub = self.decode_one(j + 1, j + 1 + n, nested=True)
            if sub.end > j + 1 + n:
                raise Desync("delayed record is %d words, its decode %d" % (n, sub.end - j - 1), i)
            ins.sub = sub
            if sub.end < j + 1 + n:
                # scptUpdate runs one record from the delay table (scptOpExec once=1): the rest is never read
                ins.note = "%d dead word(s) after the delayed record (never executed)" % (j + 1 + n - sub.end)
            j = j + 1 + n
        elif spec == "CL":
            ex = parse_expr(w, j, hi)
            ins.args.append(("E", ex))
            j = ex.end
            if j >= hi:
                raise Desync("list runs past the code end", i)
            n = w[j]
            ins.args.append(("C", n))
            j += 1
            if n == 0x10000:
                ins.note = "count 0x10000: broadcast to every object; the handler returns without storing pc"
            else:
                if n > 0x400:
                    raise Desync("object count %d" % n, i)
                for _ in range(n):
                    ex = parse_expr(w, j, hi)
                    ins.args.append(("E", ex))
                    j = ex.end
        else:
            j = self._spec(w, ins, spec, i, j, hi)
        ins.end = j
        return ins

    def _spec(self, w, ins, spec, i, j, hi):
        count = None
        k = 0
        while k < len(spec):
            c = spec[k]
            if j >= hi:
                raise Desync("operands run past the code end", i)
            if c == "E" or c == "X":
                ex = parse_expr(w, i if c == "X" else j, hi, at_op=(c == "X"))
                ins.args.append(("E", ex))
                j = ex.end
            elif c == "W":
                ins.args.append(("W", w[j])); j += 1
            elif c == "C":
                count = w[j]
                if count > 0x400:
                    raise Desync("list count %d" % count, i)
                ins.args.append(("C", count)); j += 1
            elif c in "RM":
                v = w[j]
                tgt = j * 4 + (s32(v) if c == "R" else s32(v & ~3))
                ins.args.append((c, tgt))
                if ins.op in POOL_OPS:
                    ins.pool = tgt
                j += 1
            elif c in "BG":
                v = w[j]
                kind = {OP_IF: "if", OP_GOSUB: "gosub"}.get(ins.op, "goto")
                if c == "G" and 0x10000 < v < 0xFFFF0000:
                    be_t = j * 4 + s32(v & ~3)
                    v = bswap(v)
                    vm_t = j * 4 + s32(v & ~3)
                    if not (self.code <= vm_t <= self.code_end) and self.code <= be_t < self.code_end:
                        # scptGoto swaps any offset outside +-64 KB: a real long jump is corrupted at run time
                        kind = "goto-corrupt"
                        ins.note = ("offset 0x%X is outside +-64 KB: scptGoto byte-swaps it (target 0x%X); "
                                    "the stored big-endian target is shown" % (w[j], vm_t & 0xFFFFFFFF))
                        v = w[j]
                    else:
                        ins.note = "offset stored little-endian (the VM swaps it)"
                tgt = j * 4 + s32(v & ~3)
                ins.targets.append((kind, tgt, None))
                ins.args.append((c, tgt))
                j += 1
            elif c == "[":
                close = spec.index("]", k)
                body = spec[k + 1:close]
                for _ in range(count or 0):
                    j = self._spec(w, ins, body, i, j, hi)
                k = close
            k += 1
        return j

    # ---- helpers
    def string_at(self, off, end=None):
        b = self.buf
        e = b.find(b"\0", off)
        e = len(b) if e < 0 else e
        if end is not None:
            e = min(e, end)
        return paths.text(b[off:e])

    def text_block(self, off):
        """[(offset, end)] strings of the message block a print opcode points at (skips a `9 .. 1D` header)."""
        i = off // 4
        if 0 <= i < len(self.w) and self.w[i] == OP_SKIP:
            k = i + 1
            while k < len(self.w) and self.w[k] != END:
                k += 1
            off = (k + 1) * 4
        out = []
        while True:
            e = str_end(self.buf, off, len(self.buf))
            if not e:
                break
            out.append((off, e))
            off = e
        return out

    def label_of(self, off):
        """name of the label whose span holds `off` ("" outside every span)."""
        sp = self.spans()
        k = bisect.bisect_right(self._span_starts, off) - 1
        if k >= 0 and sp[k][0] <= off < sp[k][1]:
            return sp[k][2][0]
        return ""


# --------------------------------------------------------------------------- #
# analysis: conditions, reads/writes, call graph, triggers
# --------------------------------------------------------------------------- #

def _chest_flags(script, obj):
    """mldarea.chest_flags, imported lazily so sctdis stays usable without the disc extract / the mld stack."""
    try:
        import mldarea
        return mldarea.chest_flags(script, obj)
    except Exception as e:                                   # noqa: BLE001
        return {"flags": [], "areas": {}, "name": "", "reason": "unresolved: placement files unavailable (%s)" %
                type(e).__name__}


def _writes(sc, ins):
    """[(kind, id or None, action, detail)] for one instruction."""
    out = []
    op = ins.op
    exprs = [a[1] for a in ins.args if a[0] == "E"]
    if op in (OP_FLAGSET, OP_FLAGCLR, OP_FLAGREV) and exprs:
        v = exprs[0].const()
        act = {OP_FLAGSET: "set", OP_FLAGCLR: "clear", OP_FLAGREV: "toggle"}[op]
        out.append(("flag", v if v is not None and 0 <= v < N_FLAGS else None, act,
                    "" if v is not None else exprs[0].text()))
    elif op == OP_SETBVAR and exprs and exprs[0].toks and exprs[0].toks[0][0] == "event":
        t = exprs[0].toks
        val = t[1:-1] if t[-1][:2] == ("op", 10) else t[1:]
        out.append(("event", t[0][1], "write", render(val)))
    elif op == 177 and exprs:
        # scptGetHakken: id < 0x1194 is the discovery index, else the index comes from the object's placement list
        v = exprs[0].const()
        cite = HANDLER_WRITES[op][3]
        if v is not None and 0 <= v < 0x1194:
            out.append(("flag", 0xB54 + v, "set", cite + " -- when not yet found"))
            out.append(("flag", 0xBAE + v, "set", cite + " -- 'found late': only when the story is past its point"))
        else:
            out.append(("flag", None, "set", cite + " -- index from object %s's placement list"
                        % exprs[0].text()))
    elif op == 154:
        # scptTREASURE: operand = the placed object's objId; flag 0x800 + its record's params[8] (mldarea)
        cite = HANDLER_WRITES[op][3]
        v = exprs[0].const() if exprs else None
        if v is None:
            out.append(("flag", None, "set", "unresolved: %s (object %s is computed)" % (
                cite, exprs[0].text() if exprs else "?")))
        else:
            res = _chest_flags(sc.base, v)
            if res["flags"]:
                for fl in res["flags"]:
                    out.append(("flag", fl, "set", "%s -- object %d = '%s' in %s" % (
                        cite, v, res["name"], ", ".join(res["areas"][fl]))))
            else:
                out.append(("flag", None, "set", "%s -- %s" % (cite, res["reason"])))
    elif op in HANDLER_WRITES:
        idx, base, act, cite = HANDLER_WRITES[op]
        if idx == "const":
            out.append(("flag", base, act, cite))
        elif idx is None:
            out.append(("flag", None, act, cite))
        elif idx < len(exprs):
            v = exprs[idx].const()
            out.append(("flag", base + v if v is not None else None, act, cite if v is not None else
                        "%s (operand %s)" % (cite, exprs[idx].text())))
        if op in EXTRA_WRITES:
            idx, base, act = EXTRA_WRITES[op]
            v = exprs[idx].const() if idx < len(exprs) else None
            out.append(("flag", base + v if v is not None else None, act, cite))
    return out


def _reads(ins):
    out = []
    first_is_target = ins.op in (OP_SETBVAR, OP_SETIVAR, OP_SETFVAR)
    n = 0
    for a in ins.args:
        if a[0] == "E":
            out += a[1].fetches(skip_first=first_is_target and n == 0)
            n += 1
    if ins.sub is not None:
        out += _reads(ins.sub)
    return out


def _render_insn(sc, ins):
    nm = op_name(ins.op)
    parts = []
    if ins.kind == "text":
        hdr = " ".join(a[1].text() if a[0] == "E" else "raw" for a in ins.args)
        return "TEXT [%s] %d string(s)" % (hdr, len(ins.texts))
    for a in ins.args:
        k = a[0]
        if k == "E":
            parts.append(a[1].text())
        elif k in ("W", "C"):
            parts.append("#%d" % a[1] if a[1] < 0x10000 else "#0x%X" % a[1])
        elif k in ("R", "M"):
            if ins.op in POOL_OPS:
                parts.append('"%s"' % sc.string_at(a[1]))
            else:
                parts.append("@%s" % _where(sc, a[1]))
        elif k in ("B", "G"):
            parts.append("-> %s" % _where(sc, a[1]))
        elif k == "raw":
            parts.append("raw[%s]" % " ".join("%X" % x for x in a[1]))
    if ins.op == OP_SWITCH:
        parts.append(" ".join("%s->%s" % ("default" if k == "default" else "case %d" % c, _where(sc, t))
                              for k, t, c in ins.targets))
    if ins.sub is not None:
        parts.append("{%s}" % _render_insn(sc, ins.sub))
    s = ("+" if ins.chain else "") + nm + (" " + ", ".join(parts) if parts else "")
    if ins.op == OP_IF:
        e = [a[1] for a in ins.args if a[0] == "E"]
        s = "If %s else-> %s" % (e[0].text() if e else "?", _where(sc, ins.targets[0][1]))
        s = ("+" if ins.chain else "") + s
    return s


def _where(sc, off):
    sc.spans()
    if off in sc._name_at:
        return sc._name_at[off]
    lab = sc.label_of(off)
    return "%s+0x%X" % (lab, off - sc._label_off.get(lab, 0)) if lab else "0x%X" % off


def _conditions(sc, insns):
    """{word index: [cond strings]} from the If / Switch regions of one label's instruction list."""
    conds = collections.defaultdict(list)
    idx = {ins.off: k for k, ins in enumerate(insns)}
    for k, ins in enumerate(insns):
        if ins.op == OP_IF and ins.targets:
            t = ins.targets[0][1]
            if t <= ins.off:
                continue
            e = [a[1] for a in ins.args if a[0] == "E"]
            c = e[0].text() if e else "?"
            then_end = t
            # if/else: the then-block ends with a forward Goto past t
            k2 = idx.get(t)
            prev = insns[k2 - 1] if k2 else None
            else_end = None
            if prev is not None and prev.op == OP_GOTO and prev.targets and prev.targets[0][1] > t \
                    and prev.off > ins.off:
                else_end = prev.targets[0][1]
            for x in insns[k + 1:]:
                if x.off >= then_end:
                    break
                conds[x.off].append(c)
            if else_end is not None:
                for x in insns[k2:]:
                    if x.off >= else_end:
                        break
                    conds[x.off].append("!(%s)" % c)
        elif ins.op == OP_SWITCH and ins.targets:
            e = [a[1] for a in ins.args if a[0] == "E"]
            c = e[0].text() if e else "?"
            fwd = sorted((t, kd, v) for kd, t, v in ins.targets if t > ins.off)
            for n, (t, kd, v) in enumerate(fwd):
                stop = fwd[n + 1][0] if n + 1 < len(fwd) else None
                if stop is None:
                    k2 = idx.get(t)
                    prev = insns[k2 - 1] if k2 else None
                    stop = prev.targets[0][1] if prev is not None and prev.op == OP_GOTO and prev.targets \
                        and prev.targets[0][1] > t else t
                cc = "%s == %d" % (c if " " not in c else "(%s)" % c, v) if kd == "case" else "%s: default" % c
                k2 = idx.get(t)
                if k2 is None:
                    continue
                for x in insns[k2:]:
                    if x.off >= stop:
                        break
                    conds[x.off].append(cc)
    return conds


# trigger classes, proven from the C
NAMED_TRIGGERS = {
    "init": "map load: scptInit runs it to its RET (scpt_vm.c)",
    "loop": "main stream: scptUpdate jumps here whenever the stream sits on RET at depth 0 (scpt_vm.c)",
    "Fship": "sonar crane result 0 (fld_map_sonar.c sonarCraneResult -> scptRunLabel)",
    "Item1": "sonar crane result 1 (fld_map_sonar.c)", "Item2": "sonar crane result 2 (fld_map_sonar.c)",
    "Hazure": "sonar crane result 3, a miss (fld_map_sonar.c)",
    "Effect": "sonar (fld_map_sonar.c -> scptRunLabel)", "Crane": "sonar crane (fld_map_sonar.c)",
}
EVENT_LABEL = re.compile(r"^M(\d{5})$")
HEAD = "(head)"


OTHER_EVENT_CALLERS = ("fldAct_salout leave-zone (fld_act_wall_motion.c), fldhouse (fld_act_house.c), "
                       "world-map places (fld_act_manship.c)")


def event_trigger(no):
    """what calls scptRunEventNo(no) (scpt_vm.c builds `M%05d`).  fldEventPick only accepts the two
    ranges below; the three other callers pass an id from placement data, any range (not read here)."""
    if 3000 <= no <= 4999:
        return ("A button on a body with event id %d (fldEventPick kind 1, fld_player_main.c, from "
                "fldPlayerGndStep fld_player_main.c)" % no)
    if 6000 <= no <= 6999:
        return ("walk into a body with event id %d (fldEventPick kind 0: the player's ground body, "
                "fld_player_main.c)" % no)
    return "event %d: scptRunEventNo with a placed object's id -- %s; which one is placement data" % (
        no, OTHER_EVENT_CALLERS)


def _terminates(ins):
    """no fall-through after it: RET, Goto, a Switch with a default, a stub that stalls, a text block (data)."""
    if ins.kind == "text" or ins.op in (OP_RET, OP_GOTO) or LAYOUT[ins.op][0] == "!":
        return True
    return ins.op == OP_SWITCH and any(k == "default" for k, _, _ in ins.targets)


def analyse(sc):
    """-> the load() dict."""
    spans = sc.spans()
    by_label = collections.OrderedDict()
    for s, e, names in spans:
        by_label[s] = [sc.insns[i] for i in range(s // 4, e // 4) if i in sc.insns]
    starts = set()
    for ins in sc.insns.values():
        starts.add(ins.off)
    callers = collections.defaultdict(list)
    chains = []
    offs = {o: nm for nm, o, _ in reversed(sc.labels)}
    for ins in sc.insns.values():
        for kd, t, _ in ins.targets + (ins.sub.targets if ins.sub is not None else []):
            lab = sc.label_of(t)
            if kd in ("gosub", "goto") or kd in ("case", "default", "if"):
                if lab != ins.label or kd == "gosub":
                    callers[t].append({"from": ins.label, "off": ins.off, "how": kd})
        if ins.op in POOL_OPS and ins.pool is not None:
            nm = sc.string_at(ins.pool)
            chains.append({"off": ins.off, "label": ins.label, "op": ins.op, "name": op_name(ins.op),
                           "target": nm, "kind": "warp" if ins.op in WARP_OPS or nm.lower().endswith(".sct")
                           else "asset"})
    # fall-through: a label whose previous span does not end in an unconditional transfer is entered from it
    prev = None
    for s, e, names in spans:
        insns = by_label[s]
        if prev is not None and prev[1] and not all(x.kind == "skip" for x in prev[1]):
            last = prev[1][-1]
            if last.end * 4 == s and not _terminates(last):
                callers[s].append({"from": prev[0], "off": last.off, "how": "fallthrough"})
        prev = (names[0], insns)
    labels = []
    for s, e, names in spans:
        insns = by_label[s]
        conds = _conditions(sc, insns)
        rows = []
        for ins in insns:
            reads = [[k, v] for k, v in _reads(ins)]
            writes = [[k, v, act, d] for k, v, act, d in _writes(sc, ins)]
            if ins.sub is not None:
                writes += [[k, v, act, d] for k, v, act, d in _writes(sc, ins.sub)]
            prints = []
            if ins.op in PRINT_OPS:
                for a in ins.args:
                    if a[0] in ("R", "M"):
                        prints.append({"off": a[1], "label": sc.label_of(a[1])})
            if ins.kind == "text":
                prints = [{"off": b, "label": ins.label, "inline": True} for b, _ in ins.texts]
            row = {"off": ins.off, "op": ins.op, "name": "TEXT" if ins.kind == "text" else op_name(ins.op),
                   "text": _render_insn(sc, ins), "reads": reads, "writes": writes,
                   "cond": " && ".join(conds.get(ins.off, [])), "prints": prints}
            if ins.targets:
                row["targets"] = [[kd, t] for kd, t, _ in ins.targets]
            if ins.chain:
                row["chain"] = True
            if ins.note:
                row["note"] = ins.note
            rows.append(row)
        for nm in names:
            labels.append({"name": nm, "offset": s, "end": e, "trigger": "", "callers": callers.get(s, []),
                           "insns": rows if nm == names[0] else [], "alias_of": "" if nm == names[0] else names[0]})
    # triggers
    for lab in labels:
        lab["trigger"] = trigger_of(sc, lab)
    stats = {"labels": len(sc.labels), "insns": len(sc.insns), "errors": len(sc.errors),
             "code_bytes": sc.code_end - sc.code,
             "decoded_bytes": sum(ins.end * 4 - ins.off for ins in sc.insns.values())}
    return {"file": sc.base, "area": area(sc), "debug": sc.debug, "labels": labels, "chains": chains,
            "stats": stats, "errors": [{"label": l, "off": o, "msg": m} for l, o, m in sc.errors]}


def trigger_of(sc, lab):
    nm = lab["name"]
    if nm == HEAD:
        return "none: bytes before the first label, not in the label table" + \
            ("" if not lab["callers"] else "; branched to from " + ", ".join(c["from"] for c in lab["callers"]))
    if nm in NAMED_TRIGGERS:
        return NAMED_TRIGGERS[nm]
    m = EVENT_LABEL.match(nm)
    if m:
        t = event_trigger(int(m.group(1)))
        rows = lab["insns"]
        if rows and rows[0]["op"] == OP_SKIP and rows[0]["name"] != "TEXT":
            t += "; enabled when %s (scptEventEnabled, scpt_vm.c)" % rows[0]["text"].split(" ", 1)[-1]
        if lab["callers"]:
            t += "; also reached from " + ", ".join(sorted({c["from"] for c in lab["callers"]}))
        return t
    if lab["callers"]:
        return "called by " + ", ".join(sorted({"%s (%s)" % (c["from"], c["how"]) for c in lab["callers"]}))
    rows = lab["insns"]
    if rows and all(r["name"] == "TEXT" for r in rows):
        return "message block (data: reached by PRINT/PRINTMES offsets)"
    if rows and all(r["op"] == OP_SKIP and r["name"] != "TEXT" for r in rows):
        return "marker: only a `9 .. 1D` no-op (an event header such as eve_a09 ahead of its messages)"
    return ("unreferenced: no branch, call or fall-through in the script reaches it and the DOL holds no "
            "such name for scptRunLabel (dead library code: LIG_*/VIB_* presets are copied into every script)")


def area(sc):
    try:
        import scriptflags
        return scriptflags.area_name(sc.stage, sc.letter)
    except Exception:
        return ""


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #

_SCRIPTS = {}
_LOADED = {}


def script_path(name):
    n = name if name.lower().endswith(".sct") else name + ".sct"
    for f in os.listdir(FIELD):
        if f.lower() == n.lower():
            return os.path.join(FIELD, f)
    raise FileNotFoundError(n)


def get_script(name):
    p = script_path(name)
    if p not in _SCRIPTS:
        _SCRIPTS[p] = Script(p)
    return _SCRIPTS[p]


CACHE_DIR = os.path.join(paths.CACHE, "scripts")


@functools.lru_cache(None)
def _tool_key():
    import hashlib
    h = hashlib.sha1()
    for f in (os.path.abspath(__file__), OPCODES, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                     "mldarea.py")):
        with open(f, "rb") as fh:
            h.update(fh.read())
    return h.hexdigest()[:16]


def load(name):
    """`load("me101b")` -> dict.  Cached in memory, and on disk (CACHE_DIR, git-ignored, keyed by this
    file's and the opcode table's hash and the script's size/mtime): the disc text never enters the repo."""
    p = script_path(name)
    if p in _LOADED:
        return _LOADED[p]
    import pickle
    cf = _cache_file(p)
    try:
        with open(cf, "rb") as fh:
            _LOADED[p] = pickle.load(fh)
            return _LOADED[p]
    except (OSError, EOFError, pickle.UnpicklingError):
        pass
    d = analyse(get_script(name))
    _LOADED[p] = d
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        for old in os.listdir(CACHE_DIR):          # drop stale entries of this script
            if old.startswith(os.path.basename(p) + "-") and old != os.path.basename(cf):
                os.remove(os.path.join(CACHE_DIR, old))
        with open(cf + ".tmp", "wb") as fh:
            pickle.dump(d, fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(cf + ".tmp", cf)
    except OSError:
        pass
    return d


def _cache_file(p):
    st = os.stat(p)
    return os.path.join(CACHE_DIR, "%s-%s-%d-%d.pkl" % (os.path.basename(p), _tool_key(), st.st_size, st.st_mtime_ns))


def is_warm():
    """Every script is in the disk cache, decoded by this version of the tool."""
    try:
        have = set(os.listdir(CACHE_DIR))
    except OSError:
        return False
    return all(os.path.basename(_cache_file(script_path(n))) in have for n in all_names())


def _warm_one(name):
    try:
        load(name)
    except Exception:           # one bad script must not stop the others; load() says why when it is asked for
        pass


def warm(jobs=None):
    """Decode every script into the disk cache, one process per core: a minute's work done once, in seconds."""
    import multiprocessing
    with multiprocessing.Pool(min(60, jobs or max(1, (os.cpu_count() or 2) - 2))) as pool:
        for _ in pool.imap_unordered(_warm_one, all_names(), 4):
            pass


def all_names():
    return sorted((f[:-4] for f in os.listdir(FIELD) if f.lower().endswith(".sct")), key=str.lower)


_INDEX = None


def _index():
    global _INDEX
    if _INDEX is None:
        idx = collections.defaultdict(list)
        for nm in all_names():
            d = load(nm)
            for lab in d["labels"]:
                for r in lab["insns"]:
                    for k, v in r["reads"]:
                        idx[(k, v)].append((d, lab, r, "test", ""))
                    for k, v, act, det in r["writes"]:
                        idx[(k, v)].append((d, lab, r, act, det))
        _INDEX = idx
    return _INDEX


def flag_sites(kind, ident):
    """every read/write site of a flag ('flag') or event byte ('event') across all scripts."""
    out = []
    for d, lab, r, act, det in _index().get((kind, ident), []):
        out.append({"file": d["file"], "area": d["area"], "debug": d["debug"], "label": lab["name"],
                    "trigger": lab["trigger"], "off": r["off"], "op": r["op"], "name": r["name"],
                    "action": act, "cond": r["cond"], "text": r["text"], "detail": det})
    return out


def _trigger_class(t):
    for key, cls in (("map load", "init"), ("main stream", "loop"), ("A button", "M%05d A button"),
                     ("walk into", "M%05d walk into"), ("event ", "M%05d placed object"), ("sonar", "sonar"),
                     ("called by", "called / fall-through"), ("message block", "message block"),
                     ("marker", "marker"), ("none:", "head"), ("unreferenced", "unreferenced")):
        if t.startswith(key):
            return cls
    return "other"


def _reachable(sc, d):
    """word indices of the instructions reachable from the engine's entry labels."""
    entries = [lab["offset"] // 4 for lab in d["labels"]
               if lab["name"] in NAMED_TRIGGERS or EVENT_LABEL.match(lab["name"])]
    seen, todo = set(), list(entries)
    while todo:
        i = todo.pop()
        if i in seen or i not in sc.insns:
            continue
        seen.add(i)
        ins = sc.insns[i]
        for kd, t, _ in ins.targets + (ins.sub.targets if ins.sub is not None else []):
            if kd != "goto-corrupt":
                todo.append(t // 4)
        if not _terminates(ins):
            todo.append(ins.end)
        elif ins.op == OP_RET:
            pass
    return seen


def check():
    """decode everything; -> {files, labels, insns, errors:[...], coverage...}."""
    res = collections.Counter()
    errors = []
    unknown_ops = collections.Counter()
    junk = 0
    bad_targets = []
    for nm in all_names():
        sc = get_script(nm)
        d = load(nm)
        res["files"] += 1
        res["debug_files"] += sc.debug
        res["labels"] += len(sc.labels)
        res["insns"] += len(sc.insns)
        res["code_bytes"] += sc.code_end - sc.code
        res["decoded_bytes"] += d["stats"]["decoded_bytes"]
        res["files_clean"] += not sc.errors
        for l, o, m in sc.errors:
            errors.append("%s %s +0x%X: %s" % (sc.base, l, o, m))
            if m.startswith("unknown opcode"):
                unknown_ops[m] += 1
        starts = {ins.off for ins in sc.insns.values()}
        for ins in sc.insns.values():
            for a in ins.args:
                if a[0] == "E" and any(k == "junk" for k, _, _ in a[1].toks):
                    junk += 1
            for kd, t, _ in ins.targets:
                res["targets"] += 1
                if kd == "goto-corrupt":
                    res["goto_corrupt"] += 1
                if t not in starts and t != sc.code_end:
                    bad_targets.append("%s %s +0x%X: %s target 0x%X not an instruction start"
                                       % (sc.base, ins.label, ins.off, kd, t))
            if ins.kind == "text":
                res["text_blocks"] += 1
            res["op_%d" % ins.op] += 1
            if ins.le == "op":
                res["le_opcode_words"] += 1
            if ins.le == "record" or (ins.sub is not None and ins.sub.le == "record"):
                res["le_records"] += 1
            if "dead word" in ins.note:
                res["delay_dead_tails"] += 1
            if ins.note.startswith("count 0x10000"):
                res["cl_broadcast"] += 1
            if ins.label == HEAD:
                res["head_bytes"] += ins.end * 4 - ins.off
        res["code_end_" + (sc.code_end_how or "eof").replace(" ", "_")] += 1
        for lab in d["labels"]:
            res["trigger: " + _trigger_class(lab["trigger"])] += 1
        # reachability from the proven entry points (init, loop, M%05d, the sonar names) along fall-through,
        # branches, GOSUBs, Switch cases and delayed records
        reach = _reachable(sc, d)
        res["reachable_insns"] += len(reach)
        for i in reach:
            ins = sc.insns[i]
            if ins.le == "record" or (ins.sub is not None and ins.sub.le == "record"):
                res["le_records_reachable"] += 1
                errors.append("%s %s +0x%X: a little-endian record is reachable" % (sc.base, ins.label, ins.off))
    res["bad_targets"] = len(bad_targets)
    res["junk_exprs"] = junk
    return {"counts": res, "errors": errors, "bad_targets": bad_targets, "unknown": unknown_ops}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _dialogue(sc, off_end):
    off, end = off_end
    raw = sc.buf[off:end].split(b"\0")[0]
    return paths.text(raw)


def cmd_list(name, only=None, show_text=True):
    sc = get_script(name)
    d = load(name)
    print("%s  %s%s  labels %d  insns %d  errors %d" % (d["file"], d["area"], "  [DEBUG script]" if d["debug"] else "",
                                                       d["stats"]["labels"], d["stats"]["insns"], len(d["errors"])))
    for c in d["chains"]:
        if c["kind"] == "warp":
            print("  chains -> %s  (%s at 0x%X in %s)" % (c["target"], c["name"], c["off"], c["label"]))
    for lab in d["labels"]:
        if only and lab["name"] != only:
            continue
        if lab["alias_of"]:
            print("\n%s = %s" % (lab["name"], lab["alias_of"]))
            continue
        print("\n%s:  [0x%X-0x%X]  trigger: %s" % (lab["name"], lab["offset"], lab["end"], lab["trigger"]))
        for r in lab["insns"]:
            extra = []
            if r["writes"]:
                extra.append("WRITES " + ", ".join("%s %s%s" % (a, "flag[%s]" % v if k == "flag" else
                                                              "ev[0x%02X]" % v if v is not None else "ev[?]",
                                                              (" = " + det) if k == "event" else "")
                                                    for k, v, a, det in r["writes"]))
            if r["cond"]:
                extra.append("when " + r["cond"])
            print("  %06X  %-60s %s" % (r["off"], r["text"][:200], "  ; " + " | ".join(extra) if extra else ""))
            if show_text:
                if r["name"] == "TEXT":
                    for p in r["prints"]:
                        ins = sc.insns.get(r["off"] // 4)
                    for b in (sc.insns[r["off"] // 4].texts if r["off"] // 4 in sc.insns else []):
                        print("          | %s" % _dialogue(sc, b)[:160])
                elif r["prints"]:
                    for p in r["prints"]:
                        for b in sc.text_block(p["off"])[:4]:
                            print("          > %s" % _dialogue(sc, b)[:160])
    for e in d["errors"]:
        print("ERROR %s +0x%X: %s" % (e["label"], e["off"], e["msg"]))


def cmd_check():
    r = check()
    c = r["counts"]
    print("files %d (%d upper-case debug ME*.sct), clean %d" % (c["files"], c["debug_files"], c["files_clean"]))
    print("labels %d, instructions %d, text blocks %d" % (c["labels"], c["insns"], c["text_blocks"]))
    print("code bytes %d, decoded %d (%.2f%%)" % (c["code_bytes"], c["decoded_bytes"],
                                                 100.0 * c["decoded_bytes"] / max(1, c["code_bytes"])))
    print("branch targets %d, not on an instruction start %d" % (c["targets"], c["bad_targets"]))
    print("expressions with tokens the VM ignores: %d" % c["junk_exprs"])
    used = sorted(int(k[3:]) for k in c if k.startswith("op_"))
    print("opcodes used: %d of %d; never used: %s" % (len(used), N_OPS,
                                                     " ".join(str(o) for o in range(N_OPS) if o not in used)))
    print("little-endian opcode words the VM repairs (stwbrx): %d; whole little-endian records (Dreamcast "
          "leftovers): %d, reachable from an entry label: %d" % (c["le_opcode_words"], c["le_records"],
                                                                c["le_records_reachable"]))
    print("delayed records with dead trailing words: %d; Cl/Fin/ClF broadcasts: %d; Gotos the VM's LE repair "
          "corrupts: %d; bytes before the first label: %d" % (c["delay_dead_tails"], c["cl_broadcast"],
                                                             c["goto_corrupt"], c["head_bytes"]))
    print("code end: " + ", ".join("%s %d" % (k[9:].replace("_", " "), v) for k, v in sorted(c.items())
                                   if k.startswith("code_end_")))
    print("instructions reachable from init / loop / M%%05d / sonar labels: %d of %d" % (c["reachable_insns"],
                                                                                       c["insns"]))
    print("labels by trigger: " + ", ".join("%s %d" % (k[9:], v) for k, v in
                                            sorted(c.items(), key=lambda kv: -kv[1]) if k.startswith("trigger: ")))
    print("decode errors: %d" % len(r["errors"]))
    for e in r["errors"][:60]:
        print("  " + e)
    for e in r["bad_targets"][:40]:
        print("  " + e)
    return 1 if r["errors"] or r["bad_targets"] else 0


def cmd_sites(kind, ident):
    for s in flag_sites(kind, ident):
        print("%-6s %-8s %-10s %-14s 0x%-6X %s%s" % (s["action"], s["file"], s["label"], s["name"], s["off"],
                                                    "[debug] " if s["debug"] else "", s["text"][:100]))
        if s["cond"]:
            print("        when:    %s" % s["cond"])
        print("        trigger: %s" % s["trigger"])
        if s["detail"]:
            print("        detail:  %s" % s["detail"])


def cmd_ops():
    for op in range(N_OPS):
        spec, f, note = LAYOUT[op]
        print("%3d  %-24s %-16s %-22s %s" % (op, op_name(op), spec or "-", f, note))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("what", nargs="?", help="script name (me101b), or flag / event / ops")
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--label")
    ap.add_argument("--no-text", action="store_true", help="do not print dialogue")
    a = ap.parse_args(argv)
    if a.check:
        return cmd_check()
    if a.what == "flag":
        cmd_sites("flag", int(a.arg, 0))
    elif a.what == "event":
        cmd_sites("event", int(a.arg, 0))
    elif a.what == "ops":
        cmd_ops()
    elif a.what:
        cmd_list(a.what, a.label, not a.no_text)
    else:
        ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
