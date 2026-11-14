"""The loop-breaker CLI must use the ledger its hooks use, or refuse (14/11/2026).

The harness gives hooks CLAUDE_PLUGIN_DATA; a shell does not. The CLI used to guess:
first ~/.claude/state (September: 0 entries while the hooks held 325), then the first
sorted ~/.claude/plugins/data/unite-loop-breaker* folder holding a ledger. On the PC that
picked `-inline`, dead since 14/10/2026, which collected 127 hypotheses the Stop hook
never read. Two instances of one kind: the CLI guesses where the hooks keep the ledger.

The design now: hooks record the folder they use in one pointer file; the CLI reads it.
With no pointer and more than one candidate the CLI refuses and names them.

A third instance (review of dad16c56): a pointer naming a folder that still exists but
is stale, for example because the hook could not rewrite it. So the pointer is a claim,
not an answer: every hook run also leaves a heartbeat in its own folder, and the CLI
accepts the pointer only when no other candidate has a newer heartbeat. Otherwise it
refuses.

Every case runs guard.py as a process with HOME pointed at a temporary folder, so no real
ledger is read or written. UNITE_GUARD_PY selects another guard.py (positive_control.py).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD = Path(os.environ.get("UNITE_GUARD_PY") or HERE / "plugin" / "scripts" / "guard.py")
LEDGER = "unite-loop-ledger.json"
POINTER_REL = Path(".claude") / "state" / "unite-loop-breaker-ledger.path"
HEARTBEAT = "hook-heartbeat"


class LedgerOwnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.data = self.home / ".claude" / "plugins" / "data"

    def tearDown(self):
        self.tmp.cleanup()

    # -- helpers ---------------------------------------------------------------------------
    def ledger(self, name: str, hypotheses: int = 0) -> Path:
        folder = self.data / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / LEDGER).write_text(json.dumps({
            "attempts": {"k::cmd::unknown": {"repo": name, "cmd": "cmd", "cls": "unknown", "fails": 2,
                                             "seq": 1, "first_ts": 1, "last_ts": 1, "resolved": None}},
            "hypotheses": [{"ts": 1, "seq": i + 1, "text": f"h{i}"} for i in range(hypotheses)],
            "sessions": {}, "seq": 1}), encoding="utf-8")
        return folder

    def hypotheses(self, folder: Path) -> list[str]:
        return [h["text"] for h in json.loads((folder / LEDGER).read_text(encoding="utf-8"))["hypotheses"]]

    def run_guard(self, *args: str, plugin_data: Path | None = None, stdin: str = ""):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PLUGIN_DATA"}
        env["HOME"] = env["USERPROFILE"] = str(self.home)
        if plugin_data is not None:
            env["CLAUDE_PLUGIN_DATA"] = str(plugin_data)
        return subprocess.run([sys.executable, str(GUARD), *args], input=stdin, env=env,
                              capture_output=True, text=True, timeout=60)

    def pointer(self) -> Path:
        return self.home / POINTER_REL

    # -- cases -----------------------------------------------------------------------------
    def test_variable_wins_and_a_hook_run_records_it(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        self.ledger("unite-loop-breaker-inline")
        proc = self.run_guard("stop", plugin_data=live, stdin=json.dumps({"session_id": "s", "cwd": "/x"}))
        self.assertNotEqual(proc.returncode, 1, proc.stderr)
        self.assertTrue(self.pointer().is_file(), "a hook run must record the ledger folder it used")
        self.assertEqual(Path(self.pointer().read_text(encoding="utf-8").strip()), live)

    def test_cli_follows_the_pointer(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        dead = self.ledger("unite-loop-breaker-inline")
        self.run_guard("stop", plugin_data=live, stdin=json.dumps({"session_id": "s", "cwd": "/x"}))
        proc = self.run_guard("hypothesis", "theory | test")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.hypotheses(live), ["theory | test"])
        self.assertEqual(self.hypotheses(dead), [])
        self.assertIn(str(live), proc.stdout, "the CLI must say which ledger it wrote")

    def test_two_candidates_and_no_pointer_refuses_every_cli_mode(self):
        a = self.ledger("unite-loop-breaker-unite-group")
        b = self.ledger("unite-loop-breaker-inline")
        before = {p: (p / LEDGER).read_bytes() for p in (a, b)}
        for args in (("hypothesis", "theory | test"), ("resolve", "k::"), ("report",),
                     ("assign", "k::", "owner", "2099-01-01")):
            with self.subTest(args=args):
                proc = self.run_guard(*args)
                out = proc.stdout + proc.stderr
                self.assertEqual(proc.returncode, 1, out)
                self.assertIn("unite-loop-breaker-unite-group", out)
                self.assertIn("unite-loop-breaker-inline", out)
                self.assertIn("CLAUDE_PLUGIN_DATA", out)
        self.assertEqual({p: (p / LEDGER).read_bytes() for p in (a, b)}, before, "a refusal writes nothing")
        self.assertFalse((self.home / ".claude" / "state" / LEDGER).exists())

    def test_one_candidate_is_used(self):
        only = self.ledger("unite-loop-breaker-unite-group")
        proc = self.run_guard("hypothesis", "theory | test")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.hypotheses(only), ["theory | test"])

    def test_pointer_to_a_missing_folder_is_not_trusted(self):
        self.ledger("unite-loop-breaker-unite-group")
        self.ledger("unite-loop-breaker-inline")
        self.pointer().parent.mkdir(parents=True, exist_ok=True)
        self.pointer().write_text(str(self.data / "gone"), encoding="utf-8")
        proc = self.run_guard("report")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertFalse((self.data / "gone").exists(), "a stale pointer must not create its folder")

    def test_a_hook_run_leaves_a_heartbeat_in_its_folder(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        self.run_guard("stop", plugin_data=live, stdin=json.dumps({"session_id": "s", "cwd": "/x"}))
        self.assertTrue((live / HEARTBEAT).is_file(), "the pointer is checked against this evidence")

    def assert_stale_pointer_refused(self, old: Path, live: Path):
        before = {p: (p / LEDGER).read_bytes() for p in (old, live)}
        for args in (("hypothesis", "theory | test"), ("resolve", "k::"), ("report",)):
            with self.subTest(args=args):
                proc = self.run_guard(*args)
                out = proc.stdout + proc.stderr
                self.assertEqual(proc.returncode, 1, out)
                self.assertIn(str(old), out)
                self.assertIn(str(live), out)
        self.assertEqual({p: (p / LEDGER).read_bytes() for p in (old, live)}, before, "a refusal writes nothing")

    def test_stale_pointer_to_an_existing_folder_refuses(self):
        # Third instance of the kind (review of dad16c56): a pointer that names a folder that
        # still exists, but is no longer the one the hooks use, sent CLI writes to it.
        old = self.ledger("unite-loop-breaker-inline")
        live = self.ledger("unite-loop-breaker-unite-group")
        stop = json.dumps({"session_id": "s", "cwd": "/x"})
        self.run_guard("stop", plugin_data=old, stdin=stop)
        self.run_guard("stop", plugin_data=live, stdin=stop)
        self.pointer().parent.mkdir(parents=True, exist_ok=True)
        self.pointer().write_text(str(old) + "\n", encoding="utf-8")  # the rewrite that failed
        self.assert_stale_pointer_refused(old, live)

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0,
                         "needs a non-root POSIX user so chmod can deny the pointer rewrite")
    def test_pointer_that_could_not_be_rewritten_refuses(self):
        old = self.ledger("unite-loop-breaker-inline")
        live = self.ledger("unite-loop-breaker-unite-group")
        stop = json.dumps({"session_id": "s", "cwd": "/x"})
        self.run_guard("stop", plugin_data=old, stdin=stop)
        self.assertTrue(self.pointer().is_file(), "a hook run must record the ledger folder it used")
        state = self.pointer().parent
        state.chmod(0o555)
        try:
            proc = self.run_guard("stop", plugin_data=live, stdin=stop)
            self.assertEqual(proc.returncode, 0, "a hook never fails because the pointer is read-only")
            self.assertEqual(Path(self.pointer().read_text(encoding="utf-8").strip()), old)
            self.assert_stale_pointer_refused(old, live)
        finally:
            state.chmod(0o755)

    def test_hook_without_the_variable_never_blocks(self):
        self.ledger("unite-loop-breaker-unite-group")
        self.ledger("unite-loop-breaker-inline")
        proc = self.run_guard("stop", stdin=json.dumps({"session_id": "s", "cwd": "/x"}))
        self.assertEqual(proc.returncode, 0, "a hook must never block on the guard's own ambiguity")


if __name__ == "__main__":
    unittest.main()
