#!/usr/bin/env python3
"""Positive control for the enforcement-loop test suites.

WHY. A test suite that cannot fail is not a gate — it is a green light wired to
nothing. Per the estate doctrine: "a null result is not evidence until you have
proven your check can return non-null; 0 findings from a broken query looks
exactly like 0 findings from a clean system."

So: deliberately sabotage the code under test, and REQUIRE the suite to go red.
If a sabotaged build passes, the suite is broken and every green it ever emitted
was worthless. That is the failure this file exists to catch.

Each sabotage below is a real regression someone could plausibly ship, paired
with the test that must catch it. Anchors are asserted present before patching,
so a refactor that moves the code fails loudly here rather than silently
disarming the control.

This lives in Python, not in workflow YAML, on purpose: the sabotages embed
multi-line source with significant leading whitespace, which a YAML block scalar
mangles (it terminated the string and broke the workflow — 2026-07-16).

Usage:  python3 positive_control.py          # run every sabotage
Stdlib only, no pytest.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).parent
# skills/enforcement-loop/install/ -> repo root. Sabotages address code by
# repo-relative dir so this harness can guard any suite in the estate, not just
# the one it happens to live next to.
REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALL_DIR = "skills/enforcement-loop/install"

SABOTAGES = [
    {
        "name": "installer:clobber",
        "why": "installer overwrites an existing hook — would destroy the canonical "
               "machine's battle-tested loop on next bootstrap",
        "target": "install-enforcement-loop.py",
        "suite": "test_install_enforcement_loop.py",
        "must_catch": "t3_copy_if_absent",
        "old": "if os.path.exists(dst):",
        "new": "if False:",
    },
    {
        "name": "installer:unwired",
        "why": "hooks copied but never registered — a fresh machine looks installed "
               "but no gate ever fires",
        "target": "install-enforcement-loop.py",
        "suite": "test_install_enforcement_loop.py",
        "must_catch": "t1_fresh_install",
        "old": '    ("Stop", "hooks/Stop/03_quality_gate.py"),\n',
        "new": "",
    },
    {
        "name": "reviewer:fail-open-on-garbage",
        "why": "model returns garbage and the reviewer silently APPROVES — the "
               "controller goes unchecked while appearing supervised",
        "target": "reviewer.py",
        "suite": "test_reviewer.py",
        "must_catch": "t1_non_json_output",
        "old": '"reason": "reviewer returned non-JSON output",\n                "_error": "non-json"',
        "new": '"reason": "reviewer returned non-JSON output", "verdict": "PASS",\n                "_error": "non-json"',
    },
    {
        "name": "reviewer:fail-open-on-timeout",
        "why": "a hung reviewer becomes a PASS — slow drafts sail through unreviewed",
        "target": "reviewer.py",
        "suite": "test_reviewer.py",
        "must_catch": "t4_timeout",
        "old": '"reason": f"reviewer timeout after {timeout_s}s", "_error": "timeout"',
        "new": '"reason": f"timeout", "verdict": "PASS", "_error": "timeout"',
    },
    {
        "name": "reviewer:always-no",
        "why": "reviewer can never approve anything. Every fail-closed test would "
               "pass VACUOUSLY against this; only the positive control catches it",
        "target": "reviewer.py",
        "suite": "test_reviewer.py",
        "must_catch": "t7_valid_pass_passes",
        "old": "def review(role: str, draft: str, timeout_s: int = 60) -> dict:\n",
        "new": ("def review(role: str, draft: str, timeout_s: int = 60) -> dict:\n"
                '    return {"reviewer": role, "verdict": "NO", "confidence": "low",\n'
                '            "reason": "sabotage"}\n'),
    },
    {
        # Reverts the 2026-07-16 fix. Proves the estate-sync suite actually
        # catches the ORIGINAL hazard rather than merely agreeing with the patch:
        # the 15-min timer auto-pushing a half-written workflow, which then
        # EXECUTES on main.
        "name": "estate-sync:auto-pushes-workflows",
        "why": "the unattended 15-minute sync commits a mid-edit workflow to main, "
               "where it runs — nobody decided it was ready",
        "dir": "skills/estate-sync/scripts",
        "target": "estate-sync.sh",
        "suite": "test_estate_sync.py",
        "must_catch": "t1_workflow_edit_is_not_auto_pushed",
        "old": 'if ! git diff --cached --quiet -- .github 2>/dev/null; then',
        "new": 'if false; then',
    },
    # ── forge evidence gate ────────────────────────────────────────────────
    # Added 29/08/2026 when skills/forge/install came under this workflow. The
    # gate had three fail-open paths that returned SILENTLY, so a turn it never
    # scanned read as a turn it approved — the same class this whole harness
    # exists for, one layer down. `dir` is skills/forge because the suite lives
    # in tests/ and the code in install/; the suite is deliberately relocatable
    # so it survives being copied out of the repo like this.
    {
        "name": "evidence-gate:never-blocks",
        "why": "the gate approves every completion claim, including one backed by zero "
               "tool calls — the control is dead and every green it emits is worthless",
        "dir": "skills/forge",
        "target": "install/04_evidence_gate.py",
        "suite": "tests/test_evidence_gate.py",
        "must_catch": "test_blocks_completion_claim_with_zero_tool_use",
        "old": "if CLAIM.search(final_text) and not RETRACTION.search(final_text):",
        "new": "if False:",
    },
    {
        "name": "evidence-gate:silent-fail-open",
        "why": "reverts the 29/08/2026 fix: an absent transcript returns silently, so a "
               "gate that could not run is byte-identical to one that passed",
        "dir": "skills/forge",
        "target": "install/04_evidence_gate.py",
        "suite": "tests/test_evidence_gate.py",
        "must_catch": "test_absent_transcript_path_announces",
        "old": '        reason = "transcript_path absent from payload" if not path else "transcript file does not exist"',
        "new": '        return\n        reason = "transcript_path absent from payload" if not path else "transcript file does not exist"',
    },
    {
        "name": "installer:probe-disarmed-by-bypass",
        "why": "the import probe inherits SKIP_EVIDENCE_GATE, so the gate returns before "
               "it runs and a broken reporter registers as healthy",
        "dir": "skills/forge",
        "target": "install/install-evidence-gate.py",
        "suite": "tests/test_evidence_gate.py",
        "must_catch": "test_probe_is_not_disarmed_by_the_gates_own_bypass",
        "old": 'env = {k: v for k, v in os.environ.items() if k != "SKIP_EVIDENCE_GATE"}',
        "new": "env = dict(os.environ)",
    },
    {
        "name": "installer:clobbers-on-failed-upgrade",
        "why": "the candidate is copied over the live gate BEFORE it is probed, so a "
               "failed upgrade leaves the broken hook installed and registered",
        "dir": "skills/forge",
        "target": "install/install-evidence-gate.py",
        "suite": "tests/test_evidence_gate.py",
        "must_catch": "test_failed_upgrade_does_not_clobber_a_working_gate",
        "old": "        reason = probe(stage_gate)",
        "new": "        atomic_install(stage_gate, DST)\n        reason = probe(stage_gate)",
    },
]


def run_one(sab: dict) -> tuple[bool, str]:
    """Apply one sabotage in a temp copy; return (control_held, detail).

    control_held is True when the suite correctly went RED.
    """
    with tempfile.TemporaryDirectory() as d:
        work = Path(d) / "work"
        shutil.copytree(REPO_ROOT / sab.get("dir", INSTALL_DIR), work)

        target = work / sab["target"]
        src = target.read_text()
        if sab["old"] not in src:
            return False, (f"ANCHOR MISSING in {sab['target']} — {sab['name']} could not be "
                           f"applied. The code was refactored and this control is disarmed. "
                           f"Fix the anchor.")
        target.write_text(src.replace(sab["old"], sab["new"], 1))

        r = subprocess.run(
            [sys.executable, str(work / sab["suite"])],
            capture_output=True, text=True, timeout=180,
        )
        if r.returncode == 0:
            return False, (f"suite PASSED on sabotaged code — {sab['suite']} is broken and "
                           f"proves nothing.\n{r.stdout[-500:]}")
        if sab["must_catch"] not in r.stdout:
            return False, (f"suite went red, but {sab['must_catch']} was not the test that "
                           f"caught it — the control may be firing for the wrong reason.\n"
                           f"{r.stdout[-500:]}")
        return True, f"caught by {sab['must_catch']}"


def main() -> int:
    print(f"positive control: {len(SABOTAGES)} sabotages\n")
    failures = []
    for sab in SABOTAGES:
        held, detail = run_one(sab)
        if held:
            print(f"OK    {sab['name']}\n        {detail}")
        else:
            print(f"BROKEN {sab['name']}\n        why it matters: {sab['why']}\n        {detail}")
            failures.append(sab["name"])
    print(f"\n{len(SABOTAGES) - len(failures)}/{len(SABOTAGES)} controls held")
    if failures:
        print("\nA broken positive control means the test suite's greens are worthless.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
