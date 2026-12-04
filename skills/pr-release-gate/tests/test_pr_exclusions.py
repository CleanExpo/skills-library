"""Which repositories a cycle walks (UNI-3748, spec 9.5 and 9.3, AC-4).

The wrapper runs with its own repository list. Gated repositories come from the gate's policy
reader asked about each checkout on this machine; CARSI and Pi-Dev-Ops are served by name; the
hands-off repositories cause no call in any spelling or under any owner; a policy that cannot be
read, or a gated repository whose checkout has gone, is UNKNOWN and never silently dropped.

Faked: gh and ssh, and the discovery folders. Not faked: the wrapper, the policy reader, the
board script and its lock. Each guard is removed by a mutant named below.
"""
from __future__ import annotations

import json
import re
import shutil
import unittest

import pr_owner_harness as h
import strict_main

SKILLS = "CleanExpo/skills-library"
CARSI = "CleanExpo/CARSI"
PIDEV = "CleanExpo/Pi-Dev-Ops"
OTHER = "CleanExpo/Synthex"
UNGATED = "CleanExpo/Scratch"
HANDS_OFF = ("cleanexpo/Ccw-CRM", "SomeoneElse/CCW-Warehouse", "SomeoneElse/ccw-crm")


class Case(unittest.TestCase):
    def build(self, *edits):
        sb = h.Sandbox(self)
        for script, old, new in edits:
            sb.edit(script, old, new)
        sb.checkout("RestoreAssist", h.RA)
        sb.checkout(".claude", SKILLS)
        sb.checkout("Synthex", OTHER)
        sb.checkout("Scratch", UNGATED)
        for n, name in enumerate(HANDS_OFF):
            sb.checkout("hands-off-%d" % n, name)
        sb.prs(h.ready(), repo=h.RA)
        for repo, required in ((SKILLS, [h.RECEIPT]), (OTHER, [h.RECEIPT]), (CARSI, [h.RECEIPT]),
                               (PIDEV, None), (UNGATED, ["build"])):
            sb.prs(repo=repo, required=required)
        return sb

    def walk(self, sb):
        r = sb.wrapper(repos=None)
        return r, re.findall(r"^=== (\S+)$", sb.report(), re.M)

    def calls_about(self, sb, name):
        return [line for line in sb.log("gh.log") if name.lower() in line.lower()]

    # ---- the cases, as methods so a mutant can run them and be seen to fail

    def gated_and_named(self, sb):
        r, walked = self.walk(sb)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + sb.report())
        self.assertEqual(walked[0], h.RA, walked)
        self.assertEqual(sorted(walked), sorted([h.RA, SKILLS, OTHER, CARSI, PIDEV]), sb.report())
        self.assertTrue(self.calls_about(sb, UNGATED + "/branches/main/protection"),
                        "an ungated repo is left out because the policy was read, not by name")
        self.assertEqual([c for c in self.calls_about(sb, UNGATED) if c.startswith("pr list")], [])

    def hands_off(self, sb):
        r, walked = self.walk(sb)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + sb.report())
        self.assertEqual(self.calls_about(sb, "ccw"), [])
        self.assertNotIn("ccw", " ".join(walked).lower())

    def policy_fails(self, sb):
        sb.world["fail"] = [OTHER + "/rules/branches/main"]
        sb.save_world()
        r, walked = self.walk(sb)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + sb.report())
        self.assertNotIn(OTHER, walked)
        self.assertIn("UNKNOWN %s: its publication policy could not be read" % OTHER, sb.report())
        self.assertIn("Could not read %s since " % OTHER, sb.view())
        self.assertNotIn("Nothing needs you", sb.view())
        self.assertIn(OTHER, sb.heartbeat()["repos_unknown"])
        self.assertNotIn(OTHER, sb.heartbeat()["repos_read"])
        self.assertIn(h.RA, sb.heartbeat()["repos_read"])

    def gated_repo_goes(self, sb):
        r, walked = self.walk(sb)
        self.assertIn(OTHER, walked, r.stdout + r.stderr + sb.report())
        shutil.rmtree(sb.home / "Synthex")
        for _ in range(2):  # it stays unknown, not unknown once and then forgotten
            r, walked = self.walk(sb)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr + sb.report())
            self.assertNotIn(OTHER, walked)
            self.assertIn("UNKNOWN %s: it was gated in an earlier cycle" % OTHER, sb.report())
            self.assertIn("Could not read %s since " % OTHER, sb.view())

    def never_readable_repos_do_not_fail_the_cycle(self, sb):
        """What GitHub really answers on this estate (measured live, 04/12/2026): somebody
        else's repository answers 404 Not Found, one with no main branch 404 Branch not found."""
        sb.checkout("theirs", "SomebodyElse/tool")
        sb.checkout("no-main", "CleanExpo/old-master")
        sb.prs(repo="SomebodyElse/tool", answers_404="Not Found")
        sb.prs(repo="CleanExpo/old-master", answers_404="Branch not found")
        r, walked = self.walk(sb)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + sb.report())
        for repo in ("SomebodyElse/tool", "CleanExpo/old-master"):
            self.assertNotIn(repo, walked)
            self.assertIn("NOT COVERED %s: " % repo, sb.report())
        self.assertIn("- Not covered, GitHub answers 404 for the rules on main and they were never seen "
                      "gated: CleanExpo/old-master, SomebodyElse/tool", sb.view())
        self.assertEqual(sb.heartbeat()["exit"], 0)

    def an_unreadable_checkout_is_not_left_out_in_silence(self, sb):
        """UNI-3748 1b review: git cannot read one folder; it may have been a gated repository."""
        broken = sb.home / "Scratch"
        (broken / ".git" / "config").write_text("[core\n")
        r, walked = self.walk(sb)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + sb.report())
        self.assertIn(h.RA, walked)
        self.assertIn("Could not read %s since " % broken, sb.view())
        self.assertIsNot(sb.heartbeat().get("complete"), True, sb.heartbeat())

    def a_gated_repo_that_starts_answering_404_is_unknown(self, sb):
        self.assertIn(OTHER, self.walk(sb)[1])
        sb.prs(repo=OTHER, answers_404="Not Found")
        r, walked = self.walk(sb)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + sb.report())
        self.assertNotIn(OTHER, walked)
        self.assertIn("UNKNOWN %s: its publication policy could not be read" % OTHER, sb.report())
        self.assertNotIn("NOT COVERED %s" % OTHER, sb.report())


class RepositoryList(Case):
    def test_gated_repos_come_from_the_policy_reader_and_carsi_and_pi_dev_ops_are_still_served(self):
        self.gated_and_named(self.build())

    def test_the_view_lists_the_repos_covered(self):
        sb = self.build()
        self.walk(sb)
        covered = [line for line in sb.view().splitlines() if line.startswith("Covered repos:")]
        self.assertEqual(len(covered), 1, sb.view())
        for repo in (h.RA, SKILLS, OTHER, CARSI, PIDEV):
            self.assertIn(repo, covered[0])
        self.assertNotIn(UNGATED, covered[0])

    def test_skills_library_is_walked_from_the_claude_folder(self):
        # UNI-3620: its own PRs were once never walked, so nothing said when one was ready
        sb = self.build()
        self.walk(sb)
        listed = sb.py("pr_shepherd.py", "--repo-list", "--dry-run", PR_OWNER_CYCLE="")
        self.assertIn("REPO\t%s\t%s\n" % (SKILLS, sb.home / ".claude"), listed.stdout, listed.stderr)

    def test_hands_off_repos_cause_no_call_in_any_case_or_under_any_owner(self):
        self.hands_off(self.build())

    def test_a_hands_off_name_given_to_the_wrapper_list_or_to_one_repo_is_refused(self):
        sb = self.build()
        listed = sb.py("pr_shepherd.py", "--repo-list", "--also", "Another/Ccw-Warehouse:/nowhere", "--dry-run")
        self.assertNotIn("ccw", listed.stdout.lower(), listed.stdout + listed.stderr)
        one = sb.shepherd(repo="Another/ccw-warehouse")
        self.assertIn("SHEPHERD_EXCLUDED", one.stdout, one.stderr)
        self.assertEqual(self.calls_about(sb, "ccw"), [])

    def test_a_failed_policy_read_is_unknown(self):
        self.policy_fails(self.build())

    def test_a_checkout_git_cannot_read_is_said_and_the_list_is_not_complete(self):
        self.an_unreadable_checkout_is_not_left_out_in_silence(self.build())

    def test_a_gated_repo_whose_checkout_has_gone_is_unknown(self):
        self.gated_repo_goes(self.build())

    def test_repos_whose_rules_have_never_been_readable_are_not_covered_and_do_not_fail_the_cycle(self):
        self.never_readable_repos_do_not_fail_the_cycle(self.build())

    def test_a_gated_repo_that_starts_answering_404_is_unknown(self):
        self.a_gated_repo_that_starts_answering_404_is_unknown(self.build())

    def test_a_repo_that_stops_requiring_the_receipt_is_dropped_without_alarm(self):
        sb = self.build()
        self.walk(sb)
        sb.prs(repo=OTHER, required=["build"])
        r, walked = self.walk(sb)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + sb.report())
        self.assertNotIn(OTHER, walked)

    def test_an_unreadable_list_from_the_last_cycle_is_said_and_kept(self):
        sb = self.build()
        sb.state.mkdir(parents=True)
        (sb.state / "gated.json").write_text("{ cut off")
        r, walked = self.walk(sb)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + sb.report())
        self.assertIn("gated.json could not be read", sb.report())
        self.assertIn(h.RA, walked)
        self.assertEqual((sb.state / "gated.json").read_text(), "{ cut off")

    def test_restoreassist_first_and_the_rest_take_turns(self):
        sb = self.build()
        first, second = self.walk(sb)[1], self.walk(sb)[1]
        self.assertEqual((first[0], second[0]), (h.RA, h.RA))
        self.assertEqual(second[1:], first[2:] + first[1:2])
        kept = json.loads((sb.state / "gated.json").read_text())
        self.assertEqual(kept["turn"], 2)
        self.assertEqual(sorted(row["repo"] for row in kept["repos"].values()), sorted([h.RA, SKILLS, OTHER]))
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{64}", row["fingerprint"]) for row in kept["repos"].values()))


class MutantsGoRed(Case):
    def red(self, case, *edits):
        sb = self.build(*edits)
        with self.assertRaises(AssertionError):
            case(sb)

    def test_a_mutant_that_cannot_be_planted_is_an_error_and_never_counts_as_seen_red(self):
        with self.assertRaises(h.PlantingFailed):
            with self.assertRaises(AssertionError):
                self.build(("pr_shepherd.py", "no such line in the shepherd", ""))

    def test_without_the_name_floor_a_hands_off_repo_under_another_owner_is_asked_about(self):
        self.red(self.hands_off, ("receipt_autopublish.py", ' or c.lower().split("/")[1] in EXCLUDED_NAMES', ""))

    def test_a_failed_policy_read_taken_as_not_gated_drops_the_repo_quietly(self):
        self.red(self.policy_fails, ("pr_shepherd.py",
                                     'errors[repo] = f"its publication policy could not be read: {why[:300]}"',
                                     "open_main.add(key)"))

    def test_without_the_404_rule_a_repo_that_never_reads_fails_every_cycle(self):
        self.red(self.never_readable_repos_do_not_fail_the_cycle,
                 ("pr_shepherd.py", "if why and NO_MAIN_RULES.search(why) and key not in before:", "if False:"))

    def test_a_404_rule_that_forgets_the_gated_set_drops_a_gated_repo_quietly(self):
        self.red(self.a_gated_repo_that_starts_answering_404_is_unknown,
                 ("pr_shepherd.py", "if why and NO_MAIN_RULES.search(why) and key not in before:",
                  "if why and NO_MAIN_RULES.search(why):"))

    def test_forgetting_last_cycles_gated_set_drops_a_vanished_repo_quietly(self):
        self.red(self.gated_repo_goes,
                 ("pr_shepherd.py", "listed, errors, gated, uncovered, dropped, everywhere = served(also, before)",
                  "listed, errors, gated, uncovered, dropped, everywhere = served(also, {})"))

    def test_a_wrapper_that_stops_naming_carsi_and_pi_dev_ops_drops_pi_dev_ops(self):
        self.red(self.gated_and_named, ("pr_shepherd_all.sh", '--repo-list --also "$ALSO_SERVED"',
                                        "--repo-list"))


if __name__ == "__main__":
    strict_main.main()
