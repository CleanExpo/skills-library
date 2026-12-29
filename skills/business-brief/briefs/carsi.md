# CARSI

**Status:** open. Courses and the yearly membership are on sale.

## Who it is
Online training for people who restore buildings and contents after water, fire and mould damage.

## Who it helps
Technicians, new starters, supervisors and business owners in restoration and cleaning.

## The offer
Single courses, a yearly membership for one learner, or team seats bought per course.

## How it talks
A clear, patient teacher. Explain the job in plain words, one idea at a time. Name the business rather than
"we" or "our".

## Never say
- Anything about accreditation, credit hours or certification in marketing. Approvals differ by course and
  change, so the course page is the only place for them.
- That a course makes someone licensed or qualified.
- That restorers do another trade's work. They spot the problem, stop, record it and call the right trade.
  Never show them doing plumbing, electrical work, leak finding, digging or work inside an air conditioner.

## Look
Tokens and logo live in the Synthex repository, `packages/brand-config/src/brands/carsi.ts`.

## Machine rules

The checker reads this block. Rungs: `PROVEN` (a record shows it), `SHOWN` (seen working on screen),
`STATED` (the business's own offer or view). Nothing else may be claimed.

```json
{
 "business": "CARSI", "offer_open": true,
 "required_line": "",
 "banned": {
  "cec": "course page only",
  "cecs": "course page only",
  "iicrc": "course page only",
  "rto": "not an RTO, and not a selling point",
  "leak finding": "a plumber's work",
  "leak detection": "a plumber's work",
  "fix the plumbing": "a plumber's work",
  "accredit*": "course page only",
  "credit*": "course page only",
  "certif*": "course page only",
  "ceu*": "course page only",
  "licen*": "training does not license anyone",
  "qualif*": "training does not qualify anyone",
  "national* recogni*": "not an RTO",
  "guarantee*": "no guarantees",
  "find* the leak*": "a plumber's work",
  "find* leak*": "a plumber's work",
  "dye test*": "a plumber's work",
  "rewir*": "an electrician's work"
 },
 "claims": [
  {"id": "CAR-1", "text": "Courses start from $20, in Australian dollars including GST.", "number_lines": ["Courses start from $20, including GST"], "rung": "PROVEN", "source": "https://carsi.com.au/pricing", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "CAR-2", "text": "The yearly membership is $795 a year and covers all published courses for one learner for 12 months.", "number_lines": ["The yearly membership is $795 a year", "It covers all published courses for one learner for 12 months"], "rung": "PROVEN", "source": "https://carsi.com.au/pricing", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "CAR-3", "text": "Team seats are sold per course.", "number_lines": [], "rung": "PROVEN", "source": "https://carsi.com.au/pricing", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "CAR-4", "text": "Some courses are free and need an account but no card.", "number_lines": [], "rung": "PROVEN", "source": "https://carsi.com.au/pricing", "checked": "2026-12-28", "recheck_days": 30}
 ]
}
```
