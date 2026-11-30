#!/usr/bin/env python3
"""No installer works on a home folder nobody asked for, and no test asks for half a one (UNI-3643).

Runs on every system: the installers are started with the Windows rule switched on, HOME naming one
throwaway folder and USERPROFILE another. On main each of them carries on and writes to one of them.

    python3 hooks/lib/test_user_home.py
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LIB = Path(__file__).resolve().parent
REPO = LIB.parents[1]
sys.path.insert(0, str(LIB))
import user_home  # noqa: E402

# Installers that do not call user_home() yet, and why. Only ever shrinks.
NOT_YET = {
    # UNI-3639 has merged. UNI-3647 moves these three to user_home().
    "skills/forge/install/install-evidence-gate.py",
    "hooks/unite-loop-breaker/install/install-unite-loop-breaker.py",
    "skills/orchestrator/install/install_orchestrator.py",
    # macOS launchd jobs: they do nothing on Windows, and starting one here on a Mac would be real.
    "skills/estate-tidy/install/install_estate_tidy.py",
    "skills/guardian/install/install_guardian.py",
    "skills/pr-release-gate/install/install-receipt-autopublish.py",
}

# Test files that move HOME and never set USERPROFILE. Only ever shrinks: a new test file
# uses home_env(), which sets both. (A file that sets both can still get one place wrong.
# That is why the installers refuse.)
HOME_ONLY = {
    "hooks/Stop/test_05_worktree_scan.py",
    "hooks/test_stuck_alert.py",
    "scripts/test_weekly_failure_review.py",
    "skills/capture-intent/tests/test_stage_intent.py",
    "skills/crew/tests/test_crew.py",
    "skills/done-harness/scripts/test_donectl_home_form.py",  # its subject is HOME alone; it only reads
    "skills/done-harness/scripts/test_donectl_identity_cwd.py",
    "skills/done-harness/scripts/test_donectl_lock_wait.py",
    "skills/done-harness/scripts/test_donectl_note.py",
    "skills/done-harness/scripts/test_donectl_resolve.py",
    "skills/engineering-requirements/tests/test_calibration_window.py",
    "skills/gs-freeze/bin/test_check_freeze.py",
    "skills/guardian/tests/test_guardian_watcher.py",
    "skills/guardian/tests/test_install_guardian.py",
    "skills/guardian/tests/test_jev_cap_watcher.py",
    "skills/handover-commands/scripts/test_check_handover_cmd.py",
    "skills/orchestrator/tests/test_install.py",
    "skills/pr-release-gate/tests/test_api_key_lanes_disabled.py",
    "skills/pr-release-gate/tests/test_ci_mirror_job_timeout.py",
    "skills/pr-release-gate/tests/test_ci_mirror_runtime.py",
    "skills/pr-release-gate/tests/test_ci_mirror_runtime_parity.py",
    "skills/pr-release-gate/tests/test_ci_mirror_services.py",
    "skills/pr-release-gate/tests/test_ephemeral_db.py",
    "skills/pr-release-gate/tests/test_ollama_lane_removed.py",
    "skills/pr-release-gate/tests/test_pr_shepherd.py",
    "skills/pr-release-gate/tests/test_receipt_autopublish.py",
    "skills/pr-release-gate/tests/test_wrapper_shapes.py",
    "skills/shared-knowledge/tests/test_sot.py",
    "skills/waterline/tests/test_scripts.py",
    "tests/test_cursor_lane_removed.py",
    "tests/test_find_cred.py",
}


def out_of_step(found: set[str]) -> tuple[list[str], list[str]]:
    """Test files that name HOME only and are not listed, and listed files that no longer do."""
    return sorted(found - HOME_ONLY), sorted(HOME_ONLY - found)


def tracked() -> list[str]:
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "--cached", "--others",
                          "--exclude-standard"], capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\n") if f.endswith(".py") and (REPO / f).is_file()]


def is_test(path: str) -> bool:
    p = Path(path)
    return p.name.startswith("test_") or p.name.endswith((".test.py", "_test.py")) or "tests" in p.parts


def installers() -> list[str]:
    return [f for f in tracked() if Path(f).name.startswith("install") and not is_test(f)]


def contents(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in folder.rglob("*") if p.is_file()}


# Start an installer the way bootstrap.sh does, with the Windows rule on whatever the system is.
START = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); import user_home; user_home.WINDOWS = True; "
         "sys.argv = [sys.argv[2]]; runpy.run_path(sys.argv[0], run_name='__main__')")


class NoInstallerGuessesTheHome(unittest.TestCase):
    def test_two_different_homes_stop_every_installer_before_it_writes(self):
        found = [f for f in installers() if f not in NOT_YET]
        self.assertGreaterEqual(len(found), 11, found)
        for path in found:
            with self.subTest(path), tempfile.TemporaryDirectory() as raw:
                homes = [Path(raw) / "named by HOME", Path(raw) / "named by Windows"]
                for home in homes:
                    (home / ".claude").mkdir(parents=True)
                    (home / ".claude" / "settings.json").write_text('{"hooks": {}}\n')
                before = contents(Path(raw))
                env = dict(os.environ, HOME=str(homes[0]), USERPROFILE=str(homes[1]),
                           PYTHONDONTWRITEBYTECODE="1")
                done = subprocess.run([sys.executable, "-c", START, str(LIB), str(REPO / path)], env=env,
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
                # assertEqual on text, not assertNotIn: a crash is not a refusal.
                self.assertIn(user_home.REFUSED, done.stderr, done.stdout[-500:] + done.stderr[-500:])
                self.assertEqual(done.returncode, 1)
                self.assertEqual(contents(Path(raw)), before)

    def test_not_yet_names_only_installers_that_exist_and_still_need_moving(self):
        for path in sorted(NOT_YET):
            with self.subTest(path):
                self.assertIn(path, installers())
                self.assertNotIn("user_home", (REPO / path).read_text(encoding="utf-8"))


class TheRuleItself(unittest.TestCase):
    def ask(self, windows: bool, system: str, **env: str) -> str:
        """`system` is what expanduser("~") answers, so each rule is tested on every system."""
        clean = {k: v for k, v in os.environ.items() if k not in ("HOME", "USERPROFILE")}
        with mock.patch.dict(os.environ, dict(clean, **env), clear=True), \
                mock.patch.object(user_home, "WINDOWS", windows), \
                mock.patch.object(user_home.os.path, "expanduser", lambda path: system):
            return user_home.user_home()

    def test_windows_two_folders_stop(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            with self.assertRaises(SystemExit) as stop:
                self.ask(True, a, HOME=a, USERPROFILE=b)
            for part in (user_home.REFUSED, a, b):
                self.assertIn(part, str(stop.exception))

    def test_windows_home_alone_is_not_enough(self):
        # USERPROFILE missing: Windows still has its own answer, and it is not HOME.
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            with self.assertRaises(SystemExit):
                self.ask(True, b, HOME=a)

    def test_windows_one_folder_spelled_twice_is_one_folder(self):
        with tempfile.TemporaryDirectory() as a:
            for spelling in (a, a + os.sep, os.path.join(a, "x", "..")):
                with self.subTest(spelling):
                    self.assertEqual(self.ask(True, a, HOME=spelling, USERPROFILE=a), a)

    def test_windows_without_home_uses_the_profile(self):
        with tempfile.TemporaryDirectory() as a:
            self.assertEqual(self.ask(True, "elsewhere", USERPROFILE=a), a)
            self.assertEqual(self.ask(True, "elsewhere", USERPROFILE=a, HOME=""), a)

    def test_elsewhere_home_is_the_answer_and_userprofile_is_not_read(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            self.assertEqual(self.ask(False, a, HOME=a, USERPROFILE=b), a)

    def test_home_env_moves_both_names(self):
        self.assertEqual(user_home.home_env(Path("x")), {"HOME": "x", "USERPROFILE": "x"})


def names_home(source: str) -> bool:
    """Does this code use HOME as the name of an environment variable (a string or a keyword)?"""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and node.value == "HOME":
            return True
        if isinstance(node, ast.keyword) and node.arg == "HOME":
            return True
    return False


def moves_both(source: str) -> bool:
    """Does this code set USERPROFILE, or call home_env()? Naming it is not enough: a test that took
    USERPROFILE out left Windows to answer from HOMEDRIVE and HOMEPATH, the real profile."""
    def named(node: ast.AST | None) -> bool:
        return isinstance(node, ast.Constant) and node.value == "USERPROFILE"
    for node in ast.walk(ast.parse(source)):
        if (isinstance(node, ast.keyword) and node.arg == "USERPROFILE"
                or isinstance(node, ast.Dict) and any(named(k) for k in node.keys)
                or isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store) and named(node.slice)):
            return True
        if isinstance(node, ast.Call):
            called = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if called == "home_env" or called == "setenv" and named(next(iter(node.args), None)):
                return True
    return False


def home_only(source: str) -> bool:
    return names_home(source) and not moves_both(source)


class NoTestMovesHalfAHome(unittest.TestCase):
    def test_a_test_file_that_names_home_handles_windows_too(self):
        tests = [f for f in tracked() if is_test(f) and not f.startswith("hooks/lib/test_user_home")]
        self.assertGreater(len(tests), 100)
        found = {f for f in tests if home_only((REPO / f).read_text(encoding="utf-8", errors="replace"))}
        new, corrected = out_of_step(found)
        self.assertEqual(new, [], "use user_home.home_env(folder)")
        self.assertEqual(corrected, [], "corrected: take it out of HOME_ONLY")

    def test_the_list_names_every_file_out_of_step_with_it(self):
        one = "hooks/test_stuck_alert.py"
        self.assertEqual(out_of_step(HOME_ONLY), ([], []))
        self.assertEqual(out_of_step(HOME_ONLY | {"tests/test_new.py"}), (["tests/test_new.py"], []))
        self.assertEqual(out_of_step(HOME_ONLY - {one}), ([], [one]))

    def test_the_search_sees_each_way_to_write_it(self):
        for line in ('env = dict(os.environ, HOME=x)', 'env = {"HOME": x}', 'os.environ["HOME"] = x',
                     'monkeypatch.setenv("HOME", x)', 'env.update(HOME=x)',
                     'env.update(HOME=x)  # USERPROFILE, home_env()',
                     'env = {k: v for k, v in e.items() if k not in ("HOME", "USERPROFILE")}; env["HOME"] = x',
                     'env = dict(os.environ, HOME=x); env.pop("USERPROFILE"); del env["USERPROFILE"]'):
            with self.subTest(line):
                self.assertTrue(home_only(line))
        for line in ('env = dict(os.environ, HOME=x, USERPROFILE=x)', 'env = dict(os.environ, **home_env(x))',
                     'env = {"HOME": x, "USERPROFILE": x}', 'env["HOME"] = x; env["USERPROFILE"] = x',
                     'm.setenv("HOME", x); m.setenv("USERPROFILE", x)', 'env["HOME"] = x; env.update(user_home.home_env(x))',
                     'HOME = Path.home()', '# HOME only'):
            with self.subTest(line):
                self.assertFalse(home_only(line))


# Test files that move the home of their own program, and how to run one empty test of each.
ONE_EMPTY_TEST = ("import {0} as m\nfor n in [n for n in vars(m) if n.startswith('test_')]: delattr(m, n)\n"
                  "m.test_one = lambda repo: None\ndef go(): assert m.main() == 0\n")
MOVES_ITS_OWN = {
    "skills/done-harness/scripts/test_donectl_verify.py": ONE_EMPTY_TEST.format("test_donectl_verify"),
    "skills/done-harness/scripts/test_donectl_recipe_pins.py": ONE_EMPTY_TEST.format("test_donectl_recipe_pins"),
    "skills/skill-selector/install/test_install_skill_usage.py":
        "import unittest, test_install_skill_usage as m\n"
        "class One(m.Fixture):\n    def test_one(self): pass\n"
        "def go():\n    r = unittest.TestResult(); One('test_one').run(r); assert r.wasSuccessful() and r.testsRun == 1\n",
}
# Moves it before its first import, and is a program of its own that ends there: nothing to put back.
NEVER_PUTS_BACK = {"hooks/phone/test_state_file.py"}


def moves_its_own(source: str) -> bool:
    return any(isinstance(node, ast.Call) and ast.unparse(node.func) == "os.environ.update"
               and any("home_env(" in ast.unparse(a) for a in node.args) for node in ast.walk(ast.parse(source)))


class ATestPutsTheHomeBackAsItWas(unittest.TestCase):
    """mock.patch.dict(os.environ) puts every name back, set or not. Saving and restoring by hand
    forgot the name that was not set, in three files (review of 83f804aa)."""

    def test_a_name_that_was_not_set_is_not_set_afterwards(self):
        for path, body in MOVES_ITS_OWN.items():
            with self.subTest(path), tempfile.TemporaryDirectory() as raw:
                code = (f"import os, sys; sys.path.insert(0, {str((REPO / path).parent)!r})\n{body}"
                        "os.environ.pop('USERPROFILE'); before = dict(os.environ)\ngo()\n"
                        "now = dict(os.environ); print([(n, before.get(n), now.get(n)) for n in ('HOME', 'USERPROFILE')])\n"
                        "assert now == before, 'NOT PUT BACK'")
                env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HOMEDRIVE=raw[:2], HOMEPATH=raw[2:],
                           **user_home.home_env(raw))
                done = subprocess.run([sys.executable, "-c", code], env=env, stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, timeout=120)
                self.assertEqual(done.returncode, 0, done.stdout[-700:] + done.stderr[-700:])

    def test_every_test_file_that_moves_its_own_home_is_in_that_test(self):
        tests = {f: (REPO / f).read_text(encoding="utf-8", errors="replace") for f in tracked()
                 if is_test(f) and not f.startswith("hooks/lib/test_user_home")}
        moves = {f for f, text in tests.items() if moves_its_own(text)}
        self.assertEqual(moves - set(MOVES_ITS_OWN), NEVER_PUTS_BACK, "use mock.patch.dict(os.environ)")
        self.assertEqual([f for f, text in tests.items() if 'home_env("")' in text], [],
                         "saved and restored by hand: use mock.patch.dict(os.environ)")


if __name__ == "__main__":
    unittest.main()
