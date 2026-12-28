# Coverage matrix template

One row per journey and per feature. Copy this table into `docs/audit/full-journey/<date>/coverage-matrix.md`.

| ID | Journey / feature | Role | Steps (short) | Expected result | Devices D/T/M | Lane A (Claude) | Lane B (Cursor/Codex) | Connected (data traced to) | Persists | Regression test | Seen to fail | Prod check | Linear | Status |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| J01 | Sign up → verify email → first login | new user | landing → sign up → email link → dashboard | account created, welcome email in test inbox, dashboard shows empty state | ✓/✓/✓ | PASS (evidence/J01-a) | PASS (evidence/J01-b) | users row, auth provider, email log | ✓ | e2e/journeys/signup.spec.ts | ✓ 21/12 | PASS 21/12 14:02 | UNI-1234 | LIVE AND PROVEN |

## Status values
- `LIVE AND PROVEN`: all six conditions in SKILL.md met.
- `PARTIAL: <missing item>`: for example `PARTIAL: no prod check`, `PARTIAL: lane B not run`.
- `FAIL: <Linear ID>`: a defect is open.
- `BLOCKED: <external blocker> | tried: <way around>`: outside the engine's control.
- `UNVERIFIED`: not yet checked. Never leave a row blank.

## Rules
- Lane A and lane B columns are filled by different agents from different model families. A row where both columns were
  written by the same agent is `PARTIAL: not independent`.
- Evidence links point to files in `evidence/` or to CI artifact URLs, never to "see chat".
- The `Seen to fail` column records the date the regression test was watched going red on purpose.

## coverage-matrix.json (input to scripts/signoff_gate.py)
`claude` = lane A, `cursor` = lane B (record Codex as `cursor` when Codex ran lane B); lane B must name its `model`.
`viewport_evidence` is required in both verdicts: for every device in `viewports`, at least one file of its own: a `.png`, `.jpg`, `.jpeg`, `.webp`, `.webm`, `.mp4` or trace `.zip` (never one
file, or a copy of it or link to it, for two devices or for both lanes; if two real screenshots are byte-identical, attach
each lane's trace instead).
Severity: S1/S2 map to the gate's P0/P1 (never won't-fix). `defects` and `disagreements` are always written, `[]` when empty.
`resolved_by` is the path of an existing test file, from the repo root or the matrix folder.
```json
{
  "app": "restoreassist",
  "production": {"url": "https://restoreassist.app", "sha": "abc1234", "sha_source": "vercel deployment dpl_..."},
  "journeys": [{
    "id": "J01", "roles": ["owner"], "viewports": ["desktop", "tablet", "mobile"],
    "handoffs": [{"from": "signup form", "to": "users table", "check": "api readback", "status": "proven"}],
    "built_by": "claude",
    "verdicts": {
      "claude": {"result": "PASS", "sha": "abc1234", "url": "https://restoreassist.app", "evidence": ["evidence/lane-a/J01.zip"],
        "viewport_evidence": {"desktop": ["evidence/lane-a/J01-desktop.png"], "tablet": ["evidence/lane-a/J01-tablet.png"], "mobile": ["evidence/lane-a/J01-mobile.png"]}},
      "cursor": {"result": "PASS", "sha": "abc1234", "url": "https://restoreassist.app", "model": "grok-4.7-high", "evidence": ["evidence/lane-b/J01.zip"],
        "viewport_evidence": {"desktop": ["evidence/lane-b/J01-desktop.png"], "tablet": ["evidence/lane-b/J01-tablet.png"], "mobile": ["evidence/lane-b/J01-mobile.png"]}}
    }
  }],
  "defects": [{"id": "UNI-5001", "severity": "P1", "status": "fixed", "found_by": "cursor", "fixed_by": "claude", "verified_by": "cursor", "regression_test": "e2e/journeys/j01.spec.ts"}],
  "disagreements": [{"journey": "J01", "claude": "PASS", "cursor": "FAIL", "resolved_by": "e2e/journeys/j01-repro.spec.ts", "outcome": "lane B right, fixed in UNI-5001"}],
  "blocked_external": [{"item": "live charge", "needs": "Phill GO on test coupon"}]
}
```
