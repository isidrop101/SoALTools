"""The tables of the Japanese or European disc, made into .cache/<version>/tables; the American ones are in tables/.

    SOA_DISC=<disc> python3 tools/gamedata/localtables.py

viewer/build.py runs this by itself.  Each tool runs on its own, because the next one reads what it wrote.
"""
import os
import subprocess
import sys

import paths

STEPS = (["datatab.py", "dump"], ["chests.py"], ["disc.py", "enemies"], ["scriptflags.py"], ["collectibles.py"], ["minimaps.py"])


def make():
    here = os.path.dirname(os.path.abspath(__file__))
    for step in STEPS:
        r = subprocess.run([sys.executable, os.path.join(here, step[0])] + step[1:], capture_output=True, encoding="utf-8",
                           env=dict(os.environ, PYTHONUTF8="1"))
        if r.returncode:
            sys.exit("%s failed:\n%s" % (" ".join(step), r.stderr[-1500:]))
        print("  %s: done" % " ".join(step))


if __name__ == "__main__":
    if paths.VERSION == paths.AMERICA:
        sys.exit("this is the American disc: its tables are in tables/ already")
    make()
