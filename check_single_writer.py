#!/usr/bin/env python3
"""One writer per agent transcript: an open terminal OR a background run, never both.

A real server, a FAKE claude in a REAL PTY. The fake behaves like Claude Code where it matters:
it reads raw keys, understands bracketed paste, runs the hook commands from the --settings file
Donezo wrote (through the real shell, against the real server), and in `-p` mode prints
stream-json. Every writer it becomes logs start/end with timestamps to one shared file, which
is what the cases below judge. team.after_run is wrapped by the launcher to log what it gets.

    python check_single_writer.py                 # this branch's server
    SW_CODE=/tmp/master python check_single_writer.py   # someone else's (e.g. master's) server
    SW_KEEP=1 python check_single_writer.py             # keep the temp dir (server.log, writers.jsonl)

Throwaway HOME, DB, Claude config and a free port; never 8992, never a real claude.
"""
import asyncio
import contextlib
import json
import os
import shutil
import socket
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

HERE = Path(__file__).resolve().parent
CODE = Path(os.environ.get("SW_CODE") or HERE).resolve()
NT = os.name == "nt"
TMP = Path(tempfile.mkdtemp(prefix="check_single_writer_"))
with socket.socket() as _sock:
    _sock.bind(("127.0.0.1", 0))
    PORT = _sock.getsockname()[1]
assert PORT != 8992
LOG = TMP / "writers.jsonl"
FAKE = TMP / "fake_claude.py"
for d in ("tmux", "claude-config", "work"):
    (TMP / d).mkdir()
BIN = TMP / ("fake_claude.cmd" if NT else "fake_claude")
AGY = TMP / ("fake_agy.cmd" if NT else "fake_agy")      # same script; its own path so it is not CLAUDE_BIN
ENV = {"HOME": str(TMP), "USERPROFILE": str(TMP), "ORCH_PORT": str(PORT), "ORCH_HOST": "127.0.0.1",
       "ORCH_DB": "check_single_writer", "ORCH_DRY_RUN": "0", "ORCH_POLL_INTERVAL": "1", "ORCH_MAX_CONCURRENT": "3",
       "ORCH_TYPING_QUIET": "1.5", "ORCH_LONE_DIGIT_QUIET": "4",
       "ORCH_WORKSPACES_ROOT": str(TMP / "ws"),
       "TMUX_TMPDIR": str(TMP / "tmux"), "CLAUDE_CONFIG_DIR": str(TMP / "claude-config"),
       "CLAUDE_BIN": str(BIN), "ORCH_AGY_BIN": str(AGY), "ORCH_AGY_HOME": str(TMP / "agy"),
       "FAKE_LOG": str(LOG)}
os.environ.update(ENV)
sys.path.insert(0, str(CODE))

import httpx                          # noqa: E402
import session_orchestrator as so     # noqa: E402

assert so.DB_DIR.is_relative_to(TMP), so.DB_DIR    # never the real ~/.session_orch_db
so._ensure_db()

FAKE.write_text(r'''import codecs, json, os, re, select, signal, subprocess, sys, time
LOG = os.environ["FAKE_LOG"]
args = sys.argv[1:]
sid = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("--resume", "--session-id", "--conversation")), "")


def log(**kw):
    kw.update(t=time.time(), pid=os.getpid(), session=sid)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(kw) + "\n")


def secs(text):
    m = re.search(r"work=([0-9.]+)", text)
    return float(m.group(1)) if m else 0.3


def work(text):
    """hold=<name>: a run that lasts until the check creates that file."""
    m = re.search(r"hold=([\w-]+)", text)
    end = time.time() + 180
    while m and time.time() < end and not os.path.exists(os.path.join(os.path.dirname(LOG), m.group(1))):
        time.sleep(0.05)
    time.sleep(secs(text))


if "-p" in args:                                   # background run, stream-json like claude -p
    prompt = sys.stdin.read()
    log(who="run", ev="start", prompt=prompt)
    work(prompt)
    log(who="run", ev="end")
    for ev in ({"type": "system", "subtype": "init", "model": "fake", "tools": [], "session_id": sid},
               {"type": "assistant", "message": {"content": [{"type": "text", "text": "bg reply"}]}},
               {"type": "result", "subtype": "success", "is_error": False, "result": "bg reply",
                "num_turns": 1, "session_id": sid, "usage": {"output_tokens": 1}}):
        print(json.dumps(ev), flush=True)
    sys.exit(0)

if any(a.startswith("--prompt=") for a in args):   # background run of agy (stream of NDJSON events)
    prompt = next(a for a in args if a.startswith("--prompt="))[9:]
    log(who="run", ev="start", prompt=prompt)
    work(prompt)
    log(who="run", ev="end")
    print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "agy reply"}}), flush=True)
    sys.exit(0)

import tty
hooks = {}
if "--settings" in args:
    hooks = json.load(open(args[args.index("--settings") + 1], encoding="utf-8")).get("hooks", {})
if sid.startswith("sw-old"):                       # a terminal started before hooks named their PTY
    hooks = json.loads(re.sub(r"/api/turn/\w+", "/api/turn", json.dumps(hooks)))
hsid = sid                                         # the session id the hooks carry


def hook(ev, **kw):
    """Exactly what Claude Code does: each command through the shell, the event JSON on stdin."""
    for group in hooks.get(ev, []):
        m = group.get("matcher")
        if m and m != "*" and not re.fullmatch(m, kw.get("tool_name", "")):
            continue
        for h in group.get("hooks", []):
            subprocess.run(h["command"], shell=True, capture_output=True, timeout=10,
                           input=json.dumps({"session_id": hsid, "hook_event_name": ev, **kw}).encode())


def bye(*_):
    log(who="term", ev="exit")
    os._exit(0)


signal.signal(signal.SIGTERM, bye)
signal.signal(signal.SIGHUP, bye)
tty.setraw(0)
log(who="term", ev="open", size=list(os.get_terminal_size(0)))
hook("SessionStart", source="resume")
log(who="term", ev="ready")
dec = codecs.getincrementaldecoder("utf-8")()
raw = ""


def more(timeout=None):
    global raw
    if timeout is not None and not select.select([0], [], [], timeout)[0]:
        return False
    data = os.read(0, 65536)
    if not data:
        bye()
    raw += dec.decode(data)
    return True


def dialog(kind):
    """A dialog during the turn takes the keys, not the input box: a permission prompt closes on
    a digit or Enter, AskUserQuestion on Enter; both on a bare Esc. Returns the closing key."""
    global raw
    while True:
        while not raw:
            more()
        if raw[0] == "\x1b":
            if len(raw) < 3 and more(0.05):
                continue
            m = re.match(r"\x1b(\[[0-?]*[ -/]*[@-~]|O.)", raw)
            if m:
                raw = raw[m.end():]
                continue
            raw = raw[1:]
            return "esc"
        ch, raw = raw[0], raw[1:]
        if ch == "\r" or (kind == "perm" and ch in "0123456789"):
            return ch


def submit(text):
    global hsid
    m = re.search(r"say=([\w-]+)", text)           # output the windows showing this terminal must get
    if m:
        os.write(1, m.group(1).encode() + b"\r\n")
    if "query" in text:                            # a TUI asking the terminal for the cursor position
        os.write(1, b"\x1b[6n")
    if text == "/clear":                           # no UserPromptSubmit / Stop either
        log(who="term", ev="cleared")
        return
    if text.startswith("/compact"):                # a slash command: no UserPromptSubmit / Stop
        log(who="term", ev="start", prompt=text)
        hook("PreCompact", trigger="manual")
        time.sleep(0.3)
        log(who="term", ev="end")
        hook("SessionStart", source="compact")
        return
    log(who="term", ev="start", prompt=text)
    hook("UserPromptSubmit", prompt=text)
    m = re.search(r"newid=([\w-]+)", text)
    if m:                                          # agent view / a fork moved the chat to a new session id
        hsid = m.group(1)
    m = re.search(r"dialog=(\w+)", text)
    if m:                                          # a tool needing the user: AskUserQuestion or a permission prompt
        tool = "AskUserQuestion" if m.group(1) == "ask" else "Bash"
        hook("PreToolUse", tool_name=tool, tool_input={})
        if tool == "Bash":
            hook("PermissionRequest", tool_name=tool, tool_input={})
        log(who="term", ev="dialog", kind=m.group(1))
        key = dialog(m.group(1))
        if key != "esc":                           # Esc rejects the tool: no PostToolUse
            hook("PostToolUse", tool_name=tool, tool_input={}, tool_response={})
        log(who="term", ev="answered", key=key)
    time.sleep(secs(text))
    log(who="term", ev="end")
    hook("Stop", last_assistant_message="reply to: " + text[-30:])


buf, paste, recording = "", False, False
while True:
    more()
    while raw:
        if raw.startswith("\x1b[200~"):
            paste, raw = True, raw[6:]
            log(who="term", ev="paste_start", draft=buf)
        elif raw.startswith("\x1b[201~"):
            paste, raw = False, raw[6:]
        elif not paste and raw.startswith("\x1bk"):    # voice key: the CLI eats it; the 2nd one auto-submits
            raw, recording = raw[2:], not recording
            if not recording:
                submit("spoken words")
        elif re.match(r"\x1b\[[0-9;]*R", raw):        # a terminal's answer to that query
            raw = raw[raw.index("R") + 1:]
            log(who="term", ev="cpr")
        elif raw[0] == "\x1b" and len(raw) < 6:
            break                                  # an escape split across reads
        else:
            ch, raw = raw[0], raw[1:]
            if paste:
                buf += "\n" if ch == "\r" else ch
            elif ch == "\r":
                if buf:
                    submit(buf)
                buf = ""
            elif ch == "\x7f":
                buf = buf[:-1]
            elif ch == "\x15":
                buf = ""
            elif ch == " " and buf == " ":          # Space tapped twice: the same, on the voice key
                buf = ""
                submit("spoken words")
            elif ch >= " ":
                buf += ch
''', encoding="utf-8")
for b in (BIN, AGY):
    if NT:
        b.write_text(f'@"{sys.executable}" "{FAKE}" %*\r\n', encoding="utf-8")
    else:
        b.write_text(f"#!{sys.executable}\n" + FAKE.read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(b, 0o755)

# The launcher wraps team.after_run so the check sees what the team flow is handed.
LAUNCH = TMP / "launch.py"
LAUNCH.write_text(f'''import json, os, sys, time
sys.path.insert(0, {str(CODE)!r})
import session_orchestrator as so, team
_orig = team.after_run
async def _rec(sig, r):
    with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps({{"who": "after_run", "t": time.time(), "signal": sig["id"],
                            "session": sig["to_session"], "status": r.get("status"),
                            "result": r.get("result")}}) + "\\n")
    await _orig(sig, r)
team.after_run = _rec
sys.argv = ["session_orchestrator", "serve"]
so.main()
''', encoding="utf-8")

WS = so.DEFAULT_WORKSPACE
CARDS = ["sw-one", "sw-two", "sw-three", "sw-five", "sw-six", "sw-seven", "sw-agy", "sw-perm", "sw-ask",
         "sw-esc", "sw-ahead", "sw-after-ask", "sw-after-perm",
         "sw-voice-space", "sw-voice-meta", "sw-typeahead",
         "sw-queued", "sw-fork", "sw-fork-x", "sw-fork-y", "sw-old", "sw-closed", "sw-closed-twice",
         "sw-closed-done", "sw-hold-1", "sw-hold-2", "sw-hold-3", "sw-slot-term", "sw-slot-none", "sw-slot-late",
         "sw-slot-agy", "sw-slot-cap",
         "sw-digit", "sw-digit-ab", "sw-digit-y", "sw-digit-more", "sw-share", "sw-share-agy"]
CAP_WS = so.create_workspace("capped", max_runs_per_day=1)["id"]
for c in CARDS:
    so.register_session(c, c, cwd=str(TMP / "work"), model="agy" if c.endswith("-agy") else "",
                        workspace_id=CAP_WS if c == "sw-slot-cap" else WS)
so.record_run("sw-slot-cap", 0, "today's only run", {}, "ok", 0, so._now(), so._now(), CAP_WS)
so.AGY_CONVERSATIONS_DIR.mkdir(parents=True)
for c in ("sw-agy", "sw-slot-agy", "sw-share-agy"):
    (so.AGY_CONVERSATIONS_DIR / f"{c}.db").touch()  # agy has this conversation → the terminal resumes it

results = {}   # case → list of failures


def case(n, name, ok, detail=""):
    results.setdefault(n, []).extend([] if ok else [f"{name}: {detail}"])
    print(("ok   " if ok else "FAIL ") + f"[{n}] {name}" + ("" if ok else f" — {detail}"), flush=True)


def events(**match):
    if not LOG.exists():
        return []
    out = [json.loads(ln) for ln in LOG.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [e for e in out if all(e.get(k) == v for k, v in match.items())]


async def until(pred, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        await asyncio.sleep(0.1)
    return pred()


BASE = f"http://127.0.0.1:{PORT}"


def send(card, message, ws=WS):
    r = httpx.post(BASE + "/api/signals", json={"to_role": card, "message": message,
                                                 "from_role": "human", "workspace_id": ws})
    r.raise_for_status()
    return r.json()["id"]


def sig_status(sig_id):
    conn = so._conn()
    row = conn.execute("SELECT status FROM signals WHERE id = ?", (sig_id,)).fetchone()
    conn.close()
    return row["status"] if row else None


def finished(sig_id):
    """Done AND handed to team.after_run: the server marks the signal done first, then calls after_run."""
    return sig_status(sig_id) == "done" and events(who="after_run", signal=sig_id)


class Term:
    """The dashboard's side of /ws/terminal: same JSON frames xterm.js sends."""

    async def open(self, card, retry=False):
        import websockets
        self.deadline = time.monotonic() + 20
        while True:
            self.ws = await websockets.connect(f"ws://127.0.0.1:{PORT}/ws/terminal?session={card}")
            self.code = None
            try:
                await asyncio.wait_for(self.ws.recv(), 1.0)
            except asyncio.TimeoutError:
                pass
            except websockets.ConnectionClosed as e:
                self.code, self.reason = e.rcvd.code if e.rcvd else None, e.rcvd.reason if e.rcvd else ""
            if self.code is None or not retry or time.monotonic() > self.deadline:
                break
            await asyncio.sleep(0.5)                # what the card does on 4409: wait, reconnect
        if self.code is None:
            self.drain = asyncio.create_task(self._drain())
        return self

    async def _drain(self):
        try:
            async for _ in self.ws:
                pass
        except Exception:  # noqa: BLE001
            pass

    async def type(self, text):
        for ch in text:                             # one key per frame, like a person
            await self.ws.send(json.dumps({"t": "i", "d": ch}))
            await asyncio.sleep(0.02)

    async def key(self, seq):                       # one key that is several bytes (an arrow), one frame
        await self.ws.send(json.dumps({"t": "i", "d": seq}))
        await asyncio.sleep(0.02)

    async def close(self):
        await self.ws.close()


class Viewer(Term):
    """A window on a terminal that keeps what it is shown. mini=True is the mini view."""

    async def open(self, card, mini=False, restart=False):
        import websockets
        url = f"ws://127.0.0.1:{PORT}/ws/terminal?session={card}" + "&mini=1" * mini + "&restart=1" * restart
        self.ws, self.out = await websockets.connect(url), b""
        self.drain = asyncio.create_task(self._drain())
        return self

    async def _drain(self):
        try:
            async for m in self.ws:
                self.out += m if isinstance(m, bytes) else m.encode()
        except Exception:  # noqa: BLE001
            pass

    async def closed(self):
        """(code, reason) of the server's close, or (None, None) while the window is still attached."""
        try:
            await asyncio.wait_for(asyncio.shield(self.drain), 5)
        except asyncio.TimeoutError:
            pass
        return self.ws.close_code, self.ws.close_reason

    async def resize(self, rows, cols, focus=False):
        await self.ws.send(json.dumps({"t": "r", "r": rows, "c": cols, **({"f": 1} if focus else {})}))


async def two_windows():
    """21 · the mini view and the dashboard card on ONE terminal."""
    card = "sw-share"

    def opens():
        return events(session=card, who="term", ev="open")

    def turns():
        return events(session=card, who="term", ev="end")

    async def said(word, *views):
        return await until(lambda: all(word.encode() in v.out for v in views), 10)

    def queue():
        return next(s for s in httpx.get(BASE + "/api/sessions").json() if s["id"] == card).get("term_queue")

    main = await Viewer().open(card)
    await until(lambda: events(session=card, ev="ready"))
    await main.type("say=before-join\r")
    await said("before-join", main)
    other = await Viewer().open(card)
    case(21, "a second ordinary dashboard tab is still refused",
         await other.closed() == (4409, "Terminal is open in another tab"), await other.closed())
    other = await Viewer().open(card, restart=True)
    case(21, "nor can its Reload take the terminal while no mini view is on it",
         await other.closed() == (4409, "Terminal is open in another tab") and main.ws.close_code is None,
         await other.closed())
    mini = await Viewer().open(card, mini=True)
    case(21, "the mini view joins the same PTY and is shown what is already on screen",
         await said("before-join", mini) and len(opens()) == 1, (mini.ws.close_code, len(opens())))
    await main.type("say=from-main\r")
    case(21, "typing in the card reaches the CLI; both windows get the output",
         await said("from-main", main, mini), (main.out[-80:], mini.out[-80:]))
    await mini.type("say=from-mini\r")
    case(21, "typing in the mini view reaches the CLI; both windows get the output",
         await said("from-mini", main, mini), (main.out[-80:], mini.out[-80:]))

    def size():
        pids = [e["pid"] for e in opens()]
        fd = os.open(f"/proc/{pids[-1]}/fd/0", os.O_RDONLY | os.O_NOCTTY)
        try:
            return tuple(os.get_terminal_size(fd))
        finally:
            os.close(fd)

    if Path("/proc/self/fd").is_dir():
        await main.resize(30, 120, focus=True)
        await until(lambda: size() == (120, 30), 5)
        await mini.resize(12, 50)
        await asyncio.sleep(0.5)
        case(21, "the other window only fitting does not take the size", size() == (120, 30), size())
        await mini.resize(12, 50, focus=True)
        case(21, "focusing a window gives it the size", await until(lambda: size() == (50, 12), 5), size())
        await main.type("x\x7f")
        case(21, "so does typing in it", await until(lambda: size() == (120, 30), 5), size())

    n = len(turns())
    await main.type("query\r")
    await until(lambda: len(turns()) > n)
    for v in (main, mini):                          # every xterm answers; only one answer may arrive
        await v.key("\x1b[3;1R")
    await asyncio.sleep(0.8)
    case(21, "a terminal query is answered once, not once per window", len(events(session=card, ev="cpr")) == 1,
         len(events(session=card, ev="cpr")))

    await mini.type("half")
    sig = send(card, "both windows signal")
    await asyncio.sleep(3)
    case(21, "a draft typed in the mini view holds a signal, as in the card",
         sig_status(sig) == "pending" and queue() == 1 and not events(session=card, ev="paste_start"),
         (sig_status(sig), queue()))
    await main.type(" done\r")
    await until(lambda: finished(sig), 25)
    case(21, "then it is typed once into the shared terminal",
         finished(sig) and len(events(session=card, ev="paste_start")) == 1 and len(opens()) == 1,
         (sig_status(sig), len(events(session=card, ev="paste_start"))))

    await main.close()
    await asyncio.sleep(1)
    await mini.type("say=mini-alone\r")
    case(21, "closing the card leaves the mini view's terminal running",
         await said("mini-alone", mini) and not events(session=card, ev="exit"), events(session=card, ev="exit"))
    main = await Viewer().open(card)
    case(21, "and the card can come back to it", await said("mini-alone", main) and len(opens()) == 1,
         (await main.closed(), len(opens())))
    await main.close()
    await asyncio.sleep(0.5)
    main = await Viewer().open(card, restart=True)
    case(21, "Reload on the card restarts the CLI once and tells the mini view to re-attach",
         await mini.closed() == (4410, "Terminal restarted") and await until(lambda: len(opens()) == 2)
         and await until(lambda: events(session=card, ev="exit")), (await mini.closed(), len(opens())))
    mini = await Viewer().open(card, mini=True)
    await mini.type("say=after-restart\r")
    case(21, "both are on the new CLI", await said("after-restart", main, mini) and len(opens()) == 2, len(opens()))
    await main.close()
    await mini.close()
    case(21, "the last window leaving ends the CLI",
         await until(lambda: len(events(session=card, ev="exit")) == 2, 10), events(session=card, ev="exit"))

    main = await Viewer().open("sw-share-agy")      # no turn hooks: a signal evicts the terminal
    await until(lambda: events(session="sw-share-agy", ev="ready"))
    mini = await Viewer().open("sw-share-agy", mini=True)
    sig = send("sw-share-agy", "evict both work=3")
    await until(lambda: events(session="sw-share-agy", who="run", ev="start"))
    got = await main.closed(), await mini.closed()
    case(21, "a background run closes every window with 4409", got == ((4409, "Agent is working"),) * 2, got)
    late = await Viewer().open("sw-share-agy", mini=True)
    case(21, "and a mini view cannot join during the run", await late.closed() == (4409, "Agent is working"),
         await late.closed())
    await until(lambda: finished(sig))


def shared_pty_units():
    r, w = os.pipe()
    term = so._PosixPty.__new__(so._PosixPty)
    term.fd, term.pid = r, 2 ** 22 + 1              # no such process
    term.close()
    reused = os.open(os.devnull, os.O_RDONLY)       # the kernel hands the same number out again
    term.close()
    try:
        os.fstat(reused)
        alive = True
    except OSError:
        alive = False
    case(21, "closing a PTY twice does not close whatever took its fd number", alive, (r, reused))
    if not hasattr(so, "TermShare"):
        return case(21, "one PTY can have several viewers", False, "no TermShare")
    share = so.TermShare(None)
    share.record(b"\x1b[?2004h")
    for _ in range(3000):
        share.record(b"\x1b[6n" + b"x" * 200)
    out = share.replay()
    case(21, "the replay is bounded, keeps modes set in the part it dropped and asks no queries",
         out.startswith(b"\x1bc") and b"\x1b[?2004h" in out and b"\x1b[6n" not in out
         and len(out) < so._REPLAY_CAP + 100, (len(out), out[:20]))


def writer_intervals(card):
    """Every writer of this card: terminal processes (open → exit) and background runs."""
    out, opened = [], {}
    for e in events(session=card):
        key, step = (e["who"], e.get("pid")), (e["who"], e.get("ev"))
        if step in (("run", "start"), ("term", "open")):
            opened[key] = e["t"]
        elif step in (("run", "end"), ("term", "exit")) and key in opened:
            out.append((e["who"], opened.pop(key), e["t"]))
    out += [(who, t0, float("inf")) for (who, _), t0 in opened.items()]
    return sorted(out, key=lambda x: x[1])


def overlaps(card):
    iv = writer_intervals(card)
    return [(a, b) for i, a in enumerate(iv) for b in iv[i + 1:] if b[1] < a[2]]


async def main():
    # 1 · a signal during a terminal turn waits, then is typed in after the turn ends
    t = await Term().open("sw-one")
    await until(lambda: events(session="sw-one", ev="ready"))
    await t.type("work=3 user turn\r")
    await until(lambda: events(session="sw-one", who="term", ev="start"))
    s1 = send("sw-one", "case one report")
    await until(lambda: finished(s1), 25)
    starts = events(session="sw-one", who="term", ev="start")
    ends = events(session="sw-one", who="term", ev="end")
    case(1, "the user's turn ran its full 3 s, uninterrupted",
         len(ends) >= 1 and ends[0]["t"] - starts[0]["t"] >= 2.9
         and ends[0]["pid"] == starts[0]["pid"] and not events(session="sw-one", ev="exit"),
         f"starts={len(starts)} ends={len(ends)}")
    case(1, "the signal was typed into the terminal after that turn ended",
         len(starts) == 2 and "case one report" in starts[1]["prompt"]
         and starts[1]["t"] >= ends[0]["t"] and not events(session="sw-one", who="run"),
         [(e["who"], e.get("ev"), (e.get("prompt") or "")[-30:]) for e in events(session="sw-one")])
    ar = events(who="after_run", signal=s1)
    case(1, "team.after_run got the turn's result", ar and ar[0]["status"] == "done"
         and ar[0]["result"].startswith("reply to: "), ar)
    await t.close()

    # 2 · two signals (and a /compact) are delivered in order, one at a time
    t = await Term().open("sw-two")
    await until(lambda: events(session="sw-two", ev="ready"))
    ids = [send("sw-two", "case two first work=1.5"), send("sw-two", "case two second"),
           send("sw-two", "/compact")]
    await until(lambda: all(finished(i) for i in ids), 30)
    starts = events(session="sw-two", who="term", ev="start")
    ends = events(session="sw-two", who="term", ev="end")
    order = [("first" in e["prompt"]) * 1 + ("second" in e["prompt"]) * 2 + (e["prompt"] == "/compact") * 3
             for e in starts]
    case(2, "all three were typed into the terminal, in signal order", order == [1, 2, 3]
         and not events(session="sw-two", who="run"), [e.get("prompt", "")[-40:] for e in starts])
    case(2, "each started only after the previous turn ended",
         len(ends) == 3 and all(starts[i + 1]["t"] >= ends[i]["t"] for i in range(2)),
         [(round(s["t"], 2), round(e["t"], 2)) for s, e in zip(starts, ends)])
    case(2, "every one ended 'done' and reached team.after_run",
         [sig_status(i) for i in ids] == ["done"] * 3
         and all(events(who="after_run", signal=i, status="done") for i in ids),
         [sig_status(i) for i in ids])
    await t.close()

    # 3 · opening a terminal during a background run waits, then opens after it ends
    s3 = send("sw-three", "case three work=4")
    await until(lambda: events(session="sw-three", who="run", ev="start"))
    first = await Term().open("sw-three")
    case(3, "the terminal is refused while the run holds the transcript",
         first.code == 4409 and "working" in (first.reason or ""), (first.code, getattr(first, "reason", "")))
    if first.code is None:
        await first.close()
    t = await Term().open("sw-three", retry=True)
    await until(lambda: events(session="sw-three", ev="open"))
    run_end = events(session="sw-three", who="run", ev="end")
    term_open = events(session="sw-three", who="term", ev="open")
    case(3, "it opened by itself once the run ended",
         t.code is None and run_end and term_open and term_open[0]["t"] >= run_end[0]["t"],
         (run_end, term_open))
    await until(lambda: finished(s3))
    await t.close()

    # 5 · a long multi-line report arrives in one piece
    t = await Term().open("sw-five")
    await until(lambda: events(session="sw-five", ev="ready"))
    report = "\n".join(f"line {i:04d} of the long report — với chữ có dấu, tabs\tand \"quotes\""
                       for i in range(400))
    s5 = send("sw-five", report)
    await until(lambda: finished(s5), 25)
    starts = events(session="sw-five", who="term", ev="start")
    want = so.inject_prompt(so.get_session("sw-five"), report, "human", 1)
    case(5, f"one prompt, byte-for-byte the background prompt ({len(want)} chars)",
         len(starts) == 1 and starts[0]["prompt"] == want,
         f"{len(starts)} prompts, lengths {[len(s['prompt']) for s in starts]} vs {len(want)}")
    await t.close()

    # 6 · a half-typed draft is never mixed with the message
    t = await Term().open("sw-six")
    await until(lambda: events(session="sw-six", ev="ready"))
    await t.type("half draft")
    s6 = send("sw-six", "case six message")
    await asyncio.sleep(4)
    case(6, "nothing is typed while the user's draft sits in the box",
         not events(session="sw-six", ev="paste_start") and sig_status(s6) == "pending"
         and not events(session="sw-six", who="run"), events(session="sw-six"))
    await t.type(" finished\r")
    await until(lambda: finished(s6), 25)
    prompts = [e["prompt"] for e in events(session="sw-six", who="term", ev="start")]
    pastes = events(session="sw-six", ev="paste_start")
    case(6, "the draft went in as typed, then the message alone",
         len(prompts) == 2 and prompts[0] == "half draft finished" and "case six message" in prompts[1]
         and "draft" not in prompts[1] and pastes and pastes[0]["draft"] == "", prompts)
    await t.close()

    # 7 · no terminal open: background runs as before; closing a terminal hands its queue back
    s7 = send("sw-seven", "case seven alone")
    await until(lambda: finished(s7))
    ar = events(who="after_run", signal=s7)
    case(7, "a background run handled it, after_run got its result",
         events(session="sw-seven", who="run", ev="end") and ar and ar[0]["result"] == "bg reply", ar)
    t = await Term().open("sw-seven")
    await until(lambda: events(session="sw-seven", ev="ready"))
    await t.type("draft")
    s7b = send("sw-seven", "case seven queued")
    await asyncio.sleep(2.5)                        # past a poll + TYPING_QUIET: proves it is STILL waiting
    queued = {s["id"]: s.get("term_queue") for s in httpx.get(BASE + "/api/sessions").json()}
    case(7, "the card reports 1 message waiting for the open terminal", queued.get("sw-seven") == 1,
         queued.get("sw-seven"))
    await t.close()
    await until(lambda: finished(s7b))
    runs = events(session="sw-seven", who="run", ev="start")
    case(7, "closing the terminal sends the queued signal to a background run",
         len(runs) == 2 and "case seven queued" in runs[1]["prompt"]
         and runs[1]["t"] >= events(session="sw-seven", ev="exit")[0]["t"], runs)

    # 8 · a terminal with no turn hooks (agy) never holds signals: the server closes it, runs, reopens
    t = await Term().open("sw-agy")
    await until(lambda: events(session="sw-agy", ev="ready"))
    s8 = send("sw-agy", "case eight for agy work=2")
    await until(lambda: finished(s8), 25)
    try:
        await asyncio.wait_for(t.drain, 5)
    except asyncio.TimeoutError:
        pass
    closed = t.ws.close_code, t.ws.close_reason
    run = events(session="sw-agy", who="run", ev="start")
    case(8, "the signal ran in the background, after_run got its result",
         run and "case eight" in run[0]["prompt"]
         and any(e["result"] == "agy reply" for e in events(who="after_run", signal=s8)), run)
    case(8, "the server closed the terminal with 4409 before the run started",
         closed == (4409, "Agent is working") and events(session="sw-agy", ev="exit")
         and events(session="sw-agy", ev="exit")[0]["t"] <= run[0]["t"], closed)
    t = await Term().open("sw-agy", retry=True)
    await until(lambda: len(events(session="sw-agy", ev="open")) == 2)
    case(8, "the card's reconnect opens the terminal again after the run",
         t.code is None and len(events(session="sw-agy", ev="open")) == 2, events(session="sw-agy", ev="open"))
    await t.close()

    # 9-13 · keys that answer a dialog in the CLI (permission prompt, AskUserQuestion) are not a draft
    async def dialog_turn(card, line):
        t = await Term().open(card)
        await until(lambda: events(session=card, ev="ready"))
        await t.type(line + "\r")
        await until(lambda: events(session=card, ev="dialog"))
        return t, send(card, f"{card} message")

    def alone(card, sig, before):
        """Delivered, typed in as its own prompt into an empty box, after `before` prompts."""
        prompts = [e["prompt"] for e in events(session=card, who="term", ev="start")]
        pastes = events(session=card, ev="paste_start")
        return (finished(sig) and len(prompts) == before + 1 and f"{card} message" in prompts[-1]
                and len(pastes) == 1 and pastes[0]["draft"] == "", (sig_status(sig), prompts, pastes))

    async def held(card, sig):
        """After the turn ended and past TYPING_QUIET, the signal is still waiting."""
        await until(lambda: events(session=card, who="term", ev="end"))
        await asyncio.sleep(3)
        return (sig_status(sig) == "pending" and not events(session=card, ev="paste_start"),
                (sig_status(sig), events(session=card)))

    t, s = await dialog_turn("sw-perm", "work=1 dialog=perm run a tool")
    await t.type("1")
    await until(lambda: finished(s), 12)
    case(9, "a) `1` answered the permission prompt; after Stop the signal went in, no other key", *alone("sw-perm", s, 1))
    await t.close()

    t, s = await dialog_turn("sw-ask", "work=1 dialog=ask pick one")
    for k in ("2", "\x1b[B", " ", "1", "\r"):
        await t.key(k)
    await until(lambda: finished(s), 12)
    case(10, "b) AskUserQuestion answered (2, Down, space, 1, Enter); after Stop the signal went in",
         *alone("sw-ask", s, 1))
    await t.close()

    t, s = await dialog_turn("sw-esc", "work=1 dialog=ask pick one")
    await t.key("2")
    await t.key("\x1b")
    await until(lambda: finished(s), 12)
    case(11, "c) dialog dismissed with Esc, no close hook; after Stop the signal went in",
         events(session="sw-esc", ev="answered", key="esc") and alone("sw-esc", s, 1)[0], alone("sw-esc", s, 1)[1])
    await t.close()

    t = await Term().open("sw-ahead")
    await until(lambda: events(session="sw-ahead", ev="ready"))
    await t.type("work=2 a busy turn\r")
    await until(lambda: events(session="sw-ahead", who="term", ev="start"))
    await t.type("half typed")
    s = send("sw-ahead", "sw-ahead message")
    case(12, "d) text typed ahead while busy, no dialog, holds the signal after Stop", *await held("sw-ahead", s))
    await t.key("\x15")
    await until(lambda: finished(s), 12)
    case(12, "d) Ctrl-U clears it; then the signal went in alone", *alone("sw-ahead", s, 1))
    await t.close()

    t, s = await dialog_turn("sw-after-ask", "work=3 dialog=ask pick one")
    await t.type("1\r")
    await until(lambda: events(session="sw-after-ask", ev="answered"))
    await t.type("after")
    case(13, "e) text typed after AskUserQuestion closed (PostToolUse) is a draft again", *await held("sw-after-ask", s))
    await t.key("\x15")
    await until(lambda: finished(s), 12)
    case(13, "e) cleared with Ctrl-U, then the signal went in alone", *alone("sw-after-ask", s, 1))
    await t.close()

    t, s = await dialog_turn("sw-after-perm", "work=2 dialog=perm run a tool")
    await t.type("1xy")
    case(13, "e) text typed after the digit that answered the permission prompt is a draft",
         *await held("sw-after-perm", s))
    await t.type("\r")
    await until(lambda: finished(s), 12)
    prompts = [e["prompt"] for e in events(session="sw-after-perm", who="term", ev="start")]
    case(13, "e) Enter sent it as its own turn, then the signal went in alone",
         alone("sw-after-perm", s, 2)[0] and prompts[1] == "xy", alone("sw-after-perm", s, 2)[1])
    await t.close()

    # 14 · voice dictation: its keys are not a draft once the CLI submits by itself (no Enter)
    for card, key in (("sw-voice-space", " "), ("sw-voice-meta", "\x1bk")):
        t = await Term().open(card)
        await until(lambda: events(session=card, ev="ready"))
        await t.key(key)
        await t.key(key)
        await until(lambda: events(session=card, who="term", ev="end"))
        s = send(card, f"{card} message")
        await until(lambda: finished(s), 12)
        case(14, f"{key!r} twice, then the CLI submitted: the signal went in", *alone(card, s, 1))
        await t.type("plain text")                  # no submit: still a draft
        s = send(card, "held behind plain text")
        await asyncio.sleep(3)
        case(14, f"{card}: plain typed text with no submit still holds the signal",
             sig_status(s) == "pending" and len(events(session=card, ev="paste_start")) == 1, sig_status(s))
        await t.key("\x15")
        await until(lambda: finished(s), 12)
        await t.type("/clear\r")                    # an Enter that no submit hook ever answers
        await until(lambda: events(session=card, ev="cleared"))
        turns = len(events(session=card, who="term", ev="end"))
        await t.key(key)
        await t.key(key)
        await until(lambda: len(events(session=card, who="term", ev="end")) > turns)
        s = send(card, f"{card} after clear")
        await until(lambda: finished(s), 12)
        case(14, f"{card}: dictation right after /clear: the signal went in", finished(s), sig_status(s))
        await t.close()

    # a prompt queued with Enter is submitted long after it; what was typed behind it is still a draft
    t = await Term().open("sw-queued")
    await until(lambda: events(session="sw-queued", ev="ready"))
    await t.type("work=6 first\r")
    await until(lambda: events(session="sw-queued", who="term", ev="start"))
    await t.type("work=1 queued\rmy unsent text")
    s = send("sw-queued", "sw-queued message")
    await until(lambda: len(events(session="sw-queued", who="term", ev="end")) == 2, 20)
    await asyncio.sleep(3)
    case(14, "text typed behind a queued prompt survives that prompt's late submit hook",
         sig_status(s) == "pending" and not events(session="sw-queued", ev="paste_start"),
         (sig_status(s), events(session="sw-queued", ev="paste_start")))
    await t.key("\x15")
    await until(lambda: finished(s), 12)
    await t.close()

    # the submit hook of a typed Enter lands after the next keys: those are still a draft
    t = await Term().open("sw-typeahead")
    await until(lambda: events(session="sw-typeahead", ev="ready"))
    await t.type("work=1 go\rxy")
    s = send("sw-typeahead", "sw-typeahead message")
    case(14, "text typed right after Enter survives that prompt's submit hook", *await held("sw-typeahead", s))
    await t.key("\x15")
    await until(lambda: finished(s), 12)
    await t.close()

    # 15 · the CLI moved the chat to a session id the server never saw (agent view, a fork): Stop still lands
    t = await Term().open("sw-fork")
    await until(lambda: events(session="sw-fork", ev="ready"))
    a = send("sw-fork", "work=1 newid=fork-a-1 first")
    b = send("sw-fork", "second after the fork")
    await until(lambda: finished(a), 15)
    conn = so._conn()
    runs = [dict(r) for r in conn.execute("SELECT status, ended_at FROM runs WHERE signal_id = ?", (a,))]
    conn.close()
    case(15, "a) Stop under an unknown session id: the signal is done once, its run closed once",
         sig_status(a) == "done" and len(events(who="after_run", signal=a)) == 1
         and len(runs) == 1 and runs[0]["status"] == "ok" and runs[0]["ended_at"],
         (sig_status(a), events(who="after_run", signal=a), runs))
    await until(lambda: finished(b), 10)
    starts = events(session="sw-fork", who="term", ev="start")
    end = events(session="sw-fork", who="term", ev="end")
    case(15, "a) the terminal is free again: the next signal went in within a few seconds",
         finished(b) and len(starts) == 2 and "second after the fork" in starts[1]["prompt"]
         and starts[1]["t"] - end[0]["t"] < 5 and not events(session="sw-fork", who="run"),
         (sig_status(b), [(e.get("ev"), round(e["t"], 2)) for e in events(session="sw-fork")]))
    await t.close()

    # 16 · two cards' terminals, both on unknown session ids: each hook moves only its own card
    tx, ty = await Term().open("sw-fork-x"), await Term().open("sw-fork-y")
    await until(lambda: events(session="sw-fork-x", ev="ready") and events(session="sw-fork-y", ev="ready"))
    y = send("sw-fork-y", "work=4 newid=fork-y-1 y job")
    x = send("sw-fork-x", "work=0.5 newid=fork-x-1 x job")
    await until(lambda: finished(x), 15)
    case(16, "b) x's Stop finished x's signal and left y's running",
         finished(x) and sig_status(y) == "processing", (sig_status(x), sig_status(y)))
    await until(lambda: finished(y), 15)
    yend = events(session="sw-fork-y", who="term", ev="end")
    yar = events(who="after_run", signal=y)
    case(16, "b) y's signal finished on y's own Stop",
         finished(y) and yend and yar[0]["t"] >= yend[0]["t"] and len(yar) == 1, (sig_status(y), yend, yar))
    x2, y2 = send("sw-fork-x", "x again"), send("sw-fork-y", "y again")
    await until(lambda: finished(x2) and finished(y2), 15)
    case(16, "b) both terminals are free: the next signal of each went into its own terminal",
         finished(x2) and finished(y2) and not events(who="run", session="sw-fork-x")
         and not events(who="run", session="sw-fork-y"), (sig_status(x2), sig_status(y2)))
    await tx.close()
    await ty.close()

    # 17 · a terminal started before hooks named their PTY (known session id) still works
    t = await Term().open("sw-old")
    await until(lambda: events(session="sw-old", ev="ready"))
    o1, o2 = send("sw-old", "work=0.5 old one"), send("sw-old", "old two")
    await until(lambda: finished(o1) and finished(o2), 20)
    case(17, "c) untagged hooks with the known id: both signals typed in, in order, done",
         finished(o1) and finished(o2) and [("old one" in e["prompt"], "old two" in e["prompt"])
                                            for e in events(session="sw-old", who="term", ev="start")]
         == [(True, False), (False, True)] and not events(session="sw-old", who="run"),
         (sig_status(o1), sig_status(o2)))
    await t.close()

    # 18 · terminal closed mid-turn: the signal is queued again once; a second death fails it
    t = await Term().open("sw-closed")
    await until(lambda: events(session="sw-closed", ev="ready"))
    s = send("sw-closed", "work=5 closed mid turn")
    await until(lambda: events(session="sw-closed", who="term", ev="start"))
    await asyncio.sleep(1)                          # the fake logs `start` before its UserPromptSubmit lands
    await t.close()
    await until(lambda: finished(s), 20)
    runs = events(session="sw-closed", who="run", ev="start")
    case(18, "d) closed mid-turn: back in the queue, delivered again once (a background run), done",
         finished(s) and len(runs) == 1 and "closed mid turn" in runs[0]["prompt"]
         and len(events(who="after_run", signal=s)) == 1
         and len(events(session="sw-closed", who="term", ev="start")) == 1,
         (sig_status(s), runs, events(who="after_run", signal=s)))

    t = await Term().open("sw-closed-twice")
    await until(lambda: events(session="sw-closed-twice", ev="ready"))
    s = send("sw-closed-twice", "work=5 dies twice")
    await until(lambda: events(session="sw-closed-twice", who="term", ev="start"))
    await asyncio.sleep(1)
    so.set_session_status("sw-closed-twice", "paused")    # hold the retry until a terminal is back
    await t.close()
    await until(lambda: sig_status(s) == "pending", 10)
    requeued = sig_status(s)
    t = await Term().open("sw-closed-twice", retry=True)
    await until(lambda: len(events(session="sw-closed-twice", ev="ready")) == 2)
    so.set_session_status("sw-closed-twice", "idle")
    await until(lambda: len(events(session="sw-closed-twice", who="term", ev="start")) == 2, 15)
    await asyncio.sleep(1)
    await t.close()
    await until(lambda: sig_status(s) == "failed", 10)
    await asyncio.sleep(3)
    case(18, "d) the retry died the same way: failed, typed in exactly twice, never run again",
         requeued == "pending" and sig_status(s) == "failed"
         and len(events(session="sw-closed-twice", who="term", ev="start")) == 2
         and not events(session="sw-closed-twice", who="run")
         and [e["status"] for e in events(who="after_run", signal=s)] == ["failed"],
         (requeued, sig_status(s), events(who="after_run", signal=s)))

    t = await Term().open("sw-closed-done")
    await until(lambda: events(session="sw-closed-done", ev="ready"))
    s = send("sw-closed-done", "work=0.3 newid=fork-done-1 quick")
    await until(lambda: finished(s), 10)
    await t.close()
    await asyncio.sleep(3)
    case(18, "d) a turn that finished (Stop on a new id) is never delivered again after the close",
         finished(s) and len(events(session="sw-closed-done", who="term", ev="start")) == 1
         and not events(session="sw-closed-done", who="run") and len(events(who="after_run", signal=s)) == 1,
         (sig_status(s), events(session="sw-closed-done")))

    # 19 · every run slot held by other cards' long runs: an open terminal still gets its signals,
    #      everything that would START a run keeps waiting for a slot
    holds = ["sw-hold-1", "sw-hold-2", "sw-hold-3"]
    cards = ("sw-slot-term", "sw-slot-agy", "sw-slot-cap")
    term, agy, cap = [await Term().open(c) for c in cards]
    await until(lambda: all(events(session=c, ev="ready") for c in cards))
    held_sigs = [send(c, f"long job hold=go-{c}") for c in holds]
    await until(lambda: all(events(session=c, who="run", ev="start") for c in holds))

    def holding():
        return all(events(session=c, who="run", ev="start") and not events(session=c, who="run", ev="end")
                   for c in holds)

    def runs_of(card):
        return events(session=card, who="run", ev="start")

    def typed(card, text):
        return [e for e in events(session=card, who="term", ev="start") if text in e["prompt"]]

    case(19, "three background runs hold the three slots", holding(), [len(runs_of(c)) for c in holds])
    s_none, s_agy, s_late = (send(c, f"{c} job") for c in ("sw-slot-none", "sw-slot-agy", "sw-slot-late"))
    s_cap = send("sw-slot-cap", "over the cap", CAP_WS)
    t0 = time.monotonic()
    s_a, s_b = send("sw-slot-term", "work=1 slot first"), send("sw-slot-term", "slot second")
    await until(lambda: finished(s_a) and finished(s_b), 15)
    case(19, "(1) both signals were typed into the open terminal, once each, in order, and are done within 15 s",
         finished(s_a) and finished(s_b) and holding() and not runs_of("sw-slot-term")
         and [("slot first" in e["prompt"], "slot second" in e["prompt"])
              for e in events(session="sw-slot-term", who="term", ev="start")] == [(True, False), (False, True)]
         and len(events(session="sw-slot-term", ev="paste_start")) == 2,
         (sig_status(s_a), sig_status(s_b), f"{time.monotonic() - t0:.1f}s", events(session="sw-slot-term")))
    await until(lambda: sig_status(s_cap) == "blocked", 5)
    case(19, "(4) over the circuit-breaker cap: blocked, not typed",
         sig_status(s_cap) == "blocked" and not events(session="sw-slot-cap", ev="paste_start")
         and not runs_of("sw-slot-cap"), (sig_status(s_cap), events(session="sw-slot-cap")))
    late = await Term().open("sw-slot-late")        # its signal has been queueing for a slot since before
    await until(lambda: finished(s_late), 15)
    case(19, "a terminal opened while its signal queues for a slot gets it typed in, once",
         finished(s_late) and holding() and len(typed("sw-slot-late", "sw-slot-late job")) == 1
         and not runs_of("sw-slot-late"), (sig_status(s_late), events(session="sw-slot-late")))
    case(19, "(2) no terminal: still pending while the slots are held",
         holding() and sig_status(s_none) == "pending" and not runs_of("sw-slot-none"), sig_status(s_none))
    case(19, "(2) a hook-less terminal is still open and its signal pending",
         sig_status(s_agy) == "pending" and not runs_of("sw-slot-agy")
         and not events(session="sw-slot-agy", ev="exit"), (sig_status(s_agy), events(session="sw-slot-agy")))
    (TMP / "go-sw-hold-1").touch()                  # one slot frees; the other two runs go on
    await until(lambda: finished(s_none) and finished(s_agy), 20)
    case(19, "(2) one slot freed: both ran in the background, once each, after it freed",
         finished(s_none) and finished(s_agy)
         and all(len(runs_of(c)) == 1 and runs_of(c)[0]["t"] >= events(session="sw-hold-1", ev="end")[0]["t"]
                 for c in ("sw-slot-none", "sw-slot-agy"))
         and not any(events(session=c, who="run", ev="end") for c in holds[1:]),
         (sig_status(s_none), sig_status(s_agy), runs_of("sw-slot-none"), runs_of("sw-slot-agy")))
    case(19, "(2) the hook-less terminal was closed before its run started",
         events(session="sw-slot-agy", ev="exit") and runs_of("sw-slot-agy")
         and events(session="sw-slot-agy", ev="exit")[0]["t"] <= runs_of("sw-slot-agy")[0]["t"],
         events(session="sw-slot-agy"))
    # the slots given up by terminal deliveries were not lost: three runs fit again, a fourth waits
    again = [send(c, f"again hold=go-again {c}") for c in ("sw-hold-1", "sw-slot-none", "sw-three")]
    (TMP / "go-sw-hold-2").touch()
    (TMP / "go-sw-hold-3").touch()
    await until(lambda: sum("hold=go-again" in e["prompt"] for e in events(who="run", ev="start")) == 3, 15)
    s_extra = send("sw-hold-2", "extra")
    await asyncio.sleep(2.5)
    case(19, "all three slots are usable again and a fourth run waits",
         sum("hold=go-again" in e["prompt"] for e in events(who="run", ev="start")) == 3
         and sig_status(s_extra) == "pending", sig_status(s_extra))
    (TMP / "go-again").touch()
    await until(lambda: all(finished(i) for i in (*held_sigs, *again, s_extra)), 20)
    level = peak = 0
    for e in sorted(events(who="run"), key=lambda e: (e["t"], e["ev"] == "start")):
        level += 1 if e["ev"] == "start" else -1
        peak = max(peak, level)
    case(19, "(3) never more than ORCH_MAX_CONCURRENT=3 background runs at once, and 3 were reached", peak == 3, peak)
    case(19, "everything queued behind the slots finished", all(finished(i) for i in (*held_sigs, *again, s_extra)),
         [sig_status(i) for i in (*held_sigs, *again, s_extra)])
    for t in (term, agy, cap, late):
        await t.close()

    # 20 · a lone digit (the CLI's one-key feedback prompt: no Enter, no hook) stops holding after
    #      ORCH_LONE_DIGIT_QUIET; every other draft keeps holding
    typed_keys = {"sw-digit": "1", "sw-digit-ab": "ab", "sw-digit-y": "y", "sw-digit-more": "1"}
    terms = {c: await Term().open(c) for c in typed_keys}
    await until(lambda: all(events(session=c, ev="ready") for c in terms))
    for c, keys in typed_keys.items():
        await terms[c].type(keys)
    t0 = time.time()
    await asyncio.sleep(1)
    await terms["sw-digit-more"].type("2")          # another key inside the window
    sigs = {c: send(c, f"{c} message") for c in terms}
    await until(lambda: finished(sigs["sw-digit"]), 12)
    pastes = events(session="sw-digit", ev="paste_start")
    starts = events(session="sw-digit", who="term", ev="start")
    case(20, "a lone `1`, no Enter: pasted exactly once, after the quiet period, and done",
         finished(sigs["sw-digit"]) and len(pastes) == 1 and pastes[0]["t"] - t0 >= 3.9
         and len(starts) == 1 and "sw-digit message" in starts[0]["prompt"],
         (sig_status(sigs["sw-digit"]), [round(e["t"] - t0, 1) for e in pastes], starts))
    await asyncio.sleep(max(0, t0 + 10 - time.time()))  # over twice the period after the last key
    for c in ("sw-digit-ab", "sw-digit-y", "sw-digit-more"):
        case(20, f"{c}: still pending after twice the quiet period",
             sig_status(sigs[c]) == "pending" and not events(session=c, ev="paste_start"),
             (sig_status(sigs[c]), events(session=c, ev="paste_start")))
        await terms[c].key("\x15")
    await until(lambda: all(finished(i) for i in sigs.values()), 15)
    for t in terms.values():
        await t.close()

    await two_windows()

    # 4 · across every case above, no two writers of one card ever overlapped
    for c in CARDS:
        bad = overlaps(c)
        case(4, f"{c}: writers never overlap ({len(writer_intervals(c))} writers)", not bad, bad)


async def cli_not_on_path():
    """22 · started before the login shell's PATH is loaded (systemd at boot), the server still finds a CLI in
    ~/.local/bin; one that is nowhere is named in the terminal; an explicit path wins."""
    import websockets
    root = TMP / "bare"
    fallback, override = root / ".local" / "bin" / "claude", root / "mine" / "claude"
    for f in (fallback, override):
        f.parent.mkdir(parents=True)
        f.write_text(f"""#!{sys.executable}
import json, sys, uuid
if "-p" in sys.argv:
    sys.stdin.read()
    print(json.dumps({{"session_id": str(uuid.uuid4()), "result": sys.argv[0]}}))
    sys.exit()
print("UP", sys.argv[0], flush=True)
for line in sys.stdin:
    print("GOT", line.strip(), flush=True)
""", encoding="utf-8")
        f.chmod(0o755)
    bare = os.environ["PATH"] if NT else "/usr/bin:/bin"
    assert NT or not shutil.which("claude", path=bare), "a real claude is on the bare PATH"

    async def one(label, extra, found):
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            port = sk.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if k not in ENV}
        env.update({"HOME": str(root), "USERPROFILE": str(root), "PATH": bare, "ORCH_PORT": str(port),
                    "ORCH_HOST": "127.0.0.1", "ORCH_DB": label, "ORCH_WORKSPACES_ROOT": str(root / "ws"),
                    "CLAUDE_CONFIG_DIR": str(root / "cfg"), "TMUX_TMPDIR": str(TMP / "tmux"),
                    "ORCH_AGY_BIN": "agy-not-installed", **extra})
        with (TMP / f"{label}.log").open("wb") as log:
            srv = subprocess.Popen([sys.executable, str(CODE / "session_orchestrator.py"), "serve"],
                                   cwd=str(CODE), env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=20) as c:
                async def up():
                    try:
                        return (await c.get("/health")).status_code == 200
                    except httpx.HTTPError:
                        return False
                for _ in range(80):
                    if await up():
                        break
                    await asyncio.sleep(0.25)

                async def shown(sid, want, cli=""):
                    out = ""
                    async with websockets.connect(
                            f"ws://127.0.0.1:{port}/ws/terminal?session={sid}&cli={cli}") as ws:
                        try:
                            # The server may have said why and closed already: still read what it said.
                            with contextlib.suppress(websockets.ConnectionClosed):
                                await ws.send(json.dumps({"t": "i", "d": "hello\r"}))
                            while not all(w in out for w in want):
                                m = await asyncio.wait_for(ws.recv(), 10)
                                out += m if isinstance(m, str) else m.decode("utf-8", "replace")
                            return True, out
                        except (asyncio.TimeoutError, websockets.ConnectionClosed) as e:
                            return False, (out, repr(e))

                if found:
                    clis = (await c.get("/api/mcp")).json()["clis"]
                    case(22, f"{label}: Settings lists the CLI as installed", clis == ["claude"], clis)
                    r = await c.post("/api/sessions/spawn", json={"name": label, "cwd": str(root)})
                    case(22, f"{label}: a new agent starts with it", r.status_code == 200, r.text[:300])
                    # The first word names the binary that really ran: the fallback, or the override.
                    sid = r.json().get("id") or (await c.post("/api/sessions", json={
                        "id": label, "name": label, "cwd": str(root)})).json().get("id", label)
                    case(22, f"{label}: its terminal stays open, shows {found} and takes input",
                         *await shown(sid, (f"UP {found}", "GOT hello")))
                else:
                    r = await c.post("/api/sessions", json={"id": label, "name": label, "cwd": str(root)})
                    for cli, name, var in (("claude", "Claude Code", "CLAUDE_BIN"),
                                           ("agy", "Antigravity CLI", "ORCH_AGY_BIN")):
                        case(22, f"{label}: the {cli} terminal names the missing program and what to do",
                             *await shown(label, (f"{cli}-not-installed", f"{name} was not found",
                                                  "Install it", var), cli))
        finally:
            srv.kill()
            srv.wait()

    runs = [one("absent", {"CLAUDE_BIN": "claude-not-installed"}, None)]
    if not NT:      # the fake CLI is a #! script
        runs += [one("fallback", {}, fallback), one("override", {"CLAUDE_BIN": str(override)}, override)]
    await asyncio.gather(*runs)


def hooks_through_shells():
    """The hook command in Donezo's settings file, through each shell this OS has, is accepted."""
    try:
        argv = so.terminal_launch_argv(so.get_session("sw-one"), "claude", "0123abcd")   # a PTY's tag
    except TypeError:                               # SW_CODE: a server from before hooks named their PTY
        argv = so.terminal_launch_argv(so.get_session("sw-one"), "claude")
    f = Path(argv[2]) if argv[1:2] == ["--settings"] else None
    body = json.loads(f.read_text(encoding="utf-8")) if f else {}
    cmd = ((body.get("hooks") or {}).get("Stop") or [{}])[0].get("hooks", [{}])[0].get("command", "")
    case(0, "Donezo's own settings file carries the turn hooks",
         set(body.get("hooks") or {}) >= {"UserPromptSubmit", "Stop"} and cmd, body)
    hooks = body.get("hooks") or {}
    tools = {ev: [g.get("matcher") for g in hooks.get(ev, [])] for ev in ("PreToolUse", "PostToolUse")}
    case(0, "it carries the four turn hooks + the dialog hooks; per-tool ones only for AskUserQuestion|ExitPlanMode",
         set(hooks) >= {"SessionStart", "UserPromptSubmit", "Stop", "PreCompact", "PermissionRequest"}
         and all(m == ["AskUserQuestion|ExitPlanMode"] for m in tools.values()), hooks)
    shells = [["cmd", "/c", cmd], ["powershell", "-NoProfile", "-Command", cmd]] if NT else [["sh", "-c", cmd]]
    for sh in shells if cmd else []:
        r = subprocess.run(sh, input=json.dumps({"session_id": "nope", "hook_event_name": "Stop"}).encode(),
                           capture_output=True, timeout=30)
        case(0, f"{sh[0]}: the hook command runs and prints nothing into claude's context",
             r.returncode == 0 and not r.stdout.strip(), (r.returncode, r.stdout[:200]))


SERVER_LOG = TMP / "server.log"    # a file, not a pipe nobody reads: a full pipe stalls the server
proc = subprocess.Popen([sys.executable, str(LAUNCH)], cwd=str(CODE), env={**os.environ, **ENV},
                        stdout=SERVER_LOG.open("wb"), stderr=subprocess.STDOUT)
try:
    for _ in range(120):
        try:
            httpx.get(BASE + "/health", timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.25)
    else:
        raise AssertionError("server never came up: " + SERVER_LOG.read_text(encoding="utf-8", errors="replace"))
    hooks_through_shells()
    asyncio.run(cli_not_on_path())
    if NT:
        # The fake reads raw keys with tty.setraw; ConPTY turns input into console events instead.
        print("SKIP cases 1-8 on Windows: the fake CLI needs a POSIX raw tty "
              "(the hook command above still ran through cmd and PowerShell)")
    else:
        shared_pty_units()
        asyncio.run(main())
finally:
    proc.kill()
    proc.wait()

if any(results.values()):
    print("\n[server log tail]\n" + "\n".join(
        SERVER_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]))
if os.environ.get("SW_KEEP"):     # keep the log + DB to read after a failure
    print("kept", TMP)
else:
    shutil.rmtree(TMP, ignore_errors=True)
print()
for n in sorted(results):
    label = "hooks" if n == 0 else f"case {n}"
    print(f"{'PASS' if not results[n] else 'FAIL'}  {label}")
if any(results.values()):
    sys.exit(1)
print("\nall checks passed")
