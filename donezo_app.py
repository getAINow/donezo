#!/usr/bin/env python3
"""Desktop launcher: the dashboard in its own window instead of a browser tab.

The server stays a separate process (`session_orchestrator.py serve`). The launcher attaches to a
running one or starts one in the background, and on close stops only a server a launcher started.

    pip install -r requirements.txt -r requirements-desktop.txt
    python donezo_app.py
    python donezo_app.py --install-shortcut     # app menu entry and `donezo` command; --remove-shortcut

On Linux make the environment with the system Python (/usr/bin/python3 -m venv), not Anaconda's: its
older libstdc++ keeps the graphics driver from loading, so the window cannot draw.
"""
import html
import json
import logging
import os
import plistlib
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from concurrent.futures import Future
from pathlib import Path

import psutil

import session_orchestrator as so   # loads .env, so host, port and data folder are the server's own

SELF = [sys.executable, str(Path(__file__).resolve())]
# The Start Menu runs pythonw.exe. A server without a console would flash one for every agent it starts.
PYTHON = re.sub(r"pythonw\.exe$", "python.exe", sys.executable, flags=re.I)
# -u: the log must show the server's lines as they happen, not when a buffer fills.
SERVE = [PYTHON, "-u", str(Path(so.__file__).resolve()), "serve"]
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


def identify():
    """Linux: name the window "donezo", so the dock matches it to donezo.desktop and shows the icon."""
    if not sys.platform.startswith("linux") or os.environ.get("PYWEBVIEW_GUI") != "qt":
        return None
    try:
        from qtpy.QtGui import QIcon
        from qtpy.QtWidgets import QApplication
    except ImportError:
        return None
    # pywebview reuses this instance. argv[0] and the name are the two halves of WM_CLASS.
    app = QApplication.instance() or QApplication(["donezo"])
    app.setApplicationName("donezo")
    app.setDesktopFileName("donezo")
    app.setWindowIcon(QIcon(str(ICON)))
    return app


# ── Floating window: one agent's terminal, on screen while another app has the keyboard ───────────

MINI_MENU = "Floating window on/off"
MINI_SIZE = 520, 420
MINI_DELAY = 0.25       # seconds; a shorter change of focus moves nothing


def mini_on(home):
    return not (home / "mini-off").exists()


def mini_toggle(home):
    off = home / "mini-off"
    off.touch() if mini_on(home) else off.unlink()


def mini_visible(active, held, shown):
    """Whether the floating window belongs on screen. active, for `held` seconds now: "main", "other"
    (another app or an empty workspace) or "own" (the floating window itself, a dialog of ours)."""
    if held < MINI_DELAY or active == "own":
        return shown
    return active == "other"


def _on_qt(window, fn):
    """Run fn on Qt's thread, the only one that may touch its windows, and hand back what it returns."""
    out = Future()

    def run():
        try:
            out.set_result(fn())
        except Exception as e:  # noqa: BLE001 — raised again below
            out.set_exception(e)
    window.native.create_window_trigger.emit(run)
    return out.result(10)


def _tick_menu(window, home):
    """Qt only: pywebview's own menu entries cannot show whether they are on."""
    for menu in window.native.menuBar().actions():
        for entry in menu.menu().actions():
            if entry.text() == MINI_MENU:
                entry.setCheckable(True)
                entry.setChecked(mini_on(home))


def _active_window(webview, qt, window, asking):
    """A function that says which window has the keyboard, in mini_visible's words."""
    if not qt:
        def active():
            w = webview.active_window()     # None also for the question whether to close
            return "main" if w is window else "own" if w or asking.locked() else "other"
        return active
    from qtpy.QtWidgets import QApplication
    seen = []

    def look(*_):
        w = QApplication.activeWindow()     # None on another i3 workspace too: i3 moves the focus
        seen[:] = ["other" if w is None else "main" if w is window.native else "own"]
    _on_qt(window, lambda: (qt.focusWindowChanged.connect(look), look()))
    return lambda: seen[0]


def _make_mini(webview, qt, window, url, open_main, done):
    if qt:
        # A second profile on the same folder does not load, and would not see the main window's
        # localStorage, which says which agent to follow.
        sys.modules["webview.platforms.qt"].QWebEngineProfile = lambda *a: window.native.profile
    screens, (w, h) = webview.screens, MINI_SIZE
    at = next((s for s in screens if s.x <= window.x < s.x + s.width and s.y <= window.y < s.y + s.height),
              screens[0])
    mini = webview.create_window("Donezo mini", f"{url}/?mini=1", width=w, height=h, min_size=(380, 300),
                                 screen=at, x=at.width - w - 40, y=at.height - h - 60,
                                 hidden=True, on_top=True, text_select=True)

    def closing():      # its own X puts it away until the main window was used again
        if not done.is_set():
            mini.hide()
        return done.is_set()

    mini.expose(open_main)
    mini.events.closing += closing
    mini.events.loaded += lambda: mini.run_js("window.openMain = () => pywebview.api.open_main()")
    if not mini.events.shown.wait(10):
        raise RuntimeError("it did not open")
    if qt:
        from qtpy.QtCore import Qt

        def dress():
            view = mini.native
            view.setWindowFlags(view.windowFlags() | Qt.Tool)   # tiling window managers float this type
            view.setAttribute(Qt.WA_ShowWithoutActivating)
            view.setWindowRole("donezo-mini")
            view.menuBar().hide()
        _on_qt(window, dress)
    return mini


def _show_mini(qt, mini):
    """Show it without taking the keyboard, which pywebview's own show() does on Windows and macOS."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.ShowWindow(mini.native.Handle.ToInt32(), 4)    # SW_SHOWNOACTIVATE
    elif sys.platform == "darwin":
        from PyObjCTools import AppHelper
        AppHelper.callAfter(mini.native.orderFrontRegardless)
    else:
        if qt and qt.platformName() == "xcb":
            def ready():
                view, at = mini.native, mini.native.pos()
                if view.windowHandle():
                    # Shown before: i3 puts the frame where Qt says the contents were, so without this it
                    # moves by its title bar each time.
                    view.setGeometry(at.x(), at.y(), view.width(), view.height())
                    view.windowHandle().setFramePosition(at)
                return str(int(view.winId()))
            xid = _on_qt(mini, ready)
            if shutil.which("xprop"):
                # "On every workspace". Qt cannot ask for it, and window managers forget it on every hide.
                subprocess.run(["xprop", "-id", xid, "-f", "_NET_WM_DESKTOP", "32c",
                                "-set", "_NET_WM_DESKTOP", "0xFFFFFFFF"], capture_output=True, timeout=5)
        mini.show()


def float_mini(webview, qt, window, url, home, show_main, asking, done):
    """Runs beside the main window until that closes. The floating window is made when first needed (its
    page opens the agent's CLI) and then only hidden and shown: closing it could end that CLI."""
    mini, shown = None, False

    def open_main():
        show_main()
        window.show()       # Windows and macOS: restore() alone does not bring it to the front
        if qt and qt.platformName() == "xcb" and shutil.which("i3-msg"):
            # i3 only marks a window on another workspace as urgent when an app asks. No i3: fails, no harm.
            xid = _on_qt(window, lambda: int(window.native.winId()))
            subprocess.run(["i3-msg", f"[id={xid}] focus"], capture_output=True, timeout=5)

    try:
        window.events.shown.wait()
        if qt:
            _on_qt(window, lambda: _tick_menu(window, home))
        active_window = _active_window(webview, qt, window, asking)
        while active_window() != "main":        # a start in the background is not "left the window"
            if window.events.closed.wait(0.1):
                return
        active, since = "main", time.monotonic()
        while not window.events.closed.wait(0.1):
            now = active_window()
            if now != active:
                active, since = now, time.monotonic()
            want = mini_on(home) and not done.is_set() and mini_visible(active, time.monotonic() - since, shown)
            if want == shown:
                continue
            if want:
                mini = mini or _make_mini(webview, qt, window, url, open_main, done)
                _show_mini(qt, mini)
            else:
                mini.hide()
            shown = want
    except Exception as e:  # noqa: BLE001 — an extra: the main window goes on without it
        say(home, f"No floating window: {type(e).__name__}: {e}")
        if mini:
            mini.hide()


def show_window(url, home, on_close, on_quit):
    """Show the dashboard until on_close(ask) or on_quit(ask) returns True."""
    webview = load_webview()
    from webview.menu import Menu, MenuAction
    qt = identify()     # must stay alive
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
        for w in list(webview.windows):     # the floating window goes too, or the app would not end
            if w is not window and w.events.shown.is_set():
                w.destroy()
        if qt:
            qt.exit()       # pywebview waits for every window, also one that failed half-made
        return True

    maximized = threading.Event()

    def show_main():
        again = maximized.is_set()      # restore() also un-maximizes
        window.restore()
        if again:
            window.maximize()

    def answer_launches():
        window.events.shown.wait()
        while not window.events.closed.wait(0.3):
            if focus_wanted(home):
                show_main()

    window.events.closing += closing
    window.events.maximized += lambda: maximized.set()
    window.events.restored += lambda: maximized.clear()
    threading.Thread(target=answer_launches, daemon=True).start()
    threading.Thread(target=float_mini, args=(webview, qt, window, url, home, show_main, asking, done),
                     daemon=True).start()
    menu = [Menu("Donezo", [MenuAction(MINI_MENU, lambda: mini_toggle(home)),
                            MenuAction("Quit and stop agents", lambda: settle_soon(on_quit))])]
    # private_mode off and a fixed folder: the dashboard keeps its settings in localStorage.
    webview.start(menu=menu, private_mode=False, storage_path=str(home / "webview"))


def show_error(text):
    try:
        webview = load_webview()
    except NoWindow:
        return      # already printed
    qt = identify()     # noqa: F841 — must stay alive
    webview.create_window("Donezo", html=f"<pre style='font:15px sans-serif;white-space:pre-wrap;"
                                         f"margin:2em'>{html.escape(text)}</pre>",
                          width=640, height=320, text_select=True)
    webview.start()


def say(home, text):
    """Print, and keep in the log: a start from the app menu has no terminal."""
    print(text, file=sys.stderr)
    with open(home / "launcher.log", "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")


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
            say(home, str(e))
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
            say(home, f"No desktop window ({e}). To get one: {fix}. Opening {url} in your browser; "
                      "the server keeps running in the background.")
            browse(url)
            return 0
        if action == "stop":
            stop_server(home)
        return 0
    finally:
        lock.close()


# ── Shortcut: app menu entry and `donezo` command ─────────────────────────────

ICON = Path(__file__).resolve().parent / "static" / "orchestrator" / "icon-256.png"
MARKER = "X-Donezo-Generated=1"
HAND_MADE = "Made by hand on 2026-12-29; safe to delete."
COMMENT = "Run a team of coding agents on your own machine"


def _replaceable(path):
    """True when install may write here: nothing there, our own file, or one of the two hand-made ones."""
    if path.is_symlink():
        return False
    if not path.exists():
        return True
    try:
        data = path.read_bytes()
    except OSError:
        return False
    if _marked(data) or HAND_MADE.encode() in data:
        return True
    return path.name == "donezo.desktop" and bool(re.search(rb"(?m)^Exec=.*/\.local/bin/donezo\s*$", data))


def _marked(data):
    return MARKER.encode() in data or MARKER.encode("utf-16-le") in data     # .lnk text is UTF-16


def _desktop_arg(arg):
    """One quoted Exec argument, escaped as the Desktop Entry specification says."""
    arg = re.sub(r'(["`$\\])', r"\\\1", arg)
    return '"' + arg.replace("\\", "\\\\").replace("%", "%%") + '"'


def _command(keep_path=False):
    # An app menu starts programs with the desktop's PATH, where a CLI added by a shell profile is not
    # found: keep the installing shell's. dict: installing again from inside Donezo must not double it.
    dirs = dict.fromkeys(d for d in os.environ.get("PATH", "").split(":") if os.path.isabs(d))
    path = f'PATH="$PATH":{shlex.quote(":".join(dirs))}\nexport PATH\n' if keep_path and dirs else ""
    return f'#!/bin/sh\n# {MARKER}\n{path}exec {shlex.join(SELF)} "$@"\n'.encode()


def _linux_files():
    data = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not data.is_absolute():
        data = Path.home() / ".local" / "share"
    command = Path.home() / ".local" / "bin" / "donezo"
    # Through the command, for its PATH, unless that file is somebody else's and stays.
    start = [str(command)] if _replaceable(command) else SELF
    entry = ("[Desktop Entry]\nType=Application\nName=Donezo\n"
             f"Comment={COMMENT}\nExec={' '.join(map(_desktop_arg, start))}\n"
             f"Icon={str(ICON).replace(chr(92), chr(92) * 2)}\nTerminal=false\nCategories=Development;\n"
             f"StartupNotify=true\nStartupWMClass=donezo\n{MARKER}\n")
    return [(data / "applications" / "donezo.desktop", entry.encode(), 0o644),
            (command, _command(keep_path=True), 0o755)]


def _mac_files():
    contents = Path.home() / "Applications" / "Donezo.app" / "Contents"
    png = ICON.read_bytes()
    # An .icns is a list of (type, length, data): ic08 is a 256 px PNG; the second entry is the marker.
    chunks = b"".join(kind + (8 + len(d)).to_bytes(4, "big") + d
                      for kind, d in ((b"ic08", png), (b"dnzo", MARKER.encode())))
    plist = plistlib.dumps({
        "CFBundleName": "Donezo", "CFBundleIdentifier": "io.github.getainow.donezo",
        "CFBundleExecutable": "donezo", "CFBundleIconFile": "donezo.icns",
        "CFBundlePackageType": "APPL", "X-Donezo-Generated": 1, "CFBundleGetInfoString": MARKER})
    return [(contents / "Info.plist", plist, 0o644),
            (contents / "MacOS" / "donezo", _command(keep_path=True), 0o755),
            (contents / "Resources" / "donezo.icns", b"icns" + (8 + len(chunks)).to_bytes(4, "big") + chunks,
             0o644),
            (Path.home() / ".local" / "bin" / "donezo", _command(), 0o755)]


def _windows_files():
    lnk = Path(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", "Donezo.lnk")
    ico = so.DB_DIR / "donezo.ico"
    png = ICON.read_bytes()
    # ICO: header, one 256 px entry (size byte 0) holding the PNG as it is. The marker trails it.
    head = (b"\0\0\1\0\1\0" + b"\0\0\0\0\1\0\x20\0" + len(png).to_bytes(4, "little")
            + (22).to_bytes(4, "little"))
    python = PYTHON.replace("%", "%%")
    script = SELF[1].replace("%", "%%")
    cmd = f'@echo off\r\nrem {MARKER}\r\nchcp 65001 >nul\r\n"{python}" "{script}" %*\r\n'
    # WindowsApps is on every user's PATH already, so neither PATH nor the registry is edited.
    return [(ico, head + png + MARKER.encode(), 0o644),
            (Path(os.environ["LOCALAPPDATA"], "Microsoft", "WindowsApps", "donezo.cmd"), cmd.encode(), 0o644),
            (lnk, None, 0o644)]     # None: made by PowerShell, see _make_lnk


def _make_lnk(lnk, ico):
    pythonw = Path(sys.executable).with_name("pythonw.exe")     # no console window
    script = ("$ErrorActionPreference='Stop';"
              "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:DZ_LNK);"
              "$s.TargetPath=$env:DZ_TARGET;$s.Arguments=$env:DZ_ARGS;$s.WorkingDirectory=$env:DZ_DIR;"
              "$s.IconLocation=$env:DZ_ICON;$s.Description=$env:DZ_TEXT;$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], check=True,
                   env={**os.environ, "DZ_LNK": str(lnk), "DZ_ARGS": f'"{SELF[1]}"',
                        "DZ_TARGET": str(pythonw if pythonw.exists() else sys.executable),
                        "DZ_DIR": str(Path(SELF[1]).parent), "DZ_ICON": f"{ico},0",
                        "DZ_TEXT": f"Donezo ({MARKER})"})


def shortcut(install, platform=sys.platform):
    """--install-shortcut / --remove-shortcut, for the current user only. Returns the exit code."""
    if platform == "win32":
        files, where = _windows_files(), "Open Donezo from the Start menu, or type `donezo` in a new terminal."
    elif platform == "darwin":
        files, where = _mac_files(), "Open Donezo from Spotlight or Launchpad, or type `donezo` in a terminal."
    else:
        files, where = _linux_files(), "Search for Donezo in your app menu, or type `donezo` in a terminal."
    # An app bundle somebody else made is left whole, not filled in.
    app_bundle = Path.home() / "Applications" / "Donezo.app"
    plist = app_bundle / "Contents" / "Info.plist"
    foreign = platform == "darwin" and app_bundle.exists() and not (plist.is_file() and _replaceable(plist))
    code = 0
    for path, data, mode in files:
        if foreign and app_bundle in path.parents:
            ok = False
        elif install:
            ok = _replaceable(path)
        elif not path.exists() and not path.is_symlink():
            continue
        else:       # remove takes only what carries the marker
            ok = not path.is_symlink() and path.is_file() and _marked(path.read_bytes())
        if not ok:
            print(f"Left alone, Donezo did not create it: {path}")
            code = 1
        elif install:
            path.parent.mkdir(parents=True, exist_ok=True)
            if data is None:
                _make_lnk(path, files[0][0])
            else:
                path.write_bytes(data)
                path.chmod(mode)
            print(f"Created {path}")
        else:
            path.unlink()
            print(f"Removed {path}")
    if platform == "darwin" and not install and not foreign:
        for folder in (app_bundle / "Contents" / "MacOS", app_bundle / "Contents" / "Resources",
                       app_bundle / "Contents", app_bundle):
            try:
                folder.rmdir()      # only when empty
            except OSError:
                pass
    if platform.startswith("linux") and shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", str(files[0][0].parent)], capture_output=True)
    if install:
        print(where)
        local = str(Path.home() / ".local" / "bin")
        if platform != "win32" and local not in os.environ.get("PATH", "").split(os.pathsep):
            print(f"{local} is not on your PATH: add it to use the `donezo` command.")
    return code


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        probe()
    elif sys.argv[1:] in (["--install-shortcut"], ["--remove-shortcut"]):
        sys.exit(shortcut(sys.argv[1] == "--install-shortcut"))
    elif sys.argv[1:]:      # `donezo_app.py serve` is the server itself
        so.main()
    else:
        sys.exit(main())
