---
name: full-journey-audit
description: Proves an app works end to end for real users before sign-off. Inventories pages, APIs, forms, roles and integrations, maps customer journeys, and has two testers from different vendors (Claude Code and Cursor, Codex as backup) walk each one in a real browser at desktop, tablet and mobile size on production. Only matrix.py may say LIVE AND PROVEN. Use before signing off a release or when asked to test everything end to end.
---

# Full Journey Audit

The finish line is one word per journey: **PROVEN**, and only `scripts/matrix.py` may say it. No builder,
lane, report or confident sentence can. A journey is PROVEN only when two testers from **different
vendors** each passed it on desktop, tablet and mobile, against production, with screenshots, on the same
commit, and that commit is the one the live health URL reports. Everything else is FAIL, DISAGREE,
PARTIAL, UNTESTED or BLOCKED, and the app is not signed off.

## Step 0: write the ratchet line first (ten-x-ratchet)

At the top of `docs/journeys/MATRIX.md` (the run writes over the body; keep Step 0 in `docs/journeys/README.md`):

1. **Metric:** journeys PROVEN ÷ journeys in scope, plus uncovered inventory items.
2. **Baseline:** today's figure from the first run of `matrix.py`, usually 0 PROVEN.
3. **Target:** 100% PROVEN, 0 uncovered. Not lowered, ever.
4. **Gate 1 controls:** `discover.py --self-test` and `matrix.py --self-test`, and one planted failing
   journey that must come out FAIL. A check nobody has seen fail is not a control.
5. **Budget:** rounds and machines (default: one Claude lane plus one Cursor lane, overnight on the Mac Mini).

## The seven phases

| # | Phase | Do this | Leaves behind |
|---|---|---|---|
| 1 | Discover | `python3 scripts/discover.py <repo>`: pages, API routes and methods, forms, server actions, roles, integrations, placeholder and orphan-page leads | `docs/journeys/inventory.json` |
| 2 | Map | `scripts/scaffold.py` seeds one draft journey per app area so nothing is uncovered; then write each as a customer would do it: role, steps, what must persist. A draft or step-less journey is UNTESTED, never proven | `docs/journeys/journeys.json` (see `templates/journeys.example.json`) |
| 3 | Test | Each lane runs `templates/run-journeys.spec.ts` with `templates/playwright.audit.config.ts` against the live URL: desktop 1440, tablet, mobile; reload and logout checks; a screenshot per step | `results/raw-<lane>.jsonl`, screenshots |
| 4 | Connectivity | Steps with `wait_for_api` prove the click reached the API and got a good reply; `expect_no_console_errors` catches silent breaks; integrations from the inventory each need one journey that exercises them | same |
| 5 | Remediate | Each FAIL gets a Linear ticket with the screenshot and step. Fix the root cause on a branch (draft PR, the repo's own gates), never the test | tickets, draft PRs |
| 6 | Independent validation | Lanes run blind and apart (see `references/lanes.md`). A lane never re-tests its own fix as the only pass. DISAGREE is settled by a reproducible re-run of both lanes, never by vote | `results/<lane>.json` via `scripts/collect.py` |
| 7 | Prove | `python3 scripts/matrix.py --journeys … --results … --inventory … --live-sha <sha from /api/health>` | `MATRIX.md`; exit 0 only at 100% PROVEN |

## What needs the founder first

- **Real charges and messages to real people.** Journeys marked `"money": true` or `"external_comms": true`
  are skipped unless `AUDIT_ALLOW_LIVE_MONEY=yes` was set for that run on the founder's word. Prefer the
  payment provider's test mode or a test inbox so the journey can run without that.
- **Production data.** Use only the controlled test accounts named in `journeys.json` `roles`; their
  passwords come from the environment or the password manager at run time, never from a file or prompt.
  Never create, change or delete a real customer's records.
- **Irreversible actions** (deleting, cancelling, refunding) run only against test-account data.
- **Merging** fixes stays with the founder.

## Rules that do not bend

- Two vendors, or it is not proven. Two runs from one vendor count as one lane.
- Production and the live commit, or it is not proven. A preview or local pass is useful but is PARTIAL.
- No retries. `retries: 0`: a pass after a retry hides the failure the audit exists to find.
- Skipped, not run or blocked is never a pass. BLOCKED needs the exact missing capability written in notes.
- Do not weaken a journey to get a pass. If the journey was wrong, change it in its own commit with the reason.

## Files

- `scripts/discover.py`: inventory (self-test: `--self-test`)
- `scripts/matrix.py`: the verdict (self-test: `--self-test`)
- `scripts/scaffold.py`: seeds draft journeys from the inventory (self-test: `--self-test`)
- `scripts/collect.py`: turns a lane's raw rows into its results file
- `templates/`: Playwright config, the journey runner, an example `journeys.json`
- `references/lanes.md`: how to run the Claude Code, Cursor and Codex lanes independently
- `references/rollout.md`: adding the audit to a repo, and the run-time steps for each lane
