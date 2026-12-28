# Waiting on CI

## Contents
- [How to wait](#how-to-wait)
- [What the waiter does](#what-the-waiter-does)
- [What it prints](#what-it-prints)
- [Founder steps (board card ONEPCT-CIWAIT-MIGRATION-RED-HIDES-PENDING-20261123)](#founder-steps-board-card-onepct-ciwait-migration-red-hides-pending-20261123)

Rule of 12/11/2026. All sessions on this account share one GitHub API allowance (5,000 calls
an hour). On 12/11 watchers spent it, and `gh run watch` exited 1 (HTTP 403) on a run that
was only queued.

## How to wait

Run the waiter in the background:

```bash
python3 scripts/ci_wait.py --repo <owner/repo> --sha <full 40-character sha> --require <check name>
```

`--require` is mandatory. Pass each check the repository requires before merge, once per
name. A check-run name or a commit-status context both count. Read a repository's list from
its branch protection:

```bash
gh api repos/<owner/repo>/branches/main/protection/required_status_checks --jq .contexts
```

skills-library (read 12/11/2026): `--require checks --require nexus/release-receipt`.

Never use `gh run watch` at its default pace, and never write a polling loop by hand.

## What the waiter does

- It reads the remaining allowance before every read. Below 200 calls it pauses until the
  reset, waiting at least 60 seconds. It returns UNKNOWN if the reset falls after its timeout.
- It reads a head's checks at most once every 5 minutes. A lower `--interval` is raised to
  300 seconds, and it says so.
- It judges checks with `pr_merge_ready.py`'s own rules (`read_checks` and `check_blockers`),
  not a copy of them. Those rules cover:
  - every check run, commit status and workflow run on the exact SHA;
  - a workflow run that has not finished counts as pending;
  - a finished workflow run that failed is a failure, unless a later run of the same
    workflow passed;
  - a workflow run or job that GitHub cancelled counts as pending while a later run of the
    same workflow is unfinished (UNI-3856). Then the rule above decides.
- Green also needs every `--require` name to have finished `success`. "Everything listed is
  green" is not enough: on 12/11 a review robot's check run finished neutral seconds after a
  push, before the Actions workflow had registered, and an earlier waiter said green.

## What it prints

| Output | Exit code |
|---|---|
| `CI_WAIT_GREEN` | 0 |
| `CI_WAIT_FAILED` | 1 |
| `CI_WAIT_UNKNOWN` | 3 |
| `CI_WAIT_FOUNDER_STEP` | 4 |
| `CI_WAIT_JOB_NOT_STARTED` | 5 |

## Jobs GitHub never started (UNI-3706)

From 13/09 to 25/09/2026, and again from 02/12/2026, GitHub refused to start jobs because of account
billing. Such a job ends in about three seconds with no steps, no runner and one note from GitHub. It
looks like a failed test, but nothing was tested.

- `pr_merge_ready.never_started_cause` is the one owner of that question. `ci_wait.py`,
  `pr_merge_ready.py` and the check before a pull request opens all ask it.
- For billing, the FIRST line from `ci_wait.py` and `pr_merge_ready.py` is `JOB NOT STARTED: ACCOUNT
  BILLING (...)` and the exit code is 5. Do not re-run the jobs and do not change billing: it is
  Phill's to fix (RA-8831). Every other red check is still listed below that line.
- Any other job that never started, for example because the runner is offline, is named as
  "GitHub never started this job". The exit code stays 1.
- It only explains a red result. It never makes one, and never turns one green. A job that cannot be
  read stays an ordinary failure, with a line saying it could not be read.
- Each of the three looks at most at 10 red jobs, two reads each (`never_started_causes`).
  `ci_wait.py` reads the API allowance again first, and looks at none when it is low or unread.

## Founder steps (board card ONEPCT-CIWAIT-MIGRATION-RED-HIDES-PENDING-20261123)

Some checks are red by design until Phill acts. RestoreAssist's "Migration applied on
production" stays red until the migration is applied to production. Without a declaration
that red is FAILED at once, so a waiter cannot tell whether the other checks are still running.

- A repository declares such checks in `.github/pr-release-gate-founder-steps.json`:
  `{"founder_steps": [{"workflow": "Migration merge gate", "check": "Migration applied on
  production", "marker": "Founder step: migration not applied on production", "why": "..."}]}`.
  Names are written as GitHub shows them and matched exactly. `marker` is the exact title of the
  annotation the check writes ONLY when it is red for the designed reason. A name proves which
  check ran, never why it failed: a migration gate that broke at checkout, or could not reach
  production, has the same name. `why` is optional and must be text. Any other shape
  (a missing, extra or repeated key, an empty or non-string name, `NaN` or `Infinity`, content
  that is not strict base64, UTF-8 and JSON) is refused as unreadable, never resolved to one
  reading. An empty list declares nothing.
- The file is read once per run from the repository's default branch, never from the PR head,
  so a pull request cannot declare its own red check. Only gh's own final `(HTTP 404)` line
  means no file, and so none declared: the whole last line must be gh's own
  `gh: ... (HTTP NNN)` and no other `(HTTP ` may appear in the text. Any other failed read,
  including one whose error text was cut short, is UNKNOWN, never an empty list. Base64 may be
  broken only by GitHub's own newlines, and a declaration nested too deep to read is UNKNOWN.
  A 404 from a token that cannot see the file reads as "no declaration"; that only turns the
  step back into a failure, never into green.
- Only a declared check that finished `failure` AND carries the declared marker counts as a
  founder step, together with its workflow run when nothing else in that run failed. The
  marker is read from the check's annotations, every page, up to the count GitHub reports
  (`pr_merge_ready.read_founder_markers`). Only a check that could be a founder step is read
  (`pr_merge_ready.founder_candidates`, the one owner of eligibility). A note with no title is
  not the marker. A short or unreadable read is UNKNOWN for that check only: a proven failure
  elsewhere on the head is still `CI_WAIT_FAILED`, with the unread marker listed beside it.
  Before the marker is read, the check's workflow file (the `path` its workflow run names) is
  read on the default branch and at the head (RA-9118). On pull_request GitHub runs the head's
  copy of a workflow, so a pull request could edit the workflow to write the marker itself.
  Only the same blob on both sides lets the marker count. A different blob, a file missing on
  either side, or a path that is not a file directly in `.github/workflows` is a plain failure,
  and its annotations are not read. A failed read, or a run with no path, is UNKNOWN for that
  check. Limit: only the workflow file is compared. Code the workflow runs from the head (a
  local action, or a script it checks out from the head) is not, so a declared workflow must
  run its gate from the base branch, as RestoreAssist's migration merge gate does. The
  comparison is with the default branch's tip, so a head that is behind a later change to the
  workflow, or a PR into another base branch, is a plain failure until it is updated. A token
  that cannot see the file also answers 404 and reads as "not on the default branch"; all three
  only withhold the excuse, never grant it.
  Before each poll the waiter keeps (`PIN_READS` + `MARKER_PAGES`) x 2 calls per declared step
  on top of its reserve, including the first poll. The check
  must come from GitHub Actions, and be the only check of its name in its suite. It must join exactly one
  workflow run through a valid check-suite id (`pr_merge_ready.workflow_of`, the one join that
  supersession in `read_checks` and in `pr_release_gate.py` also uses; a suite two workflow runs
  carry joins nothing, so its red is never superseded or excused). The declared workflow name
  must denote one workflow id on the head; two workflow files sharing a display name excuse
  nothing. A run superseded by a later green run, or a run
  from any app other than GitHub Actions, excuses nothing. A required name is let off its success proof only when
  every finished non-success run of that name is such an active founder step. A cancelled or timed-out run, a
  same-named check in another workflow, and a workflow that failed at startup all stay failures.
- Verdict order: any other failure is `CI_WAIT_FAILED` (the founder step is listed beside it).
  A required check that is unproven is `CI_WAIT_UNKNOWN` (the founder step is listed beside it
  too). Anything still running is pending,
  so the wait goes on. When only founder steps are left, the verdict is
  `CI_WAIT_FOUNDER_STEP`, exit 4.
- `CI_WAIT_FOUNDER_STEP` is never a pass. Report it as Phill's named step. Do not report it as
  a CI failure, and do not call the head green.
- `pr_merge_ready.py` uses the same rule (`pr_merge_ready.classify_checks`, the one owner). It
  lists the step as a `founder step: ...` blocker, never ready, with the suite id so that two
  runs stay apart. It reads the declaration on every fetch (ci_wait reads it once per run), so
  its `--wait` loop sees a change. Losing the declaration only turns the step back into a
  failure. Its `--wait` stops once only founder steps are left. A founder step never hides a
  merge conflict: with one present, `mergeStateStatus DIRTY` is always a hard blocker, beside any other.

The following are UNKNOWN, never a failed check and never green:

- a rate-limit refusal (HTTP 403 or 429);
- any other failed read;
- a page that came back cut short;
- an answer that is not the expected shape: a missing list or `total_count`, or a count that
  does not match the list;
- an answer with a repeated key or a `NaN`/`Infinity` constant (`pr_merge_ready.strict_json`,
  the one JSON reader for GitHub answers here and in `pr_release_gate.py`);
- a workflow run without a unique run id, a check-suite id, a workflow id and
  GitHub's UTC trigger time `YYYY-MM-DDTHH:MM:SSZ` in ASCII digits naming a real date and time,
  or one that names another head (`pr_merge_ready.checked_workflow_runs`), because the suite
  join and supersession depend on them; `pr_release_gate.py`'s supersession filter supersedes
  nothing from such a page, or from an incomplete one. A workflow name may be absent or null,
  as GitHub's schema allows: that run is read, but it can never match a founder-step declaration;
  a name that is present must be text;
- a check run without a text name and status, a finished one without a text conclusion, one
  that repeats another's check-run id, or one that names another head
  (`pr_merge_ready.checked_check_runs`); a queued or running check has no conclusion yet;
- a combined commit status that is missing, or is not one of success, pending, failure or
  error;
- a combined commit status of failure or error with no failed status in the list;
- a required check that finished without success (neutral or skipped): it proves nothing;
- a required check not seen, or still running, at the timeout;
- a timeout.

Green needs positive evidence. Every list page goes through one strict reader,
`pr_merge_ready.page()`, so a missing field is never read as an empty list.
