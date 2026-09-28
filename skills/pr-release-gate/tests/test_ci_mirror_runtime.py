"""A provisioned `.venv-py<version>` wins over a bare interpreter (UNI-2796, 28/09/2026).

The replay SKIPs setup steps, so a bare pinned interpreter has none of the job's
packages. Pi-Dev-Ops pins 3.12 in ci.yml and 3.11 in smoke_test.yml.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402

CTX = SimpleNamespace(sub=lambda text: text)
STEP = {"uses": "actions/setup-python@v5", "with": {"python-version": "3.99"}}


class PinnedVenvTests(unittest.TestCase):
    def test_pinned_venv_in_the_workspace_goes_first_on_path(self):
        with tempfile.TemporaryDirectory() as ws:
            bin_dir = Path(ws) / ".venv-py3.99" / "bin"
            bin_dir.mkdir(parents=True)
            (bin_dir / "python").write_text("")
            env = {"PATH": "/usr/bin:/bin", "GITHUB_WORKSPACE": ws}
            self.assertIsNone(mirror.check_runtime(STEP, CTX, env))
            self.assertEqual(env["PATH"].split(":")[0], str(bin_dir))

    def test_without_the_venv_a_missing_interpreter_still_warns(self):
        with tempfile.TemporaryDirectory() as ws:
            env = {"PATH": "/usr/bin:/bin", "GITHUB_WORKSPACE": ws}
            note = mirror.check_runtime(STEP, CTX, env)
            self.assertIn("pins Python 3.99; none installed", note)
            self.assertEqual(env["PATH"], "/usr/bin:/bin")


if __name__ == "__main__":
    unittest.main()
