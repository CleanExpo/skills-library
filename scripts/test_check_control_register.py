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
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, self.root / rel)
        (self.root / "hooks/control-register.json").write_text(json.dumps(reg), encoding="utf-8")
        self.reg = reg

    def save(self):
        (self.root / "hooks/control-register.json").write_text(json.dumps(self.reg), encoding="utf-8")

    def test_the_real_register_passes(self):
        self.assertEqual(ccr.check(ROOT), [])
        self.assertEqual(ccr.check(self.root), [])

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

    def test_a_tool_blocker_that_does_not_log_fails(self):
        p = self.root / "hooks/PreToolUse/no_cd_in_bash.py"
        p.write_text(p.read_text(encoding="utf-8").replace("run_logged(", "run_unlogged("), encoding="utf-8")
        self.assertTrue(any("never calls run_logged" in x for x in ccr.check(self.root)))

    def test_a_comment_or_the_fallback_definition_is_not_a_call(self):
        """Review of cd4450a2: a comment naming run_logged( satisfied the substring check."""
        p = self.root / "hooks/PreToolUse/no_cd_in_bash.py"
        text = p.read_text(encoding="utf-8").replace("run_logged(\"no_cd_in_bash\", main)", "main()")
        p.write_text(text + "\n# run_logged(\"no_cd_in_bash\", main)\n", encoding="utf-8")
        self.assertTrue(any("never calls run_logged" in x for x in ccr.check(self.root)))

    def test_an_in_repo_file_cannot_hide_behind_in_repo_false(self):
        row = next(r for r in self.reg["controls"] if r["id"] == "no_cd_in_bash")
        row["in_repo"] = False
        self.save()
        self.assertTrue(any("in_repo is false" in x for x in ccr.check(self.root)))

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


if __name__ == "__main__":
    unittest.main()
