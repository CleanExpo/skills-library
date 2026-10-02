"""Service teardown removes the container's anonymous volumes (02/10/2026).

`docker rm -f` without `-v` skips the `--rm` auto-cleanup, so every postgres
service left its ~86 MB data volume behind: 584 orphans, ~50 GB, on the MacBook.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402


class StopServicesTests(unittest.TestCase):
    def test_teardown_removes_anonymous_volumes(self):
        with mock.patch.object(mirror.subprocess, "run") as run:
            mirror.stop_services(["ci-mirror-unit-tests-postgres-1"])
        args = run.call_args.args[0]
        self.assertEqual(args[:2], ["docker", "rm"])
        self.assertIn("-v", args)
        self.assertEqual(args[-1], "ci-mirror-unit-tests-postgres-1")

    def test_no_services_runs_nothing(self):
        with mock.patch.object(mirror.subprocess, "run") as run:
            mirror.stop_services([])
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
