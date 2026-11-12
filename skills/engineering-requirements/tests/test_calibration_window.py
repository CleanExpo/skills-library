"""The calibration window counts reviews, not ledger rows.

On 2026-11-12 one bench review (reviewed_at 2026-11-12T04:44:46+00:00) was re-validated once
per spec amendment. Each amendment had a new spec hash, so each wrote a ledger row, and 17 of
the last 20 rows were that one review. The window was the last 20 LINES, so the N/A review
21 rows back fell out of it and the gate blocked every spec with no N/A or DEFERRED.

The fixture is a byte copy of the last 22 rows of ~/.claude/engineering-requirements-calibration.jsonl
on that night. Every test works on a copy in a temporary folder. HOME is moved to a temporary
folder before the gate is loaded, so no test can reach the real ledger.

CI runs this file as `python3 <path>` (scripts/run-estate-checks.py), so it carries its own
runner and exits non-zero on any failure.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures" / "calibration-ledger-2026-11-12.jsonl"
FAKE_HOME = Path(tempfile.mkdtemp(prefix="calibration-window-home-"))
os.environ["HOME"] = str(FAKE_HOME)


def load_gate():
    spec = importlib.util.spec_from_file_location(
        "engineering_gate_window", HERE.parent / "scripts" / "engineering_gate.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = load_gate()
COLLAPSED = "reviewer calibration has collapsed"
UNREADABLE = "is unreadable"
TONIGHT = "2026-11-12T04:44:46+00:00"


def meta(reviewed_at, counts: dict, spec: str = "f" * 64, reviewer: str = "bench") -> dict:
    """A frontmatter mapping whose categories land in the given state counts."""
    states = [state for state, n in counts.items() for _ in range(n)]
    assert len(states) <= len(gate.CATEGORIES)
    return {
        "reviewer": reviewer,
        "reviewed_at": reviewed_at,
        "spec_sha256": spec,
        "categories": {name: {"state": state} for name, state in zip(gate.CATEGORIES, states)},
    }


def row(reviewed_at, counts: dict, spec: str = "0" * 12, reviewer: str = "bench") -> dict:
    return {"reviewed_at": reviewed_at, "reviewer": reviewer, "spec_sha256": spec, "distribution": counts}


def stamp(n: int) -> str:
    """A distinct review instant per n."""
    return (datetime(2026, 11, 1, tzinfo=timezone.utc) + timedelta(minutes=n)).isoformat()


class LedgerCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="calibration-window-"))
        self.ledger = self.dir / "ledger.jsonl"

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, rows: list) -> None:
        self.ledger.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def run_gate(self, frontmatter: dict) -> list:
        failures: list = []
        gate.record_and_check_calibration(frontmatter, failures, ledger=self.ledger)
        return failures

    def lines(self) -> int:
        return len(self.ledger.read_bytes().splitlines())

    def assertCollapsed(self, failures: list) -> None:
        self.assertTrue(any(COLLAPSED in f for f in failures), failures)

    def assertClean(self, failures: list) -> None:
        self.assertEqual(failures, [])


class TheRealLedgerIsOutOfReach(unittest.TestCase):
    def test_default_ledger_lives_under_the_temporary_home(self):
        self.assertTrue(str(gate.CALIBRATION_LEDGER).startswith(str(FAKE_HOME)), gate.CALIBRATION_LEDGER)


class TonightsShape(LedgerCase):
    def setUp(self) -> None:
        super().setUp()
        shutil.copyfile(FIXTURE, self.ledger)
        self.before = self.ledger.read_bytes()

    def test_fixture_is_tonights_shape(self):
        rows = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
        last20 = rows[-20:]
        self.assertEqual(sum(r["reviewed_at"] == TONIGHT for r in last20), 17)
        self.assertEqual(len({r["spec_sha256"] for r in last20 if r["reviewed_at"] == TONIGHT}), 17)
        self.assertFalse(any("N/A" in r["distribution"] or "DEFERRED" in r["distribution"] for r in last20))
        self.assertEqual(rows[-21]["spec_sha256"], "5041109e3d70")
        self.assertIn("N/A", rows[-21]["distribution"])

    def test_one_review_amended_many_times_counts_once(self):
        """The amended review is one review; the N/A review stays inside the window."""
        self.assertClean(self.run_gate(meta(TONIGHT, {"DECIDED": 10}, spec="a" * 64)))

    def test_another_amendment_of_that_review_writes_no_row(self):
        self.run_gate(meta(TONIGHT, {"DECIDED": 10}, spec="b" * 64))
        self.assertEqual(self.ledger.read_bytes(), self.before)


class ControlsStillBlock(LedgerCase):
    def test_four_distinct_reviews_with_no_na_or_deferred(self):
        self.write([
            row(stamp(1), {"DECIDED": 10}),
            row(stamp(2), {"PRESCRIBED": 10}),
            row(stamp(3), {"DECIDED": 5, "PRESCRIBED": 5}),
        ])
        self.assertCollapsed(self.run_gate(meta(stamp(4), {"DECIDED": 9, "PRESCRIBED": 1})))

    def test_distinct_reviews_with_identical_distributions(self):
        same = {"DECIDED": 9, "N/A": 1}
        self.write([row(stamp(n), same) for n in (1, 2, 3)])
        self.assertCollapsed(self.run_gate(meta(stamp(4), same)))

    def test_na_review_older_than_the_window_does_not_rescue(self):
        """The window is the last 20 distinct reviews, the current one included."""
        rows = [row(stamp(0), {"DECIDED": 6, "N/A": 4})]
        rows += [row(stamp(n), {"DECIDED": 10 - n % 3, "PRESCRIBED": n % 3}) for n in range(1, 20)]
        self.write(rows)
        self.assertCollapsed(self.run_gate(meta(stamp(99), {"DECIDED": 10})))

    def test_na_review_just_inside_the_window_counts(self):
        rows = [row(stamp(0), {"DECIDED": 6, "N/A": 4})]
        rows += [row(stamp(n), {"DECIDED": 10 - n % 3, "PRESCRIBED": n % 3}) for n in range(1, 19)]
        self.write(rows)
        self.assertClean(self.run_gate(meta(stamp(99), {"DECIDED": 10})))

    def assertUnreadable(self, body: bytes) -> None:
        self.ledger.write_bytes(body)
        failures = self.run_gate(meta(stamp(99), {"DECIDED": 9, "N/A": 1}))
        self.assertTrue(any(UNREADABLE in f for f in failures), failures)
        self.assertEqual(self.ledger.read_bytes(), body, "an unreadable ledger must not be written to")

    def test_a_line_that_is_not_json(self):
        self.assertUnreadable(json.dumps(row(stamp(1), {"N/A": 10})).encode() + b"\n{not json\n")

    def test_a_json_line_that_is_not_an_object(self):
        self.assertUnreadable(json.dumps(row(stamp(1), {"N/A": 10})).encode() + b"\n[1, 2]\n")

    def test_bytes_that_are_not_utf8(self):
        self.assertUnreadable(json.dumps(row(stamp(1), {"N/A": 10})).encode() + b"\n\xff\xfe\n")

    def test_damage_older_than_the_window_is_never_read(self):
        """No agent may edit the ledger, so an old bad line must not block every spec for good."""
        rows = [row(stamp(n), {"DECIDED": 9 - n % 3, "N/A": 1 + n % 3}) for n in range(1, 21)]
        self.ledger.write_bytes(b"{not json\n\xff\xfe\n" + "".join(json.dumps(r) + "\n" for r in rows).encode())
        self.assertClean(self.run_gate(meta(stamp(99), {"DECIDED": 9, "N/A": 1})))

    def test_a_folder_where_the_ledger_should_be(self):
        self.ledger.mkdir()
        failures = self.run_gate(meta(stamp(99), {"DECIDED": 9, "N/A": 1}))
        self.assertTrue(any(UNREADABLE in f for f in failures), failures)


class OneIdentityPerReview(LedgerCase):
    def test_key_is_reviewer_and_instant(self):
        key = gate.review_key
        self.assertEqual(key("bench", "2026-11-12T16:14:40+1000"), key(" Bench ", "2026-11-12 06:14:40+00:00"))
        self.assertEqual(key("bench", "2026-11-12T06:14:40Z"), key("bench", "2026-11-12T16:14:40+10:00"))
        self.assertEqual(
            key("bench", datetime(2026, 11, 12, 6, 14, 40, tzinfo=timezone.utc)),
            key("bench", "2026-11-12T16:14:40+1000"),
        )
        self.assertNotEqual(key("bench", TONIGHT), key("boris", TONIGHT))
        self.assertNotEqual(key("bench", TONIGHT), key("bench", "2026-11-12T04:44:47+00:00"))

    def test_two_spellings_of_one_instant_are_one_review(self):
        self.write([
            row("2026-11-12T04:44:46+00:00", {"DECIDED": 10}),
            row("2026-11-12T14:44:46+1000", {"DECIDED": 10}),
            row("2026-11-12 14:44:46+10:00", {"DECIDED": 10}),
            row(stamp(2), {"PRESCRIBED": 10}),
            row(stamp(3), {"DECIDED": 5, "PRESCRIBED": 5}),
        ])
        # Three distinct reviews, this run merged into the first: under the minimum of four.
        # Keyed on the raw text there would be five, and five with no N/A blocks.
        self.assertClean(self.run_gate(meta(TONIGHT, {"DECIDED": 10})))

    def test_new_review_writes_a_row_even_when_its_spec_hash_was_seen(self):
        self.write([row(stamp(1), {"DECIDED": 9, "N/A": 1}, spec="abc123def456")])
        self.run_gate(meta(stamp(2), {"DECIDED": 8, "N/A": 2}, spec="abc123def456" + "0" * 52))
        self.assertEqual(self.lines(), 2)
        written = json.loads(self.ledger.read_bytes().splitlines()[-1])
        self.assertEqual(written["reviewed_at"], stamp(2))
        self.assertEqual(written["distribution"], {"DECIDED": 8, "N/A": 2})

    def test_rerun_with_unchanged_distribution_writes_no_row(self):
        self.write([row(stamp(1), {"DECIDED": 9, "N/A": 1}, spec="abc123def456")])
        self.run_gate(meta(stamp(1), {"DECIDED": 9, "N/A": 1}, spec="9" * 64))
        self.assertEqual(self.lines(), 1)

    def test_an_amended_verdict_replaces_the_old_one(self):
        """A review that dropped its only N/A no longer has one."""
        self.write([
            row(stamp(1), {"DECIDED": 9, "N/A": 1}),
            row(stamp(2), {"PRESCRIBED": 10}),
            row(stamp(3), {"DECIDED": 5, "PRESCRIBED": 5}),
            row(stamp(4), {"DECIDED": 7, "PRESCRIBED": 3}),
        ])
        self.assertCollapsed(self.run_gate(meta(stamp(1), {"DECIDED": 10})))
        self.assertEqual(self.lines(), 5, "a changed verdict is written so the next run sees it")

    def test_the_newest_row_of_a_review_is_its_verdict(self):
        """The real ledger holds tonight's review as {DECIDED: 9, N/A: 1} and later {DECIDED: 10}."""
        self.write([
            row(TONIGHT, {"DECIDED": 9, "N/A": 1}),
            row(stamp(2), {"PRESCRIBED": 10}),
            row(TONIGHT, {"DECIDED": 10}),
            row(stamp(3), {"DECIDED": 5, "PRESCRIBED": 5}),
        ])
        self.assertCollapsed(self.run_gate(meta(stamp(4), {"DECIDED": 7, "PRESCRIBED": 3})))

    def test_rows_without_a_usable_reviewed_at_are_keyed_on_their_raw_text(self):
        """They collapse together, so they cannot mint reviews."""
        bad = [
            {"reviewer": "bench", "spec_sha256": "1" * 12, "distribution": {"DECIDED": 10}},
            row("", {"PRESCRIBED": 10}),
            row("not a time", {"DECIDED": 5, "PRESCRIBED": 5}),
            row("not a time", {"DECIDED": 6, "PRESCRIBED": 4}),
            row("2026-11-12T04:44:46", {"DECIDED": 7, "PRESCRIBED": 3}),
        ]
        self.write(bad)
        # Missing and "" are one review, "not a time" is one, the naive stamp is one,
        # and this run is a fourth review: four with no N/A blocks.
        self.assertCollapsed(self.run_gate(meta(stamp(9), {"DECIDED": 8, "PRESCRIBED": 2})))
        self.write(bad[:4])
        self.assertClean(self.run_gate(meta(stamp(9), {"DECIDED": 8, "PRESCRIBED": 2})))
        self.assertNotEqual(gate.review_key("bench", "2026-11-12T04:44:46"), gate.review_key("bench", TONIGHT))


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    ran = result.testsRun
    if ran == 0 or not result.wasSuccessful():
        sys.exit(1)
    print(f"calibration window: {ran} tests passed")
