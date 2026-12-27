#!/usr/bin/env python3
"""Regression test for viewer/saveapi.py (the save editor's write-safety rules).

    python3 viewer/test_saveapi.py [DIR_WITH_.gci]     # default: a backup of real saves, else Dolphin card A

Real saves are game data and never live in the repo, so this needs a directory of American saves to copy: it
copies a few into a temp dir, points saveapi at the copy (card / snaps / edited / backup roots) and never
touches the original.  Exits non-zero on the first failed check; prints SKIP (exit 0) when there are no saves.
"""
import base64
import glob
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import saveapi as A  # noqa: E402


def main():
    mine = "/8P-GEA?-*A_LEGEND*.gci"                 # a card can hold other games' saves too
    places = sys.argv[1:2] or sorted(glob.glob(os.path.expanduser("~/Documents/soa-dolphin-saves-backup*"))) + [
        A.SE.card(v, slot) for v in A.SE.paths.VERSIONS for slot in "AB"]
    files = next((sorted(f) for f in (glob.glob(d + mine) for d in places) if f), [])[:3]
    if not files:
        print("SKIP: no .gci files to copy")
        return 0
    tmp = tempfile.mkdtemp(prefix="saveapi-test-")
    try:
        for d in ("card", "snaps", "backup-soa-dolphin-saves-backup-x"):
            os.makedirs(os.path.join(tmp, d))
            for f in files:
                shutil.copy(f, os.path.join(tmp, d))
        A.configure("card=%s,snaps=%s,edited=%s,backup=%s" % (
            tmp + "/card", tmp + "/snaps", tmp + "/edited", tmp + "/backup-soa-dolphin-saves-backup-x"))
        name = os.path.basename(files[0])
        ref = "card/" + name
        fails = []

        def check(cond, what):
            print(("ok   " if cond else "FAIL ") + what)
            if not cond:
                fails.append(what)

        def raises(fn, what, text=""):
            try:
                fn()
            except Exception as e:
                check(text in str(e), what + "  [%s]" % e)
                return
            check(False, what + "  [no error]")

        before = open(tmp + "/card/" + name, "rb").read()
        r = A.write({"ref": ref, "assigns": ["gold=4321", "vyse.level=44"]})
        check(r["ok"] and r["ref"] == "edited/" + name, "save as lands in the edited root")
        check(open(tmp + "/card/" + name, "rb").read() == before, "save as leaves the original byte-identical")
        s = A.show(r["ref"])
        check(s["blocks"]["cur"]["fields"]["gold"]["v"] == 4321 and s["chars"][0]["fields"]["level"]["v"] == 44
              and s["summary"]["checksum_ok"], "round trip: edit visible, checksum ok")
        r2 = A.write({"ref": ref, "assigns": ["gold=1"]})
        check(not r2["ok"] and r2.get("exists"), "second save as to the same name asks before replacing")
        r3 = A.write({"ref": ref, "assigns": ["gold=1"], "replace": True})
        check(r3["ok"] and r3["backup"] and os.path.exists(r3["backup"]), "replace makes a .bak first")
        r4 = A.write({"ref": "snaps/" + name, "assigns": ["gold=77"], "mode": "overwrite"})
        check(r4["ok"] and r4["backup"] and A.show("snaps/" + name)["blocks"]["cur"]["fields"]["gold"]["v"] == 77,
              "overwrite writes in place with a backup")
        r5 = A.write({"ref": "snaps/" + name, "assigns": ["gold=78"], "mode": "overwrite"})
        check(r5["ok"] and r5["backup"] != r4["backup"] and open(r4["backup"], "rb").read() == before,
              "a second overwrite right after keeps the first backup")
        b64 = lambda raw: base64.b64encode(raw).decode()
        o = A.open_file({"name": "C:\\saves\\" + name, "data": b64(before)})["ref"]
        check(o == A.open_file({"name": name, "data": b64(before)})["ref"] and A.show(o)["file"] == name, "a file opened twice is listed once")
        files_before = sorted(os.path.join(d, f) for d, _s, fs in os.walk(tmp) for f in fs)
        r6 = A.write({"ref": o, "assigns": ["gold=4242"], "mode": "download"})
        out = A.SE.Save(base64.b64decode(r6["data"]))
        check(r6["file"] == name and out.checksum_ok() and A.show(r6["ref"])["blocks"]["cur"]["fields"]["gold"]["v"] == 4242,
              "an opened file comes back edited, checksum ok")
        check(A.load_save(o)[2].raw == before and files_before == sorted(os.path.join(d, f) for d, _s, fs in os.walk(tmp) for f in fs),
              "a download writes no file and leaves the opened one as it was")
        for mode in ("saveas", "overwrite"):
            raises(lambda: A.write({"ref": o, "assigns": ["gold=1"], "mode": mode}), "an opened file is never written: " + mode, "downloaded")
        raises(lambda: A.write({"ref": o, "assigns": [], "mode": "download", "out_name": "../x.gci"}), "path in a download name refused", "output name")
        raises(lambda: A.open_file({"name": "card.raw", "data": b64(bytes(0x80000))}), "a whole memory card is explained", "Memory Card Manager")
        raises(lambda: A.open_file({"name": "x.gci", "data": b64(b"GALE01" + before[6:])}), "another game's save refused", "another game")
        raises(lambda: A.open_file({"name": "x.gci", "data": "%%"}), "damaged data refused", "could not be read")
        raises(lambda: A.show("open/999"), "a file no longer open is explained", "open it again")
        raises(lambda: A.write({"ref": "backup/" + name, "assigns": [], "mode": "overwrite"}), "overwrite in the backup root refused", "read-only")
        raises(lambda: A.write({"ref": ref, "assigns": [], "out_dir": "backup"}), "save as into the backup root refused", "read-only")
        raises(lambda: A.write({"ref": ref, "assigns": [], "out_dir": "card"}), "save as onto the original refused", "original")
        raises(lambda: A.write({"ref": ref, "assigns": [], "out_name": "../x.gci"}), "path in out_name refused", "output name")
        raises(lambda: A.resolve_ref("card/../" + name), "'..' in a ref refused", "bad save reference")
        raises(lambda: A.resolve_ref("/etc/passwd"), "absolute ref refused")
        raises(lambda: A.resolve_ref("card/" + name.replace(".gci", ".txt")), "non-.gci refused", ".gci")
        if os.name != "nt":                      # Windows lets only an administrator make links
            os.symlink(tmp + "/backup-soa-dolphin-saves-backup-x", tmp + "/snaps/link")
            raises(lambda: A.list_dir("snaps/link"), "symlinked sub-directory leaving the root refused", "outside")
            os.remove(tmp + "/snaps/link")
            os.symlink(tmp + "/backup-soa-dolphin-saves-backup-x/" + name, tmp + "/edited/evil.gci")
            raises(lambda: A.write({"ref": ref, "assigns": [], "out_name": "evil.gci", "replace": True}),
                   "a symlink to a backup file as the destination refused", "")
            os.remove(tmp + "/edited/evil.gci")
        bad = A.check(ref, ["vyse.level=999", "nonsense=1", "aika.hp=20000"])
        check(not bad["ok"] and len(bad["errors"]) == 2 and any("cap" in w["warning"] for w in bad["warnings"]),
              "check reports every error and the soft cap warning")
        w = A.write({"ref": ref, "assigns": ["nonsense=1"]})
        check(not w["ok"] and not os.path.exists(tmp + "/edited/x"), "an invalid edit writes nothing")
        check(all(not f.endswith(".part") for f in os.listdir(tmp + "/edited")), "no .part file left behind")
        # the same save with the header of each version (the data is laid out alike, the game code and the file name are not)
        for version in A.SE.paths.VERSIONS:
            other = "8P-%s-%s.005.gci" % (version[:4], "EA_LEGEND" if version == A.SE.paths.JAPAN else "SA_LEGENDS")
            raw = version.encode() + before[6:]
            with open(tmp + "/snaps/" + other, "wb") as fh:
                fh.write(raw)
            r = A.write({"ref": "snaps/" + other, "assigns": ["gold=55", "flag.450=1"]})
            new = open(tmp + "/edited/" + other, "rb").read() if r["ok"] else b""
            check(r["ok"] and new[:0x1480] == raw[:0x1480] and A.show(r["ref"])["summary"]["checksum_ok"]
                  and other in [s["file"] for s in A.list_dir("edited")["saves"]], "a save of the %s version is listed, edited and keeps its header" % version)
        for f in files:
            check(open(os.path.join(tmp, "backup-soa-dolphin-saves-backup-x", os.path.basename(f)), "rb").read()
                  == open(f, "rb").read(), "backup copy untouched: " + os.path.basename(f))
        print("\n%d failure(s)" % len(fails))
        return 1 if fails else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
