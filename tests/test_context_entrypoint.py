import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("context_check", ROOT / "scripts/check-context-entrypoint.py")
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

class ContextEntryPoint(unittest.TestCase):
    def fixture(self, target):
        for rel in ["CLAUDE.md", "rules/done-gate.md", "skills/context-cockpit/references/operating-procedures.md",
                    "skills/context-cockpit/references/anthropic-adoption-20260923.md"]:
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, dest)

    def test_candidate_preserves_guards_and_reduces_bytes(self):
        self.assertEqual(checker.check(ROOT)["errors"], [])

    def test_every_guard_is_falsifiable(self):
        files, errors = checker.loaded_files(ROOT)
        self.assertFalse(errors)
        original = files[ROOT / "CLAUDE.md"].decode("utf-8")
        for phrase in checker.GUARDS.values():
            with self.subTest(phrase=phrase):
                changed = {**files, ROOT / "CLAUDE.md": original.replace(phrase, "REMOVED").encode("utf-8")}
                with patch.object(checker, "loaded_files", return_value=(changed, [])):
                    self.assertTrue(checker.check(ROOT, compare=False)["errors"])

    def test_every_direct_read_refuses_escape(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as outside:
            root = Path(d)
            self.fixture(root)
            external = Path(outside) / "private.md"
            external.write_text("DO_NOT_READ_SENTINEL")
            original_open = Path.open
            def guarded_open(path, *args, **kwargs):
                if path.resolve() == external.resolve():
                    self.fail("checker opened an escaping path")
                return original_open(path, *args, **kwargs)
            for rel in ["CLAUDE.md", "rules/done-gate.md", "skills/context-cockpit/references/operating-procedures.md",
                        "skills/context-cockpit/references/anthropic-adoption-20260923.md"]:
                with self.subTest(rel=rel):
                    target = root / rel
                    saved = target.read_bytes()
                    target.unlink()
                    target.symlink_to(external)
                    with patch.object(Path, "open", guarded_open):
                        result = checker.check(root, False)
                    self.assertIn("instruction import escapes repository", result["errors"])
                    self.assertNotIn("DO_NOT_READ_SENTINEL", str(result))
                    target.unlink()
                    target.write_bytes(saved)

    def test_missing_nested_import_fails(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.fixture(root)
            p = root / "CLAUDE.md"
            p.write_text(p.read_text() + "\n@missing.md\n")
            self.assertTrue(any("missing or unreadable" in e for e in checker.check(root, False)["errors"]))

    def test_external_symlink_is_not_read(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as outside:
            root = Path(d)
            self.fixture(root)
            secret = Path(outside) / "private.md"
            secret.write_text("DO_NOT_READ_SENTINEL")
            (root / "external.md").symlink_to(secret)
            p = root / "CLAUDE.md"
            p.write_text(p.read_text() + "\n@external.md\n")
            result = checker.check(root, False)
            self.assertIn("instruction import escapes repository", result["errors"])
            self.assertNotIn("DO_NOT_READ_SENTINEL", str(result))

    def test_historical_record_must_not_autoload(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.fixture(root)
            (root / "rules/anthropic-prompting-adoption.md").write_text("historical")
            self.assertTrue(checker.check(root, False)["errors"])

    def test_auto_rules_and_import_are_counted_once(self):
        files, errors = checker.loaded_files(ROOT)
        self.assertFalse(errors)
        self.assertEqual(sum(p.name == "done-gate.md" for p in files), 1)

    def approved(self):
        return json.loads((ROOT / "tests/claude-md-approved-changes.json").read_text(encoding="utf-8"))["removed"]

    def test_claude_md_is_additive_over_origin_main(self):
        # Founder ruling 10/12/2026 (UNI-3834): an origin/main line may leave CLAUDE.md only when
        # tests/claude-md-approved-changes.json names that exact line with a ticket.
        main = self.origin_main_claude_md()
        current = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        missing = checker.unapproved_removals(main, current, self.approved())
        self.assertEqual(missing, [], "lines on origin/main missing from CLAUDE.md without a ticketed approval")

    def test_unapproved_removal_fails(self):
        old = "keep\nrule A\nrule B"
        self.assertEqual(checker.unapproved_removals(old, "keep\nrule A", []), ["rule B"])
        self.assertEqual(checker.unapproved_removals(old, "keep\nrule A",
                                                     [{"line": "rule A", "ticket": "UNI-1"}]), ["rule B"])
        self.assertEqual(checker.unapproved_removals(old, "keep\nrule A",
                                                     [{"line": "rule B", "ticket": "UNI-1"}]), [])

    def test_approval_without_ticket_fails(self):
        old, new = "keep\nrule B", "keep"
        for entry in [{"line": "rule B"}, {"line": "rule B", "ticket": ""},
                      {"line": "rule B", "ticket": "approved"}, {"line": "rule B", "ticket": 7}, "rule B"]:
            with self.subTest(entry=entry):
                self.assertEqual(checker.unapproved_removals(old, new, [entry]), ["rule B"])

    def origin_main_claude_md(self):
        import subprocess
        r = subprocess.run(["git", "show", "origin/main:CLAUDE.md"], cwd=ROOT,
                           capture_output=True, text=True, encoding="utf-8", check=False)
        if r.returncode:
            self.skipTest("origin/main not available: approval check UNKNOWN")
        return r.stdout

    def test_every_approved_removal_is_needed(self):
        # An approval names a line this CLAUDE.md no longer has. The check does not compare with
        # origin/main, so it holds before and after the merge. Entries stay as the record.
        current = set((ROOT / "CLAUDE.md").read_text(encoding="utf-8").split("\n"))
        for entry in self.approved():
            with self.subTest(line=entry["line"][:60]):
                self.assertNotIn(entry["line"], current)

    def test_suite_still_passes_after_merge(self):
        # After this branch merges, origin/main holds this CLAUDE.md. Every CLAUDE.md test
        # must still pass there, or main's own build breaks.
        current = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        for name in ["test_claude_md_is_additive_over_origin_main", "test_every_approved_removal_is_needed"]:
            with self.subTest(test=name):
                result = unittest.TestResult()
                case = type(self)(name)
                with patch.object(type(self), "origin_main_claude_md", lambda _self: current):
                    case.run(result)
                self.assertEqual(len(result.failures) + len(result.errors), 0,
                                 [str(f[1])[-300:] for f in result.failures + result.errors])

    def test_size_cap_fails_when_exceeded(self):
        files, errors = checker.loaded_files(ROOT)
        self.assertFalse(errors)
        total = sum(len(b) for b in files.values())
        claude = ROOT / "CLAUDE.md"
        padded = {**files, claude: files[claude] + b"x" * (checker.SIZE_CAP - total + 1)}
        with patch.object(checker, "loaded_files", return_value=(padded, [])):
            self.assertIn("persistent instruction bytes exceed the size cap",
                          checker.check(ROOT, compare=False)["errors"])
        exact = {**files, claude: files[claude] + b"x" * (checker.SIZE_CAP - total)}
        with patch.object(checker, "loaded_files", return_value=(exact, [])):
            self.assertNotIn("persistent instruction bytes exceed the size cap",
                             checker.check(ROOT, compare=False)["errors"])

if __name__ == "__main__":
    unittest.main()
