#!/usr/bin/env python3
"""Decode the disc's GVR textures (`GCIX`+`GVRT`) to RGBA, and write PNGs.

    tools/gamedata/gvr.py png FILE [OUT_DIR]     # every texture in a container
    tools/gamedata/gvr.py png FILE --at 0x3C1C   # just the one at that offset

GVR is the GameCube flavour of Sega's PVR.  Two things make it not-a-normal-image:

* **Pixels are tiled, not scanline.**  Every format stores whole blocks in order --
  4x4 for the 16-bit formats, 8x8 for the 4-bit ones, 8x4 for the 8-bit ones -- so
  reading it linearly gives a recognisable but shredded image.  The tile size is a
  property of the *bit depth*, which is why it is a table below and not a constant.
* **Indexed textures carry their palette inline**, between the header and the
  pixels, in a format named by the high nibble of the flags byte.

Header (after the 8-byte `GVRT` + length):

    +0x00 u16  0
    +0x02 u8   high nibble = palette format, low nibble = flags (1 mipmaps, 8 palette)
    +0x03 u8   data format
    +0x04 u16  width
    +0x06 u16  height
    +0x08      palette (if any), then pixels

Only the disc's three real formats are exercised at scale -- CMPR, INDEX4 and
RGB5A3 are 99.6% of the 107,381 textures -- but the rest are
here because they cost a few lines each.
"""
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aklz    # noqa: E402
import ninja   # noqa: E402

# data format -> (bits per pixel, tile width, tile height)
FORMATS = {
    0x00: (4, 8, 8),    # I4
    0x01: (8, 8, 4),    # I8
    0x02: (8, 8, 4),    # IA4
    0x03: (16, 4, 4),   # IA8
    0x04: (16, 4, 4),   # RGB565
    0x05: (16, 4, 4),   # RGB5A3
    0x06: (32, 4, 4),   # ARGB8888
    0x08: (4, 8, 8),    # INDEX4
    0x09: (8, 8, 4),    # INDEX8
    0x0A: (16, 4, 4),   # INDEX14X2
    0x0E: (4, 8, 8),    # CMPR
}
PALETTE_FORMATS = {0: "IA8", 1: "RGB565", 2: "RGB5A3"}


def _rgb565(v):
    return ((v >> 11 & 0x1F) * 255 // 31, (v >> 5 & 0x3F) * 255 // 63,
            (v & 0x1F) * 255 // 31, 255)


def _rgb5a3(v):
    if v & 0x8000:                                   # 0RRRRRGGGGGBBBBB, opaque
        return ((v >> 10 & 0x1F) * 255 // 31, (v >> 5 & 0x1F) * 255 // 31,
                (v & 0x1F) * 255 // 31, 255)
    return ((v >> 8 & 0xF) * 17, (v >> 4 & 0xF) * 17, (v & 0xF) * 17,
            (v >> 12 & 0x7) * 255 // 7)              # 0AAARRRRGGGGBBBB


def _ia8(v):
    i = v & 0xFF
    return (i, i, i, v >> 8)


def _palette(buf, off, entries, fmt):
    dec = {0: _ia8, 1: _rgb565, 2: _rgb5a3}[fmt]
    return [dec(struct.unpack_from(">H", buf, off + i * 2)[0]) for i in range(entries)]


def _cmpr_block(buf, off, out, ox, oy, w, h):
    """One 4x4 DXT1 sub-block.  GameCube stores the two colours big-endian and the
    2-bit index rows MSB-first, which is the reverse of desktop DXT1."""
    c0, c1 = struct.unpack_from(">HH", buf, off)
    p = [_rgb565(c0), _rgb565(c1)]
    if c0 > c1:
        p.append(tuple((2 * p[0][i] + p[1][i]) // 3 for i in range(3)) + (255,))
        p.append(tuple((p[0][i] + 2 * p[1][i]) // 3 for i in range(3)) + (255,))
    else:
        p.append(tuple((p[0][i] + p[1][i]) // 2 for i in range(3)) + (255,))
        p.append((0, 0, 0, 0))
    for y in range(4):
        row = buf[off + 4 + y]
        for x in range(4):
            px, py = ox + x, oy + y
            if px < w and py < h:
                out[py * w + px] = p[(row >> (6 - 2 * x)) & 3]


def decode(buf, offset):
    """(width, height, [RGBA tuples]) for the GVRT chunk at `offset`."""
    if buf[offset:offset + 4] != b"GVRT":
        raise ValueError("not a GVRT chunk")
    o = offset + 8
    flags, fmt, w, h = buf[o + 2], buf[o + 3], *struct.unpack_from(">HH", buf, o + 4)
    if fmt not in FORMATS:
        raise ValueError(f"unsupported data format 0x{fmt:02X}")
    bpp, tw, th = FORMATS[fmt]
    data = o + 8
    pal = None
    if flags & 0x08:                                  # inline palette
        n = 16 if bpp == 4 else 256
        pal = _palette(buf, data, n, flags >> 4)
        data += n * 2

    out = [(0, 0, 0, 0)] * (w * h)
    if fmt == 0x0E:                                   # CMPR: 8x8 tile of 4 blocks
        p = data
        for ty in range(0, h, 8):
            for tx in range(0, w, 8):
                for sy in (0, 4):
                    for sx in (0, 4):
                        _cmpr_block(buf, p, out, tx + sx, ty + sy, w, h)
                        p += 8
        return w, h, out

    px = data
    for ty in range(0, h, th):
        for tx in range(0, w, tw):
            for y in range(th):
                for x in range(tw):
                    ax, ay = tx + x, ty + y
                    if bpp == 4:
                        b = buf[px + (y * tw + x) // 2]
                        v = (b >> 4) if (x & 1) == 0 else (b & 0xF)
                    elif bpp == 8:
                        v = buf[px + y * tw + x]
                    elif bpp == 16:
                        v = struct.unpack_from(">H", buf, px + (y * tw + x) * 2)[0]
                    else:                              # ARGB8888: AR plane then GB
                        i = px + (y * tw + x) * 2
                        a, r = buf[i], buf[i + 1]
                        g, bl = buf[i + 32], buf[i + 33]
                        v = None
                        if ax < w and ay < h:
                            out[ay * w + ax] = (r, g, bl, a)
                    if v is None:
                        continue
                    if ax >= w or ay >= h:
                        continue
                    if fmt in (0x08, 0x09):
                        out[ay * w + ax] = pal[v] if pal else (v, v, v, 255)
                    elif fmt == 0x00:
                        out[ay * w + ax] = (v * 17,) * 3 + (255,)
                    elif fmt == 0x01:
                        out[ay * w + ax] = (v, v, v, 255)
                    elif fmt == 0x02:
                        out[ay * w + ax] = ((v & 0xF) * 17,) * 3 + ((v >> 4) * 17,)
                    elif fmt == 0x03:
                        out[ay * w + ax] = _ia8(v)
                    elif fmt == 0x04:
                        out[ay * w + ax] = _rgb565(v)
                    elif fmt == 0x05:
                        out[ay * w + ax] = _rgb5a3(v)
                    elif fmt == 0x0A:
                        out[ay * w + ax] = pal[v & 0x3FFF] if pal else (0, 0, 0, 0)
            px += tw * th * bpp // 8
    return w, h, out


def png(w, h, rgba):
    """A minimal RGBA PNG -- zlib is stdlib, and this saves a dependency."""
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        for p in rgba[y * w:(y + 1) * w]:
            raw += bytes(p)

    def chunk(tag, body):
        c = tag + body
        return struct.pack(">I", len(body)) + c + struct.pack(">I", zlib.crc32(c))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
            + chunk(b"IEND", b""))


def cmd_png(path, out_dir=".", at=None):
    full = path if os.path.exists(path) else os.path.join(ninja.DECOMP, path)
    buf = aklz.load(full)
    stem = os.path.basename(full).replace(".", "_")
    os.makedirs(out_dir, exist_ok=True)
    todo = ([{"offset": at}] if at is not None
            else [c for c in ninja.scan(buf) if c["magic"] == "GVRT"])
    for c in todo:
        try:
            w, h, rgba = decode(buf, c["offset"])
        except ValueError as e:
            print(f"  0x{c['offset']:08X}  skipped: {e}")
            continue
        name = f"{stem}_{c['offset']:08X}.png"
        with open(os.path.join(out_dir, name), "wb") as f:
            f.write(png(w, h, rgba))
        print(f"  {name}  {w}x{h}")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2 or argv[0] != "png":
        sys.exit(__doc__)
    at = None
    if "--at" in argv:
        i = argv.index("--at")
        at = int(argv[i + 1], 0)
        del argv[i:i + 2]
    cmd_png(argv[1], argv[2] if len(argv) > 2 else ".", at)
    return 0


if __name__ == "__main__":
    sys.exit(main())
