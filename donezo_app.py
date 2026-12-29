#!/usr/bin/env python3
"""Desktop launcher: the dashboard in its own window instead of a browser tab.

The server stays a separate process (`session_orchestrator.py serve`). The launcher attaches to a
running one or starts one in the background, and on close stops only a server a launcher started.

    pip install -r requirements.txt -r requirements-desktop.txt
    python donezo_app.py

On Linux make the environment with the system Python (/usr/bin/python3 -m venv), not Anaconda's: its
older libstdc++ keeps the graphics driver from loading, so the window cannot draw.
"""
import html
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import psutil

import session_orchestrator as so   # loads .env, so host, port and data folder are the server's own

SELF = [sys.executable, str(Path(__file__).resolve())]
# -u: the log must show the server's lines as they happen, not when a buffer fills.
SERVE = [sys.executable, "-u", str(Path(so.__file__).resolve()), "serve"]
START_TIMEOUT = 60
STOP_TIMEOUT = 30
# shortcut: the Debian/Ubuntu x86_64 path only, add others when such a machine needs the retry.
SYSTEM_LIBSTDCXX = "/usr/lib/x86_64-linux-gnu/libstdc++.so.6"
NO_GRAPHICS = "graphics cannot start"

KEEP_QUESTION = "Agents are still working. Keep them running in the background?"
QUIT_QUESTION = "Stop all agents and quit Donezo?"
QUIT_NOT_OURS = ("The Donezo server was started outside this app, so it and its agents keep running. "
                 "Close the window?")


class StartFailed(Exception):
    """The server did not come up."""


class NoWindow(Exception):
    """pywebview or the GUI toolkit under it does not work here."""

    def __init__(self, why, fix=None):
        super().__init__(why)
        self.fix = fix      # None: the desktop requirements are what is missing


# ── Server ───────────────────────────────────────────────────────────────────

def server_url(host, port):
    host = {"": "127.0.0.1", "0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    return f"http://{f'[{host}]' if ':' in host else host}:{port}"


def _get(url):
    # No proxy: HTTP_PROXY must not answer for this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=3) as r:
        return json.load(r)


def healthy(url):
    try:
        return _get(url + "/health").get("server") == "Session-Orchestrator"
    except Exception:  # noqa: BLE001 — whatever answers badly is not Donezo
        return False


def started_server(home):
    """The live server process a launcher started (this one or an earlier one), else None."""
    try:
        rec = json.loads((home / "server.json").read_text(encoding="utf-8"))
        proc = psutil.Process(rec["pid"])
        # The pid may belong to another program by now. argv[0] is left out: macOS rewrites it.
        return proc if proc.cmdline()[1:] == rec["cmd"][1:] else None
    except (OSError, ValueError, KeyError, psutil.Error):
        return None


def ensure_server(url, cmd, home, timeout=START_TIMEOUT):
    """Attach to the server at url, or start cmd in the background and wait until it answers."""
    if healthy(url):
        return
    log = home / "server.log"
    child = None
    if not started_server(home):    # one that is still starting up is waited for, never doubled
        with open(log, "wb") as out:
            child = subprocess.Popen(
                cmd, cwd=so._app_dir(), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                start_new_session=True,     # outlives the launcher and its terminal
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        (home / "server.json").write_text(json.dumps({"pid": child.pid, "cmd": cmd}), encoding="utf-8")
    deadline = time.monotonic() + timeout
    while True:
        # Not started_server for our own child: its command line only shows once its exec is done.
        alive = child.poll() is None if child else started_server(home)
        if healthy(url):
            return
        if not alive or time.monotonic() > deadline:
            tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:]
            raise StartFailed(f"Donezo could not start: the server "
                              f"{f'gave no answer in {timeout} s' if alive else 'stopped'}.\n"
                              + "".join(f"{ln}\n" for ln in tail) + f"Full log: {log}")
        time.sleep(0.1)


def running_agents(url):
    """Names of the agents at work, or None when the server does not answer."""
    try:    # the plain list leaves the librarian out
        return [s["name"] for q in ("", f"?workspace_id={so.LIBRARY_WORKSPACE}")
                for s in _get(f"{url}/api/sessions{q}") if s["status"] == "running"]
    except Exception:  # noqa: BLE001
        return None


def stop_server(home):
    """Stop a launcher-started server and the agents under it. Any other server is left alone."""
    proc = started_server(home)
    if not proc:
        return
    try:
        # A running agent CLI outlives its server, so note them while the server is their parent.
        agents = proc.children(recursive=True)
        # shortcut: on Windows this kills without a shutdown, replace it when Windows is supported.
        proc.terminate()
        proc.wait(STOP_TIMEOUT)
    except psutil.TimeoutExpired:
        print(f"Donezo's server (pid {proc.pid}) is still shutting down. Log: {home / 'server.log'}",
              file=sys.stderr)
        return
    except psutil.NoSuchProcess:
        agents = []
    for p in agents:
        try:
            p.terminate()
        except psutil.Error:
            pass
    psutil.wait_procs(agents, timeout=5)
    (home / "server.json").unlink(missing_ok=True)


# ── Decisions: "stay" (window stays open), "leave" (quit, server runs on), "stop" (quit and stop) ──

def close_action(running, ours, ask):
    if running is None:
        return "leave"      # cannot tell what is running: stop nothing
    if running:
        return "leave" if ask(KEEP_QUESTION) else "stay"
    return "stop" if ours else "leave"


def quit_action(ours, ask):
    if not ask(QUIT_QUESTION if ours else QUIT_NOT_OURS):
        return "stay"
    return "stop" if ours else "leave"


# ── One window per server ────────────────────────────────────────────────────
# pywebview 6.2 has no single-instance option (only its unreleased version does).

def take_turn(home):
    """The lock that makes this launch the one with the window, or None when another launch has the
    window and was told to show it. While that one is busy quitting, this waits for its turn."""
    focus = home / "focus"
    # SQLite's lock: in the standard library on every system, and gone when the process dies.
    lock = sqlite3.connect(home / "lock", timeout=0, isolation_level=None)
    asked = False
    while True:
        try:
            lock.execute("BEGIN EXCLUSIVE")
            focus.unlink(missing_ok=True)
            return lock
        except sqlite3.OperationalError as e:
            if "locked" not in str(e):
                raise
        if not asked:
            focus.touch()
            asked = True
        elif not focus.exists():
            lock.close()
            return None
        time.sleep(0.2)


def focus_wanted(home):
    """True once for each time another launch asked for the window."""
    try:
        (home / "focus").unlink()
        return True
    except OSError:
        return False


# ── Window ───────────────────────────────────────────────────────────────────

def load_webview():
    if sys.platform.startswith("linux"):
        os.environ.setdefault("PYWEBVIEW_GUI", "qt")
        os.environ.setdefault("QT_API", "pyside6")
    try:
        import webview
    except ImportError as e:
        raise NoWindow(str(e)) from None
    # With no display, a missing system library or no usable graphics Qt aborts, or shows a window it
    # never draws: let a spare process find out.
    r = _probe()
    if not r.returncode:
        return webview
    said = r.stderr.strip().splitlines() or [f"exit code {r.returncode}"]
    why = said[-1 if said[0].startswith("Traceback") else 0]
    if not sys.platform.startswith("linux"):
        raise NoWindow(why)
    # Anaconda's python loads its own older libstdc++, which the system's graphics driver cannot use.
    preload = os.environ.get("LD_PRELOAD", "")
    if os.path.exists(SYSTEM_LIBSTDCXX) and SYSTEM_LIBSTDCXX not in preload:     # present: tried already
        preload = f"{preload}:{SYSTEM_LIBSTDCXX}" if preload else SYSTEM_LIBSTDCXX
        if not _probe({**os.environ, "LD_PRELOAD": preload}).returncode:
            print("Graphics did not start with this Python's libstdc++ (Anaconda/conda does this): "
                  "restarting with the system one.", file=sys.stderr, flush=True)
            os.environ["LD_PRELOAD"] = preload      # only a new process reads it
            os.execv(sys.executable, SELF)
    # A negative code is a crash; "display" is Qt saying there is none, which is another matter.
    if (NO_GRAPHICS in r.stderr or r.returncode < 0) and "connect to display" not in r.stderr:
        raise NoWindow(f"{NO_GRAPHICS}, likely because this is an Anaconda/conda Python",
                       "create the environment with the system Python (/usr/bin/python3 -m venv)")
    raise NoWindow(why)


def _probe(env=None):
    return subprocess.run([*SELF, "--probe"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def probe():
    import webview
    from webview.guilib import initialize
    logging.getLogger("pywebview").disabled = True      # it logs a traceback per missing toolkit
    try:
        initialize()
    except webview.WebViewException as e:
        sys.exit(str(e))
    # Importing the toolkit is not drawing with it. QT_QUICK_BACKEND=software draws without OpenGL.
    if "webview.platforms.qt" in sys.modules and os.environ.get("QT_QUICK_BACKEND") != "software":
        from qtpy.QtGui import QOpenGLContext
        from qtpy.QtWidgets import QApplication
        app = QApplication.instance() or QApplication(sys.argv[:1])     # noqa: F841 — must stay alive
        if not QOpenGLContext().create():
            sys.exit(NO_GRAPHICS)


def show_window(url, home, on_close, on_quit):
    """Show the dashboard until on_close(ask) or on_quit(ask) returns True."""
    webview = load_webview()
    from webview.menu import Menu, MenuAction
    window = webview.create_window("Donezo", url, width=1300, height=850, text_select=True)
    done, asking = threading.Event(), threading.Lock()

    def ask(question):
        return bool(window.create_confirmation_dialog("Donezo", question))

    def settle(decide):
        if asking.acquire(blocking=False):      # a second click while the question is open does nothing
            try:
                if decide(ask):
                    done.set()
                    window.destroy()
            finally:
                asking.release()

    def settle_soon(decide):
        # Never on the GUI thread: a dialog opened from there deadlocks on GTK and macOS.
        threading.Thread(target=settle, args=(decide,), daemon=True).start()

    def closing():
        if not done.is_set():
            settle_soon(on_close)
            return False
        return True

    maximized = threading.Event()

    def answer_launches():
        window.events.shown.wait()
        while not window.events.closed.wait(0.3):
            if focus_wanted(home):
                again = maximized.is_set()      # restore() also un-maximizes
                window.restore()
                if again:
                    window.maximize()

    window.events.closing += closing
    window.events.maximized += lambda: maximized.set()
    window.events.restored += lambda: maximized.clear()
    threading.Thread(target=answer_launches, daemon=True).start()
    menu = [Menu("Donezo", [MenuAction("Quit and stop agents", lambda: settle_soon(on_quit))])]
    # private_mode off and a fixed folder: the dashboard keeps its settings in localStorage.
    webview.start(menu=menu, private_mode=False, storage_path=str(home / "webview"))


def show_error(text):
    try:
        webview = load_webview()
    except NoWindow:
        return      # already printed
    webview.create_window("Donezo", html=f"<pre style='font:15px sans-serif;white-space:pre-wrap;"
                                         f"margin:2em'>{html.escape(text)}</pre>",
                          width=640, height=320, text_select=True)
    webview.start()


def main(show=show_window, browse=webbrowser.open, error=show_error):
    url = server_url(so.ORCH_HOST, so.ORCH_PORT)
    home = so.DB_DIR / f"desktop-{so.ORCH_PORT}"
    home.mkdir(parents=True, exist_ok=True)
    lock = take_turn(home)
    if lock is None:
        return 0
    try:
        try:
            ensure_server(url, SERVE, home)
        except StartFailed as e:
            print(e, file=sys.stderr)
            error(str(e))
            return 1
        action = "leave"    # also when the window goes away without a decision, e.g. at logout

        def decided(choice):
            nonlocal action
            action = choice
            return action != "stay"

        try:
            show(url, home,
                 lambda ask: decided(close_action(running_agents(url), bool(started_server(home)), ask)),
                 lambda ask: decided(quit_action(bool(started_server(home)), ask)))
        except NoWindow as e:
            fix = e.fix or (f"{sys.executable} -m pip install -r "
                            f"{so._app_dir() / 'requirements-desktop.txt'}")
            print(f"No desktop window ({e}). To get one: {fix}. Opening {url} in your browser; "
                  "the server keeps running in the background.", file=sys.stderr)
            browse(url)
            return 0
        if action == "stop":
            stop_server(home)
        return 0
    finally:
        lock.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        probe()
    elif sys.argv[1:]:      # `donezo_app.py serve` is the server itself
        so.main()
    else:
        sys.exit(main())
