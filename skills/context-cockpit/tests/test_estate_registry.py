#!/usr/bin/env python3
"""Registry corrections of 20/12/2026 for skills/context-cockpit/references/estate-latest.json.

(1) gemini-4-carbon is the Gemini API flagship; gemini-4-argon is listed as Vertex-only.
(2) gpt-6-astra is a real, listed ID: no list in the registry may call it invalid.
(3) Claude: only Opus 4, Opus 4.1, Sonnet 4, Sonnet 4.5 and Claude 3.x are retired.

    python3 -m unittest discover -s skills/context-cockpit/tests -p test_estate_registry.py -v
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

REGISTRY = Path(__file__).resolve().parent.parent / "references" / "estate-latest.json"


def entries():
    return json.loads(REGISTRY.read_text(encoding="utf-8"))["entries"]


def by_tool(tool):
    hits = [e for e in entries() if e.get("tool") == tool]
    assert len(hits) == 1, (tool, hits)
    return hits[0]


class GeminiFlagship(unittest.TestCase):
    def test_carbon_is_the_gemini_api_flagship(self):
        e = by_tool("gemini-flagship")
        self.assertEqual(e["latest_version"], "gemini-4-carbon")
        self.assertEqual(e["role"], "frontier")

    def test_argon_is_listed_as_vertex_only(self):
        e = by_tool("gemini-vertex-flagship")
        self.assertEqual(e["latest_version"], "gemini-4-argon")
        self.assertEqual(e.get("surface"), "vertex")
        argon = [x for x in entries() if x.get("latest_version") == "gemini-4-argon"]
        self.assertEqual(len(argon), 1, argon)


class NoInvalidAstra(unittest.TestCase):
    def test_gpt_6_astra_is_not_in_any_invalid_or_retired_list(self):
        for e in entries():
            for key, val in e.items():
                if isinstance(val, list) and ("invalid" in key or "retired" in key):
                    self.assertNotIn("gpt-6-astra", val, (e.get("tool"), key))


class ClaudeRetired(unittest.TestCase):
    def test_retired_list_is_exactly_the_retired_models(self):
        e = by_tool("claude-retired")
        self.assertEqual(sorted(e["retired"]),
                         sorted(["claude-opus-4", "claude-opus-4-1", "claude-sonnet-4", "claude-sonnet-4-5"]))
        self.assertEqual(sorted(e["retired_prefixes"]), ["claude-3-", "claude-3."])

    def test_listed_claude_4_models_are_not_retired(self):
        e = by_tool("claude-retired")
        for mid in ["claude-sonnet-4-6", "claude-opus-4-5", "claude-opus-4-6",
                    "claude-opus-4-7", "claude-opus-4-8"]:
            self.assertNotIn(mid, e["retired"])
            self.assertFalse(any(mid.startswith(p) for p in e["retired_prefixes"]), mid)


if __name__ == "__main__":
    unittest.main()
