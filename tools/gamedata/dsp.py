#!/usr/bin/env python3
"""Decode the disc's `.dsp` streams -- Nintendo DSP-ADPCM -- into playable WAV.

    tools/gamedata/dsp.py info FILE...        # header of each stream
    tools/gamedata/dsp.py wav TRACK [OUT]     # a stereo track, by name or path
    tools/gamedata/dsp.py tracks              # every L/R pair on the disc

`files/sound/` holds 620 `.dsp`, and they come in **L/R pairs** -- `b001_L.dsp` and
`b001_R.dsp` are the two channels of one stereo track, so a track is the pair, not
the file.  310 tracks, about 68 minutes.  The rest of the directory is `.samp` /
`.info` sample banks for the sequenced side of the score, which this does not touch.

The format is the standard GameCube one, big-endian, with a 0x60-byte header:

    0x00 u32 nibbles of sample data     0x04 u32 nibble count
    0x08 u32 sample rate                0x0C u16 loop flag, u16 format
    0x10 u32 loop start (nibble addr)   0x14 u32 loop end       0x18 u32 current
    0x1C 16 x s16 ADPCM coefficients    0x3C u16 gain, u16 initial predictor/scale
    0x40 s16 hist1, s16 hist2           0x44 loop predictor/scale, loop hist1/2

Audio data starts at 0x60 in **8-byte frames**: one predictor/scale byte, then 14
nibbles.  Each sample is `(nibble << shift) * 2048 + c1*prev1 + c2*prev2` rounded and
clamped -- a recurrence, so the decode is inherently sequential.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz  # noqa: E402

SOUND = os.path.join(aklz.DEFAULT_ROOT, "files", "sound")
HEADER = 0x60
_NIBBLE = [i if i < 8 else i - 16 for i in range(16)]


def header(buf):
    ns, nn, rate = struct.unpack_from(">III", buf, 0)
    loop, fmt = struct.unpack_from(">HH", buf, 0x0C)
    coef = struct.unpack_from(">16h", buf, 0x1C)
    ps, h1, h2 = struct.unpack_from(">Hhh", buf, 0x3E)
    return {"samples": ns, "nibbles": nn, "rate": rate, "loop": bool(loop),
            "format": fmt, "coef": coef, "ps": ps, "hist": (h1, h2),
            "seconds": ns / rate if rate else 0.0}


def decode(buf):
    """(sample rate, bytes of little-endian s16 PCM) for one `.dsp` channel."""
    h = header(buf)
    coef = h["coef"]
    out = bytearray(h["samples"] * 2)
    hist1, hist2 = h["hist"]
    o = 0
    p = HEADER
    left = h["samples"]
    end = len(buf)
    while left > 0 and p + 8 <= end:
        ctrl = buf[p]
        shift = ctrl & 0xF
        c1 = coef[((ctrl >> 4) & 0xF) * 2]
        c2 = coef[((ctrl >> 4) & 0xF) * 2 + 1]
        n = 14 if left >= 14 else left
        for i in range(n):
            byte = buf[p + 1 + (i >> 1)]
            nib = _NIBBLE[(byte >> 4) if not (i & 1) else (byte & 0xF)]
            s = ((nib << shift) * 2048 + 1024 + c1 * hist1 + c2 * hist2) >> 11
            s = -32768 if s < -32768 else (32767 if s > 32767 else s)
            hist2, hist1 = hist1, s
            out[o] = s & 0xFF
            out[o + 1] = (s >> 8) & 0xFF
            o += 2
        left -= n
        p += 8
    return h["rate"], bytes(out)


def wav(rate, channels):
    """A RIFF/WAVE file from one or two PCM16 channel buffers, interleaved."""
    if len(channels) == 1:
        data = channels[0]
    else:
        a, b = channels
        n = min(len(a), len(b)) // 2 * 2
        data = bytearray(n * 2)
        data[0::4] = a[0:n:2]
        data[1::4] = a[1:n:2]
        data[2::4] = b[0:n:2]
        data[3::4] = b[1:n:2]
        data = bytes(data)
    nch = len(channels)
    blk = 2 * nch
    hdr = (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
           + struct.pack("<IHHIIHH", 16, 1, nch, rate, rate * blk, blk, 16)
           + b"data" + struct.pack("<I", len(data)))
    return hdr + data


def tracks(root=None):
    """[{name, files, rate, seconds, loop, bytes}] -- one entry per L/R pair.

    The suffix is spelled both ways on the disc (`151_l.dsp` beside `152_L.dsp`), so
    the pairing is case-insensitive; a stream with no partner is kept as mono.
    """
    root = root or SOUND
    if not os.path.isdir(root):
        return []
    sides = {}
    for fn in sorted(os.listdir(root)):
        if not fn.lower().endswith(".dsp"):
            continue
        stem = fn[:-4]
        side = stem[-1].upper() if stem[-2:-1] == "_" else ""
        key = stem[:-2] if side in ("L", "R") else stem
        sides.setdefault(key, {})[side or "L"] = fn
    out = []
    for key, side in sorted(sides.items()):
        files = [side[s] for s in ("L", "R") if s in side]
        with open(os.path.join(root, files[0]), "rb") as fh:
            h = header(fh.read(HEADER))
        out.append({"name": key, "files": files, "rate": h["rate"],
                    "seconds": round(h["seconds"], 2), "loop": h["loop"],
                    "channels": len(files),
                    "bytes": sum(os.path.getsize(os.path.join(root, f))
                                 for f in files)})
    return out


def track_wav(name, root=None):
    root = root or SOUND
    entry = next((t for t in tracks(root) if t["name"] == name), None)
    if entry is None:
        raise KeyError(name)
    rate = None
    chans = []
    for fn in entry["files"]:
        with open(os.path.join(root, fn), "rb") as fh:
            rate, pcm = decode(fh.read())
        chans.append(pcm)
    return wav(rate, chans)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        sys.exit(__doc__)
    if argv[0] == "tracks":
        ts = tracks()
        for t in ts:
            print(f"{t['name']:12} {t['channels']}ch {t['rate']:6} Hz "
                  f"{t['seconds']:8.2f}s {'loop' if t['loop'] else ''}")
        print(f"{len(ts)} tracks, "
              f"{sum(t['seconds'] for t in ts) / 60:.1f} minutes")
    elif argv[0] == "info":
        for p in argv[1:]:
            full = p if os.path.exists(p) else os.path.join(SOUND, p)
            with open(full, "rb") as fh:
                h = header(fh.read(HEADER))
            print(f"{p}  {h['rate']} Hz  {h['samples']} samples  "
                  f"{h['seconds']:.2f}s  loop={h['loop']}  format={h['format']}")
    elif argv[0] == "wav":
        name = argv[1]
        out = argv[2] if len(argv) > 2 else name + ".wav"
        with open(out, "wb") as fh:
            fh.write(track_wav(name))
        print(f"wrote {out}")
    else:
        sys.exit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
