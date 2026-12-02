"""install-unite-loop-breaker.py on a Mac (UNI-3702).

The reviewed hooks.json names the Windows Python. On a Mac the installer writes that file with the
Mac's Python and nothing else changed, and refuses when that Python cannot start the scripts. Each
case uses the fake home of test_install.py: no real marketplace and no real ledger is touched.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

from test_install import PLUGIN, InstallerCase, inst

WINDOWS_PY = r"C:\Program Files\Python311\python.exe"
MAC_PY = "/usr/bin/python3"
REVIEWED_HOOKS = (PLUGIN / "hooks" / "hooks.json").read_bytes()


def hook_list(data: bytes) -> list:
    return [(event, hook) for event, groups in json.loads(data)["hooks"].items()
            for group in groups for hook in group["hooks"]]


def without_commands(data: bytes) -> list:
    return [(event, {k: v for k, v in hook.items() if k != "command"}) for event, hook in hook_list(data)]


class MacCase(InstallerCase):
    def installed(self):
        return self.market / "unite-loop-breaker"

    def mac(self, args=("--go-live",)):
        # The start check runs a real interpreter, so it is stood in for here; MacStartTests runs it.
        with mock.patch.object(inst, "start_problem", return_value=None, create=True):
            return self.run_installer(platform="darwin", args=args)

    def plugin_copy(self, rel: str, text: str):
        """A copy of the reviewed plugin with one file replaced, to plant a defect in."""
        src = self.home / "plugin-copy"
        shutil.copytree(PLUGIN, src)
        (src / rel).write_text(text, encoding="utf-8")
        return src


class MacInstallTests(MacCase):
    def test_installs_the_reviewed_files_with_only_the_python_changed(self):
        code, _, err = self.mac()
        self.assertEqual(code, 0, err)
        for rel in ("scripts/guard.py", "scripts/dod_gate.py", ".claude-plugin/plugin.json"):
            self.assertEqual((self.installed() / rel).read_bytes(), (PLUGIN / rel).read_bytes(), rel)
        written = (self.installed() / "hooks" / "hooks.json").read_bytes()
        self.assertEqual({hook["command"] for _, hook in hook_list(written)}, {MAC_PY})
        self.assertEqual(without_commands(written), without_commands(REVIEWED_HOOKS))
        self.assertEqual(written, REVIEWED_HOOKS.replace(json.dumps(WINDOWS_PY).encode("utf-8"),
                                                         json.dumps(MAC_PY).encode("utf-8")))

    def test_windows_still_gets_the_reviewed_bytes(self):
        code, _, err = self.run_installer(platform="win32")
        self.assertEqual(code, 0, err)
        self.assertEqual((self.installed() / "hooks" / "hooks.json").read_bytes(), REVIEWED_HOOKS)

    def test_a_windows_hooks_file_already_there_is_replaced(self):
        # Comparing the installed file with the checkout's would call this copy current.
        dest = self.installed() / "hooks" / "hooks.json"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(REVIEWED_HOOKS)
        code, _, err = self.mac()
        self.assertEqual(code, 0, err)
        self.assertEqual({hook["command"] for _, hook in hook_list(dest.read_bytes())}, {MAC_PY})

    def test_second_run_changes_nothing(self):
        self.mac()
        before = self.snapshot()
        code, out, _ = self.mac()
        self.assertEqual(code, 0)
        self.assertIn("0 file(s) written", out)
        code, out, _ = self.mac(args=())
        self.assertEqual(code, 0)
        self.assertIn("current", out)
        self.assertIn("NOT YET CONFIRMED ON A MAC", out, "a current folder does not show which copy runs")
        self.assertEqual(self.snapshot(), before)

    def test_windows_with_no_marketplace_list_still_fails(self):
        (self.home / ".claude" / "plugins" / "known_marketplaces.json").unlink()
        code, _, err = self.run_installer(platform="win32")
        self.assertEqual(code, 1, err)
        self.assertIn("cannot read", err)

    def test_preview_lists_the_changes_and_writes_nothing(self):
        before = self.snapshot()
        code, out, err = self.mac(args=())
        self.assertEqual(code, 3, err)
        self.assertIn("hooks.json", out)
        self.assertIn("guard.py", out)
        self.assertIn("--go-live", out)
        self.assertEqual(self.snapshot(), before, "a preview writes nothing")

    def test_go_live_does_not_claim_what_is_unconfirmed_on_a_mac(self):
        code, out, err = self.mac(args=())
        self.assertEqual(code, 3, err)
        self.assertIn("NOT YET CONFIRMED ON A MAC", out)
        code, out, err = self.mac()
        self.assertEqual(code, 0, err)
        self.assertIn("NOT YET CONFIRMED ON A MAC", out)
        self.assertIn("claude plugin update unite-loop-breaker@unite-group", out)
        self.assertNotIn("the app runs them from that folder", out)

    def test_windows_wording_carries_no_mac_caveat(self):
        for args in ((), ("--go-live",)):
            with self.subTest(args=args):
                _, out, _ = self.run_installer(platform="win32", args=args)
                self.assertNotIn("ON A MAC", out)

    def test_a_hook_that_names_another_python_is_refused(self):
        text = REVIEWED_HOOKS.decode("utf-8").replace(json.dumps(WINDOWS_PY), '"python"', 1)
        src = self.plugin_copy("hooks/hooks.json", text)
        for args in ((), ("--go-live",)):
            with self.subTest(args=args):
                before = self.snapshot()
                with mock.patch.object(inst, "SRC", str(src)):
                    code, _, err = self.mac(args=args)
                self.assertEqual(code, 1, err)
                self.assertIn("hooks.json", err)
                self.assertEqual(self.snapshot(), before, "a refusal writes nothing")

    def test_a_mac_without_the_marketplace_declines(self):
        # bootstrap.sh runs this on every Mac; one that never had the plugin is not a failed sync.
        known = self.home / ".claude" / "plugins" / "known_marketplaces.json"
        for name, text in (("no entry", "{}"), ("no file", None)):
            with self.subTest(name):
                if text is None:
                    known.unlink()
                else:
                    known.write_text(text, encoding="utf-8")
                before = self.snapshot()
                code, _, err = self.mac()
                self.assertEqual(code, 3, err)
                self.assertIn("not registered on this Mac", err)
                self.assertEqual(self.snapshot(), before)

    def test_a_mac_with_a_damaged_marketplace_list_fails(self):
        known = self.home / ".claude" / "plugins" / "known_marketplaces.json"
        for text in ("{not json", "[]"):
            with self.subTest(text=text):
                known.write_text(text, encoding="utf-8")
                before = self.snapshot()
                code, _, err = self.mac()
                self.assertEqual(code, 1, err)
                self.assertIn("known_marketplaces.json", err)
                self.assertEqual(self.snapshot(), before)


class MacStartTests(MacCase):
    """The real start check: hooks that cannot start mean no guard, and nothing would say so."""

    def start(self, python: str, src=PLUGIN, args=()):
        names = {"win32": WINDOWS_PY, "darwin": python}
        with mock.patch.object(inst, "PYTHON", names, create=True), mock.patch.object(inst, "SRC", str(src)):
            return self.run_installer(platform="darwin", args=args)

    def refused(self, python: str, src=PLUGIN):
        for args in ((), ("--go-live",)):
            with self.subTest(args=args):
                before = self.snapshot()
                code, _, err = self.start(python, src, args)
                self.assertEqual(code, 1, err)
                self.assertIn("cannot start", err)
                self.assertEqual(self.snapshot(), before, "a refusal writes nothing")
        return err

    def test_a_working_python_passes(self):
        code, out, err = self.start(sys.executable)
        self.assertEqual(code, 3, err)
        self.assertIn("--go-live", out)

    def test_a_python_that_is_not_there_is_refused(self):
        self.refused(str(self.home / "no-python"))

    def test_a_python_that_cannot_compile_a_script_is_refused(self):
        for rel in ("scripts/guard.py", "scripts/dod_gate.py"):
            with self.subTest(rel):
                shutil.rmtree(self.home / "plugin-copy", ignore_errors=True)
                err = self.refused(sys.executable, self.plugin_copy(rel, "def (:\n"))
                self.assertIn(os.path.basename(rel), err)


class InstalledHookTests(MacCase):
    """Every hook the Mac install wires is started exactly as the installed hooks.json says. On a Mac
    the interpreter is the real /usr/bin/python3 (3.9 on macOS today)."""

    def test_the_installed_hooks_deny_a_third_attempt(self):
        python = MAC_PY if sys.platform == "darwin" else sys.executable
        with mock.patch.object(inst, "PYTHON", {"win32": WINDOWS_PY, "darwin": python}, create=True):
            code, _, err = self.run_installer(platform="darwin")
        self.assertEqual(code, 0, err)
        root = self.installed()
        written = hook_list((root / "hooks" / "hooks.json").read_bytes())
        # Checked before any hook is started, so a wrong interpreter fails here and does not error.
        self.assertEqual({hook["command"] for _, hook in written}, {python})
        hooks = {}
        for event, hook in written:
            hooks.setdefault(event, hook)
        data, work = self.home / "data", self.home / "work"
        work.mkdir()
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), CLAUDE_PLUGIN_DATA=str(data))

        def run(event, **payload):
            hook = hooks[event]
            argv = [hook["command"]] + [a.replace("${CLAUDE_PLUGIN_ROOT}", str(root)) for a in hook["args"]]
            body = dict(payload, hook_event_name=event, session_id="s1", cwd=str(work))
            # A hang guard, not the hook's own time limit: a loaded machine is not a failed hook.
            return subprocess.run(argv, input=json.dumps(body), env=env, capture_output=True, text=True,
                                  timeout=120)

        push = {"command": "git push origin topic"}
        for _ in range(2):
            p = run("PostToolUseFailure", tool_input=push, error="fatal: the push was rejected")
            self.assertEqual(p.returncode, 0, p.stderr)
        ledger = json.loads((data / "unite-loop-ledger.json").read_text(encoding="utf-8"))
        self.assertEqual([r["fails"] for r in ledger["attempts"].values()], [2])
        denied = json.loads(run("PreToolUse", tool_input=push).stdout)
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("Open blockers", run("SessionStart").stdout)
        stop = run("Stop")
        self.assertEqual(stop.returncode, 2, stop.stderr)
        self.assertIn("Do not end here", stop.stderr)
        ran = run("PostToolUse", tool_input=push,
                  tool_response={"stdout": "", "stderr": "", "interrupted": False})
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(run("PreToolUse", tool_input=push).stdout, "", "success clears the blocker")
        self.assertEqual(run("TaskCompleted", task_subject="did some work").returncode, 2)
        self.assertEqual(run("TaskCompleted", task_subject="BLOCKED-ON-FOUNDER: which one?").returncode, 0)


if __name__ == "__main__":
    unittest.main()
