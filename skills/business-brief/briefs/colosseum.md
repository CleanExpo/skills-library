# Colosseum

**Status:** not open for sale. Drafts and private walkthroughs only, until Phill opens it.

## Who it is
Colosseum is one place to set out the records of a mould or indoor-air job as a neutral evidence report. A
person writes each finding, links the records for and against it, and notes what is missing.

## Who it helps
Restoration contractors, loss adjusters, insurers, property and strata managers, and building owners who
are handed expert reports and must act on them. Indoor environmental professionals are partners and
readers, never people it replaces.

## The offer
A private walkthrough of a fictional job. The call to action must be one of the `allowed_ctas` below, word for
word. Do not give a price, a date, a sign-up or a web address.

## How it talks
Calm, exact and even-handed. Short sentences. It describes what the records show and stops there. Use
"neutral". Name the product rather than "we" or "our". Screens are real and labelled as a fictional job.

## Never say
- That it finds, spots, checks or lists conflicts, gaps or errors by itself. A person enters every one. On a new
  job with real files uploaded it shows none, and only the fictional job comes filled in. Name the person who
  does the work: "the reviewer notes the gap", never "Colosseum lists the gap".
- That it decides who is right, clears a building, or meets a standard.
- That it removes bias, or is scientific, validated or endorsed by anyone, including any AI company.
- That it reads dates out of documents, charts samples from a real job, or exports a data file.
- That any stated number of hours is a measured result.

## Look
Near-black `#13100f`, cream `#fff9f3`, terracotta `#c94c06`. Headlines in Sora, text in DM Sans. Source:
`app/gradient.css` and `app/layout.tsx` in the Colosseum repository.

## Machine rules

The checker reads this block. Rungs: `PROVEN` (a record shows it), `SHOWN` (seen working on screen),
`STATED` (the business's own offer or view). Nothing else may be claimed.

```json
{
 "business": "Colosseum", "offer_open": false,
 "required_line": "This is a neutral evidence report. It is not a final report, and it is not a health, clearance or compliance finding.",
 "allowed_ctas": [
  "Reply for a private walkthrough",
  "Reply with the record you chase most",
  "Reply with your own number",
  "Reply with what it gets wrong",
  "Ask to see the conflict",
  "Ask to see one finding",
  "Ask to see the open questions list"
 ],
 "banned": {
  "final report": "it is a neutral evidence report",
  "professional report": "overclaims",
  "professional evidence report": "overclaims",
  "finished report": "overclaims",
  "clearance": "a qualified assessor's call",
  "safe to reoccupy": "a health finding",
  "approved by": "no endorsements",
  "stand behind": "overclaims",
  "insurer-ready": "overclaims",
  "ready for the insurer": "overclaims",
  "court-ready": "overclaims",
  "proof that": "it shows records, it does not prove",
  "unlimited": "not offered",
  "australian made": "not substantiated",
  "complian*": "never claims compliance",
  "certif*": "no certification",
  "guarantee*": "no guarantees",
  "bias*": "use neutral",
  "unbiased": "use neutral",
  "prove*": "it shows records, it does not prove",
  "validat*": "review not complete",
  "endorse*": "no endorsements",
  "scientific*": "not claimed",
  "colosseum finds": "a person does this, not the app",
  "colosseum spots": "a person does this, not the app",
  "colosseum detects": "a person does this, not the app",
  "colosseum flags": "a person does this, not the app",
  "colosseum identifies": "a person does this, not the app",
  "colosseum checks": "a person does this, not the app",
  "colosseum lists": "a person does this, not the app",
  "colosseum puts": "a person does this, not the app",
  "inspect*": "it reads records, it does not inspect"
 },
 "claims": [
  {"id": "COL-1", "text": "Colosseum is one place to set out the records of a mould or indoor-air job as one neutral evidence report.", "number_lines": [], "rung": "SHOWN", "source": "CleanExpo/Colosseum-Evidence-reporting at 46975fe: lib/copy.ts and public/screens/report.webp", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "COL-2", "text": "Each finding shows the records a person has linked to it, for and against.", "number_lines": [], "rung": "SHOWN", "source": "CleanExpo/Colosseum-Evidence-reporting at 46975fe: components/colosseum-app.tsx (the New finding form) and .unite/PROMISES.md PM-35 (manual entry)", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "COL-3", "text": "A person can note what is missing beside each finding, with a neutral question and who is likely to hold the answer. Colosseum keeps those notes in one list.", "number_lines": [], "rung": "SHOWN", "source": "CleanExpo/Colosseum-Evidence-reporting at 46975fe: components/colosseum-app.tsx (the New finding form) and .unite/PROMISES.md PM-37", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "COL-4", "text": "Records sit in one evidence library and one timeline.", "number_lines": [], "rung": "SHOWN", "source": "CleanExpo/Colosseum-Evidence-reporting at 46975fe: public/screens/overview.webp and public/screens/timeline.webp", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "COL-5", "text": "Free drafts carry a watermark.", "number_lines": [], "rung": "SHOWN", "source": "CleanExpo/Colosseum-Evidence-reporting at 46975fe: public/screens/report.webp and .unite/PROMISES.md PM-9", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "COL-6", "text": "In the founder's experience, reading a report and turning it into a scope of works can take from 2 to 40 hours. That is experience, not a measured statistic.", "number_lines": ["In the founder's experience, going from a report to a scope of works can take from 2 to 40 hours"], "rung": "STATED", "source": "CleanExpo/Colosseum-Evidence-reporting at 46975fe: lib/copy.ts MESSAGE.time", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "COL-7", "text": "The job on screen is fictional.", "number_lines": [], "rung": "PROVEN", "source": "CleanExpo/Colosseum-Evidence-reporting at 46975fe: lib/demo-data.ts", "checked": "2026-12-28", "recheck_days": 30},
  {"id": "COL-8", "text": "Colosseum organises the evidence. It does not decide who is right or whether a building is clear. That stays with the qualified assessor, and the judgement stays with the reader.", "number_lines": [], "rung": "STATED", "source": "CleanExpo/Colosseum-Evidence-reporting at 46975fe: components/marketing-site.tsx (What it won't do) and components/colosseum-app.tsx (The judgement stays with you)", "checked": "2026-12-28", "recheck_days": 30}
 ]
}
```
