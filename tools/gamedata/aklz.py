#!/usr/bin/env python3
"""AKLZ -- the LZSS container that wraps almost every asset on the disc.

3,633 of the ~5,000 files in the GEAE8P filesystem start with the 12-byte magic
``AKLZ~?Qd=\\xcc\\xcc\\xcd``; everything that is not audio (.dsp/.samp/.info),
a TPL or the font is compressed with it.  Decompressing is therefore the gate in
front of all disc-side data, including the enemy tables.

Format
------
    +0x00  char[12]  "AKLZ~?Qd=\\xcc\\xcc\\xcd"
    +0x0C  u32 be    decompressed size
    +0x10  ...       LZSS stream

Classic LZSS: a control byte supplies eight flags, LSB first; a 1 means "copy
one literal byte", a 0 means "read two bytes ``b1 b2``" and copy
``(b2 & 0x0F) + 3`` bytes from ring offset ``b1 | ((b2 & 0xF0) << 4)``.  The
ring is 0x1000 bytes and the write cursor starts at 0xFEE (= 0x1000 - 18), the
usual LZSS constant.

Evidence for that cursor: ebinit000.dat encodes a run of nine 0xFF as a match
at offset 0xFF9 while the cursor sits at 0xFFA -- the self-overlapping
read-one-behind idiom every LZSS encoder uses for RLE.  It only decodes as a run
when the cursor starts at 0xFEE; with a cursor of 0 the same match would read
never-written ring bytes, which no encoder emits.  Cursor 0xFEE also reproduces
the declared size on all 3,633 files while consuming the input exactly.

Usage
-----
    tools/gamedata/aklz.py info  FILE...          # magic, compressed and real size
    tools/gamedata/aklz.py cat   FILE             # decompressed bytes to stdout
    tools/gamedata/aklz.py unpack [--force]       # bulk-decompress the disc into
                                         #   <extract>/decomp/, mirroring files/
"""
from __future__ import annotations

import argparse
import os
import pathlib
import struct
import sys

MAGIC = b"AKLZ~?Qd=\xcc\xcc\xcd"
HEADER_LEN = 16
RING_SIZE = 0x1000
RING_START = 0xFEE
MIN_MATCH = 3

# The disc stays out of the repo (never commit game data).  The extract and the decompressed mirror live beside it.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paths  # noqa: E402

DEFAULT_ROOT = paths.DISC


class AklzError(Exception):
    pass


def is_aklz(buf: bytes) -> bool:
    return buf[: len(MAGIC)] == MAGIC


def declared_size(buf: bytes) -> int:
    return struct.unpack_from(">I", buf, len(MAGIC))[0]


def decompress(buf: bytes, strict: bool = True) -> bytes:
    """Expand one AKLZ blob.  Returns the payload without the header."""
    if not is_aklz(buf):
        raise AklzError("not an AKLZ file")
    want = declared_size(buf)

    src = HEADER_LEN
    end = len(buf)
    out = bytearray()
    ring = bytearray(RING_SIZE)
    pos = RING_START
    ctl = 0
    bits = 0

    while len(out) < want:
        if bits == 0:
            if src >= end:
                break
            ctl = buf[src]
            src += 1
            bits = 8
        literal = ctl & 1
        ctl >>= 1
        bits -= 1

        if literal:
            if src >= end:
                break
            b = buf[src]
            src += 1
            out.append(b)
            ring[pos] = b
            pos = (pos + 1) & (RING_SIZE - 1)
        else:
            if src + 1 >= end:
                break
            b1 = buf[src]
            b2 = buf[src + 1]
            src += 2
            off = b1 | ((b2 & 0xF0) << 4)
            length = (b2 & 0x0F) + MIN_MATCH
            for i in range(length):
                b = ring[(off + i) & (RING_SIZE - 1)]
                out.append(b)
                ring[pos] = b
                pos = (pos + 1) & (RING_SIZE - 1)

    if strict and len(out) != want:
        raise AklzError(f"size mismatch: declared {want}, produced {len(out)}")
    # A match may overrun the declared size by up to 17 bytes; the tail is padding.
    return bytes(out[:want])



def load(path: str) -> bytes:
    """Read a disc file, transparently decompressing it if it is AKLZ."""
    with open(path, "rb") as fh:
        buf = fh.read()
    return decompress(buf) if is_aklz(buf) else buf


def iter_files(root: str):
    files_dir = os.path.join(root, "files")
    base = files_dir if os.path.isdir(files_dir) else root
    for dirpath, _dirs, names in os.walk(base):
        for name in sorted(names):
            path = os.path.join(dirpath, name)
            yield path, os.path.relpath(path, base).replace(os.sep, "/")


def cmd_info(paths):
    for p in paths:
        with open(p, "rb") as fh:
            buf = fh.read()
        if not is_aklz(buf):
            print(f"{p}: not AKLZ ({buf[:4].hex()})")
            continue
        try:
            out = decompress(buf)
            print(f"{p}: {len(buf)} -> {len(out)} bytes ({len(out)/len(buf):.2f}x)")
        except AklzError as e:
            print(f"{p}: FAILED -- {e}")


def cmd_cat(path):
    sys.stdout.buffer.write(load(path))


def _unpack_one(job):
    path, dst, force = job
    if not force and os.path.exists(dst) and os.path.getmtime(dst) >= os.path.getmtime(path):
        return "skipped", ""
    with open(path, "rb") as fh:
        buf = fh.read()
    # A plain file is still a disc file, and compression is not a property of the format: a .mld may be stored either way
    # and the container inside is identical (93 of the 94 world-map tiles are plain).  So those are copied.
    kind = "ok" if is_aklz(buf) else "plain"
    try:
        data = decompress(buf) if kind == "ok" else buf
    except AklzError as e:
        return "failed", str(e)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst + ".part", "wb") as fh:
        fh.write(data)
    os.replace(dst + ".part", dst)
    return kind, ""


def cmd_unpack(root, force):
    import collections
    from concurrent.futures import ProcessPoolExecutor
    out_root = os.path.join(root, "decomp")
    todo = [(path, os.path.join(out_root, rel), force) for path, rel in iter_files(root)]
    done = collections.Counter()
    with ProcessPoolExecutor(min(60, max(1, (os.cpu_count() or 2) - 2))) as pool:
        for job, (kind, why) in zip(todo, pool.map(_unpack_one, todo, chunksize=8)):
            done[kind] += 1
            if why:
                print(f"FAIL {job[0]}: {why}", file=sys.stderr)
    print(f"decompressed {done['ok']}, copied plain {done['plain']}, up-to-date {done['skipped']}, failed {done['failed']}")
    print(f"output: {out_root}")
    return 1 if done["failed"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=DEFAULT_ROOT, help="extracted disc root")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("info", help="report compressed/decompressed sizes")
    p.add_argument("paths", nargs="+")

    p = sub.add_parser("cat", help="write decompressed bytes to stdout")
    p.add_argument("path")

    p = sub.add_parser("unpack", help="bulk-decompress the disc into <root>/decomp")
    p.add_argument("--force", action="store_true", help="rewrite up-to-date files")

    args = ap.parse_args(argv)
    if args.cmd == "info":
        cmd_info(args.paths)
    elif args.cmd == "cat":
        cmd_cat(args.path)
    elif args.cmd == "unpack":
        return cmd_unpack(args.root, args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
