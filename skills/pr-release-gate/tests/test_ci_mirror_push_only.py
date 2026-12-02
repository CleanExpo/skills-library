"""A push-only workflow is named and counted, never silently dropped (26/10/2026).

Unite-Group's ci.yml runs on `push` only. The mirror kept only pull_request workflows and
skipped ci.yml without a line, so #1278 passed locally on 3 steps and GitHub failed its
commit-message guard, one of the 20 jobs nobody had mirrored.
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import mirror_state  # noqa: E402,F401


def tearDownModule():
    mirror.discard_scratch()


PUSH_ONLY = "on:\n  push:\n  workflow_dispatch:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: exit 1\n"
PR = "on: pull_request\njobs:\n  b:\n    runs-on: ubuntu-latest\n    steps:\n      - name: ok\n        run: \"true\"\n"


def _git(d, *a):
    subprocess.run(["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t", *a],
                   check=True, capture_output=True)


def _run(workflows: dict) -> dict:
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["git", "init", "-q", "-b", "main", d], check=True)
        (Path(d) / "a.txt").write_text("1")
        _git(d, "add", ".")
        _git(d, "commit", "-qm", "base")
        _git(d, "checkout", "-qb", "feat/x")
        wf = Path(d) / ".github" / "workflows"
        wf.mkdir(parents=True)
        for name, body in workflows.items():
            (wf / name).write_text(body)
        _git(d, "add", ".")
        _git(d, "commit", "-qm", "change")
        head = subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], check=True,
                              capture_output=True, text=True).stdout.strip()
        out = Path(d) / "report.json"
        code = mirror._mirror(SimpleNamespace(base="main", only=None), Path(d), head, out)
        report = json.loads(out.read_text())
        report["exit"] = code
        return report


class PushOnlyTests(unittest.TestCase):
    def test_a_failing_push_only_workflow_fails_the_mirror(self):
        # #1315 (28/10/2026): a counted-but-unrun ci.yml let a red PR through.
        r = _run({"ci.yml": PUSH_ONLY, "pr.yml": PR})
        rows = [x for x in r["results"] if x["workflow"] == "ci.yml"]
        self.assertIn("FAIL", [x["status"] for x in rows])
        self.assertEqual(r["push_unmirrored"], 0)
        self.assertEqual((r["verdict"], r["exit"]), ("FAIL", 1))

    def test_a_passing_push_only_workflow_is_run_and_passes(self):
        body = PUSH_ONLY.replace("run: exit 1", "name: ok\n        run: \"true\"")
        r = _run({"ci.yml": body})
        rows = [x for x in r["results"] if x["workflow"] == "ci.yml"]
        self.assertEqual([x["status"] for x in rows], ["PASS"])
        self.assertEqual((r["verdict"], r["exit"]), ("PASS", 0))

    def test_push_branch_filter_that_excludes_the_branch_is_not_reported(self):
        body = PUSH_ONLY.replace("  push:\n", "  push:\n    branches: [main]\n")
        r = _run({"ci.yml": body, "pr.yml": PR})
        self.assertEqual(r["push_unmirrored"], 0)
        # push_unmirrored is always 0 now, so it cannot show the filter worked. The excluded
        # workflow (its job is `exit 1`) must not run at all, and only pr.yml executes.
        self.assertEqual([x for x in r["results"] if x["workflow"] == "ci.yml"], [])
        self.assertEqual((r["verdict"], r["exit"]), ("PASS", 0))
        self.assertIn("pr.yml", {x["workflow"] for x in r["results"]})

    def test_push_applies_filters(self):
        self.assertTrue(mirror.push_applies({}, ["a"], "feat/x"))
        self.assertFalse(mirror.push_applies({"branches-ignore": ["feat/**"]}, ["a"], "feat/x"))
        self.assertFalse(mirror.push_applies({"tags": ["v*"]}, ["a"], "feat/x"))
        self.assertFalse(mirror.push_applies({"paths": ["docs/**"]}, ["src/a.ts"], "feat/x"))
        self.assertFalse(mirror.push_applies({"paths-ignore": ["**.md"]}, ["README.md"], "feat/x"))


if __name__ == "__main__":
    unittest.main()
