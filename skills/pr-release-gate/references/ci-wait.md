# Waiting on CI

Rule of 12/11/2026. All sessions on this account share one GitHub API allowance (5,000 calls
an hour). On 12/11 watchers spent it, and `gh run watch` exited 1 (HTTP 403) on a run that
was only queued.

Never open a PR, or hand Phill a link, while GitHub's checks on the head are red or pending.
The PR you open is a draft (UNI-2440); Phill clicks Ready, then Merge.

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
    workflow passed.
- Green also needs every `--require` name to have finished `success`. "Everything listed is
  green" is not enough: on 12/11 a review robot's check run finished neutral seconds after a
  push, before the Actions workflow had registered, and an earlier waiter said green.

## What it prints

| Output | Exit code |
|---|---|
| `CI_WAIT_GREEN` | 0 |
| `CI_WAIT_FAILED` | 1 |
| `CI_WAIT_UNKNOWN` | 3 |

The following are UNKNOWN, never a failed check and never green:

- a rate-limit refusal (HTTP 403 or 429);
- any other failed read;
- a page that came back cut short;
- an answer that is not the expected shape: a missing list or `total_count`, or a count that
  does not match the list;
- a combined commit status that is missing, or is not one of success, pending, failure or
  error;
- a combined commit status of failure or error with no failed status in the list;
- a required check that finished without success (neutral or skipped): it proves nothing;
- a required check not seen, or still running, at the timeout;
- a timeout.

Green needs positive evidence. Every list page goes through one strict reader,
`pr_merge_ready.page()`, so a missing field is never read as an empty list.
