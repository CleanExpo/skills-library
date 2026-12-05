"""The watcher of the pull-request shepherd (UNI-3748, spec 9.6, AC-23, engineering B3).

The real board scripts run against a temporary board; the Telegram sender, ssh, the board path
and the clock are stood in. Each threshold and stop is watched failing on a mutant of a copy
of shepherd_watch.py, named in this file. MiniInterpreter runs the watcher cases again under the
interpreter the Mini's 2-minute job really uses; it reads that job's file and fails without it.
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import io
import json
import os
import plistlib
import pwd
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

import pr_owner_harness as h
import strict_main

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
HEAD = "a" * 40
OTHER_REPO = "CleanExpo/Synthex"
MINI_JOB = "Library/LaunchAgents/com.unitegroup.receipt-autopublish.plist"


def ago(minutes, now=NOW):
    return (now - datetime.timedelta(minutes=minutes)).isoformat()


def line(number=2715, cls="RULING NEEDED", head=HEAD, repo=h.RA, **extra):
    return dict({"repo": repo, "number": number, "class": cls, "head": head}, **extra)


def beat(sb, ended=0, good=0, failed=0, paused=False, now=NOW, **extra):
    folder = sb.ops / "pr-owner"
    folder.mkdir(exist_ok=True)
    body = dict({"ended_at": ago(ended, now), "last_ok_at": None if good is None else ago(good, now),
                 "consecutive_nonzero": failed, "paused": paused, "lines": [], "repos_unknown": [],
                 "repos_read": [h.RA], "repos_dropped": [], "unknown_prs": [], "complete": True}, **extra)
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
        self.red(stale_success, 'if now - since > STALE:\n        found["success"]',
                 'if False:\n        found["success"]')

    def test_without_the_failed_runs_threshold(self):
        self.red(three_failures, 'if failed >= FAILED_RUNS:\n        found["failures"]',
                 'if False:\n        found["failures"]')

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
        watch_stamp(sb, 0, datetime.datetime.now(UTC))  # the script reads the real clock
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


# ---- the second review's findings, each by kind (UNI-3748 1b) ------------------------------


def today(now=NOW):
    return now.astimezone().date().isoformat()


def counted(count, **kw):
    return dict({"day": today(), "count": count}, **kw)


def state_file(sb, name, body):
    sb.state.mkdir(parents=True, exist_ok=True)
    (sb.state / name).write_text(body if isinstance(body, str) else json.dumps(body))


def unbroken(case, call, *args):
    """What the call answers. A watcher that crashes has failed the case, whatever it raised."""
    try:
        return call(*args)
    except Exception as exc:
        case.fail("the watcher crashed: %r" % exc)


# a message is the line as it is written: any change to that text is a new message

def changed_step_is_sent(case, sb):
    w = case.load(sb)
    for step in ("rotate key A", "rotate key B"):
        beat(sb, lines=[line(cls="READY, DO FIRST", step=step)])
        case.run_watch(w)
        case.run_watch(w)
    case.assertEqual(len(case.texts(sb)), 2, "a changed step was not sent")
    case.assertIn("(first: rotate key B)", case.texts(sb)[1])


def every_line_leaves(case, sb):
    """25 lines, 20 to a message: a line is held as sent only when it has been written out."""
    w = case.load(sb)
    lines = [line(n, "READY, DO FIRST", step="step %d" % n) for n in range(100, 125)]
    beat(sb, lines=lines)
    for _ in range(4):
        case.run_watch(w)
    sent = "".join(case.texts(sb))
    case.assertEqual([n for n in range(100, 125) if "(first: step %d)" % n not in sent], [],
                     "a line was held as sent without being written in any message")
    case.assertEqual(len(case.texts(sb)), 2)
    lines[-1] = line(124, "READY, DO FIRST", step="a new ruling")
    beat(sb, lines=lines)
    case.run_watch(w)
    case.run_watch(w)
    case.assertEqual(len(case.texts(sb)), 3)
    case.assertIn("a new ruling", case.texts(sb)[2], "a changed line past the twentieth did not leave")


class MessageIdentity(Case):
    def test_a_changed_founder_step_on_the_same_head_is_sent_again(self):
        changed_step_is_sent(self, self.sandbox())

    def test_a_line_past_the_twentieth_is_not_held_as_sent_until_it_has_left(self):
        every_line_leaves(self, self.sandbox())


# one lock for each state file, from the read to the last save

def together(case, w, *calls):
    """Run the calls at once, holding each just after it has read its record until the others
    have read theirs, or for 2 s when they cannot (which is what a lock does)."""
    meet = threading.Barrier(len(calls))
    real = w.load_state

    def read_then_meet(*args):
        state = real(*args)
        try:
            meet.wait(2)
        except threading.BrokenBarrierError:
            pass
        return state
    failures = []

    def run(call):
        try:
            call()
        except BaseException as exc:  # shown by the assertion below
            failures.append(exc)
    with mock.patch.object(w, "load_state", read_then_meet), contextlib.redirect_stdout(io.StringIO()):
        threads = [threading.Thread(target=run, args=(c,), daemon=True) for c in calls]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
    case.assertEqual((failures, [t.is_alive() for t in threads]), ([], [False] * len(calls)))


def two_watches_at_the_cap(case, sb):
    w = case.load(sb)
    state_file(sb, "watch-state.json", counted(11))
    beat(sb, failed=3)
    together(case, w, lambda: w.watch(NOW), lambda: w.watch(NOW))
    case.assertEqual(len(case.texts(sb)), 1, "two runs at once passed the daily cap")


def a_watch_and_a_test_message(case, sb):
    w = case.load(sb)
    beat(sb, failed=3)
    together(case, w, lambda: w.watch(NOW), lambda: w.test_message(NOW))
    state = json.loads((sb.state / "watch-state.json").read_text())
    case.assertEqual((len(case.texts(sb)), state["count"]), (2, 2), "a message was sent and its count lost")
    case.assertIn("failures", state["conditions"], "the alarm's record was lost")


def two_mac_checks_at_the_cap(case, sb, request=False):
    w = case.load(sb)
    state_file(sb, "watch-alarm.json", counted(11))
    if request:
        watch_stamp(sb, 0)
        ask_for_a_test(sb)
    together(case, w, lambda: w.mac_check(NOW), lambda: w.mac_check(NOW))
    case.assertEqual(len(case.texts(sb)), 1, "two checks at once passed the daily cap")


class OneLockForEachRecord(Case):
    def test_two_watch_runs_at_once_cannot_pass_the_daily_cap(self):
        two_watches_at_the_cap(self, self.sandbox())

    def test_a_watch_run_and_a_test_message_lose_no_write(self):
        a_watch_and_a_test_message(self, self.sandbox())

    def test_two_checks_of_the_watcher_at_once_cannot_pass_the_daily_cap(self):
        two_mac_checks_at_the_cap(self, self.sandbox())

    def test_a_check_with_a_test_request_beside_another_cannot_pass_the_daily_cap(self):
        two_mac_checks_at_the_cap(self, self.sandbox(), request=True)

    def test_a_record_another_run_holds_sends_nothing_and_says_so(self):
        sb = self.sandbox()
        w = self.load(sb)
        sb.state.mkdir(parents=True)
        with open(sb.state / "watch-state.json.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            err = io.StringIO()
            with mock.patch.object(w, "LOCK_WAIT", 0.3, create=True), contextlib.redirect_stderr(err), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = unbroken(self, w.main, ["--test-message"])
        self.assertEqual((code, self.texts(sb)), (1, []))
        self.assertIn("another run still holds", err.getvalue())


# nothing read from disk is believed until it has been judged

FUTURE = -48 * 60  # minutes ago, so 48 hours ahead

BAD_BEATS = {
    "an unread pull request that is not [repository, number]": {"unknown_prs": [[["nested"], 1]]},
    "an unread pull request number as text": {"unknown_prs": [[h.RA, "1"]]},
    "unread pull requests that are no list": {"unknown_prs": 5},
    "unread repositories that are no list": {"repos_unknown": h.RA},
    "lines that are no list": {"lines": 5},
    "a line of the wrong shape": {"lines": [{"repo": 5}]},
    "a step that is not text": {"lines": [line(step=["x"])]},
    "a negative count of failures": {"consecutive_nonzero": -1},
    "a last clean run that is no time": {"last_ok_at": "yesterday"},
}


def alarms_as_unreadable(case, sb, w):
    code = unbroken(case, w.watch, NOW)
    case.assertEqual(code, 0)
    case.assertEqual(len(case.texts(sb)), 1, "a heartbeat that cannot be believed raised no alarm")
    case.assertIn("heartbeat cannot be read", case.texts(sb)[0])
    case.assertNotIn("ALL CLEAR", case.texts(sb)[0])
    case.assertTrue((sb.ops / "pr-owner/watch.json").is_file())


def future_heartbeat(case, sb):
    w = case.load(sb)
    beat(sb, ended=FUTURE, good=FUTURE)
    alarms_as_unreadable(case, sb, w)


def future_clean_run(case, sb):
    w = case.load(sb)
    beat(sb, good=FUTURE)
    alarms_as_unreadable(case, sb, w)


def nested_unknown_pr(case, sb):
    w = case.load(sb)
    beat(sb, unknown_prs=[[["nested"], 1]])
    alarms_as_unreadable(case, sb, w)


def future_watch_stamp(case, sb):
    w = case.load(sb)
    watch_stamp(sb, FUTURE)
    case.assertEqual(w.mac_check(NOW), 0)
    case.assertEqual(len(case.texts(sb)), 1, "a watcher stamp from the future raised no alarm")
    case.assertIn("no readable stamp", case.texts(sb)[0])
    case.assertNotIn("last_seen", json.loads((sb.state / "watch-alarm.json").read_text()))


class StoredDataIsJudged(Case):
    def test_a_heartbeat_from_the_future_alarms(self):
        future_heartbeat(self, self.sandbox())

    def test_a_clean_run_from_the_future_alarms(self):
        future_clean_run(self, self.sandbox())

    def test_a_watcher_stamp_from_the_future_alarms_and_is_not_kept_as_seen(self):
        future_watch_stamp(self, self.sandbox())

    def test_a_clock_four_minutes_ahead_is_believed(self):
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, ended=-4, good=-4)
        self.run_watch(w)
        watch_stamp(sb, -4)
        w.mac_check(NOW)
        self.assertEqual(self.texts(sb), [])

    def test_a_malformed_heartbeat_alarms_and_never_ends_the_run(self):
        for name, extra in BAD_BEATS.items():
            with self.subTest(name):
                sb = self.sandbox()
                w = self.load(sb)
                beat(sb, **extra)
                alarms_as_unreadable(self, sb, w)
        sb = self.sandbox()
        w = self.load(sb)
        (sb.ops / "pr-owner").mkdir()
        (sb.ops / "pr-owner/heartbeat.json").write_text("[" * 100000)
        alarms_as_unreadable(self, sb, w)

    def test_a_malformed_watcher_stamp_alarms_and_never_ends_the_check(self):
        for body in ("[]", "5", '{"at": 5}', '{"at": "2026-12-04T00:00:00"}', "[" * 100000):
            with self.subTest(body[:30]):
                sb = self.sandbox()
                w = self.load(sb)
                (sb.ops / "pr-owner").mkdir()
                (sb.ops / "pr-owner/watch.json").write_text(body)
                self.assertEqual(unbroken(self, w.mac_check, NOW), 0)
                self.assertEqual(len(self.texts(sb)), 1)

    def test_the_heartbeat_the_shepherd_really_writes_is_believed(self):
        sb = self.sandbox()
        sb.state.mkdir(parents=True)
        summary = sb.state / "summary.json"
        summary.write_text(json.dumps({"complete": True, "repos_read": [h.RA], "repos_dropped": [],
                                       "repos_unknown": ["the repository list"], "unknown_prs": [[h.RA, 9]],
                                       "lines": [line(), line(2713, "READY, DO FIRST", step="x")]}))
        r = sb.py("board_outbox.py", "beat", "--exit", "0", "--summary", str(summary))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        written = sb.heartbeat()
        self.assertIs(written["complete"], True, written)  # a whole summary is passed on as whole
        self.assertEqual([x["number"] for x in written["lines"]], [2715, 2713])
        # whole, but with something unread: believed, and still not counted as a clean run
        self.assertEqual((written["consecutive_nonzero"], written["last_ok_at"]), (1, None), written)
        w = self.load(sb)
        w.watch()
        w.watch()
        self.assertEqual(len(self.texts(sb)), 1, self.texts(sb))
        self.assertNotIn("ALARM", self.texts(sb)[0])
        self.assertNotIn("unreadable", self.texts(sb)[0])
        for number in ("2715", "2713"):
            self.assertIn(number, self.texts(sb)[0])


# a record that cannot be read never starts the day's count again

def bad_records():
    long_ago = ago(0)
    return {
        "cut off": '{"day": "%s", "cou' % today(),
        "empty": "",
        "a list": "[]",
        "a number": "5",
        "a count that is text": counted("12"),
        "a count below zero": counted(-50),
        "a count with no day": {"count": 12},
        "a day from the future": {"day": "2999-01-01", "count": 12},
        "conditions that are a list": counted(12, conditions=[]),
        "an alarm recorded as sent in the future": counted(
            12, conditions={"failures": {"since": long_ago, "sent_at": ago(FUTURE)}}),
        "sent in the future": counted(12, sent_at=ago(FUTURE)),
        "seen in the future": counted(12, last_seen=ago(FUTURE)),
        "unread since the future": counted(12, unread_since=ago(FUTURE)),
        "no success since the future": counted(12, no_success_since=ago(FUTURE)),
        "a line of the wrong shape": counted(12, lines=[{"repo": 1}]),
    }


def one_message_and_it_says_so(case, sb, body, name="watch-state.json"):
    original = body if isinstance(body, str) else json.dumps(body)
    sb.state.mkdir(parents=True, exist_ok=True)
    (sb.state / name).write_text(original)
    w = case.load(sb)
    for n in range(6):
        if name == "watch-state.json":
            beat(sb, failed=3, lines=[line(head="%040x" % n)], now=case.later(n))
            unbroken(case, w.watch, case.later(n))
        else:
            ask_for_a_test(sb)
            unbroken(case, w.mac_check, case.later(n))
    case.assertEqual(len(case.texts(sb)), 1, "an unreadable record let %d messages leave" % len(case.texts(sb)))
    case.assertIn("was unreadable", case.texts(sb)[0])
    kept = [p for p in sb.state.iterdir() if ".unreadable-" in p.name]
    case.assertEqual([p.read_text() for p in kept], [original], "the unreadable record was not kept")
    return w


def cut_off_record(case, sb):
    one_message_and_it_says_so(case, sb, bad_records()["cut off"])


class UnreadableRecord(Case):
    def test_an_unreadable_watch_record_lets_one_message_leave_that_day_and_says_why(self):
        for name, body in bad_records().items():
            with self.subTest(name):
                one_message_and_it_says_so(self, self.sandbox(), body)

    def test_an_unreadable_alarm_record_lets_one_message_leave_that_day_and_says_why(self):
        for name in ("cut off", "a list", "conditions that are a list", "sent in the future"):
            with self.subTest(name):
                one_message_and_it_says_so(self, self.sandbox(), bad_records()[name], "watch-alarm.json")

    def test_the_next_day_is_counted_from_nothing_again(self):
        sb = self.sandbox()
        w = one_message_and_it_says_so(self, sb, "[]")
        tomorrow = NOW + datetime.timedelta(days=1)
        beat(sb, now=tomorrow, failed=3, lines=[line(head="f" * 40)])
        w.watch(tomorrow)
        self.assertEqual(len(self.texts(sb)), 2)
        self.assertNotIn("was unreadable", self.texts(sb)[1])

    def test_it_is_said_even_when_there_is_nothing_else_to_say(self):
        for name, run in (("watch-state.json", "watch"), ("watch-alarm.json", "mac_check")):
            with self.subTest(run):
                sb = self.sandbox()
                state_file(sb, name, "{cut")
                beat(sb)
                watch_stamp(sb, 0)
                w = self.load(sb)
                getattr(w, run)(NOW)
                getattr(w, run)(NOW)
                self.assertEqual(len(self.texts(sb)), 1, "the unreadable record was not said, once")
                self.assertIn("was unreadable", self.texts(sb)[0])

    def test_the_one_message_is_tried_again_until_it_is_delivered(self):
        sb = self.sandbox()
        state_file(sb, "watch-state.json", "{cut")
        beat(sb)
        w = self.load(sb)
        self.telegram(sb, "fail")
        w.watch(NOW)
        w.watch(NOW)
        self.telegram(sb, "ok")
        for _ in range(3):
            w.watch(NOW)
        self.assertEqual([m["mode"] for m in sb.messages()], ["fail", "fail", "ok"])

    def test_a_test_message_over_an_unreadable_record_says_so_and_is_the_only_one(self):
        sb = self.sandbox()
        state_file(sb, "watch-state.json", "{cut")
        w = self.load(sb)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual((w.test_message(NOW), w.test_message(NOW)), (0, 1))
        self.assertEqual(len(self.texts(sb)), 1)
        self.assertIn("was unreadable", self.texts(sb)[0])

    def test_a_record_that_cannot_be_set_aside_sends_nothing_and_ends_loudly(self):
        sb = self.sandbox()
        (sb.state / "watch-state.json").mkdir(parents=True)
        beat(sb, failed=3)
        w = self.load(sb)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(unbroken(self, w.main, []), 1)
        self.assertEqual(self.texts(sb), [])
        self.assertIn("stopped", err.getvalue())


class FindingMutantsGoRed(Case):
    def red(self, scenario, script, old, new, why):
        sb = self.sandbox()
        sb.edit(script, old, new)
        with self.assertRaisesRegex(AssertionError, why):
            scenario(self, sb)

    def test_a_message_keyed_without_its_text(self):
        self.red(changed_step_is_sent, "shepherd_watch.py",
                 'return (line["repo"], line["number"], line["head"], render(line))',
                 'return (line["repo"], line["number"], line["head"], line["class"])', "changed step was not sent")

    def test_every_line_held_as_sent_whether_written_or_not(self):
        self.red(every_line_leaves, "shepherd_watch.py", "told = ordered[:MAX_LINES] + ", "told = ordered + ",
                 "without being written")

    def test_without_the_lock_on_the_record(self):
        self.red(two_watches_at_the_cap, "shepherd_watch.py",
                 "                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n", "                pass\n",
                 "passed the daily cap")

    def test_without_the_limit_on_times_ahead(self):
        for scenario, why in ((future_heartbeat, "raised no alarm"), (future_watch_stamp, "raised no alarm")):
            self.red(scenario, "board_outbox.py", "return at is not None and at - now <= SKEW",
                     "return at is not None", why)

    def test_without_the_check_on_unread_pull_requests(self):
        self.red(nested_unknown_pr, "board_outbox.py", "isinstance(p[0], str) and type(p[1]) is int", "True",
                 "the watcher crashed")

    def test_an_unreadable_record_that_starts_the_count_again(self):
        self.red(cut_off_record, "shepherd_watch.py", '"count": DAY_CAP - 1', '"count": 0',
                 "let 6 messages leave|let \\d+ messages leave")

    def test_a_missing_completeness_mark_read_as_complete(self):
        # the guard every consumer of absence asks: without it, no mark reads as finished
        self.red(heartbeat_file_with_no_mark, "board_outbox.py",
                 'return (isinstance(record, dict) and record.get("complete") is True',
                 'return (isinstance(record, dict) and record.get("complete", True) is True',
                 "told that nothing is waiting")

    def test_a_mark_believed_without_what_it_vouches_for(self):
        self.red(a_summary_missing_the_unread_pull_requests, "board_outbox.py",
                 "all(name in record and check(record[name], None) for name, check in VOUCHED[kind].items())",
                 "all(check(record[name], None) for name, check in VOUCHED[kind].items() if name in record)",
                 "still marked complete")


# ---- a cycle that did not finish takes nothing off the list and clears nothing (UNI-3748 1b) -----

NOTHING_WAITING = "No pull request on the last list is waiting on you now."


def summary_of(**kw):
    """The summary of a cycle that read RestoreAssist to its end, unless told otherwise."""
    return dict({"complete": True, "repos_read": [h.RA], "repos_unknown": [], "repos_dropped": [],
                 "unknown_prs": [], "lines": []}, **kw)


def shepherd_beats(case, sb, exit_code=0, summary=None):
    """The heartbeat as the shepherd writes it: through board_outbox.py beat."""
    argv = ["beat", "--exit", str(exit_code)]
    if summary is not None:
        sb.state.mkdir(parents=True, exist_ok=True)
        (sb.state / "summary.json").write_text(json.dumps(summary))
        argv += ["--summary", str(sb.state / "summary.json")]
    r = sb.py("board_outbox.py", *argv)
    case.assertEqual(r.returncode, 0, r.stdout + r.stderr)
    return sb.heartbeat()


def one_ready_line_told(case, sb):
    """A watcher that has told the founder of one ready pull request."""
    shepherd_beats(case, sb, 0, summary_of(lines=[line(2715, "READY")]))
    w = case.load(sb)
    case.assertEqual(w.watch(), 0)
    case.assertEqual(len(case.texts(sb)), 1, case.texts(sb))
    case.assertIn("2715", case.texts(sb)[0])
    return w


def the_line_stays(case, sb, w):
    case.assertEqual(w.watch(), 0)
    said = case.texts(sb)
    case.assertEqual([x for x in said if NOTHING_WAITING in x], [], "told that nothing is waiting: %s" % said)
    held = json.loads((sb.state / "watch-state.json").read_text())["lines"]
    case.assertEqual([x["number"] for x in held], [2715], "the line already told was taken off the list")


def an_exit_with_no_summary(case, sb):
    w = one_ready_line_told(case, sb)
    shepherd_beats(case, sb, 143)
    the_line_stays(case, sb, w)


def a_summary_with_no_mark(case, sb):
    w = one_ready_line_told(case, sb)
    unmarked = summary_of()
    del unmarked["complete"]
    shepherd_beats(case, sb, 0, unmarked)
    the_line_stays(case, sb, w)


def heartbeat_file_with_no_mark(case, sb):
    """The watcher itself, over a heartbeat that carries no mark."""
    w = one_ready_line_told(case, sb)
    path = sb.ops / "pr-owner/heartbeat.json"
    body = json.loads(path.read_text())
    body.pop("complete", None)
    body["lines"] = []
    path.write_text(json.dumps(body))
    the_line_stays(case, sb, w)


# ---- a record marked complete is believed only beside everything it vouches for -----------------

CYCLE_FIELDS = ("repos_read", "repos_unknown", "repos_dropped", "unknown_prs", "lines")


def without(record, name):
    return {k: v for k, v in record.items() if k != name}


def a_partial_summary(case, sb, name, summary):
    """Marked complete, with one field it vouches for missing or of the wrong shape, through the
    real beat writer: the line already told stays and nobody is told nothing is waiting."""
    w = one_ready_line_told(case, sb)
    now = shepherd_beats(case, sb, 0, summary)
    case.assertIsNot(now.get("complete"), True, "%s: still marked complete" % name)
    case.assertEqual(now["consecutive_nonzero"], 1, "%s: counted as a clean run" % name)
    the_line_stays(case, sb, w)


def a_summary_missing_the_unread_pull_requests(case, sb):
    a_partial_summary(case, sb, "unknown_prs", without(summary_of(), "unknown_prs"))


class PartialRecord(Case):
    def test_a_complete_summary_missing_a_field_is_not_complete(self):
        wrong = []
        for name in CYCLE_FIELDS:
            try:
                a_partial_summary(self, self.sandbox(), name, without(summary_of(), name))
            except AssertionError as exc:
                wrong.append("%s: %s" % (name, str(exc)[:160]))
        self.assertEqual(wrong, [])

    def test_a_complete_summary_with_a_field_of_the_wrong_shape_is_not_a_clean_run(self):
        wrong = []
        for name in CYCLE_FIELDS:
            sb = self.sandbox()
            now = shepherd_beats(self, sb, 0, summary_of(**{name: None}))
            if now.get("complete") is True or now["consecutive_nonzero"] != 1:
                wrong.append(name)
        self.assertEqual(wrong, [])

    def test_a_heartbeat_file_marked_complete_and_missing_a_list_takes_no_line_off(self):
        wrong = []
        for name in CYCLE_FIELDS[:-1]:  # a heartbeat with no lines is refused whole, below
            sb = self.sandbox()
            w = one_ready_line_told(self, sb)
            path = sb.ops / "pr-owner/heartbeat.json"
            body = without(json.loads(path.read_text()), name)
            body["lines"] = []
            path.write_text(json.dumps(body))
            try:
                the_line_stays(self, sb, w)
            except (AssertionError, KeyError) as exc:
                wrong.append("%s: %r" % (name, exc))
        self.assertEqual(wrong, [])

    def test_only_a_whole_summary_is_a_clean_cycle_to_the_wrapper(self):
        sb = self.sandbox()
        sb.state.mkdir(parents=True, exist_ok=True)
        path = sb.state / "summary.json"

        def clean(summary):
            path.write_text(json.dumps(summary))
            return sb.py("board_outbox.py", "cycle-clean", "--summary", str(path)).returncode

        self.assertEqual(clean(summary_of()), 0, "the control: a whole summary is clean")
        self.assertEqual([n for n in CYCLE_FIELDS if clean(without(summary_of(), n)) != 1], [])


class IncompleteCycle(Case):
    def test_a_cycle_that_exits_before_its_summary_takes_no_line_off(self):
        an_exit_with_no_summary(self, self.sandbox())

    def test_a_summary_with_no_mark_takes_no_line_off(self):
        a_summary_with_no_mark(self, self.sandbox())

    def test_a_heartbeat_with_no_mark_takes_no_line_off(self):
        heartbeat_file_with_no_mark(self, self.sandbox())

    def test_a_repository_list_that_did_not_finish_takes_no_line_off(self):
        sb = self.sandbox()
        w = one_ready_line_told(self, sb)
        shepherd_beats(self, sb, 1, summary_of(complete=False, repos_read=[],
                                               repos_unknown=["the repository list"]))
        the_line_stays(self, sb, w)

    def test_a_list_error_that_names_a_place_and_no_repository_takes_no_line_off(self):
        sb = self.sandbox()
        w = one_ready_line_told(self, sb)
        shepherd_beats(self, sb, 1, summary_of(complete=False, repos_read=[OTHER_REPO],
                                               repos_unknown=["/Volumes/odd/clone"]))
        the_line_stays(self, sb, w)

    def test_a_repository_a_finished_cycle_never_names_keeps_its_line(self):
        sb = self.sandbox()
        w = one_ready_line_told(self, sb)
        shepherd_beats(self, sb, 0, summary_of(repos_read=[OTHER_REPO]))
        the_line_stays(self, sb, w)

    def test_a_repository_dropped_on_purpose_loses_its_line(self):
        # the control: a finished cycle that says the repository is no longer served
        sb = self.sandbox()
        w = one_ready_line_told(self, sb)
        shepherd_beats(self, sb, 0, summary_of(repos_read=[], repos_dropped=[h.RA.lower()]))
        w.watch()
        self.assertIn(NOTHING_WAITING, self.texts(sb)[-1])

    def test_an_emptied_list_beside_an_unread_repository_is_no_all_clear(self):
        sb = self.sandbox()
        w = one_ready_line_told(self, sb)
        shepherd_beats(self, sb, 1, summary_of(repos_unknown=[OTHER_REPO]))
        w.watch()
        self.assertEqual(len(self.texts(sb)), 2, self.texts(sb))
        self.assertNotIn(NOTHING_WAITING, self.texts(sb)[1])
        self.assertIn("not everything was read", self.texts(sb)[1])

    def test_an_emptied_list_after_a_failed_run_is_no_all_clear(self):
        sb = self.sandbox()
        w = one_ready_line_told(self, sb)
        shepherd_beats(self, sb, 1, summary_of())  # it read the repository, and the run still failed
        w.watch()
        self.assertEqual(len(self.texts(sb)), 2, self.texts(sb))
        self.assertNotIn(NOTHING_WAITING, self.texts(sb)[1])

    def test_a_heartbeat_that_names_an_unread_repository_is_no_all_clear(self):
        # the count of runs can say none beside an unread repository: the list itself decides
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, lines=[line()])
        self.run_watch(w)
        beat(sb, repos_unknown=[OTHER_REPO])
        self.run_watch(w)
        self.assertEqual(len(self.texts(sb)), 2, self.texts(sb))
        self.assertNotIn(NOTHING_WAITING, self.texts(sb)[1])

    def clean_run_after_two_hours(self, exit_code, summary):
        sb = self.sandbox()
        folder = sb.ops / "pr-owner"
        folder.mkdir()
        earlier = ago(0, datetime.datetime.now(UTC) - datetime.timedelta(hours=2))
        (folder / "heartbeat.json").write_text(json.dumps(
            {"ended_at": earlier, "last_ok_at": earlier, "consecutive_nonzero": 0, "paused": False, "lines": []}))
        beat_now = shepherd_beats(self, sb, exit_code, summary)
        return beat_now, earlier

    def test_a_run_that_left_no_summary_is_not_a_clean_run(self):
        now, earlier = self.clean_run_after_two_hours(0, None)
        self.assertEqual((now["last_ok_at"], now["consecutive_nonzero"]), (earlier, 1), now)

    def test_a_run_that_did_not_read_everything_is_not_a_clean_run(self):
        for what in ({"repos_unknown": [OTHER_REPO]}, {"unknown_prs": [[h.RA, 9]]}, {"complete": False}):
            with self.subTest(str(what)):
                now, earlier = self.clean_run_after_two_hours(0, summary_of(**what))
                self.assertEqual((now["last_ok_at"], now["consecutive_nonzero"]), (earlier, 1), now)

    def test_a_run_that_read_everything_is_a_clean_run(self):
        now, earlier = self.clean_run_after_two_hours(0, summary_of())
        self.assertNotEqual(now["last_ok_at"], earlier)
        self.assertEqual(now["consecutive_nonzero"], 0)

    def test_a_heartbeat_that_lost_its_history_clears_no_alarm(self):
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, good=66, failed=3)
        self.run_watch(w)
        self.assertIn("no clean run", self.texts(sb)[0])
        self.assertIn("failed 3 runs", self.texts(sb)[0])
        beat(sb, good=None, failed=1)  # the earlier heartbeat could not be read when this one was written
        self.run_watch(w)
        self.assertEqual([x for x in self.texts(sb) if "ALL CLEAR" in x], [], self.texts(sb))

    def test_a_clean_run_clears_both_alarms(self):
        # the control for the case above
        sb = self.sandbox()
        w = self.load(sb)
        beat(sb, good=66, failed=3)
        self.run_watch(w)
        beat(sb, good=0, failed=0)
        self.run_watch(w)
        self.assertEqual(self.texts(sb)[-1].count("ALL CLEAR"), 2, self.texts(sb))

    # ---- through the wrapper, as launchd runs it

    def after_a_good_cycle(self, sb):
        sb.prs(h.ready())
        r = sb.wrapper()
        w = self.load(sb)
        w.watch()
        self.assertIn("2715", "".join(self.texts(sb)), r.stdout + r.stderr + sb.report())
        return w

    def cycle_breaks(self, script, addition, **kw):
        sb = self.sandbox()
        w = self.after_a_good_cycle(sb)
        path = sb.scripts / script
        path.write_text(path.read_text() + addition)
        r = sb.wrapper(**kw)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + sb.report())
        the_line_stays(self, sb, w)

    def test_a_wrapper_run_whose_shepherd_does_not_import_takes_no_line_off(self):
        self.cycle_breaks("pr_shepherd.py", "\nraise ImportError('half merged')\n")

    def test_a_wrapper_run_whose_repository_list_dies_takes_no_line_off(self):
        self.cycle_breaks("receipt_autopublish.py",
                          "\ndef repos(failed):\n    raise RuntimeError('the list broke')\n", repos=None)

    def test_a_wrapper_run_that_could_not_look_everywhere_takes_no_line_off(self):
        self.cycle_breaks("receipt_autopublish.py",
                          "\ndef repos(failed):\n    failed.append('/Volumes/odd/clone')\n    return []\n",
                          repos=None)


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
                            "PublisherStartsWatcher", "MessageIdentity", "OneLockForEachRecord",
                            "StoredDataIsJudged", "UnreadableRecord", "IncompleteCycle"],
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, interpreter + "\n" + r.stderr[-4000:])


if __name__ == "__main__":
    strict_main.main()
