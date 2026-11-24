import importlib.util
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

    def test_claude_md_is_additive_over_origin_main(self):
        import subprocess
        r = subprocess.run(["git", "show", "origin/main:CLAUDE.md"], cwd=ROOT,
                           capture_output=True, text=True, check=False)
        if r.returncode:
            self.skipTest("origin/main not available: additive check UNKNOWN")
        have = set((ROOT / "CLAUDE.md").read_text().split("\n"))
        missing = [l for l in r.stdout.split("\n") if l not in have]
        self.assertEqual(missing, [], "lines on origin/main missing from CLAUDE.md")

if __name__ == "__main__":
    unittest.main()
