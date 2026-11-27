"""State-machine tests: a fake gh/git/review/gate layer drives every stage transition.

Scripts are imported from CONVEYOR_SCRIPTS (default: ../scripts), so run_mutants.sh can point the
same suite at a mutated copy and prove each test fails on its planted defect.
"""
import fcntl
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(os.environ.get("CONVEYOR_SCRIPTS", Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(SCRIPTS))
import conveyor as C  # noqa: E402

BR = "fix/example"
WT = "/fake/wt"
H1, H2, H3 = "1" * 40, "2" * 40, "3" * 40
MAIN = "a" * 40
OTHER = "b" * 40


def fail_report(base, head, title="P1-BROKEN"):
    return {"schema": 2, "base_sha": base, "head_sha": head, "verdict": "FAIL", "reviewer_agent": "openrouter/x",
            "blocking_findings": [{"severity": "P1", "title": title, "file": "src/a.ts", "line": 3,
                                   "reproduction": "repro text", "suggested_fix": "fix text"}]}


def pass_report(base, head):
    return {"schema": 2, "base_sha": base, "head_sha": head, "verdict": "PASS", "reviewer_agent": "openrouter/x",
            "blocking_findings": []}


class FakeEnv:
    def __init__(self, mode="live"):
        self.mode = mode
        self.heads = {WT: H1}
        self.clean = {WT: True}
        self.main = MAIN
        self.on_main = True
        self.calls = []          # every git/gh/run argv
        self.tells = []          # (thread, msg)
        self.spawned = []        # job dicts
        self.spend = 100.0       # account usage; baseline is 100
        self.reviews = []        # queued outcomes: dict report | "malformed" | ("rc", n)
        self.gates = []          # queued: True (pass) | False (blocked)
        self.pending = set()     # job names still running
        self.runs = {}           # wf -> list of runs
        self.prs = []            # gh pr list result
        self.pr_view = {"state": "OPEN", "headRefOid": H1}
        self.verify_ok = True
        self.http = {}
        self.lockout = ("PASS", "ok")
        self.lockout_calls = 0

    # git / gh / run
    def git(self, wt, *args):
        self.calls.append(("git", str(wt)) + args)
        if args[:2] == ("rev-parse", "HEAD"):
            return 0, self.heads[wt] + "\n", ""
        if args[:2] == ("rev-parse", "origin/main"):
            return 0, self.main + "\n", ""
        if args[:2] == ("status", "--porcelain"):
            return 0, "" if self.clean[wt] else " M x\n", ""
        if args[:2] == ("merge-base", "--is-ancestor"):
            return (0 if self.on_main else 1), "", ""
        return 0, "", ""

    def gh(self, cwd, *args):
        self.calls.append(("gh",) + args)
        if args[:2] == ("run", "list"):
            return 0, json.dumps(self.runs.get(args[3], [])), ""
        if args[:2] == ("pr", "list"):
            return 0, json.dumps(self.prs), ""
        if args[:2] == ("pr", "view"):
            return 0, json.dumps(self.pr_view), ""
        return 0, "", ""

    def run(self, argv, cwd=None, env=None, timeout=600):
        self.calls.append(("run",) + tuple(argv))
        if "verify" in argv:
            return (0, f"PR_RELEASE_GATE_PASS head={self.heads[WT]} reviewer=x\n", "") if self.verify_ok else (2, "", "BLOCKED: stale")
        if "pr-create" in argv:
            return 0, "https://github.com/CleanExpo/CARSI/pull/999\n", ""
        return 0, "", ""

    def tell(self, thread, msg):
        self.tells.append((thread, msg))
        return 0

    def spend_usd(self):
        return self.spend

    def spawn(self, name, argv, cwd):
        job = {"name": name, "pid": 1, "log": str(C.STATE / "jobs" / f"{name}.log"), "rc_file": "", "started": 0, "argv": argv}
        (C.STATE / "jobs").mkdir(parents=True, exist_ok=True)
        self.spawned.append(job)
        return job

    def job_result(self, job):
        if job["name"] in self.pending:
            return False, None
        if job["kind"] == "review":
            out = self.reviews.pop(0)
            if out == "malformed":
                Path(job["report"]).write_text("{not json")
                return True, 0
            if isinstance(out, tuple):
                return True, out[1]
            Path(job["report"]).write_text(json.dumps(out))
            return True, 0
        ok = self.gates.pop(0)
        Path(job["log"]).write_text(f"PR_RELEASE_GATE_PASS head={job['head']} reviewer=x\n" if ok else "PR release gate BLOCKED: tests failed\nnpm ERR!\n")
        return True, (0 if ok else 12)

    def http_status(self, url):
        return self.http.get(url, 404)

    def http_body(self, url):
        return ""

    def lockout_check(self, staff):
        self.lockout_calls += 1
        return self.lockout

    # assertions
    def gh_args(self):
        return [c for c in self.calls if c[0] == "gh"]

    def pushes(self):
        return [c for c in self.calls if c[0] == "git" and "push" in c]

    def pr_creates(self):
        return [c for c in self.calls if c[0] == "run" and "pr-create" in c]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        C.STATE = Path(self.tmp.name)
        C.MAIN_REPO = self.tmp.name
        (C.STATE / "or-baseline-usd.txt").write_text("100.0\n")
        os.environ.pop("CONVEYOR_NOW", None)
        self.env = FakeEnv()

    def tearDown(self):
        os.environ.pop("CONVEYOR_NOW", None)
        self.tmp.cleanup()

    def queue(self, **kw):
        it = C.new_item(BR, WT, "thr_owner", **kw)
        C.save_queue({"items": [it], "meta": {}})

    def item(self):
        return C.load_queue()["items"][0]

    def tick(self):
        rc, alerts = C.tick(self.env, quiet=True)
        self.assertEqual(rc, 0)
        return alerts

    def no_forbidden(self):
        for c in self.env.gh_args():
            self.assertNotIn("merge", c, c)
            self.assertNotIn("ready", c, c)
        for c in self.env.pushes():
            for bad in ("--force", "-f", "--force-with-lease", "+" + BR):
                self.assertNotIn(bad, c, c)


class FullDrive(Base):
    def test_every_stage_transition_to_merged_verified(self):
        e = self.env
        self.queue(probe={"url": "https://carsi.com.au/new-route", "expect": 200, "control": "https://carsi.com.au/"})
        e.reviews = [fail_report(MAIN, H1), pass_report(MAIN, H2)]
        e.gates = [True]

        self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "reviewing")
        brief = Path(it["job"]["brief"]).read_text()
        self.assertIn("head_sha: " + H1, brief)
        self.assertIn("base_sha: " + MAIN, brief)
        self.assertEqual(it["job"]["argv"][-5:], [it["job"]["brief"], MAIN, H1, str(Path(self.tmp.name) / ".claude/worktrees" / f"review-{H1}"), it["job"]["report"]])

        alerts = self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "fixing")
        self.assertEqual(it["round"], 1)
        self.assertTrue(any("FAIL" in a for a in alerts), alerts)
        self.assertEqual(e.tells[-1][0], "thr_owner")
        self.assertIn("P1-BROKEN", e.tells[-1][1])
        self.assertIn(it["last_report"], e.tells[-1][1])

        self.tick()  # same head, no rebuttal: nothing new to review
        self.assertEqual(len(e.spawned), 1)

        e.heads[WT] = H2
        self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "reviewing")
        self.assertIn("P1-BROKEN", Path(it["job"]["brief"]).read_text())
        self.assertIn("Round 2", Path(it["job"]["brief"]).read_text())

        self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "gating")
        self.assertEqual(it["job"]["kind"], "gate")

        self.tick()
        self.assertEqual(self.item()["stage"], "pushing")

        self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "ci")
        self.assertEqual(e.pushes(), [("git", WT, "push", "-u", "origin", BR)])
        verify_idx = max(i for i, c in enumerate(e.calls) if c[0] == "run" and "verify" in c)
        push_idx = e.calls.index(("git", WT, "push", "-u", "origin", BR))
        self.assertLess(verify_idx, push_idx, "receipt must verify before the push")
        self.assertIn(("gh", "workflow", "run", "ci.yml", "--ref", BR), e.calls)
        self.assertIn(("gh", "workflow", "run", "security.yml", "--ref", BR), e.calls)

        e.runs = {"ci.yml": [{"databaseId": 1, "headSha": H2, "status": "in_progress", "conclusion": None}],
                  "security.yml": [{"databaseId": 2, "headSha": H2, "status": "completed", "conclusion": "success"}]}
        self.tick()
        self.assertEqual(self.item()["stage"], "ci")
        e.runs["ci.yml"][0].update(status="completed", conclusion="success")
        self.tick()
        self.assertEqual(self.item()["stage"], "ready-to-open")

        self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "opened")
        self.assertEqual(it["pr"]["number"], 999)
        self.assertEqual(len(e.pr_creates()), 1)
        self.assertIn(WT, e.pr_creates()[0])

        e.pr_view = {"state": "MERGED", "mergedAt": "x", "headRefOid": H2}
        self.tick()
        self.assertEqual(self.item()["stage"], "opened", "probe route still 404: not yet verified")
        e.http = {"https://carsi.com.au/new-route": 200, "https://carsi.com.au/": 200}
        self.tick()
        self.assertEqual(self.item()["stage"], "merged-verified")
        self.no_forbidden()

    def test_probe_needs_positive_control(self):
        self.queue(stage="opened", head=H1, pr={"number": 5}, probe={"url": "https://carsi.com.au/n", "control": "https://carsi.com.au/"})
        self.env.pr_view = {"state": "MERGED", "headRefOid": H1}
        self.env.http = {"https://carsi.com.au/n": 200, "https://carsi.com.au/": 500}
        self.tick()
        self.assertEqual(self.item()["stage"], "opened")


class CI(Base):
    def test_ci_conclusion_read_on_the_exact_sha_only(self):
        self.queue(stage="ci", head=H2, ci={"dispatched_at": 0})
        ok = {"status": "completed", "conclusion": "success"}
        self.env.runs = {"ci.yml": [dict(ok, databaseId=1, headSha=H1)], "security.yml": [dict(ok, databaseId=2, headSha=H1)]}
        self.tick()
        self.assertEqual(self.item()["stage"], "ci", "green runs on another SHA must not count")

    def test_red_ci_routes_to_builder(self):
        self.queue(stage="ci", head=H2, ci={"dispatched_at": 0})
        self.env.runs = {"ci.yml": [{"databaseId": 1, "headSha": H2, "status": "completed", "conclusion": "failure", "url": "u1"}],
                         "security.yml": [{"databaseId": 2, "headSha": H2, "status": "completed", "conclusion": "success"}]}
        self.tick()
        self.assertEqual(self.item()["stage"], "fixing")
        self.assertIn("ci.yml", self.env.tells[-1][1])


class Holds(Base):
    def ready(self, holds):
        self.queue(stage="ready-to-open", head=H1, base=MAIN, holds=holds, round=2, last_report="r.json")

    def test_founder_hold_blocks_opening_until_signed_for_this_head(self):
        self.ready(["founder-signoff:copy"])
        self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "ready-to-open")
        self.assertIn("founder-signoff:copy", it["waiting_on"])
        self.assertEqual(self.env.pr_creates(), [])
        self.assertFalse((C.STATE / "signoffs.json").exists(), "the conveyor must never write a signoff")

        (C.STATE / "signoffs.json").write_text(json.dumps([{"branch": BR, "hold": "copy", "head": H3, "note": "old"}]))
        self.tick()
        self.assertEqual(self.env.pr_creates(), [], "a signoff for another head does not satisfy the hold")

        (C.STATE / "signoffs.json").write_text(json.dumps([{"branch": BR, "hold": "copy", "head": H1, "note": "ok"}]))
        self.tick()
        self.assertEqual(self.item()["stage"], "opened")
        self.assertEqual(len(self.env.pr_creates()), 1)

    def test_lockout_hold_blocks_and_reports_which_hold(self):
        self.ready(["prod-lockout-check", "founder-signoff:copy"])
        self.env.lockout = ("BLOCKED", "CARSI_PROD_DB_READONLY_URL is not set")
        (C.STATE / "signoffs.json").write_text(json.dumps([{"branch": BR, "hold": "copy", "head": H1}]))
        self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "ready-to-open")
        self.assertIn("prod-lockout-check", it["waiting_on"])
        self.assertNotIn("founder-signoff:copy", it["waiting_on"])
        self.assertEqual(self.env.pr_creates(), [])
        self.env.lockout = ("PASS", "2 staff ok")
        self.tick()
        self.assertEqual(self.item()["stage"], "opened")

    def test_unknown_hold_never_satisfied(self):
        self.ready(["mystery"])
        self.tick()
        self.assertEqual(self.env.pr_creates(), [])

    def test_gate_verify_failure_refuses_open(self):
        self.ready([])
        self.env.verify_ok = False
        self.tick()
        self.assertEqual(self.env.pr_creates(), [])
        self.assertEqual(self.item()["stage"], "fixing")

    def test_pr_merged_outside_the_conveyor_is_adopted_and_flagged(self):
        self.ready(["prod-lockout-check"])
        self.env.mode = "dry-run"
        self.env.prs = [{"number": 910, "state": "MERGED", "url": "u910"}]
        self.env.pr_view = {"state": "MERGED", "headRefOid": H1}
        alerts = self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "opened")
        self.assertEqual(it["pr"]["number"], 910)
        self.assertTrue(any("outside the conveyor with holds NOT satisfied: prod-lockout-check" in a for a in alerts), alerts)
        self.assertEqual(self.env.pr_creates(), [])

    def test_existing_pr_is_recorded_not_duplicated(self):
        self.ready([])
        self.env.prs = [{"number": 7, "state": "OPEN", "url": "u"}]
        self.tick()
        self.assertEqual(self.env.pr_creates(), [])
        self.assertEqual(self.item()["pr"]["number"], 7)

    def test_hold_waiting_over_24h_alerts_once(self):
        self.ready(["founder-signoff:copy"])
        os.environ["CONVEYOR_NOW"] = "1000000"
        self.assertEqual(self.tick(), [])
        os.environ["CONVEYOR_NOW"] = str(1000000 + 25 * 3600)
        alerts = self.tick()
        self.assertTrue(any("founder-signoff:copy" in a for a in alerts), alerts)
        os.environ["CONVEYOR_NOW"] = str(1000000 + 26 * 3600)
        self.assertEqual(self.tick(), [])


class PushIsMerge(Base):
    """On CARSI a push alone auto-opens a ready PR that merges on green (#910, #911)."""

    def test_hold_keeps_the_branch_local_until_satisfied(self):
        self.queue(stage="pushing", head=H1, holds=["founder-signoff:copy"])
        self.tick()
        it = self.item()
        self.assertEqual(self.env.pushes(), [])
        self.assertEqual(it["stage"], "pushing")
        self.assertIn("unpushed", it["waiting_on"])
        self.assertIn("founder-signoff:copy", it["waiting_on"])
        (C.STATE / "signoffs.json").write_text(json.dumps([{"branch": BR, "hold": "copy", "head": H1}]))
        self.tick()
        self.assertEqual(self.env.pushes(), [("git", WT, "push", "-u", "origin", BR)])

    def test_lockout_hold_blocks_the_push(self):
        self.queue(stage="pushing", head=H1, holds=["prod-lockout-check"])
        self.env.lockout = ("BLOCKED", "secret malformed")
        self.tick()
        self.assertEqual(self.env.pushes(), [])
        self.assertEqual(self.env.lockout_calls, 1)

    def test_auto_pr_on_a_held_branch_is_closed_once(self):
        self.queue(stage="fixing", head=H1, reviewed_head=H1, holds=["founder-signoff:copy"])
        self.env.prs = [{"number": 911, "state": "OPEN", "url": "u911"}]
        alerts = self.tick()
        closes = [c for c in self.env.gh_args() if c[1:3] == ("pr", "close")]
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0][3], "911")
        self.assertIn("--comment", closes[0])
        self.assertTrue(any("CLOSED auto-PR #911" in a for a in alerts), alerts)
        it = self.item()
        self.assertEqual(it["stage"], "fixing")
        self.assertEqual(it["closed_prs"], [911])
        self.tick()
        self.assertEqual(len([c for c in self.env.gh_args() if c[1:3] == ("pr", "close")]), 1, "closed once, not every tick")
        self.assertEqual(self.item()["stage"], "fixing")

    def test_dry_run_alerts_but_does_not_close(self):
        self.env.mode = "dry-run"
        self.queue(stage="fixing", head=H1, reviewed_head=H1, holds=["founder-signoff:copy"])
        self.env.prs = [{"number": 911, "state": "OPEN", "url": "u911"}]
        alerts = self.tick()
        self.assertEqual([c for c in self.env.gh_args() if c[1:3] == ("pr", "close")], [])
        self.assertTrue(any("NOT yet closed" in a for a in alerts), alerts)

    def test_open_pr_before_review_alerts(self):
        self.queue(stage="fixing", head=H1, reviewed_head=H1)
        self.env.prs = [{"number": 912, "state": "OPEN", "url": "u912"}]
        alerts = self.tick()
        self.assertEqual([c for c in self.env.gh_args() if c[1:3] == ("pr", "close")], [])
        self.assertTrue(any("has not passed review + gate" in a for a in alerts), alerts)

    def test_auto_pr_after_our_push_is_adopted_quietly(self):
        self.queue(stage="ci", head=H1, ci={"dispatched_at": 0}, holds=["founder-signoff:copy"],
                   hold_state={"founder-signoff:copy": {"satisfied": "signed"}})
        (C.STATE / "signoffs.json").write_text(json.dumps([{"branch": BR, "hold": "copy", "head": H1}]))
        self.env.prs = [{"number": 913, "state": "OPEN", "url": "u913"}]
        self.assertEqual(self.tick(), [])
        it = self.item()
        self.assertEqual(it["stage"], "opened")
        self.assertEqual(it["pr"]["number"], 913)
        self.assertEqual([c for c in self.env.gh_args() if c[1:3] == ("pr", "close")], [])


class Review(Base):
    def test_fail_routes_to_coordinator_when_owner_unknown(self):
        it = C.new_item(BR, WT, None)
        C.save_queue({"items": [it], "meta": {}})
        self.env.reviews = [fail_report(MAIN, H1)]
        self.tick()
        self.tick()
        self.assertEqual(self.env.tells[-1][0], C.COORDINATOR)

    def test_malformed_report_retries_once_then_passes(self):
        self.queue()
        self.env.reviews = ["malformed", pass_report(MAIN, H1)]
        self.env.gates = [True]
        self.tick()
        self.tick()
        self.assertNotEqual(self.item()["stage"], "parked")
        self.tick()
        self.assertEqual(len(self.env.spawned), 2, "one retry of the same head")
        self.tick()
        self.assertEqual(self.item()["stage"], "gating")

    def test_malformed_twice_parks_with_alert(self):
        self.queue()
        self.env.reviews = ["malformed", ("rc", 2)]
        self.tick(); self.tick(); self.tick()
        alerts = self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "parked")
        self.assertIn("malformed twice", it["parked_reason"])
        self.assertTrue(alerts)
        self.tick()
        self.assertEqual(len(self.env.spawned), 2, "no third paid attempt")

    def test_report_for_another_head_is_malformed(self):
        self.queue()
        self.env.reviews = [pass_report(MAIN, H3), pass_report(MAIN, H3)]
        self.tick(); self.tick(); self.tick(); self.tick()
        self.assertEqual(self.item()["stage"], "parked")

    def test_rebuttal_triggers_rereview_of_same_head(self):
        self.queue()
        self.env.reviews = [fail_report(MAIN, H1), pass_report(MAIN, H1)]
        self.tick(); self.tick()
        q = C.load_queue()
        q["items"][0]["rebuttals"].append({"text": "the cookie needs ADMIN_PASSWORD; see route.ts:103", "head": H1})
        C.save_queue(q)
        self.tick()
        it = self.item()
        self.assertEqual(it["stage"], "reviewing")
        self.assertIn("ADMIN_PASSWORD", Path(it["job"]["brief"]).read_text())

    def test_dirty_tree_waits(self):
        self.queue()
        self.env.clean[WT] = False
        self.tick()
        self.assertEqual(self.env.spawned, [])

    def test_rebase_drift_tells_owner_once(self):
        self.queue()
        self.env.on_main = False
        self.tick(); self.tick()
        self.assertEqual(self.env.spawned, [])
        self.assertEqual(len([t for t in self.env.tells if "Rebase" in t[1]]), 1)
        self.env.main = OTHER
        self.tick()
        self.assertEqual(len([t for t in self.env.tells if "Rebase" in t[1]]), 2)

    def test_after_dependency_waits(self):
        a = C.new_item("fix/first", "/fake/other", "thr_a", stage="opened", pr={"number": 1, "state": "OPEN"})
        b = C.new_item(BR, WT, "thr_owner", after="fix/first")
        C.save_queue({"items": [a, b], "meta": {}})
        self.env.heads["/fake/other"] = H3
        self.env.clean["/fake/other"] = True
        self.tick()
        self.assertEqual(self.env.spawned, [])
        self.assertIn("after fix/first", C.load_queue()["items"][1]["waiting_on"])


class GateTests(Base):
    def test_gate_blocked_twice_alerts_on_second(self):
        self.queue(stage="gating", head=H1, reviewed_head=H1, last_report="r.json")
        self.env.gates = [False, False]
        self.env.reviews = [pass_report(MAIN, H2)]
        self.tick()
        self.assertEqual(self.tick(), [], "first BLOCKED: builder told, no judgement call yet")
        self.assertEqual(self.item()["stage"], "fixing")
        self.assertIn("BLOCKED", self.env.tells[-1][1])
        self.env.heads[WT] = H2
        self.tick(); self.tick()
        alerts = self.tick()
        self.assertTrue(any("BLOCKED 2 times" in a for a in alerts), alerts)


class Cap(Base):
    def test_cap_refuses_near_20(self):
        self.queue()
        self.env.spend = 118.6
        alerts = self.tick()
        self.assertEqual(self.env.spawned, [])
        self.assertEqual(self.item()["stage"], "parked")
        self.assertTrue(any("cap" in a for a in alerts))

    def test_under_cap_reviews(self):
        self.queue()
        self.env.spend = 118.4
        self.tick()
        self.assertEqual(len(self.env.spawned), 1)

    def test_failed_spend_probe_refuses(self):
        self.queue()
        self.env.spend = None
        alerts = self.tick()
        self.assertEqual(self.env.spawned, [])
        self.assertIn("spend probe failed", self.item()["waiting_on"])
        self.assertTrue(any("usage probe failed" in a for a in alerts), alerts)


class Modes(Base):
    def test_dry_run_has_no_side_effects(self):
        self.env.mode = "dry-run"
        a = C.new_item(BR, WT, "thr_owner")
        b = C.new_item("fix/p", "/fake/p", "thr_p", stage="pushing", head=H2)
        c = C.new_item("fix/r", "/fake/r", "thr_r", stage="ready-to-open", head=H2, holds=["prod-lockout-check"])
        C.save_queue({"items": [a, b, c], "meta": {}})
        self.env.on_main = False
        self.tick()
        self.env.on_main = True
        self.tick()
        self.assertEqual(self.env.spawned, [])
        self.assertEqual(self.env.tells, [])
        self.assertEqual(self.env.pushes(), [])
        self.assertEqual(self.env.lockout_calls, 0)
        items = C.load_queue()["items"]
        self.assertIn("review", items[0]["plan"])
        self.assertEqual([i["stage"] for i in items], ["waiting-builder", "pushing", "ready-to-open"])

    def test_hold_release_never_pushes_or_opens(self):
        self.env.mode = "hold-release"
        for stage in ("pushing", "ready-to-open"):
            self.queue(stage=stage, head=H1, ci={"dispatched_at": 0})
            self.tick()
            it = self.item()
            self.assertEqual(it["stage"], stage)
            self.assertIn("hold-release", it["waiting_on"])
        self.assertEqual(self.env.pushes(), [])
        self.assertEqual(self.env.pr_creates(), [])


class Lock(Base):
    def test_overlapping_tick_is_refused(self):
        self.queue()
        fh = open(C.STATE / "tick.lock", "a+")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            rc, _ = C.tick(self.env, quiet=True)
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            fh.close()
        self.assertEqual(rc, 3)
        self.assertEqual(self.env.spawned, [])
        self.assertEqual(self.item()["stage"], "waiting-builder")


class Status(Base):
    def test_status_writes_latest(self):
        self.queue(stage="fixing", round=3, spend_usd=1.25, waiting_on="builder")
        C.status(self.env)
        text = (C.STATE / "latest.md").read_text()
        self.assertIn(f"| {BR} | fixing | 3 | $1.25 | builder |", text)


if __name__ == "__main__":
    unittest.main()
