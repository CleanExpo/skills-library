#!/usr/bin/env python3
"""Handoff claims (UNI-3935): a second session is refused while a claim is fresh.

Every test uses a temporary folder; the real ~/session-handoffs is never touched.
The race tests start real operating-system processes that call acquire at the same
instant (a barrier releases them together), and repeat it RACE_ROUNDS times. A claim
that only checked "does the file exist" and then wrote would let two win; these fail it.
Plain unittest; exits 1 on any failure.
"""
import importlib.util
import json
import multiprocessing
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "scripts" / "handoff_claim.py"
RACE_ROUNDS = 60
T0 = datetime(2026, 12, 13, 1, 0, 0, tzinfo=timezone.utc)

spec = importlib.util.spec_from_file_location("handoff_claim", SCRIPT)
hc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hc)


def _contender(handoff, session, now, barrier, out):
    barrier.wait()
    try:
        outcome, _ = hc.acquire(handoff, session, hostname="host-" + session, now=now)
    except hc.ClaimError as exc:
        outcome = "ERR%d" % exc.code
    out.put((session, outcome))


def race(handoff, sessions, now):
    ctx = multiprocessing.get_context("fork" if "fork" in multiprocessing.get_all_start_methods()
                                      else "spawn")
    barrier, out = ctx.Barrier(len(sessions)), ctx.Queue()
    procs = [ctx.Process(target=_contender, args=(handoff, s, now, barrier, out)) for s in sessions]
    for p in procs:
        p.start()
    results = [out.get(timeout=60) for _ in procs]
    for p in procs:
        p.join(timeout=60)
    return dict(results)


class HandoffClaim(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="handoff-claim-"))
        self.handoff = self.dir / "handoff-1.md"
        self.handoff.write_text("# handoff\n", encoding="utf-8")
        self.sidecar = Path(str(self.handoff) + ".claim.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def cli(self, *args, session_env=""):
        # The real session's id must never leak into a test, so the variable is always set here.
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID")}
        env["CLAUDE_CODE_SESSION_ID"] = session_env
        r = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                           timeout=60, env=env)
        return r.returncode, r.stdout + r.stderr

    def test_expiry_outside_one_minute_to_seven_days_is_refused(self):
        for ttl in ("0", "-1", "59", str(7 * 24 * 3600 + 1), "1" + "0" * 50):
            with self.subTest(ttl=ttl):
                code, out = self.cli("acquire", str(self.handoff), "--ttl", ttl, session_env="A")
                self.assertEqual(code, 3, out)
                self.assertNotIn("Traceback", out)
                self.assertFalse(self.sidecar.exists())

    def test_every_command_refuses_a_linked_handoff(self):
        link = self.dir / "link.md"
        link.symlink_to(self.handoff)
        for cmd in ("acquire", "release", "status"):
            with self.subTest(cmd=cmd):
                code, out = self.cli(cmd, str(link), session_env="A")
                self.assertEqual(code, 3, out)
                self.assertIn("symbolic link", out)

    def test_status_changes_nothing_on_disk(self):
        before = sorted(p.name for p in self.dir.iterdir())
        code, out = self.cli("status", str(self.handoff))
        self.assertEqual((code, out.strip()), (0, "NO_CLAIM"))
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), before)

    def test_cli_takes_the_session_id_claude_code_sets(self):
        # Claude Code sets CLAUDE_CODE_SESSION_ID; the skills run acquire/release without --session.
        code, out = self.cli("acquire", str(self.handoff), session_env="sess-real-1")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(self.sidecar.read_text())["session_id"], "sess-real-1")
        code, out = self.cli("acquire", str(self.handoff), session_env="sess-other-2")
        self.assertEqual(code, 2, out)
        self.assertIn("sess-real-1", out)
        code, out = self.cli("release", str(self.handoff), session_env="sess-real-1")
        self.assertEqual(code, 0, out)

    def test_unclaimed_handoff_gets_sidecar_with_three_fields(self):
        outcome, _ = hc.acquire(str(self.handoff), "A", hostname="mini", now=T0)
        self.assertEqual(outcome, "CLAIMED")
        data = json.loads(self.sidecar.read_text())
        self.assertEqual(data["session_id"], "A")
        self.assertEqual(data["hostname"], "mini")
        self.assertEqual(data["acquired_at"], "2026-12-13T01:00:00Z")
        self.assertEqual(data["expires_at"], "2026-12-13T03:00:00Z")

    def test_fresh_claim_refuses_another_session_and_names_holder(self):
        hc.acquire(str(self.handoff), "A", hostname="mini", now=T0)
        before = self.sidecar.read_text()
        with self.assertRaises(hc.ClaimError) as ctx:
            hc.acquire(str(self.handoff), "B", hostname="pc", now=T0 + timedelta(minutes=119))
        self.assertEqual(ctx.exception.code, 2)
        for needle in ("A", "mini", "2026-12-13T03:00:00Z"):
            self.assertIn(needle, ctx.exception.message)
        self.assertEqual(self.sidecar.read_text(), before)

    def test_same_holder_renews_and_keeps_original_acquired_time(self):
        hc.acquire(str(self.handoff), "A", hostname="mini", now=T0)
        outcome, rec = hc.acquire(str(self.handoff), "A", hostname="mini", now=T0 + timedelta(hours=1))
        self.assertEqual(outcome, "RENEWED")
        data = json.loads(self.sidecar.read_text())
        self.assertEqual(data["acquired_at"], "2026-12-13T01:00:00Z")
        self.assertEqual(data["expires_at"], "2026-12-13T04:00:00Z")
        with self.assertRaises(hc.ClaimError):  # renewed claim still shuts B out at the old expiry
            hc.acquire(str(self.handoff), "B", hostname="pc", now=T0 + timedelta(hours=2, minutes=30))

    def test_expired_claim_is_taken_over(self):
        hc.acquire(str(self.handoff), "A", hostname="mini", now=T0)
        outcome, rec = hc.acquire(str(self.handoff), "B", hostname="pc", now=T0 + timedelta(hours=2))
        self.assertEqual(outcome, "TOOK_OVER")
        data = json.loads(self.sidecar.read_text())
        self.assertEqual((data["session_id"], data["took_over_from"]), ("B", "A"))

    def test_other_session_cannot_release_and_claim_survives(self):
        hc.acquire(str(self.handoff), "A", hostname="mini", now=T0)
        before = self.sidecar.read_text()
        with self.assertRaises(hc.ClaimError) as ctx:
            hc.release(str(self.handoff), "B")
        self.assertEqual(ctx.exception.code, 2)
        self.assertEqual(self.sidecar.read_text(), before)

    def test_holder_release_lets_another_session_acquire(self):
        hc.acquire(str(self.handoff), "A", hostname="mini", now=T0)
        self.assertEqual(hc.release(str(self.handoff), "A")[0], "RELEASED")
        self.assertFalse(self.sidecar.exists())
        outcome, _ = hc.acquire(str(self.handoff), "B", hostname="pc", now=T0 + timedelta(minutes=1))
        self.assertEqual(outcome, "CLAIMED")

    def test_release_with_no_claim_is_harmless(self):
        self.assertEqual(hc.release(str(self.handoff), "A")[0], "NO_CLAIM")

    def test_malformed_sidecar_stops_and_is_never_overwritten(self):
        bad = ["{not json", "[]", json.dumps({"session_id": "A"}),
               json.dumps({"session_id": "A", "hostname": "h", "acquired_at": "yesterday",
                           "expires_at": "tomorrow"}), ""]
        for text in bad:
            self.sidecar.write_text(text)
            for call in (lambda: hc.acquire(str(self.handoff), "A", now=T0 + timedelta(days=9)),
                         lambda: hc.release(str(self.handoff), "A")):
                with self.assertRaises(hc.ClaimError) as ctx:
                    call()
                self.assertEqual(ctx.exception.code, 3)
                self.assertEqual(self.sidecar.read_text(), text)

    def test_missing_session_identity_is_refused(self):
        for session in ("", "   ", None):
            with self.assertRaises(hc.ClaimError) as ctx:
                hc.acquire(str(self.handoff), session, now=T0)
            self.assertEqual(ctx.exception.code, 3)
        self.assertFalse(self.sidecar.exists())
        code, out = self.cli("acquire", str(self.handoff))
        self.assertEqual(code, 3, out)
        self.assertFalse(self.sidecar.exists())

    def test_symlinked_sidecar_or_handoff_is_refused(self):
        victim = self.dir / "victim.txt"
        victim.write_text("keep")
        os.symlink(victim, self.sidecar)
        with self.assertRaises(hc.ClaimError) as ctx:
            hc.acquire(str(self.handoff), "A", now=T0)
        self.assertEqual(ctx.exception.code, 3)
        self.assertEqual(victim.read_text(), "keep")
        link = self.dir / "link.md"
        os.symlink(self.handoff, link)
        with self.assertRaises(hc.ClaimError) as ctx:
            hc.acquire(str(link), "A", now=T0)
        self.assertEqual(ctx.exception.code, 3)

    def test_missing_handoff_is_refused(self):
        with self.assertRaises(hc.ClaimError) as ctx:
            hc.acquire(str(self.dir / "nope.md"), "A", now=T0)
        self.assertEqual(ctx.exception.code, 3)

    def test_command_line_exit_codes_and_messages(self):
        h = str(self.handoff)
        code, out = self.cli("acquire", h, "--session", "A")
        self.assertEqual(code, 0, out)
        self.assertIn("CLAIMED", out)
        code, out = self.cli("acquire", h, "--session", "B")
        self.assertEqual(code, 2, out)
        self.assertIn("session A", out)
        code, out = self.cli("status", h)
        self.assertEqual(code, 0, out)
        self.assertIn("session A", out)
        code, out = self.cli("release", h, "--session", "B")
        self.assertEqual(code, 2, out)
        code, out = self.cli("release", h, "--session", "A")
        self.assertEqual(code, 0, out)
        self.assertFalse(self.sidecar.exists())

    def test_race_on_unclaimed_handoff_exactly_one_wins(self):
        for i in range(RACE_ROUNDS):
            handoff = self.dir / f"race-{i}.md"
            handoff.write_text("x")
            results = race(str(handoff), ["A", "B", "C"], T0)
            wins = [s for s, o in results.items() if o == "CLAIMED"]
            self.assertEqual(len(wins), 1, f"round {i}: {results}")
            self.assertEqual(sorted(o for o in results.values() if o != "CLAIMED"), ["ERR2", "ERR2"],
                             f"round {i}: {results}")
            data = json.loads(Path(str(handoff) + ".claim.json").read_text())
            self.assertEqual(data["session_id"], wins[0], f"round {i}")

    def test_race_for_expired_claim_exactly_one_takes_over(self):
        for i in range(RACE_ROUNDS):
            handoff = self.dir / f"stale-{i}.md"
            handoff.write_text("x")
            hc.acquire(str(handoff), "OLD", hostname="old", now=T0)
            results = race(str(handoff), ["B", "C", "D"], T0 + timedelta(hours=3))
            wins = [s for s, o in results.items() if o == "TOOK_OVER"]
            self.assertEqual(len(wins), 1, f"round {i}: {results}")
            self.assertEqual(sorted(o for o in results.values() if o != "TOOK_OVER"), ["ERR2", "ERR2"],
                             f"round {i}: {results}")
            data = json.loads(Path(str(handoff) + ".claim.json").read_text())
            self.assertEqual(data["session_id"], wins[0], f"round {i}")


if __name__ == "__main__":
    unittest.main()
