"""Discovery-first review (founder, 20/11/2026).

RA-8468 took 8+ serial review rounds because each round found the next instance of the same
defect class. Now every lane sweeps in parallel in discover mode (discovery_sweep.py), the
builder fixes the whole list, and ONE verdict round confirms. Three guards hold that shape:

1. A discover report is never release evidence: pr_release_gate.load_review refuses it.
2. A verdict round refuses to start without a discovery record for the merge-base, unless
   --skip-discovery names a reason, which is written into the report.
3. The sweep merges every lane's findings, tagged with the lane, grouped by class and by
   same-file overlapping title, and records the sweep only when a lane produced a report.

No network, no real codex: lanes are stubs and the sweep's launcher is replaced.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import discovery_sweep as sweep  # noqa: E402
import independent_review as runner  # noqa: E402
import pr_release_gate as gate  # noqa: E402

from test_independent_review_reviewed_at import _pass_report  # noqa: E402

KIMI, DEEPSEEK = "moonshotai/kimi-k3.1-pro", "deepseek/deepseek-v4.1-flash-1017"


def _git_repo(root: Path) -> tuple[Path, str, str]:
    repo = root / "repo"
    repo.mkdir()

    def run(*a):
        return subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True,
                              text=True).stdout.strip()

    run("init", "-q")
    run("config", "user.email", "t@example.invalid")
    run("config", "user.name", "t")
    (repo / "one.py").write_text("x = 1\n")
    run("add", "one.py")
    run("commit", "-qm", "base")
    base = run("rev-parse", "HEAD")
    (repo / "one.py").write_text("x = 2\n")
    run("commit", "-qam", "head")
    return repo, base, run("rev-parse", "HEAD")


class _RepoCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo, self.base, self.head = _git_repo(self.root)
        self.state = self.root / "discovery-state"
        env = patch.dict(os.environ, {"PR_GATE_DISCOVERY_DIR": str(self.state)})
        env.start()
        self.addCleanup(env.stop)

    def good_review(self) -> dict:
        report = _pass_report(base_sha=self.base, head_sha=self.head, reviewer_agent="codex",
                              coverage={"reviewed": ["one.py"], "not_reviewed": []})
        report["schema"] = gate.REVIEW_SCHEMA
        return report


class DiscoverReportIsNotReleaseEvidenceTests(_RepoCase):
    def _load(self, **overrides):
        report = self.good_review()
        report.update(overrides)
        path = self.root / "report.json"
        path.write_text(json.dumps(report))
        return gate.load_review(path, "claude", self.base, self.head, self.repo)

    def test_control_a_report_without_mode_or_with_verdict_mode_is_accepted(self):
        self.assertEqual(self._load()["verdict"], "PASS")
        self.assertEqual(self._load(mode="verdict")["verdict"], "PASS")

    def test_a_discover_report_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self._load(mode="discover")
        self.assertIn("never release evidence", str(caught.exception))

    def test_an_unknown_mode_is_refused_too(self):
        with self.assertRaises(ValueError) as caught:
            self._load(mode="draft")
        self.assertIn("not 'verdict'", str(caught.exception))


class VerdictNeedsDiscoveryTests(_RepoCase):
    def setUp(self):
        super().setUp()
        self.brief = self.root / "brief.md"
        self.brief.write_text("Review this.\nFAILURE-PATH INVENTORY: not applicable - test fixture")
        self.out = self.root / "out.json"
        self.briefs: list[str] = []

    def run_main(self, *extra) -> tuple[int, str]:
        def lane(brief, workdir, out, base, head):
            self.briefs.append(brief)
            report = self.good_review()
            if getattr(self, "lane_verdict", "PASS") == "FAIL":
                report.update(verdict="FAIL", blocking_findings=[
                    {"id": "F1", "severity": "P1", "title": "stub defect", "file": "one.py"}])
            out.write_text(json.dumps(report))
            return True, "stub report"

        argv = ["independent_review.py", "--brief", str(self.brief), "--repo", str(self.repo),
                "--base", self.base, "--head", self.head, "--out", str(self.out),
                "--skip-tests", "test fixture: the test step has its own suite (test_review_tests_first)", *extra]
        buf = io.StringIO()
        with patch.object(sys, "argv", argv), patch.object(runner, "SCOPE_PATHS", []), \
                patch.object(runner, "LANES", [("stub", lane)]), \
                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                code = runner.main()
            except SystemExit as exc:
                code = exc.code
        return code, buf.getvalue()

    def report(self) -> dict:
        return json.loads(self.out.read_text())

    def test_verdict_without_a_record_refuses_and_names_the_sweep(self):
        code, text = self.run_main()
        self.assertEqual(code, 3)
        self.assertEqual(self.briefs, [], "a lane ran with no discovery record")
        self.assertIn("discovery_sweep.py", text)
        self.assertFalse(self.out.exists())

    def test_verdict_with_a_record_runs_and_is_release_evidence(self):
        record = runner.write_discovery_record(self.repo, self.base, self.head,
                                               {"lanes_with_report": ["codex"]})
        code, text = self.run_main()
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.briefs), 1)
        self.assertEqual(self.report()["mode"], "verdict")
        self.assertEqual(self.report()["discovery"], {"record": str(record)})
        gate.load_review(self.out, "claude", self.base, self.head, self.repo)  # accepted

    def test_a_record_for_another_merge_base_does_not_count(self):
        path = runner.write_discovery_record(self.repo, self.base, self.head,
                                             {"lanes_with_report": ["codex"]})
        rec = json.loads(path.read_text())
        rec["merge_base"] = "f" * 40
        path.unlink()
        (self.state / f"{'f' * 40}__{path.name.split('__', 1)[1]}").write_text(json.dumps(rec))
        code, _ = self.run_main()
        self.assertEqual(code, 3)
        self.assertEqual(self.briefs, [])

    def test_a_record_with_no_lane_report_does_not_count(self):
        runner.write_discovery_record(self.repo, self.base, self.head, {"lanes_with_report": []})
        code, _ = self.run_main()
        self.assertEqual(code, 3)
        self.assertEqual(self.briefs, [])

    # UNI-3515: a verdict round runs in a detached review copy, so the record cannot be matched
    # by branch name. It is matched by history: the sweep's head must be an ancestor of (or
    # equal to) the head under review. A sibling branch on the same merge base never is.
    def _git(self, *a):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t",
                               "-c", "user.email=t@example.invalid", *a], check=True,
                              capture_output=True, text=True).stdout.strip()

    def _sibling_sweep(self) -> Path:
        """Another change on the same merge base swept its own branch; leave HEAD detached on ours."""
        self._git("checkout", "-q", "-b", "sibling", self.base)
        (self.repo / "two.py").write_text("y = 1\n")
        self._git("add", "two.py")
        self._git("commit", "-qm", "sibling change")
        sibling_head = self._git("rev-parse", "HEAD")
        record = runner.write_discovery_record(self.repo, self.base, sibling_head,
                                               {"lanes_with_report": ["codex"]})
        self._git("checkout", "-q", "--detach", self.head)
        return record

    def test_a_sibling_branchs_record_on_the_same_merge_base_does_not_count(self):
        sibling = self._sibling_sweep()
        self.assertTrue(sibling.exists())
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))
        code, text = self.run_main()
        self.assertEqual(code, 3, text)
        self.assertEqual(self.briefs, [], "a lane ran on another change's discovery record")

    def test_our_own_record_still_counts_after_fix_commits_and_alongside_a_sibling(self):
        mine = runner.write_discovery_record(self.repo, self.base, self.head,
                                             {"lanes_with_report": ["codex"]})
        self._git("checkout", "-q", "--detach", self.head)
        self._sibling_sweep()
        (self.repo / "one.py").write_text("x = 3\n")
        self._git("commit", "-qam", "fix after sweep")
        fixed = self._git("rev-parse", "HEAD")
        self.assertEqual(runner.find_discovery_record(self.repo, self.base, fixed), mine)

    def test_a_record_without_a_head_sha_does_not_count(self):
        path = runner.write_discovery_record(self.repo, self.base, self.head,
                                             {"lanes_with_report": ["codex"]})
        rec = json.loads(path.read_text())
        del rec["head_sha"]
        path.write_text(json.dumps(rec))
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))

    def test_a_record_whose_head_is_not_in_our_history_does_not_count(self):
        path = runner.write_discovery_record(self.repo, self.base, self.head,
                                             {"lanes_with_report": ["codex"]})
        rec = json.loads(path.read_text())
        rec["head_sha"] = "e" * 40
        path.write_text(json.dumps(rec))
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))

    # RA-8585 (23/11/2026, RA-8370): a plain rebase onto newer main moves the merge-base and
    # rewrites every commit id, so a sweep recorded before it matched by neither key, and a
    # full sweep ran again over commits git range-diff showed unchanged. A record now carries
    # over when every commit it swept is patch-identical in the rebased change, and the report
    # says so. One commit that differs, a merge in the swept range, or a swept commit git no
    # longer has is a refusal.
    def _sweep_then_rebase(self, *, change_patch: bool = False, fix_after: bool = False) -> Path:
        """Sweep self.head, then move the change onto a main that has moved. Leaves
        self.base / self.head naming the rebased pair and returns the pre-rebase record."""
        record = runner.write_discovery_record(self.repo, self.base, self.head,
                                               {"lanes_with_report": ["codex"]})
        self._git("checkout", "-q", "-b", "main-moved", self.base)
        (self.repo / "other.py").write_text("z = 1\n")
        self._git("add", "other.py")
        self._git("commit", "-qm", "main moved on")
        moved = self._git("rev-parse", "HEAD")
        self._git("cherry-pick", self.head)
        if change_patch:
            (self.repo / "one.py").write_text("x = 99\n")
            self._git("commit", "-qa", "--amend", "--no-edit")
        if fix_after:
            (self.repo / "one.py").write_text("x = 3\n")
            self._git("commit", "-qam", "fix after rebase")
        self.base, self.head = moved, self._git("rev-parse", "HEAD")
        return record

    def test_a_patch_identical_rebase_keeps_the_record_and_the_report_says_why(self):
        record = self._sweep_then_rebase()
        self.assertNotEqual(runner.merge_base_of(self.repo, self.base, self.head),
                            json.loads(record.read_text())["merge_base"])
        code, text = self.run_main()
        self.assertEqual(code, 0, text)
        discovery = self.report()["discovery"]
        self.assertEqual(discovery["record"], str(record))
        self.assertEqual(discovery["matched_by"], "patch-identical-after-rebase")
        self.assertEqual(discovery["swept_commits"], 1)

    def test_fix_commits_after_a_patch_identical_rebase_still_match(self):
        record = self._sweep_then_rebase(fix_after=True)
        self.assertEqual(runner.find_discovery_record(self.repo, self.base, self.head), record)

    def test_one_commit_whose_patch_changed_in_the_rebase_refuses(self):
        self._sweep_then_rebase(change_patch=True)
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))
        code, _ = self.run_main()
        self.assertEqual(code, 3)
        self.assertEqual(self.briefs, [], "a lane ran on a record whose patch changed")

    def test_a_swept_range_with_a_merge_refuses(self):
        self._git("checkout", "-q", "-b", "side", self.base)
        (self.repo / "side.py").write_text("s = 1\n")
        self._git("add", "side.py")
        self._git("commit", "-qm", "side")
        self._git("checkout", "-q", "--detach", self.head)
        self._git("merge", "-q", "--no-ff", "-m", "merge side", "side")
        runner.write_discovery_record(self.repo, self.base, self._git("rev-parse", "HEAD"),
                                      {"lanes_with_report": ["codex"]})
        self._git("checkout", "-q", "-b", "main-moved", self.base)
        (self.repo / "other.py").write_text("z = 1\n")
        self._git("add", "other.py")
        self._git("commit", "-qm", "main moved on")
        moved = self._git("rev-parse", "HEAD")
        self._git("cherry-pick", self.head)
        self.assertIsNone(runner.find_discovery_record(
            self.repo, moved, self._git("rev-parse", "HEAD")))

    def test_a_swept_commit_git_no_longer_has_refuses(self):
        record = self._sweep_then_rebase()
        rec = json.loads(record.read_text())
        rec["head_sha"] = "d" * 40
        record.write_text(json.dumps(rec))
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))

    def test_skip_discovery_runs_and_records_the_reason(self):
        code, text = self.run_main("--skip-discovery", "hotfix: sweep lanes all at quota")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.report()["mode"], "verdict")
        self.assertEqual(self.report()["discovery"], {"skipped": "hotfix: sweep lanes all at quota"})

    def test_skip_discovery_needs_a_reason(self):
        code, _ = self.run_main("--skip-discovery", "   ")
        self.assertEqual(code, 2)
        self.assertEqual(self.briefs, [])

    # UNI-3971 stage 3 (14/12/2026). On UNI-3942 one sweep of a1933bbc backed verdict rounds
    # on 45473bf0 (FAIL), 15ada706 (FAIL) and 67e78550 (PASS) by ancestry: a sweep that a
    # FAIL had already proved incomplete kept clearing new rounds. A FAIL now writes its head
    # to a ledger, and a record whose head is that head, or an ancestor of it, no longer
    # counts in either match loop. A sweep made after the FAIL, on the fix, counts again.
    def _ledger(self) -> list[dict]:
        folder = self.state / runner.FAILED_HEADS_DIR
        if not folder.exists():
            return []
        return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]

    def test_control_a_pass_writes_no_ledger_entry_and_the_record_still_counts(self):
        record = runner.write_discovery_record(self.repo, self.base, self.head,
                                               {"lanes_with_report": ["codex"]})
        code, text = self.run_main()
        self.assertEqual(code, 0, text)
        self.assertEqual(self._ledger(), [])
        self.assertEqual(runner.find_discovery_record(self.repo, self.base, self.head), record)

    def test_a_fail_rejects_the_record_for_the_failed_head(self):
        runner.write_discovery_record(self.repo, self.base, self.head,
                                      {"lanes_with_report": ["codex"]})
        self.lane_verdict = "FAIL"
        code, text = self.run_main()
        self.assertEqual(code, 0, text)  # a FAIL is a report, not a crash
        self.assertEqual([e["head_sha"] for e in self._ledger()], [self.head])
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))
        self.briefs.clear()
        self.out.unlink()  # the runner refuses to start over a leftover report
        code, text = self.run_main()
        self.assertEqual(code, 3, text)
        self.assertEqual(self.briefs, [], "a lane ran on a sweep a FAIL had disproved")
        self.assertIn("FAIL", text)
        self.assertIn(self.head, text)

    def test_a_fail_rejects_a_record_swept_on_an_ancestor_of_the_failed_head(self):
        runner.write_discovery_record(self.repo, self.base, self.head,
                                      {"lanes_with_report": ["codex"]})
        (self.repo / "one.py").write_text("x = 3\n")
        self._git("commit", "-qam", "fix after sweep")
        failed = self._git("rev-parse", "HEAD")
        self.head = failed
        self.lane_verdict = "FAIL"
        code, text = self.run_main()  # the ancestor's record let this round start
        self.assertEqual(code, 0, text)
        (self.repo / "one.py").write_text("x = 4\n")
        self._git("commit", "-qam", "second fix")
        self.head = self._git("rev-parse", "HEAD")
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head),
                          "a sweep older than the FAIL still cleared the next round")
        fresh = runner.write_discovery_record(self.repo, self.base, self.head,
                                              {"lanes_with_report": ["codex"]})
        self.assertEqual(runner.find_discovery_record(self.repo, self.base, self.head), fresh)

    def test_a_fail_also_rejects_a_patch_identical_rebased_record(self):
        old_base, old_head = self.base, self.head
        self._sweep_then_rebase()
        runner.record_failed_head(self.repo, old_base, old_head)
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head),
                          "the patch-identical loop accepted a sweep a FAIL had disproved")

    def test_an_unreadable_ledger_refuses_instead_of_reading_as_empty(self):
        runner.write_discovery_record(self.repo, self.base, self.head,
                                      {"lanes_with_report": ["codex"]})
        folder = self.state / runner.FAILED_HEADS_DIR
        folder.mkdir(parents=True)
        (folder / f"{self.head}__{self.base}.json").write_text("{not json\n")
        code, text = self.run_main()
        self.assertEqual(code, 3, text)
        self.assertEqual(self.briefs, [], "a lane ran over a ledger nobody could read")
        self.assertIn("ledger", text.lower())

    # Discovery round on 9e56505e, kind incomplete-retirement: the disproof must use the
    # same rules as the match, and any doubt must count as disproved.
    def test_a_fail_on_a_rebased_head_retires_the_pre_rebase_sweep(self):
        record = self._sweep_then_rebase()
        self.assertEqual(runner.find_discovery_record(self.repo, self.base, self.head), record)
        self.lane_verdict = "FAIL"
        code, text = self.run_main()  # the patch-identical match let this round start
        self.assertEqual(code, 0, text)
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head),
                          "a FAIL after a rebase left the pre-rebase sweep counting")
        (self.repo / "one.py").write_text("x = 5\n")
        self._git("commit", "-qam", "fix after the rebased FAIL")
        self.assertIsNone(runner.find_discovery_record(
            self.repo, self.base, self._git("rev-parse", "HEAD")))

    def test_an_ancestry_question_git_cannot_answer_counts_as_disproved(self):
        runner.write_discovery_record(self.repo, self.base, self.head,
                                      {"lanes_with_report": ["codex"]})
        runner.record_failed_head(self.repo, self.base, self.head)
        with patch.object(runner, "_is_ancestor", return_value=None):
            self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))

    def test_a_report_that_will_not_read_back_fails_the_round(self):
        runner.write_discovery_record(self.repo, self.base, self.head,
                                      {"lanes_with_report": ["codex"]})
        self.lane_verdict = "FAIL"
        with patch.object(runner, "_report_verdict", return_value=runner._UNREADABLE):
            code, text = self.run_main()
        self.assertEqual(code, 2, text)
        self.assertFalse(self.out.exists(), "an unread report was left as evidence")

    # Kind lost-update: one file per failed head, so nothing is read and rewritten.
    def test_two_fails_finishing_together_both_reach_the_ledger(self):
        self._git("checkout", "-q", "-b", "other", self.base)
        (self.repo / "two.py").write_text("y = 1\n")
        self._git("add", "two.py")
        self._git("commit", "-qm", "other change")
        other = self._git("rev-parse", "HEAD")
        real = runner.state_write.write_atomic
        nested = []

        def interleave(path, data, *a, **k):
            if not nested:  # the second FAIL lands between the first one's read and write
                nested.append(True)
                runner.record_failed_head(self.repo, self.base, other)
            return real(path, data, *a, **k)

        with patch.object(runner.state_write, "write_atomic", side_effect=interleave):
            runner.record_failed_head(self.repo, self.base, self.head)
        self.assertEqual({e["head_sha"] for e in runner.failed_heads()}, {self.head, other})

    def test_malformed_failed_head_entries_refuse_and_are_never_skipped(self):
        folder = self.state / runner.FAILED_HEADS_DIR
        good = {"head_sha": self.head, "merge_base": self.base}
        for bad in ({}, [], None, "x", {"head_sha": 123, "merge_base": self.base},
                    {**good, "merge_base": None}, {**good, "head_sha": "f" * 40}):
            with self.subTest(entry=bad):
                folder.mkdir(parents=True, exist_ok=True)
                entry = folder / f"{self.head}__{self.base}.json"
                entry.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    runner.failed_heads()
                entry.unlink()
        (folder / f"{self.head}__{self.base}.json").write_text(json.dumps(good))
        self.assertEqual(runner.failed_heads(), [good])  # control

    # Verdict round on f98e574b, P1: a second failed round replaced the report the first
    # one set aside. Every set-aside goes through set_aside, which never overwrites.
    def test_a_second_failed_round_keeps_the_first_set_aside_report(self):
        runner.write_discovery_record(self.repo, self.base, self.head,
                                      {"lanes_with_report": ["codex"]})
        first = self.out.with_name(self.out.name + ".unledgered")
        first.write_bytes(b"earlier evidence\n")
        self.lane_verdict = "FAIL"
        with patch.object(runner, "record_failed_head", side_effect=OSError("disk full")):
            code, text = self.run_main()
        self.assertEqual(code, 2, text)
        self.assertEqual(first.read_bytes(), b"earlier evidence\n")
        second = self.out.with_name(self.out.name + ".unledgered.2")
        self.assertEqual(json.loads(second.read_text())["verdict"], "FAIL")
        self.assertFalse(self.out.exists())

    def test_set_aside_never_overwrites_and_reports_where_it_went(self):
        for n, body in enumerate((b"one", b"two", b"three"), 1):
            self.out.write_bytes(body)
            with contextlib.redirect_stdout(io.StringIO()) as said:
                dest = runner.set_aside(self.out, ".unstamped")
            self.assertEqual(dest.name, self.out.name + ".unstamped" + ("" if n == 1 else f".{n}"))
            self.assertIn(str(dest), said.getvalue())
        self.assertEqual(sorted(p.read_bytes() for p in self.out.parent.glob("*.unstamped*")),
                         [b"one", b"three", b"two"])
        self.assertIsNone(runner.set_aside(self.out, ".unstamped"))

    # Verdict round on f98e574b, P2s: the disproof by patch identity must not read a doubt
    # as "not disproved", and must not ask git about a commit this clone lacks.
    def test_a_git_error_on_the_swept_range_still_disproves(self):
        record = self._sweep_then_rebase()
        rec = json.loads(record.read_text())
        swept = f"{rec['merge_base']}..{rec['head_sha']}"
        runner.record_failed_head(self.repo, self.base, self.head)
        real = runner._patch_ids
        reads = []

        def second_swept_read_fails(workdir, rev_range):
            if rev_range == swept:
                reads.append(rev_range)
                if len(reads) == 2:  # the first read is the match, the second the disproof
                    return None
            return real(workdir, rev_range)

        with patch.object(runner, "_patch_ids", side_effect=second_swept_read_fails):
            self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))
        self.assertEqual(len(reads), 2, "the disproof never re-read the swept range")

    def test_a_failed_merge_base_this_clone_lacks_disproves_without_asking_git_log(self):
        self._sweep_then_rebase()
        runner.record_failed_head(self.repo, self.base, self.head)
        real_holds = runner._holds_commit
        logged = []

        def lacks_base(workdir, sha, held):
            return False if sha == self.base else real_holds(workdir, sha, held)

        def spy(workdir, rev_range):
            logged.append(rev_range)
            return []

        with patch.object(runner, "_holds_commit", side_effect=lacks_base), \
                patch.object(runner, "_patch_identical_proof", return_value={"matched_by": "x"}), \
                patch.object(runner, "_patch_ids", side_effect=spy):
            self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))
        # Only the current change's own range is read (by the matcher, before any disproof);
        # the failed change's range is never asked about when its merge base is not here.
        self.assertEqual(logged, [f"{self.base}..{self.head}"])

    def test_a_wider_rebased_record_outranks_a_narrower_one_at_the_head(self):
        old = self._sweep_then_rebase()
        rec = json.loads(old.read_text())
        rec["lanes_with_report"] = ["codex", "cursor", "gemini"]
        old.write_text(json.dumps(rec))
        runner.write_discovery_record(self.repo, self.base, self.head,
                                      {"lanes_with_report": ["codex"]})
        self.assertEqual(runner.find_discovery_record(self.repo, self.base, self.head), old)

    # Second sweep on f1aef458, P1 (kind lost-update, third time): a FAIL on the same head
    # against another base replaced the first entry. Entries are now created, never replaced.
    def test_a_second_fail_on_the_same_head_keeps_the_first_failed_range(self):
        record = self._sweep_then_rebase(fix_after=True)
        moved = self.base
        runner.record_failed_head(self.repo, moved, self.head)
        self.assertIsNone(runner.find_discovery_record(self.repo, moved, self.head))
        rebased_patch = self._git("rev-parse", "HEAD^")
        runner.record_failed_head(self.repo, rebased_patch, self.head)
        self.assertEqual(sorted(e["merge_base"] for e in runner.failed_heads()),
                         sorted([moved, rebased_patch]))
        self.assertIsNone(runner.find_discovery_record(self.repo, moved, self.head),
                          f"the second FAIL revived {record}")

    def test_a_hidden_file_that_is_not_a_temp_file_still_refuses(self):
        folder = self.state / runner.FAILED_HEADS_DIR
        folder.mkdir(parents=True)
        (folder / f".{self.head}__{self.base}.json").write_text("{}")
        with self.assertRaises(ValueError):
            runner.failed_heads()

    def test_a_failed_ledger_write_fails_the_round(self):
        runner.write_discovery_record(self.repo, self.base, self.head,
                                      {"lanes_with_report": ["codex"]})
        self.lane_verdict = "FAIL"
        with patch.object(runner.state_write, "write_atomic",
                          side_effect=OSError("disk full")):
            code, text = self.run_main()
        self.assertNotEqual(code, 0, text)
        self.assertIn("ledger", text.lower())

    def test_discover_mode_needs_no_record_appends_the_brief_and_is_refused_as_evidence(self):
        code, text = self.run_main("--mode", "discover")
        self.assertEqual(code, 0, text)
        self.assertIn("DISCOVERY MODE", self.briefs[0])
        self.assertIn("Every input field", self.briefs[0])
        self.assertEqual(self.report()["mode"], "discover")
        # The same stub output that the verdict test accepts is refused once it came from a
        # discover run: the runner's mark is what the receipt reads.
        with self.assertRaises(ValueError) as caught:
            gate.load_review(self.out, "claude", self.base, self.head, self.repo)
        self.assertIn("never release evidence", str(caught.exception))



class DiscoveryRecordsAreImmutableTests(_RepoCase):
    """UNI-3971 stage 3. A record was named <merge-base>__<branch>.json and written with
    write_text, so a second sweep of the same branch replaced the first (a codex-only top-up
    erased the lanes an earlier sweep had) and a crash mid-write left a half record."""

    def test_a_second_sweep_never_overwrites_the_first_record(self):
        first = runner.write_discovery_record(self.repo, self.base, self.head,
                                              {"lanes_with_report": ["codex"]})
        before = first.read_bytes()
        second = runner.write_discovery_record(self.repo, self.base, self.head,
                                               {"lanes_with_report": ["codex"]})
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), before)
        ids = {json.loads(p.read_text())["sweep_id"] for p in (first, second)}
        self.assertEqual(len(ids), 2)

    def test_a_top_up_sweep_keeps_both_lanes(self):
        first = runner.write_discovery_record(self.repo, self.base, self.head,
                                              {"lanes_with_report": ["codex"]})
        top_up = runner.write_discovery_record(self.repo, self.base, self.head,
                                               {"lanes_with_report": ["gemini"]})
        rec = json.loads(top_up.read_text())
        self.assertEqual(rec["lanes_with_report"], ["codex", "gemini"])
        self.assertEqual(rec["merged_from"], [json.loads(first.read_text())["sweep_id"]])

    def test_a_sweep_of_another_head_is_not_merged(self):
        runner.write_discovery_record(self.repo, self.base, self.base,
                                      {"lanes_with_report": ["codex"]})
        rec = json.loads(runner.write_discovery_record(
            self.repo, self.base, self.head, {"lanes_with_report": ["gemini"]}).read_text())
        self.assertEqual(rec["lanes_with_report"], ["gemini"])
        self.assertEqual(rec.get("merged_from", []), [])

    def test_the_record_is_written_atomically_and_privately(self):
        calls = []
        real = runner.state_write.write_atomic

        def spy(path, data, *a, **k):
            calls.append(Path(path))
            return real(path, data, *a, **k)

        with patch.object(runner.state_write, "write_atomic", side_effect=spy):
            path = runner.write_discovery_record(self.repo, self.base, self.head,
                                                 {"lanes_with_report": ["codex"]})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].parent, path.parent)  # a temp beside it, then a link
        self.assertFalse(calls[0].exists(), "the temp file was left behind")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    # Kind lost-update, second instance: two writers that pick one record path.
    def test_two_writers_on_one_record_path_never_both_succeed(self):
        fixed = self.state / f"{self.base}__fixed__same.json"
        real = runner.state_write.write_atomic
        second = []

        def interleave(path, data, *a, **k):
            result = real(path, data, *a, **k)
            if not second:  # the other writer finishes between this temp write and its link
                second.append(True)
                runner.write_discovery_record(self.repo, self.base, self.head,
                                              {"lanes_with_report": ["gemini"]})
            return result

        with patch.object(runner, "discovery_record_path", return_value=fixed), \
                patch.object(runner.state_write, "write_atomic", side_effect=interleave):
            with self.assertRaises(FileExistsError):
                runner.write_discovery_record(self.repo, self.base, self.head,
                                              {"lanes_with_report": ["codex"]})
        self.assertEqual(json.loads(fixed.read_text())["lanes_with_report"], ["gemini"])
        self.assertEqual([p.name for p in self.state.iterdir() if p.name.startswith(".")], [])

    # Kind invalid-lanes.
    def test_a_record_with_malformed_lanes_neither_counts_nor_merges(self):
        for bad in (-1, "codex", [None], [""], ["codex", 7]):
            with self.subTest(lanes=bad):
                for p in self.state.glob("*.json"):
                    p.unlink()
                path = runner.write_discovery_record(self.repo, self.base, self.head,
                                                     {"lanes_with_report": ["codex"]})
                rec = json.loads(path.read_text())
                rec["lanes_with_report"] = bad
                path.write_text(json.dumps(rec))
                self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))
                top_up = json.loads(runner.write_discovery_record(
                    self.repo, self.base, self.head, {"lanes_with_report": ["gemini"]}).read_text())
                self.assertEqual(top_up["lanes_with_report"], ["gemini"])
        with self.assertRaises(ValueError):
            runner.write_discovery_record(self.repo, self.base, self.head,
                                          {"lanes_with_report": "codex"})

    # Kind stale-evidence.
    def test_the_match_is_the_widest_record_not_the_first_by_name(self):
        def sweep_on(branch, lanes):
            self._git("checkout", "-q", "-B", branch, self.head)
            return runner.write_discovery_record(self.repo, self.base, self.head,
                                                 {"lanes_with_report": lanes})
        sweep_on("aaa", ["codex"])
        wide = sweep_on("zzz", ["gemini"])
        self.assertEqual(json.loads(wide.read_text())["lanes_with_report"], ["codex", "gemini"])
        self.assertEqual(runner.find_discovery_record(self.repo, self.base, self.head), wide)

    # Kind filename-length.
    def test_a_long_branch_name_still_records(self):
        self._git("checkout", "-q", "-b", "a" * 200)
        path = runner.write_discovery_record(self.repo, self.base, self.head,
                                             {"lanes_with_report": ["codex"]})
        self.assertLess(len(path.name), 200)
        self.assertEqual(runner.find_discovery_record(self.repo, self.base, self.head), path)

    def _git(self, *a):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t",
                               "-c", "user.email=t@example.invalid", *a], check=True,
                              capture_output=True, text=True).stdout.strip()


class DiscoveryExistenceChecksStayLocalTests(unittest.TestCase):
    """UNI-3751 (3/12/2026). The record walk asks git about commits named by every record on
    the machine. In a partial (blob:none) clone, asking about a commit that is not local made
    git fetch it from GitHub: about a minute per failure, once per record naming it, 45 to 60
    minutes before a verdict review read any code.

    The fixture is a real partial clone whose remote logs every upload-pack call, so a lazy
    fetch is observed rather than inferred; each test ends by making one on purpose, to show
    the log can see it."""

    ABSENT = "d" * 40  # no repository holds it

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.origin, self.base, self.head = _git_repo(self.root)
        self._git(self.origin, "config", "uploadpack.allowFilter", "true")
        self._git(self.origin, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.clone = self.root / "partial"
        self._git(self.root, "clone", "-q", "--filter=blob:none", self.origin.as_uri(),
                  str(self.clone))
        self._git(self.clone, "config", "user.email", "t@example.invalid")
        self._git(self.clone, "config", "user.name", "t")
        self.fetches = self.root / "fetches.log"
        upload_pack = self.root / "upload-pack.sh"
        upload_pack.write_text(f"#!/bin/sh\necho fetch >> {shlex.quote(self.fetches.as_posix())}\n"
                               'exec git upload-pack "$@"\n')
        upload_pack.chmod(0o755)
        self._git(self.clone, "config", "remote.origin.uploadpack",
                  shlex.quote(upload_pack.as_posix()))
        env = patch.dict(os.environ, {"PR_GATE_DISCOVERY_DIR": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GIT_NO_LAZY_FETCH", None)  # the code under test must set it itself

    def _git(self, cwd, *args) -> str:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                              text=True).stdout.strip()

    def _record(self, merge_base: str, branch: str, head_sha: str) -> Path:
        path = runner.discovery_record_path(merge_base, branch, "fixture")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mode": "discover", "lanes_with_report": ["codex"],
                                    "merge_base": merge_base, "branch": branch,
                                    "head_sha": head_sha}))
        return path

    def _fetch_count(self) -> int:
        return len(self.fetches.read_text().splitlines()) if self.fetches.exists() else 0

    def _assert_the_log_sees_a_lazy_fetch(self):
        before = self._fetch_count()
        subprocess.run(["git", "-C", str(self.clone), "cat-file", "-e", f"{'c' * 40}^{{commit}}"],
                       capture_output=True)
        self.assertGreater(self._fetch_count(), before,
                           "control: this clone never lazy-fetches, so the test proves nothing")

    def _moved_main_with_the_same_change(self) -> tuple[str, str]:
        self._git(self.clone, "checkout", "-q", "-b", "main-moved", self.base)
        (self.clone / "other.py").write_text("z = 1\n")
        self._git(self.clone, "add", "other.py")
        self._git(self.clone, "commit", "-qm", "main moved on")
        moved = self._git(self.clone, "rev-parse", "HEAD")
        self._git(self.clone, "cherry-pick", self.head)
        return moved, self._git(self.clone, "rev-parse", "HEAD")

    def test_records_naming_an_absent_commit_never_fetch_and_it_is_asked_once(self):
        moved, head = self._moved_main_with_the_same_change()
        self._record(moved, "same-base", self.ABSENT)  # this merge-base: the ancestry walk
        for branch in ("a", "b", "c"):
            self._record(self.base, branch, self.ABSENT)  # another merge-base: patch-id walk
        asked, real_run = [], subprocess.run

        def spy(argv, *a, **kw):
            if any(self.ABSENT in str(part) for part in argv):
                asked.append(argv)
            return real_run(argv, *a, **kw)

        before = self._fetch_count()  # the setup's own checkout downloads a blob
        with patch.object(runner.subprocess, "run", spy):
            self.assertIsNone(runner.find_discovery_record(self.clone, moved, head))
        self.assertEqual(self._fetch_count(), before, "an existence check fetched from the remote")
        self.assertEqual(len(asked), 1, f"one absent commit was asked about again: {asked}")
        self._assert_the_log_sees_a_lazy_fetch()

    def test_a_record_on_this_merge_base_with_an_absent_head_never_fetches(self):
        self._record(self.base, "a", self.ABSENT)  # same merge-base: the ancestry walk
        self.assertIsNone(runner.find_discovery_record(self.clone, self.base, self.head))
        self.assertEqual(self._fetch_count(), 0, "the ancestry check fetched from the remote")
        self._assert_the_log_sees_a_lazy_fetch()

    def test_a_commit_only_a_fetch_could_bring_is_refused_until_it_is_fetched(self):
        # The one answer that changes: this record used to match because git downloaded the
        # swept commit mid-check. It is now refused (fail closed) until somebody fetches it.
        self._git(self.origin, "checkout", "-q", "-b", "elsewhere", self.base)
        (self.origin / "one.py").write_text("x = 2\n")
        self._git(self.origin, "commit", "-qam", "the same change, swept in another clone")
        swept = self._git(self.origin, "rev-parse", "HEAD")
        moved, head = self._moved_main_with_the_same_change()
        record = self._record(self.base, "elsewhere", swept)
        before = self._fetch_count()
        self.assertIsNone(runner.find_discovery_record(self.clone, moved, head))
        self.assertEqual(self._fetch_count(), before, "an existence check fetched from the remote")
        self._git(self.clone, "fetch", "-q", "origin", "elsewhere")
        self.assertEqual(runner.find_discovery_record(self.clone, moved, head), record)


def _finding(title, file, cls, severity="P1"):
    return {"severity": severity, "title": title, "file": file, "line": 1,
            "quoted_line": "x = 2", "reproduction": "r", "suggested_fix": "f", "class": cls}


class SweepTests(_RepoCase):
    LANES = [("codex", None), ("cursor", None), ("openrouter", None)]

    def setUp(self):
        super().setUp()
        self.brief = self.root / "brief.md"
        self.brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture")
        self.out_dir = self.root / "sweep"
        self.launched: list[dict] = []
        lanes = patch.object(runner, "LANES", self.LANES)
        lanes.start()
        self.addCleanup(lanes.stop)

    def fake_launch(self, reports: dict, mark: str = "discover"):
        """reports: job id -> (blocking, other) findings, or None for an unavailable lane."""
        def launch(cmd, env, cwd, timeout, log):
            arg = dict(zip(cmd, cmd[1:]))
            lane = arg["--lane"]
            job = lane if lane != "openrouter" else f"openrouter/{env['PR_GATE_OPENROUTER_MODEL']}"
            self.launched.append({"job": job, "mode": arg["--mode"], "timeout": timeout,
                                  "cwd_head": subprocess.run(
                                      ["git", "-C", str(cwd), "rev-parse", "HEAD"],
                                      capture_output=True, text=True).stdout.strip()})
            log.write_text("")
            found = reports.get(job)
            if found is None:
                log.write_text("codex not on PATH\n")
                return 2, "codex not on PATH"
            blocking, other = found
            Path(arg["--out"]).write_text(json.dumps({
                "schema": 1, "mode": mark, "base_sha": self.base, "head_sha": self.head,
                "reviewer_agent": job, "verdict": "FAIL" if blocking else "PASS",
                "blocking_findings": blocking, "other_findings": other}))
            return 0, ""
        return launch

    def run_sweep(self, reports, mark="discover"):
        argv = ["--brief", str(self.brief), "--base", self.base, "--head", self.head,
                "--repo", str(self.repo), "--out-dir", str(self.out_dir), "--timeout", "7",
                "--skip-tests", "test fixture: the test step has its own suite (test_review_tests_first)"]
        buf = io.StringIO()
        with patch.object(sweep, "_launch", self.fake_launch(reports, mark)), \
                contextlib.redirect_stdout(buf):
            code = sweep.main(argv)
        return code, buf.getvalue()

    def test_openrouter_runs_once_per_allowed_model(self):
        jobs = {j["id"]: j for j in sweep.plan_jobs()}
        self.assertEqual(sorted(jobs), sorted(["codex", "cursor", f"openrouter/{KIMI}",
                                               f"openrouter/{DEEPSEEK}"]))
        self.assertEqual(jobs[f"openrouter/{KIMI}"]["env"], {"PR_GATE_OPENROUTER_MODEL": KIMI})

    def test_an_unavailable_lane_gives_its_own_reason_and_is_not_a_review(self):
        def launch(cmd, env, cwd, timeout, log):
            log.write_text("[lane] openrouter unavailable: no JSON object in the response\n\n"
                           "A missing report is the finding.\nread any lane's exit code as a verdict.\n")
            return 2, "read any lane's exit code as a verdict."
        with patch.object(self, "fake_launch", lambda *a: launch):
            code, text = self.run_sweep({})
        self.assertIn("exit 2: no JSON object in the response", text)
        self.assertEqual(code, 2, text)
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))

    def test_sweep_merges_tags_and_groups_and_records(self):
        reports = {
            "codex": ([_finding("Amount accepts NaN", "pay.py", "unvalidated-amount")], []),
            f"openrouter/{KIMI}": ([_finding("NaN amount is accepted", "pay.py", "input-validation")],
                                   [_finding("Error message leaks stack trace", "api.py", "info-leak", "P2")]),
            f"openrouter/{DEEPSEEK}": ([_finding("Negative quantity accepted", "cart.py",
                                                 "Unvalidated Amount")], []),
            "cursor": None,  # unavailable: reported, not fatal
        }
        code, text = self.run_sweep(reports)
        self.assertEqual(code, 0, text)
        # every lane ran in discover mode, in a worktree at head, under the time limit
        self.assertEqual(sorted(x["job"] for x in self.launched),
                         sorted(j["id"] for j in sweep.plan_jobs()))
        self.assertTrue(all(x["mode"] == "discover" and x["timeout"] == 7 and
                            x["cwd_head"] == self.head for x in self.launched))
        merged = json.loads((self.out_dir / sweep.FINDINGS_NAME).read_text())
        self.assertEqual(merged["findings_total"], 4)
        lanes_by_title = {f["title"]: f["lane"] for g in merged["groups"] for f in g["findings"]}
        self.assertEqual(lanes_by_title["Amount accepts NaN"], "codex")
        self.assertEqual(lanes_by_title["NaN amount is accepted"], f"openrouter/{KIMI}")
        groups = sorted(sorted(f["title"] for f in g["findings"]) for g in merged["groups"])
        self.assertEqual(groups, [
            ["Amount accepts NaN", "NaN amount is accepted", "Negative quantity accepted"],
            ["Error message leaks stack trace"]])
        self.assertEqual(merged["by_class"]["unvalidated-amount"], 2)  # "Unvalidated Amount" normalised
        unavailable = [r for r in merged["lanes"] if r["status"] == "unavailable"]
        self.assertEqual([r["job"] for r in unavailable], ["cursor"])
        self.assertIn("codex not on PATH", unavailable[0]["reason"])
        self.assertIn("unavailable  cursor", text)
        records = list(self.state.glob("*.json"))
        self.assertEqual(len(records), 1)
        rec = json.loads(records[0].read_text())
        self.assertEqual(rec["merge_base"], self.base)
        self.assertEqual(sorted(rec["lanes_with_report"]),
                         sorted(["codex", f"openrouter/{KIMI}", f"openrouter/{DEEPSEEK}"]))
        self.assertIsNotNone(runner.find_discovery_record(self.repo, self.base, self.head))
        self.assertEqual(subprocess.run(["git", "-C", str(self.repo), "worktree", "list"],
                                        capture_output=True, text=True).stdout.count("\n"), 1,
                         "a lane worktree was left behind")

    def test_zero_reports_exit_nonzero_and_write_no_record(self):
        code, text = self.run_sweep({})
        self.assertEqual(code, 2, text)
        self.assertEqual(list(self.state.glob("*.json")) if self.state.exists() else [], [])
        self.assertIsNone(runner.find_discovery_record(self.repo, self.base, self.head))

    def test_a_report_not_marked_discover_is_not_merged_or_recorded(self):
        code, text = self.run_sweep({"codex": ([_finding("x", "a.py", "c")], [])}, mark="verdict")
        self.assertEqual(code, 2, text)
        merged = json.loads((self.out_dir / sweep.FINDINGS_NAME).read_text())
        self.assertEqual(merged["findings_total"], 0)
        self.assertEqual([p["job"] for p in merged["report_problems"]], ["codex"])

    def test_leftover_reports_refuse_the_sweep(self):
        self.out_dir.mkdir()
        (self.out_dir / "codex.json").write_text("{}")
        code, text = self.run_sweep({"codex": ([], [])})
        self.assertEqual(code, 3)
        self.assertEqual(self.launched, [])


if __name__ == "__main__":
    unittest.main()
