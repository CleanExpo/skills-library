# Adding the audit to a repo

The repo holds the audit's data only. The runner and Playwright config stay in this skill and are
copied in at run time, so adding the audit cannot break a repo's type check, lint or build.

1. `python3 ~/.claude/skills/full-journey-audit/scripts/discover.py . --out docs/journeys/inventory.json`
2. `python3 ~/.claude/skills/full-journey-audit/scripts/scaffold.py --inventory docs/journeys/inventory.json --out docs/journeys/journeys.json`
   (one draft journey per app area; drafts are UNTESTED until real steps are written)
3. `python3 ~/.claude/skills/full-journey-audit/scripts/matrix.py --journeys docs/journeys/journeys.json --results docs/journeys/results --inventory docs/journeys/inventory.json --out docs/journeys/MATRIX.md`
   records the baseline (0 PROVEN).
4. Add `docs/journeys/README.md` with the Step 0 lines and `docs/journeys/evidence/` plus
   `docs/journeys/results/raw-*` to `.gitignore`.
5. Open a draft PR following the repo's own commit, branch and title rules.

## Writing a journey's steps

Pick the area that earns money first (sign-up, the core job, billing). Read the pages it covers, write
the steps a customer takes using the visible labels, remove `"draft"`, and split the area into several
journeys where a customer would do several separate things. Mark `"money": true` on any step that
charges a card and `"external_comms": true` on any that emails or texts a real person.

## At run time (each lane, in its own fresh clone)

```bash
S=~/.claude/skills/full-journey-audit
cp $S/templates/playwright.audit.config.ts . && cp $S/templates/run-journeys.spec.ts docs/journeys/
npm i --no-save @playwright/test && npx playwright install chromium   # or AUDIT_CHROME_CHANNEL=chrome
AUDIT_BASE_URL=<live url> AUDIT_LANE=<lane> npx playwright test -c playwright.audit.config.ts
python3 $S/scripts/collect.py --raw docs/journeys/results/raw-<lane>.jsonl --lane <lane> --vendor <vendor> \
  --environment production --sha <commit the health URL reports> --base-url <live url> \
  --out docs/journeys/results/<lane>.json
```
The copied runner and config are not committed.
