"""One case table for the mutation-control rule (RA-7876), run against BOTH validators:
pr_release_gate.check_review_checklist and independent_review._check_schema2_pass.

Two hand-written suites drift exactly the way two copies of the rule do. Each bad case
changes one thing in a known-good record, and names the field the refusal must name, so a
case cannot pass because some other check fired first.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SCHEMA_DOC = Path(__file__).resolve().parents[1] / "references" / "reviewer-report-schema.md"

CHANGED = ["one.py", "two.py"]
SHELL_LANE = "codex"

GOOD = {
    "file": "one.py",
    "planted": "check() returns True unconditionally",
    "test_command": "python3 -m pytest -q tests/test_one.py",
    "exit_under_mutant": 1,
    "exit_restored": 0,
}


def _with(**changes) -> dict:
    return {**GOOD, **changes}


def _without(field: str) -> dict:
    return {k: v for k, v in GOOD.items() if k != field}


def doc_example_entry() -> dict:
    """The mutation-control entry exactly as the schema doc shows it. Reviewers copy the
    doc (independent_review.py, above CHECKLIST_IDS), so a verbatim copy must be refused."""
    block = re.search(r"```json\n(.*?)\n```", SCHEMA_DOC.read_text(), re.S).group(1)
    example = json.loads(block)
    return next(e for e in example["checklist"] if e["id"] == "mutation-control")


# (label, mutation-control entry, reviewer_agent, substring the refusal must contain;
#  None = must be accepted)
def cases() -> list[tuple[str, dict, str, str | None]]:
    passing = {"id": "mutation-control", "verdict": "PASS", "evidence": "see mutants"}
    table = [
        ("well-formed record", {**passing, "mutants": [GOOD]}, SHELL_LANE, None),
        ("unknown keys are ignored", {**passing, "mutants": [_with(stdout_tail="1 failed")]},
         SHELL_LANE, None),
        ("N/A with a reason needs no record",
         {"id": "mutation-control", "verdict": "N/A", "evidence": "docs only",
          "reason": "no test claims to prevent anything here"}, SHELL_LANE, None),
        ("prose-only PASS", passing, SHELL_LANE, "no `mutants` record"),
        ("empty list", {**passing, "mutants": []}, SHELL_LANE, "no `mutants` record"),
        ("record is not an object", {**passing, "mutants": ["planted one"]}, SHELL_LANE,
         "mutants[0] is not an object"),
        ("bool under the mutant", {**passing, "mutants": [_with(exit_under_mutant=True)]},
         SHELL_LANE, "mutants[0].exit_under_mutant must be an integer"),
        ("bool after restore", {**passing, "mutants": [_with(exit_restored=False)]},
         SHELL_LANE, "mutants[0].exit_restored must be an integer"),
        ("string exit code", {**passing, "mutants": [_with(exit_under_mutant="1")]},
         SHELL_LANE, "mutants[0].exit_under_mutant must be an integer"),
        ("test passed under the mutant", {**passing, "mutants": [_with(exit_under_mutant=0)]},
         SHELL_LANE, "mutants[0].exit_under_mutant must be non-zero"),
        ("test failed after restore", {**passing, "mutants": [_with(exit_restored=1)]},
         SHELL_LANE, "mutants[0].exit_restored must be 0"),
        ("file outside the diff", {**passing, "mutants": [_with(file="elsewhere.py")]},
         SHELL_LANE, "mutants[0].file 'elsewhere.py' is not a file in this diff"),
        ("reasoning-only lane", {**passing, "mutants": [GOOD]}, "gemini/gemini-2.5-pro",
         "reasoning-only lane"),
        ("copied schema-doc example", doc_example_entry(), SHELL_LANE, "mutants[0]."),
    ]
    for field in GOOD:
        table.append((f"missing {field}", {**passing, "mutants": [_without(field)]},
                      SHELL_LANE, f"mutants[0].{field}"))
    return table


def review_with(entry: dict, reviewer: str, other_ids) -> dict:
    """A schema-2 PASS review whose only variable is the mutation-control entry."""
    checklist = [{"id": i, "verdict": "PASS", "evidence": f"discharged {i}"}
                 for i in sorted(other_ids) if i != "mutation-control"]
    return {"schema": 2, "reviewer_agent": reviewer, "verdict": "PASS",
            "blocking_findings": [], "checklist": [*checklist, entry],
            "coverage": {"reviewed": list(CHANGED), "not_reviewed": []}}
