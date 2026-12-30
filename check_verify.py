#!/usr/bin/env python3
"""Guard: verify.py ends a check that hangs, with all it started, reports it and goes on.

    python3 check_verify.py
"""
import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil

TMP = Path(tempfile.mkdtemp())
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
shutil.copy(Path(__file__).resolve().parent / "verify.py", TMP)      # it runs the checks beside itself

# Every process here ends by itself, in case verify.py does not end it.
SLEEP = "import time; time.sleep(120)"
# A child, one in its own session, and one whose parent is gone (as a server a launcher left running).
(TMP / "check_a_hangs.py").write_text(f"""import subprocess, sys, time
def start(code, **kw):
    return subprocess.Popen([sys.executable, "-c", code], **kw)
pids = [start({SLEEP!r}).pid, start({SLEEP!r}, start_new_session=True).pid]
pids.append(int(subprocess.check_output([sys.executable, "-c", '''import subprocess, sys
print(subprocess.Popen([sys.executable, "-c", {SLEEP!r}], start_new_session=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)'''])))
open("pids", "w").write(" ".join(map(str, pids)))
for i in range(270):        # as long as six failed cases of check_install.py: all of it is shown
    print("report", i)
print("last words")
print("last complaint", file=sys.stderr)
time.sleep(120)
""")
(TMP / "check_b_passes.py").write_text("print('fine')\n")

pids = []
try:
    with open(TMP / "out", "wb") as out:
        proc = subprocess.Popen([sys.executable, str(TMP / "verify.py")], stdout=out, stderr=out,
                                env={**os.environ, "VERIFY_TIMEOUT": "8"})
        try:
            code = proc.wait(60)
        except subprocess.TimeoutExpired:
            code = "still running after 60 s"
            for p in psutil.Process(proc.pid).children(recursive=True) + [proc]:
                p.kill()
    said = (TMP / "out").read_text(encoding="utf-8")
    pids = [int(p) for p in (TMP / "pids").read_text().split()]
    assert code == 1, (code, said)
    for words in ("FAIL  check_a_hangs.py", "timed out after 8 s", "report 0\n", "last words", "[stderr] last complaint",
                  "PASS  check_b_passes.py", "1/2 checks passed"):
        assert words in said, (words, said)
    for _ in range(50):     # a killed orphan stays listed until the system has collected it
        alive = [p for p in pids if psutil.pid_exists(p)]
        if not alive:
            break
        time.sleep(0.1)
    assert len(pids) == 3 and not alive, f"left running: {alive} of {pids}"
finally:
    for p in pids:
        try:
            psutil.Process(p).kill()
        except psutil.Error:
            pass
print("ok   a hung check is killed with its children, reported with its output, and the next one runs")
print("\nall checks passed")
