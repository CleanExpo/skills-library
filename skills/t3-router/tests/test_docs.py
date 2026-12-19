#!/usr/bin/env python3
"""The skill may name only what T3 Code v0.1.16 really has, and its thread ids must fit the board.
Run: python3 skills/t3-router/tests/test_docs.py

The lists are copied from pingdotgg/t3code at 64fe9a63cd58b36bf61ef950796c1a2f7fcfcbff:
apps/server/src/cli/thread.ts and apps/server/src/mcp/toolkits/*/tools.ts.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
OLD = SKILL.parent / "cloudroom-router"
DOC = (SKILL / "SKILL.md").read_text(encoding="utf-8")

THREAD_COMMANDS = {"list", "start", "send", "show", "configure"}
START_FLAGS = {"--title", "--generate-title", "--provider", "--model", "--option", "--worktree",
               "--branch", "--output-schema", "--wait", "--json"}
MCP_TOOLS = {"delegate_task", "orchestrator_capabilities", "task_status", "task_cancel", "schedule_task",
             "delete_scheduled_task", "request_secret", "t3_thread_list", "t3_thread_send",
             "t3_thread_interrupt", "t3_thread_organize"}


class Docs(unittest.TestCase):
    def test_only_real_thread_subcommands_are_named(self):
        named = set(re.findall(r"`t3 thread ([a-z]+)", DOC)) | set(re.findall(r"^t3 thread ([a-z]+)", DOC, re.M))
        self.assertTrue(named)
        self.assertLessEqual(named, THREAD_COMMANDS)

    def test_the_start_command_uses_only_real_flags(self):
        block = DOC[DOC.index("\nt3 thread start"):]
        flags = set(re.findall(r"--[a-z-]+", block[:block.index("```")]))
        self.assertTrue(flags)
        self.assertLessEqual(flags, START_FLAGS)

    def test_only_real_mcp_tools_are_named(self):
        named = set(re.findall(r"`((?:t3_|task_|[a-z]+_)[a-z_]+)`", DOC))
        self.assertTrue(named)
        self.assertLessEqual(named, MCP_TOOLS)

    def test_the_remote_route_carries_the_ticket_and_omits_isolation(self):
        # RemoteDelegation.ts sends only the task text, and refuses isolation "worktree".
        row = next(line for line in DOC.splitlines() if line.startswith("| **Another machine**"))
        self.assertIn("Omit `isolation`", row)
        self.assertNotIn('isolation: "worktree"', row)
        remote = DOC[DOC.index("**Another machine** sends only"):].split("\n\n")[0]
        for needed in ("`prd.md`", "`eval.md`", "pushed", "one ticket at a time"):
            self.assertIn(needed, remote)

    def test_fix_back_names_the_linked_machine_and_its_thread(self):
        # A remote delegate returns only taskId; task_status carries remoteChild. Without
        # environmentId, t3_thread_send acts on this host.
        review = DOC[DOC.index("## 3. Review and fix-back"):DOC.index("## 4.")]
        for needed in ("`remoteChild`", "`environmentId`", "`threadId`", "`task_status`"):
            self.assertIn(needed, review)

    def test_no_room_cli_command_is_given(self):
        self.assertNotRegex(DOC, r"room-cli (thread|loop|secret|mac)")

    def test_the_old_skill_points_here(self):
        old = (OLD / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("(../t3-router/SKILL.md)", old)
        self.assertIn("DEPRECATED", old.split("---")[1])

    def test_the_shared_board_accepts_a_t3_thread_id(self):
        worker = "thread:delegated-task:node%3Amcp%3Aabc:0"
        with tempfile.TemporaryDirectory() as d:
            t = Path(d) / "specs" / "tickets" / "001-a"
            t.mkdir(parents=True)
            (t / "prd.md").write_text("---\nmode: solo\nruns: alongside\n---\n# a\n", encoding="utf-8")
            (t / "eval.md").write_text("1. check\n", encoding="utf-8")
            (t / "APPROVED").write_text("", encoding="utf-8")
            p = subprocess.run([sys.executable, str(OLD / "scripts" / "board.py"), "--tickets", str(t.parent),
                                "set", "001", "doing", "--worker", worker], capture_output=True, text=True,
                               env=dict(os.environ, PYTHONUTF8="1"))
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn(f"worker={worker}", (t / "status").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
