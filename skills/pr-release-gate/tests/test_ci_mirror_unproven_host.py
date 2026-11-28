"""A check this host cannot attempt is UNKNOWN, never green, and never earns a receipt.

`unavailable` entries (02/11/2026, founder's PC) say "THIS host cannot run that step". The
mirror reports such a run as UNPROVEN-HOST, exits non-zero, and the release gate refuses a
receipt for it while saying the GitHub outcome is unknown rather than failing.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ci_mirror as mirror  # noqa: E402
import pr_release_gate as gate  # noqa: E402


def tearDownModule():
    mirror.discard_scratch()


# Both steps are plain checkouts, which the mirror records as SKIP-setup without starting
# a shell. That keeps these verdict tests independent of which `bash` a platform resolves:
# on Windows, list-form Popen(["bash", ...]) searches System32 before PATH and gets the WSL
# launcher, which is a pre-existing limit of the mirror's step runner, not what is tested here.
PR = ("on: pull_request\njobs:\n  b:\n    runs-on: ubuntu-latest\n    steps:\n"
      "      - name: ok\n        uses: actions/checkout@v4\n      - name: needs-a-container\n"
      "        uses: actions/checkout@v4\n")


def _git(d, *a):
    subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                   check=True, capture_output=True)


@contextlib.contextmanager
def _repo(exempt: dict | None):
    with tempfile.TemporaryDirectory() as raw:
        d = Path(raw)
        subprocess.run(["git", "init", "-q", "-b", "main", raw], check=True)
        (d / "a.txt").write_text("1")
        _git(d, "add", ".")
        _git(d, "commit", "-qm", "base")
        # run_ci_mirror (the gate) diffs against origin/main
        _git(d, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(d, "checkout", "-qb", "feat/x")
        (d / ".github" / "workflows").mkdir(parents=True)
        (d / ".github" / "workflows" / "pr.yml").write_text(PR)
        if exempt is not None:
            (d / mirror.EXEMPT_FILE).write_text(json.dumps(exempt))
        _git(d, "add", ".")
        _git(d, "commit", "-qm", "change")
        head = subprocess.run(["git", "-C", raw, "rev-parse", "HEAD"], check=True,
                              capture_output=True, text=True).stdout.strip()
        yield d, head


def _unavailable_here(step="needs-a-container"):
    return {"unavailable": [{"workflow": "pr.yml", "job": "b", "step": step,
                             "host": sys.platform, "reason": "no container runtime on this host"}]}


def _mirror(d, head):
    out = d / "report.json"
    with contextlib.redirect_stdout(io.StringIO()):
        code = mirror._mirror(SimpleNamespace(base="main", only=None), d, head, out)
    report = json.loads(out.read_text())
    report["exit"] = code
    return report


class MirrorVerdictTests(unittest.TestCase):
    def test_unproven_host_run_is_not_green(self):
        with _repo(_unavailable_here()) as (d, head):
            r = _mirror(d, head)
        statuses = {x["step"]: x["status"] for x in r["results"]}
        self.assertEqual(statuses.get("needs-a-container"), "UNAVAILABLE-host", r["results"])
        self.assertEqual(statuses.get("ok"), "SKIP-setup")
        self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1))
        self.assertEqual(r["host_unavailable"], 1)

    def test_whole_job_unavailable_is_not_green(self):
        exempt = _unavailable_here(step="*")
        with _repo(exempt) as (d, head):
            r = _mirror(d, head)
        self.assertEqual([x["status"] for x in r["results"]], ["UNAVAILABLE-host"])
        self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1))

    def test_unavailable_on_another_host_does_not_apply_here(self):
        exempt = _unavailable_here()
        exempt["unavailable"][0]["host"] = "no-such-host-xyzzy"
        with _repo(exempt) as (d, head):
            r = _mirror(d, head)
        self.assertEqual((r["verdict"], r["exit"]), ("PASS", 0))

    def test_a_whole_job_exemption_does_not_mask_an_unavailable_step(self):
        # Review r1 of f214cdd0, P1-WHOLE-JOB-EXEMPT-MASKS-HOST-UNAVAILABLE: a job-level
        # `step: "*"` exemption returned before any step-level unavailable entry was read,
        # so the run read PASS. Every shape of the job-level skip must keep it UNPROVEN-HOST.
        shapes = {
            "host-scoped whole-job test gap": {"host": sys.platform, "test_gap": True},
            "unscoped whole-job exemption": {"test_gap": True},
            "whole-job exemption, job wildcard": {"job": "*", "test_gap": True},
        }
        for label, extra in shapes.items():
            with self.subTest(label):
                exempt = _unavailable_here()
                entry = {"workflow": "pr.yml", "job": "b", "step": "*", "reason": "job exempt"}
                entry.update(extra)
                exempt["exempt"] = [entry]
                with _repo(exempt) as (d, head):
                    r = _mirror(d, head)
                statuses = {x["step"]: x["status"] for x in r["results"]}
                self.assertEqual(statuses.get("needs-a-container"), "UNAVAILABLE-host", r["results"])
                self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1), r["results"])
                self.assertEqual(r["host_unavailable"], 1)

    def test_an_unavailable_entry_with_a_job_wildcard_is_honoured_under_a_job_exemption(self):
        exempt = _unavailable_here()
        exempt["unavailable"][0]["job"] = "*"
        exempt["exempt"] = [{"workflow": "pr.yml", "job": "b", "step": "*", "reason": "job exempt",
                             "test_gap": True}]
        with _repo(exempt) as (d, head):
            r = _mirror(d, head)
        self.assertEqual((r["verdict"], r["exit"]), ("UNPROVEN-HOST", 1), r["results"])

    def test_unavailable_wins_over_a_blanket_exemption(self):
        exempt = _unavailable_here()
        exempt["exempt"] = [{"workflow": "pr.yml", "job": "b", "step": "needs-a-container",
                             "reason": "out of scope everywhere"}]
        with _repo(exempt) as (d, head):
            r = _mirror(d, head)
        self.assertEqual(r["verdict"], "UNPROVEN-HOST")

    def test_unavailable_without_a_host_is_refused(self):
        exempt = _unavailable_here()
        del exempt["unavailable"][0]["host"]
        with _repo(exempt) as (d, _head):
            with self.assertRaises(SystemExit):
                mirror.load_exemptions(d)

    def test_a_fail_outranks_unavailable(self):
        rows = [{"status": "UNAVAILABLE-host"}, {"status": "FAIL"}, {"status": "PASS"}]
        self.assertEqual(mirror.mirror_verdict(rows), "FAIL")
        self.assertEqual(mirror.mirror_verdict([{"status": "SKIP-trigger"}]), "FAIL")
        self.assertEqual(mirror.mirror_verdict([{"status": "UNAVAILABLE-host"}]), "UNPROVEN-HOST")
        self.assertEqual(mirror.mirror_verdict([{"status": "PASS"}]), "PASS")


class GateRefusesUnprovenHostTests(unittest.TestCase):
    """run_ci_mirror is the only way issue() obtains the mirror PASS a receipt needs, and
    check_ci_mirror is what verify reads; both must refuse UNPROVEN-HOST."""

    def setUp(self):
        self._state = gate.STATE_DIR
        self._tmp = tempfile.TemporaryDirectory()
        gate.STATE_DIR = Path(self._tmp.name)
        # A throwaway HOME for the mirror subprocess, so it takes its own machine lock
        # under ~/.local/state, not the real one another session's live mirror may hold.
        self._home = os.environ.get("HOME")
        home = Path(self._tmp.name) / "home"
        home.mkdir()
        os.environ["HOME"] = str(home)
        # Windows: Path.home() reads USERPROFILE, not HOME.
        self._profile = os.environ.get("USERPROFILE")
        os.environ["USERPROFILE"] = str(home)
        # Moving HOME moves the user site-packages too; keep the PyYAML this process
        # imported reachable for the mirror subprocess.
        self._pypath = os.environ.get("PYTHONPATH")
        site = str(Path(sys.modules["yaml"].__file__).resolve().parents[1])
        os.environ["PYTHONPATH"] = os.pathsep.join(x for x in (site, self._pypath) if x)

    def tearDown(self):
        gate.STATE_DIR = self._state
        if self._pypath is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = self._pypath
        if self._profile is None:
            os.environ.pop("USERPROFILE", None)
        else:
            os.environ["USERPROFILE"] = self._profile
        if self._home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._home
        self._tmp.cleanup()

    def test_unproven_host_run_refuses_a_receipt(self):
        with _repo(_unavailable_here()) as (d, head):
            with self.assertRaises(ValueError) as caught, \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                gate.run_ci_mirror(d, head)
        message = str(caught.exception)
        self.assertIn("UNKNOWN", message)
        self.assertIn("needs-a-container", message)
        self.assertNotIn("GitHub PR check would fail", message)

    def test_an_unproven_host_report_that_exits_zero_is_still_refused(self):
        # A mirror that disagreed with itself (verdict UNPROVEN-HOST, exit 0) must not pass.
        fake = Path(self._tmp.name) / "fake_mirror.py"
        fake.write_text(
            "import json, sys\n"
            "out = sys.argv[sys.argv.index('--json') + 1]\n"
            "json.dump({'head_sha': open(out + '.head').read(), 'verdict': 'UNPROVEN-HOST',\n"
            "           'results': [], 'host_unavailable': 1}, open(out, 'w'))\n")
        old = gate.CI_MIRROR
        gate.CI_MIRROR = fake
        try:
            head = "0" * 40
            report = gate.STATE_DIR / "ci-mirror" / f"{head}.latest.json"  # the working report
            report.parent.mkdir(parents=True)
            Path(str(report) + ".head").write_text(head)
            with self.assertRaises(ValueError) as caught, \
                    contextlib.redirect_stdout(io.StringIO()):
                gate.run_ci_mirror(Path(self._tmp.name), head)
        finally:
            gate.CI_MIRROR = old
        self.assertIn("UNKNOWN", str(caught.exception))

    def test_a_whole_job_exemption_cannot_mask_unavailable_into_a_receipt(self):
        exempt = _unavailable_here()
        exempt["exempt"] = [{"workflow": "pr.yml", "job": "b", "step": "*", "reason": "job exempt",
                             "host": sys.platform, "test_gap": True}]
        with _repo(exempt) as (d, head):
            with self.assertRaises(ValueError) as caught, \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                gate.run_ci_mirror(d, head)
        self.assertIn("UNKNOWN", str(caught.exception))

    def test_verify_refuses_a_receipt_bound_to_an_unproven_host_report(self):
        report = Path(self._tmp.name) / "r.json"
        head = "1" * 40
        report.write_text(json.dumps({"head_sha": head, "verdict": "UNPROVEN-HOST", "results": []}))
        import hashlib
        receipt = {"ci_mirror": {"report_path": str(report),
                                 "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()}}
        with self.assertRaises(ValueError):
            gate.check_ci_mirror(receipt, head)


if __name__ == "__main__":
    unittest.main()
