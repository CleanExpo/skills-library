"""An exemption may not quietly skip a step that runs tests (review of 1d17806)."""
import json
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

EXEMPT_DIR = SCRIPTS.parent / "ci-mirror-exempt"


class ExemptionProblemTests(unittest.TestCase):
    def test_skipping_a_test_step_without_a_declared_gap_is_refused(self):
        entry = {"reason": "needs a database", "source": "x.json"}
        self.assertIn("test_gap", mirror.exemption_problem(entry, [({"run": "npm test"}, "Test")]))

    def test_a_test_step_found_by_its_command_not_its_name(self):
        entry = {"reason": "r"}
        self.assertIsNotNone(mirror.exemption_problem(entry, [({"run": "pnpm vitest run"}, "Spine")]))

    def test_a_declared_gap_is_allowed(self):
        entry = {"reason": "r", "test_gap": True}
        self.assertIsNone(mirror.exemption_problem(entry, [({"run": "npm test"}, "Test")]))

    def test_a_provisioning_step_needs_no_declaration(self):
        entry = {"reason": "r"}
        self.assertIsNone(mirror.exemption_problem(entry, [({"run": "sudo apt-get install jq"}, "Install jq")]))

    def test_every_shipped_exemption_file_parses_and_has_reasons(self):
        for path in sorted(EXEMPT_DIR.glob("*.json")):
            for e in json.loads(path.read_text())["exempt"]:
                self.assertTrue(str(e.get("reason", "")).strip(), f"{path.name}: {e}")


class PwshStepTests(unittest.TestCase):
    """`shell: pwsh` steps run under pwsh, not bash (24/09/2026: bash died on `$x = ...`)."""

    def _run(self, script):
        import os, shutil, tempfile
        if not shutil.which("pwsh"):
            self.skipTest("pwsh is not installed here")
        root = Path(tempfile.mkdtemp())
        files = {k: root / k for k in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        for f in files.values():
            f.write_text("")
        ctx = mirror.Ctx(root, "b", "h", "br", "main")
        return mirror.run_step({"run": script, "shell": "pwsh"}, {}, {}, root, ctx,
                               dict(os.environ), files, 60)[0]

    def test_a_powershell_assignment_runs(self):
        self.assertEqual(self._run("$x = 'ok'\nWrite-Host $x"), "PASS")

    def test_a_throw_fails_the_step(self):
        self.assertEqual(self._run("throw 'red'"), "FAIL")

    def test_a_failing_native_exit_code_fails_the_step(self):
        self.assertEqual(self._run("& pwsh -NoProfile -Command 'exit 3'"), "FAIL")


if __name__ == "__main__":
    unittest.main()
