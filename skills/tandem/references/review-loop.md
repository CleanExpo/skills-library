# Review loop and council scoring (from tstack)

Adapted from Theo Browne's `sol-loop` and `council` (t3dotgg/tstack @ b4260d8, MIT; notice in
[`../../catch-up/NOTICE.md`](../../catch-up/NOTICE.md), same licence). Used by tandem step 7
("Attack") and by any pre-PR review a builder runs before `pr-release-gate`. It never replaces
the gate's independent, SHA-bound review.

## Lanes (this estate's rule, not upstream's)

- The second-vendor reviewer is the lane `lane_registry.py` picks under the current founder
  routing order: Codex by default; another vendor only while a dated founder exception is in
  force; a fresh Claude Max session as the recorded single-vendor degradation. Never an
  API-key lane. Upstream's three-provider council needs a Gemini or other key lane, so here a
  "council" is at most two independent lanes (the second-vendor lane plus a fresh Claude
  subagent). Do not invent a third.
- Rounds: Tier 2 work gets one round (block only on security exposure, data loss or a broken
  build or test). Tier 1 work loops until no P0/P1, inside the total cap of three failed
  rounds on one change (CLAUDE.md rule 7). Hitting the cap is a stop and a question to Phill,
  never approval.

## Brief (round 1)

```
Review only. Do not edit, commit, push, comment on PRs, or start subagents.
Repo: <abs path>
Base: <sha> (diff with `git diff <base>`, plus untracked files in `git status --short`)
Intent: <1-2 sentences>
Out of scope: <scope>
Checks: <results; note missing or pre-failing>

Read surrounding code. Find real bugs, broken callers, or mismatches with intent.
Skip style unless it hides a bug. Favour the smallest change.
Flag unneeded code, guards, or low-value tests (say whether to delete, trim, or fold).
Do not ask for tests on rare edge cases, UI polish, or nits. Only ask for a test if you name
the realistic regression and why existing checks miss it.

Severity: P1 (intent is broken or a real bug callers will hit), P2 (everything else).
Reply format:
VERDICT: APPROVE or CHANGES
S1 [P1|P2] <file>:<line> <issue>. Fix: <suggestion>
```

Write the brief as a plain correctness review (no "attack", "bypass" or "refute" wording; a
vendor refusal costs a round).

## Handling findings

- Verify each finding and its severity yourself before editing; wait for every lane in the
  round to finish first.
- Agree: smallest fix (prefer deleting or narrowing code), prove it, keep a permanent test only
  if it clears the repo's bar.
- Disagree: reply with `file:line`, a test or output.
- P2 or out of scope: decline in one line; collect P2s into one follow-up ticket.
- If review fixes grow the diff meaningfully (`git diff --shortstat <base>`), stop and ask.
- Follow-up rounds send the original brief, what was fixed or disputed with evidence, and the
  diff since the last round; ask only about open findings and changed code.

## Scores in the PR body

When lanes give scores, edit the PR description (not a comment) and put this table before the
attribution line. Write `no score` when a lane gave none; never invent one.

```markdown
## Review rounds

| Lane | Round 1 | Round 2 |
| --- | --- | --- |
| Codex (second vendor) | 7/10 | 9/10 |
| Claude (fresh session) | 8/10 | 10/10 |
```
