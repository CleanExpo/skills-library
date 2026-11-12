"""The ollama lane is gone, and its name can only deny (21/10/2026).

Founder ruling: remove Ollama entirely. lane_ollama() was deleted, but a review found the
runner still describing ollama as the last-resort fallback. These tests pin the removal:
--lane ollama is refused as unknown, and no lane listing offers it. They also pin the one
narrow job "ollama" keeps in REASONING_ONLY_LANES: a mutation-control PASS carrying a
`mutants` record from an ollama-labelled reviewer is refused. Nothing here claims any other
part of an ollama-labelled report is refused; that is not what the gate does.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import independent_review as runner  # noqa: E402
import pr_release_gate as gate  # noqa: E402

MUTANT = {"mutants": [{"file": "a.py", "planted": "x", "test_command": "t",
                       "exit_under_mutant": 1, "exit_restored": 0}]}


def _run(*args):
    env = {"HOME": os.environ.get("HOME", "/tmp"), "PATH": os.environ.get("PATH", ""), "TERM": "dumb"}
    return subprocess.run([sys.executable, str(SCRIPTS / "independent_review.py"), *args],
                          capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)


class OllamaLaneRemovedTests(unittest.TestCase):
    def test_no_ollama_lane_function(self):
        self.assertFalse(hasattr(runner, "lane_ollama"))
        self.assertNotIn("ollama", runner._LANE_FUNCS)

    def test_list_lanes_does_not_offer_ollama(self):
        r = _run("--list-lanes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("codex", r.stdout)  # positive control: the listing is real
        self.assertNotIn("ollama", r.stdout.lower())

    def test_selecting_ollama_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            brief = Path(d) / "brief.md"
            brief.write_text("FAILURE-PATH INVENTORY: not applicable - test fixture brief")
            out = Path(d) / "report.json"
            r = _run("--lane", "ollama", "--brief", str(brief), "--base", "a" * 40,
                     "--head", "b" * 40, "--repo", d, "--out", str(out))
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("unknown lane(s): ollama", r.stderr)
            self.assertFalse(out.exists())

    def test_ollama_mutation_pass_with_a_mutant_record_is_refused(self):
        for check in (runner._mutant_record_problem, gate.mutant_record_problem):
            problem = check(MUTANT, {"a.py"}, "ollama/qwen3")
            self.assertIsNotNone(problem)
            self.assertIn("reasoning-only", problem)
            # Control: the same record from a shell lane is not refused as reasoning-only,
            # so the refusal above comes from the reviewer name, not from the record.
            self.assertNotIn("reasoning-only", check(MUTANT, {"a.py"}, "codex/gpt-5") or "")


if __name__ == "__main__":
    unittest.main()
