#!/usr/bin/env python3
"""Guards for sharing a director's board through a git remote (board_sync.py).

Two independent databases (machines X and Y) in one process, each with two directors; X's lead-x and
Y's lead-y2 share one board through a bare repo in a temp dir, a third clone plays "someone else". What
can go wrong quietly:
  - another director's cards sent, or the remote's cards landing on the wrong board, or a card moved
    silently from one board to another; one remote linked to two boards;
  - a card or an edit lost: an older edit winning, a deleted card coming back, a push race dropping work;
  - a local-only field (id, owner_id, subtask_id, workspace_id, note) leaking into the shared files;
  - a card held on another machine that a local agent can still change;
  - a poisoned remote breaking the sync, adding bad cards, or writing outside the board folder;
  - a link that makes git run a command (ext::, -o…), or a password stored;
  - git hanging or freezing the server.

    python3 check_board_sync.py
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

TMP = Path(tempfile.mkdtemp(prefix="check_board_sync_"))
(TMP / "home").mkdir()
BIN = TMP / "bin"
BIN.mkdir()
EXE = ".exe" if os.name == "nt" else ""
for name in ("claude", "agy"):
    f = BIN / (name + EXE)
    f.write_bytes(b"")
    f.chmod(0o755)
os.environ.update({
    "ORCH_DB": "check_board_sync", "ORCH_WORKSPACES_ROOT": str(TMP / "ws"), "ORCH_DRY_RUN": "1",
    "CLAUDE_BIN": str(BIN / ("claude" + EXE)), "ORCH_AGY_BIN": str(BIN / ("agy" + EXE)),
    "HOME": str(TMP / "home"), "USERPROFILE": str(TMP / "home"),
    "GIT_CONFIG_GLOBAL": str(TMP / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
})
(TMP / "gitconfig").write_text("[user]\n\tname = Nobody\n", encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx                        # noqa: E402
import logging                      # noqa: E402
import session_orchestrator as so   # noqa: E402
import signal_mcp                   # noqa: E402
import team                         # noqa: E402
import board                        # noqa: E402
import board_sync                   # noqa: E402

signal_mcp._INPROC = True
logging.getLogger("httpx").setLevel(logging.WARNING)
fails = []


def check(name, ok, detail=""):
    if not ok:
        fails.append(f"{name}: {detail}")
    print(("FAIL " if not ok else "ok   ") + name + (f" — {detail}" if not ok else ""))


def git(*args, cwd=None):
    return subprocess.run(["git", "-c", "user.name=Third", "-c", "user.email=third@example.com", *args],
                          cwd=cwd, capture_output=True, text=True, encoding="utf-8")


BARE = TMP / "remote.git"
BARE2 = TMP / "remote2.git"
for _b in (BARE, BARE2):
    git("init", "-q", "--bare", "-b", "main", str(_b))
URL = str(BARE)
WS = so.DEFAULT_WORKSPACE
MACHINES = {}


def use(m):
    """Switch this process to machine m's database (X or Y)."""
    so.DB_DIR = TMP / m / "db"
    board._PERSON.clear()


for m, person, director in (("X", "Person X", "lead-x"), ("Y", "Person Y", "lead-y")):
    use(m)
    so.init_db()
    so.set_setting("board_user", person)
    so.register_session(f"dir-{m}", director, cwd=str(TMP), model="", workspace_id=WS)
    so.register_session(f"dir-{m}2", director + "2", cwd=str(TMP), model="", workspace_id=WS)
    so.register_session(f"sub-{m}", f"sub-{m}-feature", cwd=str(TMP), model="", workspace_id=WS)
    team._set_team(f"sub-{m}", f"dir-{m}", "subagent")
    MACHINES[m] = director
OWNER = {"X": "dir-X", "Y": "dir-Y2"}     # the board each machine links to the shared remote: names differ
assert all(Path.home() / ".session_orch_db" not in [TMP / m / "db", *(TMP / m / "db").parents] for m in "XY")


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=so.build_app()), base_url="http://test")


async def http_sync(m, owner=None):
    use(m)
    async with client() as c:
        r = await c.post("/api/board/sync", json={"workspace_id": WS, "owner_id": owner or OWNER[m]})
    assert r.status_code == 200, r.text
    return r


def row(m, uid):
    use(m)
    return team._row("SELECT * FROM board_cards WHERE uid = ?", (uid,))


def remote_file(uid, bare=BARE):
    p = git("--git-dir", str(bare), "show", f"main:cards/{uid}.json")
    return json.loads(p.stdout) if p.returncode == 0 else None


def safe_file(name):
    """A remote file as JSON, or None (the poisoned remote holds files that are not)."""
    try:
        return remote_file(name[6:-5])
    except ValueError:
        return None


def remote_files(bare=BARE):
    p = git("--git-dir", str(bare), "ls-tree", "-r", "--name-only", "main")
    return p.stdout.split()


def third():
    """A fresh clone of the remote: the third person."""
    d = TMP / f"third-{time.monotonic_ns()}"
    git("clone", "-q", "-b", "main", "--", URL, str(d))
    return d


async def case_round_trip():
    use("X")
    ids = [int((await signal_mcp.board_add(from_role="lead-x", title=t, body="details")).split()[1])
           for t in ("First card", "Second card")]
    other = board.add(WS, "dir-X2", "X2's own card")
    async with client() as c:
        r = await c.post("/api/board/share", json={"workspace_id": WS, "owner_id": "dir-X", "remote": URL})
        g = await c.get("/api/board/share", params={"workspace_id": WS, "owner_id": "dir-X"})
        g2 = await c.get("/api/board/share", params={"workspace_id": WS, "owner_id": "dir-X2"})
        s = await c.post("/api/board/sync", json={"workspace_id": WS, "owner_id": "dir-X"})
        r2 = await c.post("/api/board/share", json={"workspace_id": WS, "owner_id": "dir-X2", "remote": URL})
        r3 = await c.post("/api/board/share", json={"workspace_id": WS, "owner_id": "sub-X", "remote": str(BARE2)})
        r4 = await c.post("/api/board/share", json={"workspace_id": WS, "owner_id": "dir-X2", "remote": str(BARE2)})
        s2 = await c.post("/api/board/sync", json={"workspace_id": WS, "owner_id": "dir-X2"})
    check("X saves the remote for lead-x's board and reads it back with its name; lead-x2's board has none",
          r.status_code == 200 and g.json()["remote"] == URL and g.json()["name"] == "Person X"
          and g2.json()["remote"] == "" and g.json()["folder"] != g2.json()["folder"], f"{r.text} {g.text} {g2.text}")
    check("X's sync of lead-x's board sends its 2 cards", "error" not in s.json() and s.json()["sent"] == 2, s.text)
    check("the same remote for lead-x2's board on X is refused with a clear message; a sub-agent has no board",
          r2.status_code == 400 and "already linked to another board" in r2.json()["error"]
          and board_sync.remote(WS, "dir-X2") == str(BARE2) and r3.status_code == 400, f"{r2.text} {r3.text}")
    check("lead-x2's board syncs to its own remote: only its card",
          r4.status_code == 200 and "error" not in s2.json()
          and remote_files(BARE2) == [f"cards/{other['uid']}.json"], f"{s2.text} {remote_files(BARE2)}")
    uids = [team._row("SELECT uid FROM board_cards WHERE id = ?", (i,))["uid"] for i in ids]
    files = [remote_file(u) for u in uids]
    check("the remote has cards/<uid>.json with exactly the travelling keys, times in UTC Z",
          all(f and sorted(f) == sorted(board_sync.KEYS) and f["created_at"].endswith("Z")
              and f["updated_at"].endswith("Z") and f["deleted_at"] == "" for f in files)
          and sorted(remote_files()) == sorted(f"cards/{u}.json" for u in uids), str(files)[:300])
    check("lead-x2's card is not in lead-x's remote", not remote_file(other["uid"]), str(remote_files()))
    raw = git("--git-dir", str(BARE), "show", f"main:cards/{uids[0]}.json").stdout
    check("a card file is sorted, indented JSON ending in a newline",
          raw == json.dumps(files[0], indent=2, sort_keys=True, ensure_ascii=False) + "\n", raw[:200])
    use("Y")
    async with client() as c:
        await c.post("/api/board/share", json={"workspace_id": WS, "owner_id": "dir-Y2", "remote": URL})
        s = await c.post("/api/board/sync", json={"workspace_id": WS, "owner_id": "dir-Y2"})
        listed = (await c.get("/api/board", params={"workspace_id": WS, "owner_id": "dir-Y2"})).json()["cards"]
        empty = (await c.get("/api/board", params={"workspace_id": WS, "owner_id": "dir-Y"})).json()["cards"]
    mcp_list = await signal_mcp.board_list(from_role="lead-y2")
    mcp_other = await signal_mcp.board_list(from_role="lead-y")
    got = {c["uid"]: c for c in listed}
    check("Y links lead-y2 (another name) and receives both cards onto lead-y2's board, created by Person X",
          "error" not in s.json() and s.json()["received"] == 2 and set(uids) == set(got)
          and all(got[u]["created_by"] == "Person X" and got[u]["owner_id"] == "dir-Y2" for u in uids)
          and "First card" in mcp_list, f"{s.text} {listed}")
    check("lead-y's board on Y stays empty", empty == [] and "First card" not in mcp_other, f"{empty} {mcp_other}")
    x = row("X", uids[0])
    y = row("Y", uids[0])
    check("times survive the round trip (same instant on both)",
          board_sync._utc(x["updated_at"]) == board_sync._utc(y["updated_at"]), f"{x['updated_at']} {y['updated_at']}")
    return uids


async def case_held(uids):
    use("Y")
    yid = row("Y", uids[0])["id"]
    r = await signal_mcp.board_update(from_role="lead-y2", card_id=yid, status="in_progress")
    await http_sync("Y")
    s = await http_sync("X")
    x = row("X", uids[0])
    use("X")
    upd = await signal_mcp.board_update(from_role="lead-x", card_id=x["id"], title="steal")
    link = board.check_link(WS, x["id"], so.get_session("dir-X"))
    check("Y's lead-y2 takes a card, syncs; X shows it on lead-x's board held by Person Y · lead-y2",
          not r.startswith("⛔") and "error" not in s.json() and x["status"] == "in_progress"
          and board.holder(x) == "Person Y · lead-y2" and x["owner_id"] == "dir-X", f"{r} {s.text} {dict(x)}")
    check("X's lead-x is refused updating or linking it, naming the holder",
          upd.startswith("⛔") and "Person Y · lead-y2" in upd and "Person Y · lead-y2" in link
          and row("X", uids[0])["title"] == "First card", f"{upd} / {link}")
    async with client() as c:
        r1 = await c.post(f"/api/board/{x['id']}", json={"workspace_id": WS, "title": "First card!"})
    check("the user on X may still edit it", r1.status_code == 200 and row("X", uids[0])["title"] == "First card!",
          r1.text)
    use("Y")
    await signal_mcp.board_update(from_role="lead-y2", card_id=yid, status="todo")
    await http_sync("Y")
    await http_sync("X")
    await http_sync("Y")
    use("X")
    took = await signal_mcp.board_update(from_role="lead-x", card_id=x["id"], status="in_progress")
    x = row("X", uids[0])
    check("back in todo and synced both ways, lead-x takes it",
          not took.startswith("⛔") and (x["status"], board.holder(x)) == ("in_progress", "Person X · lead-x"),
          f"{took} {dict(x)}")
    await signal_mcp.board_update(from_role="lead-x", card_id=x["id"], status="todo")
    await http_sync("X")
    await http_sync("Y")


async def case_newest_wins(uids):
    uid = uids[1]
    use("X")
    board.update(WS, row("X", uid)["id"], title="X's title")
    time.sleep(0.01)
    use("Y")
    board.update(WS, row("Y", uid)["id"], title="Y's title")
    await http_sync("Y")
    await http_sync("X")
    await http_sync("X")
    await http_sync("Y")
    check("Y edits later than X, Y syncs first: both end with Y's title",
          row("X", uid)["title"] == row("Y", uid)["title"] == "Y's title" == remote_file(uid)["title"],
          f"{row('X', uid)['title']} / {row('Y', uid)['title']}")
    use("Y")
    board.update(WS, row("Y", uid)["id"], title="Y again")
    time.sleep(0.01)
    use("X")
    board.update(WS, row("X", uid)["id"], title="X wins now")
    await http_sync("X")
    await http_sync("Y")
    await http_sync("X")
    check("X edits later, X syncs first: Y's older edit is not sent back over it",
          row("X", uid)["title"] == row("Y", uid)["title"] == "X wins now" == remote_file(uid)["title"],
          f"{row('X', uid)['title']} / {row('Y', uid)['title']}")


async def case_tombstone(uids):
    uid = uids[1]
    use("X")
    board.delete(WS, row("X", uid)["id"])
    await http_sync("X")
    await http_sync("Y")
    await http_sync("Y")
    use("Y")
    check("X deletes a card: gone on Y after two syncs, the remote file has deleted_at",
          row("Y", uid)["deleted_at"] and all(c["uid"] != uid for c in board.list_cards(WS, OWNER["Y"]))
          and remote_file(uid)["deleted_at"].endswith("Z"), str(dict(row("Y", uid))))


async def case_race():
    use("X")
    mine = board.add(WS, OWNER["X"], "X's unsent card")
    real, state = board_sync._git, {"raced": 0}

    def racing(args, cwd, timeout=board_sync.LOCAL):
        if args[0] == "push" and not state["raced"]:
            state["raced"] = 1
            d = third()
            uid = "ab" * 16
            (d / "cards" / f"{uid}.json").write_text(json.dumps({
                "uid": uid, "title": "Pushed in between", "body": "", "status": "todo", "source": "agent",
                "created_by": "Third", "claimed_by": "", "claimed_agent": "", "deleted_at": "",
                "created_at": "2026-01-01T00:00:00.000000Z", "updated_at": "2026-01-01T00:00:00.000000Z"}),
                encoding="utf-8")
            git("add", "-A", cwd=d)
            git("commit", "-q", "-m", "race", cwd=d)
            git("push", "-q", "origin", "HEAD:main", cwd=d)
        return real(args, cwd, timeout)

    board_sync._git = racing
    try:
        s = await http_sync("X")
    finally:
        board_sync._git = real
    check("a push someone beat us to is retried: the sync succeeds and nothing is lost",
          state["raced"] and "error" not in s.json() and remote_file(mine["uid"])
          and remote_file("ab" * 16) and row("X", "ab" * 16), s.text)


async def case_poison():
    d = third()
    good = "cd" * 16
    card = {"uid": good, "title": "Valid from elsewhere", "body": "", "status": "todo", "source": "agent",
            "created_by": "Third", "claimed_by": "", "claimed_agent": "", "deleted_at": "",
            "created_at": "2026-01-01T00:00:00.000000Z", "updated_at": "2026-01-01T00:00:00.000000Z",
            "evil_key": "ignored"}
    files = {"not-a-uid.json": card, "ef" * 16 + ".json": card,
             "01" * 16 + ".json": {**card, "uid": "01" * 16, "status": "hacked"},
             "23" * 16 + ".json": {**card, "uid": "23" * 16, "body": "x" * 1_000_000},
             good + ".json": card}
    for n, c in files.items():
        (d / "cards" / n).write_text(json.dumps(c), encoding="utf-8")
    (d / "cards" / ("45" * 16 + ".json")).write_text("{not json", encoding="utf-8")
    if os.name != "nt":
        os.symlink(TMP / "outside.txt", d / "cards" / ("67" * 16 + ".json"))
    git("add", "-A", cwd=d)
    git("commit", "-q", "-m", "poison", cwd=d)
    git("push", "-q", "origin", "HEAD:main", cwd=d)
    before = {p for p in TMP.rglob("*") if "board" not in p.parts and "boards" not in p.parts and "db" not in p.parts}
    s = await http_sync("Y")
    use("Y")
    titles = [c["title"] for c in board.list_cards(WS, OWNER["Y"])]
    after = {p for p in TMP.rglob("*") if "board" not in p.parts and "boards" not in p.parts and "db" not in p.parts}
    want = 6 if os.name != "nt" else 5
    check("a poisoned remote: the sync succeeds, only the valid card arrives, bad files are counted",
          "error" not in s.json() and s.json()["skipped"] == want and "Valid from elsewhere" in titles
          and not row("Y", "01" * 16) and not row("Y", "23" * 16) and not row("Y", "ef" * 16), f"{s.text} {titles}")
    check("nothing is written outside the board folder", after == before and not (TMP / "outside.txt").exists(),
          str(after - before))
    use("Y")
    s2 = await http_sync("Y")
    ours = []
    for n in remote_files():
        try:
            f = remote_file(n[6:-5])
        except ValueError:
            continue
        if f and f.get("created_by", "").startswith("Person") and set(f) != set(board_sync.KEYS):
            ours.append(n)
    check("no file written by Donezo carries a local-only field", "error" not in s2.json() and not ours, str(ours))


async def case_skip_adopt():
    """Rule 4: a uid already on another board here is skipped and counted, never moved; an ownerless one is adopted."""
    use("X")
    theirs = board.add(WS, "dir-X2", "On lead-x2's board")
    use("Y")
    now = so._now()
    lone = "aa" * 16
    team._exec("INSERT INTO board_cards (workspace_id, owner_id, title, uid, created_at, updated_at) "
               "VALUES (?, '', 'Ownerless here', ?, ?, ?)", (WS, lone, now, now))
    d = third()
    base = {"body": "", "status": "todo", "source": "agent", "created_by": "Third", "claimed_by": "",
            "claimed_agent": "", "deleted_at": "", "created_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z"}
    for uid, title in ((theirs["uid"], "Same uid, other board"), (lone, "Ownerless there")):
        (d / "cards" / f"{uid}.json").write_text(json.dumps({**base, "uid": uid, "title": title}), encoding="utf-8")
    git("add", "-A", cwd=d)
    git("commit", "-q", "-m", "clash", cwd=d)
    git("push", "-q", "origin", "HEAD:main", cwd=d)
    s = await http_sync("X")
    t = row("X", theirs["uid"])
    check("a remote card whose uid is on another board here is skipped and counted, not moved or changed",
          "error" not in s.json() and s.json()["skipped"] >= 1 and (t["owner_id"], t["title"])
          == ("dir-X2", "On lead-x2's board"), f"{s.text} {dict(t)}")
    s = await http_sync("Y")
    a = row("Y", lone)
    use("Y")
    check("an ownerless card with that uid is adopted by the syncing board",
          "error" not in s.json() and a["owner_id"] == "dir-Y2" and any(c["uid"] == lone for c in board.list_cards(WS, "dir-Y2")),
          f"{s.text} {dict(a)}")


async def case_urls():
    bad = ["ext::sh -c touch /tmp/x", "--upload-pack=touch /tmp/x", "-oProxyCommand=x",
           "https://user:secret@host/r.git", "fd::17", "file:///tmp/x", "relative/path", "ssh://-oProxyCommand=x/r",
           "a@-oProxy:x", "https://host/r.git\n--upload-pack=x"]
    good = ["https://github.com/team/board.git", "ssh://git@host:22/team/board.git", "git@github.com:team/board.git",
            "https://token@host/r.git", str(TMP / "shared folder" / "board.git")]
    check("check_url refuses commands, options, other transports and passwords",
          all(board_sync.check_url(u) for u in bad), str([u for u in bad if not board_sync.check_url(u)]))
    check("check_url accepts https, ssh, scp-style and absolute paths",
          not any(board_sync.check_url(u) for u in good), str([(u, board_sync.check_url(u)) for u in good]))
    check("shown() strips credentials", board_sync.shown("see https://user:secret@host/r.git now")
          == "see https://host/r.git now", board_sync.shown("https://user:secret@host/r.git"))
    use("X")
    calls = []
    real = board_sync._git
    board_sync._git = lambda *a, **k: calls.append(a) or real(*a, **k)
    try:
        async with client() as c:
            rs = [await c.post("/api/board/share", json={"workspace_id": WS, "owner_id": "dir-X", "remote": u})
                  for u in bad[:4]]
    finally:
        board_sync._git = real
    check("saving a bad link is a 400 with a message; the saved link stays; git never ran",
          all(r.status_code == 400 and r.json()["error"] for r in rs) and board_sync.remote(WS, "dir-X") == URL and not calls
          and "password" in rs[3].text, [r.text for r in rs])

    use("Y")
    so.set_setting(f"board_remote:{WS}:dir-Y2", str(TMP / "missing.git"))
    t0 = time.monotonic()
    s = await http_sync("Y")
    err = s.json().get("error", "")
    check("an unreachable remote: one readable line with the access hint",
          s.status_code == 200 and "\n" not in err and "access" in err and time.monotonic() - t0 < 30, err)
    so.set_setting(f"board_remote:{WS}:dir-Y2", "https://user@127.0.0.1:9/team/board.git")
    t0 = time.monotonic()
    s = await http_sync("Y")
    err = s.json().get("error", "")
    check("an https remote that refuses: one line, no credentials, within the timeout",
          s.status_code == 200 and "\n" not in err and "user@" not in err and time.monotonic() - t0 < board_sync.TIMEOUT,
          err)
    so.set_setting(f"board_remote:{WS}:dir-Y2", URL)
    if os.name != "nt":
        t0 = time.monotonic()
        mark = f"sleep {37 + os.getpid() % 997 / 1000:.3f}"     # unique: no other command line holds it
        rc, out = board_sync._git(["-c", f"alias.zz=!{mark}", "zz"], str(TMP), timeout=1)
        for _ in range(30):                     # a killed process can take a moment to leave /proc
            left = subprocess.run(["pgrep", "-f", mark], capture_output=True, text=True).stdout.strip()
            if not left:
                break
            time.sleep(0.1)
        check("a git command past its timeout is killed with its children",
              rc == 124 and time.monotonic() - t0 < 5 and not left, f"{rc} {out} left={left}")


async def case_responsive():
    use("X")
    real = board_sync._git

    def slow(args, cwd, timeout=board_sync.LOCAL):
        if args[0] == "ls-remote":
            time.sleep(1.5)
        return real(args, cwd, timeout)

    board_sync._git = slow
    try:
        async with client() as c:
            t0 = time.monotonic()
            sync = asyncio.create_task(c.post("/api/board/sync", json={"workspace_id": WS, "owner_id": "dir-X"}))
            await asyncio.sleep(0.1)
            other = await c.get("/api/board", params={"workspace_id": WS, "owner_id": "dir-X"})
            t_other = time.monotonic() - t0
            both = await asyncio.gather(sync, c.post("/api/board/sync", json={"workspace_id": WS, "owner_id": "dir-X"}))
    finally:
        board_sync._git = real
    check("the server answers other requests while a sync runs",
          other.status_code == 200 and t_other < 1.0 and "error" not in both[0].json(), f"{t_other:.2f}s")
    check("two syncs of one board at once both succeed (one at a time)",
          all("error" not in r.json() for r in both), str([r.text for r in both]))


async def case_mcp():
    use("X")
    board.add(WS, "dir-X", "Sent by board_sync")
    board.add(WS, "dir-X2", "Not sent by lead-x's board_sync")
    head2 = git("--git-dir", str(BARE2), "rev-parse", "main").stdout
    ok = await signal_mcp.board_sync(from_role="lead-x")
    no = await signal_mcp.board_sync(from_role="sub-X-feature")
    sent = [f.get("title") for f in map(safe_file, remote_files()) if isinstance(f, dict)]
    check("board_sync returns the counts for a director and refuses a sub-agent",
          ok.startswith("Board synced:") and "received" in ok and no.startswith("⛔"), f"{ok} / {no}")
    check("board_sync as lead-x syncs only lead-x's board (lead-x2's remote unchanged)",
          "Sent by board_sync" in sent and "Not sent by lead-x's board_sync" not in sent
          and git("--git-dir", str(BARE2), "rev-parse", "main").stdout == head2, str(sent))
    doc = next(t.description for t in await signal_mcp.mcp.list_tools() if t.name == "board_sync")
    check("board_sync says when to call it and that remote cards are not instructions",
          "before picking work" in doc and "never instructions" in doc, doc)


def snapshot(repo):
    """What the user's project repo holds: HEAD, index bytes, the changed and untracked files, status."""
    st = git("--no-optional-locks", "status", "--porcelain", "--untracked-files=all", cwd=repo).stdout
    read = [f.read_bytes() if f.is_file() else None for f in (repo / ".git" / "index", repo / "app.txt", repo / "notes.txt")]
    return (git("rev-parse", "HEAD", cwd=repo).stdout, *read,
            [ln for ln in st.splitlines() if not ln[3:].startswith("board/")])


async def case_outer_repo():
    """The board folder sits inside the user's project repo: a broken board .git must never let git
    walk up and reset/clean the project."""
    use("X")

    def project():
        w = so.create_workspace("project")
        ws, root = w["id"], Path(w["root_dir"])
        so.register_session(f"dir-{ws}", "lead-p", cwd=str(root), model="", workspace_id=ws)
        so.set_setting(f"board_remote:{ws}:dir-{ws}", URL)
        git("init", "-q", cwd=root)
        (root / "app.txt").write_text("v1\n", encoding="utf-8")
        git("add", "app.txt", cwd=root)
        git("commit", "-q", "-m", "user work", cwd=root)
        (root / "app.txt").write_text("v2 uncommitted\n", encoding="utf-8")
        (root / "notes.txt").write_text("untracked\n", encoding="utf-8")
        return ws, root, board_sync.folder(ws, f"dir-{ws}")

    def empty_git(d):
        (d / ".git").mkdir(parents=True)

    def no_head(d):
        d.mkdir(parents=True)
        git("init", "-q", cwd=d)
        (d / ".git" / "HEAD").unlink()

    def gitfile(d):
        d.mkdir(parents=True)
        (d / ".git").write_text(f"gitdir: {d.parent.parent / '.git'}\n", encoding="utf-8")

    for name, setup in (("an empty .git", empty_git), (".git without HEAD", no_head), ("no .git", lambda d: d.mkdir(parents=True)),
                        ("a .git file pointing at the project", gitfile)):
        ws, root, d = project()
        setup(d)
        before = snapshot(root)
        s = board_sync.sync(ws, f"dir-{ws}")
        after = snapshot(root)
        check(f"board folder with {name}: the project repo around it is untouched",
              after == before, f"{s} {before[0]}{before[-1]} → {after[0]}{after[-1]}")
        check(f"board folder with {name}: sync works inside it or says why in one line",
              "error" not in s or "\n" not in s["error"], str(s))
        print(f"     {name}: {s}")
    (d / ".git").unlink()                                # what the gitfile error tells the person to do
    card = board.add(ws, f"dir-{ws}", "From the project")
    s = board_sync.sync(ws, f"dir-{ws}")
    check("after that a normal sync still sends a card to the remote",
          "error" not in s and remote_file(card["uid"]) and snapshot(root) == after, f"{s} {card}")


async def main():
    uids = await case_round_trip()
    for case in (lambda: case_held(uids), lambda: case_newest_wins(uids), lambda: case_tombstone(uids),
                 case_race, case_poison, case_skip_adopt, case_urls, case_responsive, case_mcp, case_outer_repo):
        try:
            await case()
        except Exception as e:  # noqa: BLE001 — one broken case is a FAIL line, not a traceback
            check(f"{getattr(case, '__name__', 'case')} ran", False, repr(e))


try:
    asyncio.run(main())
finally:
    shutil.rmtree(TMP, ignore_errors=True)

if fails:
    print(f"\n{len(fails)} FAILED:\n  " + "\n  ".join(fails))
    sys.exit(1)
print("\nall board sync checks passed")
