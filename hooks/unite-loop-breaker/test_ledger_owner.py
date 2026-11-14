"""The loop-breaker CLI never chooses which ledger to write (14/11/2026, UNI-2711).

The harness gives hooks CLAUDE_PLUGIN_DATA; a shell does not. Four times the CLI chose the
ledger for itself and chose wrong, one kind of defect each time:
  1. ~/.claude/state (08/09/2026: 0 entries while the hooks held 325);
  2. the first sorted ~/.claude/plugins/data/unite-loop-breaker* folder, on the PC the dead
     `-inline` one, which collected 127 hypotheses the Stop hook never read;
  3. a pointer file the hooks wrote, followed even when stale (review of dad16c56);
  4. that pointer checked against hook heartbeats, followed when both writes failed (review
     of faa2a09e).
So the CLI no longer chooses. Without CLAUDE_PLUGIN_DATA, hypothesis / resolve / assign append
one entry to a fixed inbox file and touch no ledger. Every hook run, which always knows its own
ledger, applies each inbox entry to that ledger exactly once. A CLI that cannot write the inbox
says so and exits 1. `report` without the variable lists every ledger; it picks none.

Every case runs guard.py as a process with HOME pointed at a temporary folder, so no real
ledger is read or written. UNITE_GUARD_PY selects another guard.py (positive_control.py).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD = Path(os.environ.get("UNITE_GUARD_PY") or HERE / "plugin" / "scripts" / "guard.py")
LEDGER = "unite-loop-ledger.json"
INBOX_REL = Path(".claude") / "state" / "unite-loop-breaker-inbox.jsonl"
CMD = "git push origin main"
CWD = "/work/repo"


class LedgerOwnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.data = self.home / ".claude" / "plugins" / "data"

    def tearDown(self):
        self.tmp.cleanup()

    # -- helpers ---------------------------------------------------------------------------
    def ledger(self, name: str) -> Path:
        folder = self.data / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / LEDGER).write_text(json.dumps({
            "attempts": {"k::cmd::unknown": {"repo": name, "cmd": "cmd", "norm": "cmd", "cls": "unknown",
                                             "fails": 2, "seq": 1, "first_ts": 1, "last_ts": 1, "resolved": None}},
            "hypotheses": [], "sessions": {}, "seq": 1}), encoding="utf-8")
        return folder

    def read(self, folder: Path) -> dict:
        return json.loads((folder / LEDGER).read_text(encoding="utf-8"))

    def hypotheses(self, folder: Path) -> list[str]:
        return [h["text"] for h in self.read(folder)["hypotheses"]]

    def snapshot(self, *folders: Path) -> dict:
        return {f: (f / LEDGER).read_bytes() for f in folders}

    def run_guard(self, *args: str, plugin_data: Path | None = None, payload: dict | None = None):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PLUGIN_DATA"}
        env["HOME"] = env["USERPROFILE"] = str(self.home)
        if plugin_data is not None:
            env["CLAUDE_PLUGIN_DATA"] = str(plugin_data)
        return subprocess.run([sys.executable, str(GUARD), *args], input=json.dumps(payload or {}),
                              env=env, capture_output=True, text=True, timeout=60)

    def hook(self, folder: Path, mode: str = "stop", **payload):
        payload.setdefault("session_id", "s")
        payload.setdefault("cwd", CWD)
        return self.run_guard(mode, plugin_data=folder, payload=payload)

    def inbox(self) -> Path:
        return self.home / INBOX_REL

    def plant(self, entries):
        """Write inbox lines directly: (id, ts, hypothesis text) each."""
        self.inbox().parent.mkdir(parents=True, exist_ok=True)
        with open(self.inbox(), "a", encoding="utf-8") as f:
            for eid, ts, text in entries:
                f.write(json.dumps({"id": eid, "ts": ts, "mode": "hypothesis", "argv": [text]}) + "\n")

    # -- cases -----------------------------------------------------------------------------
    def test_with_the_variable_the_cli_writes_that_ledger(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        proc = self.run_guard("hypothesis", "theory | test", plugin_data=live)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.hypotheses(live), ["theory | test"])
        self.assertIn(str(live), proc.stdout, "the CLI must say which ledger it wrote")

    def test_without_the_variable_every_write_mode_queues_and_touches_no_ledger(self):
        a = self.ledger("unite-loop-breaker-unite-group")
        b = self.ledger("unite-loop-breaker-inline")
        before = self.snapshot(a, b)
        for args in (("hypothesis", "theory | test"), ("resolve", "k::"), ("assign", "k::", "owner", "2099-01-01")):
            with self.subTest(args=args):
                proc = self.run_guard(*args)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("queued", proc.stdout)
        self.assertEqual(self.snapshot(a, b), before, "the CLI never writes a ledger it did not get told")
        self.assertFalse((self.home / ".claude" / "state" / LEDGER).exists())
        self.assertTrue(self.inbox().is_file(), "the CLI must queue its writes in the inbox")
        entries =[json.loads(x) for x in self.inbox().read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual([e["mode"] for e in entries], ["hypothesis", "resolve", "assign"])

    def test_a_hook_applies_each_queued_entry_to_its_own_ledger_exactly_once(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        self.run_guard("hypothesis", "theory | test")
        self.hook(live)
        self.hook(live)
        self.assertEqual(self.hypotheses(live), ["theory | test"])

    def test_two_ledgers_each_apply_the_entry_once(self):
        a = self.ledger("unite-loop-breaker-unite-group")
        b = self.ledger("unite-loop-breaker-inline")
        self.run_guard("hypothesis", "theory | test")
        for folder in (a, b, a, b):
            self.hook(folder)
        self.assertEqual(self.hypotheses(a), ["theory | test"])
        self.assertEqual(self.hypotheses(b), ["theory | test"])

    def test_queued_resolve_and_assign_reach_the_ledger(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        self.run_guard("assign", "k::", "owner", "2099-01-01")
        self.run_guard("resolve", "k::")
        self.hook(live)
        rec = self.read(live)["attempts"]["k::cmd::unknown"]
        self.assertEqual(rec.get("owner"), "owner")
        self.assertTrue(rec.get("resolved"))

    def test_the_documented_recovery_works_end_to_end(self):
        # The deny message tells an agent to run `guard.py hypothesis` from a shell. That must
        # unlock the next attempt in the ledger the hooks use, with no variable set.
        live = self.ledger("unite-loop-breaker-unite-group")
        self.ledger("unite-loop-breaker-inline")
        bash = {"tool_name": "Bash", "tool_input": {"command": CMD}}
        for _ in range(2):
            self.hook(live, "post-bash", hook_event_name="PostToolUseFailure",
                      tool_response="error: failed to push some refs", **bash)
        denied = self.hook(live, "pre-bash", **bash)
        self.assertIn('"deny"', denied.stdout, "precondition: the third identical attempt is denied")
        proc = self.run_guard("hypothesis", "remote rejects non-ff | fetch and compare")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        allowed = self.hook(live, "pre-bash", **bash)
        self.assertNotIn('"deny"', allowed.stdout, "the hypothesis must unlock one more attempt")

    def test_a_cli_that_cannot_write_the_inbox_exits_1_and_writes_nothing(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        before = self.snapshot(live)
        self.inbox().mkdir(parents=True)  # a folder where the inbox file should be: append fails
        for args in (("hypothesis", "theory | test"), ("resolve", "k::"), ("assign", "k::", "o", "2099-01-01")):
            with self.subTest(args=args):
                proc = self.run_guard(*args)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("not queued", proc.stderr)
        self.assertEqual(self.snapshot(live), before)

    # Review of ceae207c, kind "the CLI says a write worked but it did not land": every CLI
    # write is acknowledged only after it is read back the way the hooks read it.
    def test_a_partial_last_inbox_line_does_not_swallow_the_next_entry(self):
        # A crash left an unterminated line; the next append joined it into one unreadable line,
        # yet the CLI printed "queued".
        live = self.ledger("unite-loop-breaker-unite-group")
        self.inbox().parent.mkdir(parents=True)
        self.inbox().write_text('{"id": "partial"', encoding="utf-8")
        proc = self.run_guard("hypothesis", "theory | test")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.hook(live)
        self.assertEqual(self.hypotheses(live), ["theory | test"])

    def test_a_ledger_write_that_did_not_land_is_never_acknowledged(self):
        # save() swallowed the failed write and the CLI printed "logged".
        live = self.ledger("unite-loop-breaker-unite-group")
        before = self.snapshot(live)
        (live / (LEDGER + ".tmp")).mkdir()  # the temporary file cannot be created: the save fails
        proc = self.run_guard("hypothesis", "theory | test", plugin_data=live)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("did not land", proc.stderr)
        self.assertNotIn("logged", proc.stdout)
        self.assertEqual(self.snapshot(live), before)

    # Review of ceae207c, kind "the exactly-once memory forgets an entry the reader still
    # returns": both use one age rule, so neither can outlive the other.
    def test_every_live_entry_is_applied_once_however_many_there_are(self):
        # A 2,000-id cap forgot the oldest applied id while its entry was live: applied twice.
        live = self.ledger("unite-loop-breaker-unite-group")
        now = int(time.time())
        self.plant(("e%d" % i, now, "t%d | x" % i) for i in range(2050))
        self.hook(live)
        self.hook(live)
        self.assertEqual(len(self.hypotheses(live)), 2050)

    def test_an_applied_id_is_forgotten_only_with_its_entry(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        now = int(time.time())
        old = now - 15 * 86400  # past the inbox's 14-day window
        self.plant([("old", old, "old | x"), ("new", now, "new | x")])
        d = self.read(live)
        d["inbox_applied"] = {"old": old, "new": now}
        (live / LEDGER).write_text(json.dumps(d), encoding="utf-8")
        self.hook(live)
        applied = self.read(live)["inbox_applied"]
        self.assertNotIn("old", applied, "memory of an entry the reader ignores is dropped")
        self.assertIn("new", applied, "memory of a live entry is kept")
        self.assertEqual(self.hypotheses(live), [], "neither entry is applied again")

    def test_memory_in_an_earlier_form_is_kept_not_reset(self):
        # Review of 7eeb6b2f: a ledger whose applied ids were a list (the form ceae207c wrote)
        # was reset to empty, so a live entry was applied again and a third retry got through.
        live = self.ledger("unite-loop-breaker-unite-group")
        now = int(time.time())
        self.plant([("x", now, "theory | test")])
        d = self.read(live)
        d["hypotheses"] = [{"ts": now, "session": "s", "text": "theory | test", "seq": 1}]
        d["inbox_applied"] = ["x"]
        (live / LEDGER).write_text(json.dumps(d), encoding="utf-8")
        self.hook(live)
        self.hook(live)
        self.assertEqual(self.hypotheses(live), ["theory | test"])

    # Review of 7ad0b1f3, kind "a write counted as done when it was not", hook side: an entry
    # is marked applied only when it applied, or when its arguments can never apply.
    def test_an_entry_that_failed_on_a_damaged_ledger_lands_after_repair(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        self.assertEqual(self.run_guard("hypothesis", "valid | test").returncode, 0)
        d = self.read(live)
        d["seq"] = "corrupt"
        (live / LEDGER).write_text(json.dumps(d), encoding="utf-8")
        self.hook(live)
        self.assertEqual(self.hypotheses(live), [], "precondition: the damaged ledger refused it")
        d = self.read(live)
        d["seq"] = 1
        (live / LEDGER).write_text(json.dumps(d), encoding="utf-8")
        self.hook(live)
        self.hook(live)
        self.assertEqual(self.hypotheses(live), ["valid | test"])

    def test_an_entry_whose_arguments_can_never_apply_is_not_retried(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        self.inbox().parent.mkdir(parents=True)
        self.inbox().write_text(json.dumps({"id": "bad", "ts": int(time.time()), "mode": "assign",
                                            "argv": ["k::"]}) + "\n", encoding="utf-8")
        self.hook(live)
        self.assertIn("bad", self.read(live).get("inbox_applied", []))
        self.assertIsNone(self.read(live)["attempts"]["k::cmd::unknown"].get("owner"))

    # Review of 3ecf7a2b, same kind, at the process boundary: the hooks' fail-open net also
    # caught CLI errors, so a write on a damaged ledger exited 0 having written nothing.
    def test_a_cli_write_on_a_damaged_ledger_fails_loudly_and_changes_nothing(self):
        cases = (
            (("hypothesis", "theory | test"), {"hypotheses": "not a list"}),
            (("resolve", "k::"), {"attempts": {"k::cmd::unknown": "not a record"}}),
            (("assign", "k::", "owner", "2099-01-01"), {"attempts": {"k::cmd::unknown": "not a record"}}),
        )
        for args, damage in cases:
            with self.subTest(args=args):
                live = self.ledger("unite-loop-breaker-%s" % args[0])
                d = self.read(live)
                d.update(damage)
                (live / LEDGER).write_text(json.dumps(d), encoding="utf-8")
                before = self.snapshot(live)
                proc = self.run_guard(*args, plugin_data=live)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("failed", proc.stderr)
                self.assertNotIn("ledger:", proc.stdout)
                self.assertEqual(self.snapshot(live), before)

    def test_a_cli_write_never_replaces_an_unreadable_ledger(self):
        # load() reads an unreadable ledger as blank, which is right for a hook; a CLI write
        # on that blank would replace the real ledger.
        live = self.ledger("unite-loop-breaker-unite-group")
        (live / LEDGER).write_text("{not json", encoding="utf-8")
        proc = self.run_guard("hypothesis", "theory | test", plugin_data=live)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual((live / LEDGER).read_text(encoding="utf-8"), "{not json")

    # Review of be1d52db, kind "a writer replaces a ledger it could not read" (second instance:
    # the CLI case above was the first). save() is the only writer and refuses, whoever calls it.
    def test_a_hook_never_replaces_an_unreadable_ledger_and_applies_after_repair(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        good = (live / LEDGER).read_text(encoding="utf-8")
        broken = '{"attempts": {"important":'
        (live / LEDGER).write_text(broken, encoding="utf-8")
        self.assertEqual(self.run_guard("hypothesis", "theory | test").returncode, 0)
        bash = {"tool_name": "Bash", "tool_input": {"command": CMD}}
        for mode, extra in (("pre-bash", bash), ("stop", {}),
                            ("post-bash", dict(bash, hook_event_name="PostToolUseFailure",
                                               tool_response="error: failed to push some refs"))):
            with self.subTest(mode=mode):
                self.assertEqual(self.hook(live, mode, **extra).returncode, 0)
                self.assertEqual((live / LEDGER).read_text(encoding="utf-8"), broken)
        (live / LEDGER).write_text(good, encoding="utf-8")  # the repair
        self.hook(live)
        self.hook(live)
        self.assertEqual(self.hypotheses(live), ["theory | test"])

    def test_a_hook_on_a_damaged_ledger_never_blocks(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        (live / LEDGER).write_text("{not json", encoding="utf-8")
        self.assertEqual(self.hook(live).returncode, 0)

    def test_bad_arguments_are_refused_before_queuing(self):
        for args in (("hypothesis",), ("assign", "k::", "owner", "not-a-date"), ("assign", "k::")):
            with self.subTest(args=args):
                proc = self.run_guard(*args)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertFalse(self.inbox().exists())

    def test_report_without_the_variable_lists_every_ledger_and_writes_nothing(self):
        a = self.ledger("unite-loop-breaker-unite-group")
        b = self.ledger("unite-loop-breaker-inline")
        before = self.snapshot(a, b)
        proc = self.run_guard("report")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(str(a), proc.stdout)
        self.assertIn(str(b), proc.stdout)
        self.assertEqual(self.snapshot(a, b), before)

    def test_a_hook_with_an_unreadable_inbox_never_blocks(self):
        live = self.ledger("unite-loop-breaker-unite-group")
        self.inbox().parent.mkdir(parents=True)
        self.inbox().write_bytes(b"\xff\xfe not json\n{\"id\": 1}\n")
        proc = self.hook(live)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_hook_without_the_variable_never_blocks(self):
        self.ledger("unite-loop-breaker-unite-group")
        self.ledger("unite-loop-breaker-inline")
        proc = self.run_guard("stop", payload={"session_id": "s", "cwd": CWD})
        self.assertEqual(proc.returncode, 0, "a hook must never block on the guard's own bookkeeping")


if __name__ == "__main__":
    unittest.main()
