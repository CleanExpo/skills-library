"""A pull request from a fork must not be scheduled on this repository's own runners (UNI-3763).

This repository is public. The rule is an allow-list of exact forms, never a reading of what a
workflow seems to do. A job on a GitHub-hosted label needs nothing. Every other job must match
one of these, or it fails here until someone decides about it:

- it is started only by the events in COLLABORATOR_EVENTS; or
- `pull_request` starts it too: the workflow and the job carry only the keys listed below,
  `runs-on` is RUNS_ON exactly, the first step is REFUSAL exactly, and header() (all that can
  decide whether, where or when that step runs: triggers and their filters, and the actions the
  later steps call, included) is the one listed in PULL_REQUEST_JOBS; or
- it is listed in DEFAULT_BRANCH_ONLY: the workflow file and the files that call it are the
  reviewed ones, byte for byte.

An entry that matches no job fails too, so a reviewed job cannot quietly disappear.

That the two exact forms behave is proven once, below, with the CI mirror's own evaluator and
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
RUNS_ON = "${{ " + FROM_ELSEWHERE + " && 'ubuntu-latest' || 'mini' }}"
REFUSAL = {"name": "Refuse pull requests from forks", "if": FROM_ELSEWHERE,
           "run": 'echo "::error::Pull requests from forks are not run on this repository."\nexit 1\n'}
# What a workflow and a job on our runners may carry when `pull_request` starts them. Any other
# key (a job-level `if` or `needs`, `defaults`, `env`, a container) can skip the job or change
# what the first step does, so it is refused until someone adds it here after reading it.
WORKFLOW_KEYS = {"name", "on", True, "permissions", "concurrency", "jobs"}  # YAML 1.1: `on` is True
JOB_KEYS = {"name", "runs-on", "timeout-minutes", "steps"}
# (workflow, job) -> sha256 of header() for each job on our runners that `pull_request` starts.
# Change one only after reading what changed; the failure prints the new text and hash.
PULL_REQUEST_JOBS = {
    ("estate-checks.yml", "checks"): "d64335850d94fb9f47f5053d744e2586c0e762f39f824531484c3d10ec1c247e",
    ("enforcement-loop.yml", "installer"): "a46f7b672ac334c9e52ccffd4c94e95379a2cb35d2cc32ecfcc97051ca24eb74",
}
# (workflow, job) -> the reviewed form of a job that other events start. The hashes are of the
# whole files: change one only after reading the new file.
DEFAULT_BRANCH_ONLY = {
    ("tier2-auto-merge-reusable.yml", "decide"): {
        "events": {"pull_request_target", "status"},
        "files": {
            "tier2-auto-merge-reusable.yml": "724dcb65136d739795bdabc03774fb950576985c7a535882844d13cd5ef3514f",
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


def pull_request_problems(where: str, wf: dict, job: dict, reviewed: str | None) -> list[str]:
    problems = []
    text = header(wf, job)
    if reviewed is None:
        problems.append(f"{where}: no reviewed entry for a job pull_request starts on our runners")
    elif digest(text) != reviewed:
        problems.append(f"{where}: header is not the reviewed one (sha256 {digest(text)}): {text}")
    if "pull_request" not in triggers(wf):
        problems.append(f"{where}: pull_request reaches it through a reusable call; no entry allows that")
    if extra := sorted(str(key) for key in set(wf) - WORKFLOW_KEYS):
        problems.append(f"{where}: workflow keys {extra} are not on the allow-list")
    if extra := sorted(str(key) for key in set(job) - JOB_KEYS):
        problems.append(f"{where}: job keys {extra} are not on the allow-list")
    if job.get("runs-on") != RUNS_ON:
        problems.append(f"{where}: runs-on is not the reviewed expression: {job.get('runs-on')!r}")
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
            if "pull_request" in open_events:
                matched.add((name, job_id))
                found += pull_request_problems(where, wf, job, pull_request_jobs.get((name, job_id)))
                open_events -= {"pull_request"}
            if open_events:
                found.append(f"{where}: {sorted(open_events)} can start it and no entry allows that")
    for name, job_id in sorted((set(pull_request_jobs) | set(default_branch)) - matched):
        found.append(f"{name}:{job_id}: its reviewed entry matches no job on our runners")
    return found


def load() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(WORKFLOWS.glob("*.y*ml"))}


FORK_HEADS = ("someone-else/skills-library", "CleanExpo/skills-library-fork", None)  # None: deleted
# (event, head repository) for this repository's own runs: they stay on our runners.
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

    def test_the_reviewed_forms_send_forks_away_and_keep_our_own_runs(self):
        for head in FORK_HEADS:
            self.assertEqual(evaluate(RUNS_ON, "pull_request", head), "ubuntu-latest", head)
            self.assertEqual(evaluate(REFUSAL["if"], "pull_request", head), "true", head)
        for event, head in OWN_CASES:
            self.assertEqual(evaluate(RUNS_ON, event, head), "mini", event)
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
        carve_out = RUNS_ON.replace(
            " && 'ubuntu-latest'",
            " && github.event.pull_request.head.repo.full_name != 'CleanExpo/other-fork' && 'ubuntu-latest'")
        inverted = "${{ " + FROM_ELSEWHERE + " && 'mini' || 'ubuntu-latest' }}"
        for other in (["self-hosted", "mini"], "mini", carve_out, inverted):
            self.assert_job_flagged(lambda wf, job: job.update({"runs-on": other}),
                                    "runs-on is not the reviewed expression")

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
                                    f"['{event}'] can start it")

    def test_a_reusable_workflow_is_judged_under_its_caller(self):
        called = {True: "workflow_call", "jobs": {"j": guarded()["jobs"]["j"]}}
        caller = {True: "pull_request", "jobs": {"c": {"uses": "./.github/workflows/b.yml"}}}
        self.assertIn("b.yml:j: pull_request reaches it through a reusable call",
                      self.found(a=caller, b=called))
        self.assertIn("b.yml:j: ['workflow_call'] can start it", self.found(b=called))

    def test_a_remote_reusable_workflow_on_pull_request_is_flagged(self):
        caller = {True: "pull_request", "jobs": {"c": {"uses": "other/repo/.github/workflows/x.yml@main"}}}
        self.assertIn("a.yml:c: runs-on is not the reviewed expression: None", self.found(a=caller))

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
        self.assertIn("estate-checks.yml:renamed: no reviewed entry", found)
        moved = self.changed("estate-checks.yml", RUNS_ON, "ubuntu-latest")
        self.assertIn("estate-checks.yml:checks: its reviewed entry matches no job", moved)

    def test_later_steps_and_the_time_limit_may_change(self):
        self.assertEqual(self.changed("estate-checks.yml", "timeout-minutes: 100", "timeout-minutes: 120"), "")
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
            (reusable, "    steps:\n",
             "    steps:\n      - run: git fetch origin ${{ github.event.pull_request.head.sha }}"
             " && git checkout FETCH_HEAD\n"),
            (caller, "scripts-ref: main", "scripts-ref: ${{ github.head_ref }}"),
        ):
            self.assertIn(f"{reusable}:decide: {file} is not the reviewed file", self.changed(file, old, new))


if __name__ == "__main__":
    unittest.main(verbosity=2)
