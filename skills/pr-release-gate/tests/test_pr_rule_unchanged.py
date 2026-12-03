"""The shared merge rule says exactly what it said before the pull-request owner build (UNI-3748, AC-11).

fixtures/pr_owner/payload-pr*.json are scrubbed, read-only GitHub payloads for the pull
requests open on 3 December 2026. recorded-rule-outputs.json is what evaluate() and
verdict() said about each on the unedited code at 20f91703, captured before the first edit.
The owner may only take a pull request OFF the ready list, so the rule's answers must not move.

Faked: pr_merge_ready.fetch (it answers from the payload) and gh (any call fails the test).
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "scripts"
FIXTURES = TESTS / "fixtures" / "pr_owner"
sys.path.insert(0, str(TESTS))
import strict_main  # noqa: E402


def load_rule(path: Path):
    spec = importlib.util.spec_from_file_location("pr_merge_ready_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(SCRIPTS))
    return mod


def payloads() -> dict:
    return {str(d["number"]): d for d in
            (json.loads(p.read_text()) for p in sorted(FIXTURES.glob("payload-pr*.json")))}


def replay(rule) -> dict:
    """Both answers of the rule for every captured payload, from fresh copies each time."""
    out = {}
    for number, payload in payloads().items():
        f = payload["fetch"]

        def read():
            return tuple(copy.deepcopy(f[k]) for k in ("pull", "check_runs", "statuses", "workflow_runs"))

        pull, runs, statuses, workflow_runs = read()
        hard, pending = rule.evaluate(pull, runs, statuses, workflow_runs=workflow_runs)
        with mock.patch.object(rule, "fetch", lambda repo, pr, publisher=None: read()), \
                mock.patch.object(rule, "gh", side_effect=AssertionError("the replay must not read GitHub")):
            state, head, blockers = rule.verdict(payload["repo"], int(number))
        out[number] = {"evaluate": {"hard": hard, "pending": pending},
                       "verdict": {"state": state, "head": head, "blockers": blockers}}
    return out


class RuleUnchanged(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.recorded = json.loads((FIXTURES / "recorded-rule-outputs.json").read_text())

    def test_every_recorded_pull_request_has_its_payload(self):
        self.assertEqual(sorted(payloads()), sorted(self.recorded["outputs"]))
        self.assertGreaterEqual(len(self.recorded["outputs"]), 6, "the captured set must not shrink")

    def test_evaluate_and_verdict_replay_identically(self):
        got = replay(load_rule(SCRIPTS / "pr_merge_ready.py"))
        for number, want in self.recorded["outputs"].items():
            with self.subTest(pr=number):
                self.assertEqual(got[number], want)

    def test_a_changed_rule_is_noticed(self):
        # Planted mutant: a copy of the rule that stops treating a failed check as a blocker.
        source = (SCRIPTS / "pr_merge_ready.py").read_text()
        old = 'hard.append(f"check {r[\'conclusion\']}: {r[\'name\']}")'
        self.assertEqual(source.count(old), 1, "planting failed: the mutated line moved")
        with tempfile.TemporaryDirectory() as tmp:
            mutant = Path(tmp) / "pr_merge_ready.py"
            mutant.write_text(source.replace(old, "pass"))
            got = replay(load_rule(mutant))
        self.assertNotEqual(got, self.recorded["outputs"])


if __name__ == "__main__":
    strict_main.main()
