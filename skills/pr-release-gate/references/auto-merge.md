# Tier 2 auto-merge (R2)

## Contents
- [The rule](#the-rule)
- [One owner per rule](#one-owner-per-rule)
- [Trust boundary](#trust-boundary)
- [Named limits](#named-limits)
- [Merge queue and nexus/release-receipt (the decision)](#merge-queue-and-nexusrelease-receipt-the-decision)
- [Settings Phill switches on](#settings-phill-switches-on)

Founder ruling 24/11/2026, "Yes, low-risk only". Design: `ops/pr-throughput-design-20261124.md`, R2.
Ticket: UNI-3547. Drafts: Phill's ruling 22.2, 25/12/2026, UNI-4306.

## The rule

- **Tier 2** (docs, tests, internal tooling and gate scripts, page copy, look and layout,
  dependency bumps) merges itself through GitHub auto-merge, or the merge queue when one is
  on, once every check and `nexus/release-receipt` are green on its exact head.
- **A Tier 2 draft** is marked ready by the workflow when being a draft is the only thing left
  (`pr_merge_ready.draft_only`: checks, receipt, threads and merge state all sound). The PR is
  then read and judged again from scratch, and merged only if it passes as a ready PR. The same
  "switched on" setting covers both steps.
- **A `reviewer=claude` receipt** waits for Phill. Ruling 22.2 asks for a PASS from a different
  model family than the builder; the receipt does not name the builder, and Claude builds here.
- **To park a finished PR**, draft or ready, do any one of these and the workflow leaves it for
  Phill: put "do not merge", "do not auto-merge", "merge last", "merge after" or "wip" in the
  title, or a tag such as `[hold]`, `[draft]`, `[unproven]`, `[blocked]` or `hold:`; add a
  `do-not-merge`, `hold`, `on-hold`, `wip` or `blocked` label; or turn a ready PR back into a
  draft. Hyphens, spaces and apostrophes are read alike. A workflow turning it back
  (RestoreAssist's ready-guard) is not a hold. One owner: `auto_merge.hold_reason`, on a read made
  straight before acting (`last_look`).
- **GitHub must have tested it.** Every check named in the base branch's
  `.github/pr-release-gate-full-suite` must have succeeded on the exact head. A repository with no
  such file never auto-merges.
- **Tier 1** (auth, sessions, roles and permissions, tenancy and RLS, billing and payments,
  database migrations, customer or personal data, secrets, AI in insurance claims) always
  waits for Phill. The workflow posts one comment, "Tier 1: waits for Phill", and nothing else.
- **CARSI** waits for Phill whatever the tier.
- **No agent** runs `gh pr merge` or `gh pr ready`. The release-gate hook refuses both
  (`AGENT_FORBIDDEN_ACTIONS` in `pr_release_gate.py`); `gh pr ready --undo` stays allowed.
  The workflow, on `GITHUB_TOKEN`, is the only thing that enables auto-merge or marks a Tier 2
  draft ready. Marking a Tier 1 draft ready is Phill's.

## One owner per rule

| Rule | Owner |
| --- | --- |
| Tier 1 or Tier 2 | `scripts/tier_classify.py` plus the repo's `.github/tier1-paths.txt` |
| Ready to merge (draft, exact head, checks, receipt, threads, merge state) | `scripts/pr_merge_ready.py` `evaluate` |
| A real receipt (shared registry-derived shape, publisher) | `pr_merge_ready.codex_blockers`, `receipt_autopublish.RECEIPT_DESCRIPTION` |
| Only a draft, nothing else wrong | `pr_merge_ready.draft_only` |
| Parked on purpose | `auto_merge.hold_reason` |
| GitHub ran the full suite | the repo's `.github/pr-release-gate-full-suite`, `auto_merge.missing_ci` |
| Act on the decision, and the merge-queue receipt carry | `scripts/auto_merge.py` (`decide_pr`, `decide_queue`) |
| Who may publish a receipt | the repo's `.github/receipt-publishers.txt` |

Unknown or unreadable input is Tier 1: an empty or partial file list, no `tier1-paths.txt`
on the base branch, an absolute path, `..`, a control character. A wrong Tier 1 costs a wait
for Phill; a wrong Tier 2 merges without him.

## Trust boundary

The workflow triggers on `status`, `pull_request_target` and `merge_group`. Each runs the
workflow file from the default branch, never from the PR head. It checks out skills-library's
scripts at `main` (another repository: at the full commit its caller pins) and reads `tier1-paths.txt` and `receipt-publishers.txt` from the PR's BASE
branch through the API. No PR-head code runs. A PR cannot loosen what judges it and merge
itself: every module the decision loads (`auto_merge.py` and the closure of its local imports,
today `tier_classify.py`, `pr_merge_ready.py`, `receipt_autopublish.py`) is Tier 1, computed by
`tier_classify.machinery_paths` from the imports, never kept by hand (a hand list missed two
judges on review round 1). Names are reserved, not only files: any file or folder in the
scripts directory named like ANY module the decision imports (`glob`, `datetime`, a
`pr_merge_ready/` package, any case or suffix) is Tier 1 (`reserved_names`), and
`auto_merge.py` appends its folder to `sys.path` so it can never shadow the standard library.
A PR whose base is not the default branch is refused, because both trust lists are read from
the base. `.github/`, `pr_release_gate.py`, the hooks and `settings.json` are listed in
`tier1-paths.txt`.

## Named limits

- The hook refuses `gh pr merge` and `gh pr ready`. It does not try to recognise the same
  actions sent another way (`gh api` with a GraphQL mutation or the REST merge endpoint,
  `curl` with a token). A text search for those cannot be complete (a query read from a
  file, a variable in the path) and would refuse harmless commands that mention the words.
  What still binds such a merge: branch protection requires `checks` and the exact-head
  receipt, admins included.
- `gh pr create` without `--draft` is still allowed with a receipt. A ready Tier 2 PR opened
  that way merges like a draft does. The release skill says to open drafts; enforcing `--draft` in
  the hook is a follow-up on UNI-3547.
- GitHub's "mark ready" names a PR, not a commit. A push in that instant makes an unjudged head
  ready; the workflow sees it in GitHub's answer and puts it back to draft. It cannot merge: every
  merge call is bound to the judged head.
- Whether a change can be reverted is not read by the workflow. The Tier 1 list carries it: put
  migrations and one-way scripts there.
- Run outside GitHub Actions, `auto_merge.py` only prints its decision (`in_workflow`). That stops
  an accident, not an agent that sets the variables; the branch rules bind that.
- Whether GitHub lets `GITHUB_TOKEN` mark a draft ready is unproven until the first real one. If
  it refuses, the run says so, stays green and the draft waits for Phill.
- Nothing re-runs the decision when a check finishes after the receipt, or a thread is resolved
  (UNI-4003). Such a PR waits; editing its title or description runs the decision again.

Auto-merge is enabled with `expectedHeadOid`, bound to the head that was judged. Every new
push re-runs the decision (`pull_request_target: synchronize`), and a head that is no longer
Tier 2 and green has auto-merge turned off. The receipt is per SHA, so a new head has no
receipt until the gate publishes one.

Merges done by `GITHUB_TOKEN` do not start new workflow runs (GitHub docs, "Triggering a
workflow from a workflow"). A `push` workflow on `main` does not run for an auto-merged
commit. Nothing in skills-library depends on one.

## Merge queue and nexus/release-receipt (the decision)

With a merge queue on, GitHub builds a commit on `gh-readonly-queue/main/pr-<n>-<sha>` and
waits for the required checks to report on it. The required checks cannot be set apart for
the queue ("Merge queue and pull requests checks are coupled", GitHub docs), so leaving the
receipt out of the queue's required set would mean dropping it from the PR's required set
too. That would let an unreceipted head merge. So the receipt is carried instead:

- `estate-checks.yml` (the `checks` context) runs on `merge_group`.
- `tier2-auto-merge.yml` runs `auto_merge.py queue` on `merge_group`. It posts
  `nexus/release-receipt` success on the queue commit only when all of these hold:
  the ref names exactly one PR and its 40-character head; that is still the PR's head; that
  head holds an independent-review receipt from a listed publisher; the queue commit's parent is the base or
  an already-carried queue commit; and the queue commit's tree equals
  `git merge-tree --write-tree <parent> <PR head>`.
- Anything else posts nothing, so the entry fails its required check and leaves the queue.
  It never lets an unreviewed head merge: the only new content in a carried commit is the
  receipted head.
- The carry status is posted by `github-actions[bot]` with the description
  `QUEUE carry pr=<n> head=<12 hex>`. That account is not in `receipt-publishers.txt`, and
  the description is not the gate's `PASS reviewer=...` shape, so a carry can never stand in
  for a PR-head receipt.
- Set the queue's maximum group size to 1 for the pilot. A group of several PRs is refused by
  the carry (its ref names one PR) and would stall.

## Settings Phill switches on

Click paths are for github.com. Agents do not change repository settings.

### CleanExpo/skills-library (pilot, first)

1. **Allow auto-merge.** Settings > General > Pull Requests > tick "Allow auto-merge".
2. **Actions may write.** Settings > Actions > General > Workflow permissions: "Read and write
   permissions" is not needed (the workflow asks for its own), but tick
   "Allow GitHub Actions to create and approve pull requests" only if a review requirement
   is ever added. Leave it off today.
3. **Required checks** (already on): Settings > Branches > `main` rule > "Require status checks
   to pass": `checks` and `nexus/release-receipt`. Keep "Do not allow bypassing" (admins
   included) on.
4. **Merge queue (optional, after a week of auto-merge).** Settings > Branches > `main` rule >
   tick "Require merge queue": merge method Squash, "Maximum pull requests to build" 1,
   "Minimum pull requests to merge" 1, "Only merge non-failing pull requests" on, status
   check timeout longer than the `timeout-minutes` of the `checks` job in
   `.github/workflows/estate-checks.yml` plus the wait for a free runner, or the queue treats
   a healthy run as failed. Without the queue, auto-merge alone is enough; turn on
   "Require branches to be up to date before merging" in the same rule so the receipt binds
   to the commit that lands.

The callers below need no access setting: skills-library is public.

### CleanExpo/RestoreAssist (after the pilot)

1. **First, let the new workflow start.** GitHub blocks `pull_request_target` workflows in a
   public repository unless an Actions policy names the file (UNI-3753). Settings > Actions >
   Policies: allow `.github/workflows/tier2-auto-merge.yml` for the events it uses. Do this
   before step 2 merges, or every PR gets a failed run.
2. By a reviewed PR: `.github/tier1-paths.txt`, `.github/receipt-publishers.txt`, and a caller
   named exactly `.github/workflows/tier2-auto-merge.yml` that `uses:
   CleanExpo/skills-library/.github/workflows/tier2-auto-merge-reusable.yml@<full commit>` with
   the same commit as `scripts-ref` and `runner: '"ubuntu-latest"'`.
3. Settings > Rules > Rulesets > the `main` ruleset: check that `nexus/release-receipt` is still a
   required status check. It must be on before step 4.
4. Settings > General > Pull Requests > "Allow auto-merge". This is the switch: until it, or a
   merge queue, is on, the workflow marks nothing ready and merges nothing.
5. Before a merge queue is ever turned on, every required CI workflow must trigger on
   `merge_group`.

Merging to RestoreAssist's `main` publishes the site, so there every auto-merge is also a release.

### CleanExpo/Unite-Group (after RestoreAssist)

Same steps as RestoreAssist, with Unite-Group's Tier 1 paths (Supabase migrations and
policies, auth, Stripe and billing routes, portal data). `UG-AUTONOMY-001` is unchanged by
this: that lane's conditions still apply to anything it merges.

### CARSI

Nothing. Excluded by name in `auto_merge.py` and in the reusable workflow's `if:`.
