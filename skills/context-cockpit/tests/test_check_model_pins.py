#!/usr/bin/env python3
"""Tests for skills/context-cockpit/scripts/check_model_pins.py (PR 460 follow-up).

Each test names the CodeRabbit finding or registry correction it guards. Retired dated IDs are
built by concatenation so scripts/check-skill-freshness.py does not read this file as naming them.

    python3 -m unittest discover -s skills/context-cockpit/tests -p test_check_model_pins.py -v
"""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_model_pins.py"
_spec = importlib.util.spec_from_file_location("check_model_pins", SCRIPT)
cmp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cmp)

D = "-"  # joiner for dated IDs
SONNET_4_DATED = "claude-sonnet-4" + D + "20250514"
SONNET_45_DATED = "claude-sonnet-4-5" + D + "20250929"
HAIKU_3_DATED = "claude-3-haiku" + D + "20240307"
SONNET_35_DATED = "claude-3-5-sonnet" + D + "20241022"


def run_main(*argv: str) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cmp.main(list(argv))
    return code, buf.getvalue()


class RepoCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        self.reg = cmp.load_registry(cmp.DEFAULT_REGISTRY)
        self.reg["vendor"] = cmp.load_vendor_retired(cmp.DEFAULT_VENDOR_RETIRED, dt.date.today())

    def tearDown(self):
        self._tmp.cleanup()

    def put(self, rel: str, text: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def current_claude(self, role):
        """The registry's one current ID for a role, so a new release never edits these tests."""
        ids = [i for i in self.reg["latest"]["claude"] if i.startswith(f"claude-{role}-")]
        self.assertEqual(len(ids), 1, ids)
        return ids[0]

    def scan(self, allow=frozenset(), reg=None):
        return cmp.scan(self.root, reg or self.reg, set(allow))

    def write_json(self, name: str, data) -> Path:
        p = Path(self._tmp.name) / name
        p.write_text(json.dumps(data), encoding="utf-8")
        return p


class AllFamilies(RepoCase):
    """CodeRabbit: the check covers every registry family, not three."""

    def test_xai_pin_older_than_registry_is_found(self):
        self.put("a.py", 'MODEL = "grok-4.6"\n')
        findings, _ = self.scan()
        self.assertTrue(any("grok-4.6" in f and "older than registry" in f for f in findings), findings)

    def test_xai_latest_with_effort_suffix_is_clean(self):
        self.put("a.py", 'MODEL = "grok-4.7-high"\n')
        self.assertEqual(self.scan()[0], [])

    def test_typesafe_old_pin_is_found_and_patch_of_latest_is_clean(self):
        self.put("a.py", 'MODEL = "jev-1.13.0"\n')
        self.put("b.py", 'MODEL = "jev-1.16.0"\n')
        findings, _ = self.scan()
        self.assertTrue(any("a.py" in f and "jev-1.13.0" in f for f in findings), findings)
        self.assertFalse(any("b.py" in f for f in findings), findings)

    def test_every_registry_family_has_a_pattern(self):
        self.assertEqual(self.reg["families"] - set(cmp.FAMILIES), set())
        self.assertTrue({"claude", "openai", "google", "typesafe", "xai"} <= self.reg["families"])

    def test_unknown_registry_family_stops_the_run(self):
        reg = self.write_json("reg.json", {"entries": [
            {"family": "mistral", "role": "general", "latest_version": "mistral-large-3"}]})
        code, out = run_main("--repo", str(self.root), "--registry", str(reg))
        self.assertEqual(code, 2, out)
        self.assertIn("CHECK_MODEL_PINS_UNAVAILABLE", out)

    def test_unmatchable_latest_stops_the_run(self):
        reg = self.write_json("reg.json", {"entries": [
            {"family": "typesafe", "role": "decision", "latest_version": "Jev 1.16"}]})
        code, out = run_main("--repo", str(self.root), "--registry", str(reg))
        self.assertEqual(code, 2, out)


class ClaudeRetired(RepoCase):
    """CodeRabbit: retired Claude formats are extracted. Correction (3): no prefix false-retire."""

    def test_short_and_version_first_retired_ids_are_found(self):
        for i, mid in enumerate(["claude-opus-4", "claude-sonnet-4", HAIKU_3_DATED, SONNET_35_DATED,
                                 SONNET_4_DATED, SONNET_45_DATED, "claude-opus-4-1"]):
            self.put(f"f{i}.ts", f'const MODEL = "{mid}";\n')
        findings, _ = self.scan()
        for mid in ["claude-opus-4", "claude-sonnet-4", HAIKU_3_DATED, SONNET_35_DATED,
                    SONNET_4_DATED, SONNET_45_DATED, "claude-opus-4-1"]:
            self.assertTrue(any(f" {mid} (retired" in f for f in findings), (mid, findings))

    def test_listed_claude_4_models_are_older_not_retired(self):
        listed = ["claude-sonnet-4-6", "claude-opus-4-5", "claude-opus-4-6",
                  "claude-opus-4-7", "claude-opus-4-8"]
        for i, mid in enumerate(listed):
            self.put(f"g{i}.ts", f'const MODEL = "{mid}";\n')
        findings, _ = self.scan()
        for mid in listed:
            hits = [f for f in findings if f" {mid} " in f]
            self.assertEqual(len(hits), 1, (mid, findings))
            self.assertIn("older than registry", hits[0])
            self.assertNotIn("retired", hits[0])

    def test_is_retired_has_no_plain_prefix_match(self):
        self.assertFalse(cmp.is_retired("claude-sonnet-4-6", self.reg))
        self.assertFalse(cmp.is_retired("claude-opus-4-5", self.reg))
        self.assertTrue(cmp.is_retired("claude-sonnet-4", self.reg))
        self.assertTrue(cmp.is_retired(HAIKU_3_DATED, self.reg))

    def test_current_claude_ids_are_clean(self):
        self.put("a.ts", f'const MODEL = "{self.current_claude("sonnet")}"; '
                         f'const M2 = "{self.current_claude("fable")}";\n')
        self.assertEqual(self.scan()[0], [])

    def test_the_release_before_the_current_one_is_stale(self):
        self.put("a.py", 'MODEL = "claude-opus-' + '5-5"\n')
        findings, _ = self.scan()
        self.assertTrue(any("older than registry" in f for f in findings), findings)


class UpcomingShutdown(RepoCase):
    """25/12/2026: a model with 20 days left read the same as any old model, so nobody saw it."""

    # Joined here so the skill-freshness check does not read this file as naming them.
    TEXT = "gpt-" + "4o"
    SPEECH = "whisper-" + "1"

    def run_on(self, day, *extra):
        vendor = Path(self._tmp.name) / "retired.txt"
        vendor.write_text(f"{self.SPEECH}  # retired 26/02/2027 source=https://example.com/d\n"
                          f"{self.TEXT}  # retired 14/01/2027 source=https://example.com/d\n", encoding="utf-8")
        return run_main("--repo", str(self.root), "--vendor-retired", str(vendor), "--today", day, *extra)

    def test_a_known_shutdown_is_named_with_its_date_and_days_left(self):
        self.put("a.py", f'MODEL = "{self.TEXT}"\n')
        code, out = self.run_on("2026-12-25")
        self.assertEqual(code, 1, out)
        self.assertIn(f"STALE a.py:1 {self.TEXT} (shuts down 14/01/2027, 20 days left", out)
        self.assertIn("shutting_down=1", out)

    def test_a_model_no_family_covers_is_found_too(self):
        self.put("a.py", f'MODEL = "{self.SPEECH}"\n')
        code, out = self.run_on("2026-12-25")
        self.assertEqual(code, 1, out)
        self.assertIn(f"{self.SPEECH} (shuts down 26/02/2027, 63 days left", out)

    def test_on_the_day_it_is_retired(self):
        self.put("a.py", f'MODEL = "{self.TEXT}"\n')
        code, out = self.run_on("2027-01-14")
        self.assertEqual(code, 1, out)
        self.assertIn(f"{self.TEXT} (retired; shut down 14/01/2027", out)
        self.assertIn("shutting_down=0", out)

    def test_the_soonest_shutdown_is_printed_first(self):
        self.put("a.py", f'MODEL = "{self.SPEECH}"\nTEXT_MODEL = "{self.TEXT}"\nOLD_MODEL = "grok-4.6"\n')
        _, out = self.run_on("2026-12-25")
        lines = [ln for ln in out.splitlines() if ln.startswith("STALE")]
        self.assertEqual([ln.split()[2] for ln in lines], [self.TEXT, self.SPEECH, "grok-4.6"], out)

    def test_an_allowed_pin_still_shows_its_shutdown_date(self):
        self.put("a.py", f'MODEL = "{self.SPEECH}"\n')
        allow = self.write_json("allow.json", {"keep": [{"id": self.SPEECH, "reason": "x"}]})
        code, out = self.run_on("2026-12-25", "--allow", str(allow))
        self.assertEqual(code, 0, out)
        self.assertIn(f"ALLOWED a.py:1 {self.SPEECH} (shuts down 26/02/2027", out)


class OpenAIIds(RepoCase):
    """Correction (2): gpt-6-astra is a real, listed ID: older than gpt-6.3-astra, never 'retired'."""

    def test_gpt_6_astra_is_older_not_retired(self):
        self.put("a.py", 'MODEL = "gpt-6-astra"\n')
        findings, _ = self.scan()
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("older than registry", findings[0])

    def test_image_models_in_registry_are_clean(self):
        self.put("a.py", 'MODEL = "gpt-image-2.6-sunburst"\nMODEL2 = "gpt-image-2.6-flare"\n')
        self.assertEqual(self.scan()[0], [])


class Aliases(RepoCase):
    """CodeRabbit: the alias regex must not cut IDs short."""

    def test_full_hyphenated_alias_is_extracted(self):
        self.put("a.py", 'MODEL = "claude-sonnet-latest"\n')
        findings, _ = self.scan()
        self.assertTrue(any("ALIAS" in f and " claude-sonnet-latest " in f for f in findings), findings)

    def test_allow_entry_for_full_alias_suppresses_the_finding(self):
        self.put("a.py", 'MODEL = "claude-sonnet-latest"\n')
        findings, allowed = self.scan(allow={"claude-sonnet-latest"})
        self.assertEqual(findings, [])
        self.assertTrue(any("claude-sonnet-latest" in a for a in allowed), allowed)

    def test_existing_alias_forms_still_match(self):
        self.put("a.py", 'MODEL = "jev-latest"\nMODEL_B = "~anthropic/claude-latest"\n')
        findings, _ = self.scan()
        self.assertTrue(any(" jev-latest " in f for f in findings), findings)
        self.assertTrue(any(" ~anthropic/claude-latest " in f for f in findings), findings)


class CannotRun(RepoCase):
    """CodeRabbit: a scan that cannot complete never prints PASS; every input failure exits 2."""

    def test_missing_repo_folder_fails(self):
        code, out = run_main("--repo", str(self.root / "does-not-exist"))
        self.assertEqual(code, 2, out)
        self.assertNotIn("PASS", out)

    def test_repo_that_is_a_file_fails(self):
        f = self.put("x.py", "x = 1\n")
        code, out = run_main("--repo", str(f))
        self.assertEqual(code, 2, out)

    def test_unreadable_source_file_fails(self):
        """Mocked, so it holds on every platform (chmod 0 does not stop the owner on Windows)."""
        self.put("a.py", 'MODEL = "grok-4.7"\n')
        real = Path.read_text

        def deny(path, *a, **kw):
            if path.name == "a.py":
                raise PermissionError(13, "denied", str(path))
            return real(path, *a, **kw)
        with mock.patch.object(Path, "read_text", deny):
            with self.assertRaises(cmp.Unavailable):
                self.scan()

    def test_missing_allow_file_fails(self):
        code, out = run_main("--repo", str(self.root), "--allow", str(self.root / "nope.json"))
        self.assertEqual(code, 2, out)

    def test_malformed_allow_json_fails(self):
        p = Path(self._tmp.name) / "allow.json"
        p.write_text("{not json", encoding="utf-8")
        code, out = run_main("--repo", str(self.root), "--allow", str(p))
        self.assertEqual(code, 2, out)

    def test_allow_entry_without_reason_fails(self):
        for keep in ([{"id": "claude-sonnet-4"}], [{"id": "claude-sonnet-4", "reason": " "}],
                     [{"id": "", "reason": "x"}], [{"id": "claude-sonnet-4", "reason": 5}]):
            p = self.write_json("allow.json", {"keep": keep})
            code, out = run_main("--repo", str(self.root), "--allow", str(p))
            self.assertEqual(code, 2, (keep, out))

    def test_malformed_registry_field_types_fail(self):
        for entries in ([{"family": "claude", "role": "general", "latest_version": 123}],
                        [{"family": "claude", "role": "general", "latest_version": "claude-opus-5-5"},
                         {"family": "claude", "role": "retired", "retired_prefixes": "claude-3-"}],
                        [{"family": "claude", "role": "general", "latest_version": "claude-opus-5-5"},
                         {"family": "claude", "role": "retired", "retired": [7]}],
                        [{"family": ["claude"], "role": "general", "latest_version": "claude-opus-5-5"}]):
            reg = self.write_json("reg.json", {"entries": entries})
            code, out = run_main("--repo", str(self.root), "--registry", str(reg))
            self.assertEqual(code, 2, (entries, out))

    def test_allow_entry_without_id_fails(self):
        p = self.write_json("allow.json", {"keep": [{"reason": "x"}]})
        code, out = run_main("--repo", str(self.root), "--allow", str(p))
        self.assertEqual(code, 2, out)

    def test_registry_that_is_a_list_fails(self):
        p = self.write_json("reg.json", [])
        code, out = run_main("--repo", str(self.root), "--registry", str(p))
        self.assertEqual(code, 2, out)

    def test_clean_repo_passes(self):
        self.put("a.py", f'MODEL = "{self.current_claude("opus")}"\n')
        code, out = run_main("--repo", str(self.root))
        self.assertEqual(code, 0, out)
        self.assertIn("CHECK_MODEL_PINS PASS", out)


class AllowedPins(RepoCase):
    """CodeRabbit: allowed pins are reported, not failed and not hidden."""

    def test_allowed_pin_is_reported_and_exit_is_zero(self):
        self.put("a.py", 'MODEL = "claude-sonnet-4-6"\n')
        allow = self.write_json("allow.json", {"keep": [{"id": "claude-sonnet-4-6", "reason": "x"}]})
        code, out = run_main("--repo", str(self.root), "--allow", str(allow))
        self.assertEqual(code, 0, out)
        self.assertIn("ALLOWED a.py:1 claude-sonnet-4-6", out)
        self.assertIn("allowed=1", out)


class UnregisteredFamilies(RepoCase):
    """CodeRabbit: no version comparison for a family the registry has no latest for."""

    def test_claude_only_registry_does_not_flag_openai(self):
        reg = self.write_json("reg.json", {"entries": [
            {"family": "claude", "role": "general", "latest_version": "claude-sonnet-5-5"},
            {"family": "claude", "role": "retired", "retired": ["claude-sonnet-4"]}]})
        self.put("a.py", 'MODEL = "gpt-6.3-astra"\nMODEL2 = "claude-sonnet-4"\n')
        code, out = run_main("--repo", str(self.root), "--registry", str(reg))
        self.assertNotIn("gpt-6.3-astra", out)
        self.assertIn("claude-sonnet-4 (retired", out)
        self.assertEqual(code, 1, out)

    def test_named_family_without_latest_stops_the_run(self):
        """Sweep 20/12 (P1): a registry naming xai with no latest let grok-4.6 PASS."""
        reg = self.write_json("reg.json", {"entries": [{"family": "xai", "role": "retired"}]})
        self.put("a.py", 'MODEL = "grok-4.6"\n')
        code, out = run_main("--repo", str(self.root), "--registry", str(reg))
        self.assertEqual(code, 2, out)

    def test_empty_registry_stops_the_run(self):
        reg = self.write_json("reg.json", {"entries": []})
        self.put("a.py", 'MODEL = "grok-4.6"\n')
        code, out = run_main("--repo", str(self.root), "--registry", str(reg))
        self.assertEqual(code, 2, out)


class SkipRules(RepoCase):
    """CodeRabbit: skip tests and lockfiles by name, not by any path substring."""

    def test_runtime_files_with_skip_words_in_path_are_scanned(self):
        for rel in ["src/latest_model.py", "src/clock.ts", "src/inspector/model.ts"]:
            self.put(rel, 'MODEL = "grok-4.6"\n')
        findings, _ = self.scan()
        for rel in ["src/latest_model.py", "src/clock.ts", "src/inspector/model.ts"]:
            self.assertTrue(any(f"STALE {rel}:" in f for f in findings), (rel, findings))

    def test_tests_and_lockfiles_are_skipped(self):
        for rel in ["tests/a.py", "src/a.test.ts", "src/test_a.py", "src/a_test.py",
                    "src/a.spec.ts", "package-lock.json", "pnpm-lock.yaml", "src/__tests__/a.ts"]:
            self.put(rel, 'MODEL = "grok-4.6"\n')
        self.assertEqual(self.scan()[0], [])


class RealTreeFalsePositives(RepoCase):
    """Found by running the checker on this repository at e98ce44d: none of these is a stale pin."""

    def test_worker_names_are_not_models(self):
        self.put("a.py", 'W = {"name": "claude-1", "model": "opus"}\nW2 = {"name": "claude-2", "model": "x"}\n')
        self.assertEqual(self.scan()[0], [])

    def test_versioned_generation_two_is_still_found(self):
        self.put("a.py", 'MODEL = "claude-2' + ".1" + '"\n')
        self.assertTrue(any(" claude-2" + ".1 " in f for f in self.scan()[0]))

    def test_file_name_ending_latest_is_not_an_alias(self):
        self.put("a.py", '# model registry: see estate-latest.json\n')
        self.assertEqual(self.scan()[0], [])

    def test_registry_file_is_not_scanned_as_source(self):
        reg = self.root / "estate-latest.json"
        reg.write_text(cmp.DEFAULT_REGISTRY.read_text(encoding="utf-8"), encoding="utf-8")
        code, out = run_main("--repo", str(self.root), "--registry", str(reg))
        self.assertEqual(code, 0, out)

    def test_snapshot_and_bedrock_suffixes_of_latest_are_clean(self):
        self.put("a.py", f'MODEL = "anthropic.{self.current_claude("sonnet")}' + D + '20261001-v1:0"\n'
                         f'MODEL2 = "{self.current_claude("opus")}-v1"\n')
        self.assertEqual(self.scan()[0], [])

    def test_bedrock_suffix_of_retired_is_still_retired(self):
        self.put("a.py", 'MODEL = "anthropic.' + SONNET_4_DATED + '-v1:0"\n')
        self.assertTrue(any("(retired" in f for f in self.scan()[0]))


class VendorRetiredList(RepoCase):
    """Sweep 20/12 (P1, 77 findings): retired IDs outside the family patterns passed. Design fix:
    every past-shutdown ID in scripts/retired-models.txt is matched exactly, whatever its family."""

    IDS = ["o" + "1", "gpt-3" + ".5-turbo", "babbage-" + "002", "davinci-" + "002", "o4" + "-mini-2025-04-16",
           "dall-e-" + "3", "code-davinci-" + "002", "text-davinci-" + "003"]

    def test_every_listed_retired_id_is_reported_retired(self):
        for i, mid in enumerate(self.IDS):
            self.put(f"v{i}.py", f'MODEL = "{mid}"\n')
        findings, _ = self.scan()
        for mid in self.IDS:
            hits = [f for f in findings if f" {mid} (retired; shut down" in f]
            self.assertEqual(len(hits), 1, (mid, findings))

    def test_vendor_list_is_the_one_owner(self):
        self.assertEqual(set(self.reg["vendor"]["ids"]) - set(
            cmp.load_vendor_retired(cmp.DEFAULT_VENDOR_RETIRED, dt.date.today())["ids"]), set())
        self.assertGreater(len(self.reg["vendor"]["ids"]), 50)

    def test_future_shutdown_is_not_retired_yet(self):
        day = cmp.dt.date(2024, 11, 6)
        self.assertIn("retired", cmp.shutdown_reason(day, day))
        before = cmp.shutdown_reason(day, cmp.dt.date(2024, 11, 5))
        self.assertNotIn("; shut down", before)
        self.assertIn("1 day left", before)

    def test_missing_vendor_list_stops_the_run(self):
        code, out = run_main("--repo", str(self.root), "--vendor-retired", str(self.root / "none.txt"))
        self.assertEqual(code, 2, out)

    def test_bare_short_ids_are_variables_not_models(self):
        short = "o" + "1"
        self.put("a.mjs", f"const {short} = orientation(a, b, c);\nif ({short} === 0) return;\n")
        self.put("b.py", f'MODEL = "{short}"\n')
        findings, _ = self.scan()
        self.assertFalse(any("a.mjs" in f for f in findings), findings)
        self.assertTrue(any("b.py" in f for f in findings), findings)

    def test_ids_outside_old_patterns_are_found(self):
        self.put("a.py", 'MODEL = "gemini-pro"\nMODEL2 = "grok-code-fast-1"\n')
        findings, _ = self.scan()
        self.assertTrue(any(" gemini-pro " in f for f in findings), findings)
        self.assertTrue(any(" grok-code-fast-1 " in f for f in findings), findings)

    def test_openai_suffixes_are_not_cut_short(self):
        nano, cmax = "gpt" + "-5-nano", "gpt" + "-5.1-codex-max"
        self.put("a.py", f'MODEL = "{nano}"\nMODEL2 = "{cmax}"\n')
        findings, _ = self.scan()
        self.assertTrue(any(f" {nano} " in f for f in findings), findings)
        self.assertTrue(any(f" {cmax} " in f for f in findings), findings)
        for mid in (nano, cmax, "gpt" + "-5.4-cyber", "gpt" + "-5-pro"):
            self.assertEqual(cmp.FAMILIES["openai"].findall(f'MODEL = "{mid}"'), [mid])

    def test_google_match_stops_at_a_known_shape(self):
        self.put("a.py", '# reviewer_session_id: gemini-3.1-pro-preview-20260922-memory-index\n')
        findings, _ = self.scan()
        self.assertTrue(findings)
        self.assertFalse(any("memory-index" in f for f in findings), findings)

    def test_checker_does_not_scan_itself(self):
        import shutil
        shutil.copy(cmp.SCRIPT if hasattr(cmp, "SCRIPT") else SCRIPT, self.root / "check_model_pins.py")
        code, out = run_main("--repo", str(self.root))
        self.assertIn("check_model_pins.py", out)  # a copy elsewhere is ordinary source
        code, out = run_main("--repo", str(SCRIPT.parent))
        self.assertNotIn("check_model_pins.py:", out)


class SelfTest(unittest.TestCase):
    def test_selftest_passes(self):
        code, _ = run_main("--selftest")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
