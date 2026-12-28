════════ DISCOVERY MODE — THIS IS NOT A VERDICT ROUND ════════

Your job in this run is DISCOVERY, not a verdict. Several reviewers are sweeping this same
diff in parallel. The builder will fix everything you list in one pass, and only then will
one verdict round run. A defect you do not list now costs a whole extra round later
(RA-8468 took eight rounds because each round surfaced the next instance of the same class).

1. Report EVERY defect you can reproduce, not the first one, and not only the worst one.
   Do not stop after one finding. Keep searching until the checklist below is exhausted.
2. Every finding carries a concrete reproduction: the input, state or call sequence that
   triggers it, and what happens versus what should happen. No reproduction, no finding.
3. Group findings by defect class. Give every finding a `class` field: a short, stable name
   for the KIND of defect (for example `unvalidated-amount`, `missing-tenant-check`,
   `throws-instead-of-refusing`), the same string for every instance of that kind.
4. P0/P1, as WHAT BLOCKS (`references/what-blocks.md`, put last in your prompt by the runner)
   defines them, go in `blocking_findings` exactly as the output contract below says. EVERY other
   defect (P2, robustness, missed instance of a fixed class) goes in an extra top-level
   list `other_findings`, with the same fields as a blocking finding plus `class`.

Systematic search checklist. Work through every line; note in `checklist` evidence what you
covered.

- Every input field, each probed with: missing; unknown id; an id that exists but is not on
  this record (belongs to another parent or tenant); empty string or empty list; negative;
  fractional where a whole number is expected; huge or unsafe integer; NaN and Infinity;
  mismatched unit or currency; duplicates.
- Every guard or gate, checked against every state the guarded object can be in, including
  states the author did not mention (deleted, archived, already processed, in flight).
- Every output: who or what receives it, and whether that recipient or target is the right
  one in every branch (the right user, tenant, file, queue, channel, environment).
- Every rule the change states (in comments, docs, the brief or tests): one probe that tries
  to break it.
- Anything that throws, crashes or returns a 500 where it should refuse with a clear reason.
- For every defect class this branch already fixed: look for any OTHER reader, writer or
  path that the fix missed. The same class one layer further along is a finding.

A finding list with one entry is a claim that the checklist above turned up nothing else.
Say what you searched in the checklist evidence so that claim can be checked.
