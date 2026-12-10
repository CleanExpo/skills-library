"""OpenRouter appears in skills/ only where the founder allows it (UNI-3835, 10/12/2026).

The founder allows OpenRouter for two uses only: code-review corroboration with the two
named models at $5/day (pr-release-gate's `openrouter` lane), and CARSI course research at
$20/day. Binding text: skills/context-cockpit/references/founder-rule-background.md,
"Binding text of the 20/11/2026 rules". Every other route was removed in one sweep.

WHY AN ALLOW-LIST WITH EXACT COUNTS. UNI-3834's review rounds each found one more file that
still routed work to OpenRouter. Searching for "routes" by pattern cannot converge: a route
can be prose ("the default panel is OpenRouter models"), a script, or a config row. So this
test does not try to recognise a route. It lists every file in skills/ that may name
OpenRouter at all, says which approved use it serves (or that it routes nothing), and pins
how many lines name it. A new file that names OpenRouter fails. A new line in a listed file
fails too, so whoever adds it must edit this list, where a reviewer sees the decision.

Uses:
  review          the approved code-review lane (two models, $5/day cap in lane_registry.py)
  carsi-research  the approved CARSI course research use ($20/day)
  no-route        names OpenRouter but sends no work there: a rule, a ban, a guard, a
                  credential-store record, a dated history note or a brand-logo entry
"""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERN = re.compile(r"open[-_]?router", re.I)
USES = {"review", "carsi-research", "no-route"}

# path -> (use, number of lines that name OpenRouter, why)
ALLOWED = {
    # ---- review: the approved two-model lane --------------------------------------------
    "skills/pr-release-gate/SKILL.md": ("review", 1, "lane list names the corroboration lane"),
    "skills/pr-release-gate/references/openrouter-lane.md": ("review", 11, "the lane's own spec"),
    "skills/pr-release-gate/references/discovery-first.md": ("review", 1, "runs the lane once per allowed model"),
    "skills/pr-release-gate/references/reviewer-report-schema.md": ("review", 1, "reasoning-only lane rule"),
    "skills/pr-release-gate/scripts/discovery_sweep.py": ("review", 6, "one job per allowed model"),
    "skills/pr-release-gate/scripts/independent_review.py": ("review", 42, "the lane's runner, cap and scope checks"),
    "skills/pr-release-gate/scripts/lane_registry.py": ("review", 7, "the lane row, models and cap"),
    "skills/pr-release-gate/scripts/pr_release_gate.py": ("review", 1, "reasoning-only lane list"),
    "skills/pr-release-gate/tests/test_api_key_lanes_disabled.py": ("review", 23, "tests the lane is the only exception"),
    "skills/pr-release-gate/tests/test_codex_receives_contract.py": ("review", 1, "lane test"),
    "skills/pr-release-gate/tests/test_discovery_first.py": ("review", 10, "lane test"),
    "skills/pr-release-gate/tests/test_independent_review_facts.py": ("review", 1, "lane test"),
    "skills/pr-release-gate/tests/test_independent_review_reviewed_at.py": ("review", 6, "lane test"),
    "skills/pr-release-gate/tests/test_openrouter_code_scope.py": ("review", 4, "lane scope test"),
    "skills/pr-release-gate/tests/test_openrouter_key_source.py": ("review", 21, "lane key-source test"),
    "skills/pr-release-gate/tests/test_receipt_reader_policy.py": ("review", 1, "lane test"),
    "skills/library/connections.md": ("review", 4, "credential row for the two approved uses; other rows say never to substitute it"),
    # ---- no-route: rules, bans, guards, records, history -------------------------------
    "skills/context-cockpit/references/founder-rule-background.md": ("no-route", 3, "the binding rule text that defines the two uses"),
    "skills/context-cockpit/references/release-incidents-202608-09.md": ("no-route", 3, "dated incident history"),
    "skills/library/llm-stack-eval-2026-07-01.md": ("no-route", 2, "dated evaluation record of another system's router"),
    "skills/library/SKILL.md": ("no-route", 1, "names it as an example service in the description"),
    "skills/library/byteplus-coding-plan.md": ("no-route", 1, "comparison table: metered, not a plan"),
    "skills/nexus/references/orchestration-playbook.md": ("no-route", 1, "names it as a single point of failure in an unapproved pitch"),
    "skills/nexus-connector-doctor/SKILL.md": ("no-route", 1, "past certificate incident"),
    "skills/cloud-node/SKILL.md": ("no-route", 1, "states the cloud node has no key and needs none"),
    "skills/fleet-compute/scripts/fleet.py": ("no-route", 2, "states the cloud node has no key"),
    "skills/fleet-compute/scripts/test_fleet.py": ("no-route", 1, "same, in the test"),
    "skills/gatehouse/ops/README.md": ("no-route", 2, "says the lane is not probed"),
    "skills/gatehouse/ops/check_no_api_lane_probe.py": ("no-route", 4, "guard that refuses a probe of the host"),
    "skills/gatehouse/ops/lanes.py": ("no-route", 4, "reports the lane as not probed"),
    "skills/gatehouse/tests/test_ops_tick.py": ("no-route", 7, "tests the not-probed rule and the guard"),
    "skills/gauntlet-loop/scripts/test_prove_scripts.py": ("no-route", 1, "asserts the judge refuses the provider"),
    "skills/pr-release-gate/ci-mirror-exempt/CleanExpo__RestoreAssist.json": ("no-route", 1, "records another repo's workflow secret"),
    "skills/pr-release-gate/ci-mirror-exempt/CleanExpo__Unite-Group.json": ("no-route", 1, "records another repo's workflow secret"),
    "skills/terminal-orchestrator/policy/allowlist.yaml": ("no-route", 1, "forbids the key in arguments"),
    "skills/terminal-orchestrator/policy/denylist.txt": ("no-route", 1, "denies the key"),
    "skills/terminal-orchestrator/policy/secret_patterns.txt": ("no-route", 1, "redacts the key"),
    "skills/archify/brand-marks/catalog.json": ("no-route", 1, "brand-logo catalogue entry"),
    "skills/archify/renderers/shared/generated-brand-marks.mjs": ("no-route", 5, "generated brand-logo data"),
}


def tracked_skill_files(root=ROOT):
    out = subprocess.run(["git", "ls-files", "-z", "--", "skills"], cwd=root,
                         capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def mention_counts(files):
    """files: iterable of (repo-relative path, text). Returns {path: lines naming OpenRouter}."""
    counts = {}
    for rel, text in files:
        n = sum(1 for line in text.splitlines() if PATTERN.search(line))
        if n:
            counts[rel] = n
    return counts


def read_tree(root=ROOT):
    for rel in tracked_skill_files(root):
        p = root / rel
        if p.is_file():
            yield rel, p.read_bytes().decode("utf-8", errors="replace")


def violations(counts, allowed=ALLOWED):
    problems = []
    for rel, n in sorted(counts.items()):
        if rel not in allowed:
            problems.append(f"{rel}: names OpenRouter on {n} line(s) and is not on the allow-list")
        elif allowed[rel][1] != n:
            problems.append(f"{rel}: names OpenRouter on {n} line(s); the allow-list pins "
                            f"{allowed[rel][1]} ({allowed[rel][0]}). Re-classify before changing it")
    for rel in sorted(set(allowed) - set(counts)):
        problems.append(f"{rel}: on the allow-list but names OpenRouter nowhere; remove the entry")
    return problems


class OpenRouterRouteTests(unittest.TestCase):
    def test_allow_list_entries_are_well_formed(self):
        for rel, (use, n, why) in ALLOWED.items():
            self.assertIn(use, USES, rel)
            self.assertGreater(n, 0, rel)
            self.assertTrue(why.strip(), rel)
            self.assertTrue(rel.startswith("skills/"), rel)

    def test_scan_sees_the_approved_lane(self):
        # Positive control: an empty or misdirected scan would pass every other test.
        counts = mention_counts(read_tree())
        self.assertGreater(counts.get("skills/pr-release-gate/scripts/lane_registry.py", 0), 0)
        self.assertGreater(len(tracked_skill_files()), 1000)

    def test_tree_matches_the_allow_list(self):
        problems = violations(mention_counts(read_tree()))
        self.assertEqual(problems, [], "\n" + "\n".join(problems))

    def test_planted_route_in_an_unlisted_skill_fails(self):
        files = list(read_tree())
        files.append(("skills/boardroom/references/panel.md",
                      "Default panel: send each seat to https://openrouter.ai/api/v1\n"))
        problems = violations(mention_counts(files))
        self.assertTrue(any(p.startswith("skills/boardroom/references/panel.md") for p in problems),
                        problems)

    def test_planted_line_in_a_listed_file_fails(self):
        files = [(rel, text + "\nFallback: OPENROUTER_API_KEY with any free model.\n")
                 if rel == "skills/pr-release-gate/SKILL.md" else (rel, text)
                 for rel, text in read_tree()]
        problems = violations(mention_counts(files))
        self.assertTrue(any(p.startswith("skills/pr-release-gate/SKILL.md") for p in problems),
                        problems)

    def test_spelling_variants_are_caught(self):
        counts = mention_counts([("skills/x.md", "Open-Router\nopen_router\nOPENROUTER_API_KEY\nrouter\n")])
        self.assertEqual(counts, {"skills/x.md": 3})


if __name__ == "__main__":
    unittest.main()
