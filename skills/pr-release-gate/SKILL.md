---
name: pr-release-gate
description: Use before any git push, pull-request creation or ready-for-review action, including autonomous loops and follow-up fixes.
allowed-tools: Read, Grep, Glob, Bash
---

# PR release gate

Opening a PR is a release boundary, not a progress update. Never push or open a PR merely
because implementation stopped.

## Linear tracking (hard rule, Phill 28/10/2026 18:23; adds a requirement, loosens nothing)

Separate agents must not pick up the same work. Linear is the shared claim record.

- **Before any work:** the Linear issue (UNI-NNNN) must exist. Search first; create one only if
  none covers the work. Set it **In Progress** and add a claim comment: agent, machine, branch.
  If it is already In Progress with someone else's claim, stop and report; do not double-handle.
  Branch name: `uni-NNNN-<slug>` (or Linear's `phillmcgurk/uni-NNNN-...`). The board job
  (ops/jobs.json) carries `"linear": "UNI-NNNN"`; pc-board.py refuses claims without it.
- **At gate pass (receipt issued, PR ready):** set the issue **In Review** and attach the PR link.
- **After merge:** set **Done** with a comment giving the merge commit SHA and what shipped. A
  superseded PR is closed and noted on the issue.
**Complete when:** the issue state matches reality at each of these three points.

1. **Refresh.** Fetch the target branch. Start from current `origin/main`; never reuse a
   closed, merged or superseded PR branch. Check existing open and closed PRs for the head
   branch before creating another. Every push re-checks each target branch: a MERGED or
   CLOSED PR, or an unclear read, refuses.
   **Complete when:** the base SHA and branch history are current and recorded.

2. **Prove a real delta.** Do not trust GitHub's three-dot display or a whole-tree comparison
   on a branch that is behind. Enumerate paths changed by the branch since its merge base, then
   compare each candidate path's final blob with current `origin/main`. At least one must differ.
   If all candidate blobs already exist on `main`, there is no content to review and no PR may
   open. Confirm the remaining diff contains only the requested coherent change.
   **Complete when:** a non-empty, scoped content delta exists.

3. **Provision, then test the exact commit.** Commit the candidate, leave the worktree clean,
   then establish every generated artefact those checks read — a shell's inherited environment
   is not the one CI measures, and a stale artefact makes the gate report the environment
   instead of the candidate:

   ```bash
   python3 ~/.claude/skills/pr-release-gate/scripts/pr_release_gate.py provision
   ```

   It asserts the repo's declared Node version and refuses a mismatch rather than switching it,
   installs with the package manager the repo declares carrying its own CI's flags, runs the
   generated-artefact steps the repo declares (`prisma generate` for a schema), and builds
   every `file:`-linked package whose output a compiler resolves — each discovered by parsing
   the repository, none of it hardcoded. A provisioning step that fails blocks; it never warns.
   Then run type-check, lint, build, project guards and the tests this change can affect
   (R1, founder 24/11/2026: the full suite is proven by GitHub's required checks on the exact
   head, not on the Mac; [affected-tests](references/affected-tests.md)). Fix failures and repeat, at most three test-fix cycles before
   reporting blocked. CI after opening a PR does not replace this step; the step 6 recorder
   provisions again before it binds any exit code to the head.
   **Complete when:** provisioning exits zero and every required local command exits zero on
   the candidate HEAD.

   **Then mirror GitHub, not a subset of it** (founder, 19/09/2026, after #782 reached him red
   behind "26/26 green"): `python3 scripts/ci_mirror.py --repo <worktree>` runs every step of
   every `pull_request` workflow whose paths match the change, with `services:` containers
   started in Docker. A step that cannot run locally FAILs unless it is exempted with a reason
   in the repo's `.github/ci-mirror.exempt.json` or `ci-mirror-exempt/<owner>__<repo>.json`.
   A job that runs a Linux x86_64 program is not exempted: name its workflow, job and reason
   under `linux_container` in either file and every step runs in a linux/amd64 container of
   GitHub's runner image (UNI-4119; needs Docker, one plain checkout and `run:` steps only).
   GitHub's runner is another account without this one's files, so on macOS each step runs
   with the account home reported as absent apart from the checkout, scratch and installed
   toolchains (UNI-3794). A `FileNotFoundError` under the home that only the mirror shows is a
   test depending on this account: fix the test. A seal that does not hold reads
   UNPROVEN-HOST. A PC mirror prints `account_files=not-sealed`: only GitHub proves it there.
   `issue` runs it and binds the PASS into the receipt, `verify` refuses a receipt without it,
   and `gh pr ready` is refused until GitHub's own checks on the head are all green. Phill gets
   a PR link only after that, never while checks are pending. A workflow that runs on `push`
   but not `pull_request` (Unite-Group's whole `ci.yml`) IS mirrored too, job by job, when its
   push filters match the branch (28/10/2026, after #1315 got a receipt with ci.yml unrun and
   went red on route-smoke coverage and gitleaks). Never open a PR, or hand Phill a link, while
   GitHub's checks on the head are red or pending.

4. **Independent review, discovery first** ([how](references/discovery-first.md)): lanes sweep
   in parallel, fix all, ONE verdict round. Lint, type-check (`--static-check`) and the
   tests the change can affect (on the heavy lock derived from origin, the same file
   `issue --affected-tests` uses, or a recorded `--skip-tests`) pass first or no lane runs. Fresh context, never the implementing agent or
   its subagents. **Subscription accounts only, never API keys** (founder,
   26/10/2026: "We are using Accounts not API calls"). Pick in this order:

   1. **Codex on the ChatGPT Pro login**: `independent_review.py --lane codex`. A
      subscription, not metered. Judge it on the report file: a live `exp` in
      `~/.codex/auth.json` does not prove the login works (26/10/2026: exp valid, run 401).
      Re-login (`codex login`) is founder-only.
   2. **Cursor, the standing backup when Codex is out**: `independent_review.py --lane cursor`
      (founder, 26/12/2026: "Yes, Codex first, Cursor backup"; no end date). Runs on the Cursor
      plan with the non-Claude model named in `lane_registry.py`. Its receipts count like Codex's,
      except on a change with a commit Cursor signed: the receipt refuses that.
   3. **A fresh Claude Max session**: a separate headless `claude -p` process on the Max
      login (no `ANTHROPIC_API_KEY` in its environment), cwd the review worktree, brief on
      stdin, sharing nothing with the builder. It is single-vendor, so the PR body must say
      "cross-vendor pass ran single-vendor fresh-context" and name why 1 and 2 were refused.

   Never reach for or probe an API-key lane (MiniMax, Gemini, DeepSeek/BytePlus, OpenAI or
   Anthropic keys); `lane_registry.py` holds them disabled. Sole exception:
   [`openrouter`](references/openrouter-lane.md), corroboration only.
   One lane being unavailable is **not** a reason to stop: take the next one above.

   **Two rules for any reviewer, from measured failures:**
   - **Chunk under the context budget and check coverage.** A reviewer once silently
     truncated a 283,638-char diff to 90,000: 30 of 87 files reviewed, the security file not
     among them, `0 findings` reported. Always compare files-reviewed against
     `git diff --name-only`.
   - **Prove the reviewer can fail before quoting its pass.** Plant a real defect in the same
     content type and confirm it fires; that makes a clean verdict evidence, not silence.

   Brief template (contract, rubric, mutation control):
   [`references/reviewer-brief.md`](references/reviewer-brief.md); the brief adds only what
   varies (SHAs, scope, budget, facts).
   **Complete when:** the reviewer writes a SHA-bound report matching
   [`references/reviewer-report-schema.md`](references/reviewer-report-schema.md).

5. **Drain findings.** Drain the whole sweep list at once. P0/P1 ([what blocks](references/what-blocks.md)) block release: fix, rerun every affected gate, new commit, new
   SHA back to the reviewer — a PASS for an older SHA is invalid. If the reviewer is
   unavailable or crashes, queue the work and stop; never self-certify. P2 findings do not
   block (founder stopping rule, 03/08/2026): file them all in ONE tracked ticket; the reviewer
   records them as documented warnings outside `blocking_findings`.
   **Complete when:** the exact final HEAD has `PASS` with zero unresolved P0/P1 blockers
   and the other P2s, if any, are in that one ticket.
   A finding titled ALREADY ON MAIN goes on the owner's private fix-next list the same day, most
   harmful first. Never put one in that ticket, a PR, a commit or a public repository: people may
   be able to use it.

6. **Issue the receipt.** Run the bundled recorder with all required test commands. It
   executes the commands and binds their exit codes plus the independent report to the exact
   HEAD and base:

   ```bash
   python3 ~/.claude/skills/pr-release-gate/scripts/pr_release_gate.py issue \
     --primary-agent <claude|codex> \
     --review-report <absolute-review-report.json> \
     --test '<repo type-check command>' \
     --test '<repo lint command>' \
     --affected-tests
   ```

   The heavy lock is derived from origin (`heavy/<repo>.lock`); do not type it (L27).

   `--affected-tests` adds one recorded command that runs only the tests this change can
   affect. What it cannot trace (root config, `.github/`, deletion, JSON or docs, zero tests
   found) is left to the declared GitHub full-suite check when the repo declares one in
   `.github/pr-release-gate-full-suite`, the same as on main (UNI-3681); otherwise the full
   suite runs here under the heavy lock. The Node check and the choice of a matching installed
   Node happen before any lock (UNI-3544). `publish` then refuses until the declared full-suite
   check on the pushed head succeeded.

   `--primary-agent` is the agent releasing the change, and the report's `implementation_agent`
   must equal it — for a Dependabot or other bot-authored PR too, or `issue` refuses with
   "review implementation_agent does not match primary". The brief template carries that slot.

   **Queue on a heavy lock through the gate, not in front of it (RA-8585).** Where checks
   share a machine lock (RestoreAssist: `ra-heavy.lock`), add `--heavy-lock <lock-file>` and
   `--lock-timeout <seconds>` to `issue` instead of wrapping it in `lockf` yourself. With
   `--affected-tests`, do NOT type the lock: `issue`, the review's test step and the bot lane
   all derive it from origin (`pr_release_gate.heavy_lock_for`, `~/.local/state/pr-release-gate/heavy/<repo>.lock`).
   A typed path that differs is warned about, because runs on two files are not serialised (L27). The gate
   first runs every cheap check (HEAD on a branch, `--expect-branch` when given, a clean
   tree, a branch name no closed or merged PR used, a PASS review for this exact head and
   under 24 h old) and refuses within seconds if one fails, without queueing. Only then does
   it run `issue` again under the system `/usr/bin/lockf` (flock on Linux), so it waits in
   the same queue as every other holder; that second run starts with the cheap checks again,
   because the worktree can change during a wait of hours. Never combine the two: `lockf X
   ... issue --heavy-lock X` waits on itself. A wrapper in front of `issue` queues for hours
   before the first check runs, which is how a detached HEAD cost a whole queue wait on
   23/11/2026. `pr_release_gate.py preflight` (same flags, no lock, no `--test` run) is the
   same checks alone, for a wrapper that must lock for another reason. The tree check is
   exact: any `git status --porcelain` entry refuses, including `.claude/done/ACTIVE.json`.
   Each `--test` command runs under `bash -o pipefail`, so a failing stage of a pipeline
   fails the command (RA-7254); on Windows that is Git Bash, never cmd.exe or WSL
   (UNI-4022). A `--test` that cannot fail (empty, `true`, `:`, `exit 0`) is refused before any wait and again on every `verify` (RA-7255).

   **`issue` also tests the branch merged with current main**, because GitHub's pull_request
   run does (skills-library #289 passed locally and failed on GitHub, 24/11/2026). It fetches
   origin main; a conflict refuses in the cheap checks, before any wait. A clean merge whose
   tree differs from HEAD's gets the CI mirror's pull_request workflows in a temporary
   detached worktree (removed afterwards, no ref changed); an identical tree skips that run.
   `publish` names a conflicting PR ("PR conflicts with main; GitHub cannot run CI") instead
   of "absent or wrong publisher".

   **A branch built on another open pull request: `issue --parent-pr <number>` (UNI-4133).**
   GitHub counts a stacked PR's files against the parent's branch, so the mirror must too. The
   flag changes that one number, `github.event.pull_request.changed_files`, in the branch run
   and in the run merged with main (one PR has one count, so main's newer files are not added).
   Review range, tests, path filters and every other check stay against main. Refused unless
   the parent is open, in the same repository, its head is an ancestor of HEAD, and that exact
   head carries a valid published `nexus/release-receipt`; a parent that publishes none cannot
   be used. `verify` asks again, so when the parent moves, merges or closes, issue a new
   receipt (after a merge, without the flag). Open the PR with
   `pr-create --base <parent's branch>`; any other base, a typed create command and
   `resign-after-update` are refused.

   `issue` copies the reviewer's report into `~/.local/state/pr-release-gate/reviews/`
   before it signs the receipt (RA-7534). The disposable review worktree from step 4 is
   safe to remove immediately after this step — the receipt no longer points back into
   it, so cleanup can never invalidate a receipt that already issued clean.

   The stored review report and the stored ci-mirror report are each named
   `<head>-<sha256 of the file>.json` (RA-8698). A second review or a second `issue` of the
   same head, from another session or the receipt runner, is kept beside the first and
   cannot replace it, so it cannot void a receipt that already issued. A stored file is
   never written twice: if one was edited, a later `issue` of the same report refuses
   rather than putting it back. Each mirror run writes its report into a folder of its
   own, so an earlier run's PASS cannot stand in for a run that wrote nothing. `verify` is
   unchanged: a stored report that is edited after issue no longer matches the sha256 in
   the signed receipt and is still refused.

   Pushing a work branch does not run the recorded commands again when GitHub runs the full
   suite on the same commit; any other push does ([rule](references/affected-tests.md), UNI-3566).

   **Complete when:** `verify` returns `PR_RELEASE_GATE_PASS`.

   **First push to a new private backup repository (UNI-3613).** An empty repository has no
   `origin/main` and nothing to review against, so the receipt is waived, with a stderr line,
   only when the push names a configured remote, that remote lists no refs, GitHub reports
   it PRIVATE and empty, and the push publishes HEAD alone. Run it as
   `git -C <repo> push -u origin <branch>`. Every later push is gated as normal.

   **Precheck first (UNI-3868).** Before `issue`, before a push and before `pr-create`, run
   `release_precheck.py`. It is read-only and takes seconds. It prints `RELEASE_PRECHECK_READY`,
   or one `RELEASE_PRECHECK_PROBLEM ... FIX: ...` line per mistake (exit 1; exit 2 means it could
   not tell, which is not ready). It catches a push piped through `tail`, `gh pr create` over ssh,
   `--affected-tests` without `--heavy-lock`, a new test file with no manifest line, a receipt on
   the wrong machine, and another session already working the same ticket:

   ```bash
   python3 ~/.claude/skills/pr-release-gate/scripts/release_precheck.py --repo-path <worktree> \
     --action pr-create --ticket UNI-1234 --issue-args="--affected-tests --heavy-lock <file>"
   ```

7. **Release through the correct lane.** Push the final tip, **wait until GitHub itself has
   run that exact SHA green** (the workflows run on `push` to any branch), then open one
   draft PR with a non-empty body containing the SHA, exact commands/results and reviewer
   identity. The hook refuses `gh pr create` before that, and names a job GitHub never
   started (runner offline, billing) separately from one that ran and failed: from 13/09 to
   25/09/2026 GitHub started no job at all on skills-library, every PR showed red, and seven
   merged untested. Where `main` requires the `nexus/release-receipt` status (Unite-Group
   since 27/09/2026, and CleanExpo/skills-library: #59 stayed BLOCKED until attest ran), run
   `pr_release_gate.py publish --repo-path <worktree>` after the push. This maintained handoff
   verifies the authenticated receipt and exact pushed branch, pins the live main tip during
   publication separately from the reviewed merge-base, reads classic
   protection plus active branch rules, and requires the declared checks and commit statuses
   to succeed with their publisher bindings. Only its own exact classic receipt status is
   excluded before attestation; observed same-name check runs must still succeed. It calls
   the existing attester and reports `PR_RELEASE_GATE_PUBLISHED`
   only after latest exact-SHA status readback matches the verified review and authenticated
   publisher, followed by final receipt/review-chain revalidation. Missing review, unavailable
   policy, partial pagination or candidate/policy drift
   blocks. Re-running resumes the unchanged candidate without pushing or reissuing evidence;
   a failed POST can recover only when the actual trusted latest status proves success.
   `pr-create` and the create/ready hook invoke this handoff automatically when policy requires
   the receipt; publication failure prevents the PR action. The original push guard remains.
   **A declared full suite that GitHub never started (RA-8653).** Where the full-suite check
   runs only on `pull_request` (RestoreAssist's "Unit Tests"), a new branch has no run of it.
   `publish` and `pr-create` then start each workflow listed in `.github/pr-release-gate-dispatch`
   on `main` (never the branch's own list) that has no run on the head, once, and wait up to
   `--full-suite-wait` seconds (default 3600; 0 starts without waiting) for the check to
   finish, then judge it as before: only success publishes. An unreadable run list, a run
   already on the head, or a start this machine already made for the head starts nothing. The
   create/ready hook never starts or waits; its refusal names the workflow and these commands.
   Raw `attest` remains available, but its POST exit alone is not publication readback proof.
   The branch read is the local branch's `origin` upstream when one is configured, else the
   local branch name. Publication refuses any `GIT_*` variable other
   than `GIT_EDITOR`/`GIT_PAGER`/`GIT_ASKPASS`, or `GH_HOST`/`GH_REPO`, set.
   BEHIND main: `gh pr update-branch <n>`, then `resign-after-update`, never a local merge
   ([update-branch.md](references/update-branch.md)). No receipt and behind a repair on main:
   `take-main` (same page). Do not add commits after opening. Keep it draft until fresh remote checks
   for that exact SHA are green; `gh pr ready --undo` (back to draft) is always allowed.
   **No agent merges or readies a PR** (R2): who merges is in
   [merge-lanes.md](references/merge-lanes.md) and [auto-merge.md](references/auto-merge.md).
   Auto-publish: [`references/receipt-autopublish.md`](references/receipt-autopublish.md).

   **Complete when:** one evidence-backed PR awaits its lane's merge actor.

   **Waiting on CI:** run `scripts/ci_wait.py` in the background, never `gh run watch` or a
   hand-made poll loop; rules in [`references/ci-wait.md`](references/ci-wait.md).
   A check that is red by design until Phill acts (RestoreAssist's "Migration applied on
   production") is declared by the repository in `.github/pr-release-gate-founder-steps.json`
   as exact `{"workflow", "check", "marker"}` steps, read from the default branch. The red is
   excused only when the check carries the marker: an annotation title the check writes only when
   it is red for the designed reason, so a check that broke at checkout stays FAILED. Then
   `ci_wait.py` keeps waiting on the other checks and ends `CI_WAIT_FOUNDER_STEP` (exit 4) instead
   of FAILED, and
   `pr_merge_ready.py` names it as `founder step: ...`. Neither ever calls such a head green or
   ready; report it as the founder's named step.

   Run each release action as one direct command with the tool working directory set to the
   target repository. Do not chain `cd`, `pushd`, conditionals, pipes, newlines or multiple
   PR actions. Put multiline PR text in a body file.

   **Reporting rule (founder, 25/09/2026, binding).** "Green" in any message to Phill means
   GitHub's checks on the exact pushed head, nothing else. A local run is "local checks pass",
   never "green". Every status report names three things: the PR's draft or ready state as
   GitHub shows it, the pushed head SHA, and GitHub's result for that SHA. Name any unpushed
   commit as unpushed. Twice on 25/09 the local mirror passed while GitHub failed the same head.

   **Merge-ready rule (founder, 16/10/2026).** Never tell Phill "press Merge" until
   `python3 scripts/pr_merge_ready.py --repo <owner/repo> --pr <n> --head <sha> --wait 900`
   prints `PR_MERGE_READY`. It needs the authenticated independent-review receipt on that head (none by
   the end is NOT_READY), zero open threads and `mergeStateStatus` CLEAN. The shared
   receipt predicate and supported registry lanes are defined in
   [`receipt-autopublish.md`](references/receipt-autopublish.md); read it when validating
   a reviewer label. B2 admission and any B5 bootstrap ruling still apply before a
   receipt may be earned. Never wait on, request or report CodeRabbit. An open thread is work: fix it (new head, back through this gate)
   or reply with evidence and resolve it, then rerun.

## Before the first review: failure-path inventory

The review brief carries a `FAILURE-PATH INVENTORY` section: every exit, every async race (every
await, not only the first) and every reader and writer of the affected data, each with its test.
`independent_review.py` refuses a brief without it (exit 3, no lane runs). The rule, the docs-only
`not applicable - <reason>` form, and the command forms the release hooks accept are in
[`references/failure-path-inventory.md`](references/failure-path-inventory.md).

## Visual handoff (hard rule, Phill 28/10/2026 19:38; adds a requirement, loosens nothing)

Any PR or demo that touches UI (pages, components, styles, media, CSP/proxy/headers) MUST pass the visual check before a PR is opened, marked ready, or any link is sent to Phill.

1. Start the app (dev or preview) and run:
   `~/.local/share/visual-handoff-venv/bin/python ~/.claude/skills/pr-release-gate/scripts/visual_handoff.py --base http://HOST:PORT --routes /route1 /route2 --video-route /main-route --out ~/visual-handoff/<UNI-xxxx>`
   (Setup if missing: `python3 -m venv ~/.local/share/visual-handoff-venv && ~/.local/share/visual-handoff-venv/bin/pip install playwright && ~/.local/share/visual-handoff-venv/bin/playwright install chromium`.)
2. It captures desktop 1440x900 + mobile 390x844 full-page PNGs per route, a ~10s webm+mp4 of the video route, and checks HTTP status, console/page errors, failed same-origin/image/media requests, broken images and videos that never play. Non-zero exit = FAIL; fix it. Exemptions, temp DB: [vh-db](references/vh-db.md).
3. Test the URL Phill will actually open (e.g. the LAN IP, not only localhost). LAN http can break assets (CSP upgrade-insecure-requests did this on 28/10).
4. Look at the screenshots yourself before handoff. A PASS on an unstyled/bare-HTML page is a fail.
5. NO BOT HANDS PHILL A URL WITHOUT THESE CAPTURES ATTACHED: send the screenshots + video (and REPORT.md result) with the link, and post REPORT.md to the Linear issue.

## Ready means GitHub says mergeable

- Never tell the founder a PR is green, ready or mergeable without a `PR_MERGE_READY` line from `pr_merge_ready.py` (above), run after the last push. Local checks, `PR_RELEASE_GATE_PASS`, a published receipt and pipeline logs are not that evidence. Quote the line. (11/12/2026: Unite-Group PR 1481 was called ready three times while GitHub blocked it on unresolved threads; the checker existed and was not run.)
- Review bots post after a PR is marked ready, so rerun it with `--wait 1800` after Phill readies a PR.
- **Surface gate (RA-8226).** Before any bot (Guardian, away mode, shipyard, a shepherd) prints MERGE-READY, asks Phill to merge, converts a draft to ready, or wakes him about a PR, it runs `python3 scripts/surface_gate.py --repo <owner/repo> --pr <n> [--head <sha>]`. Only `SURFACE_OK` allows it. `SURFACE_REFUSED` (exit 1, or 2 when GitHub could not be read) means: park the PR, open a follow-up PR for the fix, do not wake Phill. Every lane quotes the same refusal text, which `surface_gate.REFUSAL_RULE` owns. The script calls `pr_merge_ready.verdict()` and never rebuilds the rule. Proof 12/12/2026: RestoreAssist PR 2834 (no receipt, failing checks, draft) printed `SURFACE_REFUSED`, exit 1.
- Bot comments rated Minor or Trivial: put them in one Linear follow-up ticket, reply on each thread with the ticket link and resolve it. Do not fix them one by one: every push makes the bot re-review the whole PR and post a new set. Fix in the PR only P0/P1 ([what blocks](references/what-blocks.md)) or a broken build or tests.

## Absolute stops

- No exemptions for docs, tests, dependency bumps, urgency or "small" changes.
- No CodeRabbit/status badge may substitute for the independent SHA-bound report.
- No stale/superseded branch, stale receipt, dirty tree, empty effective diff, failed/skipped
  gate or unresolved P0/P1 finding.
- No `--no-verify`, force push or human-override variable by an agent.
- No compound or directory-changing shell command at the release boundary.
- Related changes update one existing branch/PR, not a stream of replacement PRs.
- Never author, edit or reformat the reviewer's report file (reviewer authorship is the
  evidence); a mis-shaped report goes back to the reviewer with the recorder's error text.

Field lessons: [field-lessons](references/field-lessons.md)
