#!/usr/bin/env python3
"""Guard: Ctrl-C phải tắt được server dù dashboard đang mở stream SSE.

uvicorn tắt kiểu graceful = CHỜ mọi response đang dở chạy xong. Stream `/api/events` thì không
bao giờ xong: vòng lặp của nó chỉ thoát khi CLIENT ngắt, mà lúc người dùng bấm Ctrl-C thì tab
dashboard vẫn đang mở. Triệu chứng đúng như báo cáo:

    INFO:     Waiting for connections to close. (CTRL+C to force quit)

…rồi đứng đó tới khi force quit, và force quit thì ném một tràng CancelledError/KeyboardInterrupt.

Test này dựng server thật, mở một kết nối SSE thật, gửi SIGTERM, và fail nếu tiến trình không
chết trong hạn.

    python3 check_shutdown.py
"""
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

HERE = Path(__file__).resolve().parent
DEADLINE = 15          # giây: graceful timeout là 5, cộng dư cho máy CI chậm
NT = os.name == "nt"

# Windows KHÔNG gửi được SIGINT sang tiến trình khác: Popen.send_signal(SIGINT) ném thẳng
# ValueError("Unsupported signal: 2"). Thứ tương đương gần nhất là CTRL_BREAK_EVENT, và nó chỉ
# tới được tiến trình con nếu con được tạo trong PROCESS GROUP RIÊNG — không có cờ đó thì tín
# hiệu bay vào group của chính runner. uvicorn có bắt SIGBREAK trên Windows (HANDLED_SIGNALS),
# nên đường tắt máy đi qua đúng handle_exit như Ctrl-C trên POSIX.
STOP_SIGNAL = signal.CTRL_BREAK_EVENT if NT else signal.SIGINT
CREATION = subprocess.CREATE_NEW_PROCESS_GROUP if NT else 0

with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]

tmp = tempfile.mkdtemp()
# Own HOME: the DB lives in ~/.session_orch_db, and a shared one is deleted under a concurrent run.
env = {**os.environ, "HOME": tmp, "USERPROFILE": tmp, "ORCH_PORT": str(PORT), "ORCH_HOST": "127.0.0.1",
       "ORCH_DB": "check_shutdown", "ORCH_DRY_RUN": "1",
       "ORCH_WORKSPACES_ROOT": os.path.join(tmp, "ws"),
       "ORCH_CLAUDE_CONFIG": os.path.join(tmp, "claude.json"),
       # Never the owner's CLIs or tmux socket: a missing TMUX_TMPDIR falls back to /tmp/tmux-UID.
       "CLAUDE_BIN": os.path.join(tmp, "no-claude"), "ORCH_AGY_BIN": os.path.join(tmp, "no-agy"),
       "CLAUDE_CONFIG_DIR": os.path.join(tmp, "claude-home"), "TMUX_TMPDIR": os.path.join(tmp, "tmux")}
os.makedirs(env["TMUX_TMPDIR"])

# Race seen under load (~1/50): uvicorn's handler runs between any two bytecodes, so Ctrl-C can land
# INSIDE Queue.get, after `while self.empty()` but before the getter is registered. A sentinel put
# right there wakes nobody and the stream waits for the 5s force-close. Fire the hook exactly there.
os.environ.update(env)
sys.path.insert(0, str(HERE))
import asyncio                          # noqa: E402
import session_orchestrator as so       # noqa: E402


async def _hook_inside_get():
    q = asyncio.Queue()
    so._subscribers.add((q, None))
    real = q._get_loop

    def landing():                      # Queue.get calls _get_loop() right after the empty() check
        q._get_loop = real
        so._stop_streams_soon()         # what _Server.handle_exit runs
        return real()
    q._get_loop = landing
    return await asyncio.wait_for(q.get(), 2)

try:
    assert asyncio.run(_hook_inside_get()) is None
except asyncio.TimeoutError:
    raise AssertionError("Ctrl-C landing inside Queue.get lost the wake-up: the stream would wait "
                         "for the graceful timeout") from None
print("ok   Ctrl-C landing inside Queue.get still ends the stream")



def second_serve():
    """Start another `serve` on the same port and DB; it must give up by itself."""
    b = subprocess.run([sys.executable, "session_orchestrator.py", "serve"], env=env, cwd=str(HERE),
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
    return b.returncode, b.stderr.decode("utf-8", "replace")


def statuses():
    conn = so._conn()
    got = [conn.execute(f"SELECT status FROM {t} WHERE id IN ('x', 1)").fetchone()[0]
           for t in ("sessions", "runs")]
    conn.close()
    return got


def seed_running():
    so.init_db()
    conn = so._conn()
    conn.execute("INSERT OR REPLACE INTO sessions (id, name, cwd, status, created_at) "
                 "VALUES ('x', 'x', ?, 'running', ?)", (tmp, so._now()))
    conn.execute("INSERT OR REPLACE INTO runs (id, session_id, prompt, status, started_at) "
                 "VALUES (1, 'x', 'p', 'running', ?)", (so._now(),))
    conn.commit()
    conn.close()


proc = subprocess.Popen([sys.executable, "session_orchestrator.py", "serve"], env=env, cwd=str(HERE),
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                        creationflags=CREATION)
try:
    for _ in range(80):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=1)
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.25)
    else:
        raise AssertionError("server never came up")

    # Second copy while A runs (double-clicked app): A's running session and run stay running.
    seed_running()
    code, err = second_serve()
    assert statuses() == ["running", "running"], f"the second copy damaged the first: {statuses()}"
    assert code != 0 and f"already running at http://127.0.0.1:{PORT}" in err, (code, err[-600:])
    assert urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=5).status == 200
    print("ok   a second serve refuses to start and leaves the first one alone")

    # Kết nối SSE THẬT, giữ mở — đúng cái tab dashboard đang làm lúc người dùng bấm Ctrl-C.
    sse = urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/events", timeout=10)
    assert b"ready" in sse.readline() + sse.readline(), "stream did not open"

    t0 = time.time()
    proc.send_signal(STOP_SIGNAL)        # y hệt Ctrl-C ở terminal (Ctrl-Break trên Windows)
    try:
        err = proc.communicate(timeout=DEADLINE)[1].decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        proc.kill()
        raise AssertionError(
            f"server still running {DEADLINE}s after Ctrl-C with an SSE client attached — "
            "this is the 'Waiting for connections to close' hang")
    took = time.time() - t0
    # PHẢI nhanh hơn hẳn timeout_graceful_shutdown=5s. Không có mốc này thì chốt chặn ép-đóng
    # cũng làm test xanh, và cái hook thật (handle_exit → _stop_streams) hỏng mà không ai biết.
    assert took < 3, (f"took {took:.1f}s — the stream was force-closed by the graceful timeout, "
                      "not ended by _stop_streams()")
    print(f"ok   Ctrl-C shuts down in {took:.1f}s with a live SSE stream attached")

    # Tắt sạch còn phải KHÔNG in traceback. asyncio.run() của 3.11 dựng lại KeyboardInterrupt sau
    # khi loop dừng; không nuốt thì mỗi lần Ctrl-C người dùng ăn một stack trace trông như crash,
    # dù shutdown đã chạy xong. -2 = chết theo SIGINT, đúng quy ước, cũng chấp nhận.
    assert "Traceback" not in err, ("Ctrl-C printed a traceback:\n"
                                    + "\n".join(err.strip().splitlines()[-8:]))
    # POSIX: 0 (đã nuốt KeyboardInterrupt) hoặc -SIGINT (uvicorn dựng lại tín hiệu, đúng quy ước).
    # Windows không có quy ước đó — Python để SIGBREAK cho OS xử lý nên mã thoát là của hệ điều
    # hành. Ở đó chỉ đòi shutdown đã chạy xong và không có traceback, hai chốt ngay trên/dưới.
    if not NT:
        assert proc.returncode in (0, -signal.SIGINT), f"unclean exit status {proc.returncode}"
    assert "Application shutdown complete" in err, "lifespan shutdown never ran:\n" + err[-400:]
    print("ok   and it exits without a traceback, after the lifespan shutdown ran")
finally:
    if proc.poll() is None:
        proc.kill()

# A port held by something that is not Donezo.
seed_running()
with socket.socket() as other:
    if not NT:     # A's closed connections may still sit in TIME_WAIT
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    other.bind(("127.0.0.1", PORT))
    other.listen()
    code, err = second_serve()
assert code != 0 and "used by another program" in err and "ORCH_PORT" in err, (code, err[-600:])
assert statuses() == ["running", "running"], f"a refused start changed the DB: {statuses()}"
print("ok   a port held by another program: serve refuses, DB untouched")
shutil.rmtree(tmp, ignore_errors=True)

print("\nall checks passed")
