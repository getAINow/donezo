#!/usr/bin/env python3
"""Guard: the one-line installers (install.sh, install.ps1) do what the guide promises, twice in a row.

Runs the real script for this system, the way the guide does (install.sh through a pipe), with its own
home folder and a PATH that holds only what a case allows. The code comes from a throwaway clone of this
checkout whose requirement files name two tiny wheels made here, and pip is told to stay offline: the
environment, pip and --install-shortcut are real, nothing is downloaded.

    python3 check_install.py
"""
import atexit
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

HERE = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
TMP = Path(os.path.realpath(tempfile.mkdtemp()))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
WHEELS, SRC = TMP / "wheels", TMP / "src"
VENV_PYTHON = Path(".venv", "Scripts", "python.exe") if WINDOWS else Path(".venv", "bin", "python")
GIT_NAME = ["-c", "user.name=check", "-c", "user.email=check@localhost", "-c", "commit.gpgsign=false"]
CLEAN = {k: v for k, v in os.environ.items() if not k.startswith(("DONEZO_", "GIT_", "PIP_", "PYTHON"))}
IS_CONDA = "import os, sys; print(os.path.isdir(os.path.join(sys.base_prefix, 'conda-meta')))"


def git(folder, *args):
    return subprocess.run(["git", *GIT_NAME, "-C", str(folder), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8", env=CLEAN).stdout.strip()


def real_python():
    """A Python the installer should accept: 3.10+, not conda, able to make an environment."""
    test = "import ensurepip, os, sys; sys.exit(sys.version_info < (3, 10) or " \
           "os.path.isdir(os.path.join(sys.base_prefix, 'conda-meta')))"
    for exe in (getattr(sys, "_base_executable", sys.executable), "/usr/bin/python3", "/usr/local/bin/python3",
                "/opt/homebrew/bin/python3"):
        if os.path.exists(exe) and not subprocess.run([exe, "-c", test], capture_output=True, env=CLEAN).returncode:
            return exe
    sys.exit("this check needs a Python 3.10+ with venv that is not Anaconda's")


def make_wheel(name, **modules):
    info = f"{name}-1.0.dist-info"
    files = {f"{m}.py": text for m, text in modules.items()}
    files[f"{info}/METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n"
    files[f"{info}/WHEEL"] = "Wheel-Version: 1.0\nGenerator: check\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    files[f"{info}/RECORD"] = "".join(f"{f},,\n" for f in [*files, f"{info}/RECORD"])
    WHEELS.mkdir(exist_ok=True)
    with zipfile.ZipFile(WHEELS / f"{name}-1.0-py3-none-any.whl", "w") as z:
        for path, text in files.items():
            z.writestr(path, text)


def make_source():
    subprocess.run(["git", "clone", "-q", str(HERE), str(SRC)], check=True, env=CLEAN, stderr=subprocess.DEVNULL)
    for f in HERE.glob("*.py"):     # what is being edited now, not only what is committed
        shutil.copy(f, SRC / f.name)
    # What --install-shortcut imports besides the standard library.
    make_wheel("donezo_check_server", httpx="", psutil="")
    make_wheel("donezo_check_window", donezo_check_window="")
    (SRC / "requirements.txt").write_text("donezo-check-server\n")
    (SRC / "requirements-desktop.txt").write_text("donezo-check-window\n")
    git(SRC, "add", "-A")
    git(SRC, "commit", "-qm", "offline requirements")


class Case:
    """One throwaway computer: a home folder and a PATH."""

    def __init__(self, name):
        self.root = TMP / name
        self.home = self.root / "home dir"      # a space, as in many Windows user names
        self.bin = self.root / "bin"
        self.dir = self.home / "donezo"
        self.temp = self.root / "tmp"
        for d in (self.home, self.bin, self.temp):
            d.mkdir(parents=True)
        self.path = [self.bin]
        self.source = SRC
        self.extra = {}

    def env(self):
        return {**CLEAN, "HOME": str(self.home), "USERPROFILE": str(self.home),
                "XDG_DATA_HOME": str(self.home / "share"), "XDG_CONFIG_HOME": str(self.home / "config"),
                "APPDATA": str(self.home / "Roaming"), "LOCALAPPDATA": str(self.home / "Local"),
                "TMPDIR": str(self.temp), "TEMP": str(self.temp), "TMP": str(self.temp),
                "PATH": os.pathsep.join(map(str, self.path)), "DONEZO_REPO": str(self.source),
                "DONEZO_DIR": str(self.dir), "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": WHEELS.as_uri(),
                "PIP_CONFIG_FILE": os.devnull,
                # A user who can commit: else git refuses a merge for want of a name, hiding a wrong pull.
                **{f"GIT_{who}_{what}": "check@localhost" for who in ("AUTHOR", "COMMITTER")
                   for what in ("NAME", "EMAIL")}, **self.extra}

    def files(self):
        """The user's files with their bytes, without what git, pip and Python keep for themselves."""
        return {p.relative_to(self.home).as_posix(): p.read_bytes() for p in self.home.rglob("*")
                if p.is_file() and not {".git", ".venv", "__pycache__"} & set(p.parts)}

    def finish(self, r, code):
        said = r.stdout + r.stderr
        assert r.returncode == code, f"exit code {r.returncode}, expected {code}:\n{said}"
        assert not list(self.temp.glob("tmp.*")) + list(self.temp.glob("donezo-*")), "left its temporary folder"
        return said

    def venv_is_real(self):
        out = subprocess.run([str(self.dir / VENV_PYTHON), "-c", IS_CONDA], check=True, capture_output=True,
                             text=True, env=CLEAN).stdout.strip()
        assert out == "False", "the environment was made with the conda Python"

    def update_twice(self, run):
        """After a first install: a second run brings the new code and keeps the user's own changes."""
        upstream = self.root / "upstream"
        (self.dir / "notes.txt").write_text("mine")
        with open(self.dir / "readme.md", "a", encoding="utf-8") as f:
            f.write("my own line\n")
        (self.dir / ".venv" / "kept").touch()
        before = self.files()
        (upstream / "new.txt").write_text("new")
        git(upstream, "add", "-A")
        git(upstream, "commit", "-qm", "new")
        run()
        after = self.files()
        assert after.pop("donezo/new.txt") == b"new" and after == before, set(after) ^ set(before)
        assert (self.dir / ".venv" / "kept").exists(), "the environment was made again for no reason"

        git(self.dir, "commit", "-qam", "my own commit")
        mine = git(self.dir, "rev-parse", "HEAD")
        (upstream / "new.txt").write_text("newer")
        git(upstream, "commit", "-qam", "newer")
        said = run()
        assert "could not be updated" in said and "Going on with the code" in said, said
        assert git(self.dir, "rev-parse", "HEAD") == mine and not git(self.dir, "stash", "list")


# ── Linux and macOS ──────────────────────────────────────────────────────────

def shim(folder, name, body):
    folder.mkdir(exist_ok=True)
    (folder / name).unlink(missing_ok=True)
    (folder / name).write_text(f"#!/bin/sh\n{body}\n")
    (folder / name).chmod(0o755)


class ShCase(Case):
    def __init__(self, name, python=True, git=True):
        super().__init__(name)
        for tool in ("uname", "id", "mktemp", "rm", "ls", "sed") + (("git",) if git else ()):
            (self.bin / tool).symlink_to(shutil.which(tool, path="/usr/bin:/bin") or shutil.which(tool))
        if python:
            shim(self.bin, "python3", f'exec {shlex.quote(PYTHON)} "$@"')

    def run(self, code=0, script=None):
        text = script if script is not None else (HERE / "install.sh").read_bytes()
        r = subprocess.run(["/bin/sh"], input=text, capture_output=True, env=self.env(), cwd=self.root, timeout=120)
        r.stdout, r.stderr = r.stdout.decode(), r.stderr.decode()
        return self.finish(r, code)

    def conda(self):
        """A Python that says it is conda's, first on PATH."""
        shim(self.root / "conda", "python3", f'''[ "$1" = -c ] || {{ : > {shlex.quote(str(self.root / "conda-used"))}; }}
exec {shlex.quote(PYTHON)} -c "import sys
sys.prefix = sys.base_prefix = {str(self.root / 'conda')!r}
$2"''')
        (self.root / "conda" / "conda-meta").mkdir()
        self.path.insert(0, self.root / "conda")


def sh_install_and_update():
    c = ShCase("update")
    c.source = c.root / "upstream"
    subprocess.run(["git", "clone", "-q", str(SRC), str(c.source)], check=True, env=CLEAN)
    said = c.run()
    c.venv_is_real()
    python, app = str(c.dir / VENV_PYTHON), str(c.dir / "donezo_app.py")
    command = c.home / ".local" / "bin" / "donezo"
    # Written by --install-shortcut, and it names the Python that ran it.
    last = command.read_text().splitlines()[-1]
    assert shlex.split(last) == ["exec", python, app, "$@"], last
    assert str(c.bin) in command.read_text(), "the PATH of the installing shell is not kept"
    if sys.platform.startswith("linux"):
        assert (c.home / "share" / "applications" / "donezo.desktop").is_file()
    subprocess.run([python, "-c", "import donezo_check_window, httpx"], check=True, env=CLEAN)
    for words in ("Open it:", "or type: donezo", "Update it:", "--remove-shortcut", "https://code.claude.com/docs"):
        assert words in said, (words, said)
    shim(c.bin, "claude", "exit 1")
    assert "Claude Code" not in c.run()
    c.update_twice(c.run)
    return "fresh install, then updates: own changes kept, a diverged copy is used as it is"


def sh_server_only():
    c = ShCase("server")
    c.dir.mkdir()       # an empty folder is fine
    c.extra = {"DONEZO_NO_DESKTOP": "1"}
    said = c.run()
    assert "session_orchestrator.py\" serve" in said and "shortcut" not in said, said
    assert all(f.startswith("donezo/") for f in c.files()), "wrote outside its folder"
    r = subprocess.run([str(c.dir / VENV_PYTHON), "-c", "import donezo_check_window"], capture_output=True)
    assert r.returncode, "the desktop packages were installed"
    # The window's packages cannot be had: the rest is still installed.
    c.extra = {}
    (c.dir / "requirements-desktop.txt").write_text("no-such-package-here\n")
    said = c.run()
    assert "will open in your browser" in said and "Open it:" in said, said
    assert (c.home / ".local" / "bin" / "donezo").is_file()
    # The server's own packages cannot: that is a failure, and the step is named.
    (c.dir / "requirements.txt").write_text("no-such-package-here\n")
    assert "This step failed: installing the Python packages" in c.run(1)
    return "server only, no window packages (browser instead), and a named step on failure"


def sh_other_folder():
    c = ShCase("other")
    c.dir.mkdir()
    (c.dir / "thesis.txt").write_text("precious")
    before = c.files()
    assert "is not Donezo" in c.run(1) and c.files() == before and os.listdir(c.dir) == ["thesis.txt"]
    return "a folder that is something else is refused and untouched"


def sh_conda():
    c = ShCase("conda")
    c.conda()
    c.extra = {"DONEZO_NO_DESKTOP": "1"}
    c.run()
    c.venv_is_real()
    assert not (c.root / "conda-used").exists(), "the conda Python was used"
    only = ShCase("only-conda", python=False)
    only.conda()
    shim(only.bin, "apt-get", "")
    said = only.run(1)
    assert "sudo apt install python3 python3-venv" in said and "Anaconda" in said and not only.files(), said
    return "a conda Python first on PATH is skipped for a real one, and is not enough alone"


def sh_missing():
    def want(name, command, system="Linux", manager=None, python=None, git=False):
        c = ShCase(f"missing-{name}", python=python == "ok", git=git)
        shim(c.bin, "uname", f"echo {system}")
        if manager:
            shim(c.bin, manager, "echo ran a package manager; exit 9")
        if python == "no venv":
            shim(c.bin, "python3", f'[ "$1" != -m ] || exit 1; exec {shlex.quote(PYTHON)} "$@"')
        if python == "old":
            shim(c.bin, "python3", "echo old")
        said = c.run(1)
        assert command in said and "then run this installer again" in said, (name, said)
        assert "ran a package manager" not in said and not c.files(), (name, said)

    want("git", "sudo apt install git\n", manager="apt-get", python="ok")
    want("venv", "sudo apt install python3-venv\n", manager="apt-get", python="no venv", git=True)
    want("both", "sudo apt install python3 python3-venv git\n", manager="apt-get")
    want("old", "https://www.python.org/downloads/", manager="apt-get", python="old", git=True)
    want("dnf", "sudo dnf install python3 git\n", manager="dnf")
    want("dnf-old", "sudo dnf install python3.12\n", manager="dnf", python="old", git=True)
    want("pacman", "sudo pacman -S python git\n", manager="pacman")
    want("zypper", "sudo zypper install python3 git\n", manager="zypper")
    want("unknown", "your system's package manager")
    want("brew", "brew install python@3.12 git\n", system="Darwin", manager="brew")
    want("no-brew", "xcode-select --install\n", system="Darwin")
    return "missing git, Python or venv: stops with this system's command and runs none itself"


def sh_root():
    c = ShCase("root")
    shim(c.bin, "id", "echo 0")
    assert "Do not run this as root" in c.run(1) and not c.files()
    return "root is refused"


def sh_truncated():
    c = ShCase("cut")
    text = (HERE / "install.sh").read_bytes()
    call = text.rindex(b"\nmain ") + 1
    cuts = [m.end() for m in re.finditer(rb"\n", text[:call])] + list(range(call - 40, call + 4))
    for cut in cuts:
        r = subprocess.run(["/bin/sh"], input=text[:cut], capture_output=True, env=c.env(), cwd=c.root, timeout=20)
        assert b"Looking" not in r.stdout and not r.stdout, (cut, r)
    assert not c.files() and not os.listdir(c.home) and not os.listdir(c.temp)
    return f"cut off at {len(cuts)} places: nothing runs"


def sh_lint():
    script = str(HERE / "install.sh")
    done = []
    for cmd in (["sh", "-n"], ["dash", "-n"], ["shellcheck", "-s", "sh"]):
        if shutil.which(cmd[0]):
            r = subprocess.run([*cmd, script], capture_output=True, text=True)
            assert not r.returncode and not r.stderr, r.stdout + r.stderr
            done.append(cmd[0])
    return f"install.sh is clean for {', '.join(done)}"


# ── Windows ──────────────────────────────────────────────────────────────────

RUNNING = threading.local()     # this thread's Windows case, for the report of its failure


class PsCase(Case):
    def __init__(self, name, python=True, git=True):
        super().__init__(name)
        system = Path(os.environ["SystemRoot"], "System32")
        self.path = ([Path(PYTHON).parent] if python else []) + ([Path(shutil.which("git")).parent] if git else []) \
            + [system, system / "WindowsPowerShell" / "v1.0"]
        self.said = ""
        RUNNING.case = self

    def env(self):
        # Not ProgramFiles: Windows puts the real one back in every new process.
        return {"DONEZO_PROGRAMFILES": str(self.root / "no programs"), **super().env()}

    def where(self):
        env = self.env()
        return "\n".join(f"{k}={env.get(k)}" for k in
                         ("PATH", "DONEZO_PROGRAMFILES", "LOCALAPPDATA", "APPDATA", "USERPROFILE", "DONEZO_DIR"))

    def hides(self, *programs):
        """Fail here, with the reason, if PowerShell can still find what this case says is missing."""
        env = self.env()
        assert len({k.upper() for k in env}) == len(env), f"set twice, in other letters: {sorted(env)}"
        look = "; ".join(f"Get-Command {p} -All -ErrorAction SilentlyContinue | ForEach-Object {{ $_.Path }}"
                         for p in programs)
        # The folders install.ps1 looks in besides the PATH.
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            f"$env:DONEZO_PROGRAMFILES; $env:LOCALAPPDATA; {look}"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60, env=env, cwd=self.root,
                           stdin=subprocess.DEVNULL)
        want = [str(self.root / "no programs"), str(self.home / "Local")]
        assert r.stdout.split("\n")[:-1] == want and not Path(want[0]).exists(), \
            f"{programs} not hidden, expected {want} and no program, got:\n{r.stdout}{r.stderr}"

    def run(self, code=0, script=None):
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
        if script is None:
            cmd += ["-File", str(HERE / "install.ps1")]
        else:       # as "irm | iex" does it
            (self.root / "piped.txt").write_text(script)
            cmd += ["-Command", "Get-Content -Raw $env:CHECK_SCRIPT | Invoke-Expression; 'still open'"]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
                           env={**self.env(), "CHECK_SCRIPT": str(self.root / "piped.txt")}, cwd=self.root,
                           stdin=subprocess.DEVNULL)
        self.said = r.stdout + r.stderr
        return self.finish(r, code)


def ps_install_and_update():
    c = PsCase("update")
    c.source = c.root / "upstream"
    subprocess.run(["git", "clone", "-q", str(SRC), str(c.source)], check=True, env=CLEAN)
    said = c.run()
    c.venv_is_real()
    command = (c.home / "Local" / "Microsoft" / "WindowsApps" / "donezo.cmd").read_text(encoding="utf-8")
    assert str(c.dir / VENV_PYTHON) in command and str(c.dir / "donezo_app.py") in command, command
    link = c.home / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Donezo.lnk"
    assert link.is_file(), f"no {link}"
    assert "Open it:" in said and "https://code.claude.com/docs" in said, said
    text = (HERE / "install.ps1").read_text(encoding="ascii")
    assert "still open" in c.run(script=text), "it closed the user's window"
    c.update_twice(c.run)
    return "fresh install, again through Invoke-Expression, then updates: own changes kept"


def ps_other_folder():
    c = PsCase("other")
    c.dir.mkdir()
    (c.dir / "thesis.txt").write_text("precious")
    said = c.run(1)
    assert "is not Donezo" in said and os.listdir(c.dir) == ["thesis.txt"], f"folder: {os.listdir(c.dir)}"
    return "another folder is refused untouched"


def ps_missing(program, words, hidden, **has):
    c = PsCase(f"missing-{program}", **has)
    c.hides(*hidden)
    said = c.run(1)
    assert words in said and not c.dir.exists(), f"expected {words!r}, folder made: {c.dir.exists()}"
    return f"missing {program} stops with the winget command"


def ps_missing_git():
    return ps_missing("git", "winget install Git.Git", ["git"], git=False)


def ps_missing_python():
    return ps_missing("python", "winget install Python.Python.3.12", ["python", "python3", "py"], python=False)


def ps_conda():
    c = PsCase("conda")
    base, fake = Path(PYTHON).parent, c.root / "conda"
    shutil.copytree(base / "Lib", fake / "Lib", ignore=shutil.ignore_patterns(
        "site-packages", "test", "tests", "idlelib", "tkinter", "ensurepip", "__pycache__"))
    for f in [*base.glob("*.dll"), base / "python.exe"]:
        shutil.copy(f, fake / f.name)
    # install.ps1 tries every python3.exe before any python.exe: without this one the real Python, which
    # may have both, is taken before the stand-in is even looked at.
    shutil.copy(base / "python.exe", fake / "python3.exe")
    (fake / "conda-meta").mkdir()
    r = subprocess.run([str(fake / "python.exe"), "-E", "-c", IS_CONDA], capture_output=True, text=True,
                       errors="replace")
    assert r.stdout.strip() == "True", \
        f"the stand-in {fake} does not look like conda: exit {r.returncode}\n{r.stdout}{r.stderr}"
    c.path.insert(0, fake)
    c.extra = {"DONEZO_NO_DESKTOP": "1"}
    c.hides("py")       # the launcher's list is tried before the PATH: the stand-in would not be reached
    c.run()
    cfg = c.dir / ".venv" / "pyvenv.cfg"
    made = cfg.read_text(encoding="utf-8") if cfg.exists() else "no pyvenv.cfg"
    assert cfg.exists() and str(fake) not in made, f"stand-in {fake}\n{made}"
    c.venv_is_real()
    return "a conda Python first on PATH is skipped for a real one"


def ps_truncated():
    c = PsCase("cut")
    text = (HERE / "install.ps1").read_text(encoding="ascii")
    for part in (0.3, 0.6, 0.9):
        said = c.run(script=text[:int(len(text) * part)])
        assert "Looking" not in said, f"cut at {part}"
    assert not c.dir.exists(), f"made {c.dir}"
    return "cut off half way: nothing runs"


def outcome(case):
    """(True, what the case proved), or (False, a report of its failure)."""
    RUNNING.case = None
    try:
        return True, case()
    except (Exception, SystemExit) as e:    # every case is reported, not only the first to fail
        at = " > ".join(str(f.lineno) for f in traceback.extract_tb(e.__traceback__)
                        if f.filename == case.__code__.co_filename)
        said = [f"FAIL {case.__name__} at check_install.py line {at}", f"{type(e).__name__}: {e}"]
        for name in ("stdout", "stderr"):   # of a program that failed or ran out of time
            out = getattr(e, name, None)
            if out:
                said.append(f"its {name}: {out.decode(errors='replace') if isinstance(out, bytes) else out}")
        c = RUNNING.case
        if c:
            if c.said and c.said not in str(e):
                said.append(f"last installer run:\n{c.said}")
            said.append(c.where())
        said = "\n".join(said).splitlines()
        if len(said) > 45:      # six of these fit in the 300 lines verify.py prints
            said[5:-39] = [f"... {len(said) - 44} lines left out ..."]
        return False, "\n".join(said)


# A folder taken straight from Windows would be one the check cannot empty.
assert (HERE / "install.ps1").read_text(encoding="ascii").count("$env:ProgramFiles") == 1, \
    "install.ps1: use $programs, which DONEZO_PROGRAMFILES can move, not $env:ProgramFiles"
PYTHON = real_python()
make_source()
if WINDOWS:
    print("skip install.sh: not for Windows")
    cases = [ps_install_and_update, ps_other_folder, ps_missing_git, ps_missing_python, ps_conda, ps_truncated]
else:
    print("skip install.ps1: needs Windows")
    cases = [sh_lint, sh_install_and_update, sh_server_only, sh_other_folder, sh_conda, sh_missing, sh_root,
             sh_truncated]
with ThreadPoolExecutor(4) as pool:     # they mostly wait for venv and pip
    failed = []
    for case, result in [(case, pool.submit(outcome, case)) for case in cases]:
        ok, said = result.result()
        print(f"ok   {said}" if ok else said, flush=True)
        if not ok:
            failed.append(case.__name__)
if failed:
    sys.exit(f"failed: {', '.join(failed)}")
print("\nall checks passed")
