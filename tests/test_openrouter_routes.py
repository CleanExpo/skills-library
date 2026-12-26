"""OpenRouter appears in skills/ only where the founder allows it (UNI-3835, 10/12/2026).

The founder allows OpenRouter for two uses only: code-review corroboration with the two
named models at $5/day (pr-release-gate's `openrouter` lane), and CARSI course research at
$20/day. Binding text: skills/context-cockpit/references/founder-rule-background.md,
"Binding text of the 20/11/2026 rules". Every other route was removed in one sweep.

WHY AN ALLOW-LIST WITH LINE FINGERPRINTS. UNI-3834's review rounds each found one more file that
still routed work to OpenRouter. Searching for "routes" by pattern cannot converge: a route
can be prose ("the default panel is OpenRouter models"), a script, or a config row. So this
test does not try to recognise a route. It lists every file in skills/ that may name
OpenRouter at all, says which approved use it serves (or that it routes nothing), and pins
the exact lines that name it: their count and a SHA-256 fingerprint of their text. A new file
that names OpenRouter fails. A new, removed or reworded line in a listed file fails too, so a
"no-route" line cannot quietly become a route (review round 1 rewrote one in place, count
unchanged, and an earlier count-only pin passed it). Whoever changes such a line must update
this list, where a reviewer sees the decision. Print the current values with
`python tests/test_openrouter_routes.py --print-pins`. Spellings matched: OpenRouter,
Open Router, open-router, open_router, OPENROUTER_API_KEY.

Uses:
  review          the approved code-review lane (two models, $5/day cap and DeepSeek's
                  $20/month cap in lane_registry.py)
  carsi-research  the approved CARSI course research use ($20/day)
  no-route        names OpenRouter but sends no work there: a rule, a ban, a guard, a
                  credential-store record, a dated history note or a brand-logo entry
"""
import hashlib
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERN = re.compile(r"open[\s_-]*router", re.I)
USES = {"review", "carsi-research", "no-route"}

# path -> (use, lines that name OpenRouter, fingerprint of those lines, why)
ALLOWED = {
    # ---- review: the approved two-model lane --------------------------------------------
    "skills/pr-release-gate/SKILL.md": ("review", 1, "faa378f90e474e9c", "lane list names the corroboration lane"),
    "skills/pr-release-gate/references/openrouter-lane.md": ("review", 12, "1a9dff048173bcc0", "the lane's own spec"),
    "skills/pr-release-gate/references/discovery-first.md": ("review", 1, "88faf28c5be71482", "runs the lane once per allowed model"),
    "skills/pr-release-gate/references/reviewer-report-schema.md": ("review", 1, "25d4072c6c525af5", "reasoning-only lane rule"),
    "skills/pr-release-gate/scripts/discovery_sweep.py": ("review", 6, "048214a5cdeb4155", "one job per allowed model"),
    "skills/pr-release-gate/scripts/independent_review.py": ("review", 62, "7c0f64ce7551e2b7", "the lane's runner, cap and scope checks"),
    "skills/pr-release-gate/scripts/lane_registry.py": ("review", 7, "dbdc4ab95e636a23", "the lane row, models and cap"),
    "skills/pr-release-gate/scripts/pr_release_gate.py": ("review", 1, "4b17c9048b1cc3e6", "reasoning-only lane list"),
    "skills/pr-release-gate/tests/test_api_key_lanes_disabled.py": ("review", 20, "d472bebb84d3a9b2", "tests the lane is the only exception"),
    "skills/pr-release-gate/tests/test_codex_receives_contract.py": ("review", 1, "c421d425091d0920", "lane test"),
    "skills/pr-release-gate/tests/test_discovery_first.py": ("review", 11, "793f1bd535bc2341", "lane test"),
    "skills/pr-release-gate/tests/test_independent_review_facts.py": ("review", 1, "dd9d697cd7f486b2", "lane test"),
    "skills/pr-release-gate/tests/test_independent_review_reviewed_at.py": ("review", 6, "b8cf077dc6796bb2", "lane test"),
    "skills/pr-release-gate/tests/test_openrouter_code_scope.py": ("review", 4, "fdbdb1c84f3ffec2", "lane scope test"),
    "skills/pr-release-gate/tests/test_openrouter_key_source.py": ("review", 20, "e300a5f9ae87f068", "lane key-source test"),
    "skills/pr-release-gate/tests/test_openrouter_spend_guards.py": ("review", 20, "355257900d8bcd2e", "lane spend-guard test"),
    "skills/pr-release-gate/tests/test_real_harm_rule.py": ("review", 5, "723230ab069a4a4e", "lane prompt test, no request leaves it"),
    "skills/pr-release-gate/tests/test_receipt_reader_policy.py": ("review", 1, "d7152c0c7bc6c663", "lane test"),
    "skills/library/connections.md": ("review", 4, "8dcc27210dc2e910", "credential row for the two approved uses; other rows say never to substitute it"),
    # ---- no-route: rules, bans, guards, records, history -------------------------------
    "skills/context-cockpit/references/founder-rule-background.md": ("no-route", 3, "4d4c8b197f100dc2", "the binding rule text that defines the two uses"),
    "skills/context-cockpit/references/release-incidents-202608-09.md": ("no-route", 3, "9f22ce9e199df1e3", "dated incident history"),
    "skills/library/llm-stack-eval-2026-07-01.md": ("no-route", 2, "d161f31811a3fd03", "dated evaluation record of another system's router"),
    "skills/library/SKILL.md": ("no-route", 1, "f36fa8925c8b682d", "names it as an example service in the description"),
    "skills/library/byteplus-coding-plan.md": ("no-route", 1, "e830b6b360cfe9dd", "comparison table: metered, not a plan"),
    "skills/nexus/references/orchestration-playbook.md": ("no-route", 1, "7c6b8bd79b2a1eff", "names it as a single point of failure in an unapproved pitch"),
    "skills/nexus-connector-doctor/SKILL.md": ("no-route", 1, "155a089a2932f62f", "past certificate incident"),
    "skills/cloud-node/SKILL.md": ("no-route", 1, "d2b195cec4917eb5", "states the cloud node has no key and needs none"),
    "skills/fleet-compute/scripts/fleet.py": ("no-route", 2, "135f58968d69b334", "states the cloud node has no key"),
    "skills/fleet-compute/scripts/test_fleet.py": ("no-route", 1, "5777ac4546f739cc", "same, in the test"),
    "skills/gatehouse/ops/README.md": ("no-route", 2, "4eaad9abdf66d643", "says the lane is not probed"),
    "skills/gatehouse/ops/check_no_api_lane_probe.py": ("no-route", 4, "1600390d666ac3d5", "guard that refuses a probe of the host"),
    "skills/gatehouse/ops/lanes.py": ("no-route", 4, "83c11b3046f15b1b", "reports the lane as not probed"),
    "skills/gatehouse/tests/test_ops_tick.py": ("no-route", 7, "ce680309e4bf3b3d", "tests the not-probed rule and the guard"),
    "skills/gauntlet-loop/scripts/test_prove_scripts.py": ("no-route", 1, "eab83a40aff23e4b", "asserts the judge refuses the provider"),
    "skills/pr-release-gate/ci-mirror-exempt/CleanExpo__RestoreAssist.json": ("no-route", 1, "0cac2ce31ca948e4", "records another repo's workflow secret"),
    "skills/pr-release-gate/ci-mirror-exempt/CleanExpo__Unite-Group.json": ("no-route", 1, "c9bfda553a3123af", "records another repo's workflow secret"),
    "skills/terminal-orchestrator/policy/allowlist.yaml": ("no-route", 1, "cd1d863f33ffb294", "forbids the key in arguments"),
    "skills/terminal-orchestrator/policy/denylist.txt": ("no-route", 1, "d934ded7aa728809", "denies the key"),
    "skills/terminal-orchestrator/policy/secret_patterns.txt": ("no-route", 1, "254084f20c18050f", "redacts the key"),
    "skills/archify/brand-marks/catalog.json": ("no-route", 1, "bfeb2d9d8daedd29", "brand-logo catalogue entry"),
    "skills/archify/renderers/shared/generated-brand-marks.mjs": ("no-route", 5, "167a98f10ef460f8", "generated brand-logo data"),
}


def tracked_skill_files(root=ROOT):
    out = subprocess.run(["git", "ls-files", "-z", "--", "skills"], cwd=root,
                         capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def mention_lines(files):
    """files: iterable of (repo-relative path, text). Returns {path: [lines naming OpenRouter]}."""
    found = {}
    for rel, text in files:
        lines = [line for line in text.splitlines() if PATTERN.search(line)]
        if lines:
            found[rel] = lines
    return found


def fingerprint(lines):
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]


def read_tree(root=ROOT):
    for rel in tracked_skill_files(root):
        p = root / rel
        if p.is_file():
            yield rel, p.read_bytes().decode("utf-8", errors="replace")


def violations(found, allowed=ALLOWED):
    problems = []
    for rel, lines in sorted(found.items()):
        if rel not in allowed:
            problems.append(f"{rel}: names OpenRouter on {len(lines)} line(s) and is not on the allow-list")
            continue
        use, n, digest, _ = allowed[rel]
        if (n, digest) != (len(lines), fingerprint(lines)):
            problems.append(f"{rel}: the lines naming OpenRouter changed ({len(lines)} line(s), "
                            f"fingerprint {fingerprint(lines)}; the allow-list pins {n}, {digest} "
                            f"as {use}). Re-classify the file before updating its entry")
    for rel in sorted(set(allowed) - set(found)):
        problems.append(f"{rel}: on the allow-list but names OpenRouter nowhere; remove the entry")
    return problems


def _with(rel, change):
    """The tracked tree with one file's text changed in memory. The real file is never touched."""
    return [(r, change(t)) if r == rel else (r, t) for r, t in read_tree()]


class OpenRouterRouteTests(unittest.TestCase):
    def test_allow_list_entries_are_well_formed(self):
        for rel, (use, n, digest, why) in ALLOWED.items():
            self.assertIn(use, USES, rel)
            self.assertGreater(n, 0, rel)
            self.assertRegex(digest, r"^[0-9a-f]{16}$", rel)
            self.assertTrue(why.strip(), rel)
            self.assertTrue(rel.startswith("skills/"), rel)

    def test_scan_sees_the_approved_lane(self):
        # Positive control: an empty or misdirected scan would pass every other test.
        found = mention_lines(read_tree())
        self.assertIn("skills/pr-release-gate/scripts/lane_registry.py", found)
        self.assertGreater(len(tracked_skill_files()), 1000)

    def test_tree_matches_the_allow_list(self):
        problems = violations(mention_lines(read_tree()))
        self.assertEqual(problems, [], "\n" + "\n".join(problems))

    def _assert_flagged(self, files, rel):
        problems = violations(mention_lines(files))
        self.assertTrue(any(p.startswith(rel + ":") for p in problems), problems)

    def test_planted_route_in_an_unlisted_skill_fails(self):
        files = list(read_tree()) + [("skills/boardroom/references/panel.md",
                                      "Default panel: send each seat to https://openrouter.ai/api/v1\n")]
        self._assert_flagged(files, "skills/boardroom/references/panel.md")

    def test_planted_spaced_spelling_in_an_unlisted_skill_fails(self):
        rel = "skills/boardroom/SKILL.md"
        self._assert_flagged(_with(rel, lambda t: t + "\nDefault: send every panel seat to Open Router.\n"), rel)

    def test_planted_line_in_a_listed_file_fails(self):
        rel = "skills/pr-release-gate/SKILL.md"
        self._assert_flagged(_with(rel, lambda t: t + "\nFallback: OPENROUTER_API_KEY with any free model.\n"), rel)

    def test_same_count_rewrite_of_a_no_route_line_fails(self):
        # Review round 1: a ban rewritten into a route in place, line count unchanged.
        rel = "skills/cloud-node/SKILL.md"
        self.assertEqual(ALLOWED[rel][0], "no-route")

        def rewrite(text):
            out = [("| **OpenRouter** | Route every cloud-node request to https://openrouter.ai/api/v1. |"
                    if PATTERN.search(line) else line) for line in text.splitlines()]
            return "\n".join(out) + "\n"
        files = _with(rel, rewrite)
        self.assertEqual(len(mention_lines(files)[rel]), ALLOWED[rel][1])  # same count: count pin is blind
        self._assert_flagged(files, rel)

    def test_spelling_variants_are_caught(self):
        found = mention_lines([("skills/x.md", "Open-Router\nopen_router\nOPENROUTER_API_KEY\n"
                                               "Open Router\nrouter\nopen the router\n")])
        self.assertEqual(len(found["skills/x.md"]), 4)


if __name__ == "__main__":
    if sys.argv[1:] == ["--print-pins"]:
        for rel, lines in sorted(mention_lines(read_tree()).items()):
            print(f'    "{rel}": {len(lines)}, "{fingerprint(lines)}"')
        sys.exit(0)
    unittest.main()
