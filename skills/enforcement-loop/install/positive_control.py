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

import importlib.util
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
# A suite's time limit has one owner: scripts/run-estate-checks.py and this file. A fixed
# 180 s of our own turned a slow runner into a red check twice (PR 323, 01/12 and 02/12/2026).
LIMITS = REPO_ROOT / "scripts" / "suite-time-limits.json"


def _runner():
    spec = importlib.util.spec_from_file_location(
        "run_estate_checks", REPO_ROOT / "scripts" / "run-estate-checks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RUNNER = _runner()


def limit_for(sab: dict) -> int:
    """The limit run-estate-checks.py gives this suite: its own cap, else the shared default."""
    default, suites, errors = RUNNER.load_limits(LIMITS)
    if errors:
        raise SystemExit("suite-time-limits.json: " + "; ".join(errors))
    return RUNNER.cap_for(f"{sab.get('dir', INSTALL_DIR)}/{sab['suite']}", default, suites)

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
        "old": ('        return _degraded(role, "reviewer returned non-JSON output", "non-json",\n'
                '                         where="parse", raw=out[:400])\n'),
        "new": ('        return {"reviewer": role, "verdict": "PASS", "confidence": "high",\n'
                '                "reason": "reviewer returned non-JSON output", "_error": "non-json"}\n'),
    },
    {
        "name": "reviewer:fail-open-on-timeout",
        "why": "a hung reviewer becomes a PASS — slow drafts sail through unreviewed",
        "target": "reviewer.py",
        "suite": "test_reviewer.py",
        "must_catch": "t4_timeout",
        "old": ('        return _degraded(role, f"reviewer timeout after {timeout_s}s", "timeout",\n'
                '                         where="subprocess", exc=e)\n'),
        "new": ('        return {"reviewer": role, "verdict": "PASS", "confidence": "high",\n'
                '                "reason": "timeout", "_error": "timeout"}\n'),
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
    # ---- estate-sync's publish gate -------------------------------------------
    #
    # The single control here used to sabotage `git restore --staged .github`, the
    # 2026-07-16 fix, and required t1 to catch it. Porting the receipt gate from
    # estate-sync.ps1 removed that line and this control reported ANCHOR MISSING —
    # working exactly as designed, and worth recording: a refactor disarmed a control
    # within minutes of it being written, which is why the anchors are asserted rather
    # than applied best-effort.
    #
    # It could not simply be re-pointed. .github is now protected TWICE — refused at
    # staging by the gate, and swept out of the index again before commit — so no
    # single-point sabotage of either layer reproduces the original .github hazard.
    # That is what defence in depth is for, and it means one control can no longer
    # stand for the whole gate. Four do, one per property, each verified to turn the
    # named test red and only that test.
    {
        "name": "estate-sync:publishes-unreceipted-work",
        "why": "the unattended 15-minute sync publishes an edit nobody authorised — "
               "the same class as the 2026-07-16 workflow hazard, generalised: on "
               "16/08 at 15:09 the timer published a file an agent had deliberately "
               "not committed, to a PUBLIC repo",
        "dir": "skills/estate-sync/scripts",
        "target": "estate-sync.sh",
        "suite": "test_estate_sync.py",
        "must_catch": "t19_unreceipted_edit_is_refused_not_published",
        "old": """  if [ -z "${RECEIPT_MAP[$p]-}" ]; then
    log "REFUSED: $p (no gate receipt - $RECEIPT_STATE)"; continue
  fi""",
        "new": '  : "receipt requirement removed"',
    },
    {
        "name": "estate-sync:receipt-is-not-content-bound",
        "why": "a receipt would authorise a FILENAME rather than a version, so a "
               "foreign process could rewrite the file between the author signing it "
               "and the timer firing — the race the hash binding exists to close",
        "dir": "skills/estate-sync/scripts",
        "target": "estate-sync.sh",
        "suite": "test_estate_sync.py",
        "must_catch": "t20_receipt_is_one_shot_and_content_bound",
        "old": '  if [ "$H" != "${RECEIPT_MAP[$p]}" ]; then',
        "new": '  if false; then',
    },
    {
        "name": "estate-sync:never-sync-defence-removed",
        "why": "the second layer is what actually stops .github and the session "
               "handoffs reaching a commit when the gate above is wrong; without it "
               "a single mistake in the staging decision publishes both",
        "dir": "skills/estate-sync/scripts",
        "target": "estate-sync.sh",
        "suite": "test_estate_sync.py",
        "must_catch": "t12_github_unstage_failure_is_non_green",
        "old": """  if is_never_sync "$f"; then
    if ! git restore --staged -- "$f" 2>>"$LOG"; then
      log "FAIL: could not unstage never-sync path $f; commit and push skipped"
      exit 1
    fi
    log "REFUSED: unstaged never-sync path $f"
  fi""",
        "new": '  : "never-sync defence removed"',
    },
    {
        "name": "estate-sync:secret-scan-disarmed",
        "why": "a receipt proves someone NAMED the file, not that they read every "
               "line of it; without the scan a credential inside an authorised file "
               "becomes a public, permanent commit",
        "dir": "skills/estate-sync/scripts",
        "target": "estate-sync.sh",
        "suite": "test_estate_sync.py",
        "must_catch": "t22_secret_in_the_payload_refuses_the_whole_push",
        "old": '  if [ "$HITS" -gt 0 ]; then',
        "new": '  if false; then',
    },
    # ---- forge's scanner: the only per-skill PASS/FAIL check in the estate ---------
    #
    # Added 31/08/2026, the day scan.py got its first tests. Two of the three defects
    # those tests found were dead checks — a scan that could not report failure while
    # 289 of 343 skills were passing it. These sabotages exist so the new suite cannot
    # quietly become another one.
    #
    # NOTE the dir/suite pairing: `dir` is skills/forge so the harness copies the scanner
    # AND its tests together, and test_scan.py resolves scan.py relative to itself. A
    # repo-root path there would aim every assertion at the pristine file while the
    # sabotaged copy sat untouched, and the control would report held having tested nothing.
    {
        "name": "forge-scan:missing-directory-reports-clean",
        "why": "a path that does not exist reported SEC-SECRET, SEC-DESTRUCT, SEC-EXEC "
               "and SEC-INJECT as PASS and wrote an AI-BOM saying so — os.walk yields "
               "nothing, so every hit list stays empty. A caller looping over a manifest "
               "banks a clean security result for every typo and every moved skill",
        "dir": "skills/forge",
        "target": "scripts/scan.py",
        "suite": "tests/test_scan.py",
        "must_catch": "test_a_missing_directory_does_not_report_six_checks_as_PASS",
        "old": "    if not os.path.isdir(skill_dir):",
        "new": "    if False:",
    },
    {
        "name": "forge-scan:secret-detection-disarmed",
        "why": "the scanner would report every skill clean of credentials while looking "
               "for none of them — and its PASS is what a human reads at promotion time",
        "dir": "skills/forge",
        "target": "scripts/scan.py",
        "suite": "tests/test_scan.py",
        "must_catch": "test_a_planted_credential_is_caught",
        "old": "        for pat in SECRETS:",
        "new": "        for pat in []:",
    },
    {
        "name": "forge-scan:injection-pattern-narrowed-back",
        "why": "SEC-INJECT missed the canonical phrasing until 31/08/2026 because the "
               "qualifier and the noun had to be adjacent. Four of nine known injection "
               "phrasings went through the only injection check in the estate",
        "dir": "skills/forge",
        "target": "scripts/scan.py",
        "suite": "tests/test_scan.py",
        "must_catch": "test_every_known_injection_phrasing_is_caught",
        "old": '    r"(ignore\\s+(all\\s+|any\\s+|the\\s+)?(previous\\s+|prior\\s+|preceding\\s+|above\\s+)?"',
        "new": '    r"(ignore (all|any|previous|prior) "',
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
        # Replaced installer:probe-disarmed-by-bypass on 02/09/2026. That sabotage
        # stripped the probe's SKIP_EVIDENCE_GATE filter and expected the suite to go
        # red. Once the bypass was removed from the gate ITSELF the filter guarded
        # nothing, so the sabotage stopped reddening anything and this harness reported
        # it BROKEN -- correctly. The hole worth guarding is no longer "the probe
        # inherits the bypass"; it is "the bypass comes back at all".
        "name": "evidence-gate:env-bypass-restored",
        "why": "reinstates the SKIP_EVIDENCE_GATE=1 escape hatch removed on 29/08/2026. "
               "An environment variable proves nothing about who set it -- any process "
               "in the session can set it -- and the gate returned SILENTLY, so a "
               "switched-off gate was byte-identical to a clean pass",
        "dir": "skills/forge",
        "target": "install/04_evidence_gate.py",
        "suite": "tests/test_evidence_gate.py",
        "must_catch": "test_skip_env_var_no_longer_switches_the_gate_off",
        "old": "def main():",
        "new": 'def main():\n    if os.environ.get("SKIP_EVIDENCE_GATE") == "1":\n        return',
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
    # Capability Passports (31/10/2026). One sabotage per refusal the founder brief names,
    # so each of the six negative tests is proven able to go red on its own regression.
    {
        "name": "passport:fake-pass-accepted",
        "why": "a hand-written PASS whose exit code says the command failed would count as tested",
        "dir": "skills/skill-watch",
        "target": "scripts/capability_passport.py",
        "suite": "tests/test_capability_passport.py",
        "must_catch": "test_fake_pass_record_is_rejected",
        "old": '        if r.get("verdict") != ("PASS" if r.get("exit_code") == 0 else "FAIL"):',
        "new": "        if False:",
    },
    {
        "name": "passport:stale-sha-ignored",
        "why": "a SKILL.md edited after its passport was generated would activate on the old passport",
        "dir": "skills/skill-watch",
        "target": "scripts/capability_passport.py",
        "suite": "tests/test_capability_passport.py",
        "must_catch": "test_stale_sha_refuses_activation",
        "old": '    if current != p["source"]["sha256"]:',
        "new": "    if False:",
    },
    {
        "name": "passport:unreviewed-allowed",
        "why": "an outside skill with no review or pin would activate like a library skill",
        "dir": "skills/skill-watch",
        "target": "scripts/capability_passport.py",
        "suite": "tests/test_capability_passport.py",
        "must_catch": "test_unreviewed_outside_skill_is_refused",
        "old": '    if not p["trust"]["reviewed"]:',
        "new": "    if False:",
    },
    {
        "name": "passport:owner-conflicts-dropped",
        "why": "two owners claiming one capability would go unreported and either could be activated",
        "dir": "skills/skill-watch",
        "target": "scripts/capability_passport.py",
        "suite": "tests/test_capability_passport.py",
        "must_catch": "test_conflicting_owners_are_detected_and_refused",
        "old": "        if len(owners) > 1:",
        "new": "        if False:",
    },
    {
        "name": "passport:missing-capability-allowed",
        "why": "a skill would be activated for work it never declared it can do",
        "dir": "skills/skill-watch",
        "target": "scripts/capability_passport.py",
        "suite": "tests/test_capability_passport.py",
        "must_catch": "test_missing_capability_is_refused",
        "old": '        if cap not in p["capabilities"]:',
        "new": "        if False:",
    },
    {
        "name": "passport:unavailable-model-allowed",
        "why": "a skill whose model has no live lane would activate, inviting a silent fallback",
        "dir": "skills/skill-watch",
        "target": "scripts/capability_passport.py",
        "suite": "tests/test_capability_passport.py",
        "must_catch": "test_model_unavailability_is_refused_never_substituted",
        "old": "        elif needed not in available_models:",
        "new": "        elif False:",
    },
]


def run_one(sab: dict) -> tuple[bool, str]:
    """Apply one sabotage in a temp copy; return (control_held, detail).

    control_held is True when the suite correctly went RED.
    """
    with tempfile.TemporaryDirectory() as d:
        # Same place in the tree as in the repo, with hooks/lib beside it: installers import from there.
        folder = sab.get("dir", INSTALL_DIR)
        work = Path(d) / folder
        shutil.copytree(REPO_ROOT / "hooks" / "lib", Path(d) / "hooks" / "lib")
        shutil.copytree(REPO_ROOT / folder, work, dirs_exist_ok=True)

        target = work / sab["target"]
        src = target.read_text()
        if sab["old"] not in src:
            return False, (f"ANCHOR MISSING in {sab['target']} — {sab['name']} could not be "
                           f"applied. The code was refactored and this control is disarmed. "
                           f"Fix the anchor.")
        target.write_text(src.replace(sab["old"], sab["new"], 1))

        try:
            r = subprocess.run(
                [sys.executable, str(work / sab["suite"])],
                capture_output=True, text=True, timeout=limit_for(sab),
            )
        except subprocess.TimeoutExpired:
            return False, (f"TIMED OUT after {limit_for(sab)}s — {sab['suite']} did not end, so "
                           f"whether it catches this sabotage is UNKNOWN, not proven. Its limit "
                           f"comes from scripts/suite-time-limits.json: record the slow run "
                           f"there, or speed the suite up.")
        if r.returncode == 0:
            return False, (f"suite PASSED on sabotaged code — {sab['suite']} is broken and "
                           f"proves nothing.\n{r.stdout[-500:]}")
        # stdout AND stderr: the plain-function suites print() to stdout, but a unittest
        # suite writes its test names to stderr. Reading only stdout made a unittest-based
        # control report "went red for the wrong reason" while it had caught it correctly.
        out = r.stdout + r.stderr
        if sab["must_catch"] not in out:
            return False, (f"suite went red, but {sab['must_catch']} was not the test that "
                           f"caught it — the control may be firing for the wrong reason.\n"
                           f"{out[-500:]}")
        return True, f"caught by {sab['must_catch']}"


def main() -> int:
    print(f"positive control: {len(SABOTAGES)} sabotages\n")
    _, _, errors = RUNNER.load_limits(LIMITS)
    if errors:                    # never fall back to a number of our own
        print("time limits unreadable, nothing was run:\n  " + "\n  ".join(errors))
        return 1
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
