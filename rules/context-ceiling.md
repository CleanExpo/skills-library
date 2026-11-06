# Context ceiling

Founder directive (Phill, 03/09/2026, RA-7433). Honoured by discipline — nothing enforces it.

```
soft (stop taking new scope)  = min(350_000, 50% of window)
hard (write handoff and stop) = min(400_000, 55% of window)
auto-compact                  = autoCompactWindow 400000 + env CLAUDE_CODE_AUTO_COMPACT_WINDOW=400000
```

Whichever is tighter binds. 1M window → 350k / 400k. 200k window → 100k / 110k.

HARD RULE (Phill, 27/10/2026): auto-compaction runs between 350,000 and 400,000 tokens on
every machine. Both keys live in each machine's own `~/.claude/settings.json` (not synced);
never raise them, and never set CLAUDE_AUTOCOMPACT_PCT_OVERRIDE (it overrides the window and
on the PC put compaction at about 450k). A session started before a settings change keeps the
old value; restart long-running sessions after changing it.

- Check usage with `python3 ~/.claude/hooks/PreToolUse/context-ceiling.py --report`. It reads
  the harness's own per-turn accounting and fails closed. Do **not** use the `<total_tokens>`
  marker — that is remaining budget, not window usage.
- Handoffs go to `~/session-handoffs/`. **Never** a tracked repo path — origin is public.
  `/session-handoff` writes one, `/resume-from-handoff` picks it up.
- **Biggest lever: give noisy work (grep sweeps, log trawls, broad search) to a subagent.**
  Its tool output never enters your context, only its conclusion. Read the part of a file you
  need, not the whole file.

**Do not rebuild the enforcement hook.** It was built, audited twice, and abandoned as
structurally unwinnable: the hard line clears when a handoff file exists, but the constrained
agent must keep `Write` to produce that handoff — so it can always unlock itself. `git` must
stay permitted to commit work, and `git -c alias.x='!…'` makes it an arbitrary-command
carrier. Enforcement has to sit outside the agent's write scope (the runner that starts
sessions), not in a PreToolUse hook. The measurement half survives and is what `--report` uses.
