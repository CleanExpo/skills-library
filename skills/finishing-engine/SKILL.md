---
name: finishing-engine
description: "The clearance test for built work. Before any form, report, screen, room record or meter photo is called done, check it against typed questions written from the standards, route each check to the right decision model, and save every answer as a redacted training example on Phill's own server. Use from /spm step 10 whenever a spec touches one of those element types, and whenever asked whether something is finished."
---

# finishing-engine — the clearance test for built work

Founder, 17/12/2026: code that works is not done, the same way a dried job is not finished
until the readings hit the dry standard. Done means every linked check passes, and every check
quotes the standard it came from.

## When it runs

- **/spm step 10.** If the spec builds or changes a form, report, screen, room record or meter
  photo flow, the Done contract must carry the Finishing Engine checks for that element type.
  No check, no Done.
- **"Is this finished?"** Run the checks for the element and report pass or fail per question.

## The question bank

`references/question-bank-v0.json`: 51 typed questions (yes/no, choice, score) by element type:
inspection_report, moisture_reading_photo, moisture_reading_record, room, scope, form.

Every source a question may cite (IICRC, building, electrical, plumbing, HVAC, indoor air, WHS, CARSI) is listed in `references/standards-register-v0.json`; check it with `scripts/check_register.py`.

- `clauseRef` is copied verbatim from RestoreAssist's standards mapping, or `null` where no
  clause is mapped yet. Never invent a clause; a `null` is an open gap to fill from the
  standards documents, not a licence to guess.
- 30 of 51 carry a clause. The open gaps: meter identity and units, room area and flooring,
  and form usability (no standard covers these; they come from the field-reality spec).
- A new question needs: id, element_type, plain-English question, type, options, clauseRef or
  null, source, evidence_needed. Bump the bank version; never edit a published version in place.

## Which model checks what

| Input | First check | Second opinion |
| --- | --- | --- |
| Screens, form fields, screenshots | TypeSafe JEV, pinned `jev-1.16` (never `jev-latest`) | Gemini Decision 2 |
| PDF reports, standards, meter photos | Gemini Decision 2 | JEV on any image input |

Below the confidence line on either model, the other model answers the same question. If they
disagree, it goes to the Board. Deterministic checks (record fields present, values in range)
run first; a model is asked only what code cannot settle.

Product checks inside RestoreAssist run on the client's own key. Training-data checks run on
Phill's own keys under the existing spend caps (JEV: CLAUDE.md standing exception).

## Training data: redacted, local, never uploaded

Every answer becomes one row matching `references/label-schema-v0.json`.

- `scripts/redact.py text|json|image` strips names (named fields and "Client: ..." labels),
  AU/NZ addresses, phones, emails, claim/policy/job references, ABN/NZBN, and rounds GPS to
  suburb level. Images: refused unless `--faces-checked`; EXIF (GPS, owner) is always stripped.
  An unlabelled name inside free text is not caught: review notes before they enter the set.
- `scripts/label_log.py add|stats` appends validated rows to
  `~/.unite-group/finishing-engine/labels.jsonl` (env `FINISHING_ENGINE_LABELS`), refuses
  unredacted, non-local, unknown-question, wrong-option and duplicate rows, assigns the split
  by job, and `stats` lists every (question, answer) pair still under 15 rows.

1. **Redact before anything else.** Names, addresses, phone numbers, emails, claim and policy
   numbers and faces are removed from the input before it is stored or sent to any model.
   `pii_redacted` must be `true`; an unredacted row is never written.
2. **Local only.** Rows and inputs stay on Phill's server (the Mac Mini). `storage` must be
   `"local"`. No cloud database, no upload, no sharing.
3. **Append only.** Corrections add a new row that supersedes the old one.
4. **Split by job.** Every row from one inspection goes to the same train, validation or test
   split, so a test never sees a job it trained on.

Sources for the first set: Disaster Recovery Queensland jobs (about 300 to 400) from Encircle,
Ascora and Xero records, and Google Drive, once connected on the Mac Mini.

## When to train a model of our own

Not before every answer type has at least 15 examples and the test set can measure a 3-point
gain. Compare a plain baseline classifier first; a fine-tuned model (LoRA on an
instruction-tuned open base such as Gemma 4) is kept only if it beats that baseline on the
held-out jobs. Evidence: arXiv 2610.17205, 2611.21393, 2612.08250.

## Check

`python3 scripts/check_bank.py` validates the bank and the schema rules above; run it after any
edit to either file. `redact.py --self-test` and `label_log.py --self-test` prove each tool
fails on a leak or a bad row.
