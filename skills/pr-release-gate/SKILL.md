---
name: pr-release-gate
description: Use before any git push, pull-request creation or ready-for-review action, including autonomous loops and follow-up fixes.
allowed-tools: Read, Grep, Glob, Bash
---

# PR release gate

Opening a PR is a release boundary, not a progress update. Never push or open a PR merely
because implementation stopped.

## Gate

1. **Refresh.** Fetch the target branch. Start from current `origin/main`; never reuse a
   closed, merged or superseded PR branch. Check existing open and closed PRs for the head
   branch before creating another.
   **Complete when:** the base SHA and branch history are current and recorded.

2. **Prove a real delta.** Do not trust GitHub's three-dot display or a whole-tree comparison
   on a branch that is behind. Enumerate paths changed by the branch since its merge base, then
   compare each candidate path's final blob with current `origin/main`. At least one must differ.
   If all candidate blobs already exist on `main`, there is no content to review and no PR may
   open. Confirm the remaining diff contains only the requested coherent change.
   **Complete when:** a non-empty, scoped content delta exists.

3. **Test the exact commit.** Commit the candidate, leave the worktree clean, then run the
   repository's complete relevant definition of done: type-check, lint, tests, build and
   project guards. Fix failures and repeat, at most three test-fix cycles before reporting
   blocked. CI after opening a PR does not replace this step.
   **Complete when:** every required local command exits zero on the candidate HEAD.

4. **Independent review.** Give a second agent a fresh context and the exact base SHA, HEAD
   SHA, diff and test evidence. The reviewer must not be the implementing agent or one of its
   implementation subagents. Prefer the other CLI: Claude implementation -> Codex review;
   Codex implementation -> Claude review. Require review of architecture, correctness,
   security, tests, error handling, duplication and repo conventions.
   **Complete when:** the reviewer writes a SHA-bound report using
   [`references/reviewer-report-schema.md`](references/reviewer-report-schema.md).

5. **Drain findings.** P0 and P1 findings block release: fix, rerun every affected gate,
   create a new commit and send the new SHA back to the independent reviewer. A PASS for an
   older SHA is invalid. If the reviewer is unavailable or crashes, queue the work and stop;
   never self-certify.
   P2 findings do NOT block (founder stopping rule, 03/08/2026): file each as a tracked
   ticket and have the reviewer record it as a documented warning outside
   `blocking_findings` — verdict `PASS` when no P0/P1 remains. Rationale: a reviewer
   instructed to default to FAIL always finds something, so a gate that blocks on every
   severity terminates only on luck, never on the code being good. Severity
   classification stays the reviewer's call; the disposition of P2s is policy.
   **Complete when:** the exact final HEAD has `PASS` with zero unresolved P0/P1
   blockers and every documented P2 carries a ticket reference.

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

   **Complete when:** `verify` returns `PR_RELEASE_GATE_PASS`.

7. **Release through the correct lane.** Push the final tip and open one draft PR with a non-empty
   body containing the SHA, exact commands/results and reviewer identity. Do not add commits after
   opening. Keep it draft until fresh remote checks for that exact SHA are green.

   The default lane stops for human merge. The sole founder-ratified exception is
   `UG-AUTONOMY-001` (24/07/2026) for **CleanExpo/Unite-Group, CARSI and RestoreAssist**. In those
   repositories only, an automatic merge controller may merge the exact reviewed PR head without
   another routine founder confirmation when all of these bind to the same immutable final SHA:

   - frozen acceptance criteria are complete;
   - every independently defined deterministic required check is present, current and passing;
   - every rejection is resolved and independently re-reviewed;
   - Claude built and standalone Codex independently reviewed, or explicitly assigned different
     model families filled those roles;
   - 100% of the eligible hash-bound Board roster approves;
   - the deterministic constitutional verifier passes;
   - no new or increased direct cost is introduced;
   - no constitutional amendment is included;
   - no required credential or privilege is missing;
   - no unresolved authority conflict remains;
   - branch protection and repository rules remain satisfied;
   - rollback and post-action verification evidence are present; and
   - the controller uses an exact-head compare-and-swap guard so head drift fails closed.

   Any missing, stale, malformed, duplicate, ambiguous or mismatched evidence blocks the merge.
   Failed checks and reviewer findings return to repair; they are not founder-approval requests.
   New/increased cost, constitutional amendments, missing credentials/privileges, unresolved
   authority conflicts, or irreversible actions without tested rollback still stop for Phill.
   A candidate changing constitutional or release-authority controls cannot use the exception to
   authorise itself. Outside the three named repositories, human merge remains mandatory.

   **Complete when:** one evidence-backed PR awaits human merge, or an eligible named-repository PR
   has been merged by the exact-HEAD controller with immutable merge and post-action evidence.

   Run each release action as one direct command with the tool working directory set to the target
   repository. Do not chain `cd`, `pushd`, conditionals, pipes, newlines or multiple PR actions. Put
   multiline PR text in a body file.

## Absolute stops

- No exemptions for docs, tests, dependency bumps, urgency or "small" changes. `UG-AUTONOMY-001`
  changes only the final merge actor for its three named repositories; it does not waive any gate.
- No CodeRabbit/status badge may substitute for the independent SHA-bound report.
- No stale/superseded branch, stale receipt, dirty tree, empty effective diff, failed/skipped
  gate or unresolved finding.
- No `--no-verify`, force push or human-override variable by an agent.
- No compound or directory-changing shell command at the release boundary.
- Related changes update one existing branch/PR; they do not create a stream of replacement PRs.
