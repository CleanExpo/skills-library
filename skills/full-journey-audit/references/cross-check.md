# Cross-check protocol: Claude Code (lane A) and Cursor (lane B)

## Why
A model checking its own work misses the same things it missed while building. Lane B is a different model family, starts
blind, and is asked to break things, not to agree.

## Lanes
| Lane | Tool | Model | Fallback |
|---|---|---|---|
| A | Claude Code (Mac queue runner) | Claude | another Claude Max account (ROUTING.md) |
| B | Cursor agent (CLI `cursor-agent` or a Cursor cloud agent), either Cursor account | a non-Claude model: GPT, Grok or Gemini | Codex (`codex exec`), when both Cursor accounts are out of quota |

Lane B must not run a Claude model. Record the model actually used from the tool's own output, not from what the agent says.
If no non-Claude lane has quota, mark rows `PARTIAL: lane B not run`, write the lane's reset time to the run log, and queue
the lane B pass for that time (never wait).

## Blind hand-off to lane B
Give lane B only:
1. The app URL (preview or local) and the test accounts' names and roles (secrets from 1Password at run time).
2. `inventory.md`, `journeys.md`, and the matrix with lane A's verdict, evidence and status columns **removed**.
3. This brief, word for word:

> You are an independent QA engineer and a sceptical paying customer. Another agent built and tested this application. Do not
> trust its work. For every row in the matrix, run the journey yourself in a real browser with Playwright on desktop, tablet and
> mobile, for each listed role. Try to break it: wrong inputs, double-submits, back button, refresh mid-flow, logout and return,
> slow network. Trace the data to the database and to every output (email in the test inbox, PDF, report, invoice). Record
> PASS or FAIL per row with a separate screenshot or trace path for each device and one line of reason. Also list anything you found that is not in the
> matrix: pages, buttons, journeys or integrations it missed. Never charge a real card or contact a real person. Do not fix
> anything; report only. Write your results to `docs/audit/full-journey/<date>/lane-b.md`.

## Reconcile
1. Merge lane B's verdicts into the matrix's Lane B column.
2. Rows where A and B agree on PASS go on to the regression-test and production checks.
3. Rows where they disagree go to `disagreements.md`: row ID, A's claim, B's claim, the Playwright test written to settle it,
   three runs, the outcome, and who was right. Fix the cause if it failed; tighten the test if it is flaky.
4. New items lane B found are added as rows and run through lane A.

## Fix verification swaps lanes
- Fix written by lane A → verified by lane B. Fix written by lane B (Cursor) → verified by lane A.
- The verifier re-runs the journey and every journey that depends on it, and confirms the new regression test fails on the
  old commit and passes on the fix.
- A PR's description names both lanes and both verdicts. A PR with one lane's evidence only is not ready.

## Same build, no flakes (enforced by scripts/signoff_gate.py)
- Both lanes record the production SHA and URL they tested, read from the deployment. A verdict on another SHA or a preview URL does not count toward sign-off.
- A test that passes some runs and fails others is a defect in the app or the test, never a PASS. Playwright runs with `retries: 0`.
