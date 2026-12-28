"""A suite GitHub's hosted runners cannot run must still be required by the local mirror (UNI-3845).

skills/supabase-write-gate/tests/test_local_walk_db_e2e.py needs macOS sandbox-exec and Docker at
once. macos-latest has no Docker and ubuntu-latest has no sandbox-exec, so no GitHub-hosted runner
can run it. A plain `skip` in scripts/test-manifest.txt would mean nothing runs it anywhere. The
manifest therefore has one more kind, `hosted-skip <path>  # why`, read in ONE place
(scripts/run-estate-checks.py, plan()): the suite is left out only when RUNNER_ENVIRONMENT is
`github-hosted`, which GitHub sets and the local CI mirror sets to `self-hosted`. Everywhere else,
the mirror included, it is a normal required suite; a failure fails the mirror and so the receipt.

These cases hold that: the declaration, the plan on each kind of runner, what the mirror exports,
and, with a planted failing suite run through the real runner, that the mirror path reports FAIL
while a hosted runner does not run it. They also read the real estate-checks.yml (UNI-4123): when
the suites moved into sharded jobs, which the mirror does not run, every case above stayed green
while nothing ran the suite any more. A step the mirror runs must still run every hosted-skip suite.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "skills/pr-release-gate/scripts"))
import ci_mirror as m  # noqa: E402

RUNNER = ROOT / "scripts" / "run-estate-checks.py"
E2E = "skills/supabase-write-gate/tests/test_local_walk_db_e2e.py"
_spec = importlib.util.spec_from_file_location("run_estate_checks", RUNNER)
res = importlib.util.module_from_spec(_spec)
sys.modules["run_estate_checks"] = res
_spec.loader.exec_module(res)

HOSTED = {"RUNNER_ENVIRONMENT": "github-hosted"}


class TheDeclaration(unittest.TestCase):
    def test_the_end_to_end_suite_is_hosted_skip_never_plain_skip_or_absent(self):
        decisions, errors = res.parse_manifest(ROOT / "scripts" / "test-manifest.txt")
        self.assertEqual(errors, [])
        self.assertEqual(decisions.get(E2E), "hosted-skip")
        self.assertIn(E2E, res.discover(ROOT), "the file is not on disk, so the entry guards nothing")

    def test_the_fake_based_half_still_runs_everywhere(self):
        decisions, _ = res.parse_manifest(ROOT / "scripts" / "test-manifest.txt")
        self.assertEqual(decisions.get("skills/supabase-write-gate/tests/test_local_walk_db.py"), "run")

    def test_a_hosted_skip_needs_a_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "m.txt"
            manifest.write_text("hosted-skip a/test_x.py\n")
            self.assertIn("has no reason", "\n".join(res.parse_manifest(manifest)[1]))
            manifest.write_text("hosted-skip a/test_x.py  # needs sandbox-exec and Docker\n")
            self.assertEqual(res.parse_manifest(manifest), ({"a/test_x.py": "hosted-skip"}, []))


class ThePlan(unittest.TestCase):
    def plan(self, environ):
        decisions, _ = res.parse_manifest(ROOT / "scripts" / "test-manifest.txt")
        return res.plan(res.discover(ROOT), decisions, environ)

    def test_a_github_hosted_runner_leaves_it_out_and_says_so(self):
        to_run, skipped, hosted = self.plan(HOSTED)
        self.assertNotIn(E2E, to_run)
        self.assertIn(E2E, hosted)
        self.assertNotIn(E2E, skipped)

    def test_everything_else_runs_it(self):
        for environ in ({}, {"RUNNER_ENVIRONMENT": "self-hosted"}, {"RUNNER_ENVIRONMENT": ""},
                        {"RUNNER_ENVIRONMENT": "GitHub-Hosted"}):
            to_run, _, hosted = self.plan(environ)
            self.assertIn(E2E, to_run, environ)
            self.assertEqual(hosted, [], environ)

    def test_a_hosted_runner_runs_every_other_suite_the_mirror_runs(self):
        hosted_run, *_ = self.plan(HOSTED)
        mirror_run, *_ = self.plan({"RUNNER_ENVIRONMENT": "self-hosted"})
        self.assertEqual(set(mirror_run) - set(hosted_run), {E2E})

    def test_the_mirror_exports_self_hosted_never_github_hosted(self):
        mark = len(m._scratch)
        self.addCleanup(m.discard_scratch, mark)
        ctx = m.Ctx(ROOT, "0" * 40, "1" * 40, "some-branch", "main")
        env = m.base_env(ROOT, ctx, {})
        self.assertEqual(env.get("RUNNER_ENVIRONMENT"), "self-hosted")
        self.assertEqual(ctx.values["runner.environment"], env["RUNNER_ENVIRONMENT"])


PASSES = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\nunittest.main()\n"
PLANTED = ("import unittest\nclass T(unittest.TestCase):\n"
           "    def test_planted(self): self.fail('planted failure')\nunittest.main()\n")


class AFailingHostedSkipSuiteFailsTheMirrorPath(unittest.TestCase):
    """The real runner over a throwaway repo: one passing `run` suite, one planted failing
    `hosted-skip` suite. The negative control: on the mirror path the planted failure must
    be reported, or this whole arrangement is a skip by another name."""

    def run_runner(self, environ_extra, drop=(), argv=()):
        tmp = Path(tempfile.mkdtemp(prefix="hostedskip-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        repo = tmp / "repo"
        (repo / "scripts").mkdir(parents=True)
        shutil.copy(RUNNER, repo / "scripts" / "run-estate-checks.py")
        (repo / "scripts" / "test-manifest.txt").write_text(
            "run  test_ok.py\nhosted-skip test_planted.py  # needs what only the mirror has\n")
        (repo / "test_ok.py").write_text(PASSES)
        (repo / "test_planted.py").write_text(PLANTED)
        subprocess.run(["git", "init", "-q", str(repo)], capture_output=True, timeout=60)
        caller_tmp = tmp / "caller_tmp"
        caller_tmp.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ("RUNNER_ENVIRONMENT", "ESTATE_TEST_LOG_DIR", *drop)}
        env.update(TMPDIR=str(caller_tmp), TMP=str(caller_tmp), TEMP=str(caller_tmp), **environ_extra)
        done = subprocess.run([sys.executable, str(repo / "scripts" / "run-estate-checks.py"), *argv],
                              capture_output=True, text=True, timeout=180, env=env)
        return done.returncode, done.stdout + done.stderr

    def test_the_mirror_path_reports_the_planted_failure(self):
        code, out = self.run_runner({"RUNNER_ENVIRONMENT": "self-hosted"})
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL  test_planted.py", out)
        self.assertIn("failed: test_planted.py", out)

    def test_no_runner_environment_at_all_also_runs_it(self):
        code, out = self.run_runner({})
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL  test_planted.py", out)

    def test_a_github_hosted_runner_does_not_run_it_and_names_it(self):
        code, out = self.run_runner(HOSTED)
        self.assertEqual(code, 0, out)
        self.assertNotIn("PASS  test_planted.py", out)
        self.assertNotIn("FAIL  test_planted.py", out)
        self.assertIn("hosted-skip", out)
        self.assertIn("test_planted.py", out)

    def test_the_option_runs_only_the_hosted_skip_suites_and_reports_a_failure(self):
        code, out = self.run_runner({"RUNNER_ENVIRONMENT": "self-hosted"}, argv=("--hosted-skip",))
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL  test_planted.py", out)
        self.assertNotIn("test_ok.py", out)

    def test_the_option_is_refused_where_it_could_run_nothing_or_less(self):
        for environ, argv in ((HOSTED, ()), ({"ESTATE_SHARD": "1/2"}, ()), ({}, ("--suite", "test_ok.py")),
                              ({}, ("--partition", "2"))):
            with self.subTest(environ=environ, argv=argv):
                code, out = self.run_runner(environ, argv=("--hosted-skip", *argv))
                self.assertEqual(code, 1, out)
                self.assertIn("--hosted-skip", out)
                self.assertNotIn("PASS  ", out)


class TheMirrorStillRunsIt(unittest.TestCase):
    """estate-checks.yml itself: the steps the mirror's own rules say it runs here, run exactly as
    written in a throwaway repo whose `hosted-skip` suites all fail. Nothing is read from what a
    command looks like: a step counts only if it goes red and names every planted suite, so one
    that lists, filters or swallows them does not count (UNI-4123)."""

    def steps(self, environment):
        mark = len(m._scratch)
        self.addCleanup(m.discard_scratch, mark)
        ctx = m.Ctx(ROOT, "0" * 40, "1" * 40, "some-branch", "main")
        ctx.values["runner.environment"] = environment
        name = "estate-checks.yml"
        wf = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
        exempts = m.load_exemptions(ROOT)
        for job_id, job in wf["jobs"].items():
            if (not ctx.condition(job.get("if")) or job.get("continue-on-error")
                    or m.full_suite_gap_reason(wf, job_id, job, ("checks",))
                    or m.exemption_entry(exempts, name, job_id, "*")):
                continue
            for step in job["steps"]:
                run = str(step.get("run") or "")
                # --self-test plants its own suites and reads no manifest; it is not a candidate.
                if ("run-estate-checks.py" in run and "--self-test" not in run
                        and ctx.condition(step.get("if")) and not step.get("continue-on-error")
                        and not m.exemption_entry(exempts, name, job_id, str(step.get("name") or ""))):
                    yield run, {str(k): str(v) for k, v in (step.get("env") or {}).items()}

    def caught_by(self, environment):
        """The workflow commands that went red and named both planted failing suites."""
        caught = []
        for run, step_env in self.steps(environment):
            repo = Path(tempfile.mkdtemp(prefix="hostedskip-step-"))
            self.addCleanup(shutil.rmtree, repo, True)
            (repo / "scripts").mkdir()
            shutil.copy(RUNNER, repo / "scripts" / RUNNER.name)
            (repo / "scripts" / "test-manifest.txt").write_text(
                "run  test_ok.py\nhosted-skip test_planted.py  # planted\nhosted-skip test_second.py  # planted\n")
            (repo / "test_ok.py").write_text(PASSES)
            for planted in ("test_planted.py", "test_second.py"):
                (repo / planted).write_text(PLANTED)
            subprocess.run(["git", "init", "-q", str(repo)], capture_output=True, timeout=60)
            env = {k: v for k, v in os.environ.items() if not k.startswith("ESTATE_")}
            env.update(step_env, RUNNER_ENVIRONMENT=environment)
            done = subprocess.run(["bash", "-e", "-c", run], cwd=repo, timeout=180,
                                  capture_output=True, text=True, env=env)
            out = done.stdout + done.stderr
            if done.returncode and all(f"FAIL  {p}" in out for p in ("test_planted.py", "test_second.py")):
                caught.append(run)
        return caught

    def test_a_failing_hosted_skip_suite_fails_a_step_the_mirror_runs(self):
        self.assertNotEqual(self.caught_by("self-hosted"), [], "nothing runs the hosted-skip suites anywhere")

    def test_github_is_never_asked_to_run_one(self):
        self.assertEqual(self.caught_by("github-hosted"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
