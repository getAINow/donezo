"""Skill library: one per computer, shared by every workspace, filled by the librarian.

    <root>/<name>/SKILL.md          frontmatter name + description (when to use), then the body
    <root>/<name>/source.json       version, saved_at, saved_by, sources, rationale
    <root>/<name>/versions/<n>/     every earlier SKILL.md + source.json
    <root>/.removed/<name>-<ts>/    removed skills, never deleted

Pure functions over a root folder (signal_mcp passes <DB_DIR>/library). Like board.py, this module
never imports session_orchestrator. Every function returns a dict; {"error": ...} on refusal.
"""

import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

NAME_MAX = 48
DESC_MAX = 400
BODY_MAX_LINES = 120
BODY_MAX_CHARS = 8000
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
HOME_RE = re.compile(r"(/home/|/Users/|[A-Za-z]:[\\/]Users[\\/])[^/\\\s]+[/\\]", re.I)
REMOVED = ".removed"
# shortcut: one lock per process; two orchestrators on the same DB_DIR could still race a version number.
_LOCK = threading.Lock()


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _write(path, text):
    """temp file + rename: a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def check_name(name):
    if not isinstance(name, str) or not NAME_RE.fullmatch(name) or len(name) > NAME_MAX:
        return (f"name must be lowercase letters, digits and hyphens, starting with a letter or digit, "
                f"at most {NAME_MAX} characters (got {name!r})")
    return ""


def check_skill(name, when_to_use, body, sources):
    err = check_name(name)
    if err:
        return err
    if not when_to_use.strip():
        return "when_to_use is required: one or two sentences saying when an agent should use this skill"
    if len(when_to_use) > DESC_MAX:
        return f"when_to_use is {len(when_to_use)} characters; the cap is {DESC_MAX}"
    if not body.strip():
        return "body is required"
    lines = len(body.strip("\n").splitlines())
    if lines > BODY_MAX_LINES or len(body) > BODY_MAX_CHARS:
        return (f"body is {lines} lines / {len(body)} characters; the cap is {BODY_MAX_LINES} lines and "
                f"{BODY_MAX_CHARS} characters. Shorten it")
    if not [s for s in sources if str(s).strip()]:
        return "sources is empty: name the agents, verified tasks or decisions this skill came from"
    m = HOME_RE.search(body + "\n" + when_to_use)
    if m:
        return (f"the text contains a personal folder path ({m.group(0)}…). Remove project details: "
                f"a library skill must hold in other projects")
    return ""


def _skill_text(name, when_to_use, body):
    desc = json.dumps(" ".join(when_to_use.split()), ensure_ascii=False)   # quoted: valid YAML whatever it holds
    return f"---\nname: {name}\ndescription: {desc}\n---\n\n{body.strip()}\n"


def _description(text):
    m = re.search(r"^description: (.*)$", text, re.M)
    if not m:
        return ""
    try:
        return json.loads(m.group(1))
    except ValueError:
        return m.group(1)


def _source(d):
    try:
        return json.loads((d / "source.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _put(d, text, src):
    _write(d / "SKILL.md", text)
    _write(d / "source.json", json.dumps(src, ensure_ascii=False, indent=2) + "\n")


def _save_locked(root, name, text, sources, rationale, saved_by):
    d = Path(root) / name
    old = _source(d) if (d / "SKILL.md").exists() else {}
    version = int(old.get("version") or 0) + 1
    if old:
        prev = d / "versions" / str(version - 1)
        _put(prev, (d / "SKILL.md").read_text(encoding="utf-8"), old)
    src = {"version": version, "saved_at": _now(), "saved_by": saved_by,
           "sources": [str(s).strip() for s in sources if str(s).strip()], "rationale": rationale}
    _put(d, text, src)
    return {"name": name, "version": version}


def save(root, name, when_to_use, body, sources, rationale="", saved_by=""):
    """Create the skill (version 1) or a new version; the previous one moves to versions/<n>."""
    err = check_skill(name, when_to_use, body, sources)
    if err:
        return {"error": err}
    with _LOCK:
        return _save_locked(root, name, _skill_text(name, when_to_use, body), sources, rationale, saved_by)


def list_skills(root):
    out = []
    root = Path(root)
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        f = d / "SKILL.md"
        if d.name.startswith(".") or not f.is_file():
            continue
        src = _source(d)
        out.append({"name": d.name, "version": src.get("version", 0),
                    "when_to_use": _description(f.read_text(encoding="utf-8")),
                    "saved_at": src.get("saved_at", ""), "saved_by": src.get("saved_by", "")})
    return out


def read(root, name, version=0):
    err = check_name(name)
    if err:
        return {"error": err}
    d = Path(root) / name
    cur = _source(d)
    if not (d / "SKILL.md").is_file():
        return {"error": f"no skill named {name!r} in the library"}
    if version and version != cur.get("version"):
        d = d / "versions" / str(int(version))
        if not (d / "SKILL.md").is_file():
            return {"error": f"skill {name!r} has no version {version} (current: {cur.get('version')})"}
    return {"name": name, "text": (d / "SKILL.md").read_text(encoding="utf-8"), "source": _source(d),
            "current": cur.get("version")}


def remove(root, name):
    """Move the skill (with its versions) to .removed/<name>-<UTC time>; nothing is deleted."""
    err = check_name(name)
    if err:
        return {"error": err}
    with _LOCK:
        d = Path(root) / name
        if not (d / "SKILL.md").is_file():
            return {"error": f"no skill named {name!r} in the library"}
        base = Path(root) / REMOVED / f"{name}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
        dest, n = base, 1
        while dest.exists():
            n += 1
            dest = base.with_name(f"{base.name}-{n}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(d, dest)
        return {"name": name, "removed_to": str(dest)}


def _latest_removed(root, name):
    pat = re.compile(re.escape(name) + r"-(\d{8}T\d{6}Z)(?:-(\d+))?")
    found = []
    for d in (Path(root) / REMOVED).glob(f"{name}-*"):
        m = pat.fullmatch(d.name)
        if m:
            found.append(((m.group(1), int(m.group(2) or 1)), d))
    return max(found)[1] if found else None


def list_removed(root):
    """What restore() can bring back: the latest removal of every name that is not in the library now."""
    pat = re.compile(r"(.+)-(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z(?:-\d+)?")
    out = {}
    for d in (Path(root) / REMOVED).glob("*"):
        m = pat.fullmatch(d.name)
        if m and not (Path(root) / m[1] / "SKILL.md").is_file():
            out[m[1]] = max(out.get(m[1], ""), "{}-{}-{}T{}:{}:{}Z".format(*m.groups()[1:]))
    return [{"name": n, "removed_at": out[n]} for n in sorted(out)]


def restore(root, name, version=0, saved_by=""):
    """A removed skill comes back (its latest removal). version N: that old version becomes the
    current one under a NEW version number, so nothing is overwritten."""
    err = check_name(name)
    if err:
        return {"error": err}
    with _LOCK:
        d = Path(root) / name
        brought_back = False
        if not (d / "SKILL.md").is_file():
            gone = _latest_removed(root, name)
            if not gone:
                return {"error": f"no skill named {name!r} in the library or among the removed ones"}
            if d.exists():
                return {"error": f"folder {d} is in the way (no SKILL.md in it); move it aside first"}
            os.replace(gone, d)
            brought_back = True
        cur = _source(d)
        if not version or version == cur.get("version"):
            if brought_back:
                return {"name": name, "version": cur.get("version"), "restored": "removed skill"}
            return {"error": f"{name!r} is already in the library at version {cur.get('version')}; "
                             f"give the version to bring back"}
        old = d / "versions" / str(int(version))
        if not (old / "SKILL.md").is_file():
            return {"error": f"skill {name!r} has no version {version} (current: {cur.get('version')})"}
        src = _source(old)
        res = _save_locked(root, name, (old / "SKILL.md").read_text(encoding="utf-8"), src.get("sources") or [],
                           f"restored version {version}", saved_by)
        return {**res, "restored": f"version {version}"}


# ─── Taken skills inside an agent's playbook ────────────────────────────────────────────────
# The playbook is read on every message, so a taken skill lives in it, not in a separate skill file
# the CLI loads only when it judges it fits. One section at the end, one marked block per skill.

SECTION = "## Library skills"
_SECTION_RE = re.compile(r"^## Library skills\n", re.M)


def _block_re(name):
    n = re.escape(name)
    return re.compile(rf"<!-- library:{n} v\d+ -->\n.*?<!-- /library:{n} -->(?:\n|$)", re.S)


def block(name, version, text):
    """The block for SKILL.md text from read(): marker, heading, when to use, body."""
    body = text.split("\n---\n", 1)[1].strip() if text.startswith("---\n") else text.strip()
    return (f"<!-- library:{name} v{version} -->\n### {name}\nWhen to use: {_description(text)}\n"
            f"{body}\n<!-- /library:{name} -->\n")


def split_section(playbook):
    """(everything before the Library skills section, the section to the end of the file)."""
    m = _SECTION_RE.search(playbook)
    return (playbook, "") if not m else (playbook[:m.start()], playbook[m.start():])


def with_block(playbook, name, blk):
    """The playbook with this skill's block: replaced where it is, else appended to the section
    (created at the end). The rest of the text is untouched."""
    m = _block_re(name).search(playbook)
    if m:
        return playbook[:m.start()] + blk + playbook[m.end():]
    if _SECTION_RE.search(playbook):
        # shortcut: a new block goes at the end of the file, assuming the section is last (take keeps it there).
        return playbook.rstrip("\n") + "\n\n" + blk
    return playbook.rstrip("\n") + f"\n\n{SECTION}\n\n" + blk


def without_block(playbook, name):
    """The playbook without this skill's block; the heading goes too when nothing is left under it."""
    m = _block_re(name).search(playbook)
    if not m:
        return playbook
    rest = playbook[m.end():]
    if rest.strip():
        out = playbook[:m.start()] + rest.removeprefix("\n")   # the blank line that separated it
    else:
        out = playbook[:m.start()].rstrip("\n") + "\n"
    head, sec = split_section(out)
    if sec and not sec[len(SECTION):].strip():
        return head.rstrip("\n") + "\n"
    return out
