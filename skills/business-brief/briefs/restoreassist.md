# RestoreAssist

**Status:** open. The normal free trial and monthly plan are on sale.

## Who it is
Software that helps restoration businesses turn site details into a structured inspection report.

## Who it helps
Owners, estimators and technicians in Australian restoration businesses. It is sold to restoration
businesses, not to homeowners or insurers.

## The offer
The free trial, then one monthly plan. Say what the trial leaves out: Enhanced and Optimised reports need the
paid plan and the customer's own AI key, which that provider bills separately.

## How it talks
Practical and direct, from people who know the work. Lead with the job on site, then the software. Name the
product rather than "we" or "our".

## Never say
- Any special or longer trial. Only the public trial may be mentioned.
- That it connects to or syncs with Ascora or ServiceM8. A paid add-on moves a business's records over from
  Ascora. No move from ServiceM8 is on sale, so do not mention one.
- That reports meet or are certified to a standard. They are structured on it.
- Response times, star ratings, customer counts or savings.

## Look
Tokens and logo live in the Synthex repository, `packages/brand-config/src/brands/ra.ts`.

## Machine rules

The checker reads this block. Rungs: `PROVEN` (a record shows it), `SHOWN` (seen working on screen),
`STATED` (the business's own offer or view). Nothing else may be claimed.

```json
{
 "business": "RestoreAssist", "offer_open": true,
 "required_line": "",
 "banned": {
  "founding trial": "not open",
  "90 days": "not open",
  "60 days": "out of date",
  "unlimited": "the plan has a monthly number",
  "no extra costs": "AI provider costs are separate",
  "all-inclusive": "AI provider costs are separate",
  "trusted by": "no customer counts",
  "complian*": "say structured on",
  "certif*": "say structured on",
  "guarantee*": "no guarantees",
  "sync*": "migration only",
  "connect* to ascora": "migration only",
  "connect* to servicem8": "not offered",
  "migrat* from servicem8": "not offered",
  "integrat* with": "check the live page first"
 },
 "claims": [
  {"id": "RA-1", "text": "The 15-day free trial is $0 for 15 days, with no credit card. It covers 10 inspection reports.", "number_lines": ["The RestoreAssist 15-day free trial", "The trial lasts 15 days", "The trial covers 10 inspection reports over 15 days"], "rung": "PROVEN", "source": "https://restoreassist.app/pricing", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "RA-2", "text": "The trial makes Basic reports, which need no API key.", "number_lines": [], "rung": "PROVEN", "source": "https://restoreassist.app/pricing", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "RA-3", "text": "The monthly plan is $99 a month including GST, in Australian dollars, with 50 inspection reports a month.", "number_lines": ["The plan is $99 a month including GST", "The plan includes 50 inspection reports a month"], "rung": "PROVEN", "source": "https://restoreassist.app/pricing", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "RA-4", "text": "Enhanced and Optimised reports need the paid plan and use the customer's own Anthropic or OpenAI key, and that provider bills the customer directly.", "number_lines": [], "rung": "PROVEN", "source": "https://restoreassist.app/pricing", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "RA-5", "text": "Reports are structured on IICRC S500:2021 sections. That is alignment, not certification.", "number_lines": ["Reports are structured on IICRC S500:2021 sections"], "rung": "PROVEN", "source": "https://restoreassist.app/pricing", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "RA-6", "text": "The monthly plan can be cancelled any time.", "number_lines": [], "rung": "PROVEN", "source": "https://restoreassist.app/pricing", "checked": "2026-12-28", "recheck_days": 30}
 ]
}
```
