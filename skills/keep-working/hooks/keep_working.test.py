"""Controls for keep_working.py. Run: python keep_working.test.py (exit 0 = all pass)."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

HOOK = Path(__file__).with_name("keep_working.py")
SOT = Path(__file__).resolve().parents[2] / "shared-knowledge" / "scripts" / "sot_hook.py"


def run(home: Path, event: dict, board=None) -> str:
    """board: None = no board reachable (sot_hook path missing); a dict = this jobs.json on the Mini."""
    env = dict(os.environ, USERPROFILE=str(home), HOME=str(home), KEEP_WORKING_MACHINE="mini",
               SOT_OPS=str(home / "ops"), KEEP_WORKING_SOT=str(home / "no-sot_hook.py"))
    if board is not None:
        (home / "ops").mkdir(exist_ok=True)
        (home / "ops" / "jobs.json").write_text(board if isinstance(board, str) else json.dumps(board))
        env["KEEP_WORKING_SOT"] = str(SOT)
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), env=env,
                       capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def setup(marker: bool, desk) -> Path:
    home = Path(tempfile.mkdtemp())
    state = home / ".claude" / "state"
    state.mkdir(parents=True)
    if marker:
        (state / "keep-working.on").touch()
    if desk is not None:
        (state / "live-desk.json").write_text(desk if isinstance(desk, str) else json.dumps(desk))
    return home


OPEN = {"queue": [{"title": "NRPG releases", "detail": "b2b4 running"}]}
fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


h = setup(False, OPEN)
check("marker absent: stop allowed", run(h, {"session_id": "s1"}) == "")
h = setup(True, OPEN)
out = run(h, {"session_id": "s1"})
check("open work: stop blocked", out and json.loads(out)["decision"] == "block" and "NRPG releases" in out)
outs = [run(h, {"session_id": "s1", "stop_hook_active": True}) for _ in range(3)]
check("cap: 2 more blocks then the 4th stop is allowed", [bool(o) for o in outs] == [True, True, False])
check("after the cap a fresh stop blocks again", bool(run(h, {"session_id": "s1"})))
check("empty queue: stop allowed", run(setup(True, {"queue": []}), {"session_id": "s2"}) == "")
check("broken desk JSON: fail open", run(setup(True, "{not json"), {"session_id": "s3"}) == "")
check("no desk file: stop allowed", run(setup(True, None), {"session_id": "s4"}) == "")

# 08/11/2026 founder: nothing writes live-desk.json, so the hook must also read this machine's board.
BOARD = {"jobs": [
    {"id": "M-1", "title": "Runner release", "status": "doing", "assigned_to": "Mini"},
    {"id": "M-2", "title": "Waits on the founder", "status": "todo", "assigned_to": "Mini",
     "blocker": "Phill GO on the migration"},
    {"id": "P-1", "title": "PC work", "status": "todo", "assigned_to": "PC"},
    {"id": "M-3", "title": "Finished", "status": "done", "assigned_to": "Mini"},
]}
out = run(setup(True, None), {"session_id": "b1"}, BOARD)
check("board has open items, no desk file: stop blocked", bool(out) and json.loads(out)["decision"] == "block"
      and "Runner release" in out)
check("board: item waiting on Phill, other machine's item and done item not listed",
      bool(out) and not any(t in out for t in ("Waits on the founder", "PC work", "Finished")))
only_waiting = {"jobs": [BOARD["jobs"][1], BOARD["jobs"][2]]}
check("board: only items waiting on Phill or for another machine: stop allowed",
      run(setup(True, None), {"session_id": "b2"}, only_waiting) == "")
check("board unreadable: fail open", run(setup(True, None), {"session_id": "b3"}, "{not json") == "")
check("board open but marker absent: stop allowed", run(setup(False, None), {"session_id": "b4"}, BOARD) == "")
sys.exit(1 if fails else 0)
