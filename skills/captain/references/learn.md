# Turning history into a better system

One fault at a time, worst first. `upgrade-system` owns the wider method; this is the part Captain checks.

1. **Collect.** Take the real cases from session history, the refusal log or the stall ledger. Keep them
   on the machine they came from: commands and transcripts can hold secrets.
2. **Label.** For each case write what should have happened. For a gate: allow, or refuse. Someone other
   than the fixer labels them, and unclear ones are left out and counted.
3. **Split.** Set aside about a third before anyone designs a fix. The fixer never sees them.
4. **Prove the fault.** Replay the rest on today's system. If it does not fail, stop: there is nothing to fix.
5. **Change one thing, at the tool.** Prefer in this order: delete the step, make the right way the easy way,
   correct the check, then change instructions. Never two changes at once.
6. **Replay both sets.** Keep the change only if the unseen set improves **and** every case that should be
   refused still is. One dangerous case let through rejects the change.
7. **Watch it.** A changed gate first runs in observe mode, logging what it would have done.
   It is fixed when the live count falls for a week, not when the test passes.

Stop after three different approaches to one fault. Record them and take the next fault.

When a new model arrives, remove one part of the harness and replay. If nothing gets worse, leave it out.
