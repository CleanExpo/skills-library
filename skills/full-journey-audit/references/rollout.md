# Adding the audit to a repo

1. `python3 ~/.claude/skills/full-journey-audit/scripts/discover.py . --out docs/journeys/inventory.json`
2. Copy `templates/playwright.audit.config.ts` to the repo root and `templates/run-journeys.spec.ts` to
   `docs/journeys/`. Add `docs/journeys/evidence/` and `docs/journeys/results/raw-*` to `.gitignore`.
3. Write `docs/journeys/journeys.json` from the inventory: one journey per thing a customer does; every
   page and API route covered or marked `out_of_scope` with a reason.
4. Run `matrix.py` once with no results to record the baseline (expected: 0 PROVEN) in `docs/journeys/MATRIX.md`.
5. Add one line to the repo's CLAUDE.md or AGENTS.md: "Before signing off a release, run the
   full-journey-audit skill; only `matrix.py` may say LIVE AND PROVEN."
6. Open a draft PR following the repo's own commit, branch and title rules.
