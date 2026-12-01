#!/usr/bin/env python3
"""Guards for the board: each director's own backlog of cards.

Runs the real MCP tools, the real team state machine and the real HTTP routes against a throwaway
database, a real git repo and a scripted fake CLI. What can go wrong quietly:
  - a director seeing, changing or starting a card on another director's board, or a card someone
    else holds (in_progress); a sub-agent using a board at all; an ownerless card on any board;
  - a deleted card coming back (a list, a count, a link, its sub-agent's progress);
  - a migration losing cards, their status, or giving two cards the same uid;
  - a card that says "in progress" long after its sub-agent failed, or "done" before the work is
    merged;
  - one workspace's cards showing through another workspace's API;
  - cards vanishing with the agent that owned them.

    python3 check_board.py
"""
import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

TMP = Path(tempfile.mkdtemp(prefix="check_board_"))
BIN = TMP / "bin"
BIN.mkdir()
EXE = ".exe" if os.name == "nt" else ""
for name in ("claude", "agy"):
    f = BIN / (name + EXE)
    f.write_bytes(b"")
    f.chmod(0o755)
os.environ.update({
    "ORCH_DB": "check_board", "ORCH_WORKSPACES_ROOT": str(TMP / "ws"), "ORCH_DRY_RUN": "1",
    "CLAUDE_BIN": str(BIN / ("claude" + EXE)), "ORCH_AGY_BIN": str(BIN / ("agy" + EXE)),
    "ORCH_SUBTASK_MAX_ATTEMPTS": "1",
    # The person's name comes from git's global config: never the real one.
    "GIT_CONFIG_GLOBAL": str(TMP / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
})
(TMP / "gitconfig").write_text("[user]\n\tname = Tester One\n", encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import session_orchestrator as so   # noqa: E402
import signal_mcp                   # noqa: E402
import team                         # noqa: E402
import board                        # noqa: E402

fails = []


def check(name, ok, detail=""):
    if not ok:
        fails.append(f"{name}: {detail}")
    print(("FAIL " if not ok else "ok   ") + name + (f" — {detail}" if not ok else ""))


so.DB_DIR = TMP / "db"
assert Path.home() / ".session_orch_db" not in [so.DB_DIR, *so.DB_DIR.parents], so.DB_DIR
db = so.DB_DIR / "check_board.db"
so.init_db()
team._worktrees_root = lambda: TMP / "worktrees"
signal_mcp._INPROC = True


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


REPO = TMP / "repo"
REPO.mkdir()
git("init", "-q", "-b", "main", cwd=REPO)
git("config", "user.email", "dev@example.com", cwd=REPO)
git("config", "user.name", "Dev", cwd=REPO)
(REPO / "app.py").write_text("x = 1\n", encoding="utf-8")
git("add", "-A", cwd=REPO)
git("commit", "-q", "-m", "init", cwd=REPO)

WS = so.DEFAULT_WORKSPACE
WS_B = so.create_workspace("other")["id"]
so.register_session("dir-1", "lead", cwd=str(REPO), model="", workspace_id=WS)
so.register_session("dir-2", "peer", cwd=str(REPO), model="", workspace_id=WS)
so.register_session("sub-x", "sub-x-feature", cwd=str(REPO), model="", workspace_id=WS)
team._set_team("sub-x", "dir-1", "subagent")
so.register_session("dir-3", "alpha", cwd=str(REPO), model="", workspace_id=WS)
so.register_session("dir-4", "beta", cwd=str(REPO), model="", workspace_id=WS)

BUILD = {}       # subtask id → "commit" | "read" | "crash"


async def fake_run(session, prompt, on_event=None, dry_run=False):
    cwd = Path(session.get("cwd") or ".")
    if TMP.resolve() not in cwd.resolve().parents:
        return {"ok": False, "result": f"refusing to write outside {TMP}", "session_id": session["id"],
                "tokens": 0, "raw": {}}
    if "[SUB-AGENT TASK " in prompt:
        st = prompt[prompt.index("[SUB-AGENT TASK ") + 16:].split()[0].rstrip("]")
        act = BUILD.get(st, "commit")
        if act == "crash":
            return {"ok": False, "result": "CLI died", "session_id": session["id"], "tokens": 0, "raw": {}}
        if act == "commit":
            (cwd / "feature.py").write_text("V = 1\n", encoding="utf-8")
            git("add", "feature.py", cwd=cwd)
            git("commit", "-q", "-m", "feature", cwd=cwd)
        return {"ok": True, "result": "done", "session_id": session["id"], "tokens": 1, "raw": {}}
    if "[VERIFY " in prompt:
        st = prompt[prompt.index("[VERIFY ") + 8:].split()[0].rstrip("]")
        i = prompt.find('key="')
        team.submit_verdict(session["name"], st, "PASS", "ran it → ok", key=prompt[i + 5:prompt.index('"', i + 5)])
        return {"ok": True, "result": "verified", "session_id": session["id"], "tokens": 1, "raw": {}}
    return {"ok": True, "result": "noted", "session_id": session["id"], "tokens": 1, "raw": {}}


for eng in so.ENGINES.values():
    eng.run = fake_run


async def drain(rounds=200):
    for _ in range(rounds):
        sigs = so.eligible_signals()
        if sigs:
            for s in sigs:
                await so.process_signal(s)
            continue
        if team._bg:
            await asyncio.gather(*list(team._bg), return_exceptions=True)
            continue
        return


def card(cid):
    return team._row("SELECT * FROM board_cards WHERE id = ?", (cid,))


def cid_of(res):
    return int(res.split("Card ")[1].split()[0])


async def add(role, title, body=""):
    return cid_of(await signal_mcp.board_add(from_role=role, title=title, body=body))


async def case_a():
    res = await signal_mcp.board_add(from_role="lead", title="Write the docs", body="guide page")
    c = card(cid_of(res))
    check("a) board_add makes a todo card for the caller, source agent, with a uid and the person's name",
          c and c["status"] == "todo" and c["owner_id"] == "dir-1" and c["source"] == "agent"
          and c["body"] == "guide page" and len(c["uid"]) == 32 and c["created_by"] == "Tester One"
          and c["deleted_at"] == "", f"{res} {c and dict(c)}")
    mine = await signal_mcp.board_list(from_role="lead")
    theirs = await signal_mcp.board_list(from_role="peer")
    check("a) board_list shows a director its own cards only",
          "Write the docs" in mine and "Write the docs" not in theirs, f"{mine[:120]} / {theirs[:120]}")
    refused = [await signal_mcp.board_add(from_role="sub-x-feature", title="sneak"),
               await signal_mcp.board_list(from_role="sub-x-feature"),
               await signal_mcp.board_update(from_role="sub-x-feature", card_id=c["id"], status="done")]
    check("a) a team session is refused by every board tool",
          all(r.startswith("⛔") for r in refused) and card(c["id"])["status"] == "todo", str(refused))
    empty = await signal_mcp.board_add(from_role="lead", title="  ")
    check("a) a card needs a title", empty.startswith("⛔"), empty)


async def case_b():
    cid = await add("lead", "Old title")
    res = await signal_mcp.board_update(from_role="lead", card_id=cid, status="in_progress",
                                        title="New title", body="details")
    c = card(cid)
    check("b) board_update changes status, title and body",
          (c["status"], c["title"], c["body"]) == ("in_progress", "New title", "details"), f"{res} {c}")
    other = await signal_mcp.board_update(from_role="peer", card_id=cid, status="dropped")
    check("b) another director's card is not found",
          other.startswith("⛔") and "not found" in other and card(cid)["status"] == "in_progress", other)
    bad = await signal_mcp.board_update(from_role="lead", card_id=cid, status="blocked")
    check("b) an invalid status is refused", bad.startswith("⛔") and card(cid)["status"] == "in_progress", bad)
    bad = await signal_mcp.board_list(from_role="lead", status="blocked")
    check("b) board_list refuses an invalid status filter", bad.startswith("⛔"), bad)


async def spawn(cid, playbook="feature", build="commit", role="lead"):
    res = await signal_mcp.spawn_subagent(from_role=role, playbook=playbook, brief="do it",
                                          done_when="it works", card_id=cid)
    if res.startswith("⛔"):
        return res
    st = res.split()[1]
    BUILD[st] = build
    return st


async def case_c():
    cid = await add("lead", "Feature X")
    st = await spawn(cid)
    c = card(cid)
    check("c) spawn_subagent(card_id=…) sets in_progress and links the task",
          c["status"] == "in_progress" and c["subtask_id"] == st and team.get_subtask(st), f"{st} {c}")
    team.cancel(st)
    await drain()
    theirs = await add("peer", "Peer's work")
    await signal_mcp.board_update(from_role="peer", card_id=theirs, status="in_progress")
    res = await spawn(theirs)
    check("c) a spawn link on another director's card is refused as not found",
          str(res).startswith("⛔") and "not found" in str(res) and card(theirs)["subtask_id"] == "", str(res))
    await signal_mcp.board_update(from_role="peer", card_id=theirs, status="todo")
    await signal_mcp.board_update(from_role="lead", card_id=cid, status="done")
    n = len(team._rows("SELECT id FROM subtasks"))
    res = await spawn(cid)
    check("c) a done card is refused, and no task is created",
          str(res).startswith("⛔") and len(team._rows("SELECT id FROM subtasks")) == n, str(res))
    st = await spawn(0)
    check("c) spawn without a card works as before", not str(st).startswith("⛔") and team.get_subtask(st),
          str(st))
    team.cancel(st)
    await drain()


async def case_d():
    cid = await add("lead", "Will fail")
    st = await spawn(cid, build="crash")
    await drain()
    c = card(cid)
    check("d) linked task failed → todo with a note saying why",
          team.get_subtask(st)["status"] == "failed" and c["status"] == "todo" and st in c["note"]
          and "failed" in c["note"], f"{team.get_subtask(st)['status']} {c}")

    cid = await add("lead", "Will be cancelled")
    st = await spawn(cid)
    team.cancel(st, by_user=True)
    await drain()
    c = card(cid)
    check("d) linked task cancelled → todo", c["status"] == "todo" and "cancelled" in c["note"], str(c))

    cid = await add("lead", "Look into Y")
    st = await spawn(cid, playbook="investigate", build="read")
    await drain()
    c = card(cid)
    check("d) investigate passed → done", team.get_subtask(st)["status"] == "passed" and c["status"] == "done",
          f"{team.get_subtask(st)['status']} {team.get_subtask(st)['reason']} {c}")

    cid = await add("lead", "Build Z")
    st = await spawn(cid)
    await drain()
    t, c = team.get_subtask(st), card(cid)
    check("d) code task passed → still in_progress, waiting for merge",
          t["status"] == "passed" and t["branch"] and c["status"] == "in_progress"
          and "waiting for merge" in c["note"], f"{t['status']} {t['reason']} {c}")
    git("merge", "-q", "--no-ff", "-m", f"merge {t['branch']}", t["branch"], cwd=REPO)
    cleaned = team.sweep_merged()
    c = card(cid)
    check("d) after a real merge and sweep_merged → done",
          st in cleaned and c["status"] == "done" and "merged" in c["note"], f"{cleaned} {c}")

    cid = await add("lead", "Dropped while running")
    st = await spawn(cid, build="crash")
    await signal_mcp.board_update(from_role="lead", card_id=cid, status="dropped")
    await drain()
    check("d) a card dropped by hand stays dropped when its task fails", card(cid)["status"] == "dropped",
          str(card(cid)))

    cid = await add("lead", "Discard me")
    st = await spawn(cid)
    await drain()
    team.discard(st)
    c = card(cid)
    check("d) a passed task discarded by the user → todo", c["status"] == "todo" and "discarded" in c["note"],
          str(c))


async def case_e():
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=so.build_app()),
                                 base_url="http://test") as c:
        n = len(team._rows("SELECT id FROM board_cards"))
        r = await c.post("/api/board", json={"workspace_id": WS, "owner_id": "dir-2", "title": "From the UI"})
        check("e) POST /api/board is gone (the user no longer adds cards) and makes no card",
              r.status_code in (404, 405) and len(team._rows("SELECT id FROM board_cards")) == n, r.text)
        made = board.add(WS, "dir-2", "From the UI")
        r = await c.get("/api/board", params={"workspace_id": WS, "owner_id": "dir-2"})
        cards = r.json()["cards"]
        check("e) GET lists that owner's cards only, with open counts",
              {x["owner_id"] for x in cards} == {"dir-2"}
              and [x["title"] for x in cards] == ["From the UI", "Peer's work"]
              and r.json()["open"].get("dir-2") == len(cards) and "proposed" not in r.json(), r.text[:300])
        r = await c.post(f"/api/board/{made['id']}", json={"workspace_id": WS, "status": "in_progress",
                                                           "title": "Renamed", "body": "more"})
        check("e) POST /api/board/<id> updates it",
              r.status_code == 200 and (r.json()["status"], r.json()["title"], r.json()["body"])
              == ("in_progress", "Renamed", "more"), r.text)
        r = await c.post(f"/api/board/{made['id']}", json={"workspace_id": WS, "status": "nope"})
        check("e) an invalid status is a 400", r.status_code == 400, r.text)
        r = await c.get("/api/board", params={"workspace_id": WS})
        check("e) GET without a director lists no cards (still counts the open ones)",
              r.json()["cards"] == [] and r.json()["open"].get("dir-2") == len(cards), r.text[:300])
        r = await c.get("/api/board", params={"workspace_id": WS_B, "owner_id": "dir-2"})
        check("e) workspace B does not list workspace A's cards", r.json()["cards"] == [], r.text)
        r1 = await c.post(f"/api/board/{made['id']}", json={"workspace_id": WS_B, "status": "dropped"})
        r2 = await c.delete(f"/api/board/{made['id']}", params={"workspace_id": WS_B})
        check("e) workspace B cannot change or delete it",
              r1.status_code == 404 and r2.status_code == 404 and card(made["id"])["status"] == "in_progress",
              f"{r1.status_code} {r2.status_code}")
        r = await c.delete(f"/api/board/{made['id']}", params={"workspace_id": WS})
        check("e) DELETE /api/board/<id> leaves a tombstone",
              r.status_code == 200 and card(made["id"])["deleted_at"], r.text)


async def case_f():
    n = len(team._rows("SELECT id FROM board_cards WHERE owner_id = 'dir-2'"))
    team.on_session_removed("dir-2")
    so.unregister_session("dir-2")
    left = len(team._rows("SELECT id FROM board_cards WHERE owner_id = 'dir-2'"))
    check("f) cards survive their owner being unregistered", n > 0 and left == n and not so.get_session("dir-2"),
          f"{n} → {left}")


def case_g():
    """Proposals were removed (2026-12): waiting ones become dropped cards, their settings table goes."""
    old = sqlite3.connect(TMP / "old.db")
    old.executescript("""CREATE TABLE board_cards (id INTEGER PRIMARY KEY AUTOINCREMENT,
        workspace_id TEXT NOT NULL DEFAULT 'default', owner_id TEXT NOT NULL, title TEXT NOT NULL,
        body TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'todo',
        source TEXT NOT NULL DEFAULT 'user', subtask_id TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        url TEXT NOT NULL DEFAULT '', decision TEXT NOT NULL DEFAULT '', decision_reason TEXT NOT NULL DEFAULT '');
        CREATE TABLE planners (owner_id TEXT PRIMARY KEY, brief TEXT);
        INSERT INTO board_cards (owner_id, title, created_at, updated_at) VALUES ('d', 'kept', 't', 't');
        INSERT INTO board_cards (owner_id, title, status, source, url, created_at, updated_at)
            VALUES ('d', 'idea', 'proposed', 'agent', 'https://example.com', 't', 't');""")
    board.migrate(old)
    first = old.execute("SELECT * FROM board_cards ORDER BY id").fetchall()
    board.migrate(old)
    second = old.execute("SELECT * FROM board_cards ORDER BY id").fetchall()
    tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    rows = old.execute("SELECT title, status, note FROM board_cards ORDER BY id").fetchall()
    old.close()
    check("g) migrate: a proposed card becomes dropped with a note, others stay, planners is dropped",
          rows == [("kept", "todo", ""), ("idea", "dropped", "proposal, planner removed")]
          and "planners" not in tables, f"{rows} {tables}")
    check("g) migrate twice changes nothing", first == second, f"{first} / {second}")


async def case_h():
    """A migrated proposal, even one the user had rejected, moves back to todo (HTTP and agent)."""
    import httpx
    cols = {r["name"] for r in team._rows("PRAGMA table_info(board_cards)")}
    if "decision" not in cols:     # a database made before proposals were removed still has it
        team._exec("ALTER TABLE board_cards ADD COLUMN decision TEXT NOT NULL DEFAULT ''")
    now = so._now()
    ids = [team._exec("INSERT INTO board_cards (workspace_id, owner_id, title, status, source, decision, "
                      "created_at, updated_at) VALUES (?, 'dir-1', ?, ?, 'agent', ?, ?, ?)",
                      (WS, t, st, d, now, now))
           for t, st, d in (("Old idea", "proposed", ""), ("Rejected idea", "dropped", "rejected"))]
    so.init_db()
    so.init_db()
    c = card(ids[0])
    check("h) init_db drops a waiting proposal with the note",
          (c["status"], c["note"]) == ("dropped", "proposal, planner removed"), str(dict(c)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=so.build_app()),
                                 base_url="http://test") as cl:
        r = await cl.post(f"/api/board/{ids[0]}", json={"workspace_id": WS, "status": "todo"})
        r2 = await cl.post(f"/api/board/{ids[0]}", json={"workspace_id": WS, "status": "proposed"})
    check("h) the user moves a migrated card back to todo; 'proposed' is no longer a status",
          r.status_code == 200 and r.json()["status"] == "todo" and r2.status_code == 400, f"{r.text} {r2.text}")
    m = await signal_mcp.board_update(from_role="lead", card_id=ids[1], status="todo")
    check("h) the owner agent may move a card the user once rejected back to todo",
          not m.startswith("⛔") and card(ids[1])["status"] == "todo", m)
    res = await spawn(ids[1])
    check("h) spawn_subagent(card_id=<that card>) is allowed", not str(res).startswith("⛔"), str(res))
    await drain()


async def case_i():
    names = {t.name for t in await signal_mcp.mcp.list_tools()}
    mine = sorted(n for n in names if n.startswith("board_") or "brief" in n)
    check("i) the board MCP tools are add, list, sync and update only",
          mine == ["board_add", "board_list", "board_sync", "board_update"],
          str(mine))
    docs = {t.name: t.description for t in await signal_mcp.mcp.list_tools() if t.name in mine and t.name != "board_sync"}
    check("i) every board tool speaks of your board; list and update explain holding",
          all("your board" in d.lower() for d in docs.values())
          and all("held" in docs[n] or "holds" in docs[n] for n in ("board_list", "board_update")), str(docs)[:300])
    routes = sorted((r.path, sorted(r.methods)) for r in board.routes(None, None, None))
    check("i) the board HTTP routes are list (GET), share settings, sync and one card (POST, DELETE) only",
          routes == [("/api/board", ["GET", "HEAD"]), ("/api/board/share", ["GET", "HEAD", "POST"]),
                     ("/api/board/sync", ["POST"]), ("/api/board/{cid:int}", ["DELETE", "POST"])], str(routes))


async def case_j():
    """Rules 1 and 3: a director's board is its own; an in_progress card is held by (person, agent)."""
    import httpx
    cid = await add("alpha", "Own work")
    seen = await signal_mcp.board_list(from_role="beta")
    r1 = await signal_mcp.board_update(from_role="beta", card_id=cid, title="steal", status="in_progress")
    r2 = await spawn(cid, role="beta")
    c = card(cid)
    check("j) another director neither lists, changes nor links the card: not found",
          f'"id": {cid},' not in seen and r1.startswith("⛔") and "not found" in r1 and str(r2).startswith("⛔")
          and "not found" in str(r2) and (c["title"], c["status"], c["subtask_id"]) == ("Own work", "todo", ""),
          f"{r1} / {r2}")
    r = await signal_mcp.board_update(from_role="alpha", card_id=cid, status="in_progress")
    c = card(cid)
    check("j) the director takes its card: claim = (person, its name), board unchanged",
          not r.startswith("⛔") and (c["owner_id"], c["claimed_by"], c["claimed_agent"]) == ("dir-3", "Tester One", "alpha"),
          f"{r} {dict(c)}")
    rows = json.loads(await signal_mcp.board_list(from_role="alpha", status="in_progress"))
    check("j) board_list shows the holder of an in_progress card",
          any(x["id"] == cid and x["held_by"] == "Tester One · alpha" for x in rows), str(rows)[:300])
    mine = await signal_mcp.board_update(from_role="alpha", card_id=cid, body="still mine")
    check("j) the holder may still change it", not mine.startswith("⛔") and card(cid)["body"] == "still mine", mine)
    for who, agent_name in (("Other Person", "alpha"), ("Tester One", "someone")):
        team._exec("UPDATE board_cards SET claimed_by = ?, claimed_agent = ? WHERE id = ?", (who, agent_name, cid))
        r1 = await signal_mcp.board_update(from_role="alpha", card_id=cid, title="mine?")
        r2 = await spawn(cid, role="alpha")
        c = card(cid)
        check(f"j) held by {who} · {agent_name} (not this person and agent): the director's update and link are "
              "refused, naming the holder",
              r1.startswith("⛔") and f"{who} · {agent_name}" in r1 and str(r2).startswith("⛔")
              and f"{who} · {agent_name}" in str(r2) and (c["title"], c["subtask_id"]) == ("Own work", ""),
              f"{r1} / {r2}")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=so.build_app()),
                                 base_url="http://test") as cl:
        r1 = await cl.post(f"/api/board/{cid}", json={"workspace_id": WS, "title": "User edit"})
        r2 = await cl.post(f"/api/board/{cid}", json={"workspace_id": WS, "status": "todo"})
        c = card(cid)
        check("j) the user edits and moves a held card; leaving in_progress clears the claim",
              r1.status_code == r2.status_code == 200 and (c["title"], c["status"], c["claimed_by"], c["claimed_agent"])
              == ("User edit", "todo", "", ""), f"{r1.text} {r2.text}")
        st = await spawn(cid, role="alpha")
        c = card(cid)
        check("j) once free, the director takes it by linking a sub-agent",
              not str(st).startswith("⛔") and (c["status"], c["owner_id"], c["claimed_agent"], c["claimed_by"],
                                                c["subtask_id"]) == ("in_progress", "dir-3", "alpha", "Tester One", st),
              f"{st} {dict(c)}")
        team.cancel(st)
        await drain()
        c = card(cid)
        check("j) its task cancelled → todo and free again", (c["status"], c["claimed_by"], c["claimed_agent"])
              == ("todo", "", ""), str(dict(c)))
        r = await cl.post(f"/api/board/{cid}", json={"workspace_id": WS, "status": "in_progress"})
        c = card(cid)
        check("j) a user move into in_progress: held by this person and the board's director",
              r.status_code == 200 and (c["owner_id"], c["claimed_by"], c["claimed_agent"]) == ("dir-3", "Tester One", "alpha"),
              str(dict(c)))
        ok = await signal_mcp.board_update(from_role="alpha", card_id=cid, status="todo")
        check("j) ...so the director may still change it", not ok.startswith("⛔") and card(cid)["status"] == "todo", ok)


async def case_o():
    """A claim with no person (made before claims, or while no name was known) is the director's own,
    unless it names another agent."""
    for label, by, agent_name in (("a) agent only", "", "alpha"), ("b) both empty", "", ""),
                                  ("c) another person", "Someone Else", "alpha"),
                                  ("d) another agent", "", "other-agent")):
        cid = await add("alpha", "Old claim")
        team._exec("UPDATE board_cards SET status = 'in_progress', claimed_by = ?, claimed_agent = ? WHERE id = ?",
                   (by, agent_name, cid))
        link = board.check_link(WS, cid, so.get_session("dir-3"))
        r1 = await signal_mcp.board_update(from_role="alpha", card_id=cid, title="Mine")
        held = card(cid)["title"]
        r2 = await signal_mcp.board_update(from_role="alpha", card_id=cid, status="done")
        c = card(cid)
        got = f"{board.person()} | {link} | {r1} | {r2} | {dict(c)}"
        if label[0] in "ab":
            check(f"o{label}, no person: the director's link, title edit and move to done succeed",
                  board.person() == "Tester One" and not link and not r1.startswith("⛔") and held == "Mine"
                  and not r2.startswith("⛔") and c["status"] == "done", got)
        else:
            who = " · ".join(x for x in (by, agent_name) if x)
            check(f"o{label}: refused, naming the holder",
                  all(who in x for x in (link, r1, r2)) and r1.startswith("⛔") and r2.startswith("⛔")
                  and (c["title"], c["status"]) == ("Old claim", "in_progress"), got)


def case_n():
    """Rule 8: cards with no director (owner_id '') stay in the table and are on no board."""
    now = so._now()
    cid = team._exec("INSERT INTO board_cards (workspace_id, owner_id, title, uid, created_at, updated_at) "
                     "VALUES (?, '', 'Ownerless', ?, ?, ?)", (WS, "fe" * 16, now, now))
    boards = [board.list_cards(WS, d) for d in ("dir-1", "dir-3", "dir-4", "")]
    check("n) an ownerless card is on no director's board and still in the table",
          card(cid) and not any(x["id"] == cid for b in boards for x in b) and boards[-1] == [], str(boards[-1]))


async def case_k():
    """Rule 5: delete leaves a tombstone that nothing lists, counts, changes, links or revives."""
    import httpx
    cid = await add("alpha", "To delete")
    st = await spawn(cid, role="alpha")
    before = board.open_counts(WS).get("dir-3", 0)
    uid = card(cid)["uid"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=so.build_app()),
                                 base_url="http://test") as cl:
        r = await cl.delete(f"/api/board/{cid}", params={"workspace_id": WS})
        listed = (await cl.get("/api/board", params={"workspace_id": WS})).json()["cards"]
        again = await cl.delete(f"/api/board/{cid}", params={"workspace_id": WS})
    c = card(cid)
    check("k) DELETE keeps the row with deleted_at and its uid",
          r.status_code == 200 and c and c["deleted_at"] and c["updated_at"] == c["deleted_at"] and c["uid"] == uid,
          f"{r.text} {c and dict(c)}")
    lists = [await signal_mcp.board_list(from_role=n) for n in ("alpha", "beta", "lead")]
    check("k) a deleted card is in no list and no open count",
          all(x["id"] != cid for x in listed) and not any(f'"id": {cid},' in x for x in lists)
          and board.open_counts(WS).get("dir-3", 0) == before - 1 and again.status_code == 404,
          f"{before} → {board.open_counts(WS)}")
    u = await signal_mcp.board_update(from_role="alpha", card_id=cid, status="todo")
    s2 = await spawn(cid, role="alpha")
    check("k) board_update and a spawn link on it are refused as not found",
          u.startswith("⛔") and "not found" in u and str(s2).startswith("⛔") and "not found" in str(s2), f"{u} / {s2}")
    team.cancel(st)
    await drain()
    c = card(cid)
    check("k) its sub-agent's later status change does not revive it",
          c["deleted_at"] and c["status"] == "in_progress" and "cancelled" not in c["note"], str(dict(c)))


def case_l():
    """Rule 8: a board made before holding (two agents, every status) keeps every card."""
    old = sqlite3.connect(TMP / "old2.db")
    old.executescript("""CREATE TABLE sessions (id TEXT PRIMARY KEY, name TEXT NOT NULL);
        INSERT INTO sessions VALUES ('s1', 'first'), ('s2', 'second');
        CREATE TABLE board_cards (id INTEGER PRIMARY KEY AUTOINCREMENT,
        workspace_id TEXT NOT NULL DEFAULT 'default', owner_id TEXT NOT NULL, title TEXT NOT NULL,
        body TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'todo',
        source TEXT NOT NULL DEFAULT 'user', subtask_id TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);""")
    seed = [("s1", "t1", "b1", "todo"), ("s1", "t2", "b2", "in_progress"), ("s2", "t3", "b3", "done"),
            ("s2", "t4", "b4", "dropped"), ("s2", "t5", "", "in_progress"), ("gone", "t6", "b6", "in_progress")]
    old.executemany("INSERT INTO board_cards (owner_id, title, body, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 't', 't')", seed)
    board.migrate(old)
    first = list(old.iterdump())
    board.migrate(old)
    second = list(old.iterdump())
    rows = old.execute("SELECT id, owner_id, title, body, status, uid, claimed_agent, claimed_by, deleted_at, "
                       "created_by FROM board_cards ORDER BY id").fetchall()
    old.close()
    check("l) migrate keeps id, owner, title, body and status of every card",
          [r[:5] for r in rows] == [(i + 1, *s) for i, s in enumerate(seed)], str(rows))
    check("l) every card gets its own uid; none is deleted",
          len({r[5] for r in rows}) == len(rows) and all(len(r[5]) == 32 and r[8] == "" for r in rows), str(rows))
    check("l) an in_progress card is held by its owner's name if that agent still exists",
          [r[6] for r in rows] == ["", "first", "", "", "second", ""] and all(r[7] == r[9] == "" for r in rows),
          str(rows))
    check("l) a second migrate changes nothing", first == second, "dump differs")


async def case_m():
    """Rule 4: the person's name is the board_user setting, else git's user.name, else ''."""
    so.set_setting("board_user", "Board Person")
    named = board.person()
    so.set_setting("board_user", "")
    board._PERSON.clear()
    plain = board.person()
    path, cfg = os.environ["PATH"], os.environ["GIT_CONFIG_GLOBAL"]
    results = []
    try:
        for env in ({"PATH": str(TMP / "no-git")}, {"GIT_CONFIG_GLOBAL": str(TMP / "empty-gitconfig")}):
            os.environ.update(env)
            board._PERSON.clear()
            cid = await add("alpha", "No name")
            r = await signal_mcp.board_update(from_role="alpha", card_id=cid, status="in_progress")
            c = card(cid)
            results.append((board.person(), c["created_by"], c["claimed_by"], c["claimed_agent"], r.startswith("⛔")))
            os.environ.update(PATH=path, GIT_CONFIG_GLOBAL=cfg)
    finally:
        os.environ.update(PATH=path, GIT_CONFIG_GLOBAL=cfg)
        board._PERSON.clear()
    check("m) board_user wins over git; else git's global user.name", (named, plain) == ("Board Person", "Tester One"),
          f"{named} / {plain}")
    check("m) without git or without user.name, cards are added and taken with an empty name",
          results == [("", "", "", "alpha", False)] * 2, str(results))


async def main():
    for case in (case_a, case_b, case_c, case_d, case_e, case_j, case_o, case_k, case_l, case_m, case_n, case_f, case_g,
                 case_h, case_i):
        try:
            res = case()
            if asyncio.iscoroutine(res):
                await res
        except Exception as e:  # noqa: BLE001 — a missing function is a FAIL line, not a traceback
            check(f"{case.__name__} ran", False, repr(e))


try:
    asyncio.run(main())
finally:
    for st in team._rows("SELECT * FROM subtasks"):
        team.remove_worktree(st)
    shutil.rmtree(TMP, ignore_errors=True)

if fails:
    print(f"\n{len(fails)} FAILED:\n  " + "\n  ".join(fails))
    sys.exit(1)
print("\nall board checks passed")
