"""The European version's text files, files/<language>.sot: lists of strings, each under the name of the table it fills.

    sot.strings("WeaponDataTable") -> ["Cutlass", ...]

u16 count, 14 bytes; then `count` times {char name[32]; u32 offset; u16, u16; u16 strings; u16; u32 size}; numbers are little-endian.
"""
import functools
import os
import struct

import paths


@functools.lru_cache(None)
def _lists():
    with open(os.path.join(paths.DISC, "files", paths.LANG + ".sot"), "rb") as f:
        buf = f.read()
    out = {}
    for i in range(struct.unpack_from("<H", buf)[0]):
        at = 16 + 48 * i
        offset, _, _, count = struct.unpack_from("<IHHH", buf, at + 32)
        parts = buf[offset:].split(b"\0", count)[:count]
        out[buf[at:at + 32].split(b"\0")[0].decode("ascii")] = [paths.text(p) for p in parts]
    return out


def strings(name):
    return _lists()[name]
