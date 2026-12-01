"""Share one director's board with other people through a git remote (GitHub, GitLab, a shared folder).

Everything is per board, keyed by workspace + director (owner_id): the link, the last result, the folder and
the lock. Only that director's cards are sent; the remote's cards land on that director's board. A card
whose uid is already on another board or workspace here is skipped, never moved; one with no board yet
(owner_id '') is adopted.

The board folder is a small git repo with one file per card (cards/<uid>.json). sync() puts the folder
at the remote's state, imports the cards newer than ours, writes ours that are newer than their file,
commits and pushes. Per card the newest edit wins; no git merge or rebase ever runs, so nobody resolves
a conflict by hand. A push someone beat us to starts over (3 attempts in all).

Files from the remote are other people's data: validated, never trusted as paths or instructions.
Donezo stores no token or password: git on this computer must already have access to the remote.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

import board
import team

KEYS = ("uid", "title", "body", "status", "source", "created_by", "claimed_by", "claimed_agent",
        "created_at", "updated_at", "deleted_at")
TIMES = ("created_at", "updated_at", "deleted_at")
BODY_MAX = 100_000
FILE_MAX = 4 * BODY_MAX          # a body of BODY_MAX characters, JSON-escaped, fits
NAME = re.compile(r"[0-9a-f]{32}\.json")
ZFMT = "%Y-%m-%dT%H:%M:%S.%fZ"
TIMEOUT = 60                     # per network git command
LOCAL = 30                       # per local git command
TRIES = 3
_HOST = r"[A-Za-z0-9][\w.-]*"
_SCP = re.compile(r"[\w.+-]+@" + _HOST + r":.+")
_NETLOC = re.compile(r"(?:([^/@]*)@)?(" + _HOST + r"|\[[0-9A-Fa-f:.]+\])(?::\d+)?")
LOCATE = ("GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR",
          "GIT_NAMESPACE")              # inherited, these would point git at another repo's data
ACCESS = "git on this computer must already have access to this remote"


def check_url(url):
    """'' if this link may be given to git, else why not. Empty = not shared."""
    if not url:
        return ""
    bad = ("Use an https://… or ssh://… link, user@host:path, or a full folder path.")
    if url[0] == "-" or "::" in url or any(ord(ch) < 32 for ch in url):
        return bad
    if url.lower().startswith(("https://", "ssh://")):
        m = _NETLOC.fullmatch(url.split("://", 1)[1].split("/", 1)[0])
        if not m:
            return bad
        if m.group(1) and ":" in m.group(1):
            return f"The link holds a password. Donezo stores none: remove it ({ACCESS})."
        return ""
    return "" if _SCP.fullmatch(url) or os.path.isabs(url) else bad


def shown(text):
    """Text with the credentials of any link in it removed: safe to show and log."""
    return re.sub(r"(\w+://)[^/\s@]*@", r"\1", text)


def _director(ws, owner):
    """'' if owner is a director (not a team session) in workspace ws, else why not."""
    so = team._so()
    s = so.get_session(owner) if owner else None
    if not s or (s.get("workspace_id") or so.DEFAULT_WORKSPACE) != ws or team.is_team_session(s):
        return "no such director in this workspace"
    return ""


def remote(ws, owner):
    return team._so().get_setting(f"board_remote:{ws}:{owner}").strip()


def settings(ws, owner):
    if err := _director(ws, owner):
        return {"error": err}
    last = team._so().get_setting(f"board_sync_last:{ws}:{owner}")
    return {"remote": shown(remote(ws, owner)), "name": board.person(), "folder": str(folder(ws, owner)),
            "last": json.loads(last) if last else None}


def save(ws, owner, url=None, name=None):
    """Save the board's remote link and/or the person's name (global setting board_user)."""
    so = team._so()
    if err := _director(ws, owner):
        return {"error": err}
    if url is not None:
        url = str(url).strip()
        if err := check_url(url):
            return {"error": err}
        if url and url != remote(ws, owner) and team._row(
                "SELECT 1 FROM settings WHERE key LIKE 'board_remote:%:%' AND key != ? AND TRIM(value) = ?",
                (f"board_remote:{ws}:{owner}", url)):
            # Two boards on one remote would each send theirs and skip the other's: neither is complete.
            return {"error": "This remote is already linked to another board on this computer. "
                             "Use one remote per board."}
        if url != remote(ws, owner):
            so.set_setting(f"board_remote:{ws}:{owner}", url)
            so.set_setting(f"board_sync_last:{ws}:{owner}", "")
    if name is not None:
        so.set_setting("board_user", " ".join(str(name).split())[:200])
        board._PERSON.clear()
    return settings(ws, owner)


def folder(ws, owner):
    """<workspace root>/board/<director>; a workspace with no usable root (the default one) keeps it with the
    database. The director's session id names the folder only if it is a plain name."""
    so = team._so()
    root = (so.get_workspace(ws) or {}).get("root_dir") or ""
    base = Path(root) / "board" if root and Path(root).is_dir() else Path(so.DB_DIR) / "boards" / ws
    plain = re.fullmatch(r"[A-Za-z0-9_-]{1,64}", owner or "")
    return base / (owner if plain else "_" + hashlib.sha256(owner.encode()).hexdigest()[:32])


def _kill(p):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, timeout=10)
        else:
            os.killpg(p.pid, 9)
    except (OSError, subprocess.SubprocessError):
        p.kill()


def _git(args, cwd, timeout=LOCAL):
    """(returncode, output). Never prompts, never hangs: the whole process tree dies at the timeout.
    Bound to cwd/.git: a broken one fails instead of git walking up into the project around it."""
    env = {**{k: v for k, v in os.environ.items() if k not in LOCATE}, "GIT_TERMINAL_PROMPT": "0",
           "GIT_DIR": str(Path(cwd) / ".git"), "GIT_WORK_TREE": str(cwd), "GCM_INTERACTIVE": "never",
           "GIT_ALLOW_PROTOCOL": "https:ssh:file",
           "GIT_SSH_COMMAND": os.environ.get("GIT_SSH_COMMAND", "ssh") + " -o BatchMode=yes -o ConnectTimeout=20"}
    cmd = ["git", "-c", f"user.name={board.person() or 'Donezo'}", "-c", "user.email=board@donezo.invalid",
           "-c", "core.symlinks=false", "-c", "commit.gpgsign=false", *args]
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    try:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **group)
    except OSError as e:
        return 127, str(e)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(p)
        p.communicate()
        return 124, f"git gave no answer within {timeout} seconds"
    return p.returncode, out if p.returncode == 0 else (err or out)


def _say(out, net=True):
    """git's own message, one short line, without credentials."""
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    line = next((ln for ln in lines if ln.startswith(("fatal:", "error:", "ERROR:"))), lines[0] if lines else "")
    line = shown(line.removeprefix("fatal: ").removeprefix("error: "))[:200] or "git failed"
    return f"{line} ({ACCESS})" if net else line


def _utc(local):
    """Database time (local, naive) → aware UTC; unreadable = oldest."""
    try:
        return datetime.fromisoformat(local).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)


def _z(local):
    return _utc(local).strftime(ZFMT) if local else ""


def _zutc(z):
    return datetime.strptime(z, ZFMT).replace(tzinfo=timezone.utc)


def _local(z):
    return _zutc(z).astimezone().replace(tzinfo=None).isoformat(timespec="microseconds") if z else ""


def read_card(f):
    """The card in a file from the remote, or None if it is not one we accept."""
    try:
        if not NAME.fullmatch(f.name) or not f.is_file() or f.is_symlink() or f.stat().st_size > FILE_MAX:
            return None
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("uid") != f.name[:-5]:
        return None
    card = {k: data.get(k, "") for k in KEYS}
    if not all(isinstance(v, str) for v in card.values()):
        return None
    card["title"] = card["title"].strip()
    if (not card["title"] or len(card["title"]) > 200 or len(card["body"]) > BODY_MAX
            or card["status"] not in board.STATUSES
            or any(len(card[k]) > 200 for k in ("source", "created_by", "claimed_by", "claimed_agent"))):
        return None
    try:
        for k in TIMES:
            if card[k] or k != "deleted_at":
                _zutc(card[k])
    except ValueError:
        return None
    return card


def _import(ws, owner, cards):
    """(cards received, files skipped)."""
    got = skipped = 0
    for f in sorted(cards.iterdir()) if cards.is_dir() else ():
        card = read_card(f)
        if card is None:
            skipped += 1
            continue
        local = team._row("SELECT * FROM board_cards WHERE uid = ?", (card["uid"],))
        if local and (local["workspace_id"], local["owner_id"]) != (ws, owner):
            if (local["workspace_id"], local["owner_id"]) != (ws, ""):     # on another board here: never moved
                skipped += 1
                continue
            team._exec("UPDATE board_cards SET owner_id = ? WHERE id = ?", (owner, local["id"]))   # adopted
            got += not local["deleted_at"]
        fields = {k: _local(card[k]) if k in TIMES else card[k] for k in KEYS if k != "uid"}
        if not local:
            team._exec(f"INSERT INTO board_cards (workspace_id, owner_id, uid, {', '.join(fields)}) "
                       f"VALUES (?, ?, ?, {', '.join('?' * len(fields))})", (ws, owner, card["uid"], *fields.values()))
            got += not card["deleted_at"]
        elif _utc(local["updated_at"]) < _zutc(card["updated_at"]):
            team._exec(f"UPDATE board_cards SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                       (*fields.values(), local["id"]))
            got += local["owner_id"] == owner
    return got, skipped


def _export(ws, owner, cards):
    """Write every card of this board (tombstones too) newer than its file (or with no valid file)."""
    if cards.exists() and not cards.is_dir():
        cards.unlink()
    cards.mkdir(exist_ok=True)
    n = 0
    for c in team._rows("SELECT * FROM board_cards WHERE workspace_id = ? AND owner_id = ?", (ws, owner)):
        f = cards / f"{c['uid']}.json"
        if not NAME.fullmatch(f.name):
            continue
        old = read_card(f) if f.exists() else None
        if old and _utc(c["updated_at"]) <= _zutc(old["updated_at"]):
            continue
        if f.is_dir():
            shutil.rmtree(f)
        data = {k: _z(c[k]) if k in TIMES else c[k] for k in KEYS}
        data["body"] = data["body"][:BODY_MAX]
        f.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                     encoding="utf-8", newline="\n")
        n += 1
    return n


def _attempt(ws, owner, d, url):
    """One fetch → import → export → push. (result, pushed); pushed False = someone pushed first."""
    rc, out = _git(["ls-remote", "--symref", "--", url], d, TIMEOUT)
    if rc:
        return {"error": _say(out)}, True
    branch, heads = "main", set()
    for line in out.splitlines():
        if line.startswith("ref: ") and line.endswith("\tHEAD"):
            branch = line[5:].split("\t")[0].removeprefix("refs/heads/")
        elif "\t" in line:
            heads.add(line.split("\t")[1])
    if f"refs/heads/{branch}" in heads:
        rc, out = _git(["fetch", "-q", "--no-tags", "--", url, f"refs/heads/{branch}"], d, TIMEOUT)
        if rc:
            return {"error": _say(out)}, True
        steps = [["reset", "-q", "--hard", "FETCH_HEAD"]]
    else:                                                 # empty remote: start from nothing
        _git(["update-ref", "-d", "HEAD"], d)
        steps = [["read-tree", "--empty"]]
    for step in [*steps, ["clean", "-q", "-fdx"]]:        # clean: files a failed attempt left behind
        rc, out = _git(step, d)
        if rc:
            return {"error": _say(out, net=False)}, True
    cards = d / "cards"
    received, skipped = _import(ws, owner, cards)
    res = {"received": received, "sent": 0, "skipped": skipped}
    if not _export(ws, owner, cards):
        return res, True
    rc, out = _git(["add", "-A", "--", "cards"], d)
    if rc == 0:
        rc, out = _git(["diff", "--cached", "--name-only"], d)
    if rc == 0 and not (files := len(out.split())):
        return res, True
    if rc == 0:
        rc, out = _git(["commit", "-q", "--no-verify", "-m", f"Board: {files} card(s)"], d)
    if rc:
        return {"error": _say(out, net=False)}, True
    rc, out = _git(["push", "-q", "--no-verify", "--", url, f"HEAD:refs/heads/{branch}"], d, TIMEOUT)
    if rc:
        return {**res, "error": _say(out)}, False
    return {**res, "sent": files}, True


_LOCKS = {}
_GUARD = threading.Lock()


def sync(ws, owner):
    """Fetch, import, export, push one director's board. {received, sent, skipped} or {error}. One at a
    time per board. Blocking: call it off the event loop (run)."""
    so = team._so()
    if not re.fullmatch(r"[\w-]+", ws or "") or not so.get_workspace(ws):
        return {"error": "no such workspace"}
    if err := _director(ws, owner):
        return {"error": err}
    url = remote(ws, owner)
    if not url:
        return {"error": "Save a git remote link first."}
    if err := check_url(url):
        return {"error": err}
    if not shutil.which("git"):
        return {"error": "git is not installed on this computer."}
    with _GUARD:
        lock = _LOCKS.setdefault((ws, owner), threading.Lock())
    with lock:
        res = _sync(ws, owner, url)
    so.set_setting(f"board_sync_last:{ws}:{owner}", json.dumps({**res, "at": so._now()}))
    return res


def _sync(ws, owner, url):
    d = folder(ws, owner)
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {"error": f"cannot make the board folder: {e}"}
    # A .git file or link would send git (even bound) into another repo: the project around it.
    g = d / ".git"
    if g.is_symlink() or (g.exists() and not g.is_dir()):
        return {"error": f"{g} is not a folder: delete it and sync again"}
    rc, out = _git(["init", "-q"], d)                    # creates .git, or repairs one git cannot use
    if rc:
        return {"error": _say(out, net=False)}
    received = 0
    for _ in range(TRIES):
        res, pushed = _attempt(ws, owner, d, url)
        received += res.get("received", 0)
        if pushed:
            break
    return {**res, "received": received}


async def run(ws, owner):
    """sync() off the event loop, then open dashboards reload the board."""
    import asyncio                                   # noqa: PLC0415
    res = await asyncio.to_thread(sync, ws, owner)
    team._so().publish({"type": "board", "workspace_id": ws, "owner_id": owner})
    return res
