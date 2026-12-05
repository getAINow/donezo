#!/usr/bin/env python3
"""Guards for the skill library and the surveyor role.

Runs the real MCP tools (signal_mcp.library_*), the real /api/sessions/spawn route and the real store
against a throwaway database and library folder; the CLI is a dry run, nothing is started. What can
go wrong quietly:
  - someone other than the surveyor writing the library, or the surveyor writing it in a turn that
    another agent or the system started (only the user approves, in the surveyor's terminal);
  - a save overwriting the previous version, or a remove deleting a skill for good;
  - a name escaping the library folder, a body over the cap, a personal path in a shared skill;
  - the library differing between workspaces;
  - a surveyor forgetting it is one after a restart.

    python3 check_library.py
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

TMP = Path(tempfile.mkdtemp(prefix="check_library_"))
BIN = TMP / "bin"
BIN.mkdir()
EXE = ".exe" if os.name == "nt" else ""
for name in ("claude", "agy"):
    f = BIN / (name + EXE)
    f.write_bytes(b"")
    f.chmod(0o755)
os.environ.update({
    "ORCH_DB": "check_library", "ORCH_WORKSPACES_ROOT": str(TMP / "ws"), "ORCH_DRY_RUN": "1",
    "CLAUDE_BIN": str(BIN / ("claude" + EXE)), "ORCH_AGY_BIN": str(BIN / ("agy" + EXE)),
    "GIT_CONFIG_GLOBAL": str(TMP / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
})
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import session_orchestrator as so   # noqa: E402
import signal_mcp                   # noqa: E402
import team                         # noqa: E402
import library                      # noqa: E402

fails = []


def check(name, ok, detail=""):
    if not ok:
        fails.append(f"{name}: {detail}")
    print(("FAIL " if not ok else "ok   ") + name + (f" — {detail}" if not ok else ""))


so.DB_DIR = TMP / "db"
assert Path.home() / ".session_orch_db" not in [so.DB_DIR, *so.DB_DIR.parents], so.DB_DIR
so.init_db()
signal_mcp._INPROC = True
LIB = so.DB_DIR / "library"

WS1 = so.create_workspace("one")["id"]
WS2 = so.create_workspace("two")["id"]
PROJ = TMP / "proj"
PROJ.mkdir()
so.register_session("agent-1", "builder", cwd=str(PROJ), workspace_id=WS1)
so.set_session_template("agent-1", "agent")
so.register_session("dir-2", "lead", cwd=str(PROJ), workspace_id=WS2)
so.set_session_template("dir-2", "director")
so.register_session("sub-1", "lead-sub-feature", cwd=str(PROJ), workspace_id=WS2)
team._set_team("sub-1", "dir-2", "subagent")
SURV = {}     # filled by case_a: the surveyor made through /api/sessions/spawn

BODY = "1. Reproduce first.\n2. Fix the root cause once.\n3. Prove it on the real interface."


def user_turn(sid):
    """The surveyor's terminal is open and the user typed this turn (no signal started it)."""
    so._WRITERS[sid] = so.terminal_writer(None, True)


def signal_turn(sid):
    user_turn(sid)
    so._WRITERS[sid]["sig"] = {"id": 1, "to_session": sid}


def tree():
    return sorted(str(p.relative_to(LIB)) for p in LIB.rglob("*")) if LIB.exists() else []


async def save(role, name="debug-loop", when="When a bug comes back after a fix.", body=BODY,
               sources=("agent builder: decision 3",), rationale="holds anywhere"):
    return await signal_mcp.library_save(from_role=role, name=name, when_to_use=when, body=body,
                                         sources=list(sources), rationale=rationale)


async def case_a():
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=so.build_app()),
                                 base_url="http://test") as c:
        r = await c.get("/api/skills/templates")
        check("a) /api/skills/templates offers the surveyor role",
              "surveyor" in [t["name"] for t in r.json()], r.text[:300])
        r = await c.post("/api/sessions/spawn", json={"name": "scout-1", "template": "surveyor", "cwd": str(PROJ),
                                             "workspace_id": WS1})
    s = r.json()
    SURV.update(id=s.get("id"), name="scout-1")
    pb = PROJ / ".claude" / "skills" / "scout-1" / "SKILL.md"
    text = pb.read_text(encoding="utf-8") if pb.exists() else ""
    check("a) spawn with template=surveyor installs the surveyor playbook with the name filled in",
          r.status_code == 200 and "# scout-1 — surveyor" in text and "<ROLE_NAME>" not in text
          and (PROJ / ".agents" / "skills" / "scout-1" / "SKILL.md").exists(), r.text[:300])
    check("a) the session records its template", so.get_session(s.get("id"))["template"] == "surveyor",
          str(so.get_session(s.get("id"))))
    r = await signal_mcp.library_list(from_role="scout-1")
    check("a) an empty library says so in a sentence", r == "The skill library is empty.", r)


async def case_b():
    sid = SURV["id"]
    user_turn(sid)
    r = await save("scout-1")
    d = LIB / "debug-loop"
    src = json.loads((d / "source.json").read_text(encoding="utf-8")) if (d / "source.json").exists() else {}
    skill = (d / "SKILL.md").read_text(encoding="utf-8") if (d / "SKILL.md").exists() else ""
    check("b) a save in a user-typed turn writes SKILL.md and source.json at version 1",
          "version 1" in r and skill.startswith("---\nname: debug-loop\n")
          and 'description: "When a bug comes back after a fix."' in skill and BODY in skill
          and src.get("version") == 1 and src.get("sources") == ["agent builder: decision 3"]
          and src.get("saved_at", "").endswith("Z") and "scout-1" in src.get("saved_by", "")
          and WS1 in src.get("saved_by", "") and src.get("rationale") == "holds anywhere", f"{r} {src}")
    r = await save("scout-1", body=BODY + "\n4. Add a test.", sources=["verified task st_1"])
    src = json.loads((d / "source.json").read_text(encoding="utf-8"))
    check("b) a second save is version 2 and versions/1 keeps the first",
          "version 2" in r and src["version"] == 2 and (d / "versions" / "1" / "SKILL.md").exists()
          and "4. Add a test." not in (d / "versions" / "1" / "SKILL.md").read_text(encoding="utf-8")
          and json.loads((d / "versions" / "1" / "source.json").read_text(encoding="utf-8"))["version"] == 1, r)
    r = await signal_mcp.library_read(from_role="scout-1", name="debug-loop", version=1)
    check("b) library_read of version 1 returns the first text and its sources",
          BODY in r and "4. Add a test." not in r and "agent builder: decision 3" in r, r)
    r = await signal_mcp.library_read(from_role="scout-1", name="debug-loop")
    check("b) library_read of the current version returns version 2", "4. Add a test." in r and "verified task st_1" in r, r)


async def case_c():
    r = await signal_mcp.library_restore(from_role="scout-1", name="debug-loop", version=1)
    cur = await signal_mcp.library_read(from_role="scout-1", name="debug-loop")
    check("c) restoring version 1 makes it current as version 3, version 2 kept",
          "current version 3" in r and "4. Add a test." not in cur
          and (LIB / "debug-loop" / "versions" / "2" / "SKILL.md").exists(), f"{r} {cur[:200]}")
    r = await signal_mcp.library_remove(from_role="scout-1", name="debug-loop")
    lst = await signal_mcp.library_list(from_role="scout-1")
    gone = list((LIB / ".removed").glob("debug-loop-*"))
    check("c) remove takes it out of the list and keeps it under .removed",
          r.startswith("Removed") and "debug-loop" not in lst and len(gone) == 1
          and (gone[0] / "SKILL.md").exists() and (gone[0] / "versions" / "2").exists(), f"{r} {lst} {gone}")
    r = await signal_mcp.library_restore(from_role="scout-1", name="debug-loop")
    lst = await signal_mcp.library_list(from_role="scout-1")
    check("c) restore brings the removed skill back with its versions",
          r.startswith("Restored") and '"debug-loop"' in lst and '"version": 3' in lst
          and (LIB / "debug-loop" / "versions" / "2").exists(), f"{r} {lst}")


async def case_d():
    before = tree()
    sid = SURV["id"]
    refused = {}
    user_turn("agent-1")
    user_turn("dir-2")
    user_turn("sub-1")
    refused["agent"] = await save("builder", name="other")
    refused["director"] = await save("lead", name="other")
    refused["team session"] = await save("lead-sub-feature", name="other")
    refused["agent remove"] = await signal_mcp.library_remove(from_role="builder", name="debug-loop")
    refused["director restore"] = await signal_mcp.library_restore(from_role="lead", name="debug-loop", version=1)
    signal_turn(sid)
    refused["signal-started terminal turn"] = await save("scout-1", name="other")
    refused["signal-started remove"] = await signal_mcp.library_remove(from_role="scout-1", name="debug-loop")
    refused["signal-started restore"] = await signal_mcp.library_restore(from_role="scout-1", name="debug-loop", version=1)
    so._WRITERS[sid] = {"kind": "run"}
    refused["background run"] = await save("scout-1", name="other")
    so._WRITERS.pop(sid)
    refused["no terminal"] = await save("scout-1", name="other")
    user_turn(sid)
    refused["empty sources"] = await save("scout-1", name="other", sources=[])
    refused["blank sources"] = await save("scout-1", name="other", sources=["  "])
    for bad in ("../x", "UPPER", "a" * 49, "", "-x", "a/b", ".removed"):
        refused[f"name {bad!r}"] = await save("scout-1", name=bad)
    refused["body lines"] = await save("scout-1", name="other", body="x\n" * 121)
    refused["body chars"] = await save("scout-1", name="other", body="x" * 8001)
    refused["when_to_use chars"] = await save("scout-1", name="other", when="w" * 401)
    for path in ("/home/someone/project", "/Users/ann/code", "C:\\Users\\bob\\repo"):
        refused[f"path {path}"] = await save("scout-1", name="other", body=f"Look in {path} first.")
    bad = {k: v for k, v in refused.items() if not v.startswith("⛔")}
    check("d) every refusal case is refused", not bad, str(bad))
    check("d) refusals change nothing on disk", tree() == before, f"{before} → {tree()}")
    approve = [refused[k] for k in ("signal-started terminal turn", "signal-started remove", "background run",
                                    "no terminal")]
    check("d) a refused surveyor is told only the user can approve, in its terminal",
          all("only the user can approve this, in your terminal" in r for r in approve), str(approve))
    check("d) no terminal: told to ask the user to open it", "terminal is not open" in refused["no terminal"],
          refused["no terminal"])
    check("d) caps are named in the refusal",
          "120 lines" in refused["body lines"] and "8000" in refused["body chars"]
          and "400" in refused["when_to_use chars"], str([refused["body lines"], refused["when_to_use chars"]]))
    check("d) a personal path asks to remove project details",
          all("project details" in refused[k] for k in refused if k.startswith("path")), str(refused))
    check("d) a non-surveyor is told it can only list and read", "only the surveyor" in refused["agent"],
          refused["agent"])


async def case_e():
    r_dir = await signal_mcp.library_list(from_role="lead")
    r_agent = await signal_mcp.library_list(from_role="builder")
    read_dir = await signal_mcp.library_read(from_role="lead", name="debug-loop", version=2)
    check("e) a director (workspace 2) and an agent (workspace 1) list the same library",
          r_dir == r_agent and '"debug-loop"' in r_dir and "When a bug comes back" in r_dir, f"{r_dir} / {r_agent}")
    check("e) a director in another workspace reads a skill saved from workspace 1",
          "4. Add a test." in read_dir, read_dir)
    refused = [await signal_mcp.library_list(from_role="lead-sub-feature"),
               await signal_mcp.library_read(from_role="lead-sub-feature", name="debug-loop")]
    check("e) a team session may not list or read the library", all(r.startswith("⛔") for r in refused), str(refused))
    r = await signal_mcp.library_read(from_role="lead", name="../x")
    check("e) library_read refuses a bad name", r.startswith("⛔"), r)


def case_f():
    """Two saves at once: each gets its own version, none lost."""
    root = TMP / "race"
    out = []
    ts = [threading.Thread(target=lambda i=i: out.append(
        library.save(root, "race", "When racing.", f"body {i}", ["s"])["version"])) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    vers = sorted(int(p.name) for p in (root / "race" / "versions").iterdir())
    check("f) eight racing saves give versions 1-8 and keep 1-7",
          sorted(out) == list(range(1, 9)) and vers == list(range(1, 8)), f"{out} {vers}")
    check("f) no temp file is left behind", not list(root.rglob(".tmp-*")), str(list(root.rglob(".tmp-*"))))


def case_g():
    """A new process on the same DB still knows the surveyor and allows a user-typed save."""
    code = f"""
import asyncio, sys
sys.path.insert(0, {str(HERE)!r})
import session_orchestrator as so, signal_mcp
from pathlib import Path
so.DB_DIR = Path({str(so.DB_DIR)!r})
so.init_db()
signal_mcp._INPROC = True
sid = {SURV['id']!r}
so._WRITERS[sid] = so.terminal_writer(None, True)
print(so.get_session(sid)["template"])
print(asyncio.run(signal_mcp.library_save(from_role="scout-1", name="after-restart", when_to_use="When.",
                                          body="Body.", sources=["s"])))
"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
                       env=os.environ)
    check("g) after a restart the session is still a surveyor and may save in a user-typed turn",
          r.stdout.splitlines()[:1] == ["surveyor"] and "Saved skill 'after-restart' version 1" in r.stdout,
          r.stdout + r.stderr[-500:])
    old = so.get_session("agent-1")
    so.register_session("old-1", "old", cwd=str(PROJ), workspace_id=WS1)
    check("g) a session without a recorded template is not a surveyor", so.get_session("old-1")["template"] == ""
          and old["template"] == "agent", str(so.get_session("old-1")))


# ─── Unit B: new agents are offered the library; take / decline write the agent's own playbook ───

OFFER = ("For each skill decide now: library_read it if the line fits your job, then library_take(name) or "
         "library_decline(name, reason). Take only what fits this project; decline the rest in one line.")
NEW = {}      # name -> session, filled by case_h through /api/sessions/spawn


def client():
    import httpx
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=so.build_app()), base_url="http://test")


def queued(sid):
    conn = so._conn()
    rows = conn.execute("SELECT message FROM signals WHERE to_session = ? ORDER BY id", (sid,)).fetchall()
    conn.close()
    return [r["message"] for r in rows]


def copies(name, cwd=PROJ):
    return [so._skill_path(str(cwd), name, r) for r in so.CLI_SKILL_ROOTS]


def texts(name, cwd=PROJ):
    return [p.read_text(encoding="utf-8") for p in copies(name, cwd)]


async def spawn(c, name, cwd=PROJ, **body):
    r = await c.post("/api/sessions/spawn", json={"name": name, "cwd": str(cwd), "workspace_id": WS1, **body})
    NEW[name] = r.json()
    return r


FIRST = {}    # name -> the first prompt its CLI received
TODAY = ("Bạn là agent '{name}' trong hệ thống multi-agent được điều phối. Trả lời ngắn gọn 'ready'.\n\n"
         "Bạn thuộc workspace '{ws}'. Khi gọi tool signal (send_signal/compact_context), luôn truyền "
         "workspace_id='{ws}'.")    # _build_init_prompt on the parent commit, for a template spawn in a workspace


async def init_turn(name):
    """What a new agent does in its first turn, before it is registered: decide on the offered skills."""
    if name == "init-agent":
        FIRST["init-agent took"] = await signal_mcp.library_take(from_role=name, name="debug-loop",
                                                                 workspace_id=WS1)
        FIRST["init-agent declined"] = await signal_mcp.library_decline(from_role=name, name="after-restart",
                                                                        reason="Not for this project.")


class FakeClaude:
    """The `claude -p` of spawn_session: keeps the prompt from stdin, runs the agent's turn, returns an id."""
    returncode = 0

    async def communicate(self, input=b""):
        import re
        import uuid
        prompt = input.decode("utf-8")
        name = re.match(r"Bạn là agent '([^']+)'", prompt).group(1)
        FIRST[name] = prompt
        await init_turn(name)
        return json.dumps({"session_id": str(uuid.uuid4())}).encode(), b""


async def fake_agy_exec(cmd, cwd, *a, **kw):
    prompt = next(x for x in cmd if x.startswith("--prompt=")).removeprefix("--prompt=")
    FIRST["agy-agent"] = prompt
    return {"ok": True, "result": "ready", "session_id": "agy-conv-1", "tokens": 0,
            "raw": {"conversation_id": "agy-conv-1"}}


async def case_h():
    """Through the real spawn route with the CLIs faked at the process boundary (not a dry run)."""
    repo = TMP / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i"],
                   cwd=repo, check=True)

    async def fake_exec(*argv, **kw):
        return FakeClaude()
    saved = (so.DRY_RUN, so.asyncio.create_subprocess_exec, so._agy_exec)
    so.DRY_RUN, so.asyncio.create_subprocess_exec, so._agy_exec = False, fake_exec, fake_agy_exec
    try:
        async with client() as c:
            await spawn(c, "new-agent", template="agent")
            await spawn(c, "new-dir", cwd=repo, template="director")
            await spawn(c, "agy-agent", template="agent", model="agy")
            await spawn(c, "init-agent", template="agent")
            await spawn(c, "scout-2", template="surveyor")
            await spawn(c, "custom-1", init_prompt="Bạn là agent 'custom-1'. Do the custom job.")
            hidden = LIB.with_name("library-aside")
            LIB.rename(hidden)
            try:
                await spawn(c, "late-agent", template="agent")
            finally:
                hidden.rename(LIB)
    finally:
        so.DRY_RUN, so.asyncio.create_subprocess_exec, so._agy_exec = saved
    for name in ("new-agent", "new-dir", "agy-agent"):
        first = FIRST.get(name, "")
        check(f"h) {name} ({NEW[name].get('template')}, {NEW[name].get('engine')}): its first prompt lists the library",
              first.startswith(TODAY.format(name=name, ws=WS1)) and "[SKILL LIBRARY]" in first
              and "- debug-loop (v3): When a bug comes back after a fix." in first
              and "- after-restart (v1): When." in first and OFFER in first
              and f'from_role="{name}", workspace_id="{WS1}"' in first, first[-700:])
        check(f"h) {name}: no extra queued message for the library",
              not any("SKILL LIBRARY" in m for m in queued(NEW[name].get("id"))), str(queued(NEW[name].get("id")))[-300:])
    for name in ("scout-2", "custom-1"):
        check(f"h) {name} (template {NEW[name].get('template', '')!r}) gets no library list",
              name in FIRST and "SKILL LIBRARY" not in FIRST[name] and "debug-loop" not in FIRST[name]
              and not any("debug-loop" in m for m in queued(NEW[name].get("id"))), FIRST.get(name, "")[-300:])
    check("h) with an empty library the first prompt equals today's, byte for byte",
          FIRST.get("late-agent") == TODAY.format(name="late-agent", ws=WS1), repr(FIRST.get("late-agent")))
    sid = NEW["init-agent"].get("id")
    pb = texts("init-agent")
    uses = {u["skill"]: u for us in so.library_uses().values() for u in us if u["agent"] == "init-agent"}
    check("h) inside its first turn (not yet registered) the agent can take and decline",
          FIRST.get("init-agent took", "").startswith("Took skill 'debug-loop' version 3")
          and FIRST.get("init-agent declined", "").startswith("Declined skill 'after-restart'")
          and all(block_ok(t, "debug-loop", 3) and "library:after-restart" not in t for t in pb),
          f"{FIRST.get('init-agent took')} / {FIRST.get('init-agent declined')}")
    check("h) those decisions are recorded under the agent's real session id",
          {k: (u["session_id"], u["action"]) for k, u in uses.items()}
          == {"debug-loop": (sid, "take"), "after-restart": (sid, "decline")} and not so.spawning_session("init-agent"),
          str(uses))


def block_ok(text, name, version):
    want = (f"<!-- library:{name} v{version} -->\n### {name}\nWhen to use: ")
    return text.count(f"<!-- library:{name} ") == 1 and want in text and f"<!-- /library:{name} -->" in text


async def case_i():
    before = texts("new-agent")
    other_before = texts("new-dir", TMP / "repo")
    r = await signal_mcp.library_take(from_role="new-agent", name="debug-loop")
    after = texts("new-agent")
    check("i) take writes the block into every playbook copy, only added at the end",
          r.startswith("Took skill 'debug-loop' version 3") and len(after) == 2
          and all(a.startswith(b) and a[len(b):].startswith("\n## Library skills\n\n<!-- library:debug-loop v3 -->\n")
                  and block_ok(a, "debug-loop", 3) and "When to use: When a bug comes back after a fix.\n" in a
                  and BODY in a and a.endswith("<!-- /library:debug-loop -->\n") for a, b in zip(after, before)),
          f"{r} {after[0][-500:]!r}")
    check("i) the playbook frontmatter is unchanged",
          all(a.split("\n---\n", 1)[0] == b.split("\n---\n", 1)[0] for a, b in zip(after, before)))
    user_turn(SURV["id"])
    await save("scout-1", body=BODY + "\n5. Version four.")
    r = await signal_mcp.library_take(from_role="new-agent", name="debug-loop")
    after = texts("new-agent")
    check("i) taking again after a new library version leaves one block, at the new version",
          "version 4" in r and all(block_ok(a, "debug-loop", 4) and "v3 -->" not in a and "5. Version four." in a
                                   and a.startswith(b) for a, b in zip(after, before)), f"{r} {after[0][-400:]!r}")
    await signal_mcp.library_take(from_role="new-agent", name="after-restart")
    r = await signal_mcp.library_decline(from_role="new-agent", name="debug-loop", reason="Not\nmy job here.")
    after = texts("new-agent")
    check("i) decline removes that block and keeps the others",
          r.startswith("Declined skill 'debug-loop' and removed it") and all(
              "library:debug-loop" not in a and block_ok(a, "after-restart", 1) and a.count("## Library skills") == 1
              for a in after), f"{r} {after[0][-300:]!r}")
    await signal_mcp.library_decline(from_role="new-agent", name="after-restart", reason="Too generic.")
    check("i) declining the last one removes the heading: playbook equals the original byte-for-byte",
          texts("new-agent") == before, repr(texts("new-agent")[0][-200:]))
    refused = {
        "decline without reason": await signal_mcp.library_decline(from_role="new-agent", name="debug-loop", reason=" \n "),
        "take unknown": await signal_mcp.library_take(from_role="new-agent", name="no-such-skill"),
        "decline unknown": await signal_mcp.library_decline(from_role="new-agent", name="no-such-skill", reason="x"),
        "take bad name": await signal_mcp.library_take(from_role="new-agent", name="../x"),
        "surveyor": await signal_mcp.library_take(from_role="scout-1", name="debug-loop"),
        "surveyor decline": await signal_mcp.library_decline(from_role="scout-1", name="debug-loop", reason="x"),
        "team session": await signal_mcp.library_take(from_role="lead-sub-feature", name="debug-loop"),
        "no playbook": await signal_mcp.library_take(from_role="builder", name="debug-loop"),
    }
    bad = {k: v for k, v in refused.items() if not v.startswith("⛔")}
    check("i) refusals: no reason, unknown skill, bad name, surveyor, team session, no playbook",
          not bad and "reason is required" in refused["decline without reason"]
          and "no playbook file" in refused["no playbook"] and "surveyor" in refused["surveyor"], str(bad or refused))
    check("i) refusals change no playbook", texts("new-agent") == before)
    r = await signal_mcp.library_take(from_role="new-dir", name="debug-loop")
    check("i) another agent's take writes its own playbook, never the first agent's",
          r.startswith("Took") and texts("new-agent") == before
          and all(block_ok(t, "debug-loop", 4) for t in texts("new-dir", TMP / "repo"))
          and all(t.startswith(o) for t, o in zip(texts("new-dir", TMP / "repo"), other_before)), r)
    uses = so.library_uses().get("debug-loop", [])
    mine = [u for u in uses if u["agent"] == "new-agent"]
    check("i) the latest action per agent is recorded, with the reason",
          len(mine) == 1 and mine[0]["action"] == "decline" and mine[0]["reason"] == "Not my job here."
          and mine[0]["version"] == 4 and mine[0]["workspace_id"] == WS1
          and [u["action"] for u in uses if u["agent"] == "new-dir"] == ["take"], str(uses))
    async with client() as c:
        r = await c.get("/api/library")
        w = await c.post("/api/library", json={})
    dl = next((sk for sk in r.json().get("skills", []) if sk["name"] == "debug-loop"), {})
    check("i) GET /api/library lists skills with who took or declined them; no write route",
          r.status_code == 200 and dl.get("version") == 4 and dl.get("when_to_use")
          and {(u["agent"], u["action"], u["reason"]) for u in dl.get("uses", [])}
          == {("new-agent", "decline", "Not my job here."), ("new-dir", "take", ""), ("init-agent", "take", "")}
          and w.status_code == 405,
          f"{r.text[:400]} {w.status_code}")
    async with client() as c:
        v1 = await c.get("/api/library", params={"name": "debug-loop", "version": 1})
        cur = await c.get("/api/library", params={"name": "debug-loop"})
        bad = [await c.get("/api/library", params={"name": n, "version": v})
               for n, v in (("no-such-skill", 0), ("../etc", 0), ("debug-loop", 99))]
        verbs = [(await c.request(m, "/api/library", params={"name": "debug-loop"})).status_code
                 for m in ("POST", "PUT", "DELETE", "PATCH")]
    check("i) GET /api/library?name&version reads one version (404 JSON if unknown); writes are 405",
          v1.status_code == 200 and v1.json()["text"] == library.read(so.DB_DIR / "library", "debug-loop", 1)["text"]
          and v1.json()["source"]["version"] == 1 and cur.json()["source"]["version"] == 4
          and cur.json()["versions"] == [1, 2, 3]
          and [b.status_code for b in bad] == [404, 404, 404] and all("error" in b.json() for b in bad)
          and verbs == [405] * 4, f"{v1.text[:200]} {[b.status_code for b in bad]} {verbs}")
    q = asyncio.Queue()
    so._subscribers.add((q, None))
    await signal_mcp.library_take(from_role="new-agent", name="debug-loop")
    so._subscribers.discard((q, None))
    check("i) taking a skill publishes a library event for open dashboards",
          q.get_nowait()["type"] == "library" if not q.empty() else False, "no event")


async def case_j():
    """Update playbook keeps the Library skills section byte-for-byte and uses the recorded template."""
    user_turn(SURV["id"])
    # a "## " heading inside a body: Update playbook must not treat it as a playbook section
    await save("scout-1", name="sectioned", when="When a skill has its own headings.",
               body="## Steps\n\n1. One.\n\n\n## Reporting\n\nSay what you did.")
    await signal_mcp.library_take(from_role="new-agent", name="debug-loop")
    await signal_mcp.library_take(from_role="new-agent", name="sectioned")
    p = copies("new-agent")[0]
    import library as lib
    old = p.read_text(encoding="utf-8").replace("Be honest in reports.", "Be honest in reports (old wording).")
    p.write_text(old, encoding="utf-8")
    section = lib.split_section(old)[1]
    sid = NEW["new-agent"]["id"]
    async with client() as c:
        r = await c.post(f"/api/sessions/{sid}/playbook/update", json={"template": "director", "apply": True})
        new = p.read_text(encoding="utf-8")
        check("j) Update playbook uses the recorded template and keeps the Library skills section byte-for-byte",
              r.status_code == 200 and r.json().get("template") == "agent" and r.json()["changed"]
              and "(old wording)" not in new and lib.split_section(new)[1] == section
              and new.endswith(section) and "— director" not in new, r.text[:300])
        surv = so.get_session(SURV["id"])
        sp = copies("scout-1")[0]
        sp.write_text(sp.read_text(encoding="utf-8") + "\n## My notes\n\nmine\n", encoding="utf-8")
        r = await c.post(f"/api/sessions/{surv['id']}/playbook/update", json={"template": "agent", "apply": True})
        st = sp.read_text(encoding="utf-8")
        check("j) Update playbook on a surveyor stays a surveyor playbook",
              r.status_code == 200 and r.json().get("template") == "surveyor"
              and r.json().get("template_guess") == "surveyor" and "# scout-1 — surveyor" in st
              and "## My notes" in st and "## Reporting" not in st, r.text[:300])


async def main():
    for case in (case_a, case_b, case_c, case_d, case_e, case_f, case_g, case_h, case_i, case_j):
        try:
            res = case()
            if asyncio.iscoroutine(res):
                await res
        except Exception as e:  # noqa: BLE001 — a missing function is a FAIL line, not a traceback
            check(f"{case.__name__} ran", False, repr(e))


try:
    asyncio.run(main())
finally:
    shutil.rmtree(TMP, ignore_errors=True)

if fails:
    print(f"\n{len(fails)} FAILED:\n  " + "\n  ".join(fails))
    sys.exit(1)
print("\nall library checks passed")
