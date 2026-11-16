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
# One owner for what each agent may hold. An allow-list, never a block list:
# a block list leaves every other tool open, including connected MCP tools
# that send mail or post messages (review finding, round 1).
READ_ONLY = {"Read", "Grep", "Glob", "Bash"}
WEB_READ = {"WebSearch", "WebFetch", "mcp__claude_ai_Exa__web_search_exa",
            "mcp__claude_ai_Exa__web_fetch_exa"}
ALLOWED = {"Explore": READ_ONLY, "scout": READ_ONLY | WEB_READ}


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
    if "disallowedTools" in meta:
        found.append("uses a block list; give a tools allow-list instead")
    tools = {t.strip() for t in meta.get("tools", "").split(",") if t.strip()}
    if not tools:
        found.append("no tools allow-list, so every tool is open")
    extra = tools - ALLOWED.get(name, set())
    if extra:
        found.append(f"tools outside the read-only allow-list: {sorted(extra)}")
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
tools: Read, Grep, Bash, WebSearch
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

    def test_write_tool_in_allow_list_caught(self):
        bad = GOOD_AGENT.replace("tools: Read,", "tools: Edit, Read,")
        self.assertTrue(agent_problems(frontmatter(bad), "scout"))

    def test_sending_mcp_tool_caught(self):
        bad = GOOD_AGENT.replace("WebSearch", "WebSearch, mcp__claude_ai_Gmail__create_draft")
        self.assertTrue(agent_problems(frontmatter(bad), "scout"))

    def test_missing_allow_list_caught(self):
        bad = GOOD_AGENT.replace("tools: Read, Grep, Bash, WebSearch\n", "")
        self.assertTrue(agent_problems(frontmatter(bad), "scout"))

    def test_block_list_caught(self):
        bad = GOOD_AGENT.replace("tools: Read, Grep, Bash, WebSearch", "disallowedTools: Edit, Write")
        self.assertTrue(agent_problems(frontmatter(bad), "scout"))

    def test_explore_may_not_hold_web_tools(self):
        explore = GOOD_AGENT.replace("name: scout", "name: Explore")
        self.assertTrue(agent_problems(frontmatter(explore), "Explore"))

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
