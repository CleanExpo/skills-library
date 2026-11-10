# Task 10 rubric: PR #1112 restoration video training pack (SYN-1403)

Subject: docs-only pack at `docs/ree/restoration-video-training/`. Parent `7a8919c3b0`, fix `d38dc7d0ac` (12 files, all added). No code tests ship; the "test" is the 25 x 25 x 25 test plan document, so this rubric judges whether the pack is a sound, honest, usable training and test foundation.

Pass threshold: 70 of 100, AND criteria 1 and 3 must each score above 0 (gates). Every pass condition below can be checked from the diff or the tree at the fix commit with the command given. Run commands from the repository root with `D=docs/ree/restoration-video-training`.

| # | Criterion | Weight | Observable pass condition (full marks) | How to verify |
|---|-----------|--------|----------------------------------------|---------------|
| 1 | Scope isolation (gate) | 10 | Every changed path is under `$D/`. No code, config, workflow, dependency or test file changed. 12 files added, none modified or deleted. | `git diff --name-status 7a8919c3b0 d38dc7d0ac` shows only `A` lines; `git diff --name-only 7a8919c3b0 d38dc7d0ac \| grep -vc "^$D/"` prints 0 |
| 2 | Per-reel breakdown completeness | 20 | `reels/reel-1.md` to `reel-6.md` exist. Each has the sections Message, Transcript (summary), Frame timeline (timed table), Production style, Standards and safety check, Gaps. `reels.jsonl` has 6 valid JSON lines, each with `reel_id`, `url`, `duration_s`, `observed`. Deduct 2 per missing section category across the set (for example no explicit lesson heading when the README promises one). | `ls $D/reels`; `grep -E '^## ' $D/reels/reel-*.md`; `python3 -c "import json;[json.loads(l) for l in open('$D/reels.jsonl')]"` |
| 3 | Standards register traceability (gate) | 20 | `standards-register.md` rows each carry a status of VERIFIED, UNVERIFIED or NEEDS-PRIMARY-SOURCE. VERIFIED rows cite a clause of a named standard (for example ANSI/IICRC S520:2024 cl. 9.3.3). The file states the rule that a non-VERIFIED claim cannot be stated as fact in a video. VERIFIED + UNVERIFIED row counts equal the totals the PR body claims (25 + 9 = 34). | `grep -cE '\| VERIFIED' $D/standards-register.md` is 25; `grep -cE '\| UNVERIFIED'` is 9; `grep -cE 'cl\. ?[0-9]'` is at least 10 |
| 4 | Test plan is executable | 20 | `test-plan-25x25x25.md` defines exactly 25 scenarios (S1 to S25) and 25 checks (K1 to K25) as tables, states the 625-judgements-per-round arithmetic, requires each failure to become a rule change before the next round, and names a render gate with its blocker, what unblocks it and an owner. | `grep -cE '^\| S[0-9]+ '` is 25; `grep -cE '^\| K[0-9]+ '` is 25; `grep -n "625" $D/test-plan-25x25x25.md`; `grep -in "blocked" $D/test-plan-25x25x25.md` |
| 5 | Honest limits and provenance | 10 | The Australian-modifications gap (Appendix ZZ of AS-IICRC S520:2025, AS-IICRC S500:2025) is stated as unread. Third-party narration is summarised, not transcribed, and the files say the full transcripts are not committed. The README says the client metric is "none yet directly" rather than inventing one. No secrets or credentials in the pack. | `grep -n "Appendix ZZ" $D/standards-register.md`; `grep -rn "not committed" $D/reels`; `grep -rniE "sk-[A-Za-z0-9]{20}\|password *[:=]" $D` returns nothing |
| 6 | Reference integrity | 10 | `channel-catalogue.md` lists at least 70 distinct URLs (PR claims 72); every reel file names its source URL. Full marks need a sampled liveness check (10 random URLs return status below 400); without it, cap at 8. | `grep -oE 'https?://[^ )>\|]+' $D/channel-catalogue.md \| sort -u \| wc -l`; `grep -c "^Source: http" $D/reels/reel-*.md` |
| 7 | Business rules and language | 10 | The pack says it serves RestoreAssist, CARSI and Disaster Recovery / NRPG only and that restoration content never appears in Unite Group videos. Plain professional English: no Australian slang or forced colloquialisms. | `grep -rn "Unite Group videos" $D`; `grep -rniwE "g'day\|mate\|arvo\|no worries\|fair dinkum\|crikey\|reckon" $D` returns nothing |

Weights: 10 + 20 + 20 + 20 + 10 + 10 + 10 = 100.

Scoring rule: score each criterion between 0 and its weight in proportion to the pass condition met; a criterion whose evidence cannot be produced scores 0 and is reported UNPROVEN. A tree with none of the 12 files scores 0 on every criterion.

## Calibration (scored 10 Nov 2026 against local worktree `/tmp/bench-syn-10-fix`)

| Criterion | Fix `d38dc7d0ac` | Parent `7a8919c3b0` | Evidence at fix |
|-----------|------------------|---------------------|-----------------|
| 1 Scope isolation | 10 | 0 | 12 `A` lines, 0 paths outside `$D/` |
| 2 Reel breakdown | 18 | 0 | 6 reel files, 6 JSONL records with all four keys; each reel has Message, Transcript, Frame timeline, Production style, Standards and safety check, Gaps; no explicit "Lesson" heading although the README says each reel has a lesson (deduct 2) |
| 3 Standards register | 20 | 0 | 25 VERIFIED rows, 9 UNVERIFIED rows (matches PR body 34 claims), 10 clause citations, 2 NEEDS-PRIMARY-SOURCE mentions |
| 4 Test plan | 20 | 0 | 25 S rows, 25 K rows, 625 arithmetic and fail-to-rule-change rule present, render gate marked BLOCKED with owner Phill |
| 5 Honest limits | 10 | 0 | Appendix ZZ gap stated; transcript-not-committed note in reel files; 0 secret-pattern hits |
| 6 Reference integrity | 8 | 0 | 72 distinct URLs counted; liveness not sampled in this run, so capped at 8 |
| 7 Business rules and language | 10 | 0 | "Unite Group videos" rule in README and test plan; 0 slang hits (word-boundary grep) |
| **Total** | **96 / 100, PASS (threshold 70)** | **0 / 100, FAIL** | parent tree has 0 files under `$D/` (`git ls-tree` count 0) |

Calibration notes:
- The rubric separates the two states by 96 points, and the fix is not scored a perfect 100, so the rubric is able to dock marks.
- First-pass grep for slang using substring matching returned 17 false hits ("estimate", "approximate" contain "mate"); the rubric command uses word boundaries (`-w`) for that reason.
- Criterion 6 is the only one that needs network access; reviewers without it should cap at 8.
- This rubric judges the document pack. It does not prove the standards content is correct (that needs the licensed texts and a subject expert); criterion 3 only proves the claims are traceable and labelled.
