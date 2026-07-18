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

5. **Drain findings.** Any P0-P2 finding blocks release. Fix it, rerun every affected gate,
   create a new commit and send the new SHA back to the independent reviewer. A PASS for an
   older SHA is invalid. If the reviewer is unavailable or crashes, queue the work and stop;
   never self-certify.
   **Complete when:** the exact final HEAD has `PASS` with zero unresolved blockers.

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

7. **Release once.** Push the final tip, open one draft PR with a non-empty body containing
   the SHA, exact commands/results and reviewer identity. Do not add commits after opening.
   Keep it draft until fresh remote checks for that SHA are green; then mark ready for human
   review. Never merge autonomously.
   **Complete when:** one evidence-backed PR awaits human merge.

   Run each release action as one direct command with the tool working directory set to the
   target repository. Do not chain `cd`, `pushd`, conditionals, pipes, newlines or multiple PR
   actions. Put multiline PR text in a body file.

## Absolute stops

- No exemptions for docs, tests, dependency bumps, urgency or "small" changes.
- No CodeRabbit/status badge may substitute for the independent SHA-bound report.
- No stale/superseded branch, stale receipt, dirty tree, empty effective diff, failed/skipped
  gate or unresolved finding.
- No `--no-verify`, force push or human-override variable by an agent.
- No compound or directory-changing shell command at the release boundary.
- Related changes update one existing branch/PR; they do not create a stream of replacement PRs.
