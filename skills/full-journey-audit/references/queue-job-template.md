# Mac Mini queue job template (one per app). File: ~/session-handoffs/queue/40-journey-audit-<app>.md

REPO: CleanExpo/<repo>
TIME LIMIT: 180
Job (Phill GO 21/12/2026 03:24, /goal full-journey-audit): run skills/full-journey-audit on <repo> end to end, builder lane.
Read engine/ROUTES.md, engine/LESSONS.md and skills/full-journey-audit/SKILL.md first. CEC jobs keep priority.
1. Steps 0-5 of the skill on a branch `audit/journey-<date>`. Locked journey tests in their own first commit.
2. Open a draft PR "[journey-audit] <repo>" with audit/ (inventory, journeys, matrix, evidence) and the fixes. Linear ticket per defect.
3. Queue the verifier job ~/session-handoffs/queue/41-journey-verify-<app>.md (same template, Step 6 only, Cursor with a named
   non-Claude model, fresh clone of the PR branch). Do not verify your own work.
4. Write one STATUS line: journeys proven X/Y (baseline -> now), defects found/fixed, PR link.
Never: merge, real charges, emails to real customers, production data changes. Those rows go BLOCKED with owner Phill.
