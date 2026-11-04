"""bot_receipt runs the gate only for pin-only Dependabot bumps, and names a person otherwise.

The allowlist is the safety boundary: anything it accepts gets an automated review and a
published receipt with no person in the loop. Every refusal case below is one real way a
Dependabot PR can carry more than a version move (seen in Unite-Group and RestoreAssist
PRs, 10-11/2026), and each must be refused with a reason naming the file.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bot_receipt", ROOT / "scripts" / "bot_receipt.py")
bot = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(bot)

OLD = "6d5ae526d25ce88daa2200be073e1a373167f064"
NEW = "d535f5172dec02b204866b393d6b20b9b2aaf98d"
WF = """name: Claude
on:
  pull_request:
permissions:
  contents: read
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4
      - uses: anthropics/claude-code-action@{ref} # v1
        with:
          model: x
"""
PKG = {"name": "web", "scripts": {"test": "jest"}, "dependencies": {"next": "16.0.1"},
       "devDependencies": {"jest": "^30.0.0"}}


def wf(ref=OLD, text=WF):
    return text.replace("{ref}", ref)


def pkg(**changes):
    out = json.loads(json.dumps(PKG))
    for key, value in changes.items():
        out[key] = value
    return json.dumps(out, indent=2) + "\n"


class ClassifyAccepts(unittest.TestCase):
    def test_actions_sha_pin_swap_like_1361(self):
        kind, _ = bot.classify({".github/workflows/claude.yml": (wf(OLD), wf(NEW)),
                                ".github/workflows/claude-code-review.yml": (wf(OLD), wf(NEW))})
        self.assertEqual(kind, "actions")

    def test_npm_lockfile_only(self):
        kind, _ = bot.classify({"apps/web/pnpm-lock.yaml": ("a: 1\n", "a: 2\n")})
        self.assertEqual(kind, "npm")

    def test_npm_manifest_version_with_lockfile(self):
        kind, _ = bot.classify({
            "apps/web/package.json": (pkg(), pkg(dependencies={"next": "16.0.2"})),
            "apps/web/pnpm-lock.yaml": ("a: 1\n", "a: 2\n")})
        self.assertEqual(kind, "npm")


class ClassifyRefuses(unittest.TestCase):
    def refused(self, files, names):
        kind, why = bot.classify(files)
        self.assertIsNone(kind, why)
        self.assertIn(names, why)

    def test_workflow_permission_change(self):
        head = wf(NEW).replace("contents: read", "contents: write")
        self.refused({".github/workflows/claude.yml": (wf(OLD), head)}, "claude.yml changes a line that is not a `uses:` pin")

    def test_mutable_tag_pin(self):
        self.refused({".github/workflows/claude.yml": (wf(OLD), wf("v1"))}, "mutable ref v1")

    def test_action_swapped_for_another(self):
        head = wf(NEW).replace("anthropics/claude-code-action", "evil/claude-code-action")
        self.refused({".github/workflows/claude.yml": (wf(OLD), head)}, "renames an action")

    def test_removed_line_that_looks_like_a_diff_header(self):
        # A YAML document marker '---' removed alongside the pin swap. A unified_diff based
        # reader prints it as '----' and drops it as a header; it must still be refused.
        self.refused({".github/workflows/claude.yml": ("---\n" + wf(OLD), wf(NEW))}, "not a `uses:` pin")

    def test_npm_script_change(self):
        self.refused({"package.json": (pkg(), pkg(scripts={"test": "curl x | sh"})),
                      "package-lock.json": ("{}\n", "{ }\n")}, "other than dependency versions")

    def test_npm_new_dependency(self):
        self.refused({"package.json": (pkg(), pkg(dependencies={"next": "16.0.1", "left-pad": "1.3.0"})),
                      "package-lock.json": ("{}\n", "{ }\n")}, "adds or removes a dependency")

    def test_npm_version_to_git_source(self):
        self.refused({"package.json": (pkg(), pkg(dependencies={"next": "git+https://x/next.git"})),
                      "package-lock.json": ("{}\n", "{ }\n")}, "not a plain version")

    def test_manifest_without_lockfile(self):
        self.refused({"package.json": (pkg(), pkg(dependencies={"next": "16.0.2"}))}, "without a lockfile")

    def test_dockerfile_alongside_like_1335(self):
        self.refused({"packages/op/package-lock.json": ("{}\n", "{ }\n"),
                      "packages/op/Dockerfile": ("FROM a\n", "FROM b\n")}, "packages/op/Dockerfile")

    def test_added_file(self):
        self.refused({".github/workflows/new.yml": (None, wf(NEW))}, "added or deleted")

    def test_empty(self):
        self.assertIsNone(bot.classify({})[0])


def sh(cwd, *cmd):
    subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True)


class LaneAgainstARealRepo(unittest.TestCase):
    """attempt() reads the diff from git exactly as the shepherd would, without the network."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.origin, self.local = t / "origin.git", t / "local"
        sh(t, "git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        sh(t, "git", "clone", "-q", str(self.origin), str(self.local))
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
            sh(self.local, "git", "config", k, v)
        (self.local / ".github/workflows").mkdir(parents=True)
        (self.local / ".github/workflows/claude.yml").write_text(wf(OLD))
        sh(self.local, "git", "add", "-A")
        sh(self.local, "git", "commit", "-qm", "base")
        sh(self.local, "git", "push", "-q", "origin", "main")
        state = mock.patch.object(bot, "STATE", t / "state")
        state.start()
        self.addCleanup(state.stop)
        self.addCleanup(self.tmp.cleanup)

    def branch(self, name, text, extra=None):
        sh(self.local, "git", "checkout", "-q", "-b", name, "origin/main")
        (self.local / ".github/workflows/claude.yml").write_text(text)
        for path, body in (extra or {}).items():
            (self.local / path).write_text(body)
        sh(self.local, "git", "add", "-A")
        sh(self.local, "git", "commit", "-qm", name)
        sh(self.local, "git", "push", "-q", "origin", name)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.local, capture_output=True,
                              text=True, check=True).stdout.strip()
        return head

    def test_pin_only_branch_reaches_the_gate(self):
        head = self.branch("dependabot/a", wf(NEW))
        with mock.patch.object(bot, "_run_gate", return_value=("published", "ok")) as gate, \
                mock.patch.object(bot, "board_card", return_value="board stub"):
            result, _ = bot.attempt("o/r", str(self.local), 7, head, "dependabot/a", "t")
        self.assertEqual(result, "published")
        self.assertEqual(gate.call_args.args[-1], "actions")

    def test_one_attempt_per_head(self):
        head = self.branch("dependabot/a", wf(NEW))
        with mock.patch.object(bot, "_run_gate", return_value=("failed", "lane down")) as gate, \
                mock.patch.object(bot, "board_card", return_value="board stub") as card:
            first, _ = bot.attempt("o/r", str(self.local), 7, head, "dependabot/a", "t")
            second, why = bot.attempt("o/r", str(self.local), 7, head, "dependabot/a", "t")
        self.assertEqual((first, second), ("failed", "done-before"))
        self.assertEqual(gate.call_count, 1)
        self.assertIn("lane down", why)
        self.assertEqual(card.call_args.args[2], "todo")

    def test_out_of_scope_branch_raises_a_card_not_a_review(self):
        head = self.branch("dependabot/b", wf(NEW), {"Dockerfile": "FROM x\n"})
        with mock.patch.object(bot, "_run_gate") as gate, \
                mock.patch.object(bot, "board_card", return_value="board stub") as card:
            result, why = bot.attempt("o/r", str(self.local), 8, head, "dependabot/b", "t")
        self.assertEqual(result, "needs-person")
        self.assertIn("Dockerfile", why)
        gate.assert_not_called()
        self.assertEqual(card.call_args.args[:3], ("o/r", 8, "todo"))

    def test_check_diff_is_the_bound_test(self):
        good = self.branch("dependabot/a", wf(NEW))
        sh(self.local, "git", "checkout", "-q", good)
        ok = subprocess.run([bot.sys.executable, str(ROOT / "scripts/bot_receipt.py"), "check-diff"],
                            cwd=self.local, capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.branch("dependabot/c", wf(NEW).replace("contents: read", "contents: write"))
        bad = subprocess.run([bot.sys.executable, str(ROOT / "scripts/bot_receipt.py"), "check-diff"],
                             cwd=self.local, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1, bad.stdout)
        self.assertIn("BOT_DIFF_REFUSED", bad.stdout)


if __name__ == "__main__":
    unittest.main()
