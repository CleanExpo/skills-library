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


if __name__ == "__main__":
    unittest.main()
