#!/usr/bin/env python3
"""The explore pack keeps scouting on Haiku and read-only.

Checks the shipped files, then proves each check can fail on a planted fault.
Plain unittest; exits 1 on any failure.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EXPLORE = ROOT / "agents" / "Explore.md"
SCOUT = ROOT / "agents" / "scout.md"
SKILL = ROOT / "skills" / "explore" / "SKILL.md"
WRITE_TOOLS = {"Agent", "Edit", "Write", "NotebookEdit"}


def frontmatter(text):
    """Flat `key: value` frontmatter between the first two --- lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("no frontmatter")
    end = lines.index("---", 1)
    out = {}
    for line in lines[1:end]:
        if not line.strip() or line.startswith((" ", "\t", "-")):
            raise ValueError(f"not a flat key: value line: {line!r}")
        key, sep, value = line.partition(":")
        if not sep:
            raise ValueError(f"no colon: {line!r}")
        if key.strip() in out:
            raise ValueError(f"duplicate key {key.strip()}")
        out[key.strip()] = value.strip()
    return out


def agent_problems(meta, name):
    found = []
    if meta.get("name") != name:
        found.append(f"name is {meta.get('name')!r}, want {name!r}")
    if meta.get("model") != "haiku":
        found.append(f"model is {meta.get('model')!r}, want 'haiku'")
    if "tools" in meta:
        found.append("has a tools allow-list; use disallowedTools so MCP research tools stay reachable")
    blocked = {t.strip() for t in meta.get("disallowedTools", "").split(",") if t.strip()}
    missing = WRITE_TOOLS - blocked
    if missing:
        found.append(f"write tools not blocked: {sorted(missing)}")
    if len(meta.get("description", "")) < 40:
        found.append("description too short to route on")
    return found


def skill_problems(meta):
    found = []
    want = {"name": "explore", "context": "fork", "agent": "scout", "model": "haiku"}
    for key, value in want.items():
        if meta.get(key) != value:
            found.append(f"{key} is {meta.get(key)!r}, want {value!r}")
    return found


class ShippedFiles(unittest.TestCase):
    def test_explore_overrides_builtin_on_haiku_read_only(self):
        self.assertEqual(agent_problems(frontmatter(EXPLORE.read_text()), "Explore"), [])

    def test_scout_on_haiku_read_only(self):
        self.assertEqual(agent_problems(frontmatter(SCOUT.read_text()), "scout"), [])

    def test_skill_forks_into_scout_on_haiku(self):
        self.assertEqual(skill_problems(frontmatter(SKILL.read_text())), [])

    def test_skill_passes_the_question_through(self):
        body = SKILL.read_text().split("---", 2)[2]
        self.assertIn("$ARGUMENTS", body)

    def test_forked_agent_exists(self):
        agent = frontmatter(SKILL.read_text())["agent"]
        self.assertTrue((ROOT / "agents" / f"{agent}.md").is_file())


GOOD_AGENT = """---
name: scout
description: Long-running low-cost scouting and research agent on Haiku for web work.
model: haiku
disallowedTools: Agent, Edit, Write, NotebookEdit, ExitPlanMode
---
body
"""


class ControlsCanFail(unittest.TestCase):
    def test_good_agent_passes(self):
        self.assertEqual(agent_problems(frontmatter(GOOD_AGENT), "scout"), [])

    def test_wrong_model_caught(self):
        bad = GOOD_AGENT.replace("model: haiku", "model: opus")
        self.assertTrue(agent_problems(frontmatter(bad), "scout"))

    def test_missing_model_caught(self):
        bad = GOOD_AGENT.replace("model: haiku\n", "")
        self.assertTrue(agent_problems(frontmatter(bad), "scout"))

    def test_write_tool_left_open_caught(self):
        bad = GOOD_AGENT.replace("Edit, Write, ", "")
        self.assertTrue(agent_problems(frontmatter(bad), "scout"))

    def test_tools_allow_list_caught(self):
        bad = GOOD_AGENT.replace("model: haiku", "model: haiku\ntools: Read, Grep")
        self.assertTrue(agent_problems(frontmatter(bad), "scout"))

    def test_wrong_name_caught(self):
        self.assertTrue(agent_problems(frontmatter(GOOD_AGENT), "Explore"))

    def test_skill_not_forked_caught(self):
        meta = {"name": "explore", "context": "inline", "agent": "scout", "model": "haiku"}
        self.assertTrue(skill_problems(meta))

    def test_list_style_frontmatter_rejected(self):
        with self.assertRaises(ValueError):
            frontmatter("---\nname: x\ntools:\n  - Read\n---\n")

    def test_duplicate_key_rejected(self):
        with self.assertRaises(ValueError):
            frontmatter("---\nmodel: haiku\nmodel: opus\n---\n")


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
