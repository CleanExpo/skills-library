---
name: pr-release-gate
description: Use before any git push, pull-request creation or ready-for-review action, including autonomous loops and follow-up fixes.
allowed-tools: Read, Grep, Glob, Bash
---

# PR release gate

Opening a PR is a release boundary, not a progress update. Never push or open a PR merely
because implementation stopped.

## Gate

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
   branch before creating another. Every push re-checks this: a MERGED or CLOSED PR on the
   branch name, or a failed read, refuses.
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
   Then run the repository's complete relevant definition of done: type-check, lint, tests,
   build and project guards. Fix failures and repeat, at most three test-fix cycles before
   reporting blocked. CI after opening a PR does not replace this step; the step 6 recorder
   provisions again before it binds any exit code to the head.
   **Complete when:** provisioning exits zero and every required local command exits zero on
   the candidate HEAD.

   **Then mirror GitHub, not a subset of it** (founder, 19/09/2026, after #782 reached him red
   behind "26/26 green"): `python3 scripts/ci_mirror.py --repo <worktree>` runs every step of
   every `pull_request` workflow whose paths match the change, with `services:` containers
   started in Docker. A step that cannot run locally FAILs unless it is exempted with a reason
   in the repo's `.github/ci-mirror.exempt.json` or `ci-mirror-exempt/<owner>__<repo>.json`.
   `issue` runs it and binds the PASS into the receipt, `verify` refuses a receipt without it,
   and `gh pr ready` is refused until GitHub's own checks on the head are all green. Phill gets
   a PR link only after that, never while checks are pending. A workflow that runs on `push`
   but not `pull_request` (Unite-Group's whole `ci.yml`) IS mirrored too, job by job, when its
   push filters match the branch (28/10/2026, after #1315 got a receipt with ci.yml unrun and
   went red on route-smoke coverage and gitleaks). Never open a PR, or hand Phill a link, while
   GitHub's checks on the head are red or pending.

4. **Independent review.** Dispatch a second reviewer — fresh context, never the implementing
   agent or its subagents. **Subscription accounts only, never API keys** (founder,
   26/10/2026: "We are using Accounts not API calls"). Pick in this order:

   1. **Codex on the ChatGPT Pro login**: `independent_review.py --lane codex`. A
      subscription, not metered. Judge it on the report file: a live `exp` in
      `~/.codex/auth.json` does not prove the login works (26/10/2026: exp valid, run 401).
      Re-login (`codex login`) is founder-only.
   2. **Cursor on its plan**: `agent -p`, when routed in `lane_registry.py`.
   3. **A fresh Claude Max session**: a separate headless `claude -p` process on the Max
      login (no `ANTHROPIC_API_KEY` in its environment), cwd the review worktree, brief on
      stdin, sharing nothing with the builder. It is single-vendor, so the PR body must say
      "cross-vendor pass ran single-vendor fresh-context" and name why 1 and 2 were refused.

   Never reach for an API-key lane (OpenRouter, MiniMax, Gemini, DeepSeek/BytePlus, an
   OpenAI or Anthropic API key) to fill the slot, and never probe for one. `swarm_review.py`
   and those lanes are retired from routing; `lane_registry.py` holds them disabled.
   One lane being unavailable is **not** a reason to stop: take the next one above.

   **Two rules for any reviewer, from measured failures:**
   - **Chunk under the context budget and check coverage.** A reviewer once silently
     truncated a 283,638-char diff to 90,000: 30 of 87 files reviewed, the security file not
     among them, `0 findings` reported. Always compare files-reviewed against
     `git diff --name-only`.
   - **Prove the reviewer can fail before quoting its pass.** Plant a real defect in the same
     content type and confirm it fires. Four such controls (TypeScript, `.mjs`, markdown,
     Python) took minutes and are what makes a clean verdict evidence rather than silence.

   Use the brief template in
   [`references/reviewer-brief.md`](references/reviewer-brief.md) — the brief carries only
   what varies (SHAs, scope, budget, known facts); the template carries the report contract
   and the review rubric, including the mutation-control requirement.
   **Complete when:** the reviewer writes a SHA-bound report matching
   [`references/reviewer-report-schema.md`](references/reviewer-report-schema.md).

5. **Drain findings.** P0/P1 block release: fix, rerun every affected gate, new commit, new
   SHA back to the reviewer — a PASS for an older SHA is invalid. If the reviewer is
   unavailable or crashes, queue the work and stop; never self-certify. P2 findings do not
   block (founder stopping rule, 03/08/2026): file each as a tracked ticket; the reviewer
   records them as documented warnings outside `blocking_findings`.
   **Complete when:** the exact final HEAD has `PASS` with zero unresolved P0/P1 blockers
   and every documented P2 carries a ticket reference.

6. **Issue the receipt.** Run the bundled recorder with all required test commands. It
   executes the commands and binds their exit codes plus the independent report to the exact
   HEAD and base:

   ```bash
   python3 ~/.claude/skills/pr-release-gate/scripts/pr_release_gate.py issue \
     --primary-agent <claude|codex> \
     --review-report <absolute-review-report.json> \
     --test '<repo type-check command>' \
     --test '<repo lint command>' \
     --test '<repo test command>'
   ```

   `--primary-agent` is the agent releasing the change, and the report's `implementation_agent`
   must equal it — for a Dependabot or other bot-authored PR too, or `issue` refuses with
   "review implementation_agent does not match primary". The brief template carries that slot.

   `issue` copies the reviewer's report into `~/.local/state/pr-release-gate/reviews/`
   keyed by head SHA before it signs the receipt (RA-7534). The disposable review
   worktree from step 4 is safe to remove immediately after this step — the receipt no
   longer points back into it, so cleanup can never invalidate a receipt that already
   issued clean.

   **Complete when:** `verify` returns `PR_RELEASE_GATE_PASS`.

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
   Raw `attest` remains available, but its POST exit alone is not publication readback proof.
   The branch read is the local branch's `origin` upstream when one is configured, else the
   local branch name. Publication refuses any `GIT_*` variable other
   than `GIT_EDITOR`/`GIT_PAGER`/`GIT_ASKPASS`, or `GH_HOST`/`GH_REPO`, set. GitHub's "Update
   branch" button makes a new head and voids the receipt and the review; strict status checks
   are off on these repos, so tell the founder not to click it once a receipt exists. Do not add commits after opening. Keep it draft until fresh remote checks
   for that exact SHA are green; `gh pr ready --undo` (back to draft) is always allowed. Who merges — the human default and the `UG-AUTONOMY-001` exception with its full
   conditions — is defined in [`references/merge-lanes.md`](references/merge-lanes.md).
   **Auto-publish of earned receipts.** `scripts/receipt_autopublish.py` (launchd, every 2 minutes)
   runs `publish` for a green PR whose receipt this machine holds, so a PR does not sit BLOCKED
   when nobody re-ran it (Unite-Group #1247, skills-library #131, RestoreAssist #2543). Repos are
   discovered, not hand-listed. Unite-Group and skills-library are always checked. Any other repo
   is found from the git checkouts and linked worktrees under `~/.claude`, `~/*`,
   `/Volumes/Mini Mini 2T Storage/code/*`, `/Volumes/MacBook SSD EXT/agent-work/*`,
   `/Volumes/MacBook SSD EXT/claude-worktrees/*`, the Unite-Group worktree roots, and any paths in
   `RECEIPT_AUTOPUBLISH_ROOTS` (`os.pathsep`-separated), grouped by `origin` URL. A discovered repo
   is asked about on GitHub only while one of its worktrees here holds a `pr-release-gate.json`
   receipt, and only when `pr_release_gate.py`'s own `publication_policy` (classic protection plus
   repository/organisation rulesets) says `main` requires `nexus/release-receipt`; otherwise it is skipped.
   Every repo name (origin URLs, `RECEIPT_AUTOPUBLISH_REPO`, `_THREAD_REPOS`, `_EXCLUDE`) goes through one
   strict github.com parser; an unparseable name is dropped (excluded names fail closed). A broken
   checkout root is logged, makes the pass exit 1, and never stops the other repos.
   `CleanExpo/CCW-CRM` is excluded (founder lock, 13/11/2026): it is dropped before any `gh` call
   and cannot be publish-targeted, including through `RECEIPT_AUTOPUBLISH_REPO`. The floor is the
   `EXCLUDED_REPOS` constant; `RECEIPT_AUTOPUBLISH_EXCLUDE` (comma-separated `owner/repo`) can add
   to it, never remove from it. `RECEIPT_AUTOPUBLISH_REPO` still means that one repo only.

   **Complete when:** one evidence-backed PR awaits its lane's merge actor.

   **Waiting on CI:** run `scripts/ci_wait.py` in the background, never `gh run watch` or a
   hand-made poll loop; rules in [`references/ci-wait.md`](references/ci-wait.md).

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
   prints `PR_MERGE_READY`. It waits for CodeRabbit to finish on the head, then requires zero
   open review threads and `mergeStateStatus` CLEAN. DR-NRPG requires conversation
   resolution, so one open CodeRabbit thread leaves a PR BLOCKED with every check green.
   An open thread is work: fix it (new head, back through this gate) or reply with evidence
   and resolve it, then run the check again.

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
2. It captures desktop 1440x900 + mobile 390x844 full-page PNGs per route, a ~10s webm+mp4 of the video route, and checks HTTP status, console/page errors, failed same-origin/image/media requests, broken images and videos that never play. Exit non-zero = FAIL = stop and fix.
3. Test the URL Phill will actually open (e.g. the LAN IP, not only localhost). LAN http can break assets (CSP upgrade-insecure-requests did this on 28/10).
4. Look at the screenshots yourself before handoff. A PASS on an unstyled/bare-HTML page is a fail.
5. NO BOT HANDS PHILL A URL WITHOUT THESE CAPTURES ATTACHED: send the screenshots + video (and REPORT.md result) with the link, and post REPORT.md to the Linear issue.

## Absolute stops

- No exemptions for docs, tests, dependency bumps, urgency or "small" changes.
- No CodeRabbit/status badge may substitute for the independent SHA-bound report.
- No stale/superseded branch, stale receipt, dirty tree, empty effective diff, failed/skipped
  gate or unresolved P0/P1 finding.
- No `--no-verify`, force push or human-override variable by an agent.
- No compound or directory-changing shell command at the release boundary.
- Related changes update one existing branch/PR; they do not create a stream of replacement PRs.
- Never author, edit or reformat the reviewer's report file — reviewer authorship is the
  evidence; a mis-shaped report goes back to the reviewer with the recorder's error text.
