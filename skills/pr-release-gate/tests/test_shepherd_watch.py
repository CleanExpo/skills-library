"""The watcher of the pull-request shepherd (UNI-3748, spec 9.6, AC-23, engineering B3).

The real board scripts run against a temporary board; the Telegram sender, ssh, the board path
and the clock are stood in. Each threshold and stop is watched failing on a mutant of a copy
of shepherd_watch.py, named in this file. MiniInterpreter runs the watcher cases again under the
interpreter the Mini's 2-minute job really uses; it reads that job's file and fails without it.
"""
from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import plistlib
import pwd
import socket
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import pr_owner_harness as h
import strict_main

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
HEAD = "a" * 40
MINI_JOB = "Library/LaunchAgents/com.unitegroup.receipt-autopublish.plist"


def ago(minutes, now=NOW):
    return (now - datetime.timedelta(minutes=minutes)).isoformat()


def line(number=2715, cls="RULING NEEDED", head=HEAD, repo=h.RA, **extra):
    return dict({"repo": repo, "number": number, "class": cls, "head": head}, **extra)


def beat(sb, ended=0, good=0, failed=0, paused=False, now=NOW, **extra):
    folder = sb.ops / "pr-owner"
    folder.mkdir(exist_ok=True)
    body = dict({"ended_at": ago(ended, now), "last_ok_at": None if good is None else ago(good, now),
                 "consecutive_nonzero": failed, "paused": paused, "lines": [], "repos_unknown": []}, **extra)
    (folder / "heartbeat.json").write_text(json.dumps(body))


class Case(unittest.TestCase):
    def sandbox(self):
        return h.Sandbox(self)

    def load(self, sb):
        return sb.load(self, "board_outbox", "shepherd_watch")[1]

    def texts(self, sb):
        return [m["text"] for m in sb.messages()]

    def run_watch(self, watcher, now=NOW):
        self.assertEqual(watcher.watch(now), 0)

    def later(self, minutes):
        return NOW + datetime.timedelta(minutes=minutes)

    def telegram(self, sb, mode):
        (sb.root / "telegram.mode").write_text(mode)


# ---- the scenarios: each is also run against the mutant that removes what it checks --------

def missing_heartbeat(case, sb):
    case.run_watch(case.load(sb))
    case.assertEqual(len(case.texts(sb)), 1, "a missing heartbeat did not alarm")
    case.assertIn("left no heartbeat", case.texts(sb)[0])


def unreadable_heartbeat(case, sb):
    (sb.ops / "pr-owner").mkdir()
    w = case.load(sb)
    for body in ('{"ended_at": "2026-1', "[]", '{"ended_at": "soon", "consecutive_nonzero": 0, "paused": false}'):
        (sb.ops / "pr-owner/heartbeat.json").write_text(body)
        (sb.state / "watch-state.json").unlink(missing_ok=True)
        before = len(case.texts(sb))
        case.run_watch(w)
        case.assertEqual(len(case.texts(sb)), before + 1, "an unreadable heartbeat did not alarm: " + body)
        case.assertIn("cannot be read", case.texts(sb)[-1])


def stale_heartbeat(case, sb):
    w = case.load(sb)
    beat(sb, ended=64, good=64)
    case.run_watch(w)
    case.assertEqual(case.texts(sb), [])
    beat(sb, ended=66, good=0)
    case.run_watch(w)
    case.assertEqual(len(case.texts(sb)), 1, "a stale heartbeat did not alarm")
    case.assertIn("has not reported since", case.texts(sb)[0])


def stale_success(case, sb):
    w = case.load(sb)
    beat(sb, good=64, failed=1)
    case.run_watch(w)
    case.assertEqual(case.texts(sb), [])
    beat(sb, good=66, failed=1)
    case.run_watch(w)
    case.assertEqual(len(case.texts(sb)), 1, "65 minutes without a clean run did not alarm")
    case.assertIn("no clean run", case.texts(sb)[0])


def three_failures(case, sb):
    w = case.load(sb)
    beat(sb, failed=2)
    case.run_watch(w)
    case.assertEqual(case.texts(sb), [])
    beat(sb, failed=3)
    case.run_watch(w)
    case.assertEqual(len(case.texts(sb)), 1, "three failed runs did not alarm")
    case.assertIn("failed 3 runs", case.texts(sb)[0])


def paused_file_stops_messages(case, sb):
    (sb.ops / "pr-owner").mkdir()
    (sb.ops / "pr-owner/PAUSE").write_text("")
    w = case.load(sb)
    case.run_watch(w)
    case.assertEqual(case.texts(sb), [], "a paused watcher sent a message")
    stamp = json.loads((sb.ops / "pr-owner/watch.json").read_text())
    case.assertEqual((stamp["paused"], stamp["at"]), (True, NOW.isoformat()))


def twelve_a_day(case, sb):
    w = case.load(sb)
    for n in range(20):
        beat(sb, lines=[line(head="%040x" % n)])
        case.run_watch(w)
    case.assertEqual(len(case.texts(sb)), 12, "more than twelve messages left in one day")
    tomorrow = NOW + datetime.timedelta(days=1)
    beat(sb, now=tomorrow, lines=[line(head="f" * 40)])
    case.run_watch(w, tomorrow)
    case.assertEqual(len(case.texts(sb)), 13)


def failed_delivery_is_not_recorded(case, sb):
    w = case.load(sb)
    case.telegram(sb, "fail")
    beat(sb, failed=3)
    case.run_watch(w)
    case.assertNotIn("MAC-PR-OWNER-ALERT-DELIVERY", sb.rows())
    case.run_watch(w, case.later(2))
    case.assertIn("MAC-PR-OWNER-ALERT-DELIVERY", sb.rows(), "an undelivered alarm was recorded as sent")
    row = sb.rows()["MAC-PR-OWNER-ALERT-DELIVERY"]
    case.assertEqual((row["status"], row["needs_phill"]), ("todo", True))
    case.telegram(sb, "ok")
    case.run_watch(w, case.later(4))
    case.assertEqual([m["mode"] for m in sb.messages()], ["fail", "fail", "ok"],
                     "an undelivered alarm was recorded as sent")
    case.assertEqual(sb.rows()["MAC-PR-OWNER-ALERT-DELIVERY"]["status"], "superseded")
    case.run_watch(w, case.later(6))
    case.assertEqual(len(sb.messages()), 3)


class Watcher(Case):
    def test_a_good_heartbeat_sends_nothing_and_the_run_is_stamped(self):
        sb = self.sandbox()
        beat(sb)
        self.run_watch(self.load(sb))
        self.assertEqual(self.texts(sb), [])
        stamp = json.loads((sb.ops / "pr-owner/watch.json").read_text())
        self.assertEqual((stamp["paused"], stamp["at"]), (False, NOW.isoformat()))
        for key in ("revision", "dirty", "interpreter", "host"):
            self.assertIn(key, stamp)

    def test_missing_heartbeat_alarms(self):
        missing_heartbeat(self, self.sandbox())

    def test_unreadable_heartbeat_alarms(self):
        unreadable_heartbeat(self, self.sandbox())

    def test_stale_heartbeat_alarms_after_65_minutes(self):
        stale_heartbeat(self, self.sandbox())

    def test_no_clean_run_for_65_minutes_alarms(self):
        stale_success(self, self.sandbox())

    def test_three_failed_runs_in_a_row_alarm(self):
        three_failures(self, self.sandbox())

    def test_a_shepherd_that_has_never_had_a_clean_run_alarms_after_65_minutes(self):
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, good=None, failed=1)
        self.run_watch(w)
        self.assertEqual(self.texts(sb), [])
        beat(sb, good=None, failed=2, now=self.later(66))
        self.run_watch(w, self.later(66))
        self.assertIn("no clean run", self.texts(sb)[0])

    def test_a_fresh_paused_heartbeat_is_quiet_and_a_stopped_one_is_not(self):
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, good=600, failed=9, paused=True)
        self.run_watch(w)
        self.assertEqual(self.texts(sb), [])
        beat(sb, ended=90, good=600, failed=9, paused=True)
        self.run_watch(w)
        self.assertEqual(len(self.texts(sb)), 1)
        self.assertIn("has not reported", self.texts(sb)[0])
        self.assertNotIn("failed 9", self.texts(sb)[0])

    def test_each_condition_is_sent_on_its_own_repeated_daily_and_cleared(self):
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, good=90)
        self.run_watch(w)
        beat(sb, ended=90, good=90)
        self.run_watch(w, self.later(2))  # a stale heartbeat is not folded into the older alarm
        self.assertEqual(len(self.texts(sb)), 2)
        self.assertIn("has not reported", self.texts(sb)[1])
        self.run_watch(w, self.later(4))
        self.assertEqual(len(self.texts(sb)), 2)
        self.run_watch(w, self.later(25 * 60))
        self.assertEqual(len(self.texts(sb)), 3)
        self.assertEqual(self.texts(sb)[2].count("ALARM"), 2)
        beat(sb, now=self.later(25 * 60 + 2))
        self.run_watch(w, self.later(25 * 60 + 2))
        self.assertEqual(self.texts(sb)[3].count("ALL CLEAR"), 2)
        self.run_watch(w, self.later(25 * 60 + 4))
        self.assertEqual(len(self.texts(sb)), 4)

    def test_not_being_able_to_look_is_not_an_all_clear(self):
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, failed=3)
        self.run_watch(w)
        (sb.ops / "pr-owner/heartbeat.json").write_text("{cut")
        self.run_watch(w, self.later(2))
        self.assertNotIn("ALL CLEAR", "".join(self.texts(sb)))

    def test_founder_lines_are_sent_once_for_each_change_of_the_set(self):
        sb = self.sandbox()
        w = self.load(sb)
        first = [line(), line(2713, "READY, DO FIRST", step="Add the setting", title="SECRET TITLE")]
        beat(sb, lines=first)
        self.run_watch(w)
        beat(sb, lines=list(reversed(first)))
        self.run_watch(w)
        self.assertEqual(len(self.texts(sb)), 1)
        text = self.texts(sb)[0]
        for wanted in ("RULING NEEDED: CleanExpo/RestoreAssist #2715",
                       "https://github.com/CleanExpo/RestoreAssist/pull/2713", "(first: Add the setting)"):
            self.assertIn(wanted, text)
        self.assertNotIn("SECRET TITLE", text)
        beat(sb, lines=[line(head="b" * 40), first[1]])
        self.run_watch(w)
        self.assertEqual(len(self.texts(sb)), 2)
        beat(sb)
        self.run_watch(w)
        self.assertIn("No pull request on the last list", self.texts(sb)[2])

    def test_a_repository_or_pull_request_that_was_not_read_is_not_reported_gone(self):
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, lines=[line()])
        self.run_watch(w)
        for unread in ({"repos_unknown": [h.RA]}, {"unknown_prs": [[h.RA, 2715]]}):
            beat(sb, **unread)
            self.run_watch(w)
        self.assertEqual(len(self.texts(sb)), 1)

    def test_lines_are_not_sent_from_a_stale_or_paused_heartbeat(self):
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, paused=True, lines=[line()])
        self.run_watch(w)
        self.assertEqual(self.texts(sb), [])
        beat(sb, ended=90, good=90, lines=[line()])
        self.run_watch(w)
        self.assertNotIn("#2715", "".join(self.texts(sb)))

    def test_the_pause_file_beside_the_board_stops_every_message(self):
        paused_file_stops_messages(self, self.sandbox())

    def test_no_more_than_twelve_messages_leave_in_a_day(self):
        twelve_a_day(self, self.sandbox())

    def test_a_state_that_cannot_be_written_sends_nothing(self):
        sb = self.sandbox()
        w = self.load(sb)
        sb.state.mkdir(parents=True)
        sb.state.chmod(0o500)
        with self.assertRaises(OSError):
            w.watch(NOW)
        self.assertEqual(self.texts(sb), [])
        self.assertFalse((sb.ops / "pr-owner/watch.json").exists())

    def test_a_record_lost_after_delivery_cannot_pass_the_daily_limit(self):
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, failed=3)
        real_save, real_deliver, left = w.save_state, w.deliver, []

        def delivering(text):
            result = real_deliver(text)
            left.append(text)
            return result

        def lost_after_delivery(path, state):
            if left:
                left.clear()
                raise OSError(28, "No space left on device")
            real_save(path, state)
        lost = 0
        with mock.patch.object(w, "save_state", lost_after_delivery), mock.patch.object(w, "deliver", delivering):
            for _ in range(20):
                try:
                    w.watch(NOW)
                except OSError:
                    lost += 1
        self.assertEqual((lost, len(self.texts(sb))), (12, 12))

    def test_an_undelivered_message_is_not_recorded_and_two_failures_raise_a_card(self):
        failed_delivery_is_not_recorded(self, self.sandbox())

    def test_holds_queued_on_this_machine_are_replayed_unless_paused(self):
        sb = self.sandbox()
        w = self.load(sb)
        sb.flag("ssh.down")
        ok, msg = w.board_outbox.hold(h.RA, 2715, HEAD, "review", "https://example.test/r", "captain")
        self.assertFalse(ok, msg)
        sb.flag("ssh.down", False)
        (sb.ops / "pr-owner").mkdir()
        (sb.ops / "pr-owner/PAUSE").write_text("")
        self.run_watch(w)
        self.assertNotIn("PR-OWNER-CLEANEXPO-RESTOREASSIST-2715", sb.rows())
        (sb.ops / "pr-owner/PAUSE").unlink()
        beat(sb)
        self.run_watch(w)
        self.assertIn("PR-OWNER-CLEANEXPO-RESTOREASSIST-2715", sb.rows())

    def test_away_from_the_board_host_the_watch_fails_loudly(self):
        sb = self.sandbox()
        sb.edit("board_outbox.py", "BOARD = %r" % str(sb.board), "BOARD = %r" % str(sb.root / "no/such/jobs.json"))
        self.assertEqual(self.load(sb).watch(NOW), 1)

    def test_the_test_message_is_labelled_and_exits_0_only_on_delivery(self):
        sb = self.sandbox()
        r = sb.py("shepherd_watch.py", "--test-message")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.texts(sb)[0].startswith("TEST message"))
        self.telegram(sb, "noenv")
        self.assertEqual(sb.py("shepherd_watch.py", "--test-message").returncode, 1)
        self.telegram(sb, "ok")
        (sb.ops / "pr-owner").mkdir(exist_ok=True)
        (sb.ops / "pr-owner/PAUSE").write_text("")
        self.assertEqual(sb.py("shepherd_watch.py", "--test-message").returncode, 1)
        self.assertEqual(len(self.texts(sb)), 2)


class MutantsGoRed(Case):
    def red(self, scenario, old, new):
        sb = self.sandbox()
        sb.edit("shepherd_watch.py", old, new)
        with self.assertRaises(AssertionError):
            scenario(self, sb)

    def test_without_the_missing_alarm(self):
        self.red(missing_heartbeat, 'return None, {"heartbeat": "the shepherd has left no heartbeat"}',
                 "return None, {}")

    def test_without_the_unreadable_alarm(self):
        self.red(unreadable_heartbeat, 'return None, {"heartbeat": "the shepherd\'s heartbeat cannot be read"}',
                 "return None, {}")

    def test_without_the_stale_threshold(self):
        self.red(stale_heartbeat, "if now - ended > STALE else False", "if False else False")

    def test_without_the_clean_run_threshold(self):
        self.red(stale_success, "if now - since > STALE else False", "if False else False")

    def test_without_the_failed_runs_threshold(self):
        self.red(three_failures, "if failed >= FAILED_RUNS else False", "if False else False")

    def test_without_the_pause_file(self):
        self.red(paused_file_stops_messages, "if os.path.lexists(paused_file()):\n        stamp(",
                 "if False:\n        stamp(")

    def test_without_the_daily_limit(self):
        self.red(twelve_a_day, "if count >= DAY_CAP:", "if False:")

    def test_recording_an_undelivered_message_as_sent(self):
        self.red(failed_delivery_is_not_recorded, "        if ok:\n            for record_sent",
                 "        if True:\n            for record_sent")


# ---- the shepherd's machine looks at the watcher ------------------------------------------

def watch_stamp(sb, minutes, now=NOW):
    (sb.ops / "pr-owner").mkdir(exist_ok=True)
    (sb.ops / "pr-owner/watch.json").write_text(json.dumps({"at": ago(minutes, now), "paused": False}))


def no_stamp_alarms(case, sb):
    w = case.load(sb)
    case.assertEqual(w.mac_check(NOW), 0)
    case.assertEqual(len(case.texts(sb)), 1, "a missing watcher stamp raised no alarm")
    case.assertIn("watch.json", case.texts(sb)[0])


class MacbookAlarm(Case):
    def test_a_missing_stamp_alarms_once_a_day(self):
        sb = self.sandbox()
        no_stamp_alarms(self, sb)
        w = sys.modules["shepherd_watch"]
        w.mac_check(self.later(30))
        self.assertEqual(len(self.texts(sb)), 1)
        w.mac_check(self.later(25 * 60))
        self.assertEqual(len(self.texts(sb)), 2)

    def test_a_stamp_over_65_minutes_old_alarms_and_a_fresh_one_clears_it(self):
        sb = self.sandbox()
        w = self.load(sb)
        watch_stamp(sb, 64)
        w.mac_check(NOW)
        self.assertEqual(self.texts(sb), [])
        watch_stamp(sb, 66)
        w.mac_check(NOW)
        self.assertIn("has not run since", self.texts(sb)[0])
        watch_stamp(sb, 0)
        w.mac_check(NOW)
        w.mac_check(NOW)
        self.assertEqual(len(self.texts(sb)), 2)
        self.assertIn("ALL CLEAR", self.texts(sb)[1])

    def test_only_a_confirmed_delivery_is_recorded(self):
        sb = self.sandbox()
        w = self.load(sb)
        self.telegram(sb, "fail")
        w.mac_check(NOW)
        self.assertNotIn("MAC-PR-OWNER-WATCHER-STALE", sb.rows())
        w.mac_check(self.later(30))
        row = sb.rows()["MAC-PR-OWNER-WATCHER-STALE"]
        self.assertEqual((row["status"], row["needs_phill"]), ("todo", True))
        self.telegram(sb, "ok")
        w.mac_check(self.later(60))
        self.assertEqual([m["mode"] for m in sb.messages()], ["fail", "fail", "ok"])
        watch_stamp(sb, 0, self.later(90))
        w.mac_check(self.later(90))
        self.assertEqual(sb.rows()["MAC-PR-OWNER-WATCHER-STALE"]["status"], "superseded")

    def test_with_no_sender_a_card_for_the_founder_goes_up_at_once(self):
        for how in ("noenv", "gone"):
            with self.subTest(how):
                sb = self.sandbox()
                if how == "gone":
                    (sb.skills / "guardian/scripts/jev-cap-watcher.py").unlink()
                else:
                    self.telegram(sb, "noenv")
                r = sb.py("shepherd_watch.py", "--mac-check")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIs(sb.rows()["MAC-PR-OWNER-WATCHER-STALE"]["needs_phill"], True)

    def test_a_board_that_cannot_be_read_alarms_only_after_65_minutes(self):
        for seen in (True, False):
            with self.subTest(seen=seen):
                sb = self.sandbox()
                w = self.load(sb)
                if seen:
                    watch_stamp(sb, 0)
                    w.mac_check(NOW)
                sb.flag("ssh.down")
                w.mac_check(NOW)
                w.mac_check(self.later(60))
                self.assertEqual(self.texts(sb), [])
                w.mac_check(self.later(66))
                self.assertEqual(len(self.texts(sb)), 1)
                self.assertIn("cannot be read", self.texts(sb)[0])


class MacbookAlarmMutantGoesRed(Case):
    def test_a_shepherd_that_skips_the_check_raises_no_alarm(self):
        sb = self.sandbox()
        sb.edit("shepherd_watch.py", "    wrong = watcher_state(state, now)\n", "    wrong = False\n")
        with self.assertRaisesRegex(AssertionError, "raised no alarm"):
            no_stamp_alarms(self, sb)


# ---- the founder's one-shot test request, fired after merge (UNI-3768) ---------------------

def ask_for_a_test(sb):
    sb.state.mkdir(parents=True, exist_ok=True)
    (sb.state / "send-test-once").write_text("")
    return sb.state / "send-test-once"


def one_request_one_message(case, sb):
    watch_stamp(sb, 0)
    w = case.load(sb)
    request = ask_for_a_test(sb)
    case.assertEqual(w.mac_check(NOW), 0)
    case.assertEqual(w.mac_check(case.later(30)), 0)
    sent = case.texts(sb)
    case.assertEqual(len(sent), 1, "one request did not send exactly once: %r" % sent)
    case.assertIn("TEST message from the scheduled pull-request shepherd job on %s" % socket.gethostname(), sent[0])
    case.assertIn(w.said(NOW), sent[0])
    case.assertIn("Phill, please say that it arrived", sent[0])
    case.assertFalse(request.exists())


class TestRequest(Case):
    def test_a_request_sends_exactly_one_labelled_message_across_two_checks(self):
        one_request_one_message(self, self.sandbox())

    def test_no_request_sends_nothing(self):
        sb = self.sandbox()
        watch_stamp(sb, 0)
        w = self.load(sb)
        w.mac_check(NOW)
        w.mac_check(self.later(30))
        self.assertEqual(sb.messages(), [])

    def test_a_request_that_cannot_be_removed_sends_nothing(self):
        sb = self.sandbox()
        watch_stamp(sb, 0)
        (sb.state / "send-test-once").mkdir(parents=True)  # no unlink removes a folder
        r = sb.py("shepherd_watch.py", "--mac-check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("test request: NOT delivered", r.stdout)
        self.assertIn("could not be removed", r.stdout)
        self.assertEqual(sb.messages(), [])

    def test_a_failed_delivery_is_said_and_not_repeated(self):
        sb = self.sandbox()
        watch_stamp(sb, 0, datetime.datetime.now(UTC))
        request = ask_for_a_test(sb)
        self.telegram(sb, "fail")
        r = sb.py("shepherd_watch.py", "--mac-check")
        self.assertIn("test request: NOT delivered", r.stdout, r.stdout + r.stderr)
        self.telegram(sb, "ok")
        again = sb.py("shepherd_watch.py", "--mac-check")
        self.assertNotIn("test request", again.stdout)
        self.assertEqual([m["mode"] for m in sb.messages()], ["fail"])
        self.assertFalse(request.exists())
        self.assertNotIn("MAC-PR-OWNER-WATCHER-STALE", sb.rows())

    def test_a_request_neither_hides_nor_changes_the_stale_watcher_alarm(self):
        sb = self.sandbox()
        watch_stamp(sb, 66)
        w = self.load(sb)
        ask_for_a_test(sb)
        w.mac_check(NOW)
        self.assertEqual([t.split("\n")[1].split(" ")[0] for t in self.texts(sb)], ["ALARM:", "TEST"])
        w.mac_check(self.later(30))  # the alarm is still recorded as sent, so it is not repeated
        self.assertEqual(len(self.texts(sb)), 2)
        watch_stamp(sb, 0, self.later(60))
        w.mac_check(self.later(60))
        self.assertIn("ALL CLEAR", self.texts(sb)[2])

    def test_the_last_message_of_the_day_goes_to_the_alarm_not_the_test(self):
        sb = self.sandbox()
        watch_stamp(sb, 66)
        w = self.load(sb)
        ask_for_a_test(sb)
        (sb.state / "watch-alarm.json").write_text(
            json.dumps({"day": NOW.astimezone().date().isoformat(), "count": 11}))
        with contextlib.redirect_stdout(io.StringIO()) as said:
            w.mac_check(NOW)
        self.assertEqual(len(self.texts(sb)), 1)
        self.assertIn("ALARM:", self.texts(sb)[0])
        self.assertIn("test request: NOT delivered: the daily limit", said.getvalue())

    def test_the_scheduled_wrapper_answers_a_request_once(self):
        sb = self.sandbox()
        sb.prs()
        watch_stamp(sb, 0, datetime.datetime.now(UTC))
        ask_for_a_test(sb)
        r = sb.wrapper()
        self.assertIn("shepherd_watch: test request: delivered", sb.report(), r.stdout + r.stderr)
        watch_stamp(sb, 0, datetime.datetime.now(UTC))
        sb.wrapper()
        self.assertEqual(len([t for t in self.texts(sb) if "TEST message" in t]), 1, self.texts(sb))


class TestRequestMutantsGoRed(Case):
    def red(self, old, new, why):
        sb = self.sandbox()
        sb.edit("shepherd_watch.py", old, new)
        with self.assertRaisesRegex(AssertionError, why):
            one_request_one_message(self, sb)

    def test_a_request_that_is_left_in_place_sends_every_cycle(self):
        self.red("        request.unlink()\n", "        os.lstat(request)\n", "did not send exactly once")

    def test_without_the_call_a_request_sends_nothing(self):
        self.red("    test_once(state, path, now)\n", "", "did not send exactly once")


# ---- the Mini's 2-minute publisher job starts the watcher ----------------------------------

# a stand-in watcher in the sandbox's copy: it notes how much GitHub had been asked when it ran
STAND_IN_WATCHER = '''import os, subprocess, sys, time
ROOT = %r
with open(ROOT + "/watcher.ran", "a") as f:
    asked = len(open(ROOT + "/gh.log").readlines()) if os.path.exists(ROOT + "/gh.log") else 0
    f.write("%%d\\n" %% asked)
'''
HANGS = '''child = subprocess.Popen(["/bin/sleep", "600"])
with open(ROOT + "/hang.pids", "a") as f:
    f.write("%d\\n" % child.pid)
time.sleep(600)
'''
CALL = "    start_watcher()\n    try:\n        sys.exit(main())\n"


class Publisher(Case):
    def publisher(self, behaviour="", edits=()):
        sb = self.sandbox()
        for repo in (h.RA, "CleanExpo/Unite-Group", "CleanExpo/skills-library", "CleanExpo/Synthex"):
            sb.prs(repo=repo)
        (sb.scripts / "shepherd_watch.py").write_text(STAND_IN_WATCHER % str(sb.root) + behaviour)
        for old, new in edits:
            sb.edit("receipt_autopublish.py", old, new)
        return sb

    def publish(self, sb):
        try:
            return sb.py("receipt_autopublish.py", timeout=40)
        except subprocess.TimeoutExpired:
            self.fail("the publisher was still waiting for the watcher after 40 s")

    def ran_first(self, sb):
        self.assertEqual(sb.log("watcher.ran"), ["0"], "the watcher did not run once, before publishing")

    def runs_when_the_pass_raises(self, sb):
        sb.world["fail"] = ["api user"]
        sb.save_world()
        r = self.publish(sb)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("ERROR", r.stdout)
        self.ran_first(sb)

    def a_module_caller_starts_nothing(self, sb):
        publisher = sb.load(self, "receipt_autopublish")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(publisher.main(), 0)
        self.assertEqual(sb.log("watcher.ran"), [], "main() called as a module started the watcher")

    def a_hung_watcher_is_stopped(self, sb):
        r = self.publish(sb)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("WATCHER stopped after 3 s", r.stdout)
        self.assertEqual(sb.hung_children(), [])
        self.assertTrue(sb.log("gh.log"), "nothing was published after the watcher was stopped")


class PublisherStartsWatcher(Publisher):
    def test_the_watcher_runs_once_before_publishing(self):
        sb = self.publisher()
        r = self.publish(sb)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.ran_first(sb)

    def test_the_watcher_runs_when_the_publish_pass_raises(self):
        self.runs_when_the_pass_raises(self.publisher())

    def test_a_watcher_that_fails_or_is_missing_changes_nothing_about_publishing(self):
        quiet = self.publisher()
        base = self.publish(quiet)
        self.assertEqual(base.returncode, 0, base.stdout + base.stderr)
        for how in ("fails", "missing"):
            with self.subTest(how):
                sb = self.publisher("sys.exit(3)\n")
                if how == "missing":
                    (sb.scripts / "shepherd_watch.py").unlink()
                r = self.publish(sb)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("WATCHER exit %d" % (3 if how == "fails" else 2), r.stdout)
                self.assertEqual(sorted(sb.log("gh.log")), sorted(quiet.log("gh.log")))

    def test_a_watcher_that_hangs_is_stopped_with_what_it_started(self):
        self.a_hung_watcher_is_stopped(self.publisher(HANGS, [("WATCHER_LIMIT = 60", "WATCHER_LIMIT = 3")]))

    def test_main_called_as_a_module_starts_no_watcher(self):
        self.a_module_caller_starts_nothing(self.publisher())

    def test_the_real_watcher_leaves_its_stamp_when_the_publisher_job_runs(self):
        sb = self.sandbox()
        for repo in (h.RA, "CleanExpo/Unite-Group", "CleanExpo/skills-library", "CleanExpo/Synthex"):
            sb.prs(repo=repo)
        r = self.publish(sb)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((sb.ops / "pr-owner/watch.json").is_file(), r.stdout + r.stderr)


class PublisherStartsWatcherMutantsGoRed(Publisher):
    def test_without_the_call_the_watcher_never_runs(self):
        sb = self.publisher(edits=[(CALL, "    try:\n        sys.exit(main())\n")])
        self.publish(sb)
        with self.assertRaisesRegex(AssertionError, "did not run once"):
            self.ran_first(sb)

    def test_a_watcher_started_after_publishing_is_lost_when_the_pass_raises(self):
        sb = self.publisher(edits=[(CALL, "    try:\n        code = main()\n        start_watcher()\n"
                                    "        sys.exit(code)\n")])
        with self.assertRaisesRegex(AssertionError, "did not run once"):
            self.runs_when_the_pass_raises(sb)

    def test_a_watcher_started_inside_main_runs_for_every_module_caller(self):
        sb = self.publisher(edits=[("    STATE_DIR.mkdir(parents=True, exist_ok=True)\n    actor",
                                    "    STATE_DIR.mkdir(parents=True, exist_ok=True)\n    start_watcher()\n    actor")])
        with self.assertRaisesRegex(AssertionError, "as a module started the watcher"):
            self.a_module_caller_starts_nothing(sb)

    def test_without_the_limit_a_hung_watcher_holds_publishing(self):
        sb = self.publisher(HANGS, [("p.wait(WATCHER_LIMIT)", "p.wait()")])
        with self.assertRaisesRegex(AssertionError, "still waiting for the watcher"):
            self.a_hung_watcher_is_stopped(sb)


class MiniInterpreter(unittest.TestCase):
    """The alarm path runs only when something is wrong, so a fault in it under the Mini's own
    interpreter would send nothing and show nothing."""

    def test_the_watcher_cases_pass_under_the_interpreter_of_the_two_minute_job(self):
        job = Path(pwd.getpwuid(os.getuid()).pw_dir) / MINI_JOB
        try:
            interpreter = plistlib.loads(job.read_bytes())["ProgramArguments"][0]
        except Exception as exc:
            self.fail("the 2-minute job file could not be read, so its interpreter is untested: %s" % exc)
        r = subprocess.run([interpreter, str(Path(__file__).resolve()), "Watcher", "MacbookAlarm", "TestRequest",
                            "PublisherStartsWatcher"],
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, interpreter + "\n" + r.stderr[-4000:])


if __name__ == "__main__":
    strict_main.main()
