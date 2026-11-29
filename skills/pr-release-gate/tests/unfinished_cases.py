"""One case table for the unfinished-review rule (lessons K-E), run against BOTH validators:
pr_release_gate.check_review_checklist and independent_review._check_schema2_pass.

17/11/2026: a Codex review died mid-run and left a draft reviewer-report.json reading
verdict PASS with all eight checklist items N/A, "Review in progress". Both validators
accepted it, because N/A-with-a-reason was allowed on every item. The same shape was found
once before (a killed CARSI review run). Five items need only the diff. In 271 finished PASS
reports none answered the coverage ledger N/A and none answered more than one of those five
N/A; both drafts answered all five N/A. So a releasing verdict must answer the coverage
ledger, and may leave at most one other desk item N/A.
"""
from __future__ import annotations

CHANGED = ["one.py", "two.py"]
SHELL_ITEMS = ("mutation-control", "guard-falsification", "clean-environment-suite")
DESK_ITEMS = ("coverage-ledger", "plan-conformance", "weakened-checks", "blast-radius",
              "outbound-actions")
REFUSAL = "the review did not finish"


def _na(item_id: str) -> dict:
    return {"id": item_id, "verdict": "N/A", "evidence": "Review in progress.",
            "reason": "Pending independent inspection and runs."}


def _pass(item_id: str) -> dict:
    item = {"id": item_id, "verdict": "PASS", "evidence": f"discharged {item_id}"}
    if item_id == "mutation-control":
        item["mutants"] = [{"file": "one.py", "planted": "check() returns True",
                            "test_command": "python3 -m pytest -q", "exit_under_mutant": 1,
                            "exit_restored": 0}]
    return item


def checklist(na_ids=()) -> list[dict]:
    return [(_na if i in na_ids else _pass)(i) for i in sorted(DESK_ITEMS + SHELL_ITEMS)]


# (label, checklist, substring the refusal must contain; None = must be accepted)
def cases() -> list[tuple[str, list[dict], str | None]]:
    table = [
        ("every item PASS", checklist(), None),
        ("shell items N/A with a reason", checklist(SHELL_ITEMS), None),
        ("draft left by a dead run: every item N/A", checklist(DESK_ITEMS + SHELL_ITEMS),
         REFUSAL),
        ("coverage-ledger N/A", checklist(("coverage-ledger",)), "'coverage-ledger' is N/A"),
        ("two desk items N/A", checklist(("plan-conformance", "blast-radius")), REFUSAL),
        ("draft that answered only the coverage ledger",
         checklist(tuple(i for i in DESK_ITEMS if i != "coverage-ledger") + SHELL_ITEMS),
         REFUSAL),
    ]
    # Finished reviews do answer ONE desk item N/A with a specific reason (no plan supplied,
    # test-only diff, an intended outbound action): 8 of 271 finished PASS reports surveyed 17/11/2026.
    for item_id in DESK_ITEMS:
        if item_id != "coverage-ledger":
            table.append((f"one desk item N/A: {item_id}",
                          checklist((item_id,) + SHELL_ITEMS), None))
    return table


def review_with(items: list[dict], reviewer: str = "codex") -> dict:
    """A schema-2 PASS review whose only variable is the checklist."""
    return {"schema": 2, "reviewer_agent": reviewer, "verdict": "PASS",
            "blocking_findings": [], "checklist": items,
            "coverage": {"reviewed": list(CHANGED), "not_reviewed": []}}
