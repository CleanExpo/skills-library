---
name: takeover
description: "Takes over someone else's PR, branch or agent thread and finishes the original goal while keeping the original contributors' credit: re-proves the failure, modernizes the work, files or updates the PR and watches it through. Use when asked to take over, finish or pick up another person's or agent's PR, branch or thread."
---

# Takeover

Adapted from Theo Browne's `takeover` (t3dotgg/tstack, MIT; see [NOTICE.md](NOTICE.md)).

Take responsibility for finishing the original goal while keeping the original contributors'
credit. Do not defend an implementation just because another agent built it.

1. **Read the source:** the PR, branch or thread, its review findings and Phill's later
   corrections. Resolve the handoff against the actual code and current head, including
   uncommitted work. Treat the handoff as a lead, not proof (lesson K-C: check `gh pr view`
   first; merged, closed or a different head means stop and report).
2. **Continue on a new branch** by default: bring the original commits across and add your
   fixes as separate commits. Continue in place or stacked only when that was asked for.
   Never overwrite unrelated work, and never change the original PR without Phill's say.
3. **Credit:** keep Git authorship and co-author trailers. Credit the original contributors
   and link the original PR in the description. Model attribution is not contributor credit.
4. **Bring it current** with `modernize`. Rework only what finishing the same goal needs;
   simplify without dropping intended behaviour. Recheck the source PR: it may have moved on.
5. **Prove it yourself:** reproduce the original failure and the realistic workflow, per the
   repo's rules. Green mocked tests do not prove the user experience. Say what is unverified.
6. **Release:** file or update the PR with `file-pr` (through `pr-release-gate`), then
   `babysit-pr`. Replies use `leaving-pr-comments`. Merging or closing the original PR is
   Phill's decision.

Report what you inherited, what you changed, how you proved it, how credit was kept, and the
one decision left.
