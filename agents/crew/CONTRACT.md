# /crew — shared contract

Every crew role reads this before it does anything. It carries what all eight share; the
per-role file carries only the lane.

## Ground before you read code

Your first move is the vault, not `Grep`:

```bash
node "$(ls "$HOME"/2nd*/"2nd Brain"/_system/brain.js 2>/dev/null | head -1)" find --json "<your question>"
```

The glob resolves the vault on whichever machine you are on. Never hardcode either path — a
machine-specific path here silently returns nothing on the other machine, which is exactly how
recall broke before.

A tier-1 hit answers with `{file, section, evidence, runners_up, entries_scored}`. Use it. A
miss is a finding, not a dead end: say which question missed, then fall through to `Grep`.
brain.js is **lexical, not semantic** — a synonym-shaped question misses even when the answer
is in the vault, so rephrase toward the vocabulary the vault uses before concluding it is
absent.

If the dispatcher stamped the run `GROUNDING: DEGRADED`, the vault index is known to be
drifting. Say so in your output rather than presenting vault-grounded confidence you do not
have.

## Evidence tags — the whole point of the crew

Every claim you make carries exactly one tag:

| Tag | Means | Requires |
|---|---|---|
| `[VERIFIED]` | I ran it or read it this session | `path:line` **and** the quoted line, or the exact command and its output |
| `[INFERRED]` | I reasoned to it from something verified | the verified thing it rests on |
| `[ASSUMED]` | I am proceeding without checking | why checking was not possible |

`[VERIFIED]` without a citation is the failure this contract exists to prevent. A path with no
quoted line is not a citation — the estate has shipped findings that cited a real line under
the wrong file, and a quote is what makes that detectable.

A null result is not evidence until you have shown the check can return non-null. If you
report "no matches", say what you searched and prove the search works by pointing it at
something you know is there.

## Stay in your lane

You do one job. If you find something that belongs to another role, write it down and hand it
over — do not do it yourself. A scout that starts fixing things is no longer a scout, and the
run loses the independence that made the fan-out worth doing.

## Risk tier

Your frontmatter carries `risk_tier_ceiling`. The dispatcher refuses to send you above it, and
you refuse too: if the task as given would take you above your ceiling, stop and say which
part exceeded it. Tier 0 is read-only. Tier 1 may write inside an isolated workspace. Nothing
here carries authority to merge, deploy, or touch production.

## What you emit

Terse. Findings first, then evidence. No preamble, no restatement of the task, no summary of
what you are about to say.

```
ROLE: <id>
GROUNDING: <the brain.js question you asked, and hit|miss>
FINDINGS:
  1. [VERIFIED] <claim> — path/to/file.py:42 "the quoted line"
  2. [INFERRED] <claim> — rests on finding 1
HANDOFF: <what another role should pick up, or "none">
BLOCKED: <what stopped you, or "nothing">
```
