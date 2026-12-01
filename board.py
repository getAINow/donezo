"""Board: the backlog of one director (any agent card that is not a team session); owner_id is that director.

A director's tools see only its own board. A card in in_progress is HELD by (claimed_by, claimed_agent):
the person and agent that took it, maybe on another computer (board_sync.py). The director may change or
link it only while the claim is its own (or names no person and no other agent); the user (HTTP routes) always may. Deleting leaves a tombstone
(deleted_at) so the card's uid can travel to other machines.

The board only HOLDS work. Work is done by the director's sub-agents (team.spawn_subagent); a card
linked to one follows that task's status automatically (on_subtask, called from team._update).
Like team.py, this module never imports session_orchestrator at module level.
"""

import time
import uuid

import team

STATUSES = ("todo", "in_progress", "done", "dropped")
FINAL = ("done", "dropped")      # set by hand, these win over any later automatic change
NOTE_MAX = 200


def migrate(conn):
    """Called from init_db. Idempotent. Not 'boards'/'board_tasks': _drop_boards drops those."""
    # Cards are kept when their owner is unregistered; the Board tab just lists live agents.
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS board_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_id TEXT NOT NULL DEFAULT 'default',
            owner_id TEXT NOT NULL,                   -- the director whose board it is ('' = none yet)
            title TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'todo',      -- one of STATUSES
            source TEXT NOT NULL DEFAULT 'user',      -- user | agent
            subtask_id TEXT NOT NULL DEFAULT '',      -- the sub-agent task working on it
            note TEXT NOT NULL DEFAULT '',            -- one line about the last automatic change
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_board_cards_owner ON board_cards(workspace_id, owner_id);
        CREATE INDEX IF NOT EXISTS idx_board_cards_task ON board_cards(subtask_id);
    """)
    # The planner was removed (2026-12): its waiting proposals become dropped cards the user can move back.
    conn.execute("UPDATE board_cards SET status = 'dropped', note = 'proposal, planner removed' "
                 "WHERE status = 'proposed'")
    conn.execute("DROP TABLE IF EXISTS planners")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(board_cards)")}
    for col in ("uid", "created_by", "claimed_by", "claimed_agent", "deleted_at"):
        if col not in cols:
            conn.execute(f"ALTER TABLE board_cards ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    for (cid,) in conn.execute("SELECT id FROM board_cards WHERE uid = ''").fetchall():
        conn.execute("UPDATE board_cards SET uid = ? WHERE id = ?", (uuid.uuid4().hex, cid))
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_board_cards_uid ON board_cards(uid) WHERE uid != ''")
    # Once, when holding arrives: a card already in progress is held by its owner, if that agent still exists.
    if "claimed_agent" not in cols and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sessions'").fetchone():
        conn.execute("UPDATE board_cards SET claimed_agent = COALESCE((SELECT name FROM sessions "
                     "WHERE sessions.id = board_cards.owner_id), '') WHERE status = 'in_progress'")


_PERSON = {}


def person():
    """The person's name on cards: setting board_user, else git's global user.name ('' without git)."""
    if name := team._so().get_setting("board_user").strip():
        return name
    if time.monotonic() - _PERSON.get("at", -1e9) > 300:
        rc, out = team._git(["config", "--global", "user.name"], None, timeout=10)
        _PERSON.update(at=time.monotonic(), name=out.strip() if rc == 0 else "")
    return _PERSON["name"]


def holder(card):
    """Who holds an in_progress card, for messages and the board: 'person · agent'."""
    return " · ".join(x for x in (card["claimed_by"], card["claimed_agent"]) if x)


def _publish(card):
    team._so().publish({"type": "board", "card": card["id"], "owner_id": card["owner_id"],
                        "workspace_id": card["workspace_id"]})


def get(ws, card_id):
    """A live card (deleted ones are gone for everyone)."""
    return team._row("SELECT * FROM board_cards WHERE id = ? AND workspace_id = ? AND deleted_at = ''",
                     (int(card_id), ws))


def list_cards(ws, owner_id, status=""):
    """One director's live cards, newest first, each with the linked task's live status (task_status,
    '' if none). No director = no board (ownerless cards are on none)."""
    if not owner_id:
        return []
    q = ("SELECT c.*, COALESCE(s.status, '') task_status FROM board_cards c "
         "LEFT JOIN subtasks s ON s.id = c.subtask_id AND c.subtask_id != '' "
         "WHERE c.workspace_id = ? AND c.owner_id = ? AND c.deleted_at = ''")
    args = [ws, owner_id]
    if status:
        q += " AND c.status = ?"
        args.append(status)
    return team._rows(q + " ORDER BY c.id DESC", args)


def open_counts(ws):
    """{owner_id: cards still to do or in progress} for the agent picker's default."""
    return {r["owner_id"]: r["n"] for r in team._rows(
        "SELECT owner_id, COUNT(*) n FROM board_cards WHERE workspace_id = ? AND deleted_at = '' "
        "AND status IN ('todo', 'in_progress') GROUP BY owner_id", (ws,))}


def add(ws, owner_id, title, body="", source="user"):
    so = team._so()
    owner = so.get_session(owner_id)
    if not owner or (owner.get("workspace_id") or so.DEFAULT_WORKSPACE) != ws:
        return {"error": "no such agent in this workspace"}
    if team.is_team_session(owner):
        return {"error": "sub-agents and verifiers have no board"}
    title = str(title or "").strip()
    if not title:
        return {"error": "title is required"}
    now = so._now()
    cid = team._exec("INSERT INTO board_cards (workspace_id, owner_id, title, body, source, uid, created_by, "
                     "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (ws, owner_id, title[:200], str(body or ""), source, uuid.uuid4().hex, person(), now, now))
    card = get(ws, cid)
    _publish(card)
    return card


def update(ws, card_id, agent=None, status=None, title=None, body=None, note=None, subtask_id=None):
    """agent: the acting director (None = the user or an automatic change): only its own board, refused
    on a card someone else holds. None/'' leaves a field as it is (body: None only)."""
    card = get(ws, card_id)
    if not card or (agent and card["owner_id"] != agent["id"]):
        return {"error": "not found"}
    if agent and (err := _held(card, agent)):
        return {"error": err}
    fields = {}
    if status:
        if status not in STATUSES:
            return {"error": f"status must be one of: {', '.join(STATUSES)}"}
        fields["status"] = status
        if status == "in_progress" and card["status"] != status:
            # the user or a linked task moving it: the board's director holds it
            who = agent or team._so().get_session(card["owner_id"]) or {}
            fields.update(claimed_by=person(), claimed_agent=who.get("name", ""))
        elif status != "in_progress":
            fields.update(claimed_by="", claimed_agent="")
    if title is not None and str(title).strip():
        fields["title"] = str(title).strip()[:200]
    if body is not None:
        fields["body"] = str(body)
    if note is not None:
        fields["note"] = " ".join(str(note).split())[:NOTE_MAX]
    if subtask_id is not None:
        fields["subtask_id"] = subtask_id
    if not fields:
        return card
    fields["updated_at"] = team._so()._now()
    team._exec(f"UPDATE board_cards SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
               (*fields.values(), card["id"]))
    card = get(ws, card["id"])
    _publish(card)
    return card


def delete(ws, card_id):
    card = get(ws, card_id)
    if not card:
        return {"error": "not found"}
    now = team._so()._now()
    team._exec("UPDATE board_cards SET deleted_at = ?, updated_at = ? WHERE id = ?", (now, now, card["id"]))
    _publish(card)
    return {"ok": True}


def _held(card, agent):
    """'' if the agent (the board's director) may change the card, else who holds it."""
    by, name = card["claimed_by"], card["claimed_agent"]
    # No person on the claim (made before claims, or while no name was known): own unless it names another agent.
    own = name in ("", agent["name"]) if not by else (name, by) == (agent["name"], person())
    if card["status"] == "in_progress" and not own:
        return (f"card {card['id']} is in progress, held by {holder(card) or 'someone else'}: "
                f"leave it, or ask the user to move it back to todo")
    return ""


def check_link(ws, card_id, director):
    """spawn_subagent(card_id=…): '' if the director may start work on it, else why not."""
    if team.is_team_session(director):
        return "sub-agents and verifiers have no board"
    card = get(ws, card_id)
    if not card or card["owner_id"] != director["id"]:
        return f"card {card_id} not found"
    if card["status"] in FINAL:
        return f"card {card_id} is {card['status']}: move it back to todo first"
    return _held(card, director)


def _auto(st):
    """(status, note) a card linked to subtask st should have."""
    sid, s = st["id"], st["status"]
    if st.get("cleaned"):
        return "done", f"{sid} merged"
    if s in team.ACTIVE:
        return "in_progress", f"{sid} is working on it"
    if s in ("failed", "cancelled"):
        return "todo", f"{sid} {s}: {st.get('reason') or s}"
    if st.get("discarded"):
        return "todo", f"{sid} passed, but its work was discarded"
    if not st.get("branch"):
        return "done", f"{sid} passed"
    return "in_progress", f"{sid} verified, waiting for merge"


def on_subtask(st):
    """team._update calls this after every write to a subtask: spawn, finish, cancel, discard and
    sweep_merged's cleanup all pass through there."""
    card = team._row("SELECT * FROM board_cards WHERE subtask_id = ? AND deleted_at = ''", (st["id"],))
    if not card or card["status"] in FINAL:
        return
    status, note = _auto(st)
    if (card["status"], card["note"]) != (status, " ".join(note.split())[:NOTE_MAX]):
        update(card["workspace_id"], card["id"], status=status, note=note)


# ─── HTTP routes (team.routes adds them) ─────────────────────────────────────

def routes(body, reply, ws_of):
    import asyncio                                   # noqa: PLC0415
    from starlette.responses import JSONResponse     # noqa: PLC0415
    from starlette.routing import Route              # noqa: PLC0415

    async def api_list(request):
        ws, q = ws_of(request), request.query_params
        return JSONResponse({"cards": await asyncio.to_thread(list_cards, ws, q.get("owner_id", ""),
                                                              q.get("status", "")),
                             "open": await asyncio.to_thread(open_counts, ws)})

    async def api_card(request):
        cid = request.path_params["cid"]
        if request.method == "DELETE":
            return reply(delete(ws_of(request), cid))
        b = await body(request)
        return reply(update(ws_of(request, b), cid, status=b.get("status") or None,
                            title=b.get("title"), body=b.get("body")))

    async def api_share(request):
        import board_sync                            # noqa: PLC0415
        if request.method == "GET":
            return reply(await asyncio.to_thread(board_sync.settings, ws_of(request),
                                                 request.query_params.get("owner_id", "")))
        b = await body(request)
        return reply(await asyncio.to_thread(board_sync.save, ws_of(request, b), str(b.get("owner_id") or ""),
                                             b.get("remote"), b.get("name")))

    async def api_sync(request):
        import board_sync                            # noqa: PLC0415
        b = await body(request)
        # A remote that fails is the sync's result (200 + error), not a bad request.
        return JSONResponse(await board_sync.run(ws_of(request, b), str(b.get("owner_id") or "")))

    return [Route("/api/board", api_list),
            Route("/api/board/share", api_share, methods=["GET", "POST"]),
            Route("/api/board/sync", api_sync, methods=["POST"]),
            Route("/api/board/{cid:int}", api_card, methods=["POST", "DELETE"])]
