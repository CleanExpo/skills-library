---
name: improve-system
description: B.U.I.L.D. Loop — the improvement engine. Scans the 2nd Brain vault + session digests for fixable problems (broken wikilinks, orphan sources, near-duplicate pages, session signal) and emits GRADED proposals into 3 buckets (auto-apply / need-signoff / more-context) as a dated Obsidian review file with approve/reject checkboxes. Use when the user says "improve the system", "what should we fix in the brain", "run the improvement loop", or on the Tue/Fri improvement routine. Auto-apply is OFF by default (review-first).
---

# improve-system

Closes the self-improving loop. Turns the corpus + the session digests (from
`sync-claude-sessions`) into graded, human-reviewable improvement proposals.

## What it scans (deterministic, no LLM — free + fast)

- **Broken wikilinks** in `Wiki/` — aggregated by missing target. A page
  referenced by many others but never created is a strong "write this" signal
  (≥3 refs → need-signoff, else more-context). Sources/ and process/ are NOT
  link-checked (raw/derived, arbitrary refs).
- **Orphan sources** — `Sources/` files never cited by any Wiki page.
- **Near-duplicate pages** — Wiki pages sharing a normalized H1 title.
- **Session signal** — aggregate of `process/sessions/` digests (count + top
  projects) as candidate coverage; a future LLM pass will extract concrete
  learnings per digest.
- **.harness lessons** — delegated to `analyse_lessons.py --dry-run` (separate).

## Buckets

- **auto-apply** — low-risk computable fixes. Applied + logged to
  `Wiki/_changelog.md`. **DEFAULT OFF** (review-first); enable with `--auto-apply`.
- **need-signoff** — higher-stakes (create missing page, merge dupes, cite/archive
  orphan). Written to `Outcomes/reviews/YYYY-MM-DD-improve-review.md` with
  `- [ ] Approve / Reject / Approve & don't ask again` per item.
- **more-context** — found but undecidable; same review file.

## How to run

```bash
cd ~/Pi-Dev-Ops
python3 scripts/improve_system.py --dry-run     # review → scratch (safe)
python3 scripts/improve_system.py               # review → vault, auto-apply OFF
python3 scripts/improve_system.py --auto-apply  # also apply the safe bucket
python3 scripts/test_improve_system.py          # 12 assertions, must be ALL PASS
```

## Operating rhythm (DRIVE)

Review-first for week 1: read the dated review file in Obsidian, tick boxes,
re-run. Only enable `--auto-apply` for categories you've watched produce clean
proposals. The human is the leader — you sign off, the system does the lifting.

- Spec: `~/Pi-Dev-Ops/docs/specs/2026-06-29-self-improving-system-build.md`.
- Upstream: `sync-claude-sessions` (produces the digests this reads).
- Orchestration: `/data-ingestion` runs the miner; this runs after.
