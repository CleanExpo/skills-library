---
name: full-journey-audit
description: Full end-to-end app audit that ends LIVE AND PROVEN. Inventories every page, form, API and integration, maps every customer journey, tests it in a real browser on desktop, tablet and mobile for every role, traces data to the database, emails, PDFs and billing, fixes defects with locked tests, has Cursor (non-Claude) re-run it, and proves it in production. Use for any full app audit, user-journey testing or "is everything connected" check.
---

# Full Journey Audit: LIVE AND PROVEN

A feature counts only when it is connected, works, persists, is tested, and a **different model family** has re-run it, in
production, with evidence files. Code existing, a green build or a page loading proves nothing. This skill is the front door;
it reuses the library's existing parts instead of repeating them.

## Step 0: ratchet setup (ten-x-ratchet Step 0, written into the report before any work)
- **Metric:** journeys LIVE AND PROVEN / total journeys (from `scripts/matrix.py`). Second metric: open defects.
- **Baseline:** run steps 1 to 2 and the matrix once before fixing anything; record the numbers.
- **Target:** 100% rows LIVE AND PROVEN or BLOCKED (external, with an owner).
- **Gate 1:** the app's own check script + the Playwright journey suite + `matrix.py`. Each new test must be seen to FAIL once
  (break the feature or run it against the old commit) and that failure recorded. A test nobody has seen fail is not a control.
- **Budget:** default one overnight window per app; 3 fix rounds before writing a Board item for a different approach.
- **Locked tests:** journey tests are committed first, in their own commit, and agents may not edit them afterwards to make
  them pass (Phill, 20/12). Changing a test needs a written reason and the second agent's agreement in the disagreement log.

## Step 1: DISCOVER (what exists)
1. `python3 scripts/inventory.py <repo> --out audit/inventory.json` - pages, API routes, forms, buttons, links to missing pages,
   pages nothing links to, placeholders ("coming soon", TODO), dead `href="#"`, integrations (Stripe, email, PDF, auth...).
   Test files are excluded. Rows are leads to check, not verdicts.
2. For deeper wiring status (built / stubbed / built-disconnected) run `launch-project-audit` on the same repo.
3. List user roles from the auth code and seed data (e.g. owner, staff, admin, trial, expired). Every journey runs per role.

## Step 2: MAP (journeys and handoffs)
Write `audit/journeys.md`: one row per customer journey from entry to completion (sign up -> trial -> first job -> report PDF ->
invoice -> renewal...). For each: the steps, what must happen BEFORE (data, permissions), DURING (validation, saving), AFTER
(email sent, record in DB, PDF, webhook, billing event), and every data handoff (page -> API -> DB table -> integration ->
output). Every inventory row must belong to at least one journey or be marked orphaned/remove.

## Step 3: TEST (real browser, every role, every size)
Use `playwright-cli` / the app's Playwright setup; start from `references/journey-spec-template.ts`.
- Projects: desktop 1440x900, tablet 834x1194, mobile 390x844. All three, or the row cannot pass.
- Per journey: the happy path, bad inputs (empty, too long, wrong type, script tags), unexpected order (back button, double
  submit, refresh mid-form), then persistence: reload, log out, log back in, the work is still there.
- Assert outcomes, not page loads: the DB row exists (query it), the email/PDF/webhook was produced (test inbox, file, log).
- Screenshots + trace for every journey go to `audit/evidence/<journey-id>/`. Use `visual-qa` for layout across sizes.

## Step 4: VALIDATE CONNECTIVITY
Trace each handoff from Step 2 end to end. Silent failures to hunt: an API that returns 200 but writes nothing, a caught error
that is swallowed, an email that is queued but never sent, a PDF with empty fields, a webhook with no handler, a feature whose
downstream page never reads the data. Each one becomes a defect.

## Step 5: REMEDIATE
For each defect: Linear ticket first (app's team, label `journey-audit`), then `prove-the-failure` (a test that reproduces it,
seen red), the root-cause fix, `verify` (red goes green), then re-run every journey that touches the changed code. Remove
friction you find (extra steps, unclear errors) the same way. Payments, logins, customer data, database migrations and secrets
are built and tested but go to Phill to merge with the review receipt, as every other Tier 1 change does.

## Step 6: INDEPENDENT VALIDATION (two families, neither approves itself)
Follow `references/cross-agent-protocol.md`. In short: Claude Code builds and tests; Cursor (`cursor-agent`, with a NAMED
non-Claude model, never `auto`) runs the same journeys from a fresh clone, tries to break them, and writes its own verdicts.
Disagreements go in the matrix row and are settled only by a reproducible test run, never by argument.

## Step 7: PROVE COMPLETION
1. Fill `audit/matrix.json` (shape in `scripts/matrix.py`), then `python3 scripts/matrix.py audit/matrix.json --md audit/MATRIX.md`.
2. Production: confirm the deployed commit equals the audited commit (Vercel deployment SHA), then re-run each journey on
   production with test accounts and safe test data (Stripe test mode or a 100%-off coupon, a test inbox). Real charges, real
   customer emails and anything irreversible stop and go to Phill's list (engine/PHILL.md) as one line: those rows are BLOCKED
   with owner Phill, not skipped.
3. Done means `matrix.py` exits 0. Report to Phill: metric baseline -> now, journeys proven, defects found/fixed (Linear IDs),
   PR links, MATRIX.md path, and anything BLOCKED with its single step. Never call an app done on a FAIL.

## Running it across the estate
Each app runs as its own queue job on the Mac Mini (template: `references/queue-job-template.md`), CEC work first, one app per
lane, Cursor verification as a separate job so the verifier never shares the builder's session.
