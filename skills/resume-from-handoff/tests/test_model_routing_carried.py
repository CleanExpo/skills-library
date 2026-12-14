#!/usr/bin/env python3
"""Handoffs carry the model routing rule (UNI-3982).

Founder, 14/12/2026, after a resumed session again did everything itself: "I dont know why
I need to contiually point this out ... start using OpenAI GPT6-3 Astra". The routing rule
lives in skills/context-cockpit/references/model-routing.md, but the handoff template did not
carry it and the resume skill never read it, so every resumed session started from Claude
alone. These tests hold both ends of the handoff to the rule:

- session-handoff's required output has a "Model routing" section (model, effort and a
  one-line reason per remaining task) and points at model-routing.md;
- resume-from-handoff's Phase 4 reads model-routing.md and launches the delegated work
  through `codex exec` on the model that model-routing.md names for hard implementation,
  before building anything itself, and keeps the two field lessons from the first run.

The model id is read from model-routing.md, never copied here, so a change of model there
fails these tests until both skills follow it. Plain unittest; exits 1 on any failure.
"""
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
ROUTING = REPO / "skills" / "context-cockpit" / "references" / "model-routing.md"
HANDOFF = REPO / "skills" / "session-handoff" / "SKILL.md"
RESUME = REPO / "skills" / "resume-from-handoff" / "SKILL.md"
ROUTING_REF = "skills/context-cockpit/references/model-routing.md"


def section(text: str, heading_prefix: str) -> str:
    """The body of the first '## ' heading starting with heading_prefix, up to the next '## '."""
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.startswith("## " + heading_prefix)), None)
    if start is None:
        return ""
    end = next((j for j in range(start + 1, len(lines)) if lines[j].startswith("## ")), len(lines))
    return "\n".join(lines[start + 1:end])


def hard_impl_model() -> str:
    """The Codex model that model-routing.md assigns to hard implementation."""
    m = re.search(r"\*\*Hard implementation: Codex `([^`]+)`, effort `([^`]+)`", ROUTING.read_text())
    if not m:
        raise AssertionError("model-routing.md no longer names a hard-implementation Codex model")
    return m.group(1)


class RoutingSourceExists(unittest.TestCase):
    def test_routing_reference_is_where_the_skills_point(self):
        self.assertTrue(ROUTING.is_file(), f"{ROUTING_REF} is missing")
        self.assertTrue(hard_impl_model())


class HandoffCarriesRouting(unittest.TestCase):
    def setUp(self):
        self.required = section(HANDOFF.read_text(), "Required output")

    def test_required_output_lists_a_model_routing_section(self):
        self.assertTrue(self.required, "session-handoff lost its 'Required output' section")
        items = re.findall(r"^\d+\.\s+\*{0,2}([^*\n(]+)", self.required, flags=re.M)
        self.assertTrue(any(i.strip().lower().startswith("model routing") for i in items),
                        f"no numbered 'Model routing' item in the required output: {items}")

    def test_section_names_model_effort_and_reason_per_task(self):
        body = self.required.lower()
        for word in ("model", "effort", "reason", "each remaining task"):
            self.assertIn(word, body, f"Model routing section does not ask for {word!r}")

    def test_section_points_at_the_routing_rule_and_its_model(self):
        self.assertIn(ROUTING_REF, self.required)
        self.assertIn(hard_impl_model(), self.required)

    def test_a_handoff_without_routing_fails_the_quality_check(self):
        self.assertRegex(self.required.lower(), r"no model routing section[^\n]*(incomplete|not complete)")


class ResumeLaunchesAstraFirst(unittest.TestCase):
    def setUp(self):
        self.text = RESUME.read_text()
        self.phase4 = section(self.text, "Phase 4")

    def test_phase4_reads_the_routing_rule(self):
        self.assertTrue(self.phase4, "resume-from-handoff lost its Phase 4 section")
        self.assertIn(ROUTING_REF, self.phase4)

    def test_phase4_launches_codex_on_the_routed_model(self):
        model = hard_impl_model()
        cmd = f"codex exec -m {model} -c model_reasoning_effort=high"
        self.assertIn(cmd, self.phase4)
        self.assertIn("-s workspace-write", self.phase4, "builds need workspace-write")
        self.assertIn("-s read-only", self.phase4, "reviews need read-only")

    def test_delegation_comes_before_building(self):
        p = self.phase4
        launch = p.find("codex exec")
        build = p.lower().find("first command to run")
        self.assertGreaterEqual(launch, 0)
        self.assertGreaterEqual(build, 0)
        self.assertLess(launch, build, "Phase 4 must delegate before it runs the first command")
        self.assertIn("before building anything itself", p.lower())

    def test_field_lessons_from_the_first_astra_run(self):
        lessons = section(self.text, "Field lessons").lower()
        self.assertIn("git index", lessons, "missing lesson: Astra cannot write a worktree's git index")
        self.assertIn("claude commits", lessons)
        self.assertIn("heredoc", lessons, "missing lesson: briefs go in a file, not a heredoc")
        self.assertIn("brief", lessons)


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=2).result
    sys.exit(0 if result.wasSuccessful() else 1)
