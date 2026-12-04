"""clean_env.py: the clean-environment runner reviewers use on every OS (UNI-3754).

CATCHES: a poisoned caller variable reaching the suite; PATH/HOME/TERM missing; a Windows
child that cannot start because SYSTEMROOT was dropped; the child's exit code lost.
MISSES: whether Codex's sandbox allows python itself (proved by a live run, recorded on
UNI-3754). CLEAN_ENV_SCRIPT points the tests at a temp copy for the red control.
"""
from __future__ import annotations

import importlib.util
import json
import re
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(os.environ.get("CLEAN_ENV_SCRIPT") or ROOT / "scripts" / "clean_env.py")
spec = importlib.util.spec_from_file_location("clean_env_under_test", SCRIPT)
clean_env = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(clean_env)

DUMP = "import json,os;print(json.dumps(dict(os.environ)))"


def run_child(extra: dict) -> dict:
    """Run clean_env.py as a real process with a poisoned caller env; return the child's env."""
    caller = dict(os.environ, **extra)
    caller.pop("CLEAN_ENV_SCRIPT", None)
    out = subprocess.run([sys.executable, str(SCRIPT), "--", sys.executable, "-c", DUMP],
                         env=caller, capture_output=True, text=True, check=True).stdout
    return {k.upper(): v for k, v in json.loads(out).items()}


class CleanEnvTests(unittest.TestCase):
    def test_poisoned_variables_do_not_reach_the_child(self):
        child = run_child({"NODE_OPTIONS": "--require /tmp/evil.js",
                           "PYTHONPATH": "/tmp/evil", "FAKE_API_TOKEN": "not-a-real-token"})
        for k in ("NODE_OPTIONS", "PYTHONPATH", "FAKE_API_TOKEN"):
            self.assertNotIn(k, child, f"poisoned {k} reached the child")

    def test_path_home_and_term_reach_the_child(self):
        child = run_child({})
        self.assertIn("PATH", child)
        self.assertIn("HOME", child)
        self.assertEqual(child["TERM"], "dumb")

    def test_windows_keeps_only_the_start_up_keys(self):
        src = {"Path": "C:\\bin", "SystemRoot": "C:\\Windows", "USERPROFILE": "C:\\Users\\u",
               "TEMP": "C:\\t", "NODE_OPTIONS": "x", "GH_TOKEN": "y"}
        env = clean_env.minimal_env(src, windows=True)
        self.assertEqual(env["SYSTEMROOT"], "C:\\Windows")
        self.assertEqual(env["HOME"], "C:\\Users\\u")  # derived from USERPROFILE
        self.assertEqual(env["PATH"], "C:\\bin")
        self.assertNotIn("NODE_OPTIONS", env)
        self.assertNotIn("GH_TOKEN", env)
        # Fixed so Windows reads files as UTF-8, as Linux CI does; never the caller's value.
        self.assertEqual(env["PYTHONUTF8"], "1")
        self.assertEqual(clean_env.minimal_env({"PYTHONUTF8": "0"}, windows=True)["PYTHONUTF8"], "1")

    def test_posix_passes_only_path_home_term(self):
        env = clean_env.minimal_env({"PATH": "/bin", "HOME": "/h", "SYSTEMROOT": "x", "AWS_SECRET": "y"},
                                    windows=False)
        self.assertEqual(env, {"PATH": "/bin", "HOME": "/h", "TERM": "dumb"})

    def test_posix_lowercase_path_and_home_cannot_override(self):
        # Review of 33306991, P1: case-folding on POSIX let `path`/`home` win.
        env = clean_env.minimal_env({"PATH": "/trusted/bin", "HOME": "/home/reviewer",
                                     "path": "/untrusted/bin", "home": "/untrusted/home",
                                     "NODE_OPTIONS": "--bad"}, windows=False)
        self.assertEqual(env, {"PATH": "/trusted/bin", "HOME": "/home/reviewer", "TERM": "dumb"})

    def test_a_program_in_the_working_directory_never_runs(self):
        # Review of 33306991, P1: on Windows shutil.which searched cwd first, so a planted
        # python.cmd ran (exit 23). The planted file must never be chosen over the clean PATH.
        name = "python.cmd" if os.name == "nt" else "python3"
        body = "@exit /b 23\r\n" if os.name == "nt" else "#!/bin/sh\nexit 23\n"
        with tempfile.TemporaryDirectory() as d:
            planted = Path(d) / name
            planted.write_text(body, encoding="utf-8")
            planted.chmod(0o755)
            bare = "python" if os.name == "nt" else "python3"
            r = subprocess.run([sys.executable, str(SCRIPT), "--", bare, "-c", "print(42)"],
                               cwd=d, capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 23, "the program planted in the working directory ran")

    def test_no_relative_path_entry_is_searched(self):
        # Review of 9e33ee6e, P0: the old check probed "." from the repository folder, where
        # nothing was planted, so it passed even with the skip removed. Now the probe runs
        # FROM the planted folder, and a positive control proves the same probe finds the
        # planted file through an absolute entry: a None below can only mean "skipped".
        name = "python.cmd" if os.name == "nt" else "python3"
        bare = "python" if os.name == "nt" else "python3"
        env_ext = {"PATHEXT": ".CMD;.EXE"}
        with tempfile.TemporaryDirectory() as d:
            planted = Path(d) / name
            planted.write_text("@exit /b 23\r\n" if os.name == "nt" else "#!/bin/sh\nexit 23\n",
                               encoding="utf-8")
            planted.chmod(0o755)
            (Path(d) / "sub").mkdir()
            (Path(d) / "sub" / name).write_bytes(planted.read_bytes())
            (Path(d) / "sub" / name).chmod(0o755)
            old_cwd = os.getcwd()
            os.chdir(d)
            try:
                control = clean_env.find_on_path(bare, {"PATH": d, **env_ext})
                self.assertIsNotNone(control, "positive control: an absolute entry must find the planted file")
                for entry in ["", ".", "." + os.sep, "sub", "." + os.sep + "sub", '"."']:
                    with self.subTest(entry=entry):
                        self.assertIsNone(clean_env.find_on_path(bare, {"PATH": entry, **env_ext}),
                                          f"PATH entry {entry!r} was searched from the working directory")
            finally:
                os.chdir(old_cwd)

    @unittest.skipIf(os.name == "nt", "POSIX PATH semantics")
    def test_posix_path_entry_kept_exactly(self):
        # CodeRabbit on #355: a POSIX entry ending in a space was stripped, so the runner
        # searched a different directory. Windows-only quoting/padding cleanup stays.
        with tempfile.TemporaryDirectory() as base:
            spaced = Path(base) / "tools "
            plain = Path(base) / "tools"
            spaced.mkdir(); plain.mkdir()
            for d, code in ((spaced, 0), (plain, 23)):
                f = d / "probe-tool"
                f.write_text("#!/bin/sh" + chr(10) + f"exit {code}" + chr(10), encoding="utf-8"); f.chmod(0o755)
            found = clean_env.find_on_path("probe-tool", {"PATH": str(spaced)}, windows=False)
            self.assertEqual(found, str(spaced / "probe-tool"))

    # One owner for "how the wrapper is started": every documented invocation carries -I.
    # The same kind was found three times (reviewer-brief.md, bot_receipt.py, the usage text
    # in clean_env.py itself), so this checks the whole skills tree, not a file list.
    _INVOCATION = re.compile(r"\bpython3?(?:\.exe)?((?:\s+-[A-Za-z]+)*)\s+\S*clean_env\.py\b")

    def _missing_isolation(self, text):
        return [m.group(0) for m in self._INVOCATION.finditer(text) if "-I" not in m.group(1).split()]

    def test_every_documented_invocation_is_isolated(self):
        self.assertEqual(self._missing_isolation("run python3 clean_env.py -- x"), ["python3 clean_env.py"],
                         "control: the scan must report a planted invocation without -I")
        self.assertEqual(self._missing_isolation("run python3 -I clean_env.py -- x"), [])
        skills = ROOT.parent
        bad = []
        for p in skills.rglob("*"):
            if not p.is_file() or "tests" in p.parts or p.suffix not in {".md", ".py", ".sh", ".txt", ".json"}:
                continue
            for hit in self._missing_isolation(p.read_text(encoding="utf-8", errors="replace")):
                bad.append(f"{p.relative_to(skills)}: {hit}")
        self.assertEqual(bad, [], "documented clean_env invocations without python3 -I")

    @unittest.skipIf(os.name == "nt", "POSIX probe")
    def test_isolated_start_ignores_caller_pythonpath(self):
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "marker"
            (Path(d) / "subprocess.py").write_text(
                "open(" + repr(str(marker)) + ", 'w').close()" + chr(10) + "raise SystemExit(99)" + chr(10),
                encoding="utf-8")
            env = dict(os.environ, PYTHONPATH=d)
            subprocess.run([sys.executable, str(SCRIPT), "--", "true"], env=env, capture_output=True)
            self.assertTrue(marker.exists(), "control: without -I the planted module must load")
            marker.unlink()
            subprocess.run([sys.executable, "-I", str(SCRIPT), "--", "true"], env=env, capture_output=True)
            self.assertFalse(marker.exists(), "python3 -I still loaded a module from caller PYTHONPATH")

    def test_home_is_always_passed(self):
        # Discovery sweep of 9e33ee6e, P2: with no HOME (and no USERPROFILE) the child got
        # none, where `env -i HOME="$HOME"` passed an empty value.
        for windows in (True, False):
            with self.subTest(windows=windows):
                self.assertEqual(clean_env.minimal_env({"PATH": "/bin"}, windows=windows)["HOME"], "")
        both = clean_env.minimal_env({"PATH": "C:\\bin", "HOME": "C:\\h", "USERPROFILE": "C:\\u"}, windows=True)
        self.assertEqual(both["HOME"], "C:\\h")
        only_profile = clean_env.minimal_env({"PATH": "C:\\bin", "USERPROFILE": "C:\\u"}, windows=True)
        self.assertEqual(only_profile["HOME"], "C:\\u")

    def test_child_exit_code_is_returned(self):
        r = subprocess.run([sys.executable, str(SCRIPT), "--", sys.executable, "-c", "raise SystemExit(7)"])
        self.assertEqual(r.returncode, 7)

    def test_unknown_command_is_127_not_a_crash(self):
        r = subprocess.run([sys.executable, str(SCRIPT), "--", "no-such-command-uni3754"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 127)

    def test_every_gate_script_an_instruction_names_ships_in_this_skill(self):
        # Review of 61d170cb, P1: the brief told reviewers to run
        # ~/.claude/skills/pr-release-gate/scripts/clean_env.py, which an older installed copy
        # lacked. An instruction and the script it names must ship in the same tree, so they
        # can never be released or installed apart.
        import re
        sources = [ROOT / "references" / "reviewer-brief.md",
                   ROOT / "references" / "reviewer-report-schema.md",
                   ROOT / "scripts" / "bot_receipt.py",
                   ROOT / "scripts" / "pr_release_gate.py"]
        named = set()
        for f in sources:
            named |= set(re.findall(r"pr-release-gate/scripts/([A-Za-z0-9_]+\.py)",
                                    f.read_text(encoding="utf-8")))
        self.assertIn("clean_env.py", named, "the instructions no longer name clean_env.py")
        missing = sorted(n for n in named if not (ROOT / "scripts" / n).is_file())
        self.assertEqual(missing, [], f"instructions name scripts this skill does not ship: {missing}")

    def test_no_shell_is_used(self):
        src = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("shell=True", src)
        self.assertNotIn("os.system", src)


if __name__ == "__main__":
    unittest.main()
