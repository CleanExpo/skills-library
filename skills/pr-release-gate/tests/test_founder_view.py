"""The founder view (UNI-3748, spec 10 and the 9.2 age rules, AC-9).

view.md says what it was built from, what needs a decision, what needs a step first, what is
ready, what has no route, what could not be read and since when. "Nothing needs you" appears
only when every read of the cycle succeeded.

Most cases drive the view function on classified entries; the ones under Wrapper run
pr_shepherd_all.sh with faked gh and ssh. Mutants named at the end must go red.
"""
from __future__ import annotations

import datetime
import json
import re
import time
import unittest

import pr_owner_harness as h
import strict_main

NOW = 1_900_000_000.0
HOUR = 3600
HEADER = ("# view", "Code revision: " + "c" * 40 + ", dirty: no", "Host: here, interpreter: python 3.9.6")
LINK = "https://github.com/CleanExpo/RestoreAssist/pull/"
NOTHING = "Nothing needs you."


def stamp(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).isoformat()


def entry(cls, number=1, head="a" * 40, **kw):
    return dict({"repo": h.RA, "number": number, "head": head, "class": cls, "next": "the next action",
                 "why": ["a reason"], "state": "ready", "step": None, "read_failed": False, "late": False,
                 "signed": False, "failing": [], "bot": False,
                 "title": "SECRET-TITLE"}, **kw)


def plan(*entries, **kw):
    return dict({"repo": h.RA, "local": "/nowhere", "unreadable": None, "entries": list(entries), "gone": [],
                 "failed": [], "complete": True}, **kw)


def whole_list(**kw):
    """The repository list record as --repo-list writes it when it looked in every place."""
    return dict({"complete": True, "repos": [h.RA], "errors": {}, "uncovered": [], "dropped": []}, **kw)


def shared(**kw):
    return dict({"cards": {}, "watch": {"at": stamp(NOW - 60), "revision": "d" * 40, "dirty": False},
                 "board_error": None, "publisher": h.PUBLISHER, "publisher_error": None,
                 "list": whole_list()}, **kw)


def sections(text):
    found, name = {"header": []}, "header"
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:]
            found[name] = []
        elif line:
            found[name].append(line)
    return found


class Case(unittest.TestCase):
    def load(self, *edits):
        self.sb = h.Sandbox(self)
        for script, old, new in edits:
            self.sb.edit(script, old, new)
        self.sh = self.sb.load(self, "pr_shepherd")

    def view(self, plans, board=None, errors=None, unfinished=(), now=NOW, ages=None, dry=True):
        board = shared() if board is None else board
        ages = self.sh.aged(plans, board, now, dry) if ages is None else ages
        text, self.summary = self.sh.founder_view(plans, board, errors or {}, ages, list(unfinished), HEADER, now)
        return text

    # ---- cases a mutant must break

    def failed_reads_never_say_nothing_needs_you(self):
        quiet = plan(entry("WAITING"))
        self.assertIn(NOTHING, self.view([quiet]), "the control: a clean cycle may say it")
        cases = {
            "board": dict(plans=[quiet], board=shared(board_error="no answer")),
            "publisher": dict(plans=[quiet], board=shared(publisher_error="no answer")),
            "repo list": dict(plans=[quiet], errors={"CleanExpo/X": "its publication policy could not be read"}),
            "repo": dict(plans=[quiet, plan(repo="CleanExpo/X", unreadable="no answer")]),
            "pr": dict(plans=[plan(entry("UNKNOWN", read_failed=True))]),
            "held pr whose read failed": dict(plans=[plan(entry("REVIEW HELD", read_failed=True))]),
            "unconfirmed closed card": dict(plans=[plan(entry("WAITING"), failed=[9])]),
            "unfinished step": dict(plans=[quiet], unfinished=[1]),
            "no repository at all": dict(plans=[]),
            "a repository list with no mark": dict(plans=[quiet], board=shared(list={})),
            "a report with no mark": dict(plans=[plan(entry("WAITING"), complete=False)]),
        }
        # one list, not subtests: a mutant must be able to catch the failure
        self.assertEqual([name for name, case in cases.items() if NOTHING in self.view(**case)], [],
                         "said although a read failed")

    def header_names_the_code_it_ran(self, text, revision, dirty):
        head = "\n".join(text.splitlines()[:8])
        self.assertIn("Code revision: %s, dirty: %s" % (revision, dirty), head)

    def watcher_alarm_raised(self, sb):
        """The wrapper itself looks at the watcher's stamp, and there is none."""
        sb.prs(h.ready())
        sb.wrapper()
        self.assertTrue(any("watcher on the Mini" in m["text"] for m in sb.messages()), sb.messages())


class Sections(Case):
    def setUp(self):
        self.load()

    def test_a_failed_read_never_says_nothing_needs_you(self):
        self.failed_reads_never_say_nothing_needs_you()

    def everything(self):
        return [plan(
            entry("RULING NEEDED", 1), entry("FOUNDER DECISION", 2), entry("UNCLASSIFIED", 3),
            entry("READY, DO FIRST", 4, step="Run the settings change"),
            entry("READY, DO FIRST", 5, step="Add the secret", state="draft_only"),
            entry("READY", 6, next="merge"),
            entry("OUT OF DATE", 7, next="no allowed route seen until Phase 2"),
            entry("OUT OF DATE", 8, next="no allowed route seen until Phase 2"),
            entry("UNKNOWN", 9, read_failed=True), entry("UNKNOWN", 10, read_failed=True),
            entry("WAITING", 11), entry("NEEDS WORK", 12), entry("NEEDS WORK", 13),
            entry("REVIEW HELD", 14))]

    def test_sections_come_in_the_written_order(self):
        text = self.view(self.everything())
        self.assertEqual([x[3:] for x in text.splitlines() if x.startswith("## ")],
                         ["Decisions", "Do this first, then merge", "Ready", "No allowed route", "Cannot confirm",
                          "The rest"])
        self.assertNotIn(NOTHING, text)

    def test_each_decision_is_a_link_a_sentence_a_recommendation_and_yes_or_no(self):
        lines = sections(self.view(self.everything()))["Decisions"]
        self.assertEqual(len(lines), 3, lines)
        for number, line in zip((1, 2, 3), lines):
            self.assertRegex(line, "^- %s%d - .+\\. Recommendation: .+\\. Yes or no\\?$" % (re.escape(LINK), number))

    def test_a_step_is_said_before_merge_and_is_never_a_plain_ready_line(self):
        found = sections(self.view(self.everything()))
        first = found["Do this first, then merge"]
        self.assertEqual(first[0], "- %s4 - Run the settings change (then merge; holds seen: board only)" % LINK)
        self.assertEqual(first[1], "- %s5 - Add the secret (then Ready for review, then merge; "
                                   "holds seen: board only)" % LINK)
        self.assertEqual(found["Ready"], ["- %s6 - merge (holds seen: board only)" % LINK])

    def test_no_allowed_route_is_one_line_with_the_oldest_age(self):
        plans = self.everything()
        ages = {"counted_since": NOW - 90 * HOUR, "seen": {}}
        entries = plans[0]["entries"]
        entries[6]["since"], entries[7]["since"] = NOW - 50 * HOUR, NOW - 2 * HOUR
        found = sections(self.view(plans, ages=ages))["No allowed route"]
        self.assertEqual(len(found), 1, found)
        self.assertIn("2 pull request(s)", found[0])
        self.assertIn("the oldest for 50 h", found[0])
        self.assertIn(LINK + "7", found[0])
        self.assertIn(LINK + "8", found[0])

    def test_unreadable_prs_are_one_line_saying_since_when_and_not_to_merge(self):
        plans = self.everything()
        ages = {"counted_since": NOW - 90 * HOUR, "seen": {}}
        plans[0]["entries"][8]["since"], plans[0]["entries"][9]["since"] = NOW - 3 * HOUR, NOW
        found = sections(self.view(plans, ages=ages))["Cannot confirm"]
        self.assertEqual(found, ["- Could not read 2 pull request(s) since %s: %s #9, %s #10. Do not merge from "
                                 "an earlier card." % (self.sh.at_time(NOW - 3 * HOUR), h.RA, h.RA)])

    def test_the_board_and_a_repo_say_what_could_not_be_read_and_since_when(self):
        gone = plan(repo="CleanExpo/X", unreadable="gh did not answer")
        text = self.view([gone], board=shared(board_error="no answer from the board"))
        self.assertIn("- Could not read the board since %s: no answer from the board." % self.sh.at_time(NOW), text)
        self.assertIn("- Could not read CleanExpo/X since %s: gh did not answer." % self.sh.at_time(NOW), text)
        self.assertIn("Do not merge from an earlier card.", text)
        self.assertIn("Covered repos: none", text)
        self.assertEqual(self.summary["repos_read"], [])

    def test_a_repo_list_failure_and_the_publisher_say_since_when_over_cycles(self):
        errors = {"CleanExpo/Y": "its publication policy could not be read"}
        board = shared(publisher_error="no answer")
        for hours in (0, 5):
            ages = self.sh.aged([], board, NOW + hours * HOUR, False, errors)
            text = self.view([], board=board, errors=errors, ages=ages, now=NOW + hours * HOUR)
        since = self.sh.at_time(NOW)
        self.assertIn("- Could not read CleanExpo/Y since %s: its publication policy could not be read. Do not "
                      "merge from an earlier card." % since, text)
        self.assertIn("- Could not read the receipt publisher account since %s: no answer." % since, text)

    def test_the_rest_is_counted_and_no_title_is_printed_anywhere(self):
        text = self.view(self.everything())
        self.assertEqual(sections(text)["The rest"], ["- NEEDS WORK 2, REVIEW HELD 1, WAITING 1"])
        self.assertNotIn("SECRET-TITLE", text + json.dumps(self.summary))

    def test_pull_requests_left_unread_at_the_deadline_say_the_cycle_is_over_capacity(self):
        text = self.view([plan(entry("UNKNOWN", 1, read_failed=True, late=True), entry("WAITING", 2))])
        self.assertIn("1 of 2 pull requests were not read before the deadline: this cycle is over capacity", text)

    def test_the_message_lines_are_the_decisions_the_steps_and_the_ready_ones(self):
        self.view(self.everything())
        self.assertEqual(sorted((x["number"], x["class"]) for x in self.summary["lines"]),
                         [(1, "RULING NEEDED"), (2, "FOUNDER DECISION"), (3, "UNCLASSIFIED"),
                          (4, "READY, DO FIRST"), (5, "READY, DO FIRST"), (6, "READY")])
        self.assertEqual(self.summary["unknown_prs"], [[h.RA, 9], [h.RA, 10]])


class Ages(Case):
    def setUp(self):
        self.load()

    def cycle(self, hours, e, **kw):
        return self.view([plan(dict(e), **kw)], now=NOW + hours * HOUR,
                         board=shared(watch={"at": stamp(NOW + hours * HOUR)}), dry=False)

    def test_the_same_head_stuck_a_day_becomes_a_decision_with_its_age(self):
        for cls in ("MACHINE FAULT", "OUT OF DATE", "NEEDS WORK"):
            with self.subTest(cls):
                (self.sb.state / "ages.json").unlink(missing_ok=True)
                e = entry(cls, next="fix: build")
                self.assertNotIn("## Decisions", self.cycle(0, e))
                self.assertNotIn("## Decisions", self.cycle(23, e))
                text = self.cycle(25, e)
                self.assertIn("it has been %s on the same commit for 25 h: fix: build." % cls, text)
                self.assertEqual([x["class"] for x in self.summary["lines"]], ["STUCK 24 H"])

    def test_a_new_head_starts_counting_again(self):
        self.cycle(0, entry("NEEDS WORK"))
        self.assertNotIn("## Decisions", self.cycle(25, entry("NEEDS WORK", head="b" * 40)))

    def test_a_cycle_that_could_not_read_keeps_the_age(self):
        self.cycle(0, entry("NEEDS WORK"))
        self.cycle(10, entry("UNKNOWN", read_failed=True))
        self.view([plan(unreadable="no answer")], now=NOW + 20 * HOUR, dry=False)
        self.assertIn("for 25 h", self.cycle(25, entry("NEEDS WORK")))

    def test_a_repo_missing_from_the_list_keeps_the_ages_of_its_pull_requests(self):
        self.cycle(0, entry("NEEDS WORK"))
        self.sh.aged([], shared(), NOW + 10 * HOUR, False, {h.RA: "its publication policy could not be read"})
        self.assertIn("for 25 h", self.cycle(25, entry("NEEDS WORK")))

    def test_the_view_says_since_when_ages_are_counted(self):
        self.cycle(0, entry("WAITING"))
        self.assertIn("Ages counted since: " + self.sh.at_time(NOW), self.cycle(30, entry("WAITING")))

    def test_a_dry_run_keeps_no_ages(self):
        self.view([plan(entry("NEEDS WORK"))], dry=True)
        self.assertFalse((self.sb.state / "ages.json").exists())


class WatcherAndLanes(Case):
    def setUp(self):
        self.load()

    def decisions(self, text):
        return sections(text).get("Decisions", [])

    def test_a_watcher_stamp_over_65_minutes_old_or_missing_is_a_decision(self):
        for watch, expected in (({"at": stamp(NOW - 66 * 60)}, "has not run since"),
                                (None, "has left no readable stamp"), ({"at": "yesterday"}, "no readable stamp")):
            with self.subTest(watch=watch):
                found = self.decisions(self.view([plan(entry("WAITING"))], board=shared(watch=watch)))
                self.assertEqual(len(found), 1, found)
                self.assertIn(expected, found[0])

    def test_a_watcher_stamp_from_the_future_is_a_decision_and_a_small_lead_is_not(self):
        found = self.decisions(self.view([plan(entry("WAITING"))], board=shared(watch={"at": stamp(NOW + 48 * HOUR)})))
        self.assertEqual(len(found), 1, "a watcher stamp from the future was believed: %s" % found)
        self.assertIn("has left no readable stamp", found[0])
        self.assertEqual(self.decisions(self.view([plan(entry("WAITING"))], board=shared(watch={"at": stamp(NOW + 240)}))), [])

    def test_a_fresh_stamp_is_in_the_header_and_not_a_decision(self):
        text = self.view([plan(entry("WAITING"))])
        self.assertEqual(self.decisions(text), [])
        self.assertIn("Mini watcher stamp: %s (revision %s, dirty no)" % (self.sh.at_time(NOW - 60), "d" * 40), text)

    def lanes(self, **lane):
        self.sb.state.mkdir(parents=True, exist_ok=True)
        path = self.sb.state / "bot-lanes.json"
        path.write_text(json.dumps({h.RA + "#1": dict({"head": "a" * 40, "log": "/logs/one.log"}, **lane)}))
        return path

    def test_a_lane_running_six_hours_is_a_decision_and_a_younger_one_is_shown(self):
        self.sh.lane_alive = lambda pid: True
        self.lanes(running=True, pid=1, started_at=stamp(NOW - 7 * HOUR))
        found = self.decisions(self.view([plan(entry("NEEDS WORK"))]))
        self.assertIn("has been running for 7 h", found[0])
        self.lanes(running=True, pid=1, started_at=stamp(NOW - HOUR))
        text = self.view([plan(entry("NEEDS WORK"))])
        self.assertEqual(self.decisions(text), [])
        self.assertIn("A Dependabot gate run for %s#1 has been running 1 h." % h.RA, text)

    def test_three_starts_without_a_result_on_an_open_head_are_a_decision_and_the_record_is_not_written(self):
        self.sh.lane_alive = lambda pid: False  # the real answer for a gone process: test_pr_unreadable LocalReads
        path = self.lanes(running=True, pid=999999, failed=2, started_at=stamp(NOW - HOUR))
        before = path.read_bytes()
        found = self.decisions(self.view([plan(entry("NEEDS WORK"))]))
        self.assertIn("could not finish 3 starts on this commit (log /logs/one.log)", found[0])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.decisions(self.view([plan(entry("NEEDS WORK", head="b" * 40))])), [])


class Completeness(Case):
    """UNI-3748 1b review: a list that was not read to its end ends in no positive statement."""

    def setUp(self):
        self.sb = h.Sandbox(self)

    def cycle_folder(self, listed, *plans, shared_found=None):
        """The folder a cycle leaves for --finish: the repository list record and the reports."""
        folder = self.sb.state / "cycle" / "t"
        folder.mkdir(parents=True)
        (folder / "started").write_text("0")
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        (folder / "shared.json").write_text(json.dumps(
            shared_found or shared(watch={"at": now, "revision": "d" * 40, "dirty": False})))
        if listed is not None:
            (folder / "repo-list.json").write_text(json.dumps(listed))
        for found in plans:
            (folder / ("plan-%s.json" % found["repo"].replace("/", "__"))).write_text(json.dumps(found))
        return folder

    def finish(self):
        r = self.sb.py("pr_shepherd.py", "--finish", PR_OWNER_CYCLE="t")
        return r, self.sb.view(), json.loads((self.sb.state / "cycle/t/summary.json").read_text())

    def not_clear(self, listed, *plans):
        self.cycle_folder(listed, *plans)
        r, view, summary = self.finish()
        self.assertNotIn(NOTHING, view, view)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        return view, summary

    def believed(self, listed, found):
        """One --finish in a sandbox of its own: why the cycle was believed, or None."""
        self.sb = h.Sandbox(self)
        try:
            _, summary = self.not_clear(listed, found)
            self.assertIsNot(summary.get("complete"), True, summary)
        except (AssertionError, OSError, KeyError) as exc:
            return "%s: %s" % (type(exc).__name__, str(exc)[:120])
        return None

    def test_a_repository_list_marked_complete_and_missing_a_field_is_not_clear(self):
        wrong = []
        for name in ("repos", "errors", "uncovered", "dropped"):
            listed = whole_list()
            del listed[name]
            why = self.believed(listed, plan(entry("WAITING")))
            if why:
                wrong.append("%s: %s" % (name, why))
        self.assertEqual(wrong, [])

    def test_a_report_marked_complete_and_missing_a_field_is_not_a_read_repository(self):
        wrong = []
        for name in ("repo", "local", "entries", "gone", "failed"):
            self.sb = h.Sandbox(self)
            found = plan(entry("WAITING"))
            del found[name]
            folder = self.cycle_folder(whole_list())
            (folder / ("plan-%s.json" % h.RA.replace("/", "__"))).write_text(json.dumps(found))
            try:
                r, view, summary = self.finish()
                self.assertNotIn(NOTHING, view, view)
                self.assertEqual((summary["repos_read"], summary["repos_unknown"]), ([], [h.RA]))
            except (AssertionError, OSError) as exc:
                wrong.append("%s: %s" % (name, str(exc)[:120]))
        self.assertEqual(wrong, [])

    def test_the_mark_is_believed_only_beside_what_its_kind_of_record_vouches_for(self):
        # the fields are written out here, so one dropped from the owner's own table is seen
        board = self.sb.load(self, "board_outbox")
        whole = {
            "cycle": {"complete": True, "repos_read": [], "repos_unknown": [], "repos_dropped": [],
                      "unknown_prs": [], "lines": []},
            "list": whole_list(),
            "plan": plan(),
            "board": {"complete": True, "total": 1, "cards": {}, "watch": None},
        }
        fields = {"cycle": ("repos_read", "repos_unknown", "repos_dropped", "unknown_prs", "lines"),
                  "list": ("repos", "errors", "uncovered", "dropped"),
                  "plan": ("repo", "local", "entries", "gone", "failed"),
                  "board": ("total", "cards", "watch")}
        wrong = []
        for kind, record in whole.items():
            if not board.is_complete(kind, record):
                wrong.append("%s: the whole record is refused" % kind)
            for name in fields[kind]:
                if board.is_complete(kind, {k: v for k, v in record.items() if k != name}):
                    wrong.append("%s without %s" % (kind, name))
                if name != "watch" and board.is_complete(kind, dict(record, **{name: 1.5})):
                    wrong.append("%s with %s of the wrong shape" % (kind, name))
        self.assertEqual(wrong, [])

    def test_a_finished_list_with_finished_reports_is_clear(self):
        # the control for the cases below
        self.cycle_folder(whole_list(), plan(entry("WAITING")))
        r, view, summary = self.finish()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(NOTHING, view)
        self.assertEqual((summary.get("complete"), summary["repos_read"]), (True, [h.RA]))

    def test_no_repository_list_record_is_not_clear(self):
        _, summary = self.not_clear(None, plan(entry("WAITING")))
        self.assertIsNot(summary.get("complete"), True)

    def test_a_report_with_no_mark_is_not_a_read_repository(self):
        found = plan(entry("WAITING"))
        del found["complete"]
        _, summary = self.not_clear(whole_list(), found)
        self.assertEqual((summary["repos_read"], summary["repos_unknown"]), ([], [h.RA]))

    def test_a_listed_repository_with_no_report_is_unknown(self):
        view, summary = self.not_clear(whole_list(repos=[h.RA, "CleanExpo/X"]), plan(entry("WAITING")))
        self.assertIn("Could not read CleanExpo/X", view)
        self.assertIn("CleanExpo/X", summary["repos_unknown"])

    def test_a_closed_card_that_could_not_be_confirmed_is_an_unknown_pull_request(self):
        # nothing else in this cycle failed, so only the unconfirmed number stops the all-clear
        _, summary = self.not_clear(whole_list(), plan(entry("WAITING"), failed=[9]))
        self.assertIn([h.RA, 9], summary["unknown_prs"], summary)

    def test_a_complete_list_that_names_no_repository_is_not_clear(self):
        _, summary = self.not_clear(whole_list(repos=[]))
        self.assertIsNot(summary.get("complete"), True, summary)

    def test_a_publisher_account_that_could_not_be_read_is_not_a_complete_cycle(self):
        # no open pull request here, so no per-repository run fails on it
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        found = shared(watch={"at": now, "revision": "d" * 40, "dirty": False}, publisher_error="no answer")
        self.cycle_folder(whole_list(), plan(), shared_found=found)
        r, view, summary = self.finish()
        self.assertNotIn(NOTHING, view, view)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIsNot(summary.get("complete"), True, summary)

    def quiet_world(self):
        self.sb.prs(h.pr(checks=[{"name": "build", "status": "in_progress"}], merge_state="BLOCKED"))
        folder = self.sb.ops / "pr-owner"
        folder.mkdir(exist_ok=True)
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        (folder / "watch.json").write_text(json.dumps({"at": now, "revision": "d" * 40, "dirty": False}))

    def not_clear_after_the_wrapper(self, **kw):
        r = self.sb.wrapper(**kw)
        view = self.sb.view()
        self.assertNotEqual(view, "", r.stdout + r.stderr)
        self.assertNotIn(NOTHING, view, view)
        beat = self.sb.heartbeat()
        self.assertIsNot(beat.get("complete"), True, beat)
        self.assertEqual(beat["exit"], 1, beat)
        return view

    def test_a_run_that_dies_while_acting_has_not_said_that_nothing_needs_you(self):
        self.quiet_world()
        self.sb.edit("pr_shepherd.py", "    unfinished, waiting, done = [], [], []\n",
                     "    raise RuntimeError('died while acting')\n    unfinished, waiting, done = [], [], []\n")
        self.not_clear_after_the_wrapper()

    def test_a_bot_lane_record_that_cannot_be_read_is_not_clear(self):
        self.quiet_world()
        self.sb.state.mkdir(parents=True)
        (self.sb.state / "bot-lanes.json").write_text("[{")
        self.assertIn("bot lane record", self.not_clear_after_the_wrapper())

    def test_a_gated_set_that_cannot_be_read_leaves_the_repository_list_unfinished(self):
        self.quiet_world()
        self.sb.state.mkdir(parents=True)
        (self.sb.state / "gated.json").write_text("{")
        self.not_clear_after_the_wrapper(repos=None)

    def test_a_record_of_ages_that_cannot_be_read_is_kept_and_not_clear(self):
        self.quiet_world()
        self.sb.state.mkdir(parents=True)
        (self.sb.state / "ages.json").write_text("{")
        self.assertIn("ages.json", self.not_clear_after_the_wrapper())
        self.assertEqual((self.sb.state / "ages.json").read_text(), "{", "the damaged record was written over")


class Wrapper(Case):
    """The whole run: what is on disk afterwards is what the founder reads."""

    def setUp(self):
        self.sb = h.Sandbox(self)

    def watch_stamp(self):
        folder = self.sb.ops / "pr-owner"
        folder.mkdir(exist_ok=True)
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        (folder / "watch.json").write_text(json.dumps({"at": now, "revision": "d" * 40, "dirty": False}))

    def repository(self):
        """Make the sandbox's copy of the scripts a clean checkout and return its commit."""
        git = ["git", "-C", self.sb.skills, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        for argv in (["git", "init", "-q", self.sb.skills], git + ["add", "-A"], git + ["commit", "-q", "-m", "x"]):
            r = self.sb.run(argv)
            self.assertEqual(r.returncode, 0, r.stderr)
        return self.sb.run(git + ["rev-parse", "HEAD"]).stdout.strip()

    def test_the_first_eight_lines_name_the_running_revision_and_whether_it_is_clean(self):
        revision = self.repository()
        self.watch_stamp()
        self.sb.prs(h.ready())
        r = self.sb.wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.sb.report())
        self.header_names_the_code_it_ran(self.sb.view(), revision, "no")
        self.assertIn("- %s2715 - " % LINK, self.sb.view())
        self.assertIn("holds seen: board only", self.sb.view())
        self.assertNotIn(NOTHING, self.sb.view())
        # the run report opens with the same header
        self.assertIn("Code revision: %s, dirty: no" % revision, "\n".join(self.sb.report().splitlines()[:8]))
        self.assertEqual([(x["number"], x["class"]) for x in self.sb.heartbeat()["lines"]], [(2715, "READY")])
        self.assertEqual(self.sb.heartbeat()["repos_read"], [h.RA])
        p = self.sb.scripts / "pr_shepherd.py"
        p.write_text(p.read_text() + "\n# edited\n")
        self.sb.wrapper()
        self.header_names_the_code_it_ran(self.sb.view(), revision, "yes")

    def test_what_the_producers_write_is_believed(self):
        # the control for every refused record: a list handed to the run, and one it derives itself
        for kw in ({}, {"repos": None}):
            with self.subTest(str(kw)):
                self.sb = h.Sandbox(self)
                self.watch_stamp()
                self.sb.prs(h.pr(checks=[{"name": "build", "status": "in_progress"}], merge_state="BLOCKED"))
                for named in ("CleanExpo/CARSI", "CleanExpo/Pi-Dev-Ops"):  # the wrapper names these itself
                    self.sb.prs(repo=named)
                r = self.sb.wrapper(**kw)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.sb.report())
                beat = self.sb.heartbeat()
                self.assertEqual((beat["complete"], beat["consecutive_nonzero"]), (True, 0), beat)

    def test_a_clean_cycle_with_nothing_for_the_founder_says_so(self):
        self.watch_stamp()
        self.sb.prs(h.pr(checks=[{"name": "build", "status": "in_progress"}], merge_state="BLOCKED"))
        r = self.sb.wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.sb.report())
        self.assertIn(NOTHING, self.sb.view())
        self.assertIn("- WAITING 1", self.sb.view())

    def test_a_failed_github_read_is_said_and_nothing_needs_you_is_not(self):
        self.watch_stamp()
        self.sb.prs(h.ready())
        self.sb.world["fail"] = ["pr list"]
        self.sb.save_world()
        r = self.sb.wrapper()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn(NOTHING, self.sb.view())
        self.assertIn("Could not read %s since" % h.RA, self.sb.view())
        self.assertEqual(self.sb.heartbeat()["repos_unknown"], [h.RA])
        self.assertEqual(self.sb.heartbeat()["exit"], 1)

    def test_only_the_last_cycle_folder_is_kept(self):
        self.watch_stamp()
        self.sb.prs(h.ready())
        self.sb.wrapper()
        first = [p.name for p in (self.sb.state / "cycle").iterdir()]
        time.sleep(1.1)
        self.sb.wrapper()
        second = [p.name for p in (self.sb.state / "cycle").iterdir()]
        self.assertEqual((len(first), len(second)), (1, 1))
        self.assertNotEqual(first, second)

    def test_a_paused_run_leaves_a_paused_heartbeat_and_no_view(self):
        self.sb.state.mkdir(parents=True)
        (self.sb.state / "PAUSE").touch()
        r = self.sb.wrapper()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.sb.heartbeat()["paused"], self.sb.heartbeat()["exit"]), (True, 0))
        self.assertEqual(self.sb.view(), "")

    def test_a_crashed_run_still_leaves_a_heartbeat(self):
        self.sb.edit("pr_shepherd_all.sh", 'say "PR shepherd run $STAMP"\n', 'say "PR shepherd run $STAMP"\nexit 7\n')
        r = self.sb.wrapper()
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertEqual(self.sb.heartbeat()["exit"], 7)

    def test_a_shepherd_run_raises_the_watcher_alarm_itself_when_the_stamp_is_missing(self):
        self.watcher_alarm_raised(self.sb)


class MutantsGoRed(Case):
    def test_saying_nothing_needs_you_after_a_failed_read(self):
        self.load(("pr_shepherd.py", "if clear and not (decisions or first or ready):",
                   "if not (decisions or first or ready):"))
        with self.assertRaisesRegex(AssertionError, "said although a read failed"):
            self.failed_reads_never_say_nothing_needs_you()

    def run_header(self, *edits):
        case = Wrapper("test_a_crashed_run_still_leaves_a_heartbeat")
        case.sb = h.Sandbox(self)
        for script, old, new in edits:
            case.sb.edit(script, old, new)
        revision = case.repository()
        case.sb.prs(h.ready())
        case.sb.wrapper()
        self.header_names_the_code_it_ran(case.sb.view(), revision, "no")

    def test_a_view_without_the_revision(self):
        with self.assertRaisesRegex(AssertionError, "Code revision"):
            self.run_header(("pr_shepherd.py", 'return (f"# Pull requests, {at_time(now)}", f"Code revision: '
                             '{here[\'revision\']}, dirty: {dirty}",', 'return (f"# Pull requests, {at_time(now)}", '
                             'f"Code: dirty: {dirty}",'))

    def test_a_view_without_the_dirty_flag(self):
        with self.assertRaisesRegex(AssertionError, "Code revision"):
            self.run_header(("pr_shepherd.py", "{here['revision']}, dirty: {dirty}", "{here['revision']}"))

    def test_a_wrapper_that_stops_calling_the_watcher_check_raises_no_alarm(self):
        sb = h.Sandbox(self)
        sb.edit("pr_shepherd_all.sh", 'out="$("$PY" "$SCRIPTS/shepherd_watch.py" --mac-check 2>&1)"', 'out=""')
        with self.assertRaisesRegex(AssertionError, r"\[\]"):
            self.watcher_alarm_raised(sb)


if __name__ == "__main__":
    strict_main.main()
