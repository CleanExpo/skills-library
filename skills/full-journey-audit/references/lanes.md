# Testing lanes

A lane is one tester: one vendor's agent, on one machine, running the same journeys file against the same
live URL. `matrix.py` needs two lanes from different vendors before it will say PROVEN.

| Lane | Vendor | Role | How it runs |
|---|---|---|---|
| `claude-code` | anthropic | first tester | `claude -p` in a fresh clone on the Mac Mini |
| `cursor` | cursor | second tester (default) | `cursor-agent -p --force` (or `agent -p`) headless in its own fresh clone |
| `codex` | openai | second tester when Cursor is out of credit, or where a repo bars Cursor | `codex exec` in its own fresh clone |

Subscription logins only. If a lane's login has lapsed or its plan is out of credit, record the lane as
BLOCKED with that exact reason and use the next one. Never switch to an API key or buy credits.

## Keeping lanes independent

- Each lane gets a fresh clone and sees only `docs/journeys/journeys.json`, the two templates and the URL.
  It does not see the other lane's results, the builder's notes or the PR discussion.
- Each lane writes only `docs/journeys/results/raw-<lane>.jsonl` and its screenshots, then runs `collect.py`.
- The builder of a fix is never the only lane that passes the journey after the fix.
- A lane that changes `journeys.json` to get a pass has failed. Journey changes go in their own commit,
  with the reason, and both lanes run again.

## The brief each lane gets (paste as the prompt)

> Run the journey audit for <app> against <live URL>. Read docs/journeys/journeys.json. Install
> Playwright if missing (`npx playwright install chromium`, or set AUDIT_CHROME_CHANNEL=chrome). Run
> `AUDIT_BASE_URL=<url> AUDIT_LANE=<lane> npx playwright test -c playwright.audit.config.ts`. Do not edit
> the journeys, the runner or the config. Then run scripts/collect.py with --lane <lane> --vendor <vendor>
> --environment production --sha <the deploymentSha or buildId the health URL reports now>. Report the
> pass and fail counts it prints and the path of the results file. Test accounts come from the
> environment; never type a real customer's details, pay with a real card or message a real person.

## Settling a disagreement

DISAGREE means one lane passed and another failed the same journey and viewport. Re-run both lanes on that
journey only. If they still disagree, look at both screenshots: the failing one is right until shown
otherwise, because a false pass costs more than a false fail.
