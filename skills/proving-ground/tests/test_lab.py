"""Tests for the lab engine. Standard library only:

    python3 -m unittest discover -s tests -v

Every self-test check runs as its own test, so a failure names the rule that broke. The rest
cover the Playwright report reader, the route lister, the map comparison and the command
line as an agent would actually call it.
"""
import ast
import contextlib
import glob
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(ROOT)), "hooks", "lib"))
import file_mode  # noqa: E402  what a chmod reads back as on this OS

from pglab import calibrate, gates, jevplan, pack, proof, selftest, sim  # noqa: E402
from pglab import world as wm  # noqa: E402

LAB = os.path.join(ROOT, "scripts", "lab.py")
SAMPLE = os.path.join(ROOT, "assets", "sample-world")
WORLD = os.path.join(SAMPLE, "world.json")
CONSOLE = os.path.join(ROOT, "assets", "lab-console.html")
REPORT = os.path.join(ROOT, "tests", "fixtures", "playwright-report.json")
STARTER = os.path.join(ROOT, "assets", "starters", "restoreassist")


def lab(*args):
    return subprocess.run([sys.executable, LAB, *args], capture_output=True, text=True)


def write_walk(tmp, *recs):
    """A run folder inside tmp holding one results.jsonl line per record. Returns its path."""
    d = tempfile.mkdtemp(dir=tmp)
    with open(os.path.join(d, "results.jsonl"), "w", encoding="utf-8") as f:
        f.write("".join(json.dumps(r) + "\n" for r in recs))
    return d


def write_report(tmp, mutate):
    """The sample Playwright report with mutate(report) applied, written inside tmp. Returns its path."""
    with open(REPORT, encoding="utf-8") as f:
        report = json.load(f)
    mutate(report)
    path = os.path.join(tmp, "pw.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f)
    return path


class SelfTestChecks(unittest.TestCase):
    """One test per self-test check, generated below."""

    @classmethod
    def setUpClass(cls):
        cls.ctx = selftest.Ctx(SAMPLE, CONSOLE)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.ctx.tmp, ignore_errors=True)


def _bind(check):
    def test(self):
        # A check says it failed by raising. One that returns a value (say False) would pass here
        # silently, so a returned value is itself a failure.
        self.assertIsNone(check(self.ctx), f"{check.__name__} must signal failure by raising, not by returning")
    test.__doc__ = check.__name__
    return test


for _check in selftest.CHECKS:
    setattr(SelfTestChecks, "test_" + _check.__name__, _bind(_check))


class PlaywrightReport(unittest.TestCase):
    def setUp(self):
        self.world = wm.compile_file(WORLD)
        self.led = proof.new_ledger(self.world.product)
        self.run = proof.ingest_playwright(self.led, self.world, REPORT, "pw-1", "sample-commit-1", "sample-local")
        self.table = proof.statuses(self.led, "sample-commit-1")

    def test_tag_and_annotation_both_reach_their_cell(self):
        self.assertEqual(proof.status_of(self.table, "S1/start_trial"), "proven")   # tag in the title
        self.assertEqual(proof.status_of(self.table, "T4/ok"), "proven")            # tag option
        self.assertEqual(proof.status_of(self.table, "S2/double_submit"), "defect")  # annotation

    def test_every_try_is_kept(self):
        self.assertEqual(self.table["S2/double_submit"]["fails"], 2)
        self.assertEqual(self.run["added"], 5)

    def test_skipped_is_unmeasured_and_untagged_is_reported(self):
        self.assertEqual(proof.status_of(self.table, "S3/ok"), "unmeasured")
        self.assertEqual(self.run["unmapped"], ["sample.spec.mjs::names no cell at all"])

    def test_a_retry_that_passes_is_flaky_not_proven(self):
        led = proof.new_ledger(self.world.product)
        with open(REPORT, encoding="utf-8") as f:
            report = json.load(f)
        tries = report["suites"][0]["specs"][1]["tests"][0]["results"]
        tries[1]["status"] = "passed"
        path = os.path.join(tempfile.mkdtemp(), "retry.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(report, f)
        proof.ingest_playwright(led, self.world, path, "pw-2", "c1", "e")
        self.assertEqual(proof.status_of(proof.statuses(led, "c1"), "S2/double_submit"), "flaky")


class MapAgainstProduct(unittest.TestCase):
    def test_next_routes_reads_an_app_tree(self):
        d = tempfile.mkdtemp()
        for rel in ("page.tsx", "(main)/pricing/page.tsx", "jobs/[id]/page.tsx", "api/x/route.ts", "_lib/page.tsx"):
            os.makedirs(os.path.join(d, os.path.dirname(rel)), exist_ok=True)
            with open(os.path.join(d, rel), "w", encoding="utf-8") as f:
                f.write("export default 1\n")
        self.assertEqual(gates.next_routes(d), ["/", "/jobs/[id]", "/pricing"])

    def test_drift_ignores_parameter_names_and_honours_a_star(self):
        raw, _ = wm.load(WORLD)
        raw["states"]["T2"]["surface"] = ["/field/*"]
        world = wm.World(raw)
        d = gates.drift(world, ["/", "/signup", "/invite/[inviteToken]", "/field/[jobId]/readings", "/reports"])
        self.assertEqual(d["unmapped"], ["/reports"])
        self.assertEqual(d["mapped"], 4)

    def test_a_custom_bar_is_checked(self):
        raw, _ = wm.load(WORLD)
        raw["bar"] = {"gates": [{"id": "x", "kind": "no_such_kind"}]}
        self.assertTrue(gates.validate_bar(raw))
        raw["bar"] = {"gates": [{"id": "x", "kind": "band_max", "max": 0.2}]}
        self.assertEqual(gates.validate_bar(raw), [])


class CycleFolder(unittest.TestCase):
    """Two cycles started in the same second with the same seed each keep their own folder."""

    def test_second_cycle_in_the_same_second_gets_its_own_folder(self):
        tmp = tempfile.mkdtemp(prefix="pg-cycles-")
        self.addCleanup(shutil.rmtree, tmp, True)
        first, first_final = pack.new_cycle_dir(tmp, "20261212T101500", 7)
        with open(os.path.join(first, "run-pack.json"), "w") as f:
            f.write("first")
        second, second_final = pack.new_cycle_dir(tmp, "20261212T101500", 7)
        self.assertNotEqual(first, second)
        self.assertNotEqual(first_final, second_final)
        self.assertTrue(os.path.isdir(second))
        with open(os.path.join(first, "run-pack.json")) as f:
            self.assertEqual(f.read(), "first")
        self.assertEqual(os.path.dirname(first), os.path.join(tmp, "cycles"))
        self.assertTrue(os.path.basename(first).startswith("."), "a cycle is written hidden")


class FramePlacement(unittest.TestCase):
    """A run names its screenshots; only images inside the run's own folder reach the pack."""

    JPEG = b"\xff\xd8\xff\xd9"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pg-frames-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "run")
        self.out = os.path.join(self.tmp, "cycle")
        os.makedirs(os.path.join(self.root, "a"))
        os.makedirs(os.path.join(self.root, "b"))
        os.makedirs(self.out)
        self.secret = os.path.join(self.tmp, "private-marker.png")
        with open(self.secret, "wb") as f:
            f.write(self.JPEG + b"outside the run folder")

    def _pack(self, *frames):
        return {"runs": [{"id": "r1", "source": self.root, "steps": [{"frame": fr} for fr in frames]}]}

    def _write(self, rel, data):
        with open(os.path.join(self.root, rel), "wb") as f:
            f.write(data)

    def test_a_file_outside_the_run_folder_is_never_copied_or_embedded(self):
        for embed in (False, True):
            for frame in (self.secret, os.path.join("..", "private-marker.png")):
                pk = self._pack(frame)
                self.assertEqual(pack.place_frames(pk, self.out, embed=embed), 0, (frame, embed))
                self.assertEqual(pk["runs"][0]["steps"][0]["frame"], "", (frame, embed))
        copied = [n for _d, _s, names in os.walk(self.out) for n in names]
        self.assertEqual(copied, [])

    def test_a_file_that_is_not_an_image_is_dropped(self):
        self._write("notes.png", b"token=not-an-image")
        pk = self._pack("notes.png")
        self.assertEqual(pack.place_frames(pk, self.out), 0)
        self.assertEqual(pk["runs"][0]["steps"][0]["frame"], "")

    def test_an_absolute_path_inside_the_run_folder_is_used(self):
        self._write("a/shot.png", self.JPEG)
        pk = self._pack(os.path.join(self.root, "a", "shot.png"))
        self.assertEqual(pack.place_frames(pk, self.out), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.out, pk["runs"][0]["steps"][0]["frame"])))

    def test_runs_whose_ids_look_alike_keep_their_own_bytes(self):
        other = os.path.join(self.tmp, "run2")
        os.makedirs(other)
        self._write("shot.png", self.JPEG + b"first")
        with open(os.path.join(other, "shot.png"), "wb") as f:
            f.write(self.JPEG + b"second")
        pk = {"runs": [{"id": "a/b", "source": self.root, "steps": [{"frame": "shot.png"}]},
                       {"id": "a_b", "source": other, "steps": [{"frame": "shot.png"}]}]}
        self.assertEqual(pack.place_frames(pk, self.out), 2)
        first, second = (run["steps"][0]["frame"] for run in pk["runs"])
        self.assertNotEqual(first, second)
        with open(os.path.join(self.out, first), "rb") as f:
            self.assertTrue(f.read().endswith(b"first"))
        with open(os.path.join(self.out, second), "rb") as f:
            self.assertTrue(f.read().endswith(b"second"))

    def test_no_placed_name_is_taken_from_the_record(self):
        self._write("a/x..y.png", self.JPEG)
        pk = {"runs": [{"id": "../../etc", "source": self.root, "steps": [{"frame": "a/x..y.png"}]}]}
        self.assertEqual(pack.place_frames(pk, self.out), 1)
        self.assertEqual(pk["runs"][0]["steps"][0]["frame"], "frames/00/000.jpg")

    def test_two_screenshots_with_one_name_keep_their_own_bytes(self):
        self._write("a/same.png", self.JPEG + b"first")
        self._write("b/same.png", self.JPEG + b"second")
        pk = self._pack("a/same.png", "b/same.png")
        self.assertEqual(pack.place_frames(pk, self.out), 2)
        first, second = (st["frame"] for st in pk["runs"][0]["steps"])
        self.assertNotEqual(first, second)
        with open(os.path.join(self.out, first), "rb") as f:
            self.assertTrue(f.read().endswith(b"first"))
        with open(os.path.join(self.out, second), "rb") as f:
            self.assertTrue(f.read().endswith(b"second"))


class SampleRun(unittest.TestCase):
    def test_a_named_screenshot_that_is_missing_is_dropped_not_trusted(self):
        world = wm.compile_file(WORLD)
        run = proof.ingest_walkthrough(proof.new_ledger(world.product), world, os.path.join(SAMPLE, "walkthrough"),
                                       "sample-commit-1", "sample-local")
        self.assertEqual(len(run["steps"]), 11)
        self.assertTrue(all(st["frame"] == "" for st in run["steps"]))


class UnexercisedPass(unittest.TestCase):
    """A PASS that never reached the product is unmeasured, never proven."""

    def _copy_run(self, edit):
        tmp = tempfile.mkdtemp(prefix="pg-walk-")
        self.addCleanup(shutil.rmtree, tmp, True)
        run = os.path.join(tmp, "walkthrough")
        shutil.copytree(os.path.join(SAMPLE, "walkthrough"), run)
        path = os.path.join(run, "results.jsonl")
        with open(path, encoding="utf-8") as f:
            recs = [json.loads(ln) for ln in f if ln.strip()]
        for r in recs:
            if r["step"] == "S1":
                edit(r)
        with open(path, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in recs))
        return run

    def _ingest(self, run):
        world = wm.compile_file(WORLD)
        led = proof.new_ledger(world.product)
        out = proof.ingest_walkthrough(led, world, run, "commit-A", "sample-local")
        return out, proof.statuses(led, "commit-A")

    def test_an_unexercised_pass_is_unmeasured_and_proves_no_cell(self):
        def strip(r):
            r.update(observed=0, requests=[], badResponses=[], screenshot="")
            r.pop("status", None)
        _, base = self._ingest(self._copy_run(lambda r: None))
        run, table = self._ingest(self._copy_run(strip))
        s1 = [st for st in run["steps"] if st["key"] == "S1"][0]
        self.assertEqual(s1["result"], "unmeasured")
        self.assertEqual(s1["outcome"], "PASS")
        lost = [k for k in base if proof.status_of(base, k) == "proven" and proof.status_of(table, k) != "proven"]
        self.assertTrue(lost, "the unexercised S1 pass still proves its cell")
        gained = [k for k in table if proof.status_of(table, k) == "proven" and proof.status_of(base, k) != "proven"]
        self.assertEqual(gained, [])

    def test_observed_must_be_a_count_not_true_or_a_string(self):
        for bad in (True, "3", 2.5, -1, None, [1]):
            def strip(r, bad=bad):
                r.update(observed=bad, requests=[], badResponses=[], screenshot="")
                r.pop("status", None)
            run, _ = self._ingest(self._copy_run(strip))
            s1 = [st for st in run["steps"] if st["key"] == "S1"][0]
            self.assertEqual(s1["result"], "unmeasured", f"observed={bad!r} counted as a network observation")

    def test_a_positive_observed_count_alone_is_exercised(self):
        def only_count(r):
            r.update(observed=2, requests=[], badResponses=[])
            r.pop("status", None)
        run, _ = self._ingest(self._copy_run(only_count))
        s1 = [st for st in run["steps"] if st["key"] == "S1"][0]
        self.assertEqual(s1["result"], "pass")

    def test_an_exercised_pass_still_proves(self):
        run, table = self._ingest(self._copy_run(lambda r: None))
        s1 = [st for st in run["steps"] if st["key"] == "S1"][0]
        self.assertEqual(s1["result"], "pass")


class EveryResultIsKept(unittest.TestCase):
    """Each source record is its own observation: a failure is never merged away into a pass.

    One test per way evidence enters the ledger (walkthrough, Playwright, document, direct add).
    """

    def setUp(self):
        self.world = wm.compile_file(WORLD)
        self.tmp = tempfile.mkdtemp(prefix="pg-keep-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_walkthrough_pass_and_fail_at_the_same_moment_both_count(self):
        base = {"step": "S1", "runId": "r1", "observed": 1, "at": "2026-12-01T00:00:00Z"}
        d = write_walk(self.tmp, dict(base, outcome="PASS"), dict(base, outcome="FAIL"))
        led = proof.new_ledger(self.world.product)
        proof.ingest_walkthrough(led, self.world, d, "c1", "e")
        self.assertEqual(len(led["observations"]), 2)
        self.assertNotEqual(proof.status_of(proof.statuses(led, "c1"), "S1/start_trial"), "proven")

    def test_reading_the_same_walkthrough_twice_adds_nothing_new(self):
        led = proof.new_ledger(self.world.product)
        run = os.path.join(SAMPLE, "walkthrough")
        first = proof.ingest_walkthrough(led, self.world, run, "c1", "e")["added"]
        again = proof.ingest_walkthrough(led, self.world, run, "c1", "e")["added"]
        self.assertGreater(first, 0)
        self.assertEqual(again, 0)

    def test_two_playwright_tests_on_one_cell_at_the_same_moment_both_count(self):
        def same_moment(report):
            specs = report["suites"][0]["specs"]
            twin = json.loads(json.dumps(specs[0]))
            twin["title"] = "a second check @cell:S1/start_trial"
            twin["tests"][0]["results"][0]["status"] = "failed"
            specs.append(twin)
        led = proof.new_ledger(self.world.product)
        proof.ingest_playwright(led, self.world, write_report(self.tmp, same_moment), "pw", "c1", "e")
        self.assertNotEqual(proof.status_of(proof.statuses(led, "c1"), "S1/start_trial"), "proven")

    def test_a_failed_try_with_no_start_time_is_not_dropped(self):
        def untimed_failure(report):
            spec = report["suites"][0]["specs"][0]
            results = spec["tests"][0]["results"]
            fail = dict(results[0], status="failed", retry=0)
            fail.pop("startTime", None)
            spec["tests"][0]["results"] = [fail, dict(results[0], retry=1)]
        led = proof.new_ledger(self.world.product)
        proof.ingest_playwright(led, self.world, write_report(self.tmp, untimed_failure), "pw", "c1", "e")
        self.assertNotEqual(proof.status_of(proof.statuses(led, "c1"), "S1/start_trial"), "proven")

    def test_document_pass_and_fail_in_one_place_both_count(self):
        led = proof.new_ledger(self.world.product)
        rec = {"cell": "S1/start_trial", "at": "2026-11-29", "ref": "one document"}
        proof.ingest_records(led, [dict(rec, result="pass"), dict(rec, result="fail")])
        self.assertEqual(proof.status_of(proof.statuses(led), "S1/start_trial"), "defect")

    def test_a_ledger_from_before_sources_is_not_counted_twice(self):
        led = proof.new_ledger(self.world.product)
        run = os.path.join(SAMPLE, "walkthrough")
        proof.ingest_walkthrough(led, self.world, run, "c1", "e")
        for o in led["observations"]:
            o.pop("source")
        self.assertEqual(proof.ingest_walkthrough(led, self.world, run, "c1", "e")["added"], 0)

    def test_a_run_observation_must_name_its_source_record(self):
        led = proof.new_ledger(self.world.product)
        with self.assertRaises(proof.LedgerError):
            proof.add(led, "S1/start_trial", "pass", "run", "2026-12-01T00:00:00Z", "r", run="r", commit="c")


class LabelsFollowTheResult(unittest.TestCase):
    """Every label the lab exports is worked out from the result, never stamped."""

    def _pack(self):
        world = wm.compile_file(WORLD)
        led = proof.new_ledger(world.product)
        run = proof.ingest_walkthrough(led, world, os.path.join(SAMPLE, "walkthrough"), "c1", "e")
        run["steps"][0]["result"] = "unmeasured"
        old = json.loads(json.dumps(run))
        old["id"], old["commit"] = "older", "c0"
        return pack.build(world, proof.statuses(led, "c1"), None, None, [run, old], commit="c1")

    def test_step_events_carry_the_label_of_their_result(self):
        pk = self._pack()
        got = {(e["run"], e["key"]): e["label"] for e in pack.events(pk) if e["type"] == "step"}
        first = pk["runs"][0]["steps"]
        self.assertEqual(got[(pk["runs"][0]["id"], first[0]["key"])], "UNMEASURED")
        measured = [st for st in first if st["result"] in ("pass", "fail", "gap")]
        self.assertTrue(measured)
        for st in measured:
            self.assertEqual(got[(pk["runs"][0]["id"], st["key"])], "VERIFIED")
        for st in pk["runs"][1]["steps"][1:]:
            if st["result"] in ("pass", "fail", "gap"):
                self.assertEqual(got[("older", st["key"])], "RECORDED")

    def test_the_pack_and_its_events_agree(self):
        pk = self._pack()
        events = [e for e in pack.events(pk) if e["type"] == "step"]
        stored = [st["label"] for run in pk["runs"] for st in run["steps"]]
        self.assertEqual([e["label"] for e in events], stored)


class OnlyAdmittedStepsAreVerified(unittest.TestCase):
    """A step the ledger did not take in is never labelled VERIFIED, whatever its result says."""

    def setUp(self):
        self.world = wm.compile_file(WORLD)
        self.tmp = tempfile.mkdtemp(prefix="pg-admit-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _labels(self, run, led):
        pk = pack.build(self.world, proof.statuses(led, "c1"), None, None, [run], commit="c1")
        events = {e["key"]: e["label"] for e in pack.events(pk) if e["type"] == "step"}
        return {st["key"]: (st["label"], events[st["key"]]) for st in pk["runs"][0]["steps"]}

    def test_a_playwright_test_refused_for_no_time_is_not_verified(self):
        with open(REPORT, encoding="utf-8") as f:
            report = json.load(f)
        report.get("stats", {}).pop("startTime", None)
        spec = report["suites"][0]["specs"][0]
        for r in spec["tests"][0]["results"]:
            r.pop("startTime", None)
        path = os.path.join(self.tmp, "pw.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(report, f)
        led = proof.new_ledger(self.world.product)
        run = proof.ingest_playwright(led, self.world, path, "pw", "c1", "e")
        key = f"{spec.get('file') or report['suites'][0]['file']}::{spec['title']}"
        self.assertTrue(run["problems"])
        self.assertEqual(self._labels(run, led)[key], ("UNMEASURED", "UNMEASURED"))

    def test_a_walkthrough_step_with_no_cell_is_not_verified(self):
        d = os.path.join(self.tmp, "walk")
        os.makedirs(d)
        rec = {"step": "no-such-screen", "runId": "r1", "outcome": "PASS", "observed": 1,
               "at": "2026-12-01T00:00:00Z"}
        with open(os.path.join(d, "results.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        led = proof.new_ledger(self.world.product)
        run = proof.ingest_walkthrough(led, self.world, d, "c1", "e")
        self.assertEqual(run["unmapped"], ["no-such-screen"])
        self.assertNotEqual(self._labels(run, led)["no-such-screen"][0], "VERIFIED")

    def test_the_console_asks_whether_the_step_was_taken_in(self):
        with open(os.path.join(ROOT, "assets", "lab-console.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertIn("st.admitted === true", html)
        self.assertIn("admitted: st.admitted", html)


def pk_steps(case, led, run):
    return pack.build(case.world, proof.statuses(led, "c1"), None, None, [run], commit="c1")["runs"][0]["steps"]


class RefusedStepsAreUnmeasuredEverywhere(unittest.TestCase):
    """A step the ledger refused carries result "unmeasured" in the data itself, so no surface
    (pack, events, label, console chip, tick, word) can show it as a success."""

    def setUp(self):
        self.world = wm.compile_file(WORLD)
        self.tmp = tempfile.mkdtemp(prefix="pg-refuse-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _pw(self, mutate):
        path = write_report(self.tmp, lambda report: mutate(report, report["suites"][0]["specs"][0]["tests"][0]))
        with open(path, encoding="utf-8") as f:
            report = json.load(f)
        spec = report["suites"][0]["specs"][0]
        led = proof.new_ledger(self.world.product)
        run = proof.ingest_playwright(led, self.world, path, "pw", "c1", "e")
        return led, run, f"{spec.get('file') or report['suites'][0]['file']}::{spec['title']}"

    def _everywhere(self, led, run, key):
        pk = pack.build(self.world, proof.statuses(led, "c1"), None, None, [run], commit="c1")
        st = next(x for x in pk["runs"][0]["steps"] if x["key"] == key)
        ev = next(e for e in pack.events(pk) if e["type"] == "step" and e["key"] == key)
        return st, ev

    def assertUnmeasured(self, led, run, key):
        st, ev = self._everywhere(led, run, key)
        self.assertEqual((st["result"], st["label"], st["admitted"]), ("unmeasured", "UNMEASURED", False))
        self.assertEqual((ev["result"], ev["label"], ev["admitted"]), ("unmeasured", "UNMEASURED", False))
        self.assertTrue(ev["refused"])
        self.assertTrue(st["refused"])
        self.assertTrue(st["note"].startswith("not counted: "))

    def test_untimed_playwright_test(self):
        def untime(report, test):
            report.get("stats", {}).pop("startTime", None)
            for r in test["results"]:
                r.pop("startTime", None)
        led, run, key = self._pw(untime)
        st, _ = self._everywhere(led, run, key)
        self.assertEqual(st["claimed"], "pass")
        self.assertUnmeasured(led, run, key)

    def test_playwright_test_with_no_tries(self):
        led, run, key = self._pw(lambda report, test: test.__setitem__("results", []))
        self.assertUnmeasured(led, run, key)

    def test_playwright_test_with_no_cell(self):
        def uncell(report, test):
            spec = report["suites"][0]["specs"][0]
            spec["title"] = "no cell named here"
            spec["tags"] = []
            for t in spec["tests"]:
                t["annotations"] = []
        led, run, key = self._pw(uncell)
        self.assertIn(key, run["unmapped"])
        self.assertUnmeasured(led, run, key)

    def test_walkthrough_step_with_no_cell(self):
        d = os.path.join(self.tmp, "walk")
        os.makedirs(d)
        rec = {"step": "no-such-screen", "runId": "r1", "outcome": "PASS", "observed": 1,
               "at": "2026-12-01T00:00:00Z"}
        with open(os.path.join(d, "results.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        led = proof.new_ledger(self.world.product)
        run = proof.ingest_walkthrough(led, self.world, d, "c1", "e")
        self.assertUnmeasured(led, run, "no-such-screen")

    def test_run_saved_without_admission_record(self):
        old = {"id": "old", "kind": "walkthrough", "lane": "L3", "commit": "c1", "env": "e", "source": "s", "sha256": "", "added": 0, "unmapped": [], "problems": [],
               "steps": [{"key": "k", "title": "t", "outcome": "PASS", "result": "pass", "cell": "",
                          "at": "", "ms": None, "frame": "", "note": "", "url": "",
                          "console_errors": [], "bad_responses": []}]}
        led = proof.new_ledger(self.world.product)
        self.assertUnmeasured(led, old, "k")

    def test_an_admitted_pass_is_untouched(self):
        led, run, key = self._pw(lambda report, test: None)
        st, ev = self._everywhere(led, run, key)
        self.assertEqual((st["result"], st["label"], ev["label"]), ("pass", "VERIFIED", "VERIFIED"))
        self.assertNotIn("refused", st)
        failed = next(x for x in pk_steps(self, led, run) if x["result"] == "fail")
        self.assertTrue(failed["note"])
        self.assertNotIn("\x1b", failed["note"])

    def test_the_console_shows_only_what_the_ledger_holds(self):
        with open(os.path.join(ROOT, "assets", "lab-console.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertIn("var shown = measured(st) ? st.result : 'unmeasured';", html)
        self.assertIn("cls: shown,", html)
        self.assertIn("ok: shown === 'pass'", html)
        self.assertNotIn("cls: st.result", html)
        self.assertNotIn("it.kind === 'run' ? cur.outcome", html)
        self.assertNotIn("Recorded as</span>", html)
        self.assertNotIn("Recorded runs (verified)", html)
        self.assertIn("st.frame && measured(st)", html)
        self.assertIn("(another commit)", html)
        self.assertIn("after a failed try", html)


class EveryFileTheToolReadsIsChecked(unittest.TestCase):
    """The tool's own files (ledger, run list, policy, Jev plan and answers, the bar, the list of
    product screens) are read back from disk, so they are held to the same rule as evidence."""

    def setUp(self):
        self.world = wm.compile_file(WORLD)
        self.tmp = tempfile.mkdtemp(prefix="pg-own-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        r = lab("ingest", "walkthrough", os.path.join(SAMPLE, "walkthrough"), "--world", WORLD,
                "--state", self.state, "--commit", "c1", "--env", "e")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.sd = self.state

    def _edit(self, name, change):
        path = os.path.join(self.sd, name)
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        change(doc)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        return path

    def test_an_edited_ledger_is_refused_whole(self):
        def unknown_result(led):
            led["observations"][0]["result"] = "great"
        def no_ref(led):
            del led["observations"][0]["ref"]
        def bad_time(led):
            led["observations"][0]["at"] = 5
        for change in (unknown_result, no_ref, bad_time):
            path = os.path.join(self.sd, "proof.json")
            with open(path, encoding="utf-8") as f:
                keep = f.read()
            self._edit("proof.json", change)
            with self.assertRaises(proof.LedgerError, msg=change.__name__):
                proof.load(path, self.world.product)
            with open(path, "w", encoding="utf-8") as f:
                f.write(keep)

    def test_a_run_list_cannot_claim_what_the_ledger_never_took_in(self):
        led = proof.load(os.path.join(self.sd, "proof.json"), self.world.product)
        with open(os.path.join(self.sd, "runs.json"), encoding="utf-8") as f:
            runs = json.load(f)
        forged = json.loads(json.dumps(runs[0]))
        forged["id"] = "never-ingested"
        stray = dict(runs[0], steps=[dict(runs[0]["steps"][0], admitted="no", result="pass")])
        moved = dict(runs[0], source="/Users")
        out = proof.reconcile_runs(led, [forged, stray, moved])
        self.assertTrue(all(pack.step_label(r, st, "c1") != "VERIFIED" for r in out[:2] for st in r["steps"]))
        self.assertEqual(out[0]["source"], "")
        self.assertEqual(out[2]["source"], "")
        kept = proof.reconcile_runs(led, runs)
        self.assertTrue(any(pack.step_label(kept[0], st, "c1") == "VERIFIED" for st in kept[0]["steps"]))
        for bad in ({"runs": 1}, [1], [{"id": "x"}]):
            with self.assertRaises(proof.LedgerError, msg=repr(bad)):
                proof.reconcile_runs(led, bad)

    def test_a_saved_result_that_disagrees_with_the_ledger_is_not_shown(self):
        led = proof.load(os.path.join(self.sd, "proof.json"), self.world.product)
        with open(os.path.join(self.sd, "runs.json"), encoding="utf-8") as f:
            runs = json.load(f)
        run = runs[0]
        target = next(st for st in run["steps"] if st.get("admitted") is True and st["result"] == "pass")
        for o in led["observations"]:
            if o["run"] == run["id"] and o["cell"] == target["cell"]:
                o["result"] = "fail"            # the ledger holds a failure for this cell
        out = proof.reconcile_runs(led, [run])
        shown = [st for st in out[0]["steps"] if st.get("cell") == target["cell"]]
        self.assertTrue(shown)
        self.assertTrue(all(pack.step_label(out[0], st, "c1") == "UNMEASURED" for st in shown))
        self.assertTrue(any(pack.step_label(out[0], st, "c1") == "VERIFIED" for st in out[0]["steps"]))

    def test_reordered_tries_in_a_saved_run_are_not_shown(self):
        led = proof.new_ledger(self.world.product)
        ref = "r.json sha256:abc"
        proof.add(led, "S1/start_trial", "pass", "run", "2026-12-01T00:00:00Z", ref, run="p1", commit="c1",
                  source="test 0 try 0")
        proof.add(led, "S1/start_trial", "fail", "run", "2026-12-01T00:01:00Z", ref, run="p1", commit="c1",
                  source="test 0 try 1")
        step = {"cell": "S1/start_trial", "key": "k", "title": "t", "outcome": "flaky", "frame": "",
                "admitted": True, "result": "pass", "at": "2026-12-01T00:01:00Z",
                "tries": [{"result": "fail", "at": "2026-12-01T00:01:00Z"},
                          {"result": "pass", "at": "2026-12-01T00:00:00Z"}]}
        run = {"id": "p1", "commit": "c1", "source": "r.json", "sha256": "abc", "kind": "playwright",
               "lane": "l", "env": "e", "unmapped": []}
        out = proof.reconcile_runs(led, [dict(run, steps=[step])])
        self.assertEqual(pack.step_label(out[0], out[0]["steps"][0], "c1"), "UNMEASURED")
        honest = dict(step, result="fail", tries=[{"result": "pass", "at": "2026-12-01T00:00:00Z"},
                                                  {"result": "fail", "at": "2026-12-01T00:01:00Z"}])
        headline = dict(honest, result="pass")          # tries are right, the step's own result is not
        moved = dict(honest, tries=[{"result": "pass", "at": "2026-12-01T00:00:00Z"},
                                    {"result": "fail", "at": "2026-12-01T09:00:00Z"}])
        for bad in (headline, moved):
            out = proof.reconcile_runs(led, [dict(run, steps=[bad])])
            self.assertEqual(pack.step_label(out[0], out[0]["steps"][0], "c1"), "UNMEASURED", bad)
        out = proof.reconcile_runs(led, [dict(run, steps=[honest])])
        self.assertEqual(pack.step_label(out[0], out[0]["steps"][0], "c1"), "VERIFIED")

    def test_a_missing_records_file_is_an_error_not_an_empty_file(self):
        r = lab("ingest", "records", os.path.join(self.tmp, "no-such.json"), "--world", WORLD,
                "--state", self.state)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("RECORDED", r.stdout)

    def test_a_gate_with_nothing_to_measure_is_unknown(self):
        raw = json.loads(json.dumps(self.world.raw))
        raw["bar"] = {"gates": [{"id": "g", "kind": "no_defects", "ranks": ["legal"]}]}
        for st in raw["states"].values():
            for o in st.get("options", {}).values():
                if o.get("rank") == "legal":
                    o["rank"] = "other"
        w = wm.World(raw, "")
        self.assertEqual(gates.evaluate(w, {}, None, None)["gates"][0]["result"], "UNKNOWN")
        d = gates.drift(self.world, [])
        g = [x for x in gates.evaluate(self.world, {}, None, d)["gates"] if x["kind"] == "drift_max"][0]
        self.assertEqual(g["result"], "UNKNOWN")

    def test_gate_settings_that_measure_nothing_are_refused(self):
        for gate in ({"kind": "no_defects", "ranks": ["legl"]}, {"kind": "no_defects"},
                     {"kind": "all_proven", "ranks": ["core"], "min_passes": "3"},
                     {"kind": "vouched_min", "min": -1}, {"kind": "vouched_min"},
                     {"kind": "band_max", "max": float("inf")}, {"kind": "timeouts_max", "max": None},
                     {"kind": "drift_max", "max": 0.5}):
            raw = {"bar": {"gates": [dict(gate, id="g")]}}
            self.assertTrue(gates.validate_bar(raw), gate)
        self.assertTrue(gates.validate_bar({"bar": []}))
        self.assertEqual(gates.validate_bar({"bar": {"gates": gates.DEFAULT_GATES}}), [])

    def _plan(self):
        out = os.path.join(self.tmp, "jev")
        return jevplan.plan(self.world, out, "proving-ground/jev")

    def _answers(self, plan_doc, value=0.5):
        results = []
        for st in plan_doc["states"]:
            for card in st["cards"]:
                results.append({"path": card["path"], "model": "t", "answers": {
                    tid: {"type": "choice", "probabilities": {i: value for i in order}}
                    for tid, order in zip(st["templates"], st["orders"])}})
        return {"results": results, "actual_usd": 0.0}

    def test_jev_answers_are_checked_before_they_reach_the_policy(self):
        plan_doc = self._plan()
        cells, report = jevplan.ingest(self.world, plan_doc, [self._answers(plan_doc, float("inf"))])
        self.assertEqual(cells, {})
        self.assertTrue(report["unavailable"])
        for usd in (float("nan"), -1, "1"):
            doc = dict(self._answers(plan_doc), actual_usd=usd)
            with self.assertRaises(ValueError, msg=repr(usd)):
                jevplan.ingest(self.world, plan_doc, [doc])
        with self.assertRaises(ValueError):
            jevplan.ingest(self.world, plan_doc, [self._answers(plan_doc), self._answers(plan_doc)])
        with self.assertRaises(ValueError):
            jevplan.ingest(self.world, plan_doc, ["not an object"])

    def test_a_plan_from_another_map_is_refused(self):
        plan_doc = self._plan()
        other = json.loads(json.dumps(plan_doc))
        other["world_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            jevplan.ingest(self.world, other, [self._answers(plan_doc)])
        foreign = json.loads(json.dumps(plan_doc))
        foreign["states"][0]["orders"][0] = ["zz" + x for x in foreign["states"][0]["orders"][0]]
        with self.assertRaises(ValueError):
            jevplan.ingest(self.world, foreign, [self._answers(plan_doc)])

    def test_a_policy_from_another_product_or_schema_is_refused(self):
        for policy in ({"schema": sim.POLICY_SCHEMA, "product": "other", "cells": {}},
                       {"schema": "x", "product": self.world.product, "cells": {}},
                       {"schema": sim.POLICY_SCHEMA, "product": self.world.product, "cells": []},
                       ["not", "a", "policy"]):
            with self.assertRaises(ValueError, msg=repr(policy)):
                sim.simulate(self.world, {}, policy, journeys=20, seed=1, exemplars=0)
            with self.assertRaises(ValueError, msg=repr(policy)):
                jevplan.merge_policy(policy, self.world.product, {})
            with self.assertRaises(ValueError, msg=repr(policy)):
                calibrate.apply(policy, self.world.product, {})


class SourceFilesAreUntrusted(unittest.TestCase):
    """Any JSON type in a source file: it never counts as evidence, flips a result, puts the
    ledger out of time order, or crashes after the ledger is written."""

    def setUp(self):
        self.world = wm.compile_file(WORLD)
        self.tmp = tempfile.mkdtemp(prefix="pg-shape-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _walk(self, *recs):
        d = write_walk(self.tmp, *recs)
        led = proof.new_ledger(self.world.product)
        return led, (lambda: proof.ingest_walkthrough(led, self.world, d, "c1", "e"))

    def _line(self, **kw):
        rec = {"step": "S1", "runId": "r1", "outcome": "PASS", "observed": 1, "at": "2026-12-01T00:00:00Z"}
        rec.update(kw)
        return rec

    def _pw(self, mutate):
        path = write_report(self.tmp, mutate)
        led = proof.new_ledger(self.world.product)
        return led, proof.ingest_playwright(led, self.world, path, "pw", "c1", "e")

    def test_a_time_of_the_wrong_type_never_reaches_the_ledger(self):
        led = proof.new_ledger(self.world.product)
        for at in (5, True, "zzz", " ", "", None, ["2026-12-01"]):
            with self.assertRaises(proof.LedgerError, msg=repr(at)):
                proof.add(led, "S1/ok", "pass", "run", at, "ref", run="r", commit="c1", source="x")
        self.assertEqual(led["observations"], [])

    def test_a_playwright_try_with_a_bad_time_takes_the_tests_good_time(self):
        def bad(report):
            report["suites"][0]["specs"][0]["tests"][0]["results"][0]["startTime"] = 5
        led, run = self._pw(bad)
        proof.statuses(led, "c1")        # must not raise
        self.assertTrue(all(isinstance(o["at"], str) for o in led["observations"]))

    def test_observations_are_ordered_by_real_time_not_by_text(self):
        led = proof.new_ledger(self.world.product)
        # 10:00 at +10:00 is 00:00 UTC, five hours before the pass, so the pass is the latest.
        proof.add(led, "S1/ok", "fail", "run", "2026-12-12T10:00:00+10:00", "ref", run="r", commit="c1", source="a")
        proof.add(led, "S1/ok", "pass", "run", "2026-12-12T05:00:00Z", "ref", run="r", commit="c1", source="b")
        self.assertEqual(proof.status_of(proof.statuses(led, "c1"), "S1/ok"), "flaky")

    def test_an_unreadable_line_that_could_be_a_failure_refuses_the_run(self):
        for bad in (self._line(outcome="FAIL", runId=""), self._line(outcome="fail"),
                    self._line(outcome="FAIL", at="zzz"), self._line(outcome=["FAIL"]),
                    self._line(outcome="EXPECTED-BY-CODE", at=5)):
            led, go = self._walk(self._line(step="S2"), bad)
            with self.assertRaises(proof.LedgerError, msg=repr(bad)):
                go()
            self.assertEqual(led["observations"], [], repr(bad))

    def test_a_line_that_is_not_json_refuses_the_run(self):
        d = tempfile.mkdtemp(dir=self.tmp)
        with open(os.path.join(d, "results.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(self._line()) + "\n")
            f.write('{"step": "S1", "runId": "r1", "outcome": "FAIL", "at": "2026-12-02T00:0\n')
        led = proof.new_ledger(self.world.product)
        with self.assertRaises(proof.LedgerError):
            proof.ingest_walkthrough(led, self.world, d, "c1", "e")
        self.assertEqual(led["observations"], [])

    def test_a_failure_naming_a_cell_off_the_map_refuses_the_run(self):
        for bad in (self._line(step="S1", outcome="FAIL", cell="S1/typo"),
                    self._line(step="S1", outcome="FAIL", cell=["S1/start_trial"])):
            led, go = self._walk(self._line(step="S1"), bad)
            with self.assertRaises(proof.LedgerError, msg=repr(bad)):
                go()
            self.assertEqual(led["observations"], [])

    def test_one_file_proves_one_commit(self):
        d = tempfile.mkdtemp(dir=self.tmp)
        with open(os.path.join(d, "results.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(self._line()) + "\n")
        led = proof.new_ledger(self.world.product)
        proof.ingest_walkthrough(led, self.world, d, "c1", "e")
        before = json.dumps(led, sort_keys=True)
        with self.assertRaises(proof.LedgerError):
            proof.ingest_walkthrough(led, self.world, d, "c2", "e")
        self.assertEqual(json.dumps(led, sort_keys=True), before)

    def test_a_test_naming_two_cells_refuses_the_report(self):
        def two(report):
            t = report["suites"][0]["specs"][1]["tests"][0]
            t["annotations"] = [{"type": "cell", "description": "S2/ok"}, {"type": "cell", "description": "S2/leave"}]
        with self.assertRaises(proof.LedgerError):
            self._pw(two)

    def test_a_failing_test_naming_a_cell_off_the_map_refuses_the_report(self):
        def typo(report):
            spec = report["suites"][0]["specs"][1]
            spec["title"] = "failing test"
            spec["tags"] = []
            spec["tests"][0]["annotations"] = [{"type": "cell", "description": "S2/typo"}]
        with self.assertRaises(proof.LedgerError):
            self._pw(typo)

    def test_a_bad_runs_file_stops_the_ingest_before_the_ledger_is_written(self):
        state = os.path.join(self.tmp, "state2")
        r0 = lab("ingest", "walkthrough", os.path.join(SAMPLE, "walkthrough"),
                 "--world", WORLD, "--state", state, "--commit", "c1", "--env", "e")
        self.assertEqual(r0.returncode, 0, r0.stdout + r0.stderr)
        runs = os.path.join(state, "runs.json")
        ledger = os.path.join(state, "proof.json")
        with open(runs, "w", encoding="utf-8") as f:
            json.dump({"not": "a list"}, f)
        with open(ledger, encoding="utf-8") as f:
            before = f.read()
        copy = os.path.join(self.tmp, "walk-copy")
        shutil.copytree(os.path.join(SAMPLE, "walkthrough"), copy)
        r = lab("ingest", "walkthrough", copy, "--world", WORLD, "--state", state, "--commit", "c2", "--env", "e")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)
        with open(ledger, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)

    def test_an_unreadable_pass_is_dropped_and_the_rest_kept(self):
        led, go = self._walk(self._line(step="S2"), self._line(runId=""))
        run = go()
        self.assertEqual([st["key"] for st in run["steps"]], ["S2"])
        self.assertTrue(run["problems"])

    def test_odd_types_in_a_walkthrough_line_do_not_crash(self):
        led, go = self._walk(self._line(consoleErrors=5, title=7, persona={}))
        run = go()
        self.assertEqual(len(run["steps"]), 1)

    def test_a_blank_request_address_is_not_network_evidence(self):
        led, go = self._walk(self._line(observed=0, requests=[{"url": " "}], badResponses=[{"url": ""}]))
        self.assertEqual(go()["steps"][0]["result"], "unmeasured")

    def test_odd_types_in_a_playwright_report_do_not_crash(self):
        def bad(report):
            t = report["suites"][0]["specs"][0]["tests"][0]
            t["annotations"] = "cell"
            report["stats"] = []
        led, run = self._pw(bad)
        proof.statuses(led, "c1")

    def test_an_entry_that_is_not_a_test_record_refuses_the_report(self):
        for where in ("suites", "specs", "tests", "results"):
            def bad(report, where=where):
                spec = report["suites"][0]["specs"][0]
                target = {"suites": report["suites"], "specs": report["suites"][0]["specs"],
                          "tests": spec["tests"], "results": spec["tests"][0]["results"]}[where]
                target.append("failed")
            with self.assertRaises(proof.LedgerError, msg=where):
                self._pw(bad)

    def test_a_try_status_playwright_never_writes_refuses_the_report(self):
        for status in (["passed"], "crashed", None, 1):
            def bad(report, status=status):
                report["suites"][0]["specs"][0]["tests"][0]["results"][0]["status"] = status
            with self.assertRaises(proof.LedgerError, msg=repr(status)):
                self._pw(bad)

    def test_a_failed_test_with_no_tries_refuses_the_report(self):
        for status in ("unexpected", "flaky", ""):
            def add(report, status=status):
                spec = report["suites"][0]["specs"][0]
                twin = json.loads(json.dumps(spec["tests"][0]))
                twin["results"] = []
                twin["status"] = status
                spec["tests"].append(twin)
            with self.assertRaises(proof.LedgerError, msg=repr(status)):
                self._pw(add)

    def test_a_test_whose_status_disagrees_with_its_tries_refuses_the_report(self):
        def say(report):
            t = report["suites"][0]["specs"][0]["tests"][0]
            t["status"] = "unexpected"
            for r in t["results"]:
                r["status"] = "passed"
        with self.assertRaises(proof.LedgerError):
            self._pw(say)

    def test_report_totals_or_errors_that_show_a_missing_failure_refuse_the_report(self):
        cases = [lambda r: r.__setitem__("errors", [{"message": "global setup failed"}]),
                 lambda r: r["stats"].__setitem__("unexpected", 2),
                 lambda r: r["stats"].__setitem__("flaky", 1),
                 lambda r: r["stats"].__setitem__("unexpected", "1")]
        for i, change in enumerate(cases):
            with self.assertRaises(proof.LedgerError, msg=i):
                self._pw(change)

    def test_one_evidence_key_cannot_name_two_cells(self):
        with open(WORLD, encoding="utf-8") as f:
            raw = json.load(f)
        owner = next((sid, oid, o["keys"][0]) for sid, st in raw["states"].items()
                     for oid, o in st.get("options", {}).items() if o.get("keys"))
        other = next((sid, oid) for sid, st in raw["states"].items()
                     for oid in st.get("options", {}) if (sid, oid) != owner[:2])
        raw["states"][other[0]]["options"][other[1]].setdefault("keys", []).append(owner[2])
        errors, _ = wm.validate(raw)
        self.assertTrue(any("already listed" in e for e in errors), errors)
        with self.assertRaises(wm.WorldError):
            wm.World(raw, "x")

    def _raw(self):
        with open(WORLD, encoding="utf-8") as f:
            return json.load(f)

    def _map_refuses(self, change, words):
        raw = self._raw()
        change(raw)
        errors, _ = wm.validate(raw)
        self.assertTrue(any(words in e for e in errors), errors)

    def test_a_key_may_not_carry_another_cells_name(self):
        def state_name(raw):          # S2 has its own S2/ok, so "S2" on S1/leave has two meanings
            raw["states"]["S1"]["options"]["leave"]["keys"] = ["S2"]
        def cell_name(raw):
            raw["states"]["S1"]["options"]["leave"]["keys"] = ["S2/ok"]
        self._map_refuses(state_name, "also a state or cell name")
        self._map_refuses(cell_name, "also a state or cell name")

    def test_a_key_no_result_could_reach_is_refused(self):
        for key in (" pay ", "", "pay "):
            def spaced(raw, key=key):
                raw["states"]["S1"]["options"]["leave"]["keys"] = [key]
            self._map_refuses(spaced, "blank or has spaces")

    def test_a_line_that_names_one_cell_and_implies_another_refuses_the_run(self):
        led, go = self._walk(self._line(step="S2", outcome="FAIL", cell="S2/leave"))
        with self.assertRaises(proof.LedgerError):
            go()
        self.assertEqual(led["observations"], [])

    def test_one_ledger_one_version_of_the_map(self):
        d = tempfile.mkdtemp(dir=self.tmp)
        with open(os.path.join(d, "results.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(self._line()) + "\n")
        led = proof.new_ledger(self.world.product)
        proof.ingest_walkthrough(led, self.world, d, "c1", "e")
        changed = wm.World(self._raw(), "f" * 64)
        before = json.dumps(led, sort_keys=True)
        d2 = tempfile.mkdtemp(dir=self.tmp)
        with open(os.path.join(d2, "results.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(self._line(runId="r2", at="2026-12-02T00:00:00Z")) + "\n")
        with self.assertRaises(proof.LedgerError):
            proof.ingest_walkthrough(led, changed, d2, "c1", "e")
        self.assertEqual(json.dumps(led, sort_keys=True), before)

    def test_cycle_refuses_a_state_folder_from_another_map(self):
        state = os.path.join(self.tmp, "state-map")
        r0 = lab("ingest", "walkthrough", os.path.join(SAMPLE, "walkthrough"),
                 "--world", WORLD, "--state", state, "--commit", "c1", "--env", "e")
        self.assertEqual(r0.returncode, 0, r0.stdout + r0.stderr)
        changed = os.path.join(self.tmp, "world-changed.json")
        raw = self._raw()
        raw["title"] = raw.get("title", "") + " (changed)"
        with open(changed, "w", encoding="utf-8") as f:
            json.dump(raw, f)
        r = lab("cycle", changed, "--state", state, "--commit", "c1")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("another version of the map", r.stdout)

    def test_a_plain_word_in_a_title_does_not_name_a_cell(self):
        def plain(report):
            spec = report["suites"][0]["specs"][0]
            spec["tags"] = []
            spec["title"] = "see cell:S1/start_trial for details"
        led, run = self._pw(plain)
        self.assertFalse(any(o["cell"] == "S1/start_trial" for o in led["observations"]))

    def test_a_name_given_twice_in_one_object_is_refused(self):
        bad = os.path.join(self.tmp, "dup-world.json")
        with open(WORLD, encoding="utf-8") as f:
            text = f.read()
        with open(bad, "w", encoding="utf-8") as f:
            f.write(text.replace('"schema"', '"product": "other", "schema"', 1))
        with self.assertRaises(wm.WorldError):
            wm.compile_file(bad)
        d = tempfile.mkdtemp(dir=self.tmp)
        with open(os.path.join(d, "results.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(self._line()) + "\n")
            f.write('{"step": "S1", "runId": "r1", "outcome": "PASS", "outcome": "FAIL", '
                    '"observed": 1, "at": "2026-12-02T00:00:00Z"}\n')
        led = proof.new_ledger(self.world.product)
        with self.assertRaises(proof.LedgerError):
            proof.ingest_walkthrough(led, self.world, d, "c1", "e")

    def test_an_outcome_table_must_map_to_known_results(self):
        for table in ({"PASS": "passed"}, {}, ["PASS"], {"PASS": None}):
            def odd(raw, table=table):
                raw.setdefault("evidence", {})["outcomes"] = table
            self._map_refuses(odd, "evidence.outcomes")
        def not_object(raw):
            raw["evidence"] = []
        self._map_refuses(not_object, "evidence must be an object")

    def _observed(self, *rows):
        path = os.path.join(tempfile.mkdtemp(dir=self.tmp), "observed.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")
        return path

    def test_an_observed_count_must_be_a_whole_count(self):
        row = {"persona": "owner", "state": "S1", "option": "start_trial"}
        for n in ("30", True, 2.5, 0, -3, None):
            path = self._observed(dict(row, n=n))
            with self.assertRaises(ValueError, msg=repr(n)):
                calibrate.read_observed(path)
            with self.assertRaises(ValueError, msg=repr(n)):
                calibrate.calibrate(self.world, None, [dict(row, n=n)])
        self.assertEqual(len(calibrate.read_observed(self._observed(dict(row, n=30)))), 1)

    def test_observed_rows_name_only_real_traits_and_are_read_strictly(self):
        row = {"persona": "owner", "state": "S1", "option": "start_trial", "n": 5}
        for traits in ({"experience": "expert"}, {"mood": "calm"}, ["novice"], {"experience": 1}):
            with self.assertRaises(ValueError, msg=repr(traits)):
                calibrate.calibrate(self.world, None, [dict(row, traits=traits)])
        for line in ('{"persona": "owner", "state": "S1", "option": "leave", "option": "start_trial"}',
                     "[1, 2]", '{"persona": " ", "state": "S1", "option": "leave"}'):
            with self.assertRaises(ValueError, msg=line):
                calibrate.read_observed(self._observed(line))

    def test_a_policy_cell_never_counts_as_observed_unless_it_says_so_with_a_count(self):
        key = "owner|S1|"
        for cell in ({"p": {"start_trial": 0.5, "leave": 0.5}},
                     {"p": {"start_trial": 0.5, "leave": 0.5}, "source": "observed"},
                     {"p": {"start_trial": 0.5, "leave": 0.5}, "source": "observed", "n": True},
                     {"p": {"start_trial": "0.5", "leave": 0.5}, "source": "jev"},
                     {"p": {"start_trial": float("nan"), "leave": 0.5}, "source": "jev"},
                     {"p": {"start_trial": -1, "leave": 2}, "source": "jev"}):
            policy = {"schema": sim.POLICY_SCHEMA, "product": self.world.product, "cells": {key: cell}}
            with self.assertRaises(ValueError, msg=repr(cell)):
                sim.simulate(self.world, {}, policy, journeys=50, seed=1, exemplars=0)
        ok = {"schema": sim.POLICY_SCHEMA, "product": self.world.product, "cells": {key: {"p": {"start_trial": 0.5, "leave": 0.5},
                                                          "source": "observed", "n": 40}}}
        sim.simulate(self.world, {}, ok, journeys=50, seed=1, exemplars=0)

    def test_a_skipped_test_with_no_tries_is_left_out_quietly(self):
        def skip(report):
            spec = report["suites"][0]["specs"][0]
            twin = json.loads(json.dumps(spec["tests"][0]))
            twin["results"] = []
            twin["status"] = "skipped"
            spec["tests"].append(twin)
        self._pw(skip)

    def test_a_timeless_test_that_failed_refuses_the_report(self):
        def bad(report):
            report.get("stats", {}).pop("startTime", None)
            for r in report["suites"][0]["specs"][1]["tests"][0]["results"]:
                r.pop("startTime", None)
        with open(REPORT, encoding="utf-8") as f:
            spec = json.load(f)["suites"][0]["specs"][1]
        self.assertIn("failed", [r["status"] for r in spec["tests"][0]["results"]])
        with self.assertRaises(proof.LedgerError):
            self._pw(bad)

    def test_a_test_marked_expected_to_fail(self):
        def mark(report):
            spec = report["suites"][0]["specs"][0]
            spec["tests"][0]["expectedStatus"] = "failed"
        led, run = self._pw(mark)
        first = run["steps"][0]
        statuses = {tr["result"] for tr in first["tries"]}
        self.assertNotIn("pass", statuses, "a pass of a test expected to fail counted as a pass")
        for tr in first["tries"]:
            self.assertIn(tr["result"], ("gap", "unmeasured"))

    def test_bad_document_records_change_nothing(self):
        good = {"cell": "S2/ok", "result": "pass", "at": "2026-11-29", "ref": "doc"}
        for bad in ({"cell": ["S2/ok"], "result": "pass", "at": "2026-11-29"},
                    {"cell": "S2/okk", "result": "pass", "at": "2026-11-29"},
                    {"cell": "S2/ok", "result": "passed", "at": "2026-11-29"},
                    {"cell": "S2/ok", "result": "pass", "at": 5}, "S2/ok"):
            led = proof.new_ledger(self.world.product)
            with self.assertRaises(proof.LedgerError, msg=repr(bad)):
                proof.ingest_records(led, [good, bad], world=self.world)
            self.assertEqual(led["observations"], [], repr(bad))
        with self.assertRaises(proof.LedgerError):
            proof.ingest_records(proof.new_ledger(self.world.product), {"cell": "S2/ok"}, world=self.world)
        led = proof.new_ledger(self.world.product)
        self.assertEqual(proof.ingest_records(led, [dict(good, note=None)], world=self.world), 1)

    def test_the_command_refuses_a_misshapen_file_without_writing(self):
        state = os.path.join(self.tmp, "state")
        path = os.path.join(self.tmp, "weird.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"suites": [{"specs": [{"tests": [{"results": [{"status": ["passed"], "startTime": "2026-12-01T00:00:00Z"}]}]}]}]}, f)
        r = lab("ingest", "playwright", path, "--world", WORLD, "--state", state,
                "--commit", "c1", "--env", "e", "--run", "w")
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("NOT INGESTED", r.stdout)
        self.assertEqual(os.listdir(state), [], "a refused ingest left a file in the state folder")


class ConsoleIsOffline(unittest.TestCase):
    """The console page asks the network for nothing: no fonts, no outside images, no outside packs."""

    def setUp(self):
        with open(os.path.join(ROOT, "assets", "lab-console.html"), encoding="utf-8") as f:
            self.html = f.read()

    def test_no_outside_address_anywhere_in_the_page(self):
        import re
        self.assertEqual(re.findall(r"(?i)\b(?:https?:)?//[a-z0-9.-]+\.[a-z]{2,}", self.html), [])

    def test_the_page_forbids_the_network_itself(self):
        import re
        m = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)"', self.html)
        self.assertIsNotNone(m, "no Content-Security-Policy")
        rules = dict((p.split()[0], p.split()[1:]) for p in m.group(1).split(";") if p.strip())
        self.assertEqual(rules.get("default-src"), ["'none'"])
        for name in ("img-src", "connect-src", "font-src"):
            for source in rules.get(name, []):
                self.assertNotIn(source, ("*", "https:", "http:"), name)

    def test_run_items_are_not_stamped_verified(self):
        self.assertNotIn("label(it.kind === 'run' ? 'ver'", self.html)
        self.assertNotIn("it.kind === 'run' ? label('ver')", self.html)


class StarterWorld(unittest.TestCase):
    def test_restoreassist_starter_is_usable_and_never_proven_from_a_document(self):
        world = wm.compile_file(os.path.join(STARTER, "world.json"))
        self.assertEqual(world.warnings, [])
        with open(os.path.join(STARTER, "records.json"), encoding="utf-8") as f:
            records = json.load(f)
        led = proof.new_ledger(world.product)
        self.assertEqual(proof.ingest_records(led, records), len(records))
        table = proof.statuses(led)
        tally = {}
        for cell in world.proof_cells():
            st = proof.status_of(table, cell)
            tally[st] = tally.get(st, 0) + 1
        self.assertNotIn("proven", tally)
        self.assertEqual(tally["stale"], 21)
        self.assertTrue(all(r["cell"] in world.cells for r in records))


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp(prefix="pg-cli-")

    def tearDown(self):
        shutil.rmtree(self.state, ignore_errors=True)

    def test_selftest_passes(self):
        r = lab("selftest")
        self.assertEqual(r.returncode, 0, r.stdout[-800:])
        self.assertIn("SELFTEST PASS", r.stdout)

    def test_a_run_without_a_commit_is_refused(self):
        r = lab("ingest", "walkthrough", os.path.join(SAMPLE, "walkthrough"), "--world", WORLD, "--state", self.state)
        self.assertEqual(r.returncode, 2)
        self.assertIn("REFUSED", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.state, "proof.json")))

    def test_a_broken_world_stops_the_cycle(self):
        raw, _ = wm.load(WORLD)
        raw["states"]["T4"]["options"] = {"again": {"label": "Tries again", "to": "T4"}}
        bad = os.path.join(self.state, "bad.json")
        with open(bad, "w", encoding="utf-8") as f:
            json.dump(raw, f)
        r = lab("cycle", bad, "--state", self.state, "--journeys", "500")
        self.assertEqual(r.returncode, 1)
        self.assertIn("WORLD NOT USABLE", r.stdout)

    def test_ingest_then_cycle_writes_the_pack_and_reports_honestly(self):
        ctx = selftest.Ctx(SAMPLE, CONSOLE)
        self.addCleanup(shutil.rmtree, ctx.tmp, True)
        r = lab("ingest", "walkthrough", ctx.fixture_dir(), "--world", WORLD, "--state", self.state,
                "--commit", "sample-commit-1", "--env", "sample-local")
        self.assertEqual(r.returncode, 0, r.stdout)
        r = lab("cycle", WORLD, "--state", self.state, "--commit", "sample-commit-1", "--journeys", "5000")
        self.assertEqual(r.returncode, 1, "the sample bar must not be met")
        self.assertIn("8 proven", r.stdout)
        self.assertIn("NOT MET", r.stdout)
        self.assertIn("A model of behaviour, not a measurement", r.stdout)
        with open(os.path.join(self.state, "latest.json"), encoding="utf-8") as f:
            cycle = json.load(f)["cycle"]
        for name in ("summary.txt", "sim.json", "run-pack.json", "events.jsonl", "console.html"):
            self.assertTrue(os.path.isfile(os.path.join(cycle, name)), name)
        with open(os.path.join(cycle, "run-pack.json"), encoding="utf-8") as f:
            pk = json.load(f)
        self.assertEqual(pk["cells"]["S2/double_submit"]["status"], "defect")
        self.assertTrue(pk["label"].startswith("DEMO DATA"))
        self.assertTrue(os.path.isfile(os.path.join(cycle, pk["runs"][0]["steps"][0]["frame"])))

    def test_a_pass_on_another_commit_does_not_carry_over(self):
        lab("ingest", "walkthrough", os.path.join(SAMPLE, "walkthrough"), "--world", WORLD, "--state", self.state,
            "--commit", "sample-commit-1", "--env", "sample-local")
        r = lab("cycle", WORLD, "--state", self.state, "--commit", "a-later-commit", "--journeys", "2000")
        self.assertIn("0 proven", r.stdout)
        self.assertIn("8 stale", r.stdout)

    def test_journey_replays_one_customer(self):
        r = lab("journey", WORLD, "--state", self.state, "--id", "7", "--seed", "20261212")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SIMULATED customer 7", r.stdout)
        again = lab("journey", WORLD, "--state", self.state, "--id", "7", "--seed", "20261212")
        self.assertEqual(r.stdout, again.stdout)

    def test_jev_plan_sends_nothing_and_proposes_a_manifest(self):
        out = os.path.join(self.state, "jev")
        r = lab("jev-plan", WORLD, "--state", self.state, "--out", out, "--repo-prefix", "proving-ground/jev", "--top", "3")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("nothing was sent", r.stdout)
        with open(os.path.join(out, "manifest-proposal.json"), encoding="utf-8") as f:
            proposal = json.load(f)
        self.assertTrue(all(p.startswith("proving-ground/jev/cards/") for p in proposal["files"]))
        self.assertTrue(all(len(v) == 64 for v in proposal["files"].values()))
        self.assertFalse(os.path.exists(os.path.join(self.state, "policy.json")))

    def test_jev_plan_refuses_two_states_that_share_a_file_name(self):
        with open(WORLD, encoding="utf-8") as f:
            text = f.read()
        text = text.replace('"S1"', '"S1:x"').replace('"S2"', '"S1-x"')   # both slug to S1-x
        bad = os.path.join(self.state, "clash.json")
        with open(bad, "w", encoding="utf-8") as f:
            f.write(text)
        world = wm.compile_file(bad)
        self.assertIn("S1:x", world.state_ids)
        self.assertIn("S1-x", world.state_ids)
        out = os.path.join(self.state, "jev-clash")
        pl = jevplan.plan(world, out, "proving-ground/jev")
        clash = [p for p in pl["problems"] if "same file name" in p]
        self.assertTrue(clash, pl["problems"])
        paths = [c["path"] for st in pl["states"] for c in st["cards"]]
        self.assertEqual(len(paths), len(set(paths)), "no two cards may share a path")


class ARepeatedNameIsRefusedInEveryFileTheCommandsRead(unittest.TestCase):
    """A name given twice in one object is refused, not resolved by keeping the last. The world,
    the ledger and the evidence files always were; the policy, the runs file and the Jev answers
    were not, so a repeated name could change a result without being seen."""

    TWICE = "appears twice in one object"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pg-dup-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state)

    def _seed(self, name, text):
        with open(os.path.join(self.state, name), "w", encoding="utf-8") as f:
            f.write(text)

    def _nothing_written(self, *seeded):
        found = {os.path.relpath(os.path.join(d, f), self.state)
                 for d, _n, fs in os.walk(self.state) for f in fs}
        self.assertEqual(found, set(seeded), "a refused run wrote files")

    def test_a_policy_with_a_repeated_name_stops_a_cycle(self):
        self._seed("policy.json", '{"schema": "proving-ground.policy/1", "cells": {}, "cells": {}}')
        r = lab("cycle", WORLD, "--state", self.state, "--journeys", "50", "--seed", "1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(self.TWICE, r.stderr + r.stdout)
        self._nothing_written("policy.json")

    def test_a_runs_file_with_a_repeated_name_stops_a_cycle(self):
        self._seed("runs.json", '[{"id": "a", "id": "b"}]')
        r = lab("cycle", WORLD, "--state", self.state, "--journeys", "50", "--seed", "1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(self.TWICE, r.stderr + r.stdout)
        self._nothing_written("runs.json")

    def test_an_answers_file_with_a_repeated_name_is_not_ingested(self):
        out = os.path.join(self.tmp, "jev")
        self.assertEqual(lab("jev-plan", WORLD, "--state", self.state, "--out", out,
                             "--repo-prefix", "proving-ground/jev", "--top", "3").returncode, 0)
        answers = os.path.join(self.tmp, "dup-answers.json")
        with open(answers, "w", encoding="utf-8") as f:
            f.write('{"results": [], "results": []}')
        r = lab("jev-ingest", WORLD, "--state", self.state, "--plan", os.path.join(out, "plan.json"),
                "--answers", answers)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("NOT INGESTED", r.stdout)
        self.assertIn(self.TWICE, r.stdout)
        self._nothing_written()


class AnUnusableInputStopsWithItsReasonNotATraceback(unittest.TestCase):
    """Every command meets an input it cannot use (a damaged ledger, policy or runs file, a missing
    file, a console page with no pack block) the same way: NOT RUN with the reason, exit 2, no
    traceback, and nothing new written. Before, 66 such runs ended in a Python traceback."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pg-unusable-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state)

    def _seed(self, name, text):
        with open(os.path.join(self.state, name), "w", encoding="utf-8") as f:
            f.write(text)

    def _stopped(self, r, reason, *seeded):
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("NOT RUN", r.stdout)
        self.assertIn(reason, r.stdout)
        found = {os.path.relpath(os.path.join(d, f), self.state)
                 for d, _n, fs in os.walk(self.state) for f in fs}
        self.assertEqual(found, set(seeded), "a stopped run wrote files")

    def test_a_damaged_ledger_stops_every_command_that_reads_it(self):
        self._seed("proof.json", '{"schema": "something-else"}')
        reason = "is not a proving-ground.proof/1 ledger"
        self._stopped(lab("cycle", WORLD, "--state", self.state, "--journeys", "50"), reason, "proof.json")
        self._stopped(lab("journey", WORLD, "--state", self.state, "--id", "1"), reason, "proof.json")
        self._stopped(lab("ingest", "walkthrough", os.path.join(SAMPLE, "walkthrough"), "--world", WORLD,
                          "--state", self.state, "--commit", "c1", "--env", "e"), reason, "proof.json")

    def test_a_policy_that_is_not_json_stops_a_journey(self):
        self._seed("policy.json", "{not json")
        self._stopped(lab("journey", WORLD, "--state", self.state, "--id", "1"), "cannot be", "policy.json")

    def test_a_repeated_name_in_a_runs_file_stops_a_cycle_with_its_reason(self):
        self._seed("runs.json", '[{"id": "a", "id": "b"}]')
        self._stopped(lab("cycle", WORLD, "--state", self.state, "--journeys", "50"),
                      "appears twice in one object", "runs.json")

    def test_a_console_page_with_no_pack_block_writes_no_cycle(self):
        page = os.path.join(self.tmp, "console.html")
        with open(page, "w", encoding="utf-8") as f:
            f.write("<html>no block here</html>")
        self._stopped(lab("cycle", WORLD, "--state", self.state, "--journeys", "50", "--console", page),
                      "block to fill")

    def test_a_missing_observations_file_stops_calibration(self):
        self._stopped(lab("calibrate", WORLD, "--state", self.state, "--observed",
                          os.path.join(self.tmp, "none.jsonl")), "none.jsonl")

    def _observed(self, n=30):
        path = os.path.join(self.tmp, "observed.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"persona": "owner", "state": "S1", "option": "start_trial", "n": n}) + "\n")
        return path

    def test_a_command_that_cannot_write_its_second_file_changes_no_file(self):
        """calibrate --write and jev-ingest each save the policy and a report. When the report
        cannot be written, the policy used to be saved anyway behind a NOT RUN."""
        os.makedirs(os.path.join(self.state, "calibration.json"))
        r = lab("calibrate", WORLD, "--state", self.state, "--observed", self._observed(), "--write")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("wrote", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.state, "policy.json")), "calibrate saved the policy")
        os.rmdir(os.path.join(self.state, "calibration.json"))

        out = os.path.join(self.tmp, "jev")
        self.assertEqual(lab("jev-plan", WORLD, "--state", self.state, "--out", out,
                             "--repo-prefix", "proving-ground/jev", "--top", "3").returncode, 0)
        answers = os.path.join(self.tmp, "answers.json")
        with open(answers, "w", encoding="utf-8") as f:
            f.write('{"results": []}')
        os.makedirs(os.path.join(self.state, "jev-report.json"))
        r = lab("jev-ingest", WORLD, "--state", self.state, "--plan", os.path.join(out, "plan.json"),
                "--answers", answers)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.state, "policy.json")), "jev-ingest saved the policy")
        self.assertEqual(sorted(os.listdir(self.state)), ["jev-report.json"], "a temporary file was left behind")

    def _in_process(self, fail_on, *argv):
        """Run lab.main in this process with every save to a file named `fail_on` failing, as a
        full disk or a lost permission would after the up-front checks passed."""
        import contextlib
        import io
        from unittest import mock
        import lab as labmod
        from pglab import shapes as sh
        real = sh.save

        def save(path, obj, sort_keys=False):
            if os.path.basename(path) == fail_on:
                raise OSError(f"could not save {path}")
            return real(path, obj, sort_keys=sort_keys)
        out = io.StringIO()
        with mock.patch.object(sh, "save", save), contextlib.redirect_stdout(out):
            rc = labmod.main(list(argv))
        return rc, out.getvalue()

    def test_a_ledger_save_that_fails_after_the_run_list_never_shows_the_run_as_verified(self):
        """Two files cannot be swapped in one step. The run list is saved first and the ledger
        last; when the ledger save fails the run list is put back and the command says nothing
        was changed. No step can show as verified without the ledger."""
        rc, out = self._in_process("proof.json", "ingest", "walkthrough", os.path.join(SAMPLE, "walkthrough"),
                                   "--world", WORLD, "--state", self.state, "--commit", "c1", "--env", "e")
        self.assertEqual(rc, 2, out)
        self.assertIn("NOT INGESTED", out)
        self.assertIn("nothing was changed", out)
        # The run list is put back as it was; with none before, "no runs" is an empty list.
        self.assertEqual(os.listdir(self.state), ["runs.json"], "a file was left behind")
        with open(os.path.join(self.state, "runs.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), [])

    def test_a_failed_ledger_save_leaves_an_earlier_run_as_it_was(self):
        """The run list once kept the new record after the ledger save failed, so a run already
        verified under the same id read as unmeasured."""
        run = os.path.join(self.tmp, "walk")
        shutil.copytree(os.path.join(SAMPLE, "walkthrough"), run)
        args = ("ingest", "walkthrough", run, "--world", WORLD, "--state", self.state,
                "--commit", "c1", "--env", "e", "--run", "r1")
        self.assertEqual(lab(*args).returncode, 0)
        runs = os.path.join(self.state, "runs.json")
        with open(runs, "rb") as f:
            before = f.read()
        with open(os.path.join(run, "results.jsonl"), "a", encoding="utf-8") as f:
            f.write("\n")
        rc, out = self._in_process("proof.json", *args)
        self.assertEqual(rc, 2, out)
        self.assertIn("nothing was changed", out)
        with open(runs, "rb") as f:
            self.assertEqual(f.read(), before, "the earlier run's record was replaced")

    def test_a_save_keeps_the_mode_of_the_file_it_replaces(self):
        from pglab import shapes as sh
        target = os.path.join(self.state, "proof.json")
        sh.save(target, {})
        os.chmod(target, 0o600)
        sh.save(target, {"a": 1})
        # On Windows a chmod keeps only the read-only flag, so 0600 and a fresh file both
        # read 0666 there: this check has teeth on macOS and Linux only.
        self.assertEqual(file_mode.of(target), file_mode.effective(0o600))

    def test_a_refused_save_target_is_found_before_anything_is_written(self):
        """cycle and jev-plan once wrote a cycle folder or every card, then found the file they
        save last could not be saved, and said nothing was written."""
        os.makedirs(os.path.join(self.state, "latest.json"))
        r = lab("cycle", WORLD, "--state", self.state, "--journeys", "50")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.state, "cycles")), "a cycle folder was made")
        out = os.path.join(self.tmp, "jev")
        os.makedirs(os.path.join(out, "plan.json"))
        r = lab("jev-plan", WORLD, "--state", self.state, "--out", out,
                "--repo-prefix", "proving-ground/jev", "--top", "3")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(os.listdir(out), ["plan.json"], "cards were written")

    def test_a_plan_that_stops_partway_leaves_no_plan_beside_new_cards(self):
        out = os.path.join(self.tmp, "jev")
        args = ("jev-plan", WORLD, "--state", self.state, "--out", out,
                "--repo-prefix", "proving-ground/jev", "--top", "3")
        self.assertEqual(lab(*args).returncode, 0)
        cards = sorted(os.path.join(dp, n) for dp, _, ns in os.walk(os.path.join(out, "cards")) for n in ns)
        os.remove(cards[-1])
        os.makedirs(cards[-1])                      # the last card cannot be saved
        r = lab(*args)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("nothing was written", r.stdout)
        with open(os.path.join(out, "plan.json"), encoding="utf-8") as f:
            self.assertTrue(json.load(f).get("incomplete"), "an old plan sits beside new cards")
        with self.assertRaisesRegex(ValueError, "not finished"):
            with open(os.path.join(out, "plan.json"), encoding="utf-8") as f:
                jevplan.ingest(wm.compile_file(WORLD), json.load(f), [])

    def test_a_save_never_writes_through_a_link_left_beside_the_target(self):
        """A save once wrote to the fixed name "<file>.tmp" first. A link left at that name sent
        the save into another file and destroyed what it held."""
        from pglab import shapes as sh
        evidence = os.path.join(self.tmp, "evidence.json")
        with open(evidence, "w", encoding="utf-8") as f:
            f.write('{"keep": true}\n')
        target = os.path.join(self.state, "runs.json")
        os.symlink(evidence, target + ".tmp")
        sh.save(target, {"runs": []})
        with open(evidence, encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"keep": true}\n', "the save wrote into the linked file")
        self.assertFalse(os.path.islink(target))
        with open(target, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"runs": []})
        self.assertEqual(sorted(os.listdir(self.state)), ["runs.json", "runs.json.tmp"],
                         "a temporary file was left behind")

    def test_a_report_that_fails_after_the_policy_is_saved_says_the_policy_was_saved(self):
        rc, out = self._in_process("calibration.json", "calibrate", WORLD, "--state", self.state,
                                   "--observed", self._observed(), "--write")
        self.assertEqual(rc, 2, out)
        self.assertIn("REPORT NOT SAVED", out)
        self.assertIn("policy.json was saved", out)
        self.assertTrue(os.path.exists(os.path.join(self.state, "policy.json")))
        self.assertEqual(sorted(os.listdir(self.state)), ["policy.json"], "a temporary file was left behind")

    def test_an_observed_count_too_large_to_use_is_refused(self):
        r = lab("calibrate", WORLD, "--state", self.state, "--observed", self._observed(10 ** 400))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("NOT CALIBRATED", r.stdout)
        self.assertIn("n must be a whole count", r.stdout)
        self.assertEqual(os.listdir(self.state), [], "a refused calibration wrote files")

    def test_a_persona_starting_at_a_state_that_is_not_an_object_is_a_world_problem(self):
        with open(WORLD, encoding="utf-8") as f:
            raw = json.load(f)
        start = next(iter(raw["personas"].values()))["start"]
        raw["states"][start] = 7
        path = os.path.join(self.tmp, "world.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(raw, f)
        r = lab("validate", path)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("WORLD NOT USABLE", r.stdout)
        self.assertIn(f'start "{start}" must be a state that is not an end', r.stdout)


class TheToolDeletesNothing(unittest.TestCase):
    """Any path the tool recorded can be swapped for someone else's file before the tool deletes
    it, so the tool deletes nothing: a failed cycle stays in a hidden folder, an old card stays on
    disk and is simply never read. There is no exception: a save that fails leaves its temporary
    file and names it."""

    ATTRS = {"unlink", "rmdir", "rmtree", "move", "removedirs"}
    NAMES = ATTRS | {"remove"}
    MODULES = {"os", "shutil", "pathlib"}

    def offences(self, root):
        found = []
        for dirpath, _, names in os.walk(root):
            for name in sorted(names):
                if not name.endswith(".py"):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, root)
                with open(path, encoding="utf-8") as f:
                    tree = ast.parse(f.read(), path)
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in self.MODULES:
                        for alias in node.names:
                            if alias.name in self.NAMES:
                                found.append(f"{rel}:{node.lineno} imports {alias.name}")
                    if not isinstance(node, ast.Call):
                        continue
                    fn = node.func
                    if isinstance(fn, ast.Attribute):
                        owner = getattr(fn.value, "id", "")
                        if fn.attr in self.ATTRS or (fn.attr == "remove" and owner == "os"):
                            found.append(f"{rel}:{node.lineno} deletes with {fn.attr}()")
                    elif isinstance(fn, ast.Name) and fn.id in self.NAMES:
                        found.append(f"{rel}:{node.lineno} deletes with {fn.id}()")
        return found

    def test_no_module_deletes_anything(self):
        self.assertEqual(self.offences(os.path.join(ROOT, "scripts")), [])

    def test_the_guard_catches_a_planted_deletion_of_every_kind(self):
        tmp = tempfile.mkdtemp(prefix="pg-guard-")
        self.addCleanup(shutil.rmtree, tmp, True)
        plants = ["import os\nos.remove('x')\n", "import os\nos.unlink('x')\n", "import os\nos.rmdir('x')\n",
                  "import pathlib\npathlib.Path('x').unlink()\n", "import pathlib\npathlib.Path('x').rmdir()\n",
                  "import shutil\nshutil.rmtree('x')\n", "import shutil\nshutil.move('x', 'y')\n",
                  "from os import remove\nremove('x')\n"]
        for n, text in enumerate(plants):
            with self.subTest(text.strip().splitlines()[-1]):
                with open(os.path.join(tmp, f"plant{n}.py"), "w", encoding="utf-8") as f:
                    f.write(text)
                self.assertTrue([o for o in self.offences(tmp) if o.startswith(f"plant{n}.py")])
        self.assertEqual(self.offences(tmp).__len__() >= len(plants), True)

    def test_a_deletion_inside_the_save_function_is_caught_too(self):
        tmp = tempfile.mkdtemp(prefix="pg-guard-")
        self.addCleanup(shutil.rmtree, tmp, True)
        os.makedirs(os.path.join(tmp, "pglab"))
        with open(os.path.join(tmp, "pglab", "shapes.py"), "w", encoding="utf-8") as f:
            f.write("import os\ndef save_bytes(p, tmp):\n    os.remove(tmp)\n")
        self.assertTrue(self.offences(tmp))


class OnlyShapesWritesFiles(unittest.TestCase):
    """Saving a file safely was once written by hand in several modules and done properly in only
    some of them: a fixed temporary name, a direct open over a file the user named. Now one function
    writes every file (shapes.save_bytes). This reads every module and refuses any other write."""

    WRITERS = {"copy", "copy2", "copyfile", "copytree", "move", "write_text", "write_bytes"}

    def _write_mode(self, call):
        mode = call.args[1] if len(call.args) > 1 else next(
            (k.value for k in call.keywords if k.arg == "mode"), None)
        if mode is None:
            return False
        if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
            return True                      # a mode worked out at run time could be a write
        return any(c in mode.value for c in "wax+")

    @staticmethod
    def _opens_a_folder_read_only(call, owner):
        """shapes.py alone may call os.open(path, os.O_RDONLY): that is how a folder is flushed."""
        fn = call.func
        flags = call.args[1] if len(call.args) > 1 else None
        return (owner and isinstance(fn, ast.Attribute) and getattr(fn.value, "id", "") == "os"
                and isinstance(flags, ast.Attribute) and flags.attr == "O_RDONLY"
                and getattr(flags.value, "id", "") == "os" and len(call.args) == 2 and not call.keywords)

    def offences(self, root):
        found = []
        for dirpath, _, names in os.walk(root):
            for name in sorted(names):
                if not name.endswith(".py"):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, root)
                with open(path, encoding="utf-8") as f:
                    tree = ast.parse(f.read(), path)
                owner = rel == os.path.join("pglab", "shapes.py")
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    fn = node.func
                    called = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                    where = f"{rel}:{node.lineno}"
                    if self._opens_a_folder_read_only(node, owner):
                        continue
                    if called == "open" and self._write_mode(node):
                        found.append(f"{where} opens a file for writing")
                    elif called in self.WRITERS:
                        found.append(f"{where} writes a file with {called}()")
                    elif called in ("fdopen", "mkstemp") and not owner:
                        found.append(f"{where} creates a file with {called}()")
                    elif called == "open" and isinstance(fn, ast.Attribute) and \
                            getattr(fn.value, "id", "") == "os":
                        found.append(f"{where} opens a file with os.open()")
        return found

    def test_no_module_but_shapes_writes_a_file(self):
        self.assertEqual(self.offences(os.path.join(ROOT, "scripts")), [])

    def test_the_check_catches_a_planted_write(self):
        tmp = tempfile.mkdtemp(prefix="pg-writers-")
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.path.join(tmp, "bad.py"), "w", encoding="utf-8") as f:
            f.write("import shutil\nopen('x', 'w')\nshutil.copyfile('a', 'b')\n")
        self.assertEqual(len(self.offences(tmp)), 2)


class ANumberInTheMapMustBeFinite(unittest.TestCase):
    """Python's JSON reader accepts NaN, Infinity and 1e400. A map with a nan weight used to pass
    the map check, and a cycle then printed a reach figure built on it."""

    CASES = {
        "a nan weight": (lambda r: r["states"]["S1"]["options"]["leave"].__setitem__("weight", float("nan")),
                         "S1/leave: weight must be a number >= 0"),
        "an infinite bias": (lambda r: r["states"]["S2"]["options"]["ok"].__setitem__("bias", {"novice": float("inf")}),
                             "S2/ok: bias multiplier for novice must be a number >= 0"),
        "an infinite trait share": (lambda r: r["traits"]["experience"].__setitem__("novice", float("inf")),
                                    "traits.experience: shares must be numbers >= 0 with a positive total"),
        "a nan persona share": (lambda r: next(iter(r["personas"].values())).__setitem__("share", float("nan")),
                                "share must be a number >= 0"),
    }

    def test_a_number_too_large_to_use_is_refused_not_a_crash(self):
        """10**400 used to crash the check itself; two 1e308 weights add up to infinity and the
        simulation then gave one option every journey."""
        tmp = tempfile.mkdtemp(prefix="pg-huge-")
        self.addCleanup(shutil.rmtree, tmp, True)
        for what, weights in (("an integer too large for a float", [10 ** 400, 1]),
                              ("two weights whose sum is infinite", [1e308, 1e308])):
            with self.subTest(what):
                with open(WORLD, encoding="utf-8") as f:
                    raw = json.load(f)
                for opt, wt in zip(raw["states"]["S1"]["options"].values(), weights):
                    opt["weight"] = wt
                path = os.path.join(tmp, "world.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(raw, f)
                r = lab("validate", path)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertIn("weight must be a number >= 0", r.stdout)

    def test_many_bounded_biases_whose_product_overflows_are_refused(self):
        """Each number under the bound, but 26 biases of 1e12 multiply to infinity: the map check
        refuses the state, and the simulator refuses an infinite total wherever it meets one."""
        with open(WORLD, encoding="utf-8") as f:
            raw = json.load(f)
        persona = next(iter(raw["personas"].values()))
        tags = [f"t{i}" for i in range(26)]
        persona["fixed"] = sorted(set(persona.get("fixed", [])) | set(tags))
        opt = next(iter(raw["states"]["S1"]["options"].values()))
        opt["bias"] = {t: 1e12 for t in tags}
        tmp = tempfile.mkdtemp(prefix="pg-prod-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "world.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(raw, f)
        r = lab("validate", path)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("state S1: its weights times their biases can grow too large to add up", r.stdout)
        # The simulator's own check, reached without the map check.
        world = wm.compile_file(WORLD)
        world.options[world.sidx["S1"]][0].weight = float("inf")
        T = sim._Tables(world, {}, None, None)
        with self.assertRaisesRegex(ValueError, "add up to more than a number can hold"):
            T.build(0, world.sidx["S1"], 0)

    def test_each_non_finite_number_is_refused_by_name(self):
        tmp = tempfile.mkdtemp(prefix="pg-finite-")
        self.addCleanup(shutil.rmtree, tmp, True)
        for what, (edit, message) in self.CASES.items():
            with self.subTest(what):
                with open(WORLD, encoding="utf-8") as f:
                    raw = json.load(f)
                edit(raw)
                path = os.path.join(tmp, "world.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(raw, f)
                r = lab("validate", path)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("WORLD NOT USABLE", r.stdout)
                self.assertIn(message, r.stdout)


class KnownLimitsLeftAfterTheCleanup(unittest.TestCase):
    """UNI-3930: limits the earlier cleanup (UNI-3926) knew about and left. Each test failed on the
    code as it was before its fix."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pg-limits-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    # 1. cards from an earlier plan -------------------------------------------------------------
    def _world_copy(self, name, extra=""):
        with open(WORLD, encoding="utf-8") as f:
            text = f.read()
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + extra)
        return wm.compile_file(path)

    def _cards(self, out):
        base = os.path.join(out, "cards")
        return {os.path.join(d, f) for d, _n, fs in os.walk(base) for f in fs if f.endswith(".md")}

    def test_a_new_plan_deletes_nothing_and_never_reads_an_old_or_added_card(self):
        repo = os.path.join(self.tmp, "repo")
        out = os.path.join(repo, "jev")
        first = jevplan.plan(self._world_copy("a.json"), out, "jev")
        old_cards = self._cards(out)
        later_world = self._world_copy("b.json", "\n")             # another version of the map
        later = jevplan.plan(later_world, out, "jev", top=2)
        listed = {os.path.join(repo, *c["path"].split("/")) for st in later["states"] for c in st["cards"]}
        self.assertGreater(len(listed), 0)
        self.assertLessEqual(old_cards, self._cards(out), "an earlier card was deleted")
        # a card a person adds beside the plan's own
        a_state = later["states"][0]
        mine = os.path.join(repo, os.path.dirname(a_state["cards"][0]["path"]), "mine.md")
        with open(mine, "w", encoding="utf-8") as f:
            f.write("mine")
        # no earlier card is matched by any of this plan's globs
        for st in later["states"]:
            hits = set(glob.glob(os.path.join(repo, st["glob"])))
            self.assertFalse(hits & old_cards, hits & old_cards)
        # answers for an earlier card and for the added card count nowhere
        stale_rel = first["states"][0]["cards"][0]["path"]
        mine_rel = os.path.relpath(mine, repo)
        cells, report = jevplan.ingest(later_world, later,
                                       [{"results": [{"path": stale_rel, "answers": {}},
                                                     {"path": mine_rel, "answers": {}}]}])
        self.assertEqual(cells, {})
        self.assertEqual(sorted(report["unknown_paths"]), sorted([stale_rel, mine_rel]))
        self.assertEqual(report["written"], [])
        self.assertTrue(os.path.exists(mine))

    def test_the_plan_deletes_no_file_even_when_it_is_a_plan_for_fewer_states(self):
        world = wm.compile_file(WORLD)
        out = os.path.join(self.tmp, "jev")
        first = jevplan.plan(world, out, "pg/jev")
        before = self._cards(out)
        jevplan.plan(world, out, "pg/jev", top=1)
        self.assertEqual(before, self._cards(out))
        self.assertGreater(len(first["states"]), 1)

    # 2. a planted link --------------------------------------------------------------------------
    def test_a_linked_cards_folder_cannot_send_cards_outside_the_out_folder(self):
        world = wm.compile_file(WORLD)
        out = os.path.join(self.tmp, "jev")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        os.makedirs(out)
        os.symlink(outside, os.path.join(out, "cards"))
        with self.assertRaisesRegex(ValueError, "link"):
            jevplan.plan(world, out, "pg/jev")
        self.assertEqual(os.listdir(outside), [])

    def test_one_linked_state_folder_stops_the_plan_before_anything_is_written(self):
        world = wm.compile_file(WORLD)
        out = os.path.join(self.tmp, "jev")
        first = jevplan.plan(world, out, "pg/jev")
        folder = first["states"][0]["cards"][0]["path"].split("/")[3]
        slugs = [jevplan._slug(st["state"]) for st in first["states"]]
        victim = os.path.join(out, "cards", folder, slugs[-1])
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        shutil.rmtree(victim)
        os.symlink(outside, victim)
        with open(os.path.join(out, "plan.json"), "rb") as f:
            plan_before = f.read()
        with self.assertRaisesRegex(ValueError, "link"):
            jevplan.plan(world, out, "pg/jev")
        self.assertEqual(os.listdir(outside), [])
        with open(os.path.join(out, "plan.json"), "rb") as f:
            self.assertEqual(f.read(), plan_before, "a refused plan changed plan.json")

    def test_a_save_that_fails_after_its_temporary_file_is_written_leaves_it_and_names_it(self):
        from pglab import shapes
        target = os.path.join(self.tmp, "z.json")
        with mock.patch.object(os, "replace", side_effect=OSError("disk went away")):
            with self.assertRaises(OSError) as ctx:
                shapes.save(target, {"a": 1})
        left = [n for n in os.listdir(self.tmp) if n.startswith(".z.json.") and n.endswith(".tmp")]
        self.assertEqual(len(left), 1, os.listdir(self.tmp))
        self.assertIn(os.path.join(self.tmp, left[0]), str(ctx.exception))
        self.assertIn("temporary file left at", str(ctx.exception))
        with open(os.path.join(self.tmp, left[0]), encoding="utf-8") as f:
            self.assertIn('"a": 1', f.read())
        self.assertFalse(os.path.exists(target))

    # 3. a killed save; the folder entry -----------------------------------------------------------
    def _old(self, path, hours=3):
        t = os.path.getmtime(path) - hours * 3600
        os.utime(path, (t, t))

    def test_a_save_never_removes_a_temporary_looking_file_it_did_not_make(self):
        from pglab import shapes
        names = [".x.json.personal.tmp", ".x.json.ab12_cd3.tmp", ".x.json.young123.tmp"]
        for name in names:
            path = os.path.join(self.tmp, name)
            with open(path, "wb") as f:
                f.write(b"mine")
            self._old(path)
        shapes.save(os.path.join(self.tmp, "x.json"), {"a": 1})
        for name in names:
            self.assertTrue(os.path.exists(os.path.join(self.tmp, name)), name)

    def test_a_save_flushes_the_folder_entry_after_the_rename(self):
        from pglab import shapes
        try:
            os.close(os.open(self.tmp, os.O_RDONLY))
        except OSError:
            self.skipTest("this platform cannot open a folder to flush it")
        events = []
        real_sync, real_replace = os.fsync, os.replace

        def spy_sync(fd):
            events.append("folder" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
            return real_sync(fd)

        def spy_replace(a, b):
            events.append("rename")
            return real_replace(a, b)
        with mock.patch.object(os, "fsync", spy_sync), mock.patch.object(os, "replace", spy_replace):
            shapes.save(os.path.join(self.tmp, "y.json"), {"a": 1})
        self.assertEqual(events, ["file", "rename", "folder"])

    # 4. a mistyped console path -----------------------------------------------------------------
    def test_a_console_path_that_does_not_exist_stops_the_cycle(self):
        state = os.path.join(self.tmp, "state")
        r = lab("cycle", WORLD, "--state", state, "--journeys", "50",
                "--console", os.path.join(self.tmp, "no-such-console.html"))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("NOT RUN", r.stdout)
        self.assertIn("no-such-console.html", r.stdout)
        self.assertFalse(os.path.exists(state), "a refused cycle made a folder")

    # 5. read-only commands make no folder -------------------------------------------------------
    def test_a_journey_does_not_create_the_state_folder(self):
        state = os.path.join(self.tmp, "state")
        r = lab("journey", WORLD, "--state", state, "--id", "3")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(state))

    def test_jev_plan_does_not_create_the_state_folder(self):
        state = os.path.join(self.tmp, "state")
        out = os.path.join(self.tmp, "jev")
        r = lab("jev-plan", WORLD, "--state", state, "--out", out, "--repo-prefix", "pg/jev", "--top", "2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(state))

    def test_a_state_path_that_is_a_file_still_stops_a_read_only_command(self):
        state = os.path.join(self.tmp, "state-is-a-file")
        with open(state, "w", encoding="utf-8") as f:
            f.write("x")
        for args in (("journey", WORLD, "--state", state, "--id", "1"),
                     ("jev-plan", WORLD, "--state", state, "--out", os.path.join(self.tmp, "jev"),
                      "--repo-prefix", "pg/jev")):
            with self.subTest(args[0]):
                r = lab(*args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("NOT RUN", r.stdout)

    # 6. a cycle that fails part way --------------------------------------------------------------
    def _cycle_in_process(self, state):
        import lab as lab_module
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = lab_module.main(["cycle", WORLD, "--state", state, "--journeys", "50"])
        return rc, out.getvalue()

    def test_a_cycle_that_fails_leaves_its_hidden_folder_untouched_and_names_it(self):
        state = os.path.join(self.tmp, "state")
        cycles = os.path.join(state, "cycles")

        def fail(path, _pack):
            with open(os.path.join(os.path.dirname(path), "notes.txt"), "w", encoding="utf-8") as f:
                f.write("someone else's file")
            raise OSError("disk full")
        with mock.patch.object(pack, "write_events", side_effect=fail):
            rc, shown = self._cycle_in_process(state)
        self.assertEqual(rc, 2, shown)
        (folder,) = os.listdir(cycles)
        self.assertTrue(folder.startswith(".") and folder.endswith(".partial"), folder)
        self.assertIn(os.path.join(cycles, folder), shown)
        held = set(os.listdir(os.path.join(cycles, folder)))
        self.assertLessEqual({"notes.txt", "sim.json", "run-pack.json"}, held)
        self.assertFalse(os.path.exists(os.path.join(state, "latest.json")))

    def test_a_later_cycle_works_beside_a_left_partial_folder_and_names_a_public_one(self):
        state = os.path.join(self.tmp, "state")
        with mock.patch.object(pack, "write_events", side_effect=OSError("disk full")):
            self.assertEqual(self._cycle_in_process(state)[0], 2)
        rc, shown = self._cycle_in_process(state)
        self.assertEqual(rc, 1, shown)               # the sample bar is not met; the cycle itself ran
        with open(os.path.join(state, "latest.json"), encoding="utf-8") as f:
            named = json.load(f)["cycle"]
        self.assertFalse(os.path.basename(named).startswith("."))
        self.assertTrue(os.path.isfile(os.path.join(named, "summary.txt")))
        self.assertTrue(os.path.isfile(os.path.join(named, "sim.json")))
        names = sorted(os.listdir(os.path.join(state, "cycles")))
        self.assertEqual([n for n in names if n.startswith(".")].__len__(), 1, "the partial folder stays")
        self.assertEqual(len([n for n in names if not n.startswith(".")]), 1)

    def test_a_summary_names_the_public_folder_not_the_hidden_one(self):
        state = os.path.join(self.tmp, "state")
        rc, shown = self._cycle_in_process(state)
        with open(os.path.join(state, "latest.json"), encoding="utf-8") as f:
            named = json.load(f)["cycle"]
        self.assertIn(os.path.join(named, "console.html"), shown)
        self.assertNotIn(".partial", shown)

    def test_an_error_after_the_cycle_is_published_leaves_it_whole(self):
        from pglab import shapes
        state = os.path.join(self.tmp, "state")
        real = shapes._sync_folder

        def late(folder):
            real(folder)
            if os.path.exists(os.path.join(folder, "latest.json")):
                raise OSError("closing the folder failed")
        with mock.patch.object(shapes, "_sync_folder", late):
            rc, shown = self._cycle_in_process(state)
        self.assertEqual(rc, 2, shown)
        self.assertIn("published", shown)
        with open(os.path.join(state, "latest.json"), encoding="utf-8") as f:
            named = json.load(f)["cycle"]
        self.assertTrue(os.path.isfile(os.path.join(named, "sim.json")), "the published cycle was removed")

    # 8. --state is itself a link -----------------------------------------------------------------
    def test_a_state_path_that_is_a_link_stops_a_read_only_command(self):
        real = os.path.join(self.tmp, "real-state")
        os.makedirs(real)
        link = os.path.join(self.tmp, "state-link")
        os.symlink(real, link)
        for args in (("journey", WORLD, "--state", link, "--id", "1"),
                     ("jev-plan", WORLD, "--state", link, "--out", os.path.join(self.tmp, "jev"),
                      "--repo-prefix", "pg/jev")):
            with self.subTest(args[0]):
                r = lab(*args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("NOT RUN", r.stdout)
                self.assertIn("link", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "jev")), "a refused command wrote files")

    # 7. a persona's fixed tags --------------------------------------------------------------------
    def test_a_fixed_list_with_anything_but_text_is_refused(self):
        cases = {
            "not a number": [float("nan")],
            "infinity": [float("inf")],
            "huge number": [1e308],
            "plain number": [7],
            "blank text": ["  "],
            "a text, not a list": "paid",
            "a number, not a list": 5,
        }
        for what, fixed in cases.items():
            with self.subTest(what):
                with open(WORLD, encoding="utf-8") as f:
                    raw = json.load(f)
                pid = next(iter(raw["personas"]))
                raw["personas"][pid]["fixed"] = fixed
                path = os.path.join(self.tmp, "world.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(raw, f)
                r = lab("validate", path)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertIn(f"persona {pid}: fixed must be a list of text tags", r.stdout)


if __name__ == "__main__":
    unittest.main()
