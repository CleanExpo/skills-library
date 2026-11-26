#!/usr/bin/env python3
"""Run the fast static checks CI would run, BEFORE you commit or ask for review.

WHY (founder, 20/11/2026: "how does it even get to the reviews with these simple
mistakes?"). Every cheap check ran late, at review start or at receipt time, so a trivial
slip cost a whole round. Three in one day: a review brief every lane refused (zero
reviews from a sweep), a new test file missing from scripts/test-manifest.txt (found by
the CI mirror after the Codex review), and a skill reference file naming another
reference file (found at receipt). Each check below takes seconds.

ONE OWNER PER RULE. This script re-implements nothing. It reads the commands from
.github/workflows/estate-checks.yml, the same workflow the CI mirror replays, and runs the
fast static ones exactly as CI does; the brief check is independent_review.brief_problem,
the function the review lanes and discovery_sweep.py call. A fast check that has left the
workflow is reported (exit 2), never silently skipped.

    python3 scripts/preflight.py                  # static checks on this checkout
    python3 scripts/preflight.py --brief <path>   # ...and the review brief

Exit 0 PASS; 1 a check failed (the fixes are printed); 2 preflight could not run a check.
It checks the whole working tree, untracked files included, since the checks are
repo-wide and take seconds. It does not run the test suites; CI and the receipt do.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "estate-checks.yml"
GATE_SCRIPTS = ROOT / "skills" / "pr-release-gate" / "scripts"
STEP_TIMEOUT_S = 60  # each runs in under 3 s today; hitting this is a fault to diagnose

# The fast static checks, by the script the workflow runs. Extra arguments narrow a step
# to its static half: run-estate-checks.py --list checks manifest coverage only.
FAST = {
    "scripts/run-estate-checks.py": ["--list"],
    "scripts/check-skill-best-practices.py": [],
    "scripts/check-skill-refs.py": [],
    "scripts/check-skill-fork.py": [],
    "scripts/check-skill-listing.py": [],
}
# Plain fixes for the findings whose script output names the rule but not the remedy.
FIXES = {
    "nested-reference": "a reference file names another reference file; link it directly "
                        "from SKILL.md, or fold its content into the file that names it",
    "long-ref-no-toc": "a reference file over 100 lines needs a '## Contents' list at the top",
    "body-over-500": "SKILL.md body is over 500 lines; move detail into references/",
    "MANIFEST COVERAGE FAILED": "add `run <path>` (or `skip <path>  # <why>`) to "
                                "scripts/test-manifest.txt for each suite named above",
}
_STEP = re.compile(r"^python3 (scripts/[\w.-]+\.py)$")


def workflow_commands() -> tuple[dict[str, str], str | None]:
    """{script: step name} for every single-command `python3 scripts/x.py` step."""
    try:
        import yaml
        wf = yaml.safe_load(WORKFLOW.read_text())
    except Exception as exc:  # missing PyYAML, unreadable or invalid workflow
        return {}, f"cannot read {WORKFLOW.relative_to(ROOT)}: {exc}"
    found = {}
    for job in (wf.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            m = _STEP.match(str(step.get("run", "")).strip())
            if m:
                found[m.group(1)] = step.get("name", m.group(1))
    return found, None


def fixes_for(output: str) -> list[str]:
    return [f"FIX: {fix}" for marker, fix in FIXES.items() if marker in output]


def run_check(script: str, extra: list[str]) -> tuple[bool | None, str, float]:
    started = time.monotonic()
    try:
        p = subprocess.run([sys.executable, str(ROOT / script), *extra], cwd=ROOT,
                           capture_output=True, text=True, timeout=STEP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return None, f"timed out after {STEP_TIMEOUT_S}s", time.monotonic() - started
    return p.returncode == 0, (p.stdout + p.stderr).strip(), time.monotonic() - started


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--brief", help="review brief to validate as the review lanes will")
    args = ap.parse_args(argv)

    failed, unrunnable = [], []
    if args.brief:
        sys.path.insert(0, str(GATE_SCRIPTS))
        import independent_review
        problem = independent_review.brief_problem(args.brief)
        print(f"{'FAIL' if problem else 'PASS'}  review brief {args.brief}")
        if problem:
            failed.append(("review brief", problem))

    commands, err = workflow_commands()
    if err:
        print(f"CANNOT RUN  {err}")
        return 2
    for script, extra in FAST.items():
        if script not in commands:
            unrunnable.append(f"{script}: estate-checks.yml no longer runs it as "
                              f"`python3 {script}`; update FAST in scripts/preflight.py")
            continue
        ok, out, secs = run_check(script, extra)
        label = " ".join([script, *extra])
        if ok is None:
            print(f"CANNOT RUN  {label}  ({out})")
            unrunnable.append(f"{label}: {out}")
        else:
            print(f"{'PASS' if ok else 'FAIL'}  {label}  ({secs:.1f}s)")
            if not ok:
                failed.append((label, out))

    for label, out in failed:
        print(f"\n--- {label} ---")
        tail = out.splitlines()[-30:]
        print("\n".join(tail))
        for fix in fixes_for(out):
            print(fix)
    for item in unrunnable:
        print(f"\nCANNOT RUN: {item}")
    if unrunnable:
        print("\nPREFLIGHT INCOMPLETE: a check did not run. That is not a pass.")
        return 2
    if failed:
        print(f"\nPREFLIGHT FAILED: {len(failed)} check(s). Fix the above before committing "
              "or requesting review.")
        return 1
    print("\nPREFLIGHT PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
