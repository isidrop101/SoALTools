"""The sounds that are kept as notes: battle noises, grunts, scene sound tracks, the sounds of places.

They sit in the same kind of bank as the songs and are played by the same sequencer (musyx.py).  Two things differ: a bank
may hold more than 29 of them, and one may use instruments of the bank that is always loaded (s1000000).

    sfx.count("b7000000")          how many a bank holds
    sfx.render("b7000000", 50)     (samples, facts), or (None, facts) when there is nothing to hear
"""
import functools
import os
import struct

import numpy as np

import musyx

ALWAYS = "s1000000"
LONGEST = 150.0                            # seconds to wait for the end of one
SILENCE = 0.001


def _places(table):
    """Where the parts of a bank begin: three of its own, then every sound."""
    out = []
    while place := struct.unpack_from(">H", table, len(out) * 2)[0]:
        out.append(place * 4)
    return out


@functools.lru_cache(None)
def count(bank):
    with open(os.path.join(musyx.SOUND, bank + ".info"), "rb") as f:
        return max(len(_places(f.read(0x400))) - 3, 0)


class WholeBank(musyx.Bank):
    """musyx.Bank looks at the first 29 songs only; the noises of the fights are 106."""

    def __init__(self, name):
        super().__init__(name, shared=musyx.SHARED_BANK)
        self.sections = _places(self.info)
        ends = self.sections[1:] + [len(self.info)]
        self.songs = [(at, ends[3 + n]) for n, at in enumerate(self.sections[3:])]
        self._parse_proj()
        if name != ALWAYS:
            self._borrow(musyx.Bank(ALWAYS))

    def _borrow(self, other):
        for kind in ("macros", "curves", "keymaps", "layers"):
            for number, thing in getattr(other, kind).items():
                getattr(self, kind).setdefault(number, thing)
        for number, sample in other.samples.items():
            self.samples.setdefault(number, dict(sample, _samp=other.samp))


def render(bank, number):
    pcm, facts = musyx.render(WholeBank(bank), number, max_seconds=LONGEST)
    loud = np.nonzero(np.abs(pcm).max(axis=1) > SILENCE)[0]
    if not len(loud):
        return None, facts
    end = int(loud[-1]) + 1
    if not facts["loop"] or end <= facts["loop"][0]:          # it only goes round in silence
        facts["loop"] = None
        pcm = pcm[:end + musyx.MIX_RATE // 20]
    return pcm, facts


def length(sound):
    """("b7000000_50", its length in seconds, 0 when it holds nothing)."""
    bank, number = sound.split("_")
    pcm, _facts = render(bank, int(number))
    return sound, 0 if pcm is None else round(len(pcm) / musyx.MIX_RATE, 2)
