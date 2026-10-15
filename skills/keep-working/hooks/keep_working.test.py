"""Controls for keep_working.py. Run: python keep_working.test.py (exit 0 = all pass)."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

HOOK = Path(__file__).with_name("keep_working.py")


def run(home: Path, event: dict) -> str:
    env = dict(os.environ, USERPROFILE=str(home), HOME=str(home))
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
sys.exit(1 if fails else 0)
