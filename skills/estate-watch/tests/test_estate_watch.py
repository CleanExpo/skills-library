#!/usr/bin/env python3
"""Offline tests for estate_watch.py and install_estate_watch.py.

Every external command goes through ew_common.RUN, which these tests replace with a
stub that answers from a table of fake GitHub replies. Nothing touches the network, the real
~/session-handoffs or the real LaunchAgents folder.

    python3 skills/estate-watch/tests/test_estate_watch.py
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import plistlib
import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ew = _load("estate_watch", SKILL / "scripts" / "estate_watch.py")
ewc = sys.modules["ew_common"]   # RUN and NOW live here; every report module calls them through it
inst = _load("install_estate_watch", SKILL / "install" / "install_estate_watch.py")

NOW = dt.datetime(2026, 12, 18, 8, 0, tzinfo=dt.timezone.utc)
FAKE_VALUE = "ghp_" + "Z" * 36          # a token-shaped string that must never be output
BUDGET_MSG = "The job was not started because an Actions budget is preventing further use."


def ts(hours_ago):
    return (NOW - dt.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Fake:
    """Answers `gh api <path>` from a list of (regex, reply) pairs; records every call."""

    def __init__(self, routes, other=None):
        self.routes, self.other, self.calls = routes, other or {}, []

    def __call__(self, cmd, timeout=60):
        self.calls.append(cmd)
        if cmd[:2] == ["gh", "api"]:
            path = cmd[-1]
            for rx, reply in self.routes:
                if re.search(rx, path):
                    if isinstance(reply, tuple):
                        return reply
                    return 0, json.dumps(reply), ""
            return 1, "", "gh: Not Found (HTTP 404)"
        key = " ".join(cmd[:3])
        for k, v in self.other.items():
            if key.startswith(k) or " ".join(cmd).startswith(k):
                return v
        return 127, "", "command not found"


def run(rid, wid, name, event, concl, hours, sha="aaa", suite=None):
    return {"id": rid, "workflow_id": wid, "name": name, "event": event, "status": "completed",
            "conclusion": concl, "created_at": ts(hours), "head_sha": sha,
            "check_suite_id": suite or rid * 10, "html_url": "https://github.com/x/runs/%d" % rid}


def synthex_routes():
    """Mirrors what was observed on CleanExpo/Synthex and ATO on 18/12/2026."""
    return [
        (r"user/repos", [
            {"full_name": "CleanExpo/Synthex", "owner": {"login": "CleanExpo"},
             "default_branch": "main", "private": True, "archived": False},
            {"full_name": "CleanExpo/Old", "owner": {"login": "CleanExpo"},
             "default_branch": "main", "archived": True},
            {"full_name": "someone/else", "owner": {"login": "someone"}, "default_branch": "main"}]),
        (r"repos/CleanExpo/Synthex/branches/main$",
         {"commit": {"sha": "aaa", "commit": {"committer": {"date": ts(4)}}}}),
        (r"commits/aaa/check-runs\?filter=latest", {"check_runs": [
            {"id": 1, "name": "Supabase Preview", "conclusion": "failure",
             "app": {"slug": "supabase"}, "check_suite": {"id": 900}, "html_url": "u1"},
            {"id": 2, "name": "build", "conclusion": "failure", "app": {"slug": "github-actions"},
             "check_suite": {"id": 30}, "html_url": "u2"},
            {"id": 3, "name": "lint", "conclusion": "success", "app": {"slug": "github-actions"},
             "check_suite": {"id": 40}}]}),
        (r"commits/aaa/status$", {"state": "success", "statuses": [
            {"context": "Vercel", "state": "success"}]}),
        (r"actions/runs\?branch=main", {"workflow_runs": [
            run(3, 7, "CI", "push", "failure", 4, suite=30),
            run(4, 8, "Repo Controls Drift", "schedule", "failure", 9, sha="old"),
            run(5, 9, "Lint", "push", "success", 4, suite=40)]}),
        (r"check-runs/2/annotations", [{"annotation_level": "failure", "message": BUDGET_MSG}]),
        (r"check-runs/1/annotations", []),
        (r"check-runs/44/annotations", []),
        (r"check-suites/40/check-runs", {"check_runs": [{"id": 44, "conclusion": "failure"}]}),
        (r"workflows/7/runs", {"workflow_runs": [
            run(3, 7, "CI", "push", "failure", 4), run(2, 7, "CI", "push", "failure", 30),
            run(1, 7, "CI", "push", "success", 50)]}),
        (r"workflows/8/runs", {"workflow_runs": [
            run(4, 8, "Repo Controls Drift", "schedule", "failure", 9),
            run(6, 8, "Repo Controls Drift", "schedule", "cancelled", 20),
            run(7, 8, "Repo Controls Drift", "schedule", "failure", 2900),
            run(8, 8, "Repo Controls Drift", "schedule", "success", 2950)]}),
        (r"repos/CleanExpo/Synthex/commits\?sha=main", [
            {"sha": "aaa", "commit": {"committer": {"date": ts(4)}}},
            {"sha": "bbb", "commit": {"committer": {"date": ts(400)}}},
            {"sha": "ccc", "commit": {"committer": {"date": ts(500)}}}]),
        (r"commits/aaa/check-runs\?per_page=100&check_name=Supabase", {"check_runs": [
            {"conclusion": "failure"}]}),
        (r"commits/bbb/check-runs\?per_page=100&check_name=Supabase", {"check_runs": [
            {"conclusion": "failure"}]}),
        (r"commits/ccc/check-runs\?per_page=100&check_name=Supabase", {"check_runs": [
            {"conclusion": "success"}]}),
    ]


class Base(unittest.TestCase):
    def setUp(self):
        self._run, self._now = ewc.RUN, ewc.NOW
        ewc.NOW = lambda: NOW

    def tearDown(self):
        ewc.RUN, ewc.NOW = self._run, self._now


class RedMains(Base):
    def scan(self):
        ewc.RUN = Fake(synthex_routes())
        repos = ew.list_repos()
        return ew.red_mains(repos)["repos"][0]

    def test_lists_private_owned_repos_and_skips_archived_and_others(self):
        ewc.RUN = fake = Fake(synthex_routes())
        repos = ew.list_repos()
        self.assertEqual([r["full_name"] for r in repos], ["CleanExpo/Synthex"])
        self.assertTrue(any("user/repos?affiliation=owner" in c[-1] for c in fake.calls))
        self.assertFalse(any("users/CleanExpo/repos" in c[-1] for c in fake.calls),
                         "users/<u>/repos lists public repositories only")

    def test_third_party_check_on_head_is_red_with_since_from_commit_walk(self):
        f = {x["name"]: x for x in self.scan()["failing"]}["Supabase Preview"]
        self.assertEqual(f["source"], "app:supabase")
        self.assertEqual(f["kind"], "real")
        self.assertEqual(f["red_since"], NOW - dt.timedelta(hours=400))
        self.assertFalse(f["bounded"])
        self.assertTrue(ew.red_over(f))

    def test_budget_annotation_separates_never_started_from_real_failure(self):
        f = {x["name"]: x for x in self.scan()["failing"]}["CI"]
        self.assertEqual(f["kind"], "budget")
        self.assertEqual(f["red_since"], NOW - dt.timedelta(hours=30))

    def test_scheduled_failure_on_older_commit_is_caught_and_labelled(self):
        f = {x["name"]: x for x in self.scan()["failing"]}["Repo Controls Drift"]
        self.assertEqual(f["trigger"], "schedule")
        self.assertTrue(f["off_head"])
        self.assertEqual(f["kind"], "real")
        # cancelled runs are skipped; red since the first failure after the last success
        self.assertEqual(f["red_since"], NOW - dt.timedelta(hours=2900))

    def test_infrequent_workflow_outside_recent_runs_is_still_read(self):
        routes = synthex_routes()
        routes.insert(0, (r"repos/CleanExpo/Synthex/actions/workflows\?", {"workflows": [
            {"id": 7, "state": "active"}, {"id": 21, "state": "active"},
            {"id": 22, "state": "disabled_manually"}]}))
        routes.insert(0, (r"workflows/21/runs\?branch=main&status=completed", {"workflow_runs": [
            run(90, 21, "Weekly Audit", "schedule", "failure", 100, sha="old", suite=901)]}))
        routes.insert(0, (r"workflows/21/runs\?branch=main&exclude", {"workflow_runs": [
            run(90, 21, "Weekly Audit", "schedule", "failure", 100),
            run(89, 21, "Weekly Audit", "schedule", "success", 268)]}))
        routes.insert(0, (r"check-suites/901/check-runs", {"check_runs": [
            {"id": 55, "conclusion": "failure"}, {"id": 56, "conclusion": "failure"}]}))
        routes.insert(0, (r"check-runs/5[56]/annotations", []))
        ewc.RUN = fake = Fake(routes)
        r = ew.scan_repo(ew.list_repos()[0])
        f = {x["name"]: x for x in r["failing"]}["Weekly Audit"]
        self.assertEqual(f["trigger"], "schedule")
        self.assertEqual(f["job_count"], 2)
        self.assertEqual(f["red_since"], NOW - dt.timedelta(hours=100))
        self.assertFalse(any("workflows/22/runs" in c[-1] for c in fake.calls),
                         "disabled workflows are not read")

    def test_green_workflow_is_not_reported(self):
        self.assertNotIn("Lint", [x["name"] for x in self.scan()["failing"]])

    def test_walk_is_bounded_and_says_so(self):
        ewc.RUN = Fake([(r"workflows/1/runs", {"workflow_runs": [
            run(1, 1, "X", "schedule", "failure", 5), run(2, 1, "X", "schedule", "failure", 9)]})])
        h = ew.workflow_history("o/r", 1, "main")
        self.assertTrue(h["bounded"])
        self.assertEqual(h["red_since"], NOW - dt.timedelta(hours=9), "oldest failure seen")
        self.assertFalse(ew.red_over(h), "never green, but only red for 9h")
        self.assertIn("before", ew.since_text(h))

    def test_commit_walk_gallops_to_the_first_red_commit(self):
        n, first_green = 300, 137
        commits = [{"sha": "s%d" % i, "commit": {"committer": {"date": ts(i)}}} for i in range(n)]
        routes = [(r"commits\?sha=main&per_page=100&page=%d$" % p, commits[(p - 1) * 100:p * 100])
                  for p in range(1, 5)]
        for i in range(n):
            if i % 7 == 3:
                continue          # the check did not report on some commits
            concl = "failure" if i < first_green else "success"
            routes.append((r"commits/s%d/check-runs\?" % i, {"check_runs": [{"conclusion": concl}]}))
        routes.append((r"commits/s\d+/check-runs\?", {"check_runs": []}))
        ewc.RUN = fake = Fake(routes)
        h = ew.commit_history("o/r", "main", "Supabase Preview", "check")
        self.assertFalse(h["bounded"])
        oldest_red = max(i for i in range(first_green) if i % 7 != 3)
        self.assertEqual(h["red_since"], NOW - dt.timedelta(hours=oldest_red))
        reads = sum(1 for c in fake.calls if "check-runs" in c[-1])
        self.assertLess(reads, 40, "galloping search, not one read per commit")

    def test_unreadable_workflow_list_is_not_called_green(self):
        routes = [r for r in synthex_routes()]
        routes.insert(0, (r"repos/CleanExpo/Synthex/actions/workflows\?", (1, "", "gh: HTTP 502")))
        routes.insert(0, (r"commits/aaa/check-runs\?filter=latest", {"check_runs": []}))
        routes.insert(0, (r"actions/runs\?branch=main", {"workflow_runs": [
            run(5, 9, "Lint", "push", "success", 4, suite=40)]}))
        ewc.RUN = Fake(routes)
        r = ew.scan_repo(ew.list_repos()[0])
        self.assertEqual(r["failing"], [])
        self.assertTrue(r.get("gaps"))
        text = ew.render_red_mains({"repos": [r]}, {})
        self.assertIn("0 green", text)
        self.assertIn("Not called green because part of the read failed", text)

    def test_empty_repository_is_listed_apart_not_unavailable(self):
        ewc.RUN = Fake([(r"branches/main$", (1, "", "gh: Branch not found (HTTP 404)"))])
        r = ew.scan_repo({"full_name": "CleanExpo/E", "default_branch": "main"})
        self.assertTrue(r.get("empty"))
        text = ew.render_red_mains({"repos": [r]}, {})
        self.assertIn("0 UNAVAILABLE", text)
        self.assertIn("no default branch yet (1)", text)

    def test_undatable_failure_uses_its_own_time_as_lower_bound(self):
        ewc.RUN = Fake([
            (r"branches/main$", {"commit": {"sha": "h", "commit": {"committer": {"date": ts(1)}}}}),
            (r"commits/h/check-runs\?filter", {"check_runs": []}),
            (r"commits/h/status$", {"statuses": [{"context": "Vercel", "state": "error",
                                                 "updated_at": ts(30), "target_url": "v"}]}),
            (r"actions/runs\?", {"workflow_runs": []}),
            (r"commits\?sha=main", [{"sha": "h", "commit": {"committer": {"date": ts(1)}}}]),
            (r"commits/h/statuses", [])])
        f = ew.scan_repo({"full_name": "o/r", "default_branch": "main"})["failing"][0]
        self.assertTrue(f["lower_bound"])
        self.assertIn("at least since", ew.since_text(f))
        self.assertTrue(ew.red_over(f))

    def test_unreadable_repo_is_unavailable_not_green(self):
        ewc.RUN = Fake([])
        r = ew.scan_repo({"full_name": "CleanExpo/X", "default_branch": "main"})
        self.assertTrue(r["error"])
        text = ew.render_red_mains({"repos": [r]}, {})
        self.assertIn("1 UNAVAILABLE", text)
        self.assertIn("0 green", text)

    def test_listing_failure_writes_unavailable_and_no_clean_claim(self):
        ewc.RUN = Fake([])
        d = ew.red_mains()
        self.assertTrue(d["error"])
        text = ew.render_red_mains(d, {})
        self.assertIn("UNAVAILABLE", text)
        self.assertNotIn("0 red", text)

    def test_one_ticket_draft_per_repo_and_only_over_24h(self):
        r = self.scan()
        drafts = ew.ticket_drafts({"repos": [r]})
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["key"], "red-main:CleanExpo/Synthex")
        self.assertIn("Supabase Preview", drafts[0]["body"])
        young = dict(r, failing=[dict(f, red_since=NOW - dt.timedelta(hours=2), bounded=False)
                                 for f in r["failing"]])
        self.assertEqual(ew.ticket_drafts({"repos": [young]}), [])

    def test_report_names_ticket_from_ledger(self):
        text = ew.render_red_mains({"repos": [self.scan()]}, {"red-main:CleanExpo/Synthex": "UNI-1"})
        self.assertIn("UNI-1", text)
        self.assertIn("never started: Actions budget", text)
        self.assertIn("scheduled (older commit)", text)
        self.assertIn("last ran 18d ago", ew.last_ran({"seen_at": ts(24 * 18)}))
        self.assertEqual(ew.last_ran({"seen_at": ts(24 * 3)}), "")


class KeyHealth(Base):
    WF = ("name: Linear Audit\non:\n  schedule:\n    - cron: '0 1 * * *'\njobs:\n  a:\n"
          "    env:\n      K: ${{ secrets.LINEAR_API_KEY }}\n      T: ${{ secrets.GITHUB_TOKEN }}\n"
          "      S: ${{ secrets.SUPABASE_ACCESS_TOKEN }}\n")
    PUSH_WF = "name: CI\non: push\njobs:\n  a:\n    env:\n      X: ${{ secrets.PUSH_ONLY }}\n"

    def routes(self, secrets):
        import base64
        b64 = lambda t: base64.b64encode(t.encode()).decode()
        return [
            (r"contents/\.github/workflows\?", [
                {"name": "audit.yml", "path": ".github/workflows/audit.yml"},
                {"name": "ci.yml", "path": ".github/workflows/ci.yml"}]),
            (r"contents/\.github/workflows/audit\.yml", {"content": b64(self.WF)}),
            (r"contents/\.github/workflows/ci\.yml", {"content": b64(self.PUSH_WF)}),
            (r"actions/secrets", {"secrets": [{"name": n} for n in secrets]}),
            (r"environments\?", {"environments": []}),
        ]

    def red(self, kind="real"):
        return {"failing": [{"name": "Linear Audit", "source": "actions", "run_id": 77,
                             "kind": kind, "trigger": "schedule"}]}

    def test_parse_workflow_reads_names_not_github_token(self):
        p = ew.parse_workflow(self.WF)
        self.assertTrue(p["scheduled"])
        self.assertEqual(p["secrets"], ["LINEAR_API_KEY", "SUPABASE_ACCESS_TOKEN"])
        self.assertFalse(ew.parse_workflow(self.PUSH_WF)["scheduled"])

    def test_missing_dead_and_log_text_never_kept(self):
        log = ("Run audit\n  LINEAR_API_KEY: ***\nurllib.error.HTTPError: HTTP Error 401: "
               "Unauthorized\ntoken=%s\nuser phill@example.com\n" % FAKE_VALUE)
        ewc.RUN = Fake([(r"actions/workflows/audit\.yml/runs", {"workflow_runs": [
                           {"conclusion": "failure", "created_at": ts(5)}]}),
                       (r"actions/workflows/audit\.yml$", {"state": "active"})]
                      + self.routes(["LINEAR_API_KEY"]), {"gh run view": (0, log, "")})
        res = ew.key_health_repo({"full_name": "CleanExpo/Pi-Dev-Ops", "default_branch": "main"},
                                 self.red())
        rows = {r["key"]: r for r in res["rows"]}
        self.assertEqual(set(rows), {"LINEAR_API_KEY", "SUPABASE_ACCESS_TOKEN"},
                         "push-only workflow secrets and GITHUB_TOKEN are not listed")
        self.assertEqual(rows["SUPABASE_ACCESS_TOKEN"]["state"], "missing")
        self.assertEqual(rows["LINEAR_API_KEY"]["state"], "dead")
        self.assertIn("run 77: http_401", rows["LINEAR_API_KEY"]["evidence"])
        dump = json.dumps(res) + ew.render_key_health({"rows": res["rows"], "cli": []})
        for leaked in (FAKE_VALUE, "phill@example.com", "Unauthorized", "HTTPError"):
            self.assertNotIn(leaked, dump)

    def test_steps_secrets_output_is_not_a_secret(self):
        p = ew.parse_workflow(self.WF + "      if: steps.secrets.outcome == 'success'\n")
        self.assertNotIn("outcome", p["secrets"])

    def test_missing_secret_on_a_green_or_disabled_workflow_is_not_phills_job(self):
        for wf, run, who in (({"state": "active"}, [{"conclusion": "success", "created_at": ts(5)}],
                              "optional"),
                             ({"state": "disabled_manually"}, [], "disabled"),
                             ({"state": "active"}, [{"conclusion": "success", "created_at": ts(24 * 40)}],
                              "disabled"),
                             ((1, "", "gh: Not Found (HTTP 404)"), (1, "", "gh: Not Found (HTTP 404)"),
                              "disabled")):
            ewc.RUN = Fake([(r"actions/workflows/audit\.yml/runs",
                            run if isinstance(run, tuple) else {"workflow_runs": run}),
                           (r"actions/workflows/audit\.yml$", wf)] + self.routes([]))
            res = ew.key_health_repo({"full_name": "CleanExpo/X", "default_branch": "main"},
                                     {"failing": []})
            for r in res["rows"]:
                self.assertEqual(r["state"], "missing")
                self.assertIn(who, r["who"])
        kh = {"rows": res["rows"]}
        items, _ = ew.build_decisions([], {"repos": []}, kh, [])
        self.assertEqual(items, [], "no decision for a key nobody needs")

    def test_listed_secret_is_never_missing_even_if_log_says_input_missing(self):
        log = "Run x\n  SUPABASE_ACCESS_TOKEN:\n  LINEAR_API_KEY: ***\nError: Input required and not supplied: token\n"
        ewc.RUN = Fake([(r"actions/workflows/audit\.yml/runs", {"workflow_runs": [
                           {"conclusion": "failure", "created_at": ts(5)}]}),
                       (r"actions/workflows/audit\.yml$", {"state": "active"})]
                      + self.routes(["LINEAR_API_KEY"]), {"gh run view": (0, log, "")})
        rows = {r["key"]: r for r in ew.key_health_repo(
            {"full_name": "CleanExpo/P", "default_branch": "main"}, self.red())["rows"]}
        self.assertEqual(rows["LINEAR_API_KEY"]["state"], "unknown")
        self.assertIn("another input", rows["LINEAR_API_KEY"]["evidence"])
        self.assertEqual(rows["SUPABASE_ACCESS_TOKEN"]["state"], "missing")
        self.assertIn("input_not_supplied", rows["SUPABASE_ACCESS_TOKEN"]["evidence"])

    def test_environment_name_with_a_slash_is_encoded(self):
        ewc.RUN = Fake([(r"actions/secrets", {"secrets": []}),
                        (r"environments\?", {"environments": [{"name": "app / production"}]}),
                        (r"environments/app%20%2F%20production/secrets", {"secrets": [{"name": "K"}]})])
        names, err = ew.repo_secret_names("o/r")
        self.assertIsNone(err)
        self.assertEqual(names, {"K"})

    def test_preview_environments_are_skipped(self):
        ewc.RUN = fake = Fake([(r"actions/secrets", {"secrets": [{"name": "A"}]}),
                              (r"environments\?", {"environments": [
                                  {"name": "production"}, {"name": "App / App-pr-12"}]}),
                              (r"environments/production/secrets", {"secrets": [{"name": "B"}]})])
        names, err = ew.repo_secret_names("o/r")
        self.assertEqual(names, {"A", "B"})
        self.assertFalse(any("pr-12" in c[-1] for c in fake.calls))

    def test_budget_blocked_workflow_key_is_untested_not_ok(self):
        ewc.RUN = Fake(self.routes(["LINEAR_API_KEY", "SUPABASE_ACCESS_TOKEN"]))
        res = ew.key_health_repo({"full_name": "CleanExpo/ATO", "default_branch": "main"},
                                 self.red("budget"))
        self.assertTrue(all(r["state"] == "unknown" for r in res["rows"]))
        self.assertFalse(any(c[:3] == ["gh", "run", "view"] for c in ewc.RUN.calls),
                         "a job that never started has no log to read")

    def test_present_and_not_red_is_ok(self):
        ewc.RUN = Fake(self.routes(["LINEAR_API_KEY", "SUPABASE_ACCESS_TOKEN"]))
        res = ew.key_health_repo({"full_name": "CleanExpo/X", "default_branch": "main"},
                                 {"failing": []})
        self.assertTrue(all(r["state"] == "ok" for r in res["rows"]))

    def test_unreadable_environment_secrets_make_absence_unknown(self):
        routes = [(r"actions/secrets", {"secrets": []}),
                  (r"environments\?", {"environments": [{"name": "production"}]}),
                  (r"environments/production/secrets", (1, "", "gh: HTTP 403"))]
        routes += [r for r in self.routes([]) if "secrets" not in r[0] and "environments" not in r[0]]
        ewc.RUN = Fake(routes)
        res = ew.key_health_repo({"full_name": "CleanExpo/X", "default_branch": "main"}, None)
        self.assertTrue(res["rows"])
        self.assertTrue(all(r["state"] == "unknown" for r in res["rows"]))
        self.assertIn("environment production", res["rows"][0]["evidence"])

    def test_secret_list_unreadable_is_unknown(self):
        routes = [r for r in self.routes([]) if "secrets" not in r[0]]
        ewc.RUN = Fake(routes)
        res = ew.key_health_repo({"full_name": "CleanExpo/X", "default_branch": "main"}, None)
        self.assertTrue(all(r["state"] == "unknown" for r in res["rows"]))

    def test_scan_logs_returns_names_only(self):
        self.assertEqual(ew.scan_logs("HTTP Error 403: Forbidden"), ["http_403"])
        self.assertEqual(ew.scan_logs("Error: SUPABASE_ACCESS_TOKEN secret is not set"),
                         ["secret_not_set"])
        self.assertEqual(ew.scan_logs("all good"), [])

    def test_cli_probe_keeps_state_only(self):
        ewc.RUN = Fake([(r"rate\.limit$", (0, "5000\n" + FAKE_VALUE + ")", ""))], {
                           "vercel whoami": (1, "", "Error: not logged in"),
                           "codex login status": (0, "Logged in using ChatGPT", "")})
        rows = {r["key"]: r for r in ew.probe_clis()}
        self.assertEqual(rows["gh CLI login"]["state"], "ok")
        self.assertEqual(rows["Vercel CLI login"]["state"], "dead")
        self.assertEqual(rows["1Password CLI account"]["state"], "missing")
        self.assertNotIn(FAKE_VALUE, json.dumps(rows))


class Decisions(Base):
    RED = {"repos": [{"repo": "CleanExpo/Synthex", "error": None, "failing": [
        {"name": "Supabase Preview", "kind": "real"}, {"name": "CI", "kind": "budget"}]}]}

    def seed(self, n=0):
        s = [{"id": "budget", "priority": 100, "question": "Raise the Actions budget?",
              "recommendation": "Yes.", "evidence": "x", "on_yes": "y",
              "resolve": {"type": "no_budget_blocks"}},
             {"id": "tradehall-16", "priority": 90, "question": "Merge TradeHall #16?",
              "recommendation": "Yes.", "evidence": "x", "on_yes": "y",
              "resolve": {"type": "pr_closed", "repo": "CleanExpo/C", "number": 16}},
             {"id": "supabase", "priority": 80, "question": "Turn off auto-deploy?",
              "recommendation": "Yes.", "evidence": "x", "on_yes": "y",
              "resolve": {"type": "check_green", "repo": "CleanExpo/Synthex",
                          "check": "Supabase Preview"}}]
        s += [{"id": "extra%d" % i, "priority": 1, "question": "q?", "recommendation": "r",
               "evidence": "e", "on_yes": "o", "resolve": {"type": "manual"}} for i in range(n)]
        return s

    def test_answered_items_drop_and_unanswered_stay(self):
        ewc.RUN = Fake([], {"gh pr view": (0, json.dumps({"state": "MERGED"}), "")})
        items, dropped = ew.build_decisions(self.seed(), self.RED, {}, [])
        self.assertEqual([i["id"] for i in items], ["budget", "supabase"])
        self.assertTrue(any("tradehall-16" in d for d in dropped))
        green = {"repos": [{"repo": "CleanExpo/Synthex", "error": None, "failing": []}]}
        items, _ = ew.build_decisions(self.seed(), green, {}, [])
        self.assertNotIn("supabase", [i["id"] for i in items])
        self.assertNotIn("budget", [i["id"] for i in items])

    def test_unreadable_resolution_keeps_item_and_says_so(self):
        ewc.RUN = Fake([], {"gh pr view": (1, "", "boom")})
        items, _ = ew.build_decisions(self.seed(), self.RED, {}, [])
        th = {i["id"]: i for i in items}["tradehall-16"]
        self.assertTrue(th["unreadable"])
        self.assertIn("could not re-check", ew.render_decisions(items, [], [], []))

    def test_cap_of_seven_and_green_prs_and_dead_keys_added(self):
        ewc.RUN = Fake([], {"gh pr view": (0, json.dumps({"state": "OPEN"}), "")})
        kh = {"rows": [{"key": "K", "where": "Pi-Dev-Ops (a.yml)", "state": "dead", "who": "Phill (secret entry)"}]}
        prs = [{"repo": "CleanExpo/R", "number": 5, "title": "T", "url": "u"}]
        items, _ = ew.build_decisions(self.seed(), self.RED, kh, prs)
        ids = [i["id"] for i in items]
        self.assertIn("pr-R-5", ids)
        self.assertIn("keys-Pi-Dev-Ops", ids)
        items, _ = ew.build_decisions(self.seed(10), self.RED, kh, prs)
        self.assertEqual(len(items), 7)
        text = ew.render_decisions(items, [], [], [])
        self.assertEqual(len(re.findall(r"^\d+\. ", text, re.M)), 7)
        self.assertEqual(text.count("Recommendation:"), 7)

    def test_pr_waiting_keeps_only_green_non_draft(self):
        search = json.dumps([{"number": 1, "repository": {"nameWithOwner": "CleanExpo/A"},
                              "title": "a", "url": "u1"},
                             {"number": 2, "repository": {"nameWithOwner": "CleanExpo/A"},
                              "title": "b", "url": "u2"},
                             {"number": 3, "repository": {"nameWithOwner": "CleanExpo/A"},
                              "title": "c", "url": "u3"}])

        def fake(cmd, timeout=60):
            if cmd[:3] == ["gh", "search", "prs"]:
                return 0, search, ""
            n = cmd[3]
            roll = [{"conclusion": "FAILURE"}] if n == "2" else [{"conclusion": "SUCCESS"}]
            merge = "CONFLICTING" if n == "3" else "MERGEABLE"
            return 0, json.dumps({"statusCheckRollup": roll, "isDraft": False, "state": "OPEN",
                                  "mergeable": merge}), ""
        ewc.RUN = fake
        prs, err = ew.pr_waiting()
        self.assertIsNone(err)
        self.assertEqual([p["number"] for p in prs], [1])

    def test_notes_covered_by_a_seed_are_not_repeated_and_overflow_is_counted(self):
        seed = self.seed(10)
        seed[0]["covers"] = ["actions budget"]
        self.assertTrue(ew.covered_note("GitHub Actions budget (Settings > Billing)", seed))
        self.assertFalse(ew.covered_note("Something new", seed))
        ewc.RUN = Fake([], {"gh pr view": (0, json.dumps({"state": "OPEN"}), "")})
        items, dropped = ew.build_decisions(seed, self.RED, {}, [])
        self.assertEqual(len(items), 7)
        self.assertTrue(any(d.startswith("6 more not shown") for d in dropped), dropped)

    def test_unreadable_pr_and_corrupt_seed_are_reported_not_silent(self):
        search = json.dumps([{"number": 9, "repository": {"nameWithOwner": "CleanExpo/A"},
                              "title": "a", "url": "u"}])

        def fake(cmd, timeout=60):
            return (0, search, "") if cmd[:3] == ["gh", "search", "prs"] else (1, "", "boom")
        ewc.RUN = fake
        prs, err = ew.pr_waiting()
        self.assertEqual(prs, [])
        self.assertIn("CleanExpo/A#9", err)
        with tempfile.TemporaryDirectory() as d:
            saved = (ew.STATE_DIR, ew.OUT_DIR, ew.pr_waiting, ew.queue_waiting, ew.handoff_waiting)
            try:
                ew.STATE_DIR, ew.OUT_DIR = d, d
                ew.pr_waiting = lambda: ([], None)
                ew.queue_waiting = ew.handoff_waiting = lambda: []
                Path(d, "decisions-seed.json").write_text("{not json")
                ew.cmd_decisions({"repos": [{"repo": "x", "error": None, "failing": []}]}, {})
                text = Path(d, "DECISIONS.md").read_text()
                self.assertIn("decisions-seed.json unreadable", text)
                Path(d, "decisions-seed.json").unlink()
                ew.cmd_decisions({"repos": [{"repo": "x", "error": None, "failing": []}]}, {})
                self.assertNotIn("UNAVAILABLE", Path(d, "DECISIONS.md").read_text(),
                                 "no seed file yet is a real empty state")
            finally:
                (ew.STATE_DIR, ew.OUT_DIR, ew.pr_waiting, ew.queue_waiting,
                 ew.handoff_waiting) = saved

    def test_handoff_and_queue_waiting_lines(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "handoff-20261218-1758-go2.md").write_text(
                "# H\n## Waiting on Phill\n1. Actions budget.\n2. Merge #16.\n\n## 1% candidates\n- x\n")
            ewc.NOW = lambda: dt.datetime.now(dt.timezone.utc)
            self.assertEqual(ew.handoff_waiting(d), [("handoff-20261218-1758-go2.md", "Actions budget."),
                                                     ("handoff-20261218-1758-go2.md", "Merge #16.")])
            q = Path(d, "STATUS.md")
            q.write_text("a | waiting on Phill: nothing | log\nc | waiting on Phill: nothing (resumes Tue) | log\nb | waiting on Phill: merge #3 | log\n")
            self.assertEqual(ew.queue_waiting(str(q)), [("queue/STATUS.md", "merge #3")])


class Redact(unittest.TestCase):
    def test_tokens_and_emails_are_redacted(self):
        s = ew.cell("x %s y Bearer abc.def SUPABASE_ACCESS_TOKEN=sbp_1 a@b.co" % FAKE_VALUE)
        for bad in (FAKE_VALUE, "abc.def", "sbp_1", "a@b.co"):
            self.assertNotIn(bad, s)


class WriteBoundary(unittest.TestCase):
    """Every report and state file goes through write(): redacted, atomic, private temp name."""

    def test_write_redacts_urls_seed_text_and_keeps_json_valid(self):
        url = "https://ci.example/run?token=" + "q" * 12 + "&x=1"
        cred = "https://bot:" + "p" * 10 + "@git.example/r"
        with tempfile.TemporaryDirectory() as d:
            md = os.path.join(d, "R.md")
            ew.write(md, "check %s and %s and %s" % (url, cred, FAKE_VALUE))
            text = Path(md).read_text()
            for bad in ("q" * 12, "p" * 10, FAKE_VALUE):
                self.assertNotIn(bad, text)
            self.assertIn("token=[redacted]&x=1", text)
            js = os.path.join(d, "s.json")
            ew.write(js, json.dumps({"url": url, "k": "LINEAR_API_KEY=" + "z" * 12}))
            data = json.loads(Path(js).read_text())
            self.assertNotIn("z" * 12, data["k"])
            self.assertNotIn("q" * 12, data["url"])

    def test_write_survives_a_leftover_temp_name(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "R.md")
            os.mkdir(p + ".tmp")                 # a stale or concurrent writer's fixed temp name
            ew.write(p, "ok")
            self.assertEqual(Path(p).read_text(), "ok")
            self.assertEqual(sorted(os.listdir(d)), ["R.md", "R.md.tmp"])

    def test_installer_output_is_redacted(self):
        self.assertNotIn(FAKE_VALUE, inst.quiet("launchctl: " + FAKE_VALUE))


class NoFreeText(unittest.TestCase):
    """Grok review 19/12: a pattern list only knows the secrets it knows. So text written by someone
    else (command errors, handoff and queue lines) is never copied; a secret of any shape stays out."""
    SHAPES = ('API_KEY="hunter2secret"', "password is correct-horse-battery", "AKIA" + "Q" * 16,
              "sk_live_" + "A" * 24, "sbp_" + "B" * 20, "plainword7secret", FAKE_VALUE)

    def assert_clean(self, text):
        for s in self.SHAPES:
            self.assertNotIn(s, text)
            self.assertNotIn(s.split('"')[1] if '"' in s else s, text)

    def test_command_errors_reach_reports_only_as_known_reasons(self):
        ewc.RUN = lambda cmd, timeout=60: (1, "", "gh: HTTP 502 " + " ".join(self.SHAPES))
        with tempfile.TemporaryDirectory() as d:
            saved = (ew.STATE_DIR, ew.OUT_DIR)
            try:
                ew.STATE_DIR = ew.OUT_DIR = d
                ew.cmd_red_mains(), ew.cmd_key_health({}), ew.cmd_decisions({}, {})
            finally:
                ew.STATE_DIR, ew.OUT_DIR = saved
            for f in os.listdir(d):
                self.assert_clean(Path(d, f).read_text())
            self.assertIn("HTTP 502", Path(d, "RED-MAINS.md").read_text())
        self.assert_clean(inst.quiet(" ".join(self.SHAPES)))

    def test_handoff_and_queue_notes_are_pointers_never_the_words(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "handoff-20261218-1758-go2.md").write_text(
                "# H\n## Waiting on Phill\n" + "".join("- set %s\n" % s for s in self.SHAPES))
            os.mkdir(os.path.join(d, "queue"))
            q = os.path.join(d, "queue", "STATUS.md")
            Path(q).write_text("a | waiting on Phill: use %s | log\n" % self.SHAPES[0])
            ewc.NOW = lambda: dt.datetime.now(dt.timezone.utc)
            saved = (ew.STATE_DIR, ew.OUT_DIR, ew.pr_waiting, ew.queue_waiting, ew.handoff_waiting)
            try:
                ew.STATE_DIR = ew.OUT_DIR = d
                ew.pr_waiting = lambda: ([], None)
                ew.queue_waiting, ew.handoff_waiting = (lambda f=ew.queue_waiting: f(q)), (lambda f=ew.handoff_waiting: f(d))
                ew.cmd_decisions({"repos": [{"repo": "x", "error": None, "failing": []}]}, {})
            finally:
                (ew.STATE_DIR, ew.OUT_DIR, ew.pr_waiting, ew.queue_waiting, ew.handoff_waiting) = saved
            text = Path(d, "DECISIONS.md").read_text()
            self.assert_clean(text)
            self.assertIn("handoff-20261218-1758-go2.md: %d" % len(self.SHAPES), text)
            self.assertIn("queue/STATUS.md: 1", text)

    def test_every_known_reason_is_kept(self):
        for err, want in (("gh: Branch not found (HTTP 404)", "HTTP 404, Branch not found"),
                          ("timed out after 60s", "timed out"), ("command not found: gh", "command not found"),
                          ("API rate limit exceeded for user ID 1", "rate limit"), ("odd", "reason not shown")):
            self.assertEqual(ew.why(err), want)

    def test_redact_second_layer_knows_the_shapes_the_review_planted(self):
        for s in (self.SHAPES[0], "API_KEY='hunter2secret'", *self.SHAPES[2:5]):
            got = ew.redact("a %s b" % s)
            self.assertNotIn(s, got)
            self.assertNotIn("hunter2", got)
        self.assertEqual(json.loads(ew.redact(json.dumps({"k": self.SHAPES[0], "z": 1})))["z"], 1)


class Robustness(unittest.TestCase):
    def test_fractional_second_timestamps_parse(self):
        self.assertEqual(ew.parse_ts("2026-12-18T01:02:03.456Z"),
                         ew.parse_ts("2026-12-18T01:02:03Z"))

    def test_workflow_comments_are_not_secret_references(self):
        wf = "on:\n  schedule:\n    - cron: '0 0 * * *'\n# uses secrets.OLD_KEY\n" \
             "env:\n  A: ${{ secrets.REAL }}  # was secrets.GONE\n"
        self.assertEqual(ew.parse_workflow(wf)["secrets"], ["REAL"])

    def test_malformed_gh_json_is_unreadable_not_a_crash(self):
        ewc.RUN = lambda cmd, timeout=60: (0, "<html>", "")
        prs, err = ew.pr_waiting()
        self.assertEqual(prs, [])
        self.assertIn("not JSON", err)

    def test_two_installs_in_one_second_keep_both_backups(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "f")
            Path(p).write_bytes(b"1")
            inst.put(p, b"2", "S")
            inst.put(p, b"3", "S")
            baks = sorted(x for x in os.listdir(d) if ".bak-" in x)
            self.assertEqual(len(baks), 2)
            self.assertEqual(sorted(Path(d, b).read_bytes() for b in baks), [b"1", b"2"])


class ObservedUnderRateLimit(unittest.TestCase):
    def test_all_repos_unreadable_does_not_answer_the_budget_question(self):
        red = {"repos": [{"repo": "CleanExpo/A", "error": "API rate limit exceeded", "failing": []}]}
        self.assertIsNone(ew.resolved({"resolve": {"type": "no_budget_blocks"}}, red, {}))
        red["repos"].append({"repo": "CleanExpo/B", "error": None,
                             "failing": [{"kind": "budget", "name": "x"}]})
        self.assertFalse(ew.resolved({"resolve": {"type": "no_budget_blocks"}}, red, {}))

    def test_gh_failing_without_a_credential_error_is_unknown_not_dead(self):
        def fake(cmd, timeout=60):
            if cmd[0] == "gh":
                return 1, "", "gh: API rate limit exceeded"
            return 0, "ok", ""
        ewc.RUN = fake
        gh = [r for r in ew.probe_clis() if r["key"] == "gh CLI login"][0]
        self.assertEqual(gh["state"], "unknown")
        ewc.RUN = lambda cmd, timeout=60: (1, "", "gh: Bad credentials (HTTP 401)")
        gh = [r for r in ew.probe_clis() if r["key"] == "gh CLI login"][0]
        self.assertEqual(gh["state"], "dead")


class Installer(unittest.TestCase):
    def test_install_is_idempotent_keeps_bak_and_plist_is_valid(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(inst.main(["--home", home, "--no-load"]), 0)
            plist = Path(home, "Library/LaunchAgents/com.unite.estate-watch.plist")
            data = plistlib.loads(plist.read_bytes())
            self.assertEqual(data["StartCalendarInterval"], {"Hour": 6, "Minute": 30})
            self.assertTrue(data["RunAtLoad"])
            self.assertTrue(data["StandardOutPath"].endswith("session-handoffs/queue/log/estate-watch.log"))
            self.assertEqual(data["ProgramArguments"][-1], "all")
            self.assertTrue(Path(data["ProgramArguments"][1]).exists())
            live = Path(data["ProgramArguments"][1]).parent
            self.assertEqual(sorted(p.name for p in live.glob("*.py")), sorted(inst.MODULES))
            self.assertEqual(sorted(inst.MODULES), sorted(
                p.name for p in (SKILL / "scripts").glob("*.py")), "installer copies every module")
            self.assertEqual(list(plist.parent.glob("*.bak-estate-watch-*")), [])
            plist.write_text("old bytes")
            self.assertEqual(inst.main(["--home", home, "--no-load"]), 0)
            baks = list(plist.parent.glob("*.bak-estate-watch-*"))
            self.assertEqual([b.read_text() for b in baks], ["old bytes"])
            self.assertEqual(inst.main(["--home", home, "--no-load"]), 0)
            self.assertEqual(len(list(plist.parent.glob("*.bak-estate-watch-*"))), 1,
                             "an unchanged file is not backed up again")


if __name__ == "__main__":
    unittest.main(verbosity=1)
