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
# Every code term of the skill, in order, one per line. A pattern can only miss a spelling it did not foresee;
# this list misses none. Changed a term on purpose? Check it against T3 Code, then edit its line here too.
TERMS = (Path(__file__).resolve().parent / "code-terms.txt").read_text(encoding="utf-8").splitlines()

THREAD_FLAGS = {
    "list": {"--project", "--json"},
    "start": {"--title", "--generate-title", "--provider", "--model", "--option", "--worktree", "--branch",
              "--output-schema", "--wait", "--json"},
    "send": {"--output-schema", "--wait", "--json"},
    "show": {"--messages", "--json"},
    "configure": {"--provider", "--model", "--option", "--json"},
}
MCP_TOOLS = {"delegate_task", "orchestrator_capabilities", "task_status", "task_cancel", "schedule_task",
             "delete_scheduled_task", "request_secret", "t3_thread_list", "t3_thread_send",
             "t3_thread_interrupt", "t3_thread_organize"}

# The rules a wrong word would break, held whole: RemoteDelegation.ts sends only the task text and refuses
# isolation "worktree"; without environmentId, t3_thread_send acts on this host. Change one here and there.
RULES = [
    "| **Another machine** | The ticket needs that machine | `delegate_task` with `target.environmentId`, after the "
    "human links it (Settings, Environments). Omit `isolation`: `worktree` is refused there. Put the ticket in "
    "`task` (below). |",
    "**Another machine** sends only the task text: no commits, files or ticket folder. The worker runs in that "
    "machine's own checkout of the project, not a worktree, so send one ticket at a time to each machine. Paste the "
    "full `prd.md` and `eval.md` into `task` and replace the brief's paths to the router's checkout, which do not "
    "exist there. Name a base commit that is already pushed, and have the worker fetch it, stop and report BLOCKED "
    "if the checkout has uncommitted changes, then start a new branch from that commit. Keep `taskId`, and record "
    "the `threadId` in `remoteChild` (from `task_status`) as the ticket's worker.",
    "A linked worker needs both ids: `delegate_task` returned only `taskId`, so read `remoteChild` from `task_status` "
    "and pass its `environmentId` and `threadId` to `t3_thread_send`. Without `environmentId` the message goes to "
    "this host. `t3 thread send` is for local workers only.",
    "One board, one service. The Cloudroom watchdog reports a worker it cannot see as `ORPHAN`, and its router then "
    "starts a second one. Finish or block every Cloudroom ticket and delete that board's loop before the first T3 "
    "Code worker.",
]


def code_terms(doc: str) -> list[str]:
    """Each fenced line and each backticked span, in the order they appear, with single spaces."""
    found = re.findall(r"^```[^\n]*\n(.*?)^```|(`+)(.+?)\2", doc, re.S | re.M)
    out = [line for fence, _, span in found for line in (fence.splitlines() if fence else [span])]
    return [" ".join(t.split()) for t in out if t.strip()]


def problems(doc: str) -> list[str]:
    """What the skill says that T3 Code v0.1.16 does not have, or a rule that no longer reads as agreed."""
    out = [] if code_terms(doc) == TERMS else ["the code terms are not the checked list"]
    fences = re.findall(r"^```bash\n(.*?)^```", doc, re.S | re.M)
    prose = re.sub(r"^```.*?^```", "", doc, flags=re.S | re.M)
    spans = re.findall(r"`([^`]+)`", prose)
    lines = [line for f in fences for line in f.replace("\\\n", " ").splitlines()]
    seen = set()
    for command in (c for c in spans + lines if c.split()[:1] == ["t3"]):
        words = command.split()
        if words[1:2] == ["thread"]:
            sub = words[2] if len(words) > 2 else None
            if sub is None:
                continue                                       # the CLI named as a whole
            seen.add(sub)
            if sub not in THREAD_FLAGS:
                out.append(f"no such thread command: {command}")
                continue
            out += [f"no such flag: {w} in {command}" for w in words[3:]
                    if w.startswith("--") and w not in THREAD_FLAGS[sub]]
        elif words not in (["t3"], ["t3", "status"], ["t3", "--help"]):
            out.append(f"not a checked command: {command}")
    if not {"list", "start", "send", "show"} <= seen:
        out.append(f"the reader found only {sorted(seen)}")    # an empty read must not look clean
    known = set().union(*THREAD_FLAGS.values())
    out += [f"no such flag: {s}" for s in spans if s.startswith("--") and s.split()[0] not in known]
    tools = {s for s in spans if re.fullmatch(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+", s)}
    out += [f"no such tool: {t}" for t in sorted(tools - MCP_TOOLS)]
    if not tools:
        out.append("no tool name was read")
    out += [f"room-cli command: {s}" for s in spans + lines if "room-cli" in s and s != "room-cli"]
    flat = " ".join(doc.split())
    for rule in RULES:
        if flat.count(rule) != 1:
            out.append(f"rule changed: {rule[:60]}")
        flat = flat.replace(rule, "")
    if flat.count("isolation") != 1:                           # the local Delegate row, nowhere else
        out.append("isolation is mentioned outside the two route rows")
    return out


class Docs(unittest.TestCase):
    def test_the_skill_names_only_what_exists_and_keeps_its_rules(self):
        self.assertEqual(problems(DOC), [])

    def test_each_wrong_edit_is_caught(self):
        for old, new in (
            ("Paste the full", "Provide paths to"),
            ("its `environmentId` and", "only"), ("Put the ticket in `task` (below).", "Set isolation: worktree."),
            ("## 3. Review", "Set isolation: worktree on a linked machine.\n\n## 3. Review"),
            ("t3 thread list --project .", "t3 thread list-all --project ."),
            ("--worktree <commit>", "--worktree2 <commit>"),
            ("use `--wait` or", "use `--bogus` or"), ("`t3_thread_list`", "`t3_thread_list2`"),
            ("reads `room-cli` output", "reads `room-cli project list` output"), ("t3 --help", "t3 threads"),
            ("Finish or block every Cloudroom ticket", "Leave the Cloudroom tickets"),
            ("`t3_thread_interrupt`", "`t3_thread-interrupt`"), ("--model <model slug>", "-model <model slug>"),
            ('`isolation: "worktree"`', '`isolation: "wrong"`'), ("`t3_thread_interrupt`", "t3_thread_interrupt"),
        ):
            with self.subTest(new=new):
                self.assertIn(old, DOC)
                self.assertNotEqual(problems(DOC.replace(old, new)), [])

    def test_the_old_skill_points_here(self):
        old = (OLD / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("(../t3-router/SKILL.md)", old)
        self.assertIn("DEPRECATED", old.split("---")[1])

    def test_the_shared_board_accepts_a_t3_thread_id(self):
        worker = "thread:delegated-task:node%3Amcp%3Aabc.1:0"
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
