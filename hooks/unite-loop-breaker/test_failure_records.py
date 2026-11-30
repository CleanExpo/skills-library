"""What counts as a failure, which record it goes to, and which record Stop names (UNI-3663).

On 30/11/2026 one ledger record refused Stop in at least five sessions. Three defects made it: the
PR-checks command exits 8 while checks are still running, and that was counted as a failure; the
number in the command became <n>, so PR 2740 and PR 2741 were one command failing twice; and Stop
decided from that record but printed an older one.

Every case runs guard.py as a process with HOME, USERPROFILE and CLAUDE_PLUGIN_DATA in a temporary
folder, so no real ledger is read or written. UNITE_GUARD_PY selects another guard.py.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD = Path(os.environ.get("UNITE_GUARD_PY") or HERE / "plugin" / "scripts" / "guard.py")
LEDGER = "unite-loop-ledger.json"
CWD = "/work/repo"
CHECKS = "gh pr checks 2740 --repo CleanExpo/RestoreAssist"
OTHER = "gh pr checks 2741 --repo CleanExpo/RestoreAssist"
LINK = "https://github.com/CleanExpo/RestoreAssist/actions/runs/46307296279/job/141485462091"
PENDING = "Exit code 8\nUnit Tests shard 1/4\tpending\t0\t%s\t\nQuality Checks\tpass\t6m8s\t%s\t" % (LINK, LINK)
FAILED = "Exit code 1\nUnit Tests shard 1/4\tfail\t2m1s\t%s\t\nQuality Checks\tpass\t6m8s\t%s\t" % (LINK, LINK)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.folder = self.home / ".claude" / "plugins" / "data" / "unite-loop-breaker-unite-group"
        self.folder.mkdir(parents=True)
        self.write({})

    def write(self, attempts, hypotheses=(), seq=0):
        (self.folder / LEDGER).write_text(json.dumps(
            {"attempts": attempts, "hypotheses": list(hypotheses), "sessions": {}, "seq": seq}), encoding="utf-8")

    def attempts(self):
        return json.loads((self.folder / LEDGER).read_text(encoding="utf-8"))["attempts"]

    def open_fails(self):
        return sorted((r["cmd"], r["fails"]) for r in self.attempts().values() if not r.get("resolved"))

    def hook(self, mode, **data):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), CLAUDE_PLUGIN_DATA=str(self.folder))
        return subprocess.run([sys.executable, "-B", str(GUARD), mode], env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=60, input=json.dumps(dict({"session_id": "s", "cwd": CWD}, **data)))

    def fails(self, cmd, error, **more):
        return self.hook("post-bash", hook_event_name="PostToolUseFailure", tool_name="Bash",
                         tool_input={"command": cmd}, error=error, **more)

    def returns(self, cmd, **resp):
        return self.hook("post-bash", hook_event_name="PostToolUse", tool_name="Bash", tool_input={"command": cmd},
                         tool_response=dict({"stdout": "", "stderr": "", "interrupted": False}, **resp))

    def denied(self, cmd):
        return '"deny"' in self.hook("pre-bash", tool_name="Bash", tool_input={"command": cmd}).stdout


class PendingIsNotAFailure(Case):
    # The forms seen in saved transcripts, and the ways one plain command is usually wrapped.
    ONLY_CHECKS = [CHECKS, OTHER, "gh pr checks", "gh pr checks 13 -R CleanExpo/Restoration-World", "gh.exe pr checks 5",
                   "gh pr checks 2740 --repo CleanExpo/RestoreAssist 2>&1", "gh pr checks 5 > out.txt 2>&1",
                   "wsl.exe -d Ubuntu --cd /home/someone/rel -- gh pr checks 8 --repo CleanExpo/Restoration-World",
                   "wsl.exe --cd /home/someone/rel -- gh pr checks 1411", "wsl -u someone --distribution Ubuntu -- gh pr checks 5", "cd /d/Unite-Group && gh pr checks 1340",
                   'cd "/c/Users/A Name/.claude"; gh pr checks 244', "GH_PAGER=cat gh pr checks 5",
                   "gh pr -R CleanExpo/CARSI checks 1065", "gh pr checks 5 --required --watch --interval 30",
                   "gh pr checks 'my branch; draft'", "gh pr checks 5 \\\n  --repo CleanExpo/CARSI"]
    # Exit 8 here is another program's, or something before the checks may have failed.
    NOT_ONLY_CHECKS = ["git push origin main", "gh pr view 5", "gh pr checks 5; git push origin main",
                       "gh pr checks 5 && git push origin main", "git push origin main; gh pr checks 5",
                       "npm test; gh pr checks 5", "gh pr checks 5 | git patch-id", "gh pr checks 5 || make x",
                       "git push origin main\ngh pr checks 5", "git commit -m 'run gh pr checks 5'",
                       "make x NOTE='gh pr checks 5'", "make x NOTE=gh pr checks 5", "gh pr checks 5 & git push",
                       "gh pr checks-all 5", "gh pr checks 5 > >(make x)", "gh pr checks 5 `make x`",
                       'gh pr checks 5 "`make x`"', 'gh pr checks 5 "$(make x)"', "cd `make x` && gh pr checks 5",
                       "gh pr checks 5 $(make x)", "bash -c 'npm test; gh pr checks 5'", "gh pr checks 5 'open quote",
                       # Review of 5dbd1b34: an option of wsl that runs another program before the "--".
                       "wsl.exe --exec bash -c 'exit 8' -- gh pr checks 5", "wsl.exe -e git -- gh pr checks 5",
                       "wsl.exe git push -- gh pr checks 5", "wsl.exe -d Ubuntu git push -- gh pr checks 5",
                       "wsl.exe --shell-type login -- gh pr checks 5", "wsl.exe -- git push -- gh pr checks 5",
                       "wsl.exe --cd /x -e git -- gh pr checks 5", "wsl.exe -- wsl.exe -e git -- gh pr checks 5",
                       # wsl gives what follows "--" to a second shell, which reads what the quotes hid from the first.
                       "wsl.exe -- gh pr checks 5 ';' git push", "wsl.exe -- gh pr checks '$(git push)'",
                       'wsl.exe -- gh pr checks "5; git push"', "wsl.exe -- gh pr checks 5 $X", "wsl.exe -- gh pr checks '`git push`'"]

    def test_checks_pending_adds_no_failure(self):
        for cmd in self.ONLY_CHECKS:
            for event in ("failure", "response"):
                with self.subTest(cmd=cmd, event=event):
                    self.write({})
                    p = self.fails(cmd, PENDING) if event == "failure" else self.returns(cmd, exit_code=8)
                    self.assertEqual((p.returncode, p.stdout, self.attempts()), (0, "", {}))

    def test_two_pending_readings_neither_deny_nor_refuse_stop(self):
        for cmd in (CHECKS, OTHER, CHECKS):
            self.fails(cmd, PENDING)
        self.assertFalse(self.denied(CHECKS))
        self.assertEqual(self.hook("stop").returncode, 0)

    def test_a_failed_check_still_adds_a_failure(self):
        self.fails(CHECKS, FAILED)
        self.returns(CHECKS, exit_code=1)
        self.assertEqual(self.open_fails(), [(CHECKS, 2)])
        self.assertTrue(self.denied(CHECKS))

    def test_any_other_exit_code_is_a_failure(self):
        for error in ("Exit code 1\n", "Exit code 80\nx", "Exit code 18\nx", "Exit code 4\ngh auth login", "", "x\nExit code 8\n",
                      "Command timed out\nExit code 8", "Exit code 1\nExit code 8\n" + PENDING, "Exit code 08\nx", "Exit code 8.5\nx",
                      "Exit code " + "8" * 5000 + "\nx"):  # review of 5dbd1b34: int() refused 5000 digits, so nothing was recorded
            with self.subTest(error=error):
                self.write({})
                self.fails(CHECKS, error)
                self.assertEqual(self.open_fails(), [(CHECKS, 1)])

    def test_an_unreadable_exit_code_in_the_response_is_a_failure(self):
        for code in (8.9, float("inf"), float("nan"), "8" * 5000, "x", True, [8]):
            with self.subTest(code=str(code)[:20]):
                self.write({})
                self.returns(CHECKS, exit_code=code)
                self.assertEqual(self.open_fails(), [(CHECKS, 1)])

    def test_an_interrupted_reading_is_a_failure(self):
        self.fails(CHECKS, PENDING, is_interrupt=True)
        self.returns(CHECKS, exit_code=8, interrupted=True)
        self.assertEqual([f for _, f in self.open_fails()], [2])

    def test_exit_8_from_anything_else_is_a_failure(self):
        for cmd in self.NOT_ONLY_CHECKS:
            for event in ("failure", "response"):
                with self.subTest(cmd=cmd, event=event):
                    self.write({})
                    self.fails(cmd, PENDING) if event == "failure" else self.returns(cmd, exit_code=8)
                    self.assertEqual(self.open_fails(), [(cmd, 1)])

    def test_pending_is_not_a_pass(self):
        self.fails(CHECKS, FAILED)
        self.fails(CHECKS, PENDING)
        self.assertEqual(self.open_fails(), [(CHECKS, 1)], "still open: a pending check clears nothing")
        self.returns(CHECKS)
        self.assertEqual(self.open_fails(), [], "a pass clears it")


class OneKeyPerCommand(Case):
    # Two objects: the number is the only difference. Commands that really ran, or the same shape.
    PAIRS = [(CHECKS, OTHER), ("gh pr checks 315", "gh pr checks 316"),
             ("gh run view 46310660795", "gh run view 46310660803"), ("gh api repos/o/r/pulls/2740", "gh api repos/o/r/pulls/2741"),
             ("gh pr view https://github.com/o/r/pull/2740", "gh pr view https://github.com/o/r/pull/2741"),
             ("git push origin uni-3663", "git push origin uni-3664"),
             ("git cat-file -t 0000000000000000000000000000000000000001", "git cat-file -t 0000000000000000000000000000000000000003"),
             ("git log --since=2025-11-30", "git log --since=2026-11-30"),
             ("echo %s; gh pr checks 2740" % ("x" * 400), "echo %s; gh pr checks 2741" % ("x" * 400))]

    def test_two_numbers_are_two_records(self):
        for one, two in self.PAIRS:
            with self.subTest(pair=(one[-60:], two[-60:])):
                self.write({})
                self.fails(one, "Exit code 1\nx")
                self.fails(two, "Exit code 1\nx")
                self.assertEqual(self.open_fails(), sorted([(one, 1), (two, 1)]))

    def test_one_failure_each_is_not_a_repeat(self):
        for cmd in (CHECKS, OTHER):
            self.fails(cmd, FAILED)
        self.assertEqual([self.denied(CHECKS), self.denied(OTHER), self.hook("stop").returncode], [False, False, 0])

    def test_a_pass_for_one_number_does_not_clear_the_other(self):
        for cmd in (CHECKS, OTHER):
            self.fails(cmd, FAILED)
        self.returns(OTHER)
        self.assertEqual(self.open_fails(), [(CHECKS, 1)])

    def test_the_same_command_is_still_one_record(self):
        for one, two in [(CHECKS, CHECKS), ("git show b1401993b", "git show 841f8388d"),
                         ('gh pr view "2740"', "gh  pr view 2740"), ("FOO=1 git push", "FOO=2 git push")]:
            with self.subTest(pair=(one, two)):
                self.write({})
                self.fails(one, "Exit code 1\nx")
                self.fails(two, "Exit code 1\nx")
                self.assertEqual([f for _, f in self.open_fails()], [2])
                self.assertTrue(self.denied(two))

    def old_record(self, fails=2):
        """The record of 30/11/2026, as the guard before UNI-3663 stored it."""
        now = int(time.time())
        self.write({"repo::gh pr checks <n> --repo cleanexpo/restoreassist::unknown": {
            "repo": "repo", "cmd": CHECKS, "norm": "gh pr checks <n> --repo cleanexpo/restoreassist", "cls": "unknown",
            "fails": fails, "first_ts": now, "last_ts": now, "seq": 379, "errors": ["x"], "resolved": None}}, seq=379)

    def test_a_record_stored_with_the_old_key_binds_its_own_command_only(self):
        self.old_record()
        self.assertEqual((self.denied(CHECKS), self.denied(OTHER)), (True, False))

    def test_a_record_stored_with_the_old_key_is_cleared_by_its_own_command_only(self):
        self.old_record()
        self.returns(OTHER)
        self.assertEqual(self.open_fails(), [(CHECKS, 2)])
        self.returns(CHECKS)
        self.assertEqual(self.open_fails(), [])

    def test_a_new_failure_adds_to_the_record_stored_with_the_old_key(self):
        self.old_record(fails=1)
        self.fails(OTHER, FAILED)
        self.fails(CHECKS, FAILED)
        self.assertEqual(self.open_fails(), [(CHECKS, 2), (OTHER, 1)])

    def test_another_class_is_another_record(self):
        self.fails(CHECKS, "Exit code 1\nx")
        self.fails(CHECKS, "Exit code 1\ngh: HTTP 403: Forbidden")
        self.assertEqual(sorted((r["cls"], r["fails"]) for r in self.attempts().values()), [("auth", 1), ("unknown", 1)])


class StopNamesTheRecordThatBlocks(Case):
    def records(self, *fails_and_seq, **over):
        now = int(time.time())
        return {"repo::cmd%d::c%d" % (seq, seq): dict(
            {"repo": "repo", "cmd": "git push origin branch%d" % seq, "norm": "git push origin branch%d" % seq, "cls": "c%d" % seq,
             "fails": fails, "first_ts": now - (1000 - seq) * 86400, "last_ts": now, "seq": seq, "errors": ["x"], "resolved": None},
            **over) for fails, seq in fails_and_seq}

    def stop(self, attempts, hypothesis=None):
        self.write(attempts, [{"ts": 1, "seq": hypothesis, "text": "t | t"}] if hypothesis else [], seq=999)
        p = self.hook("stop")
        if p.returncode == 0:
            return None
        self.assertEqual(p.returncode, 2)
        reason = json.loads(p.stdout)["reason"]
        self.assertEqual(p.stderr.strip(), reason)
        return reason

    def named(self, attempts, hypothesis=None):
        """The records the Stop message names: by class, by command and by record number."""
        reason = self.stop(attempts, hypothesis)
        if reason is None:
            return None
        seqs = [r["seq"] for r in attempts.values()]
        by = [[s for s in seqs if t % s in reason] for t in ("(c%d,", "branch%d)", "record %d,")]
        self.assertEqual(by, [by[0]] * 3, reason)
        return by[0]

    def test_the_newest_failure_is_named_not_the_one_with_most_failures(self):
        # 30/11/2026: seq 22 (3 failures) was named, seq 379 (2 failures) had caused the block.
        self.assertEqual(self.named(self.records((3, 22), (2, 379))), [379])
        self.assertEqual(self.named(self.records((2, 379), (3, 22))), [379])

    def test_the_named_record_is_the_one_a_hypothesis_must_answer(self):
        both = self.records((3, 22), (2, 379))
        for hypothesis, want in ((21, [379]), (23, [379]), (378, [379]), (380, None)):
            with self.subTest(hypothesis=hypothesis):
                self.assertEqual(self.named(both, hypothesis), want)

    def test_every_order_and_count_names_the_newest(self):
        for a, b, c in ((2, 3, 4), (4, 3, 2), (3, 4, 2), (2, 2, 2)):
            with self.subTest(fails=(a, b, c)):
                self.assertEqual(self.named(self.records((a, 100), (b, 200), (c, 300))), [300])

    def test_a_record_that_does_not_bind_is_never_named(self):
        attempts = dict(self.records((2, 22)), **self.records((1, 379)))  # one failure is not a repeat
        attempts.update(self.records((5, 380), reassess_on=time.time() + 86400))  # parked
        attempts.update(self.records((5, 381), resolved=1))
        attempts.update(self.records((5, 382), repo="elsewhere", last_ts=1))
        self.assertEqual(self.named(attempts), [22])
        self.assertEqual(self.named(attempts, 23), None, "a newer record that does not bind cannot cause a block")

    def test_a_long_command_is_cut_and_stays_on_one_line(self):
        attempts = self.records((2, 379), cmd="git push\n  origin " + "x" * 5000)
        reason = self.stop(attempts)
        self.assertIn("git push origin xxx", reason)
        self.assertLess(len(reason), 1000)
        self.assertNotIn("\n", reason)


class MutantsAreCaught(unittest.TestCase):
    """The cases above must be able to fail: each mutant of guard.py breaks at least one."""

    MUTANTS = (  # (label, class that must fail, anchor, replacement); each anchor must occur exactly once
        ("pending is a failure", "PendingIsNotAFailure", "    return code == PENDING_EXIT and", "    return False and"),
        ("pending is a pass", "PendingIsNotAFailure", "    if failed is None:", "    if False:"),
        ("a failed check is pending too", "PendingIsNotAFailure", "    return code == PENDING_EXIT and", "    return bool(code) and"),
        ("exit 8 of any command is pending", "PendingIsNotAFailure", " and bool(PENDING_CMD.match(cmd))", ""),
        ("any command that begins with the checks", "PendingIsNotAFailure", r'\s*\Z")  # nothing after it', '")'),
        ("any command that contains the checks", "PendingIsNotAFailure", r'r"\A\s*(?:cd"', 'r"(?s).*?(?:cd"'),
        ("an interrupted reading is pending", "PendingIsNotAFailure", " and not interrupted", ""),
        ("an exit code anywhere in the text", "PendingIsNotAFailure", r'r"\AExit code', 'r"Exit code'),
        ("any option of wsl", "PendingIsNotAFailure", '(?:-d|--distribution|-u|--user|--cd)', '-{1,2}[a-z]+'),
        ("quoted text after the -- of wsl", "PendingIsNotAFailure", "_gh(_WORD)", "_gh(_ARG)"),
        ("anything before the -- of wsl", "PendingIsNotAFailure", '"(?:(?:-d|--distribution|-u|--user|--cd)" + _SP + _ARG',
         '"(?:" + _ARG'),
        ("an infinite exit code is lost", "PendingIsNotAFailure", "(TypeError, ValueError, OverflowError)", "(TypeError, ValueError)"),
        ("an exit code is read as a number", "PendingIsNotAFailure", "str(resp[key])", "str(code)"),
        ("substitution in a quoted argument", "PendingIsNotAFailure", r'\"[^\"`$\\]*\"', r'\"[^\"]*\"'),
        ("numbers share a key again", "OneKeyPerCommand", '    c = HEX.sub("<sha>", c)',
         '    c = re.sub(r"\\b\\d{4,}\\b", "<n>", HEX.sub("<sha>", c))'),
        ("a long number is a commit hash", "OneKeyPerCommand", r"(?=[0-9a-f]*[a-f])", ""),
        ("commit hashes get a key each", "OneKeyPerCommand", '    c = HEX.sub("<sha>", c)', "    pass"),
        ("only the start of a command is its key", "OneKeyPerCommand", 'WS.sub(" ", c).lower()', 'WS.sub(" ", c).lower()[:300]'),
        ("a stored key decides which command a record is", "OneKeyPerCommand",
         'normalize(r.get("cmd")) == norm', 'r.get("norm") == norm'),
        ("a failure goes to the key, not to the command's record", "OneKeyPerCommand",
         'if r.get("cls") == cls and same_command', 'if False and same_command'),
        ("a record of any class takes the failure", "OneKeyPerCommand", 'if r.get("cls") == cls and same_command', 'if same_command'),
        ("Stop names the record with most failures", "StopNamesTheRecordThatBlocks",
         "    r = newest(live)", "    r = live[0]"),
        ("Stop decides from the record with most failures", "StopNamesTheRecordThatBlocks",
         "    return max(live, key=", "    return live[0] if live else max(live, key="),
        ("Stop ignores the hypothesis", "StopNamesTheRecordThatBlocks", '    if last_h > r.get("seq", 0):', "    if False:"),
        ("Stop leaves the command out", "StopNamesTheRecordThatBlocks", 'WS.sub(" ", r.get("cmd") or "")[:120]', '""'),
    )

    @staticmethod
    def run_class(name, guard):
        p = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "-f", name], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300, env=dict(os.environ, UNITE_GUARD_PY=str(guard)))
        last = (p.stderr.strip().splitlines() or [""])[-1]
        return p.returncode, last

    def test_each_mutant_is_caught(self):
        source = GUARD.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            for i, (label, suite, anchor, replacement) in enumerate(self.MUTANTS):
                with self.subTest(mutant=label):
                    self.assertEqual(source.count(anchor), 1, "anchor must occur exactly once")
                    path = Path(tmp) / ("guard_%d.py" % i)
                    path.write_text(source.replace(anchor, replacement), encoding="utf-8")
                    compile(path.read_text(encoding="utf-8"), str(path), "exec")
                    code, last = self.run_class(suite, path)
                    self.assertTrue(code == 1 and last.startswith("FAILED (failures="), "not caught: %s" % last)
                    self.assertNotIn("errors=", last)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    unittest.main()
