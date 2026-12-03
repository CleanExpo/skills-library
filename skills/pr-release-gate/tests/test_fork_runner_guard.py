"""A pull request from a fork must not be scheduled on this repository's own runners (UNI-3763).

This repository is public. The rule is an allow-list, applied to every workflow and job:

- a job on a GitHub-hosted label needs nothing;
- any other job may be started freely only by the events in COLLABORATOR_EVENTS;
- for `pull_request`, its `runs-on` must resolve to a hosted label when the head repository is
  not this one (or no longer exists), and its first step must fail there, so the required check
  reads red and never as a quiet skip;
- any other event needs a pinned entry in DEFAULT_BRANCH_ONLY: the job runs the default
  branch's definition and checks out no pull request head.

Anything new fails until someone decides about it here. This reads the workflows as written;
repository and runner settings are separate controls. Expressions are evaluated by the CI
mirror's own evaluator, so there is one set of rules for what GitHub would do.
"""
from __future__ import annotations

import copy
import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "skills/pr-release-gate/scripts"))
import ci_mirror as m  # noqa: E402

WORKFLOWS = ROOT / ".github/workflows"
OWN = "CleanExpo/skills-library"
RUNNER_LABEL = "mini"
HOSTED = {"ubuntu-latest", "windows-latest", "macos-latest"}
# Only accounts with write access can raise these here.
COLLABORATOR_EVENTS = {"push", "merge_group", "workflow_dispatch", "schedule"}
# (workflow, job) -> what it is allowed to be. Change an entry only after reading the job.
DEFAULT_BRANCH_ONLY = {
    ("tier2-auto-merge-reusable.yml", "decide"): {
        "events": {"pull_request_target", "status"},
        "checkout_refs": {"${{ inputs.scripts-ref }}", "${{ github.event.merge_group.base_sha }}"},
        "caller_with": [{"scripts-ref": "main"}],
    },
}
FORK_HEADS = ("someone-else/skills-library", None)  # None: the fork was deleted
# (event, head repository) for this repository's own runs: they stay on our runners.
OWN_CASES = (("pull_request", OWN),) + tuple((event, None) for event in sorted(COLLABORATOR_EVENTS))


def triggers(wf: dict) -> set[str]:
    on = wf.get("on", wf.get(True))  # YAML 1.1 reads a bare `on` key as true
    return {on} if isinstance(on, str) else set(on or [])


def local_callers(name: str, workflows: dict) -> list[tuple[str, dict]]:
    ref = f"./.github/workflows/{name}"
    return [(other, job) for other, wf in workflows.items()
            for job in (wf.get("jobs") or {}).values() if job.get("uses") == ref]


def reaching_events(name: str, workflows: dict, seen: frozenset = frozenset()) -> set[str]:
    """The events that can start this workflow's jobs, following local reusable calls."""
    events = triggers(workflows[name])
    if "workflow_call" not in events:
        return events
    callers = local_callers(name, workflows)
    if not callers or name in seen:
        return events  # `workflow_call` with no known caller is not on any allow-list
    events = events - {"workflow_call"}
    for other, _ in callers:
        events |= reaching_events(other, workflows, seen | {name})
    return events


def context(event: str, head: str | None) -> dict:
    return {"github.event_name": event, "github.repository": OWN,
            "github.event.pull_request.head.repo.full_name": head}


def evaluate(expression: str, values: dict) -> str:
    text = str(expression).strip()
    wrapped = re.fullmatch(r"\$\{\{(.*)\}\}", text, re.S)

    def lookup(name: str):
        if name not in values:
            raise m.Unrunnable(f"{name} is not part of this check")
        return values[name]

    return m.eval_expression((wrapped.group(1) if wrapped else text).strip(), lookup)


def runner_for(runs_on, values: dict):
    """The label `runs-on` names in this context; anything unreadable is returned as written."""
    if isinstance(runs_on, str) and runs_on.strip().startswith("${{"):
        try:
            return evaluate(runs_on, values)
        except m.Unrunnable:
            return runs_on
    return runs_on


def is_hosted(label) -> bool:
    return isinstance(label, str) and label in HOSTED


def pull_request_problems(where: str, job: dict) -> list[str]:
    problems = []
    for head in FORK_HEADS:
        label = runner_for(job.get("runs-on"), context("pull_request", head))
        if not is_hosted(label):
            problems.append(f"{where}: fork pull request would run on {label!r}")
            break
    first = (job.get("steps") or [{}])[0]
    lines = str(first.get("run", "")).strip().splitlines()
    refuses = ("if" in first and bool(lines) and lines[-1].strip() == "exit 1"
               and not first.get("continue-on-error") and not job.get("continue-on-error"))
    cases = [("pull_request", head, "true") for head in FORK_HEADS]
    cases += [(event, head, "false") for event, head in OWN_CASES]
    for event, head, want in cases:
        values = context(event, head)
        try:
            got = evaluate(first.get("if", "false"), values)
        except m.Unrunnable as exc:
            got = f"unreadable ({exc})"
        if not refuses or got != want:
            problems.append(f"{where}: first step must fail forks only; {event} head={head} gave {got}")
            break
    for event, head in OWN_CASES:
        label = runner_for(job.get("runs-on"), context(event, head))
        if label != RUNNER_LABEL:
            problems.append(f"{where}: this repository's own {event} would run on {label!r}")
            break
    return problems


def violations(workflows: dict) -> list[str]:
    found = []
    for name, wf in sorted(workflows.items()):
        events = reaching_events(name, workflows)
        for job_id, job in (wf.get("jobs") or {}).items():
            where = f"{name}:{job_id}"
            uses = str(job.get("uses") or "")
            if uses.startswith("./.github/workflows/"):
                continue  # the called workflow's jobs are judged under this caller's events
            if not uses and is_hosted(job.get("runs-on")):
                continue
            open_events = events - COLLABORATOR_EVENTS
            if "pull_request" in open_events:
                found += pull_request_problems(where, job)
                open_events -= {"pull_request"}
            if not open_events:
                continue
            allowed = DEFAULT_BRANCH_ONLY.get((name, job_id))
            if allowed is None or not open_events <= allowed["events"]:
                found.append(f"{where}: {sorted(open_events)} can start it and no entry allows that")
                continue
            for step in job.get("steps") or []:
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    ref = (step.get("with") or {}).get("ref")
                    if ref not in allowed["checkout_refs"]:
                        found.append(f"{where}: checkout ref {ref!r} is not in its allowed list")
            for other, caller in local_callers(name, workflows):
                if (caller.get("with") or {}) not in allowed["caller_with"]:
                    found.append(f"{where}: {other} passes {caller.get('with')!r}")
    return found


def load() -> dict:
    return {p.name: yaml.safe_load(p.read_text()) for p in sorted(WORKFLOWS.glob("*.y*ml"))}


class RepositoryWorkflows(unittest.TestCase):
    def test_no_job_is_open_to_a_fork_on_our_runners(self):
        found = violations(load())
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_the_ci_mirror_skips_the_refusal_here_and_would_run_it_for_a_fork(self):
        workflows = load()
        mark = len(m._scratch)
        self.addCleanup(m.discard_scratch, mark)
        for name, job_id in (("estate-checks.yml", "checks"), ("enforcement-loop.yml", "installer")):
            ctx = m.Ctx(ROOT, "0" * 40, "1" * 40, "some-branch", "main")
            guard = workflows[name]["jobs"][job_id]["steps"][0]
            self.assertIn("if", guard, f"{name}:{job_id} has no refusal step")
            self.assertFalse(ctx.condition(guard["if"]), f"{name}: a local mirror run would refuse itself")
            ctx.values["github.event.pull_request.head.repo.full_name"] = FORK_HEADS[0]
            self.assertTrue(ctx.condition(guard["if"]), f"{name}: the mirror would skip a fork's refusal")


GOOD_IF = "github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name != github.repository"


def guarded() -> dict:
    return {"on": ["push", "pull_request"], "jobs": {"j": {
        "runs-on": "${{ " + GOOD_IF + " && 'ubuntu-latest' || 'mini' }}",
        "steps": [{"if": GOOD_IF, "run": "echo refused\nexit 1"}, {"run": "true"}]}}}


class TheRuleCanFail(unittest.TestCase):
    def assert_flags(self, workflows: dict, words: str):
        found = "\n".join(violations(workflows))
        self.assertIn(words, found)

    def test_a_guarded_job_passes(self):
        self.assertEqual(violations({"a.yml": guarded()}), [])

    def test_a_plain_self_hosted_job_is_flagged(self):
        wf = guarded()
        wf["jobs"]["j"]["runs-on"] = ["self-hosted", "mini"]
        self.assert_flags({"a.yml": wf}, "a.yml:j: fork pull request would run on")

    def test_an_inverted_condition_is_flagged(self):
        wf = guarded()
        wf["jobs"]["j"]["runs-on"] = "${{ " + GOOD_IF + " && 'mini' || 'ubuntu-latest' }}"
        self.assert_flags({"a.yml": wf}, "a.yml:j: fork pull request would run on 'mini'")

    def test_a_job_without_a_failing_first_step_is_flagged(self):
        for broken in ({"run": "true"}, {"if": GOOD_IF, "run": "echo refused"},
                       {"if": GOOD_IF, "run": "exit 1", "continue-on-error": True}):
            wf = guarded()
            wf["jobs"]["j"]["steps"][0] = broken
            self.assert_flags({"a.yml": wf}, "a.yml:j: first step must fail forks only")

    def test_a_condition_that_would_refuse_our_own_manual_run_is_flagged(self):
        wf = guarded()
        wider = ("github.event_name != 'push' && github.event_name != 'merge_group' && "
                 "github.event.pull_request.head.repo.full_name != github.repository")
        wf["jobs"]["j"]["steps"][0]["if"] = wider
        self.assert_flags({"a.yml": wf}, "a.yml:j: first step must fail forks only; schedule")

    def test_a_new_trigger_is_flagged(self):
        for event in ("issue_comment", "pull_request_review", "pull_request_target", "workflow_run"):
            wf = guarded()
            wf["on"] = ["push", "pull_request", event]
            self.assert_flags({"a.yml": wf}, f"a.yml:j: ['{event}'] can start it")

    def test_a_reusable_workflow_is_judged_under_its_caller(self):
        called = {"on": "workflow_call", "jobs": {"j": {"runs-on": "mini", "steps": []}}}
        caller = {"on": "pull_request", "jobs": {"c": {"uses": "./.github/workflows/b.yml"}}}
        self.assert_flags({"a.yml": caller, "b.yml": called}, "b.yml:j: fork pull request would run on 'mini'")
        self.assert_flags({"b.yml": called}, "b.yml:j: ['workflow_call'] can start it")

    def test_a_remote_reusable_workflow_on_pull_request_is_flagged(self):
        caller = {"on": "pull_request", "jobs": {"c": {"uses": "other/repo/.github/workflows/x.yml@main"}}}
        self.assert_flags({"a.yml": caller}, "a.yml:c: fork pull request would run on None")

    def test_the_allowed_default_branch_job_cannot_start_checking_out_a_head(self):
        workflows = copy.deepcopy(load())
        steps = workflows["tier2-auto-merge-reusable.yml"]["jobs"]["decide"]["steps"]
        steps[0]["with"]["ref"] = "${{ github.event.pull_request.head.sha }}"
        self.assert_flags(workflows, "decide: checkout ref")
        workflows = copy.deepcopy(load())
        workflows["tier2-auto-merge.yml"]["jobs"]["auto-merge"]["with"] = {
            "scripts-ref": "${{ github.head_ref }}"}
        self.assert_flags(workflows, "tier2-auto-merge.yml passes")


if __name__ == "__main__":
    unittest.main(verbosity=2)
