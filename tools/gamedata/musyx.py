#!/usr/bin/env python3
"""Render the sequenced score -- MusyX song groups in `sound/*.info` + `.samp` -- to PCM.

    tools/gamedata/musyx.py info  BANK            # sections, samples, songs of one bank
    tools/gamedata/musyx.py songs [PREFIX]        # every bank's song count (default m0)
    tools/gamedata/musyx.py wav   BANK [SONG] [OUT]   # render one song to WAV
    tools/gamedata/musyx.py census [PREFIX]       # macro opcodes the banks use
    tools/gamedata/musyx.py loops  [PREFIX]       # check every loop restart decodes

The game's sound engine is Factor 5's **MusyX 2.0.0**, the same
library `AxioDL/musyx` decompiles.  This file is a port of the parts of that runtime a
song needs -- `seq.c` (sequencer), `synthmacros.c` (the SoundMacro VM), `synth.c` and
`snd_midictrl.c` (per-voice pitch / volume / pan), `synth_adsr.c` + `hw_volconv.c`
(the DSP envelope and pan law) -- written against that source.

The bank layout
---------------
The DOL asks for `/sound/m0367.mlt`; the disc stores it pre-split into the sample
data (`.samp`, raw DSP-ADPCM frames) and everything else (`.info`).  `.info` opens
with up to 32 big-endian u16 words, zero-terminated, each **a section offset / 4**:

    [0] pool    SoundMacros, ADSR curves, keymaps, layers  (POOL_DATA)
    [1] proj    the song group: object id lists, pages, MIDI setups (GROUP_DATA)
    [2] sdir    sample directory, 0x20 per sample, ADPCM coefficients after it
    [3..] one song each (ARR), in the order of the group's MIDI setups

Pool and proj offsets are relative to their own section, song offsets to the song.
Sequenced macro data and pool records are big-endian; the linear ADSR curves are
stored little-endian (MusyX byte-swaps them in `mcmdSetADSR`).

What a render is
----------------
One song is played the way `sndSeqPlay` plays it: 1 ms sequencer/macro ticks
(`hwHandle` calls `seqHandle(256)` + `synthHandle(256)` five times per 5 ms DSP
frame), mixed at the DSP's 32 kHz.  A song either **ends** (every track hits its
0xFFFF terminator and every note is released) or **loops** (a track entry with
pattern 0xFFFE); `render()` reports which, with sample positions for the loop and
for the end of the sequence -- the moment `sndDrvTick` sees the song stop and starts
the next one in a cue list.

What this does not prove
------------------------
It is not the DSP.  Resampling uses the DSP's 4-tap polyphase scheme (128 phases,
the 8/12/16 kHz tables `coefSelect` picks, MusyX defaulting to 12 kHz), but the
coefficient ROM is not public: `SRC_COEF` is a Kaiser-windowed sinc fitted to within
~0.5% of Dolphin's free replacement DROM, itself tuned to match observed official
values, so the filter is close, not exact.  The aux sends (reverb/chorus, MIDI CC
91/93) are not mixed.  Voice allocation is `synthvoice.c voiceAllocate` (64 voices,
60 for music, as the game's `sndInit` asks; per-program `maxVoices`; priority, then
age stealing), but no SFX or stream ever holds a voice here, and a stolen or reused
voice is cut with a 1 ms ramp where the DSP depops it (`HandleDepopVoice`).  The sine
table is `round(4096*sin)`, within 1 of MusyX's.  Only the macro opcodes the `m0`
banks actually use (see `census`) plus the plain control-flow ones are implemented;
anything else is counted and skipped, and `render()` returns those counts so a
gap is visible rather than silent.
"""
import math
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dsp  # noqa: E402

SOUND = dsp.SOUND
MIX_RATE = 32000
# bump when a change alters rendered audio: viewer/serve.py keys its disk cache on it
RENDER_VERSION = 5
SHARED_BANK = "tone"         # the instrument bank the score banks borrow from
# sndInit(0x40, 0x3C, 4, ...) in src/game/sound/snd_driver.c: voices, music, SFX
VOICE_NUM = 64
MAX_MUSIC = 60
MS = 256                     # MusyX time unit: 1 ms = 256
FRAME_MS = 5                 # one DSP frame
FRAME = MIX_RATE * FRAME_MS // 1000

# hw_volconv.c musyx_vol_tab: the output volume curve (roughly squared)
VOL_TAB = np.array([
    0, 3.05185e-05, 0.000152593, 0.000396741, 0.000701926, 0.00112918, 0.001648,
    0.00222785, 0.00292978, 0.00372326, 0.00460829, 0.00558489, 0.00665304, 0.00784326,
    0.00912503, 0.0104984, 0.0119633, 0.0135502, 0.0151982, 0.0169988, 0.0188604,
    0.0208441, 0.0229194, 0.0251167, 0.0274056, 0.0298166, 0.0323191, 0.0349437,
    0.0376598, 0.0404675, 0.0434278, 0.0464797, 0.0496231, 0.0528886, 0.0562761,
    0.0597858, 0.0633869, 0.0671102, 0.0709555, 0.0749229, 0.0789819, 0.0831629,
    0.087466, 0.0919218, 0.096469, 0.101138, 0.10593, 0.110843, 0.115879, 0.121036,
    0.126347, 0.131748, 0.137303, 0.142979, 0.148778, 0.154729, 0.160772, 0.166997,
    0.173315, 0.179785, 0.186407, 0.193121, 0.200018, 0.207007, 0.214179, 0.221473,
    0.228919, 0.236488, 0.244209, 0.252083, 0.260079, 0.268258, 0.276559, 0.285012,
    0.293649, 0.302408, 0.311319, 0.320383, 0.3296, 0.339, 0.348521, 0.358226, 0.368084,
    0.378094, 0.388287, 0.398633, 0.409131, 0.419813, 0.430647, 0.441664, 0.452864,
    0.464217, 0.475753, 0.487442, 0.499313, 0.511399, 0.523606, 0.536027, 0.548631,
    0.561419, 0.574389, 0.587542, 0.600879, 0.614399, 0.628132, 0.642018, 0.656148,
    0.670431, 0.684927, 0.699637, 0.71453, 0.729637, 0.744926, 0.76043, 0.776147,
    0.792077, 0.808191, 0.824549, 0.84109, 0.857845, 0.874844, 0.892056, 0.909452,
    0.927122, 0.945006, 0.963073, 0.981414, 1, 1], dtype=np.float64)
VOL_LIST = VOL_TAB.tolist()
PAN_TAB = (0.0, 0.7079, 1.0, 1.0)


def _src_tables():
    """The DSP's resampler: out = sum(c[k] * s[n-1+k]) over 4 input samples, c picked
    by the top 7 bits of the position fraction (Dolphin AXVoice.h ResampleAudio).
    Rows 0-2 are the polyphase tables (coefSelect 0/1/2: 8, 12, 16 kHz cutoff),
    row 3 plain linear (srcSelect 1).  See the module docstring for the fit."""
    f = np.arange(128) / 128
    x = np.stack([-1 - f, -f, 1 - f, 2 - f], 1)       # tap distance from the output
    u = x / 2
    tabs = []
    for fc, beta in ((0.5, 5.25), (0.75, 7.25), (1.0, 5.5)):
        h = np.sinc(fc * x) * np.i0(beta * np.sqrt(np.clip(1 - u * u, 0, 1))) / np.i0(beta)
        tabs.append(h / h.sum(1, keepdims=True))
    tabs.append(np.stack([0 * f, 1 - f, f, 0 * f], 1))
    return np.array(tabs)


SRC_COEF = _src_tables()                  # (4 tables, 128 phases, 4 taps)
SRC_LINEAR = 3
SIN_TAB = [round(4096 * math.sin(i / 1024 * math.pi / 2)) for i in range(1024)]
SIN_TAB[1023] = 4095

# snd_midictrl.c inpColdMIDIDefaults (only the non-zero entries)
COLD_CTRL = {7: 0x7F, 10: 0x40, 11: 0x7F, 98: 0x7F, 99: 0x7F, 100: 0x7F,
             101: 0x7F, 128: 0x40, 132: 0x40}
WARM_CTRL = {1: 0, 11: 0x7F, 33: 0, 43: 0x7F, 64: 0, 65: 0, 66: 0, 67: 0, 69: 0,
             128: 0x40}

OPNAMES = {
    0x00: "End", 0x01: "Stop", 0x02: "IfKey", 0x03: "IfVelocity", 0x04: "Wait",
    0x05: "Loop", 0x06: "Goto", 0x07: "WaitMs", 0x08: "PlayMacro",
    0x09: "SendKeyOff", 0x0A: "IfModulation", 0x0B: "PianoPan", 0x0C: "SetADSR",
    0x0D: "ScaleVolume", 0x0E: "Panning", 0x0F: "Envelope", 0x10: "StartSample",
    0x11: "StopSample", 0x12: "KeyOff", 0x13: "IfRandom", 0x14: "FadeIn",
    0x15: "SurroundPanning", 0x16: "ADSRFromCtrl", 0x17: "RandomKey",
    0x18: "AddKey", 0x19: "SetKey", 0x1A: "LastKey", 0x1B: "Portamento",
    0x1C: "Vibrato", 0x1D: "PitchSweep1", 0x1E: "PitchSweep2", 0x1F: "SetPitch",
    0x20: "SetPitchADSR", 0x21: "ScaleVolumeDLS", 0x22: "Mod2Vibrato",
    0x23: "SetupTremolo", 0x24: "Return", 0x25: "Gosub", 0x28: "TrapEvent",
    0x29: "UntrapEvent", 0x2A: "SendMessage", 0x2B: "GetMessage", 0x2C: "GetVid",
    0x30: "AddAgeCount", 0x31: "SetAgeCount", 0x32: "SendFlag",
    0x33: "PitchWheelRange", 0x34: "ScaleReverb", 0x35: "PitchbendAfterKeyOff",
    0x36: "SetPriority", 0x37: "AddPriority", 0x38: "AgeCntSpeed",
    0x39: "AgeCntVel", 0x40: "VolSelect", 0x41: "PanSelect", 0x42: "PitchWheelSelect",
    0x43: "ModWheelSelect", 0x44: "PedalSelect", 0x45: "PortamentoSelect",
    0x46: "ReverbSelect", 0x47: "SurroundPanSelect", 0x48: "DopplerSelect",
    0x49: "TremoloSelect", 0x4A: "PreAuxASelect", 0x4B: "PreAuxBSelect",
    0x4C: "PostAuxBSelect", 0x4D: "AuxAFXSelect", 0x4E: "AuxBFXSelect",
    0x50: "SetupLFO", 0x58: "ModeSelect", 0x59: "SetKeyGroup", 0x5A: "SRCModeSelect",
    0x60: "AddVars", 0x65: "SetVar", 0x70: "IfEqual", 0x71: "IfLess",
}
# opcodes with no audible effect in a single-song render (key groups, reverb scale
# while the aux sends are not mixed)
_NOOPS = {0x59, 0x34}


def _u16(b, o):
    return (b[o] << 8) | b[o + 1]


def _u32(b, o):
    return (b[o] << 24) | (b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]


def _s8(v):
    v &= 0xFF
    return v - 0x100 if v & 0x80 else v


def _s16(v):
    v &= 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


# ----------------------------------------------------------------------- the bank
class Bank:
    """One `.info` + `.samp` pair, parsed.  Samples decode lazily, once each.

    `shared`: the name of a bank whose objects fill in the ids this one lacks.  The
    score banks lean on `tone`, the shared instrument bank: m0312 (Gilder's theme)
    has 6 macros of its own and takes 9 of its 11 programs' layers, with their
    macros and samples, from `tone` -- rendered alone, only one instrument plays.
    This bank's own objects win on an id clash."""

    def __init__(self, name, root=None, shared=None):
        root = root or SOUND
        self.name = name
        with open(os.path.join(root, name + ".info"), "rb") as fh:
            self.info = fh.read()
        spath = os.path.join(root, name + ".samp")
        with open(spath, "rb") as fh:
            self.samp = fh.read()
        b = self.info
        self.sections = []
        for i in range(0, 0x40, 2):
            o = _u16(b, i)
            if not o:
                break
            self.sections.append(o * 4)
        if len(self.sections) < 3:
            raise ValueError(f"{name}: {len(self.sections)} sections, not a song bank")
        self.pool, self.proj, self.sdir = self.sections[:3]
        ends = self.sections[1:] + [len(b)]
        self.songs = [(o, ends[3 + i]) for i, o in enumerate(self.sections[3:])]
        self._parse_pool()
        self._parse_proj()
        self._parse_sdir()
        self._pcm = {}
        self.buf = np.zeros(0, np.float32)
        self.shared = None
        if shared and shared != name:
            self.shared = Bank(shared, root)
            for mine, theirs in ((self.macros, self.shared.macros),
                                 (self.curves, self.shared.curves),
                                 (self.keymaps, self.shared.keymaps),
                                 (self.layers, self.shared.layers)):
                for k, v in theirs.items():
                    mine.setdefault(k, v)
            for k, v in self.shared.samples.items():
                if k not in self.samples:
                    self.samples[k] = dict(v, _samp=self.shared.samp)

    # -- pool
    def _mem_list(self, rel):
        out = {}
        if not rel:
            return out
        b = self.info
        p = self.pool + rel
        while p + 8 <= len(b):
            nxt = _u32(b, p)
            if nxt == 0xFFFFFFFF:
                break
            out[_u16(b, p + 4)] = (p + 8, p + nxt)
            p += nxt
        return out

    def _parse_pool(self):
        b = self.info
        mo, co, ko, lo = struct.unpack_from(">IIII", b, self.pool)
        self.macros = {}
        for mid, (s, e) in self._mem_list(mo).items():
            self.macros[mid] = [struct.unpack_from(">II", b, q)
                                for q in range(s, e - 7, 8)]
        self.curves = {cid: b[s:e] for cid, (s, e) in self._mem_list(co).items()}
        self.keymaps = {}
        for kid, (s, e) in self._mem_list(ko).items():
            ent = []
            for k in range(128):
                q = s + k * 8
                oid, tr, pan, prio = struct.unpack_from(">HbBh", b, q)
                ent.append((oid, tr, pan, prio))
            self.keymaps[kid] = ent
        self.layers = {}
        for lid, (s, e) in self._mem_list(lo).items():
            n = _u32(b, s)
            ent = []
            for k in range(n):
                q = s + 4 + k * 12
                oid, klo, khi, tr, vol, prio, pan = struct.unpack_from(">HBBbBhB", b, q)
                ent.append((oid, klo, khi, tr, vol, prio, pan))
            self.layers[lid] = ent

    # -- project
    def _parse_proj(self):
        b = self.info
        p = self.proj
        self.group = None
        while True:
            (nxt, gid, gtype, _mac, _smp, _cur, _key, _lay,
             norm, drum, setup) = struct.unpack_from(">IHHIIIIIIII", b, p)
            if gtype == 0 and self.group is None:
                self.group = gid
                self.normpage = self._pages(self.proj + norm)
                self.drumpage = self._pages(self.proj + drum)
                self.setups = []
                q = self.proj + setup
                while _u16(b, q) != 0xFFFF:
                    chans = [tuple(b[q + 4 + c * 5:q + 9 + c * 5]) for c in range(16)]
                    self.setups.append((_u16(b, q), chans))
                    q += 0x54
            # nextOff is relative to the project start (sndPushGroup)
            if nxt == 0xFFFFFFFF or self.proj + nxt + 4 > len(b) or \
                    _u32(b, self.proj + nxt) == 0xFFFFFFFF:
                break
            p = self.proj + nxt
        if self.group is None:
            raise ValueError(f"{self.name}: no song group")

    def _pages(self, q):
        """BuildTransTab: program number -> (macro/keymap/layer id, prio, maxVoices)."""
        b = self.info
        tab = {}
        while q + 6 <= len(b) and b[q + 4] != 0xFF:
            tab[b[q + 4]] = (_u16(b, q), b[q + 2], b[q + 3])
            q += 6
        return tab

    # -- samples
    def _parse_sdir(self):
        b = self.info
        self.samples = {}
        q = self.sdir
        while _u16(b, q) != 0xFFFF:
            sid, _ref, off, _addr, info, length, loop, looplen, extra = \
                struct.unpack_from(">HHIIIIIII", b, q)
            ent = {"id": sid, "offset": off, "info": info, "key": info >> 24,
                   "rate": info & 0xFFFFFF, "length": length & 0xFFFFFF,
                   "comp": length >> 24, "loop": loop, "looplen": looplen}
            if extra:
                x = self.sdir + extra
                ent["coef"] = struct.unpack_from(">16h", b, x + 8)
                ent["loop_ps"] = b[x + 3]
                # SNDADPCMinfo loopY0, loopY1 = yn2, yn1 (hw_dspctrl.c loads
                # loop_yn2 = loopY0); stored here in _adpcm's (yn1, yn2) order.
                # Swapped, every loop pass decodes wrong -- `loops` checks this.
                y0, y1 = struct.unpack_from(">hh", b, x + 4)
                ent["loop_hist"] = (y1, y0)
            self.samples[sid] = ent
            q += 0x20

    def pcm(self, sid):
        """(base, loop) of sample `sid` in `self.buf`, decoding it on first use.

        A sample is laid out for looping: [0, loopEnd), then the loop body decoded
        again with the loop history, then two guard samples for the 4-tap filter.  All
        of a bank's samples share one buffer so the mixer can gather every voice of
        a frame with a single fancy index."""
        if sid in self._pcm:
            return self._pcm[sid]
        arr = self._decode(sid)
        base = len(self.buf)
        self.buf = np.concatenate([self.buf, arr]) if base else arr
        self._pcm[sid] = base
        return base

    def _decode(self, sid):
        s = self.samples[sid]
        n = s["length"]
        samp = s.get("_samp", self.samp)
        if s["comp"] == 0 and "coef" in s:
            body = _adpcm(samp, s["offset"], 0, n, s["coef"], (0, 0))
            if s["looplen"]:
                ls, ll = s["loop"], s["looplen"]
                le = min(ls + ll, n)
                ll = le - ls
                h = s.get("loop_hist", (0, 0))
                again = _adpcm(samp, s["offset"], ls, ll, s["coef"], h)
                arr = np.concatenate([body[:le], again, again[:2]])
                s["_loop"] = (ls, le)
            else:
                arr = np.concatenate([body, np.zeros(2, np.float32)])
                s["_loop"] = None
        else:
            # PCM16 big-endian (compType 2/3); unseen in the m0 banks
            raw = np.frombuffer(samp, ">i2", n, s["offset"]).astype(np.float32)
            arr = np.concatenate([raw / 32768.0, np.zeros(2, np.float32)])
            s["_loop"] = ((s["loop"], min(s["loop"] + s["looplen"], n))
                          if s["looplen"] else None)
        return arr


def _adpcm(buf, off, start, count, coef, hist):
    """DSP-ADPCM samples [start, start+count) of the stream at `off`, beginning with
    history `hist` (yn1, yn2).  Frames are 8 bytes: ps byte + 14 nibbles."""
    out = np.empty(count, np.float32)
    h1, h2 = hist
    s = start
    o = 0
    nib = dsp._NIBBLE
    end = len(buf)
    while o < count:
        frame = s // 14
        p = off + frame * 8
        if p + 8 > end:
            out[o:] = 0
            break
        ctrl = buf[p]
        shift = ctrl & 0xF
        c1 = coef[((ctrl >> 4) & 7) * 2]
        c2 = coef[((ctrl >> 4) & 7) * 2 + 1]
        i = s - frame * 14
        vals = []
        while i < 14 and o + len(vals) < count:
            byte = buf[p + 1 + (i >> 1)]
            n = nib[(byte >> 4) if not (i & 1) else (byte & 0xF)]
            v = ((n << shift) * 2048 + 1024 + c1 * h1 + c2 * h2) >> 11
            v = -32768 if v < -32768 else (32767 if v > 32767 else v)
            h2, h1 = h1, v
            vals.append(v)
            i += 1
        k = len(vals)
        out[o:o + k] = vals
        o += k
        s += k
    return out / 32768.0


# ---------------------------------------------------------------------- MIDI state
class Midi:
    """snd_midictrl.c for one sequencer instance: 16 channels of 134 controllers."""

    def __init__(self):
        self.ctrl = [bytearray(134) for _ in range(16)]
        self.pb_range = [2] * 16
        self.last_note = [0xFF] * 16
        for c in range(16):
            self.reset(c, True)

    def reset(self, ch, cold):
        if cold:
            self.ctrl[ch][:] = bytes(134)
            for k, v in COLD_CTRL.items():
                self.ctrl[ch][k] = v
        else:
            for k, v in WARM_CTRL.items():
                self.ctrl[ch][k] = v
        self.last_note[ch] = 0xFF

    def set(self, ch, ctrl, value):
        c = self.ctrl[ch]
        if ctrl == 6:
            if c[100] == 0 and c[101] == 0:
                self.pb_range[ch] = min(value, 24)
        elif ctrl == 96:
            if c[100] == 0 and c[101] == 0 and self.pb_range[ch]:
                self.pb_range[ch] -= 1
        elif ctrl == 97:
            if c[100] == 0 and c[101] == 0 and self.pb_range[ch] < 24:
                self.pb_range[ch] += 1
        c[ctrl] = value & 0x7F

    def set14(self, ch, ctrl, value):
        if ctrl < 64:
            self.set(ch, ctrl & 31, value >> 7)
            self.set(ch, (ctrl & 31) + 32, value & 0x7F)
        elif ctrl in (128, 129, 132, 133):
            self.set(ch, ctrl & 0xFE, value >> 7)
            self.set(ch, (ctrl & 0xFE) + 1, value & 0x7F)
        else:
            self.set(ch, ctrl, value >> 7)

    def get(self, ch, ctrl):
        c = self.ctrl[ch]
        if ctrl < 0x40:
            return (c[ctrl & 31] << 7) | c[(ctrl & 31) + 32]
        if ctrl < 0x46:
            return 0 if c[ctrl] < 0x40 else 0x3FFF
        if 0x60 <= ctrl < 0x66:
            return 0
        if ctrl in (0x80, 0x81, 0x84, 0x85):
            return (c[ctrl & 0xFE] << 7) | c[(ctrl & 0xFE) + 1]
        return c[ctrl] << 7

    # the default CTRL_DEST inputs from inpInit
    def volume(self, ch):
        return (self.get(ch, 7) * self.get(ch, 11)) >> 14

    def bipolar(self, ch, ctrl):
        t = self.get(ch, ctrl) - 0x2000
        t = -0x2000 if t < -0x2000 else (0x1FFF if t > 0x1FFF else t)
        return t + 0x2000


# -------------------------------------------------------------------------- ADSR
class Adsr:
    """synth_adsr.c, linear mode (the only mode the m0 banks use), 1 ms steps."""
    __slots__ = ("a", "d", "s", "r", "state", "cnt", "vol", "delta")

    def __init__(self):
        self.default()
        self.state, self.cnt, self.vol, self.delta = 3, 0, 0x7FFF0000, 0

    def default(self):
        self.a, self.d, self.s, self.r = 0, 0, 0x7FFF, 0

    def setup(self):
        self.state = 0
        return self._change()

    def _change(self):
        if self.state == 0:
            if self.a:
                self.cnt, self.state, self.vol = self.a, 1, 0
                self.delta = 0x7FFF0000 // self.a
                return False
            self.state = 1
        if self.state == 1:
            if self.d:
                self.cnt, self.state, self.vol = self.d, 2, 0x7FFF0000
                self.delta = -((0x7FFF0000 - (self.s << 16)) // self.d)
                return False
            self.state = 2
        if self.state == 2:
            if self.s:
                self.state, self.vol, self.delta = 3, self.s << 16, 0
                return False
            self.vol = 0
            return True
        if self.state == 4:
            self.vol = 0
            return True
        return False

    def release(self, rtime=None):
        rtime = self.r if rtime is None else rtime
        self.state = 4
        if rtime == 0:
            self.cnt, self.delta = 1, 0
            return
        self.cnt = rtime
        self.delta = -(self.vol // rtime)

    def step(self):
        """One ms.  Returns True when the voice is done."""
        if self.state == 3:
            return False
        self.vol += self.delta
        self.cnt -= 1
        if self.cnt <= 0:
            return self._change()
        return False


# ------------------------------------------------------------------------- voices
class Voice:
    """A SYNTH_VOICE (macro VM state) and its DSPvoice (sample playback) in one."""

    def __init__(self, syn, macro, step, key, vol, pan, midi, track, ticks_per_sec):
        self.syn = syn
        self.macro_id = macro
        self.steps = syn.bank.macros.get(macro)
        self.cur = step
        self.stack = []
        self.org_note = self.cur_note = key
        self.detune = 0
        self.midi = midi
        self.track = track
        self.tps = ticks_per_sec
        self.setup_vol, self.setup_pan = vol, pan
        self.init = True
        self.alive = self.steps is not None      # macro not ended
        # macro run state
        self.keyed_off = False       # cFlags 8
        self.wait_keyoff = False     # cFlags 4
        self.wait_smpend = False     # cFlags 0x40000
        self.wait = 0                # 0 = runnable, -1 = forever, else realTime
        self.traps = [None, None, None]
        self.adsr_set = False        # cFlags 0x100
        self.pending_start = False   # cFlags 0x20
        self.pending_keyoff = False  # cFlags 0x80
        self.started = False         # cFlags 0x10
        self.pedal_held = False      # cFlags 0x10000000000: CC 64 down
        self.keyoff_held = False     # cFlags 0x40000000000: a key-off the pedal holds
        # voice allocation (synthvoice.c); Synth.start fills these in
        self.slot = -1
        self.prio = 0
        self.alloc_id = macro
        self.block = False
        self.age = 0x75300000
        self.age_speed = 0x400
        # synth parameters
        self.volume = vol << 16
        self.org_volume = self.volume
        self.panning = pan << 16
        self.env = None              # (current, target, delta per ms)
        self.pb_lo = self.pb_hi = syn.midi.pb_range[midi]
        self.vib = None              # (key range, cent range, period, modctl)
        self.vib_time = 0
        self.s_info = None
        self.src_set = False         # cFlags 0x80000000000: SRCModeSelect ran
        self.src = 1                 # SRC_COEF row (MusyX default: polyphase, 12 kHz)
        self.src_none = False        # srcSelect 2: no resampling, pitch ignored
        # hw voice
        self.hw_active = False
        self.sample = None
        self.pcm = None
        self.loop = None
        self.pos = 0.0
        self.ratio = 0.0
        self.adsr = Adsr()
        self.gain_l = self.gain_r = 0.0
        self.base_l = self.base_r = 0.0
        self.gl = None               # ADSR level at the 6 ms boundaries of a frame
        self.touched = False         # ADSR changed outside a step this ms
        self._pitch_key = self._vol_key = None

    # -- macro VM (synthmacros.c macHandleActive)
    def run(self, now):
        steps = self.steps
        if self.init:
            self.init = False
            self.wait_time = self.mac_start = now
            ln = self.syn.midi.last_note[self.midi]
            self.last_note = self.org_note if ln == 0xFF else ln
            self.syn.midi.last_note[self.midi] = self.org_note
        for _ in range(32):
            if not self.alive or self.cur >= len(steps):
                self._end()
                return
            p0, p1 = steps[self.cur]
            self.cur += 1
            op = p0 & 0x7F
            if self._exec(op, p0, p1, now):
                return

    def _goto(self, p0, p1):
        m = self.syn.bank.macros.get((p0 >> 16) & 0xFFFF)
        if m is not None:
            self.steps = m
            self.cur = p1 & 0xFFFF
            return True
        return False

    def _ticks(self, t):
        return ((((t << 16) // self.tps) * 1000) // 32) if self.tps else 0

    def _wait(self, p0, p1, now):
        ms = (p1 >> 16) & 0xFFFF
        if not ms:
            return False
        if (p0 >> 8) & 1:
            if self.keyed_off:
                if not self.pedal_held:
                    return False
                self.keyoff_held = True
            self.wait_keyoff = True
        else:
            self.wait_keyoff = False
        if (p0 >> 24) & 1:
            if not self.pending_start and not self.hw_active:
                return False
            self.wait_smpend = True
        else:
            self.wait_smpend = False
        if (p0 >> 16) & 1:
            ms = self.syn.rand() % ms
        if ms != 0xFFFF:
            w_ms = (p1 >> 8) & 1
            t = ms * MS if w_ms else self._ticks(ms)
            if w_ms:
                w = (self.mac_start + t) if p1 & 1 else (now + t)
            else:
                w = t if p1 & 1 else (self.wait_time + t)
            if w <= now:
                self.wait_time = w
                return False
            self.wait = w
        else:
            self.wait = -1
        return True

    def _exec(self, op, p0, p1, now):
        syn = self.syn
        if op in (0x00, 0x01):                                   # End / Stop
            self._end()
            return True
        if op == 0x04 or op == 0x07:                             # Wait / WaitMs
            if op == 0x07:
                p1 |= 0x100
            return self._wait(p0, p1, now)
        if op == 0x06:                                           # Goto
            self._goto(p0, p1)
            return False
        if op == 0x25:                                           # Gosub
            ret = (self.steps, self.cur)
            if self._goto(p0, p1):
                self.stack = (self.stack + [ret])[-4:]
            return False
        if op == 0x24:                                           # Return
            if self.stack:
                self.steps, self.cur = self.stack.pop()
            return False
        if op == 0x02:                                           # IfKey
            if self.cur_note >= ((p0 >> 8) & 0xFF):
                self._goto(p0, p1)
            return False
        if op == 0x03:                                           # IfVelocity
            if ((self.volume >> 16) & 0xFF) >= ((p0 >> 8) & 0xFF):
                self._goto(p0, p1)
            return False
        if op == 0x13:                                           # IfRandom
            if (syn.rand() & 0xFF) >= ((p0 >> 8) & 0xFF):
                self._goto(p0, p1)
            return False
        if op == 0x10:                                           # StartSample
            self._start_sample(p0, p1)
            return False
        if op == 0x5A:                                           # SRCModeSelect
            typ, coef = (p0 >> 8) & 0xFF, (p0 >> 16) & 0xFF
            self.src = SRC_LINEAR if typ == 1 else min(coef, 2)
            self.src_none = typ == 2
            self.src_set = True
            return False
        if op == 0x11:                                           # StopSample
            if self.hw_active:
                self.adsr.release(10)
                self.touched = True
            return False
        if op == 0x12:                                           # KeyOff
            self.pending_keyoff = True
            self._event()
            return False
        if op == 0x0C:                                           # SetADSR
            self._set_adsr(p0)
            return False
        if op in (0x0F, 0x14):                                   # Envelope / FadeIn
            self._envelope(p0, p1, self.volume if op == 0x0F else 0)
            return False
        if op == 0x0D:                                           # ScaleVolume
            scale = (p0 >> 8) & 0xFF
            base = self.volume if not ((p1 >> 8) & 0xFF) else self.org_volume
            v = (base * scale) // 0x7F + (((p0 >> 16) & 0xFF) << 16)
            self.volume = self._curve(min(v, 0x7F0000), ((p0 >> 24) & 0xFF) | ((p1 & 0xFF) << 8))
            return False
        if op in (0x18, 0x19, 0x1A):                             # AddKey / SetKey / LastKey
            k = _s8(p0 >> 8)
            if op == 0x18:
                n = (self.cur_note + k) if not ((p0 >> 24) & 0xFF) else self.org_note + k
            elif op == 0x19:
                n = (p0 >> 8) & 0x7F
            else:
                n = self.last_note + k
            self.cur_note = 0 if n < 0 else (0x7F if n > 0x7F else n)
            self.detune = _s8(p0 >> 16)
            return self._wait(4, p1, now)
        if op == 0x1C:                                           # Vibrato
            t = (p1 >> 16) & 0xFFFF
            t = t * MS if (p1 >> 8) & 1 else self._ticks(t)
            if t:
                kr, cr = _s8(p0 >> 8), _s8(p0 >> 16)
                if kr < 0:
                    cr, kr, cur = abs(cr), -kr, t // 2
                elif cr < 0:
                    if kr == 0:
                        cr, cur = -cr, t // 2
                    else:
                        kr, cr, cur = kr - 1, 100 - cr, 0
                else:
                    cur = 0
                self.vib = (kr, cr, t, bool((p0 >> 24) & 3))
                self.vib_time = cur
            else:
                self.vib = None
            return False
        if op == 0x33:                                           # PitchWheelRange
            self.pb_hi = (p0 >> 8) & 0xFF
            self.pb_lo = (p0 >> 16) & 0xFF
            return False
        if op == 0x0B:                                           # PianoPan
            d = (self.cur_note << 16) - (((p0 >> 16) & 0xFF) << 16)
            d = (d * _s8(p0 >> 8)) >> 7
            d += ((p0 >> 24) & 0xFF) << 16
            self.panning = max(0, min(0x7F0000, d))
            return False
        if op == 0x0E:                                           # Panning (instant)
            self.panning = ((p0 >> 8) & 0xFF) << 16
            return False
        if op == 0x28:                                           # TrapEvent
            m = syn.bank.macros.get((p0 >> 16) & 0xFFFF)
            if m is not None:
                t = min((p0 >> 8) & 0xFF, 2)
                self.traps[t] = (m, p1 & 0xFFFF)
                if t == 0 and self.keyed_off and self.pedal_held:
                    self.keyoff_held = True
            return False
        if op == 0x30:                                           # AddAgeCount
            age = (self.age >> 15) + _s16(p0 >> 16)
            self.age = 0 if age < 0 else (0x7FFF8000 if age > 0xFFFF else age * 0x8000)
            return False
        if op == 0x31:                                           # SetAgeCount
            self.age = ((p0 >> 16) & 0xFFFF) << 15
            return False
        if op == 0x38:                                           # AgeCntSpeed
            self.age_speed = (self.age >> 8) // p1 if p1 else 0
            return False
        if op == 0x39:                                           # AgeCntVel
            age = ((((self.volume >> 16) & 0xFF) * (p1 & 0xFFFF)) >> 7) + ((p0 >> 16) & 0xFFFF)
            self.age = 0x75300000 if age > 60000 else age * 0x8000
            return False
        if op == 0x36:                                           # SetPriority
            syn.set_priority(self, (p0 >> 8) & 0xFF)
            return False
        if op == 0x37:                                           # AddPriority
            prio = _s16(self.prio + _s16(p0 >> 16))
            syn.set_priority(self, max(0, min(0xFF, prio)))
            return False
        if op == 0x29:                                           # UntrapEvent
            self.traps[min((p0 >> 8) & 0xFF, 2)] = None
            return False
        if op not in _NOOPS:
            syn.unhandled[OPNAMES.get(op, hex(op))] = \
                syn.unhandled.get(OPNAMES.get(op, hex(op)), 0) + 1
        return False

    @staticmethod
    def _curve(vol, curve):
        return vol    # volume curves are unused by the m0 banks (curve == 0xFFFF)

    def _envelope(self, p0, p1, start):
        t = (p1 >> 16) & 0xFFFF
        t = t * MS if (p1 >> 8) & 1 else self._ticks(t)
        ms = max(t // MS, 1)
        tv = (self.volume * ((p0 >> 8) & 0xFF)) >> 7
        tv = min(tv + (((p0 >> 16) & 0xFF) << 16), 0x7F0000)
        self.env = [start, tv, int((tv - start) / ms)]
        self.volume = start

    def _set_adsr(self, p0):
        c = self.syn.bank.curves.get((p0 >> 8) & 0xFFFF)
        if c is None or len(c) < 8:
            return
        if (p0 >> 24) & 0xFF:
            self.syn.unhandled["SetADSR(DLS)"] = self.syn.unhandled.get("SetADSR(DLS)", 0) + 1
            return
        a, d, s, r = struct.unpack_from("<HHHH", c, 0)
        self.adsr.a, self.adsr.d, self.adsr.r = a, d, r
        self.adsr.s = min(s << 3, 0x7FFF)
        self.adsr_set = True
        if self.hw_active:
            self.touched = True
            if self.adsr.setup():
                self._hw_done()

    def _start_sample(self, p0, p1):
        sid = (p0 >> 8) & 0xFFFF
        s = self.syn.bank.samples.get(sid)
        if s is None:
            k = f"missing sample {sid:#06x}"
            self.syn.unhandled[k] = self.syn.unhandled.get(k, 0) + 1
            return
        mode = (p0 >> 24) & 0xFF
        if mode == 0:
            off = p1
        elif mode == 1:
            off = ((0x7F - ((self.volume >> 16) & 0xFF)) & 0xFF) * p1 // 0x7F
        elif mode == 2:
            off = ((self.volume >> 16) & 0xFF) * p1 // 0x7F
        else:
            off = 0
        off = min(off, s["length"] - 1)
        if not self.src_set:         # hwInitSamplePlayback(setSRC): polyphase, 12 kHz
            self.src, self.src_none = 1, False
        self.pcm = self.syn.bank.pcm(sid)
        self.loop = s["_loop"]
        self.length = s["length"]
        if self.loop is not None:
            ls, le = self.loop
            self.mix_le, self.mix_ll, self.mix_last = le, le - ls, np.inf
        else:
            self.mix_le, self.mix_ll, self.mix_last = 1e15, 1, s["length"] - 1
        self.sample = s
        self.s_info = s["info"]
        self.pos = float(off)
        if not self.adsr_set:
            self.adsr.default()
        self.pending_start = True
        self._event()

    def _event(self):
        """synth.c EventHandler, run immediately."""
        self.pedal_state(self.syn.midi.get(self.midi, 64) > 0x1F80)
        if self.pending_start:
            self.pending_start = False
            self.started = True
            self.hw_active = True
            self.base_l = self.base_r = None
            self.touched = True
            if self.adsr.setup():
                self._hw_done()
        if self.pending_keyoff and self.started:
            self.pending_keyoff = False
            self.started = False
            if self.hw_active:
                self.adsr.release()
                self.touched = True

    def _hw_done(self):
        self.hw_active = False
        self.touched = True
        if not self.alive:
            return
        # macSampleEndNotify: a trap on event 1, else wake a sample-end wait
        if self.wait and self._trap(1):
            return
        if self.wait and self.wait_smpend:
            self._wake()

    def _trap(self, t):
        tr = self.traps[t]
        if tr is None:
            return False
        self.traps[t] = None
        self.steps, self.cur = tr
        self._wake()
        return True

    def _wake(self):
        self.wait = 0
        self.wait_time = self.syn.now
        self.wait_keyoff = self.wait_smpend = False
        self.syn.runnable.append(self)

    def key_off(self):
        """macSetExternalKeyoff (the sequencer's note end).  With the pedal down the
        key-off is only noted; `pedal_state` delivers it when the pedal lifts."""
        self.keyed_off = True
        if not self.alive:
            return
        if self.pedal_held:
            self.keyoff_held = True
            return
        if self._trap(0):
            return
        if self.wait and self.wait_keyoff:
            self._wake()

    def pedal_state(self, hold):
        """macSetPedalState: EventHandler polls the channel's pedal (> 0x1F80)."""
        if hold:
            self.pedal_held = True
            return
        if self.alive and self.keyoff_held:
            if not self._trap(0) and self.wait and self.wait_keyoff:
                self._wake()
        self.pedal_held = self.keyoff_held = False

    def _end(self):
        """mcmdEndOfMacro: the macro is done and the voice goes back on the free list;
        its sample (a release tail, say) plays on until the voice is reused."""
        if self.alive:
            self.alive = False
            self.syn.voice_free(self)

    def cut(self):
        """Stolen or reused: macMakeInactive + hwBreak, the sample stops now."""
        self.alive = False
        self.wait = 0
        if self.hw_active:
            self.hw_active = False
            self.touched = True

    # -- LowPrecisionHandler + ZeroOffsetHandler, once per DSP frame
    def update(self, dt, chan):
        """chan: this frame's (volume, pitch bend, modulation, pan) for the channel."""
        cvol, cpb, cmod, cpan = chan
        if self.alive and self.age:
            age = (self.age - self.age_speed * dt) & 0xFFFFFFFF
            self.age = 0 if age & 0x80000000 else age
        if self.env is not None:
            cur, tgt, d = self.env
            cur += d * (dt // MS)
            if (d < 0 and tgt >= cur) or (d >= 0 and tgt <= cur):
                cur = tgt
                self.env = None
            else:
                self.env[0] = cur
            self.volume = cur
        # pitch
        if self.s_info is not None:
            vib = self.vib
            key = (self.cur_note, self.detune, cpb, self.pb_lo, self.pb_hi,
                   self.s_info) if vib is None else None
            if key is None or key != self._pitch_key:
                self._pitch_key = key
                cents = self.cur_note * 65536 + (self.detune * 65536) // 100
                pb = cpb - 0x2000
                if pb:
                    cents += (self.pb_lo if pb < 0 else self.pb_hi) * pb * 8
                if vib is not None:
                    kr, cr, period, modctl = vib
                    self.vib_time += dt
                    ang = ((self.vib_time % period) * 16) // max(period // 256, 1)
                    off = _sin(ang)
                    vrange = kr * 256 + (cr * 256) // 100
                    if modctl:
                        off = (off * ((cmod >> 7) & 0x1FF)) >> 7
                    cents += (vrange * off) >> 4
                okey = self.s_info >> 24
                rate = self.s_info & 0xFFFFFF
                ratio = rate / MIX_RATE * 2.0 ** ((cents / 65536.0 - okey) / 12.0)
                self.ratio = 1.0 if self.src_none else min(ratio, 0x3FFF / 4096)
        # volume and pan
        key = (self.volume, cvol, self.panning, cpan)
        if key == self._vol_key:
            return
        self._vol_key = key
        post = self.volume / (8192 * 1016) * cvol / 16383.0
        if post > 1.0:
            post = 1.0
        pan = self.panning + (cpan - 8192) * 0x200
        pan = 0 if pan < 0 else (0x7F0000 if pan > 0x7F0000 else pan)
        p = (pan - 0x10000 if pan > 0x10000 else 0) * 2.4220301e-07
        i = int(post * 127)
        f = post * 127 - i
        v = (1 - f) * VOL_LIST[i] + f * VOL_LIST[i + 1]
        self.gain_r = v * _pan(p)
        self.gain_l = v * _pan(2.0 - p)


# one DSP frame: interpolation weights from the 6 ms-boundary ADSR levels to FRAME
# samples, and the 0..1 ramp the per-frame volume/pan changes are smoothed over
_T = np.arange(FRAME) / FRAME
_W = np.zeros((6, FRAME))
for _k in range(FRAME):
    _x = _k * FRAME_MS / FRAME
    _j = int(_x)
    _W[_j, _k] = 1 - (_x - _j)
    _W[_j + 1, _k] = _x - _j
_AR = np.arange(FRAME, dtype=np.float64)


def mix_frame(bank, voices, out):
    """The DSP for one frame: 4-tap resample every playing voice out of the bank
    buffer at once, apply its per-ms ADSR and its (smoothed) L/R volume, sum."""
    act = [v for v in voices if v.pcm is not None and v.gl is not None]
    if not act:
        return
    n = len(act)
    pos = np.fromiter((v.pos for v in act), np.float64, n)
    ratio = np.fromiter((v.ratio for v in act), np.float64, n)
    base = np.fromiter((v.pcm for v in act), np.int64, n)
    le = np.fromiter((v.mix_le for v in act), np.float64, n)
    ll = np.fromiter((v.mix_ll for v in act), np.float64, n)
    last = np.fromiter((v.mix_last for v in act), np.float64, n)
    src = np.fromiter((v.src for v in act), np.int64, n)
    g = np.array([v.gl for v in act])
    for v in act:
        if v.base_l is None:
            v.base_l, v.base_r = v.gain_l, v.gain_r
    bl = np.fromiter((v.base_l for v in act), np.float64, n)
    br = np.fromiter((v.base_r for v in act), np.float64, n)
    gl = np.fromiter((v.gain_l for v in act), np.float64, n)
    gr = np.fromiter((v.gain_r for v in act), np.float64, n)

    P = pos[:, None] + ratio[:, None] * _AR
    over = P >= le[:, None]
    if over.any():
        P = np.where(over, le[:, None] + np.mod(P - le[:, None], ll[:, None]), P)
    live = P < last[:, None]
    P = np.minimum(P, last[:, None])
    idx = P.astype(np.int64)
    c = SRC_COEF[src[:, None], ((P - idx) * 128).astype(np.int64)]    # (n, FRAME, 4)
    lo = np.maximum(idx - 1, 0) + base[:, None]       # the sample before the first
    idx += base[:, None]
    buf = bank.buf
    x = (buf[lo] * c[..., 0] + buf[idx] * c[..., 1] + buf[idx + 1] * c[..., 2]
         + buf[idx + 2] * c[..., 3])
    G = (g @ _W) * live
    x *= G
    out[0] += (x * (bl[:, None] + (gl - bl)[:, None] * _T)).sum(axis=0)
    out[1] += (x * (br[:, None] + (gr - br)[:, None] * _T)).sum(axis=0)

    newpos = pos + ratio * FRAME
    for i, v in enumerate(act):
        v.base_l, v.base_r = v.gain_l, v.gain_r
        p = newpos[i]
        if p >= v.mix_le:
            p = v.mix_le + (p - v.mix_le) % v.mix_ll
        v.pos = p
        if p >= v.mix_last and v.hw_active:
            v._hw_done()


def _pan(p):
    i = int(p)
    f = p - i
    if i >= 3:
        return PAN_TAB[3]
    return (1 - f) * PAN_TAB[i] + f * PAN_TAB[i + 1]


def _sin(angle):
    a = angle & 0xFFF
    if a < 1024:
        return SIN_TAB[a]
    if a < 2048:
        return SIN_TAB[1023 - (a & 1023)]
    if a < 3072:
        return -SIN_TAB[a & 1023]
    return -SIN_TAB[1023 - (a & 1023)]


# ----------------------------------------------------------------------- sequencer
class Song:
    """seq.c for one song (one section; every m0 song has info flags 0)."""

    def __init__(self, syn, index):
        bank = syn.bank
        self.syn = syn
        base, end = bank.songs[index]
        self.b = bank.info
        self.base = base
        b = self.b
        self.song_id, chans = bank.setups[index]
        ttab, ptab, tmtab, mtrack, info = struct.unpack_from(">IIIII", b, base)
        self.loop_point = _u32(b, base + 0x14)
        if info & 0x80000000:
            raise ValueError("multi-section songs are not supported")
        bpm = info & 0x0FFFFFFF
        self.bpm = bpm if info & 0x40000000 else bpm << 10
        self.bpm_flag = bool(info & 0x40000000)
        self.ptab = base + ptab
        self.tm = b[base + tmtab:base + tmtab + 64]
        self.mtrack = base + mtrack if mtrack else None
        self.mt_addr = self.mtrack
        self.tracks = []
        for i in range(64):
            o = _u32(b, base + ttab + i * 4)
            self.tracks.append(base + o if o else None)
        self.track_base = list(self.tracks)
        self.pat = [None] * 64
        self.time = [[0, 0], [0, 0]]       # (high ticks, low 16.16 fraction) x2
        self.tindex = 0
        self.notes = []                    # [end tick, timeline, [voices]]
        self.events = []                   # sorted [time, seq, track, type, data]
        self._seq = 0
        self.loops = 0
        self.loop_at = []                  # realTime of each loop
        self.loop_point_at = 0 if not self.loop_point else None
        self.done = False
        midi = syn.midi
        self.prg = [None] * 16
        self.midi_prio = [None] * 16       # seqMIDIPriority (CC 0x69/0x6A), None = 0xFFFF
        for c in range(16):
            midi.reset(c, True)
            midi.pb_range[c] = 2
        for c in range(16):
            prog, vol, pan, rev, cho = chans[c]
            self.program(prog, c)
            midi.set(c, 7, vol)
            midi.set(c, 10, pan)
            midi.set(c, 91, rev)
            midi.set(c, 93, cho)
        self.tps = self.bpm_tps()
        for t in range(64):
            self._next(t)

    def bpm_tps(self):
        return (((self.bpm >> 10) << 3) * 1536) // 240

    def program(self, prg, ch):
        """DoPrgChange: (macro/keymap/layer id, priority, maxVoices) from the page."""
        self.midi_prio[ch] = None
        page = self.syn.bank.drumpage if ch == 9 else self.syn.bank.normpage
        ent = page.get(prg)
        if ent is not None:
            self.prg[ch] = ent

    # -- GenerateNextTrackEvent
    def _push(self, t, typ, time, data=None):
        ev = [time, self._seq, t, typ, data]
        self._seq += 1
        lo, hi = 0, len(self.events)
        while lo < hi:
            m = (lo + hi) // 2
            if self.events[m][0] > time:
                hi = m
            else:
                lo = m + 1
        self.events.insert(lo, ev)

    def _next(self, t):
        b = self.b
        addr = self.tracks[t]
        if addr is None:
            return
        pa = self.pat[t]
        if pa is None or pa["addr"] is None:
            pat = _u16(b, addr + 8)
            if pat == 0xFFFF:
                self.tracks[t] = None
                return
            if pat == 0xFFFE:
                self._push(t, 3, _u32(b, addr))
                self.tracks[t] = self.track_base[t] + _u16(b, addr + 10) * 12
                return
            self._push(t, 4, _u32(b, addr), addr)
            self.tracks[t] = addr + 12
            return
        while True:
            a = pa["addr"]
            ptime = _u16(b, a) + pa["ltime"]
            if ptime >= pa["pb"][2] or ptime >= pa["mod"][2]:
                if pa["pb"][2] < pa["mod"][2]:
                    self._push(t, 2, pa["pb"][2] + pa["btime"])
                else:
                    self._push(t, 1, pa["mod"][2] + pa["btime"])
                return
            key, vel = b[a + 2], b[a + 3]
            if key == 0xFF and vel == 0xFF:
                pa["addr"] = None
                return self._next(t)
            pa["ltime"] = ptime
            if key & 0x80:
                pa["addr"] = a + 4
                break
            if (key | vel) == 0:
                pa["addr"] = a + 4
                continue
            pa["addr"] = a + 6
            break
        self._push(t, 0, ptime + pa["btime"], a)

    def _stream(self, rel):
        """InitStream: [next addr, delta, next time, value]."""
        if not rel:
            return [None, 0, 0x7FFFFFFF, 0]
        a, dt, dd = self._stream_value(self.base + rel)
        if a is None:
            return [None, 0, 0x7FFFFFFF, 0]
        return [a, dd, dt, 0]

    def _stream_value(self, a):
        b = self.b
        b1, b2 = b[a], b[a + 1]
        if b1 == 0x80 and b2 == 0:
            return None, 0, 0
        if b1 & 0x80:
            dt = ((b1 & 0x7F) << 8) | b2
            a += 2
        else:
            dt = b1
            a += 1
        b1, b2 = b[a], b[a + 1]
        if b1 & 0x80:
            v = ((b1 & 0x7F) << 8) | b2
            v |= (v & 0x4000) << 1
            v = v - 0x10000 if v & 0x8000 else v
            a += 2
        else:
            b1 |= (b1 & 0x40) << 1
            v = _s8(b1)
            a += 1
        return a, dt, v

    def _handle_stream(self, st):
        st[3] = (st[3] + st[1]) & 0xFFFF
        if st[0] is not None:
            a, dt, dd = self._stream_value(st[0])
            if a is not None:
                st[0], st[1] = a, dd
                st[2] += dt
            else:
                st[0], st[2] = None, 0x7FFFFFFF
        else:
            st[2] = 0x7FFFFFFF
        return st[3]

    # -- HandleEvent
    def _handle(self, ev):
        syn = self.syn
        midi = syn.midi
        b = self.b
        _time, _s, t, typ, data = ev
        if typ == 4:
            e = data
            pno = _u16(b, e + 8)
            pp = self.base + _u32(b, self.ptab + pno * 4)
            _hl, pbo, modo = struct.unpack_from(">III", b, pp)
            ch = self.tm[t]
            pa = {"addr": pp + 12, "ltime": 0, "btime": _u32(b, e), "entry": e,
                  "pb": self._stream(pbo), "mod": self._stream(modo), "midi": ch}
            pa["pb"][3] = 0x2000
            self.pat[t] = pa
            if b[e + 4] != 0xFF:
                self.program(b[e + 4], ch)
            if b[e + 5] != 0xFF:
                midi.set(ch, 7, b[e + 5])
        elif typ == 0:
            pa = self.pat[t]
            a = data
            key, vel = b[a + 2], b[a + 3]
            ch = pa["midi"]
            if key & 0x80:
                if vel == 0:
                    self.program(key & 0x7F, ch)
                elif vel == 1:
                    midi.set(ch, 0x82, key & 0x7F)
                elif vel & 0x80:
                    c = vel & 0x7F
                    if c == 0x79:
                        midi.reset(ch, False)
                    elif c == 0x7B:
                        for n in self.notes:
                            for v in n[2]:
                                v.key_off()
                        self.notes = []
                    elif c == 0x69:
                        self.midi_prio[ch] = key & 0x7F
                    elif c == 0x6A:
                        self.midi_prio[ch] = (key & 0x7F) + 0x80
                    elif c != 0x68:
                        midi.set(ch, c, key & 0x7F)
                        if c == 64:
                            syn.pedal(ch)
            else:
                prg = self.prg[ch]
                if prg is not None:
                    e = pa["entry"]
                    key = max(0, min(0x7F, key + _s8(b[e + 10])))
                    vel = max(0, min(0x7F, vel + _s8(b[e + 11])))
                    length = _u16(b, a + 4)
                    voices = syn.start(prg[0], key, vel, 64, ch, t, self.tps,
                                       prg[1], prg[2], self.midi_prio[ch])
                    if voices:
                        self.notes.append([ev[0] + length, self.tindex, voices])
        elif typ == 2:
            pa = self.pat[t]
            midi.set14(pa["midi"], 128, self._handle_stream(pa["pb"]))
        elif typ == 1:
            pa = self.pat[t]
            midi.set14(pa["midi"], 1, self._handle_stream(pa["mod"]))
        elif typ == 3:
            return True
        self._next(t)
        return False

    # -- seqHandle(256)
    def tick(self):
        if self.done:
            return
        syn = self.syn
        tl = self.time[self.tindex]
        if self.mt_addr is not None:
            b = self.b
            while True:
                mt = _u32(b, self.mt_addr)
                if mt == 0xFFFFFFFF or mt > tl[0]:
                    break
                v = _u32(b, self.mt_addr + 4)
                self.bpm = v if self.bpm_flag else v << 10
                self.tps = self.bpm_tps()
                self.mt_addr += 8
        td = self.bpm * MS / 40960000.0
        dlow, dhigh = int(math.fmod(td * 65536.0, 65536.0)), int(math.floor(td))
        # HandleTrackEvents
        events_active = True
        loop_flag = False
        while True:
            nxt = self.events[0][0] if self.events else 0
            if nxt > self.time[self.tindex][0]:
                break
            if not self.events:
                if not loop_flag:
                    events_active = False
                    break
                loop_flag = False
                old = self.tindex
                self.tindex ^= 1
                self.time[self.tindex] = [self.loop_point, self.time[old][1]]
                if self.mtrack is not None:
                    self.mt_addr = self.mtrack
                self.loops += 1
                self.loop_at.append(syn.now)
                for t in range(64):
                    self._next(t)
                continue
            ev = self.events.pop(0)
            if self._handle(ev):
                loop_flag = True
        # HandleNotes
        keep = []
        for n in self.notes:
            if n[0] <= self.time[n[1]][0]:
                for v in n[2]:
                    v.key_off()
            else:
                keep.append(n)
        self.notes = keep
        if self.loop_point_at is None and self.time[0][0] >= self.loop_point:
            self.loop_point_at = syn.now
        for i in (0, 1):
            x = self.time[i][1] + dlow
            self.time[i][1] = x & 0xFFFF
            self.time[i][0] += (x >> 16) + dhigh
        if not events_active and not self.notes:
            self.done = True


# ------------------------------------------------------------------ the cue lists
# The two dynamic battle scores.  `sndBgmRequestV(0, n, 4, id, 4, id, ...)` posts a
# list of song ids in BGM slot 4 -- the bank `/sound/m04%02d.samp` -- and the driver
# (`sndDrvTick`) plays entry 0 once, then cycles entries 1..n-1 for as long as the
# list stands.  A new multi-entry list stops the playing song at once
# (`sndSeqStop`) and starts its own entry 0, which is why every
# change leads with a short transition song.  A single-entry list fades the old
# song out over 500 ms instead, and cycles its one song.
#
# The lists and the state machine are `btlBgmSchedTask` (src/game/battle/
# stage/btl_stage_piece.c), the opening list `fldMovLoadStep` (fld_move.c) and
# the game-over retry (btl_main.c).  `fldBgmAltActive` selects the layout; the
# layout -> bank pairing is by song count (layout 0 uses ids 0..0xD, m0460 has 14
# songs; layout 1 uses 0..0xE, m0462 has 15), not by reading the bank number the
# game loads.
#
# Driver states: 2 = normal, 3 = losing, 4 = winning.  Every list is ids in order.
CUES = {
    "m0460": {                    # fldBgmAltActive != 1
        "layout": 0,
        "states": {"normal": [0, 1, 2, 3], "losing": [4, 5], "winning": [6, 7]},
        "start": {"normal": [9, 0, 1, 2, 3], "losing": [8, 4, 5]},
        "change": {
            "losing>normal": [0xA, 0, 1, 2, 3], "losing>winning": [0xB, 6, 7],
            "winning>losing": [8, 4, 5], "winning>normal": [9, 0, 1, 2, 3],
            "normal>losing": [0xC, 4, 5], "normal>winning": [0xD, 6, 7],
        },
    },
    "m0462": {                    # fldBgmAltActive == 1: no losing arrangement
        "layout": 1,
        "states": {"normal": [0, 1, 2, 3, 4, 5, 6, 7], "winning": [8, 9, 10, 11]},
        "start": {"normal": [0xC, 0, 1, 2, 3, 4, 5, 6, 7]},
        "change": {
            "normal>winning": [0xE, 8, 9, 10, 11],
            "winning>normal": [0xD, 0, 1, 2, 3, 4, 5, 6, 7],
        },
    },
}
CUE_RULES = (
    "Losing: a party member under 25% HP, or the party under 40% of its total "
    "(from losing, the way back needs everyone at 25% and the party at 75%); "
    "winning: the bosses under 50% of their HP (under 30% when "
    "coming out of losing).  The game checks this all the time.")


# --------------------------------------------------------------------------- synth
class Synth:
    def __init__(self, bank):
        self.bank = bank
        self.midi = Midi()
        self.voices = []
        self.runnable = []
        self.now = 0
        self.unhandled = {}
        self.peak_voices = 0
        self.steals = 0              # voices cut while their macro still ran
        self._rnd = 1
        # synthvoice.c: who holds each voice (macro running), whose sample each
        # voice's DSP channel is playing, the free list (voiceFree appends, voiceAllocate
        # takes the head), and the priority lists (voiceSetPriority puts a voice at the
        # head of its priority's list)
        self.slot_voice = [None] * VOICE_NUM
        self.slot_hw = [None] * VOICE_NUM
        self.free = list(range(VOICE_NUM))
        self.prio_list = {}
        self.running = 0

    def rand(self):
        self._rnd = (self._rnd * 2822053219) & 0xFFFFFFFF
        return (self._rnd >> 6) & 0xFFFF

    # -- synthvoice.c
    def set_priority(self, v, prio):
        """voiceSetPriority: a priority change moves the voice to the new list's head."""
        lst = self.prio_list.get(v.prio)
        if lst is not None and v.slot in lst:
            if v.prio == prio:
                return
            self._remove_priority(v)
        self.prio_list.setdefault(prio, []).insert(0, v.slot)
        v.prio = prio

    def _remove_priority(self, v):
        lst = self.prio_list.get(v.prio)
        if lst is not None and v.slot in lst:
            lst.remove(v.slot)
            if not lst:
                del self.prio_list[v.prio]

    def voice_free(self, v):
        """voiceFree: back on the free list; the DSP voice keeps playing."""
        s = v.slot
        if s < 0 or self.slot_voice[s] is not v:
            return
        self._remove_priority(v)
        v.prio = 0
        self.slot_voice[s] = None
        self.free.append(s)
        self.running -= 1

    def allocate(self, priority, max_voices, alloc_id):
        """voiceAllocate for a music voice (fxFlag 0; no SFX ever runs here)."""
        type_alloc = self.running >= MAX_MUSIC and VOICE_NUM > MAX_MUSIC
        sv = self.slot_voice
        prios = sorted(self.prio_list)
        voice = -1
        if MAX_MUSIC <= max_voices:
            skip = True
        else:
            skip = False
            num = 0
            pi = 0
            # the oldest voice of this program at or below `priority`
            while pi < len(prios) and priority >= prios[pi] and voice == -1:
                for i in self.prio_list[prios[pi]]:
                    o = sv[i]
                    if o.alloc_id != alloc_id:
                        continue
                    num += 1
                    if o.block or o.init:
                        continue
                    if voice == -1 or o.age < sv[voice].age:
                        voice = i
                pi += 1
            if num < max_voices:
                while pi < len(prios) and num < max_voices:
                    num += sum(1 for i in self.prio_list[prios[pi]]
                               if sv[i].alloc_id == alloc_id)
                    pi += 1
                skip = num < max_voices
        if skip:
            if self.free and not type_alloc:
                voice = self.free.pop(0)
                self.running += 1
                return voice
            if not prios or priority < prios[0]:
                return -1
            voice = -1
            for p in prios:
                if priority < p or voice != -1:
                    break
                for i in self.prio_list[p]:
                    o = sv[i]
                    if o.block or o.init:
                        continue
                    if voice == -1 or sv[voice].age > o.age:
                        voice = i
            if voice == -1 or sv[voice].prio > priority:
                return -1
        return voice

    def _mac_start(self, oid, prio, max_voices, alloc_id, key, vol, pan, midi, track,
                   tps, midi_prio):
        """macStart: allocate a voice (stealing one if it must), then start the macro."""
        if midi_prio is not None:
            prio = midi_prio
        s = self.allocate(prio, max_voices, alloc_id)
        if s < 0:
            return None
        old = self.slot_voice[s]
        if old is not None:          # stolen while its macro ran
            old.cut()
            self.steals += 1
        tail = self.slot_hw[s]
        if tail is not None and tail is not old:
            tail.cut()               # a free voice still sounding its release
        v = Voice(self, oid, 0, key, vol, pan, midi, track, tps)
        v.slot = s
        v.alloc_id = alloc_id
        self.slot_voice[s] = v
        self.slot_hw[s] = v
        if old is not None:
            # the voice keeps its place in the priority lists: voiceSetPriority only
            # moves it if the priority differs
            v.prio = old.prio
            old.slot = -1
        self.set_priority(v, prio)
        self.voices.append(v)
        self.runnable.append(v)
        return v

    def start(self, oid, key, vol, pan, midi, track, tps, prio=0, max_voices=0xFF,
              midi_prio=None, alloc_id=None):
        """synthStartSound: a macro, keymap (0x4000) or layer (0x8000) id.  The voices
        a keymap or layer starts are blocked from stealing each other until it is done
        (StartLayer `block`, unblockAllAllocatedVoices)."""
        top = alloc_id is None
        if top:
            alloc_id = oid
        kind = oid & 0xC000
        out = []
        have = (self.bank.macros if kind == 0 else
                self.bank.keymaps if kind == 0x4000 else self.bank.layers)
        if oid not in have:
            k = f"missing object {oid:#06x}"
            self.unhandled[k] = self.unhandled.get(k, 0) + 1
            return out
        if kind == 0:
            v = self._mac_start(oid, prio, max_voices, alloc_id, key, vol, pan, midi,
                                track, tps, midi_prio)
            if v is not None:
                out.append(v)
        elif kind == 0x4000:
            km = self.bank.keymaps.get(oid)
            if km:
                e = km[key & 0x7F]
                if e[0] != 0xFFFF and (e[0] & 0xC000) != 0x4000:
                    p = pan if e[2] & 0x80 else max(0, min(0x7F, e[2] - 0x40 + pan))
                    k = max(0, min(0x7F, key + e[1]))
                    pr = max(0, min(0xFF, prio + e[3]))
                    out += self.start(e[0], k, vol, p, midi, track, tps, pr, max_voices,
                                      midi_prio, alloc_id)
        else:
            for (lid, klo, khi, tr, lvol, lprio, lpan) in self.bank.layers.get(oid, ()):
                if lid == 0xFFFF or klo > key or khi < key:
                    continue
                k = max(0, min(0x7F, key + tr))
                p = 0x80 if lpan & 0x80 else max(0, min(0x7F, lpan - 0x40 + pan))
                prio = max(0, min(0xFF, prio + lprio))   # StartLayer accumulates it
                got = self.start(lid, k, (vol * lvol) // 0x7F, p, midi, track, tps, prio,
                                 max_voices, midi_prio, alloc_id)
                for v in got:
                    v.block = True
                out += got
        if top:
            for v in out:
                v.block = False
        return out

    def pedal(self, ch):
        """A CC 64 change: EventHandler runs for every voice on the channel."""
        hold = self.midi.get(ch, 64) > 0x1F80
        for v in self.voices:
            if v.midi == ch:
                v.pedal_state(hold)

    def tick(self):
        """synthHandle(256): wake timed waits, run runnable macros, 1 ms of ADSR."""
        now = self.now
        for v in self.voices:
            if v.wait > 0 and v.wait <= now:
                v.wait_time = v.wait
                v.wait = 0
                v.wait_keyoff = v.wait_smpend = False
                self.runnable.append(v)
        run, self.runnable = self.runnable, []
        seen = set()
        for v in run:
            if id(v) in seen or v.wait:
                continue
            seen.add(id(v))
            if v.alive:
                v.run(now)
        self.now += MS

    def frame_start(self):
        for v in self.voices:
            if v.hw_active:
                v.gl = [v.adsr.vol / 0x7FFF0000, None, None, None, None, None]
            else:
                v.gl = None
            v.touched = False

    def adsr_ms(self, k):
        """One ms of DSP envelope; records the level at boundary k (1..5) for every
        voice whose level can have moved."""
        for v in self.voices:
            if v.hw_active:
                a = v.adsr
                if a.state != 3:
                    if a.step():
                        v._hw_done()
                elif not v.touched:
                    continue
                if v.gl is None:
                    v.gl = [0.0] * k + [None] * (6 - k)
                v.gl[k] = a.vol / 0x7FFF0000 if v.hw_active else 0.0
                v.touched = False
            elif v.touched:
                if v.gl is not None:
                    v.gl[k] = 0.0
                v.touched = False

    def frame_end(self):
        for v in self.voices:
            gl = v.gl
            if gl is not None:
                last = gl[0]
                for k in range(1, 6):
                    if gl[k] is None:
                        gl[k] = last
                    else:
                        last = gl[k]

    def reap(self):
        self.voices = [v for v in self.voices if v.alive or v.hw_active]
        self.peak_voices = max(self.peak_voices, len(self.voices))


# -------------------------------------------------------------------------- render
def render(bank, index, max_seconds=900.0, tail_seconds=4.0, progress=None):
    """Render song `index` of `bank` (a Bank or a name).

    Returns (float32 array (N, 2) at MIX_RATE, meta).  meta:
      song_id, bpm, seconds, peak, peak_voices, unhandled {opcode: count},
      end       sample where the sequence stopped (None if it loops), the point a
                cue list starts the next song; the release tail runs past it
      loop      [start, end) samples of one clean loop body, or None.  For a
                looping song the PCM is `intro + body`, and the body is the second
                pass: its first notes carry the previous pass's release tails, so it
                loops onto itself without a cut, and it runs with the controller
                state a pass leaves behind -- pass 1 starts from the MIDI setup
                instead and is audibly not the same audio (measured on m0367 song 1:
                ~2 ms timing drift plus content differences; not a clean shift).
    """
    if isinstance(bank, str):
        bank = Bank(bank, shared=SHARED_BANK)
    syn = Synth(bank)
    song = Song(syn, index)
    frames = []
    max_frames = int(max_seconds * 1000 / FRAME_MS)
    end_frame = None
    tail_frames = int(tail_seconds * 1000 / FRAME_MS)
    loop_frames = []
    midi = syn.midi
    for fno in range(max_frames):
        # 5 x (seqHandle + synthHandle), recording each voice's ADSR per ms
        syn.frame_start()
        for ms in range(FRAME_MS):
            song.tick()
            if song.loops and len(loop_frames) < song.loops:
                loop_frames.append((fno, ms))
            syn.tick()
            syn.adsr_ms(ms + 1)
        syn.frame_end()
        buf = np.zeros((2, FRAME), np.float64)
        chans = {}
        dt = FRAME_MS * MS
        for v in syn.voices:
            c = chans.get(v.midi)
            if c is None:
                ch = v.midi
                c = chans[ch] = (midi.volume(ch), midi.bipolar(ch, 128),
                                 midi.bipolar(ch, 1), midi.bipolar(ch, 10))
            v.update(dt, c)
        mix_frame(bank, syn.voices, buf)
        syn.reap()
        frames.append(buf)
        if progress and fno % 2000 == 0:
            progress(fno * FRAME_MS / 1000)
        if song.done and end_frame is None:
            end_frame = fno + 1
        if end_frame is not None and (not syn.voices or fno >= end_frame + tail_frames):
            break
        if song.loops >= 2:
            break
    pcm = np.concatenate(frames, axis=1).T.astype(np.float32)
    meta = {"bank": bank.name, "song": index, "song_id": bank.setups[index][0],
            "bpm": round((song.bpm >> 10), 2), "unhandled": syn.unhandled,
            "peak_voices": syn.peak_voices, "steals": syn.steals,
            "loop": None, "end": None}
    if loop_frames:
        a1 = loop_frames[0][0] * FRAME + loop_frames[0][1] * FRAME // FRAME_MS
        s0 = (song.loop_point_at or 0) * MIX_RATE // (1000 * MS)
        s0 = min(s0, a1)
        if len(loop_frames) > 1:
            a2 = loop_frames[1][0] * FRAME + loop_frames[1][1] * FRAME // FRAME_MS
            body = pcm[a1:a2]
        else:                     # max_seconds ran out inside pass 2
            body = pcm[s0:a1]
        pcm = np.concatenate([pcm[:s0], body])
        meta["loop"] = [s0, s0 + len(body)]
    else:
        meta["end"] = end_frame * FRAME if end_frame is not None else len(pcm)
    meta["samples"] = len(pcm)
    meta["seconds"] = round(len(pcm) / MIX_RATE, 2)
    meta["peak"] = round(float(np.abs(pcm).max()) if len(pcm) else 0.0, 4)
    return pcm, meta


def wav_bytes(pcm, rate=MIX_RATE, gain=1.0):
    """16-bit stereo WAV.  Clipping is hard, like the DSP's final mix."""
    x = np.clip(pcm * gain, -1.0, 1.0)
    data = (x * 32767.0).astype("<i2").tobytes()
    hdr = (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
           + struct.pack("<IHHIIHH", 16, 1, 2, rate, rate * 4, 4, 16)
           + b"data" + struct.pack("<I", len(data)))
    return hdr + data


def banks(prefix="m0", root=None):
    """[(name, song count)] for every `.info` whose name starts with prefix."""
    root = root or SOUND
    out = []
    if not os.path.isdir(root):
        return out
    for fn in sorted(os.listdir(root)):
        if fn.endswith(".info") and fn.startswith(prefix):
            name = fn[:-5]
            if not os.path.exists(os.path.join(root, name + ".samp")):
                continue
            with open(os.path.join(root, fn), "rb") as fh:
                head = fh.read(0x40)
            n = 0
            for i in range(0, 0x40, 2):
                if not _u16(head, i):
                    break
                n += 1
            out.append((name, max(n - 3, 0)))
    return out


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        sys.exit(__doc__)
    cmd = argv[0]
    if cmd == "info":
        bk = Bank(argv[1])
        print(f"{bk.name}: sections {[hex(s) for s in bk.sections]}  group {bk.group:#x}")
        print(f"  {len(bk.macros)} macros, {len(bk.curves)} curves, "
              f"{len(bk.keymaps)} keymaps, {len(bk.layers)} layers, "
              f"{len(bk.samples)} samples, pages norm {len(bk.normpage)} "
              f"drum {len(bk.drumpage)}")
        for i, (o, e) in enumerate(bk.songs):
            info = _u32(bk.info, o + 0x10)
            print(f"  song {i:2}: id {bk.setups[i][0]:#06x}  at {o:#x} ({e - o} bytes)  "
                  f"bpm {info & 0x0FFFFFFF}  loopPoint {_u32(bk.info, o + 0x14)}")
    elif cmd == "songs":
        bs = banks(argv[1] if len(argv) > 1 else "m0")
        for name, n in bs:
            print(f"{name:12} {n}")
        print(f"{len(bs)} banks, {sum(n for _, n in bs)} songs")
    elif cmd == "wav":
        name = argv[1]
        idx = int(argv[2]) if len(argv) > 2 else 0
        out = argv[3] if len(argv) > 3 else f"{name}_{idx}.wav"
        import time
        t0 = time.time()
        pcm, meta = render(name, idx)
        with open(out, "wb") as fh:
            fh.write(wav_bytes(pcm))
        meta["render_s"] = round(time.time() - t0, 1)
        print(out, meta)
    elif cmd == "loops":
        # a loop body decoded from the stored loop history must equal the same
        # samples decoded straight through from the start (the encoder wrote the
        # history at loopStart); a mismatch is a parse bug, audible every pass
        prefix = argv[1] if len(argv) > 1 else "m0"
        n = bad = 0
        for name, _n in banks(prefix):
            bk = Bank(name)
            for sid, s in bk.samples.items():
                if not s["looplen"] or "coef" not in s:
                    continue
                ls = s["loop"]
                le = min(ls + s["looplen"], s["length"])
                full = _adpcm(bk.samp, s["offset"], 0, le, s["coef"], (0, 0))
                again = _adpcm(bk.samp, s["offset"], ls, le - ls, s["coef"], s["loop_hist"])
                err = int(np.abs(full[ls:] - again).max() * 32768)
                n += 1
                if err:
                    bad += 1
                    print(f"{name} sample {sid}: loop pass differs by up to {err}")
        print(f"{n} looping samples, {bad} mismatched")
        return 1 if bad else 0
    elif cmd == "census":
        prefix = argv[1] if len(argv) > 1 else "m0"
        counts = {}
        for name, _n in banks(prefix):
            bk = Bank(name)
            for steps in bk.macros.values():
                for p0, _p1 in steps:
                    k = OPNAMES.get(p0 & 0x7F, hex(p0 & 0x7F))
                    counts[k] = counts.get(k, 0) + 1
        for k, v in sorted(counts.items(), key=lambda kv: -kv[1]):
            print(f"{v:8}  {k}")
    else:
        sys.exit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
