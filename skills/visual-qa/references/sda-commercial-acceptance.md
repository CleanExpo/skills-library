# SDA visual and commercial evidence gate

**Status:** installed locally on MacBook. Canonical CleanExpo/skills-library
PR and shared Mini/PC installation still require authorised sync; do not
report those as completed.

## Technical gate
1. Preserve the prior accepted design and media SHA-256 before a revision.
2. Capture real Playwright Chromium screenshots, 390x844, 768x1024,
   1440x900. Wait for fonts and relevant image decoding. Check visible images,
   resource failures, actual console exceptions, overflows, interactions,
   touch targets, keyboard focus and reduced motion.
3. Include the screenshot SHA-256 and exact audit JSON in one manifest.
4. Run `python3 ~/.claude/skills/visual-qa/scripts/sda_evidence_gate.py
   <evidence-dir>/manifest.json`. Non-zero exit is HOLD, not final.

## Creative/release gate
1. Inspect real video frames 0,5,10,15,20,30,45,55,59 seconds; visually
   critique typography, pacing, motion, actual imagery and safe areas.
2. Compare against FROZEN accepted baseline using same browser engine/OS,
   writing before/after/diff, never silently updating baselines.
3. Named SDA reviews rubric: hierarchy 20, readability/contrast 15,
   art direction/originality 20, motion/pacing 15, brand fidelity 10,
   responsive/mobile 10, authenticity/rights 10. >=85/100 and every
   dimension >=half. An independent reviewer must review separately.
4. Validate actual licensed assets, truthful claims, current script/voice,
   approved music, captions and end-to-end playback. Then request founder
   approval of exact master SHA; do not infer approval.
5. Run `python3 ~/.claude/skills/visual-qa/scripts/sda_evidence_gate.py
   <evidence-dir>/manifest.json --release`. HOLD until actual review.
6. Gate ensures evidence fields, sha and scoring math, NOT truthfulness of
   reviewer identity, subjective professional quality or legal rights.
   Signed review/rights receipts must also be verified by a person or JEV.

## Why not just snapshots?
Playwright documents cross-host font/render variation. Do not compare Mac
screenshots to Linux browser snapshots as though identical. Snapshots assert
pixel regression; they do not evaluate art direction. Never let a passed test
claim a design is commercially approved.

References: https://playwright.dev/docs/test-snapshots
https://playwright.dev/docs/api/class-pageassertions
