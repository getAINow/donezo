#!/usr/bin/env python3
"""Guard: the desktop launcher starts, shares and stops the server only as it promises.

Drives the real launcher (donezo_app.main) against real throwaway servers. Only the window is a
stub: a function that gets the same arguments as show_window and "clicks" for the user, so this
needs neither pywebview nor a display.

    python3 check_desktop.py
"""
import atexit
import contextlib
import io
import json
import os
import plistlib
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

HERE = Path(__file__).resolve().parent
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]
tmp = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tmp, ignore_errors=True)     # also after a failed check
# Own HOME, DB, tmux socket and CLIs, set before the import below reads them (as check_shutdown.py).
os.environ.update({
    "HOME": tmp, "USERPROFILE": tmp, "XDG_DATA_HOME": os.path.join(tmp, "share"),
    "APPDATA": os.path.join(tmp, "Roaming"), "LOCALAPPDATA": os.path.join(tmp, "Local"), "ORCH_PORT": str(PORT), "ORCH_HOST": "127.0.0.1",
    "ORCH_DB": "check_desktop", "ORCH_DRY_RUN": "1", "ORCH_WORKSPACES_ROOT": os.path.join(tmp, "ws"),
    "ORCH_CLAUDE_CONFIG": os.path.join(tmp, "claude.json"),
    "CLAUDE_BIN": os.path.join(tmp, "no-claude"), "ORCH_AGY_BIN": os.path.join(tmp, "no-agy"),
    "CLAUDE_CONFIG_DIR": os.path.join(tmp, "claude-home"), "TMUX_TMPDIR": os.path.join(tmp, "tmux")})
os.makedirs(os.environ["TMUX_TMPDIR"])
sys.path.insert(0, str(HERE))
import psutil                          # noqa: E402
import donezo_app as app               # noqa: E402
import session_orchestrator as so      # noqa: E402

URL = f"http://127.0.0.1:{PORT}"
HOME = so.DB_DIR / f"desktop-{PORT}"
assert str(HOME).startswith(tmp), f"refusing to run outside the throwaway folder: {HOME}"


def servers():
    """Pids of every live server of this check, whoever started it."""
    out = []
    for p in psutil.process_iter():
        try:
            if p.cmdline()[-1:] == ["serve"] and p.environ().get("ORCH_PORT") == str(PORT):
                out.append(p)
        except psutil.Error:
            pass
    # A Windows venv's python.exe is a launcher with the real one as its child: count that pair once.
    pids = {p.pid for p in out}
    return [p.pid for p in out if p.ppid() not in pids]


def port_free():
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PORT)) != 0


def never(question):
    raise AssertionError(f"asked for no reason: {question}")


def close(ask=never):
    """A window whose user clicks X once."""
    def show(url, home, on_close, on_quit):
        assert url == URL and app.healthy(url), "the window opened before the server answered"
        assert on_close(ask), "the window did not close"
    return show


def set_status(status):
    conn = so._conn()
    conn.execute("INSERT OR REPLACE INTO sessions (id, name, cwd, status, created_at) "
                 "VALUES ('x', 'x', ?, ?, ?)", (tmp, status, so._now()))
    conn.commit()
    conn.close()


def by_hand():
    proc = subprocess.Popen([sys.executable, "session_orchestrator.py", "serve"], cwd=HERE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(120):
        if app.healthy(URL):
            return proc
        time.sleep(0.25)
    raise AssertionError("the hand-started server never came up")


# ── Shortcuts (no server needed), all under the throwaway folder ──
def tree():
    """Files a shortcut command may have touched, with their bytes and modes."""
    return {p: (p.read_bytes(), p.stat().st_mode) for top in ("share", "Applications", ".local", "Roaming", "Local")
            for p in Path(tmp, top).rglob("*") if p.is_file() and p.name != "mimeinfo.cache"}


def run(flag, script=HERE / "donezo_app.py", **env):
    r = subprocess.run([sys.executable, str(script), flag], capture_output=True, text=True, timeout=120,
                       encoding="utf-8", errors="replace", env={**os.environ, **env})
    assert not r.stderr, r.stderr
    return r


def quiet(*a):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = app.shortcut(*a)
    return code, out.getvalue()


for name in ("readme.md", "documentation/getting-started.html"):
    text = (HERE / name).read_text(encoding="utf-8")
    assert "--install-shortcut" in text and "--remove-shortcut" in text, name
    assert app.MINI_MENU in text, f"{name} does not say how to turn the floating window off"

if os.name == "nt":
    print("skip Linux and macOS shortcuts: POSIX only")
    r = run("--install-shortcut")
    assert r.returncode == 0, r
    lnk = Path(tmp, "Roaming", "Microsoft", "Windows", "Start Menu", "Programs", "Donezo.lnk")
    read = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:DZ_LNK);$s.TargetPath;$s.Arguments"],
        env={**os.environ, "DZ_LNK": str(lnk)}, capture_output=True, text=True, check=True).stdout.splitlines()
    assert Path(read[0]).name.lower() in ("pythonw.exe", "python.exe") and Path(read[0]).exists(), read
    assert read[1] == f'"{HERE / "donezo_app.py"}"', read
    first = tree()
    assert run("--install-shortcut").returncode == 0 and set(tree()) == set(first)
    assert run("--remove-shortcut").returncode == 0 and tree() == {}, tree()
    print("ok   Windows: Start Menu shortcut and donezo.cmd, made, read back and removed")
else:
    print("skip Windows shortcut: needs Windows")
    # A checkout in a folder with a space, run by the real command line.
    spaced = Path(tmp, "my checkout")
    (spaced / "static" / "orchestrator").mkdir(parents=True)
    for name in ("donezo_app.py", "session_orchestrator.py", "static/orchestrator/icon-256.png"):
        shutil.copy(HERE / name, spaced / name)
    for extra in HERE.glob("*.py"):     # session_orchestrator's own imports
        if not (spaced / extra.name).exists():
            shutil.copy(extra, spaced / extra.name)
    entry = Path(tmp, "share", "applications", "donezo.desktop")
    command = Path(tmp, ".local", "bin", "donezo")
    keep = Path(tmp, ".local", "bin", "other")
    keep.parent.mkdir(parents=True)
    keep.write_text("mine")
    before = tree()
    if sys.platform.startswith("linux"):
        shell_path = f"/opt/it's $HOME/bin:.:/opt/nvm/bin:{os.environ['PATH']}:/opt/nvm/bin"
        r = run("--install-shortcut", spaced / "donezo_app.py", PATH=shell_path, CHECK_SECRET="hunter2")
        assert r.returncode == 0 and str(entry) in r.stdout and str(command) in r.stdout, r
        lines = dict(ln.split("=", 1) for ln in entry.read_text().splitlines() if "=" in ln)
        assert (lines["Name"], lines["Terminal"], lines["StartupWMClass"]) == ("Donezo", "false", "donezo"), lines
        assert lines["X-Donezo-Generated"] == "1" and Path(lines["Icon"]).is_file(), lines
        script = str(spaced / "donezo_app.py")
        assert shlex.split(lines["Exec"]) == [str(command)], lines["Exec"]
        assert os.access(command, os.X_OK) and shlex.split(command.read_text().splitlines()[-1]) \
            == ["exec", sys.executable, script, "$@"], command.read_text()
        assert "hunter2" not in entry.read_text() + command.read_text(), "more than PATH was written"
        # Started as the app menu does, with the desktop's PATH: that one first, then the installing shell's.
        body = command.read_text().splitlines()
        body[-1] = 'printf %s "$PATH"'
        seen = subprocess.run(["/bin/sh", "-c", "\n".join(body)], env={"PATH": "/desktop"}, check=True,
                              capture_output=True, text=True).stdout.split(":")
        assert seen[:3] == ["/desktop", "/opt/it's $HOME/bin", "/opt/nvm/bin"] and "." not in seen \
            and seen.count("/opt/nvm/bin") == 1 and "/usr/bin" in seen, seen
        if shutil.which("desktop-file-validate"):
            subprocess.run(["desktop-file-validate", str(entry)], check=True)
        first = tree()
        assert run("--install-shortcut", spaced / "donezo_app.py", PATH=shell_path).returncode == 0 \
            and tree() == first
        assert set(first) - set(before) == {entry, command}
        r = run("--remove-shortcut")
        assert r.returncode == 0 and tree() == before and str(entry) in r.stdout, (r, tree())
        assert run("--remove-shortcut").returncode == 0

    # Somebody else's files stay; the two hand-made ones are replaced.
    for path in (entry, command):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nExec=/usr/bin/other\n")
    foreign = tree()
    for install in (True, False):
        code, said = quiet(install, "linux")
        assert code == 1 and tree() == foreign and str(entry) in said and str(command) in said, said
    # Only the command is somebody else's: the menu entry must not start it.
    entry.unlink()
    assert quiet(True, "linux")[0] == 1 and command.read_text() == "#!/bin/sh\nExec=/usr/bin/other\n"
    assert shlex.split(entry.read_text().split("\nExec=")[1].splitlines()[0]) == app.SELF, entry.read_text()
    command.write_text("#!/bin/sh\n# Opens the Donezo desktop window. Made by hand on 2026-12-29; safe to delete.\n")
    entry.write_text(f"[Desktop Entry]\nName=Donezo\nExec={command}\n")
    assert quiet(True, "linux")[0] == 0 and app.MARKER in entry.read_text() and app.MARKER in command.read_text()
    assert quiet(False, "linux")[0] == 0 and tree() == before
    print("ok   Linux shortcut: valid entry and command, idempotent, removed exactly, foreign files kept")

    bundle = Path(tmp, "Applications", "Donezo.app", "Contents")
    assert quiet(True, "darwin")[0] == 0
    plist = plistlib.loads((bundle / "Info.plist").read_bytes())
    assert plist["CFBundleName"] == "Donezo" and plist["CFBundleIdentifier"], plist
    exe = bundle / "MacOS" / plist["CFBundleExecutable"]
    assert os.access(exe, os.X_OK) and shlex.join(app.SELF) in exe.read_text(), exe.read_text()
    subprocess.run(["sh", "-n", str(exe)], check=True)
    icns = (bundle / "Resources" / plist["CFBundleIconFile"]).read_bytes()
    assert icns[:4] == b"icns" and int.from_bytes(icns[4:8], "big") == len(icns)
    first = tree()
    assert quiet(True, "darwin")[0] == 0 and tree() == first
    assert quiet(False, "darwin")[0] == 0 and tree() == before and not bundle.parent.exists()
    (bundle).mkdir(parents=True)
    (bundle / "Info.plist").write_text("theirs")
    foreign = tree()
    assert quiet(True, "darwin")[0] == 1 and set(tree()) - set(foreign) == {command}
    assert quiet(False, "darwin")[0] == 1 and tree() == foreign
    shutil.rmtree(bundle.parent)
    print("ok   macOS shortcut: bundle with plist and launcher, removed exactly, a foreign app is kept")

# ── Decisions, without any server ──
yes, no = (lambda q: True), (lambda q: False)
for running, ours, ask, want in (
        ([], True, never, "stop"), ([], False, never, "leave"),
        (["a"], True, yes, "leave"), (["a"], True, no, "stay"), (["a"], False, no, "stay"),
        (None, True, never, "leave")):      # no answer: cannot know, so stop nothing
    assert app.close_action(running, ours, ask) == want, (running, ours, want)
for ours, ask, want in ((True, yes, "stop"), (True, no, "stay"), (False, yes, "leave")):
    assert app.quit_action(ours, ask) == want, (ours, want)
assert app.server_url("0.0.0.0", 1) == "http://127.0.0.1:1" and app.server_url("::1", 1) == "http://[::1]:1"
print("ok   close and quit decisions")

# ── Floating window ──
for active, held, shown, want in (
        ("main", 9, True, False), ("main", 9, False, False),
        ("other", app.MINI_DELAY, False, True), ("other", 9, True, True),
        ("own", 9, True, True), ("own", 9, False, False),       # typing in it; a question of the main window
        ("other", app.MINI_DELAY / 2, False, False), ("main", app.MINI_DELAY / 2, True, True)):     # flicker
    assert app.mini_visible(active, held, shown) == want, (active, held, shown)


class Event(threading.Event):
    """pywebview's: `+=` adds a handler. The test calls the handlers."""
    def __init__(self):
        super().__init__()
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


class Window:
    x = y = 0

    def __init__(self, title, url, **options):
        if webview.broken and webview.windows:
            raise RuntimeError("no second window here")
        self.title, self.url, self.options = title, url, options
        self.on_screen = not options.get("hidden")
        self.events = types.SimpleNamespace(**{name: Event() for name in (
            "shown", "loaded", "closing", "closed", "maximized", "restored")})
        self.events.shown.set()
        webview.windows.append(self)

    def show(self):
        self.on_screen = True

    def hide(self):
        self.on_screen = False

    def expose(self, *functions):
        self.api = {f.__name__: f for f in functions}

    def restore(self):
        webview.focus = self

    def close(self):
        if all(handler() is not False for handler in self.events.closing.handlers):
            self.on_screen = False
            webview.windows.remove(self)
            self.events.closed.set()
    destroy = close


def soon(true, what):
    for _ in range(100):
        if true():
            return
        time.sleep(0.05)
    raise AssertionError(what)


def with_window(user, home, broken=False):
    """The real show_window on a stand-in pywebview; user(main window, menu entries) acts, then closes it."""
    def start(menu, **_):
        user(webview.windows[0], {entry.title: entry.function for entry in menu[0].items})
        main = webview.windows[0]
        main.close()
        soon(main.events.closed.is_set, "the main window did not close")
        assert webview.windows == [], "a window was left open"
    webview.__dict__.update(windows=[], focus=None, broken=broken, start=start, create_window=Window,
                            screens=[types.SimpleNamespace(x=0, y=0, width=1920, height=1080)],
                            active_window=lambda: webview.focus)
    app.show_window(URL, home, lambda ask: True, never)


webview = types.ModuleType("webview")
menus = types.ModuleType("webview.menu")
menus.Menu = lambda title, items: types.SimpleNamespace(title=title, items=items)
menus.MenuAction = lambda title, function: types.SimpleNamespace(title=title, function=function)
real_load, real_show, real_delay = app.load_webview, app._show_mini, app.MINI_DELAY
app.load_webview = lambda: webview
if not sys.platform.startswith("linux"):
    app._show_mini = lambda qt, mini: mini.show()       # the real one needs the system's own window
sys.modules.update({"webview": webview, "webview.menu": menus})
mini_home, bad_home = Path(tmp, "mini"), Path(tmp, "mini-broken")
mini_home.mkdir()
bad_home.mkdir()


def used(main, menu):
    time.sleep(0.5)
    assert webview.windows == [main], "a floating window before the main one was ever used"
    webview.focus = main
    time.sleep(0.5)
    app.MINI_DELAY = 60
    webview.focus = None
    time.sleep(0.5)
    assert webview.windows == [main], "a short change of focus brought it up"
    app.MINI_DELAY = real_delay
    soon(lambda: len(webview.windows) == 2 and webview.windows[1].on_screen, "it never appeared")
    mini = webview.windows[1]
    assert mini.url == URL + "/?mini=1" and mini.title != main.title, (mini.url, mini.title)
    assert mini.options["hidden"] and mini.options["on_top"], mini.options
    webview.focus = mini
    time.sleep(0.5)
    assert mini.on_screen, "it went away while in use"
    mini.api["open_main"]()
    assert webview.focus is main
    soon(lambda: not mini.on_screen, "it stayed over the main window")
    webview.focus = None
    soon(lambda: mini.on_screen, "it did not come back")
    mini.close()
    assert not mini.on_screen and webview.windows == [main, mini], "its X must hide it, not end it"
    webview.focus = main
    time.sleep(0.5)
    menu[app.MINI_MENU]()
    assert not app.mini_on(mini_home)
    webview.focus = None
    time.sleep(0.6)
    assert not mini.on_screen, "it appeared although it is off"


def used_off(main, menu):
    webview.focus = main
    time.sleep(0.5)
    webview.focus = None
    time.sleep(0.6)
    assert webview.windows == [main], "the next start forgot that it is off"
    menu[app.MINI_MENU]()
    soon(lambda: len(webview.windows) == 2 and webview.windows[1].on_screen, "turned on again, it never appeared")


def used_broken(main, menu):
    webview.focus = main
    time.sleep(0.5)
    webview.focus = None
    soon((bad_home / "launcher.log").exists, "the failure is not in launcher.log")
    soon(lambda: "no second window here" in (bad_home / "launcher.log").read_text(encoding="utf-8"), "no reason")
    assert main.on_screen and webview.windows == [main]


try:
    with_window(used, mini_home)
    with_window(used_off, mini_home)
    with contextlib.redirect_stderr(io.StringIO()):
        with_window(used_broken, bad_home, broken=True)
finally:
    app.load_webview, app._show_mini, app.MINI_DELAY = real_load, real_show, real_delay
    del sys.modules["webview"], sys.modules["webview.menu"]
print("ok   floating window: when it shows, off is remembered, a failure is logged and the main window works")

agent = None
try:
    # (a) Nothing runs: a launcher process starts the server, then quits and leaves it (agent at work).
    # Its output is a pipe: a server writing to the launcher's console would show up here.
    script = """
import donezo_app as a
def show(url, home, on_close, on_quit):
    conn = a.so._conn()
    conn.execute("INSERT INTO sessions (id, name, cwd, status, created_at) VALUES ('x', 'x', '', 'running', 'now')")
    conn.commit()
    conn.close()
    assert on_close(lambda question: question == a.KEEP_QUESTION)
raise SystemExit(a.main(show=show))
"""
    r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, cwd=HERE,
                       encoding="utf-8", errors="replace")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), r
    log = (HOME / "server.log").read_text(encoding="utf-8")
    assert f"Dashboard: {URL}" in log, log[-600:]
    print("ok   no server: one is started, silent on the console, its output in server.log")

    # (d) "Keep running": the server outlives that launcher; a later launch attaches to it.
    first = servers()
    assert len(first) == 1 and app.healthy(URL), first

    def cancel_then_keep(url, home, on_close, on_quit):
        assert on_close(no) is False, "cancel ended the window"
        assert on_quit(no) is False, "cancel ended the window"
        assert servers() == first and app.healthy(URL), "cancel stopped something"
        assert on_close(yes) is True
    assert app.main(show=cancel_then_keep) == 0
    assert servers() == first and app.healthy(URL)
    print("ok   agent at work: keep leaves the server up, a later launch attaches, cancel stops nothing")

    # Single window: a launch while one is open asks it to show itself and leaves.
    def second_launch(url, home, on_close, on_quit):
        opened = []
        t = threading.Thread(target=lambda: app.main(show=lambda *a: opened.append(a)))
        t.start()
        for _ in range(100):
            if app.focus_wanted(home):
                break
            time.sleep(0.1)
        else:
            raise AssertionError("the second launch never asked for the window")
        t.join(10)
        assert not t.is_alive() and not opened and servers() == first, (opened, servers())
        on_close(yes)
    assert app.main(show=second_launch) == 0
    print("ok   a second launch hands over to the open window and starts no server")

    # (c) No agent at work: the server an EARLIER launcher started is stopped.
    set_status("idle")
    assert app.main(show=close()) == 0
    assert servers() == [] and port_free() and not (HOME / "server.json").exists()
    assert "Application shutdown complete" in (HOME / "server.log").read_text(encoding="utf-8") \
        or os.name == "nt", "the server was killed, not shut down"
    print("ok   no agent at work: close stops the launcher's server, the port is free")

    # (e) Quit and stop agents, with one at work.
    def quit_(url, home, on_close, on_quit):
        set_status("running")
        assert len(servers()) == 1 and on_quit(yes)
    assert app.main(show=quit_) == 0
    assert servers() == [] and port_free()
    print("ok   'Quit and stop agents' stops the launcher's server")

    # A child just started can still show the launcher's command line, or none (seen under load): it is
    # alive, not stopped.
    real, app.started_server = app.started_server, lambda home: None
    app.ensure_server(URL, app.SERVE, HOME)
    app.started_server = real
    set_status("idle")
    assert app.main(show=close()) == 0 and port_free()
    print("ok   a server whose command line does not show yet is waited for")

    # (f) No pywebview: the real window step, with the import blocked.
    set_status("idle")
    sys.modules["webview"] = None
    opened = []
    assert app.main(browse=opened.append) == 0
    del sys.modules["webview"]
    assert opened == [URL] and len(servers()) == 1 and app.healthy(URL), (opened, servers())
    assert app.main(show=close()) == 0 and port_free()
    print("ok   no pywebview: the server starts and the browser opens")

    # (g) The probe's verdict on graphics (faked here): never a window as-is when it cannot draw.
    set_status("idle")
    real_run, real_execv, real_platform = subprocess.run, os.execv, sys.platform
    real_lib, lib = app.SYSTEM_LIBSTDCXX, os.path.join(tmp, "libstdc++.so.6")
    Path(lib).touch()

    class Restarted(BaseException):
        pass

    def restart(exe, argv):
        assert (exe, argv) == (sys.executable, app.SELF)
        raise Restarted

    def probes(code, stderr, preload_helps=False):
        def run(cmd, *a, **kw):
            if cmd[-1:] != ["--probe"]:
                return real_run(cmd, *a, **kw)
            ok = code == 0 or (preload_helps and lib in (kw.get("env") or os.environ).get("LD_PRELOAD", ""))
            return subprocess.CompletedProcess(cmd, 0 if ok else code, "", "" if ok else stderr)
        subprocess.run = run

    def launch():
        opened, errors, was = [], io.StringIO(), dict(os.environ)
        with contextlib.redirect_stderr(errors):
            assert app.main(browse=opened.append) == 0
        return opened, errors.getvalue(), was

    sys.modules["webview"] = types.ModuleType("webview")
    app.SYSTEM_LIBSTDCXX, os.execv, sys.platform = lib, restart, "linux"
    old_env = dict(os.environ)
    try:
        os.environ.pop("LD_PRELOAD", None)
        for code, stderr in ((1, app.NO_GRAPHICS), (-6, "QRhiGles2: Failed to create context")):
            probes(code, stderr)
            opened, said, _ = launch()
            assert opened == [URL] and said.count("\n") == 1 and "Anaconda/conda" in said \
                and "system Python" in said and "pip install" not in said, (opened, said)
        probes(1, app.NO_GRAPHICS, preload_helps=True)
        os.environ["LD_PRELOAD"] = "mine.so"
        said = io.StringIO()
        try:
            with contextlib.redirect_stderr(said):
                app.load_webview()
            raise AssertionError("no restart")
        except Restarted:
            pass
        assert os.environ["LD_PRELOAD"] == f"mine.so:{lib}" and "Anaconda/conda" in said.getvalue()
        assert app.load_webview() is sys.modules["webview"]      # the restarted launcher: no second restart
        probes(1, app.NO_GRAPHICS)      # still broken after the restart: the browser, no loop
        assert launch()[0] == [URL]
        os.environ.pop("LD_PRELOAD")
        probes(1, "qt.qpa.xcb: could not connect to display")
        opened, said, _ = launch()
        assert opened == [URL] and "Anaconda" not in said and "connect to display" in said, said
        probes(0, "")
        was = dict(os.environ)
        assert app.load_webview() is sys.modules["webview"]
        added = {k for k in os.environ if k not in was}
        assert added <= {"PYWEBVIEW_GUI", "QT_API"} and "LD_PRELOAD" not in os.environ, added
    finally:
        subprocess.run, os.execv, sys.platform, app.SYSTEM_LIBSTDCXX = real_run, real_execv, real_platform, real_lib
        os.environ.clear()
        os.environ.update(old_env)
        del sys.modules["webview"]
    assert app.main(show=close()) == 0 and port_free()
    print("ok   no graphics: restart with the system libstdc++, else the browser with the cause; healthy: no change")

    # (b) + (c) A server started by hand is used, never stopped. The leftover record names a live
    # process that is not a server: the pid was reused.
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    hand = by_hand()
    record = json.dumps({"pid": other.pid, "cmd": app.SERVE})
    (HOME / "server.json").write_text(record, encoding="utf-8")
    (HOME / "server.log").unlink()
    only = servers()
    assert app.main(show=close()) == 0
    assert app.main(show=lambda url, home, on_close, on_quit: on_quit(yes)) == 0
    assert servers() == only and len(only) == 1 and app.healthy(URL) and other.poll() is None
    assert not (HOME / "server.log").exists(), "a second server was started"
    hand.terminate()
    hand.wait(20)
    print("ok   a server started by hand is attached to and left running, a reused pid is not touched")

    # The port belongs to another program: say so, name the log, open no window.
    for _ in range(50):
        if not servers():       # Windows: the venv launcher's child goes a moment later
            break
        time.sleep(0.1)
    with socket.socket() as busy:
        if os.name != "nt":
            busy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        busy.bind(("127.0.0.1", PORT))
        busy.listen()
        said = []
        assert app.main(show=lambda *a: said.append("window"), error=said.append) == 1
    assert len(said) == 1 and "used by another program" in said[0] and str(HOME / "server.log") in said[0], said
    assert said[0] in (HOME / "launcher.log").read_text(encoding="utf-8"), "lost without a terminal"
    print("ok   a server that cannot start: the reason and the log path are shown")

    # An agent CLI outlives a server that is only told to stop: stop_server ends it too.
    child_pid = Path(tmp, "child.pid")
    cmd = [sys.executable, "-c", "import pathlib, subprocess, sys, time\n"
           "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
           "pathlib.Path(sys.argv[1]).write_text(str(c.pid)); time.sleep(300)", str(child_pid)]
    parent = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        if child_pid.exists() and child_pid.read_text():
            break
        time.sleep(0.1)
    agent = psutil.Process(int(child_pid.read_text()))
    (HOME / "server.json").write_text(json.dumps({"pid": parent.pid, "cmd": cmd}), encoding="utf-8")
    app.stop_server(HOME)
    assert parent.poll() is not None and not psutil.pid_exists(agent.pid), "the agent was left behind"
    print("ok   stopping the server also ends the agents under it")
finally:
    # Anything left alive would hold verify.py's pipe open and stall its report of the failure.
    for p in (psutil.Process().children(recursive=True) + [psutil.Process(pid) for pid in servers()]
              + ([agent] if agent else [])):
        try:
            p.kill()
            p.wait(10)
        except psutil.Error:
            pass

print("\nall checks passed")
