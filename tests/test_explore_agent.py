"""Guard for agents/Explore.md, the Haiku-pinned replacement for the built-in Explore agent.

Each rule here was measured (skills/explore/references/proof.md): a lower-case name does not
replace the built-in, and a deny-list of tools quadruples the scout's context.
"""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
WRITE_TOOLS = {"Edit", "Write", "NotebookEdit", "Agent"}


def frontmatter(text):
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("no frontmatter")
    fields = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return fields
        if ":" in line and not line.startswith((" ", "\t", "-")):
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    raise ValueError("frontmatter not closed")


def problems(text):
    """Return every reason this agent file would not be the cheap read-only scout."""
    try:
        fields = frontmatter(text)
    except ValueError as exc:
        return [str(exc)]
    found = []
    if fields.get("name") != "Explore":
        found.append("name must be exactly Explore (case-sensitive)")
    if fields.get("model") != "haiku":
        found.append("model must be the haiku alias, not a pinned id or another tier")
    if "tools" not in fields or not fields["tools"]:
        found.append("tools must be an explicit allow-list")
    else:
        tools = {t.strip() for t in fields["tools"].split(",")}
        if tools & WRITE_TOOLS:
            found.append("allow-list holds a write or dispatch tool: %s" % sorted(tools & WRITE_TOOLS))
        if any(t.startswith("mcp__") or t == "*" for t in tools):
            found.append("allow-list must not load connected-service tools")
    if "disallowedTools" in fields:
        found.append("use the tools allow-list, not disallowedTools")
    if fields.get("omitClaudeMd") != "true":
        found.append("omitClaudeMd must be true")
    if not fields.get("description"):
        found.append("description is required")
    return found


GOOD = (ROOT / "agents" / "Explore.md").read_text(encoding="utf-8")


class ExploreAgent(unittest.TestCase):
    def test_shipped_file_passes(self):
        self.assertEqual(problems(GOOD), [])

    def test_file_name_matches_agent_name(self):
        names = [p.name for p in (ROOT / "agents").iterdir() if p.name.lower() == "explore.md"]
        self.assertEqual(names, ["Explore.md"])

    def test_each_rule_can_fail(self):
        planted = {
            "name: Explore": "name: explore",
            "model: haiku": "model: opus",
            "tools: Read, Grep, Glob, Bash, WebFetch, WebSearch": "tools: Read, Grep, Edit",
            "omitClaudeMd: true": "omitClaudeMd: false",
        }
        for good, bad in planted.items():
            with self.subTest(bad=bad):
                self.assertIn(good, GOOD)
                self.assertNotEqual(problems(GOOD.replace(good, bad, 1)), [])
        deny = GOOD.replace("tools: Read, Grep, Glob, Bash, WebFetch, WebSearch", "disallowedTools: Edit, Write", 1)
        self.assertNotEqual(problems(deny), [])
        wide = GOOD.replace("WebSearch", "WebSearch, mcp__linear__list_issues", 1)
        self.assertNotEqual(problems(wide), [])

    def test_skill_and_index_point_at_it(self):
        skill = (ROOT / "skills" / "explore" / "SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(frontmatter(skill).get("name"), "explore")
        self.assertIn("agents/Explore.md", skill)
        self.assertIn("`explore`", (ROOT / "skills" / "index.md").read_text(encoding="utf-8"))

    def test_no_skill_forks_into_the_scout(self):
        """A fork into Explore gets the scout's prompt and tools; planning and review must not."""
        offenders = []
        for skill in sorted((ROOT / "skills").glob("*/SKILL.md")):
            try:
                fields = frontmatter(skill.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if fields.get("agent") == "Explore":
                offenders.append(skill.parent.name)
        self.assertEqual(offenders, [])
        for name, agent in (("plan", "planner"), ("review", "reviewer")):
            fields = frontmatter((ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8"))
            self.assertEqual((fields.get("agent"), fields.get("model")), (agent, "opus"))
            self.assertTrue((ROOT / "agents" / (agent + ".md")).is_file())


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False).result.wasSuccessful() else 1)
