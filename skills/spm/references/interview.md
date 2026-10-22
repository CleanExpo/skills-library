# Interview lane: Phill's North Star, principles and decision rules, in his words

Use when Phill says "interview me", or asks for his North Star, principles, guidelines or decision
frameworks. Output: ONE vault page, `Wiki/founder-operating-code.md`, which /spm §4 and every
harness read instead of each grounding somewhere different. No approved version existed on
22/10/2026; the only North Star file was agent-written and RestoreAssist-only.

## Where things live

- Vault: the 2nd Brain checkout that holds `_system/brain.js`, resolved the way `CLAUDE.md` does:
  `ls "$HOME"/2nd*/"2nd Brain"/_system/brain.js | head -1`, then take its `2nd Brain` folder.
  Never hardcode a path; two checkouts can match on one machine.
- Page: `<vault>/Wiki/founder-operating-code.md`.
- State file: `<vault>/Wiki/founder-operating-code.state.json` (beside the page, so both machines
  see the same progress once the vault syncs).

## 1. Pre-fill before the first question (read-only)

Draft every section from what the estate already records, so Phill confirms or corrects rather
than starts from blank:

- Memory: `~/.claude/projects/-Users-phillmcgurk/memory/`, feedback-type files first
  (`grep -l 'type: feedback'`), then the founder rulings indexed in `MEMORY.md`.
- `~/.claude/communication-contract.md`: §1–§5 are recorded rules; §7 lists the six questions it
  could not answer. Each §7 question becomes an open item here.
- Existing founder pages: `~/Unite-Group/NORTH-STAR.md`, vault `Wiki/pathway-to-*.md`. Treat
  `~/.claude/NORTH_STAR.md` as a lead only (agent-written, never ratified).

Every pre-filled line cites its source file. Anything inferred rather than quoted is tagged
`[INFERRED]`. Never write a rule in Phill's name that no source records.

## 2. State file

```json
{"updated": "YYYY-MM-DD",
 "sections": {
   "north-star":         {"status": "open", "quotes": [], "sources": []},
   "principles":         {"status": "open", "quotes": [], "sources": []},
   "decision-rules":     {"status": "open", "quotes": [], "sources": []},
   "non-negotiables":    {"status": "open", "quotes": [], "sources": []},
   "how-to-talk-to-me":  {"status": "open", "quotes": [], "sources": []},
   "names-and-aliases":  {"status": "open", "quotes": [], "sources": []}}}
```

`status` moves only `open` → `drafted` (pre-fill or an answer is written) → `confirmed` (Phill's
own explicit yes on that section). Only `status`, `quotes` and `sources` change. A section is never
`confirmed` without a quote from Phill in this session.

## 3. The interview

Run `grill-me` in the main session (never forked: it must talk to Phill). The drafted page is the
sketch grill-me needs. Its rules hold: one question at a time, each with a recommended answer,
dependency-first, and anything the files can answer is looked up, not asked.

- Ask about `open` sections first, then `drafted` ones ("Here is what I have. Keep, change or
  drop?").
- After each answer, write it into the page straight away in Phill's words, add the quote to the
  state file, and move on. Work never waits on the interview.
- Three or more sections waiting on a yes at once: put them on one decision card
  (`references/decision-card.md`) as ticks with my draft as the default.
- Stop when every section is `confirmed`, or Phill stops. Leftover sections stay `drafted` and are
  listed in one line at the end.

## 4. The page

Plain headings, one per section, fifth-grade wording. Each rule: the rule, Phill's quote, the date.
Top line: `Status: <n> of 6 sections confirmed by Phill, <date>`. A page with any unconfirmed
section says so at the top, and /spm treats those sections as `UNVERIFIED`.

When a section is confirmed that answers a `communication-contract.md` §7 question, note it in the
close step's report; ratifying that file stays Phill's own act.
