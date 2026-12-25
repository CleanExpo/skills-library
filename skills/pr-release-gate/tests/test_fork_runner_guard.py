"""A pull request from a fork must not be scheduled on this repository's own runners (UNI-3763,
UNI-3845).

This repository is public. The rule is an allow-list of exact forms, never a reading of what a
workflow seems to do. A job on a GitHub-hosted label needs nothing, with one exception: the two
jobs in PULL_REQUEST_JOBS (the required `checks` and `installer`). They run on RUNS_ON, a plain
GitHub-hosted label (founder decision 10/12/2026: no self-hosted runner behind a public
repository, UNI-3764 item 6), and they stay reviewed so a fork's pull request still reads red,
never skipped and never run on one of our machines:

- the workflow and the job carry only the keys listed below, `runs-on` is RUNS_ON exactly, the
  first step is REFUSAL exactly, and header() (all that can decide whether, where or when that
  step runs: triggers and their filters, and the actions the later steps call, included) is the
  one listed in PULL_REQUEST_JOBS.

Every other job on a self-hosted label must match one of these, or it fails here until someone
decides about it:

- it is started only by the events in COLLABORATOR_EVENTS; or
- it is listed in DEFAULT_BRANCH_ONLY: the workflow file and the files that call it are the
  reviewed ones, byte for byte.

An entry that matches no job fails too, so a reviewed job cannot quietly disappear.

That the exact refusal behaves is proven once, below, with the CI mirror's own evaluator and
with bash.

The scope is which runner these workflows choose, and whether a guarded job's first step runs
and fails. Branch protection, what a maintainer merges or queues, and repository and runner
settings are separate controls that this does not read.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "skills/pr-release-gate/scripts"))
import ci_mirror as m  # noqa: E402

WORKFLOWS = ROOT / ".github/workflows"
OWN = "CleanExpo/skills-library"
HOSTED = {"ubuntu-latest", "windows-latest", "macos-latest"}
# Only accounts with write access can raise these here.
COLLABORATOR_EVENTS = {"push", "merge_group", "workflow_dispatch", "schedule"}

FROM_ELSEWHERE = ("github.event_name == 'pull_request' && "
                  "github.event.pull_request.head.repo.full_name != github.repository")
# One GitHub-hosted label for every run, the repository's own and a fork's alike. No expression:
# nothing here can ever pick one of our machines. (macos-latest: the suites use macOS tools.)
RUNS_ON = "macos-latest"
REFUSAL = {"name": "Refuse pull requests from forks", "if": FROM_ELSEWHERE,
           "run": 'echo "::error::Pull requests from forks are not run on this repository."\nexit 1\n'}
# What a workflow and a job on our runners may carry when `pull_request` starts them. Any other
# key (a job-level `if` or `needs`, `defaults`, `env`, a container) can skip the job or change
# what the first step does, so it is refused until someone adds it here after reading it.
WORKFLOW_KEYS = {"name", "on", True, "permissions", "concurrency", "jobs"}  # YAML 1.1: `on` is True
JOB_KEYS = {"name", "runs-on", "timeout-minutes", "steps"}
# (workflow, job) -> sha256 of header() for each reviewed job that `pull_request` starts.
# Change one only after reading what changed; the failure prints the new text and hash.
PULL_REQUEST_JOBS = {
    # 19/12/2026: the only change is workflow permissions gaining `actions: read`, so `checks`
    # can read its own run's shard jobs and reports (scripts/verify-estate-shards.py).
    ("estate-checks.yml", "checks"): "0d3091ffb288151d720960bf3208be77fac49a453b165d90e592dd1a3d3104a6",
    ("enforcement-loop.yml", "installer"): "09ced15d678cbad5ee816752a441ecd85074c4cb89df1c46af99c3a87e252d63",
}
# (workflow, job) -> the reviewed form of a job that other events start. The hashes are of the
# whole files: change one only after reading the new file.
DEFAULT_BRANCH_ONLY = {
    ("tier2-auto-merge-reusable.yml", "decide"): {
        "events": {"pull_request_target", "status"},
        "files": {
            "tier2-auto-merge-reusable.yml": "afb9b2c42a96aed1f3cef8de31060f2c02ae5add7147579244cd734049412fa5",
            "tier2-auto-merge.yml": "1991aba96f2e891cd241a6985fda8552c1ce004532b4266082d89b2376bb81a1",
        },
    },
}


def triggers(wf: dict) -> set[str]:
    on = wf.get("on", wf.get(True))
    return {on} if isinstance(on, str) else set(on or [])


def local_callers(name: str, workflows: dict) -> set[str]:
    ref = f"./.github/workflows/{name}"
    return {other for other, wf in workflows.items()
            for job in (wf.get("jobs") or {}).values() if job.get("uses") == ref}


def reaching_events(name: str, workflows: dict, seen: frozenset = frozenset()) -> set[str]:
    """The events that can start this workflow's jobs, following local reusable calls."""
    events = triggers(workflows[name])
    if "workflow_call" not in events:
        return events
    callers = local_callers(name, workflows)
    if not callers or name in seen:
        return events  # `workflow_call` with no known caller is not on any allow-list
    events = events - {"workflow_call"}
    for other in callers:
        events |= reaching_events(other, workflows, seen | {name})
    return events


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def header(wf: dict, job: dict) -> str:
    """Everything that can decide whether, where or when a job's first step runs, as one text:
    the workflow without its name and jobs, the job without its steps and its time limit (which
    has its own suite), the first step, and the actions the later steps call. A later step cannot
    un-fail a failed job, but an action's `pre` script runs before the first step."""
    steps = job.get("steps") or []
    kept = {str(key): value for key, value in wf.items() if key not in ("name", "jobs")}
    kept["job"] = {key: value for key, value in job.items() if key not in ("steps", "timeout-minutes")}
    kept["first step"] = steps[0] if steps else None
    kept["later actions"] = [step["uses"] for step in steps[1:] if "uses" in step]
    return json.dumps(kept, sort_keys=True, default=str)


def pull_request_problems(where: str, wf: dict, job: dict, reviewed: str) -> list[str]:
    problems = []
    text = header(wf, job)
    if digest(text) != reviewed:
        problems.append(f"{where}: header is not the reviewed one (sha256 {digest(text)}): {text}")
    if "pull_request" not in triggers(wf):
        problems.append(f"{where}: pull_request reaches it through a reusable call; no entry allows that")
    if extra := sorted(str(key) for key in set(wf) - WORKFLOW_KEYS):
        problems.append(f"{where}: workflow keys {extra} are not on the allow-list")
    if extra := sorted(str(key) for key in set(job) - JOB_KEYS):
        problems.append(f"{where}: job keys {extra} are not on the allow-list")
    if job.get("runs-on") != RUNS_ON:
        problems.append(f"{where}: runs-on is not the reviewed label {RUNS_ON!r}: {job.get('runs-on')!r}")
    if (job.get("steps") or [None])[0] != REFUSAL:
        problems.append(f"{where}: first step is not the reviewed refusal step")
    return problems


def violations(texts: dict[str, str], pull_request_jobs: dict = PULL_REQUEST_JOBS,
               default_branch: dict = DEFAULT_BRANCH_ONLY) -> list[str]:
    workflows = {name: yaml.safe_load(text) for name, text in texts.items()}
    found, matched = [], set()
    for name, wf in sorted(workflows.items()):
        events = reaching_events(name, workflows)
        for job_id, job in (wf.get("jobs") or {}).items():
            where = f"{name}:{job_id}"
            uses = str(job.get("uses") or "")
            if uses.startswith("./.github/workflows/"):
                continue  # the called workflow's jobs are judged under this caller's events
            if (name, job_id) in pull_request_jobs:  # judged whatever label it carries
                matched.add((name, job_id))
                found += pull_request_problems(where, wf, job, pull_request_jobs[(name, job_id)])
                continue
            runs_on = job.get("runs-on")
            if not uses and isinstance(runs_on, str) and runs_on in HOSTED:
                continue
            open_events = events - COLLABORATOR_EVENTS
            if not open_events:
                continue
            allowed = default_branch.get((name, job_id))
            if allowed and open_events <= allowed["events"]:
                matched.add((name, job_id))
                for file in sorted({name} | local_callers(name, workflows)):
                    got = digest(texts[file])
                    if allowed["files"].get(file) != got:
                        found.append(f"{where}: {file} is not the reviewed file (sha256 {got})")
                continue
            found.append(f"{where}: {sorted(open_events)} can start it and no entry allows that")
    for name, job_id in sorted((set(pull_request_jobs) | set(default_branch)) - matched):
        found.append(f"{name}:{job_id}: its reviewed entry matches no job")
    return found


def load() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(WORKFLOWS.glob("*.y*ml"))}


FORK_HEADS = ("someone-else/skills-library", "CleanExpo/skills-library-fork", None)  # None: deleted
# (event, head repository) for this repository's own runs: they are not refused.
OWN_CASES = (("pull_request", OWN),) + tuple((event, None) for event in sorted(COLLABORATOR_EVENTS))


def evaluate(expression: str, event: str, head: str | None) -> str:
    values = {"github.event_name": event, "github.repository": OWN,
              "github.event.pull_request.head.repo.full_name": head}
    wrapped = re.fullmatch(r"\$\{\{(.*)\}\}", expression.strip(), re.S)
    return m.eval_expression((wrapped.group(1) if wrapped else expression).strip(), values.__getitem__)


class RepositoryWorkflows(unittest.TestCase):
    def test_every_job_on_our_runners_matches_a_reviewed_form(self):
        found = violations(load())
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_every_run_is_on_one_github_hosted_label_and_only_a_fork_is_refused(self):
        self.assertIn(RUNS_ON, HOSTED)
        self.assertNotIn("${{", RUNS_ON, "a label chosen by an expression could pick one of our machines")
        for head in FORK_HEADS:
            self.assertEqual(evaluate(REFUSAL["if"], "pull_request", head), "true", head)
        for event, head in OWN_CASES:
            self.assertEqual(evaluate(REFUSAL["if"], event, head), "false", event)

    def test_the_reviewed_refusal_script_fails(self):
        done = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-c", REFUSAL["run"]],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)

    def test_the_ci_mirror_skips_the_refusal_here_and_would_run_it_for_a_fork(self):
        mark = len(m._scratch)
        self.addCleanup(m.discard_scratch, mark)
        ctx = m.Ctx(ROOT, "0" * 40, "1" * 40, "some-branch", "main")
        self.assertFalse(ctx.condition(REFUSAL["if"]), "a local mirror run would refuse itself")
        ctx.values["github.event.pull_request.head.repo.full_name"] = FORK_HEADS[0]
        self.assertTrue(ctx.condition(REFUSAL["if"]), "the mirror would skip a fork's refusal")


def guarded() -> dict:
    return {"name": "a", True: ["push", "pull_request"], "jobs": {"j": {
        "runs-on": RUNS_ON, "steps": [dict(REFUSAL), {"run": "true"}]}}}


class TheRuleCanFail(unittest.TestCase):
    def found(self, **workflows: dict) -> str:
        texts = {f"{k}.yml": yaml.safe_dump(v) for k, v in workflows.items()}
        reviewed = {("a.yml", "j"): digest(header(guarded(), guarded()["jobs"]["j"]))}
        return "\n".join(violations(texts, reviewed, {}))

    def assert_job_flagged(self, change, words: str):
        wf = guarded()
        change(wf, wf["jobs"]["j"])
        self.assertIn(f"a.yml:j: {words}", self.found(a=wf))

    def test_a_job_in_the_reviewed_form_passes(self):
        self.assertEqual(self.found(a=guarded()), "")

    def test_any_other_runs_on_is_flagged(self):
        old_expression = "${{ " + FROM_ELSEWHERE + " && 'ubuntu-latest' || 'mini' }}"
        for other in (["self-hosted", "mini"], "mini", "macbook", ["self-hosted", "macOS", "ARM64"],
                      old_expression, "ubuntu-latest", "macos-latest-large"):
            self.assert_job_flagged(lambda wf, job: job.update({"runs-on": other}),
                                    "runs-on is not the reviewed label")

    def test_any_other_first_step_is_flagged(self):
        early_success = {**REFUSAL, "run": "exit 0\nexit 1\n"}
        for other in ({"run": "true"}, early_success, {**REFUSAL, "continue-on-error": True},
                      {**REFUSAL, "shell": "true {0}"}, {**REFUSAL, "if": "false"}):
            self.assert_job_flagged(lambda wf, job: job["steps"].__setitem__(0, other),
                                    "first step is not the reviewed refusal step")

    def test_a_job_key_off_the_list_is_flagged(self):
        for key, value in (("if", "github.event.pull_request.head.repo.full_name == github.repository"),
                           ("needs", "other"), ("continue-on-error", True),
                           ("defaults", {"run": {"shell": "true {0}"}}), ("env", {"A": "b"})):
            self.assert_job_flagged(lambda wf, job: job.update({key: value}), f"job keys ['{key}']")

    def test_a_workflow_key_off_the_list_is_flagged(self):
        for key, value in (("defaults", {"run": {"shell": "true {0}"}}), ("env", {"BASH_ENV": "x"})):
            self.assert_job_flagged(lambda wf, job: wf.update({key: value}), f"workflow keys ['{key}']")

    def test_a_new_trigger_is_flagged(self):
        for event in ("issue_comment", "pull_request_review", "pull_request_target", "workflow_run"):
            self.assert_job_flagged(lambda wf, job: wf.update({True: ["push", "pull_request", event]}),
                                    "header is not the reviewed one")

    def test_a_reusable_workflow_is_judged_under_its_caller(self):
        called = {True: "workflow_call", "jobs": {"j": {**guarded()["jobs"]["j"], "runs-on": "mini"}}}
        caller = {True: "pull_request", "jobs": {"c": {"uses": "./.github/workflows/b.yml"}}}
        self.assertIn("b.yml:j: ['pull_request'] can start it and no entry allows that",
                      self.found(a=caller, b=called))
        self.assertIn("b.yml:j: ['workflow_call'] can start it", self.found(b=called))
        hosted = {True: "workflow_call", "jobs": {"j": {"runs-on": "macos-latest", "steps": []}}}
        self.assertNotIn("b.yml:j", self.found(a=caller, b=hosted))

    def test_a_remote_reusable_workflow_on_pull_request_is_flagged(self):
        caller = {True: "pull_request", "jobs": {"c": {"uses": "other/repo/.github/workflows/x.yml@main"}}}
        self.assertIn("a.yml:c: ['pull_request'] can start it and no entry allows that", self.found(a=caller))

    def test_a_new_job_on_a_self_hosted_label_that_pull_request_starts_is_flagged(self):
        for label in ("mini", "macbook", ["self-hosted", "mini"], "self-hosted"):
            extra = guarded()
            extra["jobs"]["other"] = {"runs-on": label, "steps": [{"run": "true"}]}
            self.assertIn("a.yml:other: ['pull_request'] can start it and no entry allows that",
                          self.found(a=extra), str(label))
        extra = guarded()
        extra["jobs"]["other"] = {"runs-on": "macos-latest", "steps": [{"run": "true"}]}
        self.assertEqual(self.found(a=extra), "", "a new job on a hosted label needs no entry")

    def test_the_real_pull_request_jobs_going_back_to_a_self_hosted_label_are_flagged(self):
        for file, job in (("estate-checks.yml", "checks"), ("enforcement-loop.yml", "installer")):
            for label in ("runs-on: mini", "runs-on: [self-hosted, mini]", "runs-on: macbook"):
                self.assertIn(f"{file}:{job}: runs-on is not the reviewed label",
                              self.changed(file, "runs-on: macos-latest", label), f"{file} {label}")

    def changed(self, file: str, old: str, new: str) -> str:
        texts = load()
        self.assertIn(old, texts[file])
        texts[file] = texts[file].replace(old, new, 1)
        return "\n".join(violations(texts))

    def test_any_change_to_when_the_required_check_runs_is_flagged(self):
        types = "    types: [opened, reopened]\n"
        for old, new in ((types, "    types: [closed]\n"),
                         (types, types + "    paths: ['docs/**']\n"),
                         (types, types + "    branches: [never]\n"),
                         ("  cancel-in-progress: true", "  cancel-in-progress: false"),
                         ("  contents: read", "  contents: write")):
            self.assertIn("estate-checks.yml:checks: header is not the reviewed one",
                          self.changed("estate-checks.yml", old, new), new)

    def test_a_reviewed_job_that_disappears_is_flagged(self):
        found = self.changed("estate-checks.yml", "\n  checks:\n", "\n  renamed:\n")
        self.assertIn("estate-checks.yml:checks: its reviewed entry matches no job", found)
        moved = self.changed("estate-checks.yml", f"runs-on: {RUNS_ON}", "runs-on: ubuntu-latest")
        self.assertIn("estate-checks.yml:checks: runs-on is not the reviewed label", moved)

    def test_later_steps_and_the_time_limit_may_change(self):
        self.assertEqual(self.changed("estate-checks.yml", "timeout-minutes: 70", "timeout-minutes: 120"), "")
        self.assertEqual(self.changed("estate-checks.yml", "fetch-depth: 0", "fetch-depth: 1"), "")

    def test_a_new_or_changed_action_in_a_later_step_is_flagged(self):
        checkout = "      - uses: actions/checkout@"
        for old, new in ((checkout, "      - uses: someone/with-a-pre-script@v1\n" + checkout),
                         (checkout, "      - uses: someone/checkout@")):
            self.assertIn("estate-checks.yml:checks: header is not the reviewed one",
                          self.changed("estate-checks.yml", old, new), new)

    def test_any_change_to_the_default_branch_job_or_its_caller_is_flagged(self):
        reusable, caller = "tier2-auto-merge-reusable.yml", "tier2-auto-merge.yml"
        for file, old, new in (
            (reusable, "ref: ${{ inputs.scripts-ref }}",
             "repository: ${{ github.event.pull_request.head.repo.full_name }}\n"
             "          ref: ${{ inputs.scripts-ref }}"),
            (reusable, "default: '[\"self-hosted\", \"mini\"]'", "default: '[\"self-hosted\", \"macbook\"]'"),
            (reusable, "    steps:\n",
             "    steps:\n      - run: git fetch origin ${{ github.event.pull_request.head.sha }}"
             " && git checkout FETCH_HEAD\n"),
            (caller, "scripts-ref: main", "scripts-ref: ${{ github.head_ref }}"),
            (caller, "scripts-ref: main", "scripts-ref: main\n      runner: '\"macbook\"'"),
        ):
            self.assertIn(f"{reusable}:decide: {file} is not the reviewed file", self.changed(file, old, new))


if __name__ == "__main__":
    unittest.main(verbosity=2)
