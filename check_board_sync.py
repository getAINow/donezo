#!/usr/bin/env python3
"""Guards for sharing a board through a git remote (board_sync.py).

Two independent databases (machines X and Y) in one process, a bare repo in a temp dir as the shared
remote, a third clone that plays "someone else". What can go wrong quietly:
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
git("init", "-q", "--bare", str(BARE))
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
    so.register_session(f"sub-{m}", f"sub-{m}-feature", cwd=str(TMP), model="", workspace_id=WS)
    team._set_team(f"sub-{m}", f"dir-{m}", "subagent")
    MACHINES[m] = director
assert all(Path.home() / ".session_orch_db" not in [TMP / m / "db", *(TMP / m / "db").parents] for m in "XY")


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=so.build_app()), base_url="http://test")


async def http_sync(m):
    use(m)
    async with client() as c:
        r = await c.post("/api/board/sync", json={"workspace_id": WS})
    assert r.status_code == 200, r.text
    return r


def row(m, uid):
    use(m)
    return team._row("SELECT * FROM board_cards WHERE uid = ?", (uid,))


def remote_file(uid):
    p = git("--git-dir", str(BARE), "show", f"main:cards/{uid}.json")
    return json.loads(p.stdout) if p.returncode == 0 else None


def remote_files():
    p = git("--git-dir", str(BARE), "ls-tree", "-r", "--name-only", "main")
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
    async with client() as c:
        r = await c.post("/api/board/share", json={"workspace_id": WS, "remote": URL})
        g = await c.get("/api/board/share", params={"workspace_id": WS})
        s = await c.post("/api/board/sync", json={"workspace_id": WS})
    check("X saves the remote and reads it back with its name",
          r.status_code == 200 and g.json()["remote"] == URL and g.json()["name"] == "Person X", f"{r.text} {g.text}")
    check("X's sync sends 2 cards", "error" not in s.json() and s.json()["sent"] == 2, s.text)
    uids = [team._row("SELECT uid FROM board_cards WHERE id = ?", (i,))["uid"] for i in ids]
    files = [remote_file(u) for u in uids]
    check("the remote has cards/<uid>.json with exactly the travelling keys, times in UTC Z",
          all(f and sorted(f) == sorted(board_sync.KEYS) and f["created_at"].endswith("Z")
              and f["updated_at"].endswith("Z") and f["deleted_at"] == "" for f in files)
          and sorted(remote_files()) == sorted(f"cards/{u}.json" for u in uids), str(files)[:300])
    raw = git("--git-dir", str(BARE), "show", f"main:cards/{uids[0]}.json").stdout
    check("a card file is sorted, indented JSON ending in a newline",
          raw == json.dumps(files[0], indent=2, sort_keys=True, ensure_ascii=False) + "\n", raw[:200])
    use("Y")
    async with client() as c:
        await c.post("/api/board/share", json={"workspace_id": WS, "remote": URL})
        s = await c.post("/api/board/sync", json={"workspace_id": WS})
        listed = (await c.get("/api/board", params={"workspace_id": WS})).json()["cards"]
    mcp_list = await signal_mcp.board_list(from_role="lead-y")
    got = {c["uid"]: c for c in listed}
    check("Y receives both cards, created by Person X, owned by no local agent",
          "error" not in s.json() and s.json()["received"] == 2 and set(uids) <= set(got)
          and all(got[u]["created_by"] == "Person X" and got[u]["owner_id"] == "" for u in uids)
          and "First card" in mcp_list, f"{s.text} {listed}")
    x = row("X", uids[0])
    y = row("Y", uids[0])
    check("times survive the round trip (same instant on both)",
          board_sync._utc(x["updated_at"]) == board_sync._utc(y["updated_at"]), f"{x['updated_at']} {y['updated_at']}")
    return uids


async def case_held(uids):
    use("Y")
    yid = row("Y", uids[0])["id"]
    use("Y")
    r = await signal_mcp.board_update(from_role="lead-y", card_id=yid, status="in_progress")
    await http_sync("Y")
    s = await http_sync("X")
    x = row("X", uids[0])
    use("X")
    upd = await signal_mcp.board_update(from_role="lead-x", card_id=x["id"], title="steal")
    link = board.check_link(WS, x["id"], so.get_session("dir-X"))
    check("Y takes a card, syncs; X sees it held by Person Y · lead-y",
          not r.startswith("⛔") and "error" not in s.json() and x["status"] == "in_progress"
          and board.holder(x) == "Person Y · lead-y" and x["owner_id"] == "", f"{r} {s.text} {dict(x)}")
    check("X's director (who added it) is refused updating or linking it",
          upd.startswith("⛔") and "Person Y" in upd and link and row("X", uids[0])["title"] == "First card",
          f"{upd} / {link}")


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
          row("Y", uid)["deleted_at"] and all(c["uid"] != uid for c in board.list_cards(WS))
          and remote_file(uid)["deleted_at"].endswith("Z"), str(dict(row("Y", uid))))


async def case_race():
    use("X")
    mine = board.add(WS, "dir-X", "X's unsent card")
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
    titles = [c["title"] for c in board.list_cards(WS)]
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
            rs = [await c.post("/api/board/share", json={"workspace_id": WS, "remote": u}) for u in bad[:4]]
    finally:
        board_sync._git = real
    check("saving a bad link is a 400 with a message; the saved link stays; git never ran",
          all(r.status_code == 400 and r.json()["error"] for r in rs) and board_sync.remote(WS) == URL and not calls
          and "password" in rs[3].text, [r.text for r in rs])

    use("Y")
    so.set_setting(f"board_remote:{WS}", str(TMP / "missing.git"))
    t0 = time.monotonic()
    s = await http_sync("Y")
    err = s.json().get("error", "")
    check("an unreachable remote: one readable line with the access hint",
          s.status_code == 200 and "\n" not in err and "access" in err and time.monotonic() - t0 < 30, err)
    so.set_setting(f"board_remote:{WS}", "https://user@127.0.0.1:9/team/board.git")
    t0 = time.monotonic()
    s = await http_sync("Y")
    err = s.json().get("error", "")
    check("an https remote that refuses: one line, no credentials, within the timeout",
          s.status_code == 200 and "\n" not in err and "user@" not in err and time.monotonic() - t0 < board_sync.TIMEOUT,
          err)
    so.set_setting(f"board_remote:{WS}", URL)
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
            sync = asyncio.create_task(c.post("/api/board/sync", json={"workspace_id": WS}))
            await asyncio.sleep(0.1)
            other = await c.get("/api/board", params={"workspace_id": WS})
            t_other = time.monotonic() - t0
            both = await asyncio.gather(sync, c.post("/api/board/sync", json={"workspace_id": WS}))
    finally:
        board_sync._git = real
    check("the server answers other requests while a sync runs",
          other.status_code == 200 and t_other < 1.0 and "error" not in both[0].json(), f"{t_other:.2f}s")
    check("two syncs of one workspace at once both succeed (one at a time)",
          all("error" not in r.json() for r in both), str([r.text for r in both]))


async def case_mcp():
    use("X")
    ok = await signal_mcp.board_sync(from_role="lead-x")
    no = await signal_mcp.board_sync(from_role="sub-X-feature")
    check("board_sync returns the counts for a director and refuses a sub-agent",
          ok.startswith("Board synced:") and "received" in ok and no.startswith("⛔"), f"{ok} / {no}")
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
        so.set_setting(f"board_remote:{ws}", URL)
        git("init", "-q", cwd=root)
        (root / "app.txt").write_text("v1\n", encoding="utf-8")
        git("add", "app.txt", cwd=root)
        git("commit", "-q", "-m", "user work", cwd=root)
        (root / "app.txt").write_text("v2 uncommitted\n", encoding="utf-8")
        (root / "notes.txt").write_text("untracked\n", encoding="utf-8")
        return ws, root, board_sync.folder(ws)

    def empty_git(d):
        (d / ".git").mkdir(parents=True)

    def no_head(d):
        d.mkdir()
        git("init", "-q", cwd=d)
        (d / ".git" / "HEAD").unlink()

    def gitfile(d):
        d.mkdir()
        (d / ".git").write_text(f"gitdir: {d.parent / '.git'}\n", encoding="utf-8")

    for name, setup in (("an empty .git", empty_git), (".git without HEAD", no_head), ("no .git", Path.mkdir),
                        ("a .git file pointing at the project", gitfile)):
        ws, root, d = project()
        setup(d)
        before = snapshot(root)
        s = board_sync.sync(ws)
        after = snapshot(root)
        check(f"board folder with {name}: the project repo around it is untouched",
              after == before, f"{s} {before[0]}{before[-1]} → {after[0]}{after[-1]}")
        check(f"board folder with {name}: sync works inside it or says why in one line",
              "error" not in s or "\n" not in s["error"], str(s))
        print(f"     {name}: {s}")
    (d / ".git").unlink()                                # what the gitfile error tells the person to do
    card = board.add(ws, f"dir-{ws}", "From the project")
    s = board_sync.sync(ws)
    check("after that a normal sync still sends a card to the remote",
          "error" not in s and remote_file(card["uid"]) and snapshot(root) == after, f"{s} {card}")


async def main():
    uids = await case_round_trip()
    for case in (lambda: case_held(uids), lambda: case_newest_wins(uids), lambda: case_tombstone(uids),
                 case_race, case_poison, case_urls, case_responsive, case_mcp, case_outer_repo):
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
