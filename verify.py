#!/usr/bin/env python3
"""Run every check in the repo, the same way on a laptop, in CI, and for a coding agent.

    python verify.py            # all checks
    python verify.py team mcp   # only check_team.py and check_mcp.py

Checks are DISCOVERED (check_*.py at the root + static/orchestrator/check_ui.py), never listed
by hand. A hand-kept list in CI is how check_cli_sessions, check_groups, check_model_switch and
check_skill_sync were written, passed locally, and never ran in CI. Exit code is non-zero if any
check fails, and the tail of each failure is printed so the reason is visible without a rerun.
The stdout tail is long: in CI it is all there is of several failed cases of one check.
A check that runs longer than VERIFY_TIMEOUT seconds (default 600) is killed with everything it started,
counts as failed, and the rest still runs.
"""
import contextlib
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent
# The slowest check takes about 220 s in CI. Raise timeout-minutes in checks.yml along with this.
TIMEOUT = float(os.environ.get("VERIFY_TIMEOUT") or 600)

# The Windows console is cp1252: printing a failing check's output (Vietnamese log lines, ⚠) would
# raise UnicodeEncodeError here and hide the very failure we are trying to show.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def discover(only=()):
    found = sorted(ROOT.glob("check_*.py")) + [ROOT / "static" / "orchestrator" / "check_ui.py"]
    if only:
        found = [p for p in found if p.stem.removeprefix("check_") in only]
    return [p for p in found if p.is_file()]


def kill_tree(proc, mark):
    """End proc and all it started. Those that were detached or lost their parent are no longer under
    proc, but still carry the mark in their environment."""
    tree = []
    with contextlib.suppress(psutil.Error):
        tree = psutil.Process(proc.pid).children(recursive=True)
    proc.kill()
    for p in psutil.process_iter():
        with contextlib.suppress(psutil.Error, OSError):
            if p.environ().get("VERIFY_MARK") == mark:
                tree.append(p)
    for p in tree:
        with contextlib.suppress(psutil.Error):
            p.kill()
    psutil.wait_procs(tree, timeout=10)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(10)


def run(check):
    """(exit code, or None when it was killed for taking too long; stdout; stderr)"""
    mark = uuid.uuid4().hex
    # Files, not pipes: a pipe stays open, and reading it blocks, for as long as any leftover child lives.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        # Run directly in a Windows console, a check prints Unicode fine; into a file its stdout
        # falls back to cp1252 and the first ⚠ kills it. PYTHONIOENCODING only touches stdio, so
        # CI's PYTHONUTF8=0 still catches files opened without encoding="utf-8".
        # PYTHONUNBUFFERED: what a check printed before it was killed must not die in its buffer.
        proc = subprocess.Popen([sys.executable, str(check)], cwd=ROOT, stdout=out, stderr=err,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
                                     "VERIFY_MARK": mark})
        try:
            code = proc.wait(TIMEOUT)
        except subprocess.TimeoutExpired:
            code = None
            kill_tree(proc, mark)
        except BaseException:       # Ctrl+C
            kill_tree(proc, mark)
            raise
        said = []
        for f in (out, err):
            f.seek(0)
            said.append(f.read().decode("utf-8", "replace"))
        return code, *said


def main(argv):
    checks = discover(set(argv))
    if not checks:
        print("no checks matched", argv)
        return 2
    failed = []
    for p in checks:
        t0 = time.monotonic()
        code, out, err = run(p)
        dt = time.monotonic() - t0
        ok = code == 0
        print(f"{'PASS' if ok else 'FAIL'}  {p.relative_to(ROOT)}  ({dt:.1f}s)", flush=True)
        if not ok:
            failed.append(p)
            tail = ([f"timed out after {TIMEOUT:g} s and was killed; its output until then:"] if code is None else []) \
                + out.strip().splitlines()[-300:] + [f"[stderr] {ln}" for ln in err.strip().splitlines()[-40:]]
            print("      " + "\n      ".join(tail), flush=True)
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
