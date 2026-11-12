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

# 12/11/2026 (card 1PCT-KEEP-WORKING-OTHER-LANE-LOOP): every Mini session was re-blocked on every stop
# with the same 7 cards, 5 of them claimed by other running sessions. Fixture = those 7 rows as they
# stood in ops/jobs.json at 18:55 AEST (notes left out). Part 1: a card claimed by another session is
# never listed. Part 2 (Phill, 18:58, "Show once"): an unclaimed card is shown to a session once and
# blocks again only when a card is added or its `updated` time changes.
REAL = {"jobs": [
    {"id": "SYS-A-EVIDENCE-GATE", "title": "Package A: evidence-to-conclusion gate", "status": "doing",
     "owner": "Mini claude side session (started by local_8f285900)", "assigned_to": None,
     "claimed_by": "Mini claude local side session", "blocker": "", "updated": "2026-11-12T18:47+1000"},
    {"id": "1PCT-PDO-AUTONOMY-HOOK-MISSING-FILE-BRICKS-SESSION", "title": "Pi-Dev-Ops project hook bricks a session",
     "status": "doing", "owner": "Mini Claude Code session mc-dispatch (local_58b1424f), assigned by the lead chat",
     "assigned_to": None, "claimed_by": "Package C chat (Mini)", "blocker": "", "updated": "2026-11-12T18:40+10:00"},
    {"id": "1PCT-DONE-GATE-HOOK-REFUSES-HOME-DONECTL", "title": "Done gate hook refuses $HOME donectl", "status": "doing",
     "owner": "Mini lead", "assigned_to": None,
     "claimed_by": "Sonnet builder chat gate-fixes-home-tmp (Mini) 12/11 16:15", "blocker": "",
     "updated": "2026-11-12T18:55+1000"},
    {"id": "1PCT-CODEX-REVIEW-TMPDIR-INSIDE-WORKTREE", "title": "Codex review temp folders denied", "status": "doing",
     "owner": "Mini lead", "assigned_to": None,
     "claimed_by": "Sonnet builder chat gate-fixes-home-tmp (Mini) 12/11 16:15", "blocker": "",
     "updated": "2026-11-12T18:55+1000"},
    {"id": "1PCT-SENIOR-HARNESS-RECEIPT-LOST-ON-WORKTREE-SWITCH", "title": "Senior Harness receipt lost on worktree switch",
     "status": "todo", "owner": "Mini lead", "assigned_to": None, "claimed_by": "",
     "blocker": "Waits on the gate-fixes builder chat finishing its current pull request (running).",
     "updated": "2026-11-12T16:23:34+10:00"},
    {"id": "1PCT-MINI-INSTALLED-MODS-NOT-UPDATED-AFTER-MERGE", "title": "Installed mods not updated after merge",
     "status": "doing", "owner": "Mini lead chat (local_8f285900)", "assigned_to": None,
     "claimed_by": "Mini lead chat (local_8f285900)", "blocker": "Permanent install step not built.",
     "updated": "2026-11-12T17:31:19+10:00"},
    {"id": "1PCT-SKILLS-LIB-ESTATE-CHECKS-RUN-TWICE-PER-HEAD", "title": "estate-checks runs twice per head", "status": "todo",
     "owner": "Mini lead chat (local_8f285900) to queue to a skills-library builder", "assigned_to": None,
     "claimed_by": "", "blocker": "Queued behind the catch-up pull request 206 and the gate-fixes builder.",
     "updated": "2026-11-12T18:38:18+10:00"},
]}
CLAIMED_ELSEWHERE = [j["id"] for j in REAL["jobs"] if j["claimed_by"]]
UNCLAIMED = [j["id"] for j in REAL["jobs"] if not j["claimed_by"]]
ME = "1de4884e-45a0-4f89-ae5f-510e723e5650"  # a session that claimed none of the 7

h = setup(True, None)
out = run(h, {"session_id": ME}, REAL)
check("real rows: cards claimed by other sessions are not listed",
      bool(out) and not any(i + ":" in out for i in CLAIMED_ELSEWHERE))
check("real rows: the 2 unclaimed cards are shown once", bool(out) and all(i + ":" in out for i in UNCLAIMED))
check("show once: the stop right after the showing is allowed",
      run(h, {"session_id": ME, "stop_hook_active": True}, REAL) == "")
check("(a)+(d) real rows, second wake, same unclaimed list already shown: no block",
      run(h, {"session_id": ME}, REAL) == "")

changed = json.loads(json.dumps(REAL))
changed["jobs"][6]["updated"] = "2026-11-12T19:30:00+10:00"
out = run(h, {"session_id": ME}, changed)
check("(b) an updated unclaimed card blocks again, and only that card is listed",
      bool(out) and UNCLAIMED[1] + ":" in out and UNCLAIMED[0] + ":" not in out)
added = json.loads(json.dumps(changed))
added["jobs"].append({"id": "1PCT-NEW", "title": "A new card", "status": "todo", "owner": "Mini lead",
                      "claimed_by": "", "blocker": "", "updated": "2026-11-12T19:31:00+10:00"})
out = run(h, {"session_id": ME}, added)
check("(b) a newly added card blocks again", bool(out) and "1PCT-NEW:" in out)
check("(b) once shown, the grown list does not block again", run(h, {"session_id": ME}, added) == "")

mine = json.loads(json.dumps(REAL))
mine["jobs"][4]["status"], mine["jobs"][4]["claimed_by"] = "doing", "SPA-SKILLS (session 1de4884e)"
h = setup(True, None)
first = run(h, {"session_id": ME}, mine)
again = run(h, {"session_id": ME}, mine)
check("(c) a card claimed by this session blocks, and keeps blocking on the next wake",
      bool(first) and bool(again) and UNCLAIMED[0] + ":" in again)
check("(c) a card claimed by this session is not listed to another session",
      UNCLAIMED[0] + ":" not in run(setup(True, None), {"session_id": "99999999-0000"}, mine))
check("no session id: claimed cards are never treated as mine",
      UNCLAIMED[0] + ":" not in run(setup(True, None), {}, mine))

# The block message prints at most 8 items, so only printed cards may be recorded as shown.
TEN = {"jobs": [{"id": f"U-{i:02d}", "title": f"Unclaimed {i}", "status": "todo", "owner": "Mini lead",
                 "claimed_by": "", "blocker": "", "updated": "2026-11-12T19:00:00+10:00"} for i in range(10)]}
h = setup(True, None)
first = run(h, {"session_id": ME}, TEN)
second = run(h, {"session_id": ME}, TEN)
check("more than 8 unclaimed cards: the 2 not printed the first time are shown on the next wake",
      bool(second) and "U-08:" in second and "U-09:" in second and "U-00:" not in second and "U-08:" not in first)
check("more than 8 unclaimed cards: after all 10 were printed, the next wake does not block",
      run(h, {"session_id": ME}, TEN) == "")
sys.exit(1 if fails else 0)
