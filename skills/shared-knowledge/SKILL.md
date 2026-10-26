---
name: shared-knowledge
description: Use when changing, installing or debugging the fleet's session-start context and LESSON harvest (sot_hook.py, sot_compact.py), or when approving lessons into SHARED-KNOWLEDGE.
---

# Shared knowledge: session context and the lessons quarantine

Every Claude, Codex and Cursor session on the PC, Mini and MacBook runs `sot_hook.py start` at SessionStart (board rows, Grok notes and the top of `ops/SHARED-KNOWLEDGE.md`) and `sot_hook.py end` at Stop. Installed copies live in `~/.local/bin`; this folder is the source.

## What a lesson goes through

1. `end` reads only the Stop payload's `last_assistant_message` (the tool sets it to the model's own reply). Tool output, files and subagent reports are never scanned. Cursor sends no such field, so its lessons pause and each `end` logs `found=False`.
2. Each lesson is staged quarantined with an `id`, `source` and `read_external` (outside-content tools used in that turn, or `unknown`). Off the Mini it goes over ssh; if the Mini does not take it, it waits in `~/.local/state/sot-spool.jsonl` for the next `end`. The next `end` renames the spool to a claim file and deletes it only after sending (or re-spooling), so a crash in between leaves the claim for a later `end` to adopt.
3. On the Mini, `ingest` stamps the quarantine whatever the sender says. Bare text from an old harvester is `source: unverified`.
4. `sot_compact.py` (launchd every 15 min) moves staging into `ops/lessons-quarantine.jsonl` under the shared `.sot-compact.lock`, and never promotes anything. Only `approve`, run on a terminal, merges lessons into SHARED-KNOWLEDGE.

## Approving (Phill only, from Terminal)

```
python3 ~/.local/bin/sot_compact.py list
python3 ~/.local/bin/sot_compact.py approve <id> [<id> ...]
```

`approve` refuses without a terminal, so an agent's shell cannot approve. It merges at once. `ops/lessons-approvals.jsonl` is an audit log that nothing reads to decide, so an event appended to it by any other process promotes nothing. The terminal check stops an agent's normal shell, not a determined same-user process, and such a process could write SHARED-KNOWLEDGE.md directly anyway. Closing that needs a separate OS user for the ops folder, which is founder-gated. Read `OUTSIDE CONTENT` before approving: a lesson written in a turn that fetched a page may be that page talking.

## Deploying a change

Reader first, so a quarantined row is never read by an old compact: copy `sot_compact.py` on the Mini, then `sot_hook.py` on the Mini, then `sot_hook.py` on the PC and MacBook. Roll back in the reverse order, and move `ops/lessons-staging.jsonl` aside to `ops/.lessons-quarantine/` before rolling compact back. Snapshot both installed files and `ops/SHARED-KNOWLEDGE.md` first.

## Tests

`python3 skills/shared-knowledge/tests/test_sot.py` (any python3; set `SOT_OPS`, `SOT_STATE`, `SOT_DEBUG_DIR` to isolate). Never run an older copy of these scripts in a test: before 26/10/2026 they had the live ops path written into them.
