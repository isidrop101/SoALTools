"""Where things are, and which of the three versions of the game the disc is.

  ROOT     this repository
  DISC     your extracted disc: files/, sys/main.dol, and decomp/ which `aklz.py unpack` makes.
           $SOA_DISC, else ../SkiesOfArcadiaLegendsExtracted
  DOL      the game's program, sys/main.dol of the disc, or $SOA_DOL
  VERSION  GEAE8P America, GEAJ8P Japan, GEAP8P Europe: what sys/boot.bin of the disc says
  LANG     the language of the European text: $SOA_LANG = english (default), french, german, spanish
  CACHE    what is slow to work out and quick to read again; git-ignored, safe to delete
  DATA     what viewer/build.py makes for the page; the same

tables/ in the repository is the American version's.  Another version's own tables are made from its disc into CACHE, and
`table()` finds them there first; what is not made again (which flag belongs to which part of the story ...) holds for all three.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DISC = os.path.abspath(os.path.expanduser(os.environ.get("SOA_DISC") or os.path.join(ROOT, "..", "SkiesOfArcadiaLegendsExtracted")))
DOL = os.path.abspath(os.path.expanduser(os.environ.get("SOA_DOL") or os.path.join(DISC, "sys", "main.dol")))
NAMES = os.path.join(ROOT, "names")

AMERICA, JAPAN, EUROPE = "GEAE8P", "GEAJ8P", "GEAP8P"
VERSIONS = {AMERICA: "America", JAPAN: "Japan", EUROPE: "Europe"}
LANGUAGES = ("english", "french", "german", "spanish")


def _version():
    try:
        with open(os.path.join(DISC, "sys", "boot.bin"), "rb") as f:
            found = f.read(6).decode("ascii", "replace")
    except OSError:
        return AMERICA                      # no disc: the save editor still works, with the American names
    if found not in VERSIONS:
        sys.exit("%s is the disc of %r, not Skies of Arcadia Legends (%s)" % (DISC, found, ", ".join(VERSIONS)))
    return found


VERSION = _version()
LANG = (os.environ.get("SOA_LANG") or "english").lower()
if LANG not in LANGUAGES:
    sys.exit("SOA_LANG is %r; it can be %s" % (LANG, ", ".join(LANGUAGES)))
if VERSION != EUROPE:
    LANG = "english"
KEY = VERSION if LANG == "english" else VERSION + "-" + LANG
ENCODING = "cp1252" if VERSION == EUROPE else "cp932"       # of the text in the scripts and the tables

CACHE = os.path.join(ROOT, ".cache", VERSION)
DATA = os.path.join(ROOT, "viewer", "web", "data", KEY)
AUDIO = os.path.join(ROOT, "viewer", "web", "data", VERSION, "audio")
MADE = os.path.join(ROOT, "tables") if VERSION == AMERICA else os.path.join(ROOT, ".cache", KEY, "tables")


def table(name):
    """The file to read: this version's own, else the American one."""
    own = os.path.join(MADE, name)
    return own if os.path.exists(own) else os.path.join(ROOT, "tables", name)


def made(name):
    """The file to write."""
    os.makedirs(MADE, exist_ok=True)
    return os.path.join(MADE, name)


_ADDRESSES = []


def at(american):
    """The address in this version of what is at `american` in the American main.dol."""
    if VERSION == AMERICA:
        return american
    if not _ADDRESSES:
        with open(os.path.join(NAMES, "addresses.tsv"), encoding="utf-8") as f:
            rows = [ln.rstrip("\n").split("\t") for ln in f if not ln.startswith("#")]
        col = rows[0].index(VERSION)
        _ADDRESSES.extend((int(r[2], 16), int(r[1], 16), None if r[col] == "-" else int(r[col], 16)) for r in rows[1:])
    for start, size, here in _ADDRESSES:
        if start <= american < start + size:
            if here is None:
                raise LookupError("0x%08X: the %s version does not have it" % (american, VERSIONS[VERSION]))
            return here + american - start
    raise LookupError("0x%08X is not in names/addresses.tsv" % american)


def text(raw):
    """Text of the game: 0x7F is its space.  The marks around a speaker are given as in the other two versions."""
    t = raw.replace(b"\x7f", b" ").decode(ENCODING, "replace")
    return t.replace("\xab", "\u300a").replace("\xbb", "\u300b") if VERSION == EUROPE else t
