"""Controls for lockout_handoff.py. Run: python lockout_handoff.test.py (exit 0 = all pass)."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

HOOK = Path(__file__).with_name("lockout_handoff.py")
LOCK_ERR = ("Auto mode could not evaluate this action and is blocking it for safety - a safety "
            "check separate from auto mode blocked this request because of earlier conversation content")


def run(home: Path, event: dict) -> subprocess.CompletedProcess:
    env = dict(os.environ, USERPROFILE=str(home), HOME=str(home))
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), env=env,
                          capture_output=True, text=True, timeout=20)


fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


home = Path(tempfile.mkdtemp())
(home / ".claude" / "state").mkdir(parents=True)
(home / ".claude" / "state" / "live-desk.json").write_text(json.dumps(
    {"queue": [{"title": "NRPG releases", "detail": "b2b4 running"}], "ask": [{"text": "press Merge"}]}))
r = run(home, {"session_id": "abc", "tool_name": "Bash", "error": LOCK_ERR, "transcript_path": "/t.jsonl"})
f = home / ".claude" / "handoffs" / "handoff-lockout-abc.md"
check("lockout error writes a handoff", r.returncode == 0 and f.exists())
body = f.read_text() if f.exists() else ""
check("handoff carries open work, asks and transcript", "NRPG releases" in body and "press Merge" in body and "/t.jsonl" in body)
check("hook tells the session to send Phill to a new chat", "new chat" in r.stdout)
home2 = Path(tempfile.mkdtemp())
r2 = run(home2, {"session_id": "def", "tool_name": "Bash", "error": "exit code 1: file not found"})
check("ordinary tool failure writes nothing", r2.returncode == 0 and not (home2 / ".claude" / "handoffs").exists())
r3 = subprocess.run([sys.executable, str(HOOK)], input="{not json", capture_output=True, text=True, timeout=20)
check("garbage input: fail open, exit 0", r3.returncode == 0)
sys.exit(1 if fails else 0)
