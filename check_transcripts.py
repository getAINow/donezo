#!/usr/bin/env python3
"""Guards for deleting the CLI transcripts of finished sub-agents (team.sweep_transcripts).

Deleting is final, so what matters most is what must STAY: a director's or an ordinary agent's
conversation, one no sub-task points to, one another card resumes, a sub-task that still runs or
ended a few days ago. And nothing the Team tab shows may change.

Runs under a throwaway HOME: its own database, transcript folders and agy home, no real CLI.

    python3 check_transcripts.py
"""
import asyncio
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp(prefix="check_transcripts_"))
for d in ("home", "tmux", "work"):
    (TMP / d).mkdir()
os.environ.pop("ORCH_SUBAGENT_TRANSCRIPT_DAYS", None)
os.environ.update({
    "HOME": str(TMP / "home"), "USERPROFILE": str(TMP / "home"), "TMUX_TMPDIR": str(TMP / "tmux"),
    "CLAUDE_CONFIG_DIR": str(TMP / "claude"), "ORCH_AGY_HOME": str(TMP / "agy"),
    "ORCH_DB": "check_transcripts", "ORCH_WORKSPACES_ROOT": str(TMP / "ws"), "ORCH_DRY_RUN": "1",
    # Python refuses claude's flags and exits: enough to see what a terminal is started with.
    "CLAUDE_BIN": sys.executable, "ORCH_AGY_BIN": sys.executable})
sys.path.insert(0, str(ROOT))

import session_orchestrator as so   # noqa: E402
import team                         # noqa: E402

for p in (so.DB_DIR, so.CLAUDE_PROJECTS_DIR, so.AGY_CONVERSATIONS_DIR, so.AGY_SUMMARIES_DB):
    assert p.is_relative_to(TMP), p       # a mistake here deletes the owner's real conversations
so.init_db()

fails = []


def check(name, ok, detail=""):
    if not ok:
        fails.append(name)
    print(("FAIL " if not ok else "ok   ") + name + (f" — {detail}" if not ok else ""))


WS = so.DEFAULT_WORKSPACE
SLUG = so.CLAUDE_PROJECTS_DIR / "-work"
ENV = so.CLAUDE_PROJECTS_DIR.parent / "session-env"
SLUG.mkdir(parents=True)
so.AGY_CONVERSATIONS_DIR.mkdir(parents=True)


def transcript(sid, folder=SLUG):
    (folder / f"{sid}.jsonl").write_text('{"type": "user"}\n', encoding="utf-8")
    (ENV / sid).mkdir(parents=True)
    (ENV / sid / "env.sh").write_text("x", encoding="utf-8")


def session(sid, name, role="", resume=""):
    so.register_session(sid, name, cwd=str(TMP / "work"), workspace_id=WS)
    if role:
        team._set_team(sid, "dir", role)
    if resume:
        so.set_session_resume(sid, resume)


def task(key, days, status="passed", kind="subagent", sessions=(("feature", "subagent"),), session_id=""):
    """A sub-task that ended `days` ago with its team sessions, each with a transcript. → their ids."""
    ids = []
    for suffix, role in sessions:
        ids.append(f"{key}-{suffix}")
        session(ids[-1], f"sub-{key}-{suffix}", role)
        transcript(ids[-1])
    old = (datetime.now() - timedelta(days=30)).isoformat()
    ended = (datetime.now() - timedelta(days=days)).isoformat() if days is not None else ""
    team._exec("INSERT INTO subtasks (id, director_id, session_id, verifier_id, kind, playbook, title, status, "
               "report, verdict, created_at, updated_at, ended_at) VALUES (?,'dir',?,?,?,'feature',?,?,?,?,?,?,?)",
               (f"st_{key}", session_id or ids[0], ids[-1], kind, key, status, f"report of {key}",
                '{"verdict": "PASS", "evidence": "ran it"}', old, ended or old, ended))
    return ids


def left(ids):
    """The ids that still have a transcript or a session-env folder."""
    return [i for i in ids if list(so.CLAUDE_PROJECTS_DIR.glob(f"*/{i}.jsonl")) or (ENV / i).exists()]


async def sweep():
    """One sweep from the place the server calls it. Returns what it printed."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        team.sweep_soon()
        while team._bg:
            await asyncio.gather(*list(team._bg), return_exceptions=True)
    return out.getvalue()


async def main():
    import httpx
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=so.build_app()), base_url="http://test")
    session("dir", "lead")
    session("plain", "helper")
    for sid in ("dir", "plain", "by-hand"):       # by-hand: in the same folder, in no table at all
        transcript(sid)
    old = task("aa01", 8, sessions=(("feature", "subagent"), ("verify1", "verifier"), ("verify2", "verifier"),
                                    ("reflect", "reflect")))
    recent = task("aa02", 6)
    active = [i for n, s in enumerate(team.ACTIVE) for i in task(f"ab0{n}", None, status=s)]
    recheck = task("aa03", 9, status="verifying", sessions=(("feature", "subagent"), ("verify1", "verifier")))
    pinned = task("aa04", 8)
    session("fan", "fan", resume=pinned[0])
    missing = task("aa05", 8)
    (SLUG / f"{missing[0]}.jsonl").unlink()
    shutil.rmtree(ENV / missing[0])
    handoff = task("aa06", 8, kind="handoff", sessions=(("verify1", "verifier"),), session_id="plain")
    role = task("aa07", 8, sessions=(("1-writer", "role"),))
    locked = task("aa08", 8, status="failed")
    in_use = task("aa09", 8, status="cancelled")
    pins = task("aa10", 8)                        # a team session on which the user pinned a conversation
    so.set_session_resume(pins[0], "by-hand")
    agy = task("aa11", 8)
    (SLUG / f"{agy[0]}.jsonl").rename(so.AGY_CONVERSATIONS_DIR / f"{agy[0]}.db")
    shutil.rmtree(ENV / agy[0])
    outside = task("aa12", 8)
    (TMP / "elsewhere").mkdir()
    (SLUG / f"{outside[0]}.jsonl").rename(TMP / "elsewhere" / f"{outside[0]}.jsonl")
    with contextlib.suppress(OSError):            # Windows without the right to make links: nothing to find
        (so.CLAUDE_PROJECTS_DIR / "-link").symlink_to(TMP / "elsewhere", target_is_directory=True)

    async def shown():
        r = await c.get("/api/team", params={"workspace_id": WS, "filter": "all", "sub_limit": 200})
        d = await c.get("/api/team/director/dir")
        rows = [{k: v for k, v in x.items() if k != "transcripts_gone"}
                for x in team._rows("SELECT * FROM subtasks ORDER BY id")]
        return r.json()["subtasks"], d.json()["subtasks"], rows, team._rows("SELECT id, name FROM sessions")
    before = await shown()
    everything = old + recent + active + recheck + pinned + locked + in_use + pins + role + handoff

    team.TRANSCRIPT_DAYS = 0
    await sweep()
    check("days = 0: nothing is deleted", left(everything) == everything, str(left(everything)))
    team.TRANSCRIPT_DAYS = 7

    looked, threads, path_of = [], set(), so._transcript_path

    def spy(sid, cli):
        looked.append(sid)
        threads.add(threading.get_ident())
        return path_of(sid, cli)
    unlink = Path.unlink

    def refuse(self, *a, **kw):
        if self.stem == locked[0]:
            raise PermissionError("in use by another process")
        return unlink(self, *a, **kw)
    so._transcript_path, Path.unlink = spy, refuse
    so._WRITERS[in_use[0]] = {"kind": "terminal"}
    log = await sweep()
    so._transcript_path, Path.unlink = path_of, unlink

    check("finished 8 days ago: builder, both verifiers and reflect are gone, session-env too",
          left(old) == [], str(left(old)))
    check("finished 6 days ago: kept", left(recent) == recent)
    check("still active, or being verified again with an old end date: kept",
          left(active + recheck) == active + recheck, str(left(active + recheck)))
    check("the director, an ordinary agent and a conversation no table knows: kept",
          left(["dir", "plain", "by-hand"]) == ["dir", "plain", "by-hand"])
    check("a transcript another card resumes: kept", left(pinned) == pinned)
    check("a handoff: its verifier's goes, the ordinary agent that did the work keeps its own",
          left(handoff) == [] and left(["plain"]) == ["plain"])
    check("a workflow role: kept", left(role) == role)
    check("a conversation pinned on a team session is not the team's: only the session's own goes",
          left(pins) == [] and left(["by-hand"]) == ["by-hand"])
    check("an older team session on agy: its conversation is gone",
          not (so.AGY_CONVERSATIONS_DIR / f"{agy[0]}.db").exists())
    check("a transcript outside the CLI's folder: kept", (TMP / "elsewhere" / f"{outside[0]}.jsonl").exists())
    check("one open in a terminal right now: kept", left(in_use) == in_use)
    check("a delete that fails does not stop the sweep", left(locked) == locked and not left(pins + handoff))
    lines = [ln for ln in log.splitlines() if "transcript" in ln]
    check("one summary line with the counts, not one per file",
          len(lines) == 1 and "deleted 7 " in lines[0] and "1 failed" in lines[0], log)
    check("the file work is not on the event loop's thread", threads and threading.get_ident() not in threads)

    flag = {r["id"][3:]: r.get("transcripts_gone") for r in team._rows("SELECT * FROM subtasks")}
    check("done rows are marked, a missing transcript counts as done, unfinished ones are not",
          all(flag[k] == 1 for k in ("aa01", "aa05", "aa06", "aa10", "aa11"))
          and not any(flag[k] for k in ("aa02", "aa03", "aa04", "aa08", "aa09")), str(flag))
    after = await shown()
    check("Team tab, director panel, sub-task rows and session rows are exactly as before",
          before == after and any(x["report"] == "report of aa01" for x in after[0]))

    # Second sweep: the failed one and the one that was in use are done now; nothing else is looked at.
    looked.clear()
    del so._WRITERS[in_use[0]]
    kept = left(recent + active + recheck + pinned + role + ["dir", "plain", "by-hand"])
    so._transcript_path = spy
    await sweep()
    check("the next sweep retries what failed or was in use, and looks at nothing else",
          left(locked + in_use) == [] and set(looked) == {*locked, *in_use}, str(set(looked)))
    looked.clear()
    log = await sweep()
    so._transcript_path = path_of
    check("after that a sweep looks at nothing, deletes nothing, says nothing",
          looked == [] and log == ""
          and kept == left(recent + active + recheck + pinned + role + ["dir", "plain", "by-hand"]), f"{looked} {log}")
    await c.aclose()


def terminal(sid):
    """What the dashboard's terminal shows when it opens this session."""
    from starlette.testclient import TestClient
    got = []
    with contextlib.suppress(Exception):          # the socket closes when the fake CLI exits
        with TestClient(so.build_app()).websocket_connect(f"/ws/terminal?session={sid}") as ws:
            while True:
                m = ws.receive()
                if m["type"] == "websocket.close":
                    break
                got.append(m.get("text") or (m.get("bytes") or b"").decode("utf-8", "replace"))
    return "".join(got)


try:
    asyncio.run(main())
    check("opening a deleted sub-agent says so and points to the report", "was deleted" in terminal("aa01-feature")
          and "Team tab" in terminal("aa01-feature"), terminal("aa01-feature")[:300])
    check("…and it opens the same id anew instead of a failing --resume",
          so.terminal_argv(so.get_session("aa01-feature"))[1:] == ["--session-id", "aa01-feature"])
    check("a sub-agent that still has its conversation gets no such line",
          "was deleted" not in terminal("aa02-feature"))
    r = subprocess.run([sys.executable, "-c", "import team; print(team.TRANSCRIPT_DAYS)"], cwd=ROOT,
                       capture_output=True, text=True, env={**os.environ, "ORCH_SUBAGENT_TRANSCRIPT_DAYS": "30"})
    check("the number of days comes from ORCH_SUBAGENT_TRANSCRIPT_DAYS", r.stdout.strip() == "30", r.stdout + r.stderr)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

if fails:
    print(f"\n{len(fails)} FAILED:\n  " + "\n  ".join(fails))
    sys.exit(1)
print("\nall transcript checks passed")
