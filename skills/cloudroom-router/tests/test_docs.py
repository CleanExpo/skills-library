#!/usr/bin/env python3
"""The prose is instructions to agents, so the rules it states must agree with each other.
Run: python3 skills/cloudroom-router/tests/test_docs.py

Each check below is a rule the review found stated two ways, or missing, in these files.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
DOC = (SKILL / "SKILL.md").read_text()
BRIEF = (SKILL / "references" / "worker-brief.md").read_text()
FORMAT = (SKILL / "references" / "ticket-format.md").read_text()
TEMPLATE = BRIEF[BRIEF.index("```text"):BRIEF.index("```", BRIEF.index("```text") + 7)]   # what a worker actually receives

TEAM_RULE = ("mode solo: no child threads. mode team: only its own Cloudroom child threads "
             "(`room-cli thread spawn --parent-self`), never harness subagents.")


class Docs(unittest.TestCase):
    def test_one_rule_for_worker_child_threads_in_both_files(self):
        self.assertIn(TEAM_RULE, DOC)
        self.assertIn(TEAM_RULE, TEMPLATE)
        self.assertNotIn("Do not start other threads or agents", BRIEF)
        self.assertNotIn("Starts other threads", DOC)

    def test_every_loop_delete_carries_yes(self):
        found = [ln for ln in (DOC + FORMAT + BRIEF).splitlines() if "loop delete" in ln]
        self.assertTrue(found, "no loop delete command is documented")
        for ln in found:
            self.assertIn("--yes", ln)

    def test_spawn_command_pins_the_ticket_snapshot_commit(self):
        spawn = DOC[DOC.index("room-cli thread spawn --parent-self --project"):]
        spawn = spawn[:spawn.index("--json")]
        self.assertIn("--base-branch <snapshot commit SHA>", spawn)
        self.assertIn("git commit", DOC)
        self.assertIn("pushed first", DOC)

    def test_worker_brief_gives_the_absolute_ticket_path_as_fallback(self):
        self.assertIn("<ABSOLUTE TICKET FOLDER>", TEMPLATE)
        self.assertIn("--base-branch", BRIEF)

    def test_watchdog_loop_is_a_script_loop_with_no_agent_flags(self):
        cmd = DOC[DOC.index("room-cli loop create --project"):]
        cmd = cmd[:cmd.index("```")]
        self.assertIn("--script-file", cmd)
        self.assertIn("ROUTER_NOTIFY", cmd)
        for agent_flag in ("--prompt", "--provider", "--model", "--target-thread"):
            self.assertNotIn(agent_flag, cmd, "agent flags and script flags cannot be mixed in one loop")

    def test_router_never_passes_the_human_flag(self):
        self.assertIn("never passes", DOC)
        self.assertEqual(len(re.findall(r"b set \S+ \S+[^`\n]*--human-approved", DOC)), 1)

    def test_skill_is_short_enough_to_be_read(self):
        self.assertLess(len(DOC.splitlines()), 200)


if __name__ == "__main__":
    unittest.main(verbosity=1)
