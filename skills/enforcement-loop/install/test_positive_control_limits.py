#!/usr/bin/env python3
"""positive_control.py takes each suite's time limit from scripts/suite-time-limits.json.

WHY. positive_control.py gave every sabotaged suite a fixed 180 seconds of its own. On
a slow runner the estate-sync suite takes longer than that, so the installer job went
red on a commit that changed nothing there: PR 323, jobs 142466148573 (01/12/2026) and
143006240325 (02/12/2026), MacBook runner. The same suite alone took 360 s and 650 s in
those jobs, and 18-81 s in the 26 runs that passed. The repository already has one
owner for suite time limits, run-estate-checks.py and its limits file (UNI-3535). A
second number in a second place is how the two drifted apart.

WHAT THIS TESTS. Every sabotage gets the limit the limits file gives its suite. A suite
that runs out of time is reported as not proven, and the other sabotages still run. An
unreadable limits file stops the run before any suite starts. No suite is really run
and no test here reads a clock: subprocess.run is replaced.

Stdlib only, no pytest.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SYNC = "skills/estate-sync/scripts/test_estate_sync.py"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PC = load("positive_control_under_test", HERE / "positive_control.py")
RUNNER = load("run_estate_checks_under_test", ROOT / "scripts" / "run-estate-checks.py")


def suite_of(sab: dict) -> str:
    return f"{sab.get('dir', PC.INSTALL_DIR)}/{sab['suite']}"


class Limits(unittest.TestCase):
    def test_each_suite_gets_the_limit_of_the_limits_file(self):
        default, suites, errors = RUNNER.load_limits()
        self.assertEqual(errors, [])
        for sab in PC.SABOTAGES:                      # every sabotage, not a sample
            seen: dict = {}

            def fake(cmd, **kw):
                seen.update(kw)
                return subprocess.CompletedProcess(cmd, 1, sab["must_catch"], "")

            with self.subTest(sab=sab["name"]), mock.patch.object(PC.subprocess, "run", fake):
                held, detail = PC.run_one(sab)
                self.assertTrue(held, detail)
                self.assertEqual(seen.get("timeout"), RUNNER.cap_for(suite_of(sab), default, suites))

    def test_the_estate_sync_suite_has_a_measured_limit(self):
        _, suites, _ = RUNNER.load_limits()
        entry = suites.get(SYNC)
        self.assertIsNotNone(entry, f"{SYNC} has no limit of its own in suite-time-limits.json")
        self.assertGreaterEqual(entry["measured_seconds"], 650)      # the slowest pass seen, job 143006240325
        self.assertGreaterEqual(entry["cap_seconds"], RUNNER.LIMIT_FACTOR * entry["measured_seconds"])

    def test_a_suite_that_runs_out_of_time_does_not_end_the_run(self):
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
            sab = PC.SABOTAGES[len(calls) - 1]
            return subprocess.CompletedProcess(cmd, 1, sab["must_catch"], "")

        with mock.patch.object(PC.subprocess, "run", fake):
            held, detail = PC.run_one(PC.SABOTAGES[0])
            self.assertFalse(held)                     # unknown is never a pass
            self.assertIn("TIMED OUT", detail)
            calls.clear()
            self.assertEqual(PC.main(), 1)
        self.assertEqual(len(calls), len(PC.SABOTAGES))

    def test_an_unreadable_limits_file_stops_the_run(self):
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 1, "", "")

        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "suite-time-limits.json"
            bad.write_text("{")
            with mock.patch.object(PC, "LIMITS", bad), mock.patch.object(PC.subprocess, "run", fake):
                self.assertEqual(PC.main(), 1)
        self.assertEqual(calls, [])

    def test_the_limits_file_is_valid_json_with_a_source_for_each_limit(self):
        data = json.loads((ROOT / "scripts" / "suite-time-limits.json").read_text())
        for rel, v in data["suites"].items():
            with self.subTest(suite=rel):
                self.assertTrue(str(v.get("source", "")).strip())


if __name__ == "__main__":
    unittest.main(verbosity=2)
