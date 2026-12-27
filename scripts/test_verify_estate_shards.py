"""The required `checks` job must not pass unless the shards ran exactly the planned suites (UNI-4123).

scripts/verify-estate-shards.py is what makes `checks` mean "every suite passed" now that the
suites run in separate jobs. These cases drive its real main() over a stand-in for the Actions
API, against this checkout's real plan:

- reports that name a suite outside the plan in place of a planned one are refused, although the
  count, the plan sha256 and every status are right;
- reports that sit past the first 100 artefacts of the run are found;
- a setting, plan, report or API answer it cannot read is refused by name, never a traceback;
- its --self-test goes red when the waiting or the fetching half is broken, so the self-test step
  in estate-checks.yml covers those halves and not only the comparison.

And for scripts/run-estate-checks.py: splitting the plan without scripts/macos-suites.txt, or with
no entry in it, is refused, because every macOS-only suite would move to Linux without a word.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
VERIFIER = ROOT / "scripts" / "verify-estate-shards.py"
RUNNER = ROOT / "scripts" / "run-estate-checks.py"
SHARDS = 8


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


v = load("verify_estate_shards", VERIFIER)
res = load("run_estate_checks_for_shards", RUNNER)
# The environment `checks` has on GitHub, and nothing a caller's own shard run left behind.
ENV = {"RUNNER_ENVIRONMENT": "github-hosted", "SHARDS": str(SHARDS), "GITHUB_REPOSITORY": "o/r",
       "GITHUB_RUN_ID": "1", "GITHUB_TOKEN": "x", "SHARD_WAIT_S": "0"}


def real_shards() -> tuple[list[str], dict]:
    """-> (the plan, {shard: its suites}) for this checkout on a GitHub-hosted runner."""
    decisions, errors = res.parse_manifest(res.MANIFEST)
    assert not errors, errors
    plan, _, _ = res.plan(res.discover(ROOT), decisions, ENV)
    mac, linux = res.split_plan(plan, SHARDS, res.load_weights(), res.load_macos()[0])
    return plan, {"macos": mac, **{i: s for i, s in enumerate(linux, 1)}}


class Actions:
    """The three Actions API reads the verifier makes, paged the way GitHub pages them."""

    def __init__(self, plan, shards, older=0):
        self.jobs = [{"name": "checks", "status": "in_progress", "conclusion": None}]
        self.artifacts = [{"name": f"other-{n}", "expired": False, "created_at": "2026-01-01T00:00:00Z",
                           "archive_download_url": f"zip/other-{n}"} for n in range(older)]
        self.zips = {}
        for shard, suites in shards.items():
            label = "macos" if shard == "macos" else f"shard {shard}/{SHARDS}"
            self.jobs.append({"name": f"suites ({label})", "status": "completed", "conclusion": "success"})
            self.artifacts.append({"name": f"estate-shard-{shard}", "expired": False,
                                   "created_at": "2026-01-02T00:00:00Z", "archive_download_url": f"zip/{shard}"})
            blob = io.BytesIO()
            with zipfile.ZipFile(blob, "w") as z:
                z.writestr(f"shard-{shard}.json", json.dumps({
                    "shard": shard, "of": 0 if shard == "macos" else SHARDS, "plan_total": len(plan),
                    "plan_sha256": res.plan_digest(plan), "suites": {s: {"status": "PASS"} for s in suites}}))
            self.zips[f"zip/{shard}"] = blob.getvalue()

    def __call__(self, path, raw=False):
        if raw:
            return self.zips[path]
        url = urlsplit(path)
        query = {k: int(got[0]) for k, got in parse_qs(url.query).items() if got[0].isdigit()}
        key = "jobs" if url.path.endswith("/jobs") else "artifacts"
        size, page = min(query.get("per_page", 30), 100), query.get("page", 1)
        return {key: getattr(self, key)[(page - 1) * size:page * size]}


class ChecksIsRedUnlessThePlanRan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan, cls.shards = real_shards()

    def verify(self, shards, api=None, **kw):
        out = io.StringIO()
        clean = {k: val for k, val in os.environ.items() if not k.startswith("ESTATE_SHARD")}
        with mock.patch.dict(os.environ, {**clean, **ENV}, clear=True), \
                mock.patch.object(v, "api", api or Actions(self.plan, shards, **kw)), contextlib.redirect_stdout(out):
            return v.main([]), out.getvalue()

    def test_the_whole_plan_passes(self):
        code, out = self.verify(self.shards)
        self.assertEqual(code, 0, out)

    def test_a_suite_that_is_not_planned_cannot_stand_in_for_one_that_is(self):
        lost, stranger = self.shards[3][0], "not/in/the/plan/test_stranger.py"
        code, out = self.verify({**self.shards, 3: [stranger, *self.shards[3][1:]]})
        self.assertEqual(code, 1, out)
        self.assertIn(stranger, out)
        self.assertIn(lost, out.split("DO NOT ADD UP", 1)[1])

    def test_reports_past_the_first_page_of_artifacts_are_found(self):
        code, out = self.verify(self.shards, older=150)
        self.assertEqual(code, 0, out)


    def test_a_report_that_cannot_be_read_is_refused_as_missing(self):
        def zipped(name, text):
            blob = io.BytesIO()
            with zipfile.ZipFile(blob, "w") as z:
                z.writestr(name, text)
            return blob.getvalue()
        for why, blob in (("no such file in the zip", zipped("other.json", "{}")), ("not a zip", b"nope"),
                          ("not JSON", zipped("shard-3.json", "{")), ("not an object", zipped("shard-3.json", "[]")),
                          ("no suites", zipped("shard-3.json", "{}")),
                          ("a suite without a result", zipped("shard-3.json", '{"suites": {"a": "PASS"}}'))):
            with self.subTest(why):
                api = Actions(self.plan, self.shards)
                api.zips["zip/3"] = blob
                code, out = self.verify(self.shards, api=api)
                self.assertEqual(code, 1, out)
                self.assertIn("shard 3: its report cannot be read", out)
                self.assertIn(self.shards[3][0], out.split("DO NOT ADD UP", 1)[1])

    def test_an_api_that_does_not_answer_is_refused(self):
        for error in (urllib.error.URLError("no route"), TimeoutError("timed out"), ValueError("not JSON")):
            with self.subTest(error=error):
                code, out = self.verify(self.shards, api=mock.Mock(side_effect=error))
                self.assertEqual(code, 1, out)
                self.assertIn("Actions API", out)


class WhatItCannotReadIsRefused(unittest.TestCase):
    def test_a_missing_or_malformed_setting_is_named(self):
        cases = [(k, None) for k in ("SHARDS", "GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_TOKEN")]
        cases += [("SHARDS", bad) for bad in ("foo", "0", "-1", "8.0", "65")] + [("SHARD_WAIT_S", "soon")]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                env = {k: val for k, val in os.environ.items() if not k.startswith(("ESTATE_SHARD", "GITHUB_"))}
                env.update(ENV)
                env.pop(key) if value is None else env.update({key: value})
                # An unroutable proxy, so a verifier that wrongly goes on cannot reach GitHub.
                env.update(https_proxy="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9")
                done = subprocess.run([sys.executable, str(VERIFIER)], capture_output=True, text=True,
                                      timeout=120, env=env)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertNotIn("Traceback", done.stderr)
                self.assertIn(key, done.stderr)

    def test_a_plan_that_does_not_match_its_own_count_and_hash_is_refused(self):
        def dump(names, total, digest):
            rows = "".join(f"  plan  {n}\n" for n in names)
            return f"total {total} of {total} planned suites; plan sha256 {digest}\n{rows}"
        good = res.plan_digest(["a", "b"])
        for why, code, text in (("cut short", 0, dump(["a"], 2, good)), ("no names", 0, dump([], 2, good)),
                                ("another plan's hash", 0, dump(["a", "c"], 2, good)),
                                ("nothing at all", 0, ""), ("the runner refused", 1, dump(["a", "b"], 2, good))):
            with self.subTest(why), contextlib.redirect_stdout(io.StringIO()), mock.patch.object(
                    v.subprocess, "run", return_value=subprocess.CompletedProcess([], code, text, "")):
                with self.assertRaises(SystemExit) as refused:
                    v.local_plan(2)
                self.assertNotIn(refused.exception.code, (None, 0))
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(
                v.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, dump(["a", "b"], 2, good), "")):
            self.assertEqual(v.local_plan(2), ["a", "b"])


class TheSelfTestCoversWaitingAndFetching(unittest.TestCase):
    """Break one line of the verifier at a time; its own --self-test must go red."""

    def self_test(self, old=None, new=None):
        source = VERIFIER.read_text(encoding="utf-8")
        if old is not None:
            self.assertEqual(source.count(old), 1, f"the mutant no longer applies: {old!r}")
            source = source.replace(old, new)
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "scripts" / VERIFIER.name
            copy.parent.mkdir()
            copy.write_text(source, encoding="utf-8")
            done = subprocess.run([sys.executable, str(copy), "--self-test"],
                                  capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout + done.stderr

    def test_the_unbroken_verifier_passes_its_self_test(self):
        code, out = self.self_test()
        self.assertEqual(code, 0, out)

    def test_ignoring_a_failed_shard_is_caught(self):
        code, out = self.self_test("        if bad:\n", "        if False:\n")
        self.assertNotEqual(code, 0, out)

    def test_waiting_past_the_deadline_is_caught(self):
        code, out = self.self_test("        if time.time() > deadline:\n", "        if False:\n")
        self.assertNotEqual(code, 0, out)

    def test_reading_an_older_attempts_report_is_caught(self):
        code, out = self.self_test("newest = max(named,", "newest = min(named,")
        self.assertNotEqual(code, 0, out)

    def test_reading_an_expired_report_is_caught(self):
        code, out = self.self_test(' and not a.get("expired")', "")
        self.assertNotEqual(code, 0, out)


class SplittingNeedsTheMacosList(unittest.TestCase):
    def run_runner(self, macos, *argv, **extra):
        tmp = Path(tempfile.mkdtemp(prefix="macoslist-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "scripts").mkdir()
        shutil.copy(RUNNER, tmp / "scripts" / RUNNER.name)
        names = ["test_a.py", "test_b.py", "test_c.py"]
        for name in names:
            (tmp / name).write_text("print('1/1 passed')\n")
        (tmp / "scripts" / "test-manifest.txt").write_text("".join(f"run  {n}\n" for n in names))
        if macos is not None:
            (tmp / "scripts" / "macos-suites.txt").write_text(macos)
        subprocess.run(["git", "init", "-q", str(tmp)], capture_output=True, timeout=60)
        env = {k: val for k, val in os.environ.items() if not k.startswith("ESTATE_SHARD")}
        done = subprocess.run([sys.executable, str(tmp / "scripts" / RUNNER.name), *argv],
                              capture_output=True, text=True, timeout=120, env={**env, **extra})
        return done.returncode, done.stdout + done.stderr

    def test_a_missing_or_empty_list_is_refused_when_the_plan_is_split(self):
        for macos in (None, "", "# only a comment\n"):
            for argv, extra in ((("--partition", "2"), {}), ((), {"ESTATE_SHARD": "1/2"})):
                with self.subTest(macos=macos, argv=argv, extra=extra):
                    code, out = self.run_runner(macos, *argv, **extra)
                    self.assertEqual(code, 1, out)
                    self.assertIn("macos-suites.txt", out)

    def test_a_real_list_splits_and_an_unsplit_run_needs_none(self):
        listed = "test_a.py  # needs macOS\n"
        self.assertEqual(self.run_runner(listed, "--partition", "2")[0], 0)
        self.assertEqual(self.run_runner(listed, ESTATE_SHARD="1/2")[0], 0)
        self.assertEqual(self.run_runner(None)[0], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
