"""tier_classify.py: the one owner of "is this PR Tier 1 or Tier 2" (founder ruling 24/11/2026, R2).

Tier 2 may merge itself; Tier 1 waits for Phill. A wrong Tier 2 merges without him, so every
doubt is Tier 1. These tests fail on main, where no classifier exists.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
SCRIPT = ROOT / "scripts" / "tier_classify.py"


def load():
    spec = importlib.util.spec_from_file_location("tier_classify", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


tc = load()
LIST = (REPO / ".github" / "tier1-paths.txt").read_text(encoding="utf-8")


class TierClassify(unittest.TestCase):
    def tier(self, paths, listed=LIST):
        return tc.classify(paths, listed)["tier"]

    def test_migrations_path_is_tier1(self):
        for path in ("supabase/migrations/20261124_add_table.sql", "prisma/migrations/x/migration.sql",
                     "db/Migrations/001.sql"):
            self.assertEqual(self.tier([path]), 1, path)

    def test_each_tier1_area_is_tier1(self):
        for path in ("lib/auth/session.ts", "app/api/stripe/webhook/route.ts", "lib/billing/plan.ts",
                     "supabase/policies/rls.sql", "prisma/schema.prisma", "middleware.ts",
                     ".env.example", "lib/secrets.ts", "lib/tenancy/scope.ts", "lib/roles.ts",
                     "lib/claims/ai-assess.ts", "lib/payments/refund.ts", "lib/permissions.ts"):
            self.assertEqual(self.tier([path]), 1, path)

    def test_docs_only_is_tier2(self):
        self.assertEqual(self.tier(["README.md", "skills/seo/SKILL.md", "docs/guide.md"]), 2)

    def test_tests_and_tooling_are_tier2(self):
        self.assertEqual(self.tier(["skills/pr-release-gate/tests/test_ci_wait.py",
                                    "skills/pr-release-gate/scripts/ci_wait.py"]), 2)

    def test_mixed_change_is_tier1(self):
        result = tc.classify(["README.md", "supabase/migrations/1.sql"], LIST)
        self.assertEqual(result["tier"], 1)
        self.assertTrue(any("migrations/1.sql" in r for r in result["reasons"]), result)

    def test_unknown_input_is_tier1(self):
        for paths in (None, [], "README.md", [None], [""], ["/etc/passwd"], ["a/../b.md"],
                      ["a\nb.md"], ["a\\b.md"], [3]):
            self.assertEqual(self.tier(paths), 1, repr(paths))

    def test_missing_repo_list_is_tier1(self):
        """A repo with no committed list has not opted in."""
        self.assertEqual(self.tier(["README.md"], None), 1)

    def test_the_machinery_cannot_reclassify_itself(self):
        """A PR that edits the list, the classifier, the workflow or the gate is Tier 1, so it
        can never merge itself into a looser rule."""
        for path in (".github/tier1-paths.txt", ".github/receipt-publishers.txt",
                     ".github/workflows/tier2-auto-merge.yml", ".github/workflows/estate-checks.yml",
                     "skills/pr-release-gate/scripts/tier_classify.py",
                     "skills/pr-release-gate/scripts/auto_merge.py",
                     "skills/pr-release-gate/scripts/pr_release_gate.py",
                     "hooks/PreToolUse/anything.py", "settings.json"):
            self.assertEqual(self.tier([path]), 1, path)

    def test_repo_list_globs(self):
        listed = "lib/core/**\nconfig/*.yml\nvendor/\n"
        self.assertEqual(self.tier(["lib/core/a/b.ts"], listed), 1)
        self.assertEqual(self.tier(["config/x.yml"], listed), 1)
        self.assertEqual(self.tier(["config/sub/x.yml"], listed), 2)
        self.assertEqual(self.tier(["vendor/a/b.js"], listed), 1)
        self.assertEqual(self.tier(["LIB/CORE/a.ts"], listed), 1)
        self.assertEqual(self.tier(["lib/corex.ts"], listed), 2)

    def test_bad_list_line_is_tier1(self):
        self.assertEqual(self.tier(["README.md"], "/abs/path\n"), 1)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            paths = Path(d) / "paths.txt"
            paths.write_text("README.md\n", encoding="utf-8")
            out = subprocess.run([sys.executable, str(SCRIPT), "--tier1-list",
                                  str(REPO / ".github" / "tier1-paths.txt"), "--paths-file", str(paths)],
                                 capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(out.stdout)["tier"], 2)
            out = subprocess.run([sys.executable, str(SCRIPT), "--tier1-list", str(Path(d) / "absent"),
                                  "--paths-file", str(paths)], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(out.stdout)["tier"], 1)


if __name__ == "__main__":
    unittest.main()
