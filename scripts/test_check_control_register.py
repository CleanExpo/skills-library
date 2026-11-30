"""check-control-register.py fails on each planted fault, on a copy of the repo's register."""
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ccr", ROOT / "scripts" / "check-control-register.py")
ccr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ccr)


class RegisterCheck(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="register-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        reg = json.loads((ROOT / "hooks/control-register.json").read_text(encoding="utf-8"))
        paths = [r["path"] for r in reg["controls"] if r.get("in_repo")] + list(reg["not_hooks"])
        for rel in paths:
            if not (ROOT / rel).is_file():
                # A row whose path is not a repo file is the checker's finding, reported once by
                # test_the_real_register_passes; it must not error every test here in setUp
                # (29/11/2026: one such row turned the suite into 12 setUp errors).
                continue
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, self.root / rel)
        (self.root / "hooks/control-register.json").write_text(json.dumps(reg), encoding="utf-8")
        self.reg = reg

    def save(self):
        (self.root / "hooks/control-register.json").write_text(json.dumps(self.reg), encoding="utf-8")

    def test_the_real_register_passes(self):
        self.assertEqual(ccr.check(ROOT), [])
        self.assertEqual(ccr.check(self.root), [])

    def test_an_in_repo_row_whose_path_is_prose_is_one_named_problem(self):
        """29/11/2026 (UNI-3609): a row rewritten by hand carried a description in `path`
        with in_repo true; the receipt caught it, the commit step had not."""
        self.reg["controls"].append(dict(self.reg["controls"][0], id="prose_path", in_repo=True,
                                         path="~/.claude/hooks/x.py (the repo file itself)"))
        self.save()
        problems = ccr.check(self.root)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("prose_path: path", problems[0])
        self.assertIn("does not exist", problems[0])

    def test_a_new_hook_file_with_no_row_fails(self):
        (self.root / "hooks/PreToolUse/new_gate.py").write_text("print(1)\n", encoding="utf-8")
        self.assertTrue(any("new_gate.py" in p for p in ccr.check(self.root)))

    def test_tests_and_installers_need_no_row(self):
        (self.root / "hooks/PreToolUse/test_new_gate.py").write_text("", encoding="utf-8")
        (self.root / "hooks/phone/install").mkdir(parents=True, exist_ok=True)
        (self.root / "hooks/phone/install/x.py").write_text("", encoding="utf-8")
        self.assertEqual(ccr.check(self.root), [])

    def test_an_empty_owner_fails(self):
        self.reg["controls"][0]["owner"] = " "
        self.save()
        self.assertTrue(any("owner" in p for p in ccr.check(self.root)))

    def test_an_in_repo_file_cannot_hide_behind_in_repo_false(self):
        row = next(r for r in self.reg["controls"] if r["id"] == "no_cd_in_bash")
        row["in_repo"] = False
        self.save()
        self.assertTrue(any("in_repo is false" in x for x in ccr.check(self.root)))

    def test_a_git_ignored_hook_file_needs_no_row_but_an_untracked_one_does(self):
        """28/11/2026: hooks/Stop/06_keep_working.py, retired and gitignored on one MacBook, failed
        the check there while every clone passed. A file git ignores ships nowhere, so it is
        nobody's control; a plain untracked file is still a new hook and still needs a row."""
        import subprocess
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(self.root)]
        subprocess.run(git[:-2] + ["init", "-q", str(self.root)], check=True, capture_output=True)
        (self.root / ".gitignore").write_text("hooks/Stop/06_keep_working.py\n", encoding="utf-8")
        (self.root / "hooks/Stop").mkdir(parents=True, exist_ok=True)
        (self.root / "hooks/Stop/06_keep_working.py").write_text("exit(2)\n", encoding="utf-8")
        self.assertEqual(ccr.check(self.root), [])
        (self.root / "hooks/Stop/07_new_gate.py").write_text("exit(2)\n", encoding="utf-8")
        found = ccr.check(self.root)
        self.assertTrue(any("07_new_gate.py" in x for x in found), found)
        self.assertFalse(any("06_keep_working.py" in x for x in found), found)

    def test_a_powershell_hook_needs_a_row(self):
        (self.root / "hooks/PreToolUse/new_gate.ps1").write_text("exit 2\n", encoding="utf-8")
        self.assertTrue(any("new_gate.ps1" in x for x in ccr.check(self.root)))

    def test_a_missing_file_fails(self):
        (self.root / "hooks/PreToolUse/no_cd_in_bash.py").unlink()
        self.assertTrue(any("does not exist" in x for x in ccr.check(self.root)))

    def test_a_host_program_with_no_row_is_reported(self):
        settings = self.root / "settings.json"
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "python /x/unknown_gate.py"},
            {"type": "command", "command": "python /x/supabase_write_gate.py"}]}]}}), encoding="utf-8")
        found = ccr.check(self.root, settings)
        self.assertEqual(len(found), 1, found)
        self.assertIn("unknown_gate.py", found[0])

    def test_a_host_program_whose_name_only_contains_a_row_name_is_reported(self):
        """Review of 7f1da655: not_a_real_supabase_write_gate.py matched as a substring."""
        settings = self.root / "settings.json"
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "python C:/x/not_a_real_supabase_write_gate.py"},
            {"type": "command", "command": 'python "C:\\Users\\A B\\hooks\\supabase_write_gate.py"'}]}]}}),
            encoding="utf-8")
        found = ccr.check(self.root, settings)
        self.assertEqual(len(found), 1, found)
        self.assertIn("not_a_real_supabase_write_gate.py", found[0])

    def test_a_reported_host_command_prints_no_argument_text(self):
        """Codex review of dcaa6fa5 (P1): the report printed the command's last 120 characters,
        so a credential passed as a hook argument reached CI output. Same rule as the block log
        (hooks/lib/block_log.py): file names of the hook and a digest, never argument text."""
        settings = self.root / "settings.json"
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command",
             "command": "python3 /tmp/unregistered_hook.py --token PLACEHOLDER_NOT_A_SECRET"}]}]}}),
            encoding="utf-8")
        found = ccr.check(self.root, settings)
        self.assertEqual(len(found), 1, found)
        self.assertIn("unregistered_hook.py", found[0])
        self.assertNotIn("PLACEHOLDER_NOT_A_SECRET", found[0])
        self.assertNotIn("--token", found[0])

    def test_an_argument_shaped_like_a_script_is_not_printed(self):
        """Codex review of 84ef115b (P1): names were picked by shape (a .py suffix), so
        `--token sentinel.py` printed sentinel.py. Now picked by position: only the script an
        interpreter runs, and nothing when a flag comes first."""
        for command, shown in (
                ("python3 /tmp/unregistered_hook.py --token sentinel.py", "unregistered_hook.py"),
                ("/usr/bin/env python3 /tmp/unregistered_hook.py --key sentinel.js", "unregistered_hook.py"),
                ("python3 --token sentinel.py /tmp/unregistered_hook.py", None),
                ('python "C:\\Users\\A B\\hooks\\unregistered_hook.py" sentinel.py', "unregistered_hook.py")):
            settings = self.root / "settings.json"
            settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
                {"type": "command", "command": command}]}]}}), encoding="utf-8")
            with self.subTest(command=command):
                found = ccr.check(self.root, settings)
                self.assertEqual(len(found), 1, found)
                self.assertNotIn("sentinel", found[0])
                if shown:
                    self.assertIn(shown, found[0])


if __name__ == "__main__":
    unittest.main()
