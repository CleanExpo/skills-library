# The DeepSeek crew

One lane, one tool, one budget: `dsflash` on the Mac mini (`~/agent-work/deepseek-lane/HOW-TO.md`).
**US$20 a calendar month, hard stop.** Until its RESULT.md says live, there is no crew: carry on without it.
Do not build or use a second DeepSeek tool.

| Role | Use it for | What you do with the answer |
|---|---|---|
| `tests` | missing test cases for a file you changed | write the ones that fail today, watch them fail, then fix |
| `simulate` | twenty different customers walking one screen | turn the likely breaks into `proving-ground` journeys |
| `challenge` | proving "finished" work wrong, before the Codex round | reproduce each finding; fix what is real |
| `design` | a phone screenshot or a component | check against `visual-qa`; fix P0 and P1 |
| `performance` | anything that lists, loops or loads | measure before and after; no number, no change |
| `security` | anything touching sign-in, organisations, money or webhooks | reproduce it with a test account; then treat it as Tier 1 |

- **Advice only.** An answer never counts as a review, a pass or a receipt. An empty list proves nothing.
- **Reproduce before acting.** Drop what you cannot reproduce, and say how many were dropped.
- **Best value:** run `challenge` and `security` on the diff before spending a Codex round, so Codex sees cleaner work.
- **Never send** customer data, keys, `.env` files, or AS/NZS or IICRC standards text. Check fixtures and screenshots first.
- When it refuses, stop. Do not look for another route.
- Record for each role how many findings were real. Below one in three over thirty findings, stop using that role.
