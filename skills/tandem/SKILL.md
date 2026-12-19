---
name: tandem
description: "Runs one /spm job with GPT-6.3 Astra (Codex, including Persistent mode) and Claude as two independent engineers: blind plans, one builder, the other model tries to break it, finished only on evidence. Use when /spm takes on substantial builds, migrations, stubborn bugs and risky changes, or when Phill says tandem, god mode, boil the ocean, use Astra, two models, or 10-15 moves ahead. Not for one-line answers or micro-specs."
allowed-tools: Read, Grep, Glob, Bash, Write, Edit, Agent, SendMessage, Skill
---

# tandem - two engineers, one finished job

`/spm` stays in charge: sizing, spec, bench, Done contract, release gate. Tandem adds what it lacks:
a second model that thinks separately first and attacks the result afterwards.

Full power means full coverage of the job, not fewer gates. Merge, deploy, spend, credentials and
deletions stay Phill's. He does no manual steps; run every command yourself.

`T` = `python "${CLAUDE_SKILL_DIR}/scripts/tandem.py"` (`python3` on Mac). `R` = the job's worktree.
`D` = `~/.local/state/tandem/<project>-<deliverable>`, one folder per deliverable, outside the repo.
Exit 0 = proven, 1 = shown to fail, 2 = evidence missing. Only 0 moves on. File shapes:
`references/schemas.md`.

## Run it

1. **Start `/spm`** in a worktree on its own branch, and stay in that worktree throughout, because
   the Done contract is tied to it. If `/spm` sizes the job as Answer or Micro, finish there without
   tandem. Then `T probe`. On exit 2, tell Phill that Astra is unavailable and why, carry on as plain
   `/spm`, and never call the result two-model.
2. **Brief** (after `/spm` recon, before its bench). Create `D`, then write `D/brief.md`: problem, constraints,
   evidence, matching past failures (`nexus-recall`, and `.harness/incidents.jsonl` if the project has one). Facts only: your
   favourite solution in the brief turns two plans into one.
3. **Think blind.** A fresh Claude subagent gets only the brief and the repo, and writes
   `D/proposal-claude.json`. Then `T plan --run D --repo R`. Each plan looks 15 moves ahead: what this
   job causes next, and what is cheap to prepare now.
4. **Settle it** in `D/ledger.json`. Settle each real difference with a source line or a small
   experiment, not a vote. If the plans agree on everything, test the riskiest shared assumption.
   Put the best of both into the `/spm` spec; future moves become tickets unless preparing is cheap.
5. **Lock**, once `/spm` has locked the build contract:
   `T lock --run D --repo R --spec <spec.md> --done <work id> --risk normal|high --screen yes|no
   --protect <tests> --protect <check config>`. Risk is high for security, sign-in, money or data
   migrations. Create the contract after step 3, from this spec's criteria and ids. Protect everything
   that judges the work; `--allow-new "<glob>"` permits new test files, `--leave-open <file>` a judging file the spec says must change. Nothing to protect yet? The model
   that will not build first writes acceptance tests from the spec; commit them, then lock. From here
   the spec is frozen: `/spm`'s post-build review goes in `post-build.md` beside it.
6. **Build**, one owner per deliverable. Who, and how to use Persistent mode: `references/engines.md`.
   Astra: `T build --run D --repo R --goal <file>` as a background command. Re-run its checks, review
   the diff and commit it yourself. Claude: record `D/build-claude.json`.
7. **Attack** the commit with the model that did not build it: `T challenge --run D --repo R` for
   Claude's work; for Astra's, a fresh Claude subagent writes `D/challenge-claude.json`. High risk
   needs both. Brief, round limits and score table: `references/review-loop.md`. If a person will see the change, restart the app from this commit, record the main flow and run
   `T look --run D --repo R --video <file> --ask "<what should happen>"`.
8. **Fix and remember.** Confirm each finding before acting; one that is wrong or unrealistic is set
   aside in the ledger with your proof, never ignored. Every real defect gets a ledger line
   naming the regression test that now catches it, and an `incident-memory` record. Commit, attack
   again. Re-running an attack or a look never clears a fault; fixing it or proving it wrong does. A changed
   spec or contract means lock again, which retires earlier attacks. When the attempt or
   review-round limits in CLAUDE.md are reached: stop this deliverable, name the blocker, continue others.
9. **Finish.** `T finish --run D --repo R` must exit 0. Several deliverables: plan once, copy the five
   planning files into each folder, and after merging them together run
   `T adopt --run <new folder> --repo <integrated worktree> --part D1 --part D2`, then steps 5, 7 and 9
   there. This earns the normal `pr-release-gate` with another fresh reviewer; it
   does not replace it. The project is finished when Phill signs off in a Grill-Me, not before.

Never write or edit an Astra file, seal, lock or log by hand. They are only worth something as
records of what ran.

## Report

`/spm`'s five founder answers, plus: where the two models disagreed and which was right; what the
attack broke; what was not checked or set aside; the next three moves. Plain words.
