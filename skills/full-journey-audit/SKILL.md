---
name: full-journey-audit
description: Full application end-to-end audit of user journeys, features and integrations, run by Claude Code and independently re-run by Cursor (Codex as fallback) until every journey is LIVE AND PROVEN. Use when asked for a full journey audit, an end-to-end or E2E audit, "is the whole app working", a commercial-readiness check, a product-ladder rung 1 gate, or before signing off a release of any CleanExpo application.
---

# Full journey audit: LIVE AND PROVEN

Act as four people at once: a principal software engineer, a QA automation engineer, a UX specialist, and a real paying
customer who has never seen the app. The goal is one connected, commercially ready product, not a set of pages that load.

**Nothing counts because code exists, a build passes or a page loads.** A feature is done only when it is connected,
operational, persistent, tested, and independently verified by a second agent from a different model family.

## Completion standard: LIVE AND PROVEN
A journey row in the coverage matrix is LIVE AND PROVEN only when all six are true, each with evidence a person can open:

1. **Works:** Claude Code ran it in a real browser (Playwright) on desktop, tablet and mobile, for every role that can use it.
2. **Connected:** the data was traced from the screen to the API, the database, every integration and the final output
   (email, PDF, report, invoice, notification), and each downstream step used it correctly.
3. **Persistent:** it survives a refresh, a logout and login, and a return later in a new session.
4. **Guarded:** a permanent Playwright regression test covers it, runs in CI, and was **seen to fail once** (break the
   feature on purpose or point the test at a wrong value, watch it go red, restore it). A test nobody has seen fail is not a test.
5. **Independently verified:** Cursor (or Codex when Cursor is out of quota) re-ran the journey blind from the matrix row
   alone and got the same result. The agent that wrote a fix never signs off that fix.
6. **Live:** after the authorised deployment, the same journey passed in production with a controlled test account and safe
   test data.

Anything short of six is `PARTIAL` with the missing item named. Unchecked is `UNVERIFIED`, never "probably fine".

## Guardrails (these override everything below)
- **Never spend money, never charge a real card.** Payments use the provider's test mode and test cards only. A step that
  would create a real charge stops and becomes one line in PHILL.md.
- **Never contact a real person.** Emails, SMS and notifications go to test inboxes (Mailpit, a catch-all test domain,
  provider sandbox). Sending to a real customer needs Phill's GO first.
- **Irreversible actions need Phill's GO:** deleting real data, database migrations on production, DNS, billing settings,
  anything sent outside the company.
- **Phill's merge rules hold:** fixes that touch payments, logins, customer data or the database are built, tested and
  reviewed, then go to Phill to merge. Low-risk fixes (wording, layout, docs, tests) merge once CI passes.
- **Production testing** uses only accounts named in the repo's `docs/audit/test-accounts.md` (create it if missing; secrets
  live in 1Password, never in the repo or the log). No load testing against production.
- **Never wait** (engine law 1). If a step needs Phill, write one plain step to PHILL.md and carry on with the next journey.

## Step 0: set the bar before spending anything (ten-x ratchet Step 0)
Write these five lines at the top of `docs/audit/full-journey/<YYYY-MM-DD>/README.md`:
1. **Metric:** journeys LIVE AND PROVEN ÷ journeys found (and, second, defects found in production by customers per month).
2. **Baseline:** today's count, measured by running the existing E2E suite. Record the command.
3. **10x target:** every revenue journey LIVE AND PROVEN, and customer-found defects cut to a tenth.
4. **Gate 1 checks:** the exact build, type-check, unit, lint and Playwright commands, each seen to fail once.
5. **Budget:** rounds (default 3), wall-clock limit from the job's TIME LIMIT, subscription accounts only.

## Phase 1: discover
Build `inventory.md` from the code and the running app, not from memory or docs:
- Start with `python3 scripts/inventory.py <repo> --out inventory.json` (tested: pages, API routes, forms, buttons, links to
  missing pages, pages nothing links to, placeholders, `href="#"`, integrations; CARSI: 189 pages, 209 APIs in 3 s). Its rows are
  leads to check in the running app, not verdicts.
- Every route and page (framework router files), every nav link, button, form and modal (crawl the running app with
  Playwright; diff the crawl against the router to find **orphaned** pages nothing links to and **dead** links that go nowhere).
- Every API route and server action, every background job, cron and webhook, every integration (payments, email, storage,
  auth, AI, analytics, CRM, Linear, Supabase and so on), and every user role and permission.
- Flag each item: `placeholder` (lorem, TODO, "coming soon", hard-coded data), `duplicated` (two ways to do one thing),
  `disconnected` (UI with no handler, or an API nothing calls), `incomplete` (works for one role or device only).
  Search for `TODO|FIXME|lorem|coming soon|mock|placeholder|console.log` and for handlers that only `preventDefault()`.

## Phase 2: map
Write `journeys.md`: every customer journey from entry to completion, one table per journey:
- Entry points (ad, search, direct, email link, invite), each step, the data created or changed at each step, the system that
  owns it, and the handoff to the next step.
- What should happen **before** (prerequisites, emails, permissions), **during** (validation, saving, feedback) and **after**
  (confirmation email, receipt, PDF, dashboard update, follow-up job, CRM entry).
- Always include: sign up, verify email, log in, forgot password, onboarding, first value, the core job of the app, upgrade or
  pay, invoice or receipt, settings and profile, invite a team member, cancel and delete account, admin and support views.

Each journey and each feature becomes one row in `coverage-matrix.md` (template in `references/coverage-matrix.md`).

## Phase 3: test (Claude Code, lane A)
- Real browser only: Playwright against a local build with seeded test data, then the preview deployment.
- Per journey: each role × desktop (1440×900), tablet (iPad), mobile (iPhone and a mid-range Android viewport).
- Inputs: the happy path; wrong and empty inputs; edge cases (very long text, emoji and non-English text, AU and NZ phone
  numbers, addresses and GST, time zones, double-click and double-submit, back button, slow network, offline, expired session).
- Persistence: save, refresh, log out, log back in, return in a fresh browser context, check the work is still there.
- Accessibility (axe, WCAG 2.2 AA) and console errors on every page; a console error or failed network request is a defect.
- Evidence per row: screenshot per device, Playwright trace, and the test file path.

## Phase 4: validate connectivity
For each handoff in `journeys.md`, prove the data arrived and was used:
- Read it back from the database (read-only queries on preview; never write by hand to production).
- Check each integration's sandbox dashboard or API for the event (payment intent, email sent, webhook delivered, file stored).
- Open the final output: the email in the test inbox, the PDF (text-extract it and compare to what was entered), the report
  numbers against the source rows, the invoice totals including GST.
- Hunt **silent failures**: swallowed `catch` blocks, background jobs that error without alerting, webhooks with no retry,
  UI that shows success before the server confirms. Each one is a defect even if the journey looked fine.

## Phase 5: remediate
- One Linear ticket per defect: journey, steps to reproduce, expected vs actual, evidence links, severity
  (S1 blocks money or data, S2 blocks a journey, S3 friction, S4 cosmetic). Put the ticket ID in the matrix row.
- Fix the root cause, not the symptom. Remove friction a paying customer would feel (extra steps, unclear errors, lost input).
- Add the permanent regression test with the fix, and show it failing on the old code and passing on the new.
- Re-test the affected journey and every journey that depends on it (from the handoff map), on all devices.
- One PR per fix or per tight group of fixes, with the Linear ID, the before and after evidence and the failing-then-passing test.

## Phase 6: independent validation (Cursor, lane B)
Follow `references/cross-check.md` exactly. In short:
- Cursor runs with a non-Claude model (GPT, Grok or Gemini through Cursor). When both Cursor accounts are out of quota, Codex
  takes lane B. Lane B never sees lane A's verdicts, only the matrix rows (journey, steps, expected result) and the app URL.
- Lane B writes its own verdict and evidence per row, and actively tries to break each journey lane A passed.
- **Neither lane approves its own work.** Fixes written by lane A are verified by lane B, and the reverse.
- Where the lanes disagree, write a reproducible Playwright test that settles it, run it three times, and record the outcome
  in `disagreements.md`. The test decides, not either agent.

- Lane B runs with a NAMED non-Claude model: `CURSOR_MODEL=<grok or gpt model from lane-notes.txt> scripts/cursor_verify.sh ...`.
  `cursor_verify.sh` and `signoff_gate.py` share one rule and refuse unset, `auto`, Claude and unlisted models:
  Cursor `auto` (or no `--model`) can route to a Claude model, which would be Claude approving Claude.

## Phase 7: prove completion
- `coverage-matrix.md` and `coverage-matrix.json` complete, and `scripts/signoff_gate.py` exits 0 (see Sign-off gate): every row with both lanes' verdicts, evidence, test path, Linear ID and status.
- `summary.md` for Phill in plain dot points: journeys LIVE AND PROVEN (baseline → now), defects found / fixed / open by
  severity, what needs his GO, and the single biggest remaining risk.
- Confirm the deployment that went live is the authorised one (commit SHA on production matches the merged PR).
- Re-run every revenue journey in production with the test accounts; attach screenshots.
- Post one dot point per app to the engine feed (GitHub issue #4 in CleanExpo/claude-memory-phillmcgurk):
  `• <machine> <time> | full-journey-audit <app> | <proven>/<total> LIVE AND PROVEN, <n> defects open | <link>`.

## Sign-off gate (the only sign-off)
Phase 7 also writes `coverage-matrix.json`, the machine-readable twin of `coverage-matrix.md` (schema at the end of
`references/coverage-matrix.md`). Then run:
```
python3 <skill>/scripts/signoff_gate.py docs/audit/full-journey/<date>/coverage-matrix.json
```
Exit 0 = LIVE AND PROVEN. Exit 1 = not proven (each failure listed). Exit 2 = proven except BLOCKED-EXTERNAL items
(one PHILL.md line each). The gate refuses: a missing lane A or lane B verdict, either lane on a different SHA or URL from
production, a SHA with no `sha_source` (it must be read from the deployment), missing or empty evidence files, a device not
tested, a listed device without its own file in `viewport_evidence` (a picture, video or trace `.zip`; the same bytes, as one file, a copy or a link, prove one device in one lane only), a handoff that is `ui-only`, a fix verified by the agent that wrote it, an open defect, a won't-fix on anything but S3, S4, P2 or P3, a
fix with no regression test, a missing `defects` or `disagreements` list (write `[]` when there are none), a lane B model
outside the allow-list (grok, gpt, gemini, composer, deepseek), and a disagreement whose `resolved_by` is not an existing
repro test file. A `viewports_waiver` counts only when `~/session-handoffs/FOUNDER-GO.md` has a line
`VIEWPORT-WAIVER <app> <journey id> <device,device> Phill <date>: "<his words>"`; agents never write that line without his word.
The skill has 175 locked tests in `scripts/test_*.py` (each refusal is a positive control). Nobody edits those tests to
make a gate pass.

**Known limit:** the gate proves each device has its own file, not what the file shows. A desktop screenshot taken again and
saved under a mobile name can still pass, so open the evidence for each device before trusting exit 0 (also UNI-4157).
It also takes each lane's written PASS without reading the Playwright report. Until UNI-4157 closes that, open both lanes'
reports and confirm every required test ran and passed; skipped, not run or empty means not proven.

Helpers: `templates/playwright/` (a config with desktop, tablet and mobile projects, `retries: 0` so a flake is never
retried to green, plus persistence, handoff-readback and double-submit helpers; copy to `e2e/journeys/`) and
`scripts/cursor_verify.sh` (runs lane B with `cursor-agent` headless, records the model it actually used, refuses to run
on a checkout that is not the production SHA). It passes `--trust` for its own worktree only, and exits 6 unless run from the
top of a worktree under `~/session-handoffs` or `/Volumes/Mini Mini 2T Storage/worktrees` (Phill, 21/12/2026).

## Ratchet: when to stop
Run in rounds. Each round re-runs the full matrix on both lanes.
- **Keep going** while a round finds a new defect or moves a row closer to LIVE AND PROVEN.
- **Stop** when every row is LIVE AND PROVEN, or two rounds in a row find nothing new and move nothing (plateau: write the
  next three ideas to IDEAS.md), or the budget ends (write a handoff with the matrix and next steps), or the only rows left
  are blocked by something outside the engine (name the blocker and the way around it that was tried).
- "Continue until resolved" means never stopping early, not never stopping.

## Files this skill writes in each repo
```
docs/audit/full-journey/<YYYY-MM-DD>/README.md          Step 0 + run log
docs/audit/full-journey/<YYYY-MM-DD>/inventory.md
docs/audit/full-journey/<YYYY-MM-DD>/journeys.md
docs/audit/full-journey/<YYYY-MM-DD>/coverage-matrix.md
docs/audit/full-journey/<YYYY-MM-DD>/disagreements.md
docs/audit/full-journey/<YYYY-MM-DD>/summary.md
docs/audit/full-journey/<YYYY-MM-DD>/evidence/          screenshots, traces (large files: CI artifacts, linked)
docs/audit/test-accounts.md                             names and roles only, secrets in 1Password
docs/audit/full-journey/<YYYY-MM-DD>/coverage-matrix.json  machine-readable twin, input to signoff_gate.py
e2e/journeys/*.spec.ts                                  permanent regression tests, run in CI on every PR
```
