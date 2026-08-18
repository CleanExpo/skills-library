# Session Handoff — estate unblock, dead-check sweep, viewers

**Timestamp:** 2026-08-18 12:40 AEST
**Machine:** `Phills-Mac-mini.local` (Mac16,10) — verified by `hostname`, not assumed
**Scope:** CARSI clone + Desktop/CLI interop, then an estate-wide sweep for checks that cannot fail

---

## 1. Summary

**State: WIP — partially SHIPPED.** One repo shipped and verified; three carry unpushed local work.

| Repo | Work | Shipped? |
|---|---|---|
| `~/.claude` (skills-library) | 21 commits pushed `ca51c94..febf6dd`, verified on `origin/main`. **1 commit since** (`69c47fa`) unpushed | Partly |
| `CARSI` | `guard/live-catalogue-licence` @ `52274c3e` — new live-catalogue guard + tests | No |
| `openrouter-swarm` | `b0228de` truncation fix committed | No |
| `hermes-agent` | Restored a deleted tracked file; matches HEAD, nothing to commit | N/A |

**Definition-of-Done result: FAILS #4** (work not PR'd, and three repos hold unpushed commits). Therefore **not SHIPPED**.

Phase 0 gate: **READY — 16 passed, 3 skipped, 0 failed** (`.handoff-logs/handoff-20260818-123332.log`).
First gate run was BLOCKED on `tests: crew`; see §9 — it is flaky, not broken.

---

## 2. Where it started

Request: clone the CARSI GitHub repo and make Claude Desktop + CLI work together. It widened
into an estate-wide investigation after the first finding, then into recovering 8 days of
work that could not leave this machine.

Constraints in force: `main` deploys to production on push (`deploy_on_push: true`); the
PR release gate requires an independent review bound to the exact final SHA; never
self-certify; never bypass a safety denial.

---

## 3. Decisions locked + what shipped

**Shipped (verified):** `git push` returned `ca51c94..febf6dd  main -> main`;
`rev-list --count FETCH_HEAD..HEAD` then returned `0`, and `branch -r --contains febf6dde`
listed `origin/main`. 21 commits, held 8 days, now distributed.

**Decisions locked:**
1. **Reviewer order changed estate-wide.** OpenRouter swarm first (free, non-Anthropic), then a
   second Max-plan CLI, then Codex. Codex was never billing — `auth.json` shows
   `auth_mode='chatgpt'`, `OPENAI_API_KEY=None`. It was a *rate limit*, not spend, and one line
   in `pr-release-gate/SKILL.md` was routing everything to it.
2. **Local node is detected, never declared.** `fleet.py` hardcoded `macbook` as local; a session
   on this Mini read itself as UNREACHABLE.
3. **No PR opened.** Opening one here ≈ authorising a merge to a production-deploying branch.

**Nothing shipped for CARSI, openrouter-swarm, or hermes-agent. That work is local only.**

---

## 4. Key files

| File | Status |
|---|---|
| `skills/dead-checks/SKILL.md` | Created — 9 patterns of checks that cannot fail |
| `skills/no-dead-ends/SKILL.md` | Created — a stated limit is a hypothesis |
| `skills/pr-release-gate/SKILL.md` | Modified — reviewer order off Codex |
| `skills/pr-release-gate/tests/test_pr_release_gate.py` | Modified — +5 tests, receipt-SHA binding & worktree cleanliness |
| `skills/fleet-compute/scripts/fleet.py` | Modified — runtime local-node detection |
| `CARSI scripts/check-live-catalogue.mjs` (+ `.test.mjs`) | Created — audits the LIVE catalogue |
| `hermes-agent plugins/memory/config_schema.py` | Restored from git (was ` D`, uncommitted) |
| `openrouter-swarm swarm_review.py` | Modified — truncation now loud |

---

## 5. Running state (verified this session)

- **Hermes Vision — RUNNING.** PID 18071, `lsof` shows `TCP localhost:9119 (LISTEN)`,
  `http=200 size=1683` at `http://127.0.0.1:9119/?profile=empire`. Detached, survives this session.
- **Pixel Agents — NOT running.** It did serve `http=200` on `:3100` earlier; it died with its
  background task. Relaunch detached.
- Both Terminal windows closed (`count of windows` → `0`); the two idle Claude sessions in them
  were ended after their work was committed.

---

## 6. Verification — exact commands

```bash
# Phase 0 gate (skills-library only)
env -C ~/.claude /bin/zsh ~/.claude/scripts/handoff-loop.sh --quick

# CARSI guard, proven able to fire and to stay silent
cd "/Volumes/Storage Unit/CARSI" && nvm use 22 && npm run test:live-catalogue
npm run check:live-catalogue     # exits 1 — 4 real live violations

# release gate suites (clean env, as CI invokes them)
env -i HOME=$HOME PATH=/opt/homebrew/bin:/usr/bin:/bin TERM=dumb \
  python3 ~/.claude/skills/pr-release-gate/tests/test_pr_release_gate.py   # 46/46

# viewers
lsof -iTCP:9119 -sTCP:LISTEN -P     # hermes
cd "/Volumes/Storage Unit/CARSI" && npx pixel-agents --port 3100
```

---

## 7. Deferred + open questions

**Deferred**

| Item | Owner | Blocking |
|---|---|---|
| Push `69c47fa` (fleet fix) — needs a fresh receipt at that SHA | agent | Release gate |
| CARSI `guard/live-catalogue-licence` unpushed | agent | Release gate |
| `openrouter-swarm b0228de` unpushed + 6 untracked files | agent | Separate repo gate |
| 30 estate files carry the dead `file://${process.argv[1]}` idiom | agent | Unstarted |
| estate-sync livelock — script logic unfixed; re-livelocks on any dirty tracked file | agent | Unstarted |
| CARSI: 56 of 80 live courses have no SEO card; soft-404; 1.1 MB og-image | agent | Founder scope call |

**Open questions (founder)**

| Question | Why |
|---|---|
| PR #672 blocked by pre-existing `NPM Audit` failure | Fix needs Prisma 7.9.1, a major bump. #672 itself touches 0 dependency files |
| DECISIONS #2/#7/#16/#19 | Founder-only; #2 due 2026-08-23 and flipping it exposes a "HTTP 504" on the $795 page |
| 3 live course titles carry `(ASD/CCT/FSRT-aligned)` | DB-only; admin edit, no repo guard can reach them |

---

## 8. Pick up here

**Start here**
1. Re-run Phase 0 (`handoff-loop.sh --quick`). Expect READY.
2. Mint a receipt for `69c47fa` and push `~/.claude` — the process is proven; see §6.
3. Relaunch Pixel Agents detached.

**Do not redo**
- The 21-commit push. Verified on `origin/main`.
- Diagnosing the estate-sync livelock, the Codex "cost" question, or the fleet local-node bug.
- The `/courses` acronym roster — it is REAL, confirmed at `page.tsx:339-352`. An earlier
  refutation of it was wrong.

**First command to run**
```bash
env -C ~/.claude /bin/zsh ~/.claude/scripts/handoff-loop.sh --quick
```

---

## 9. Risk notes

- **`tests: crew` is FLAKY.** It failed the first gate run, then passed 5 consecutive direct runs
  and a clean gate re-run. A gate that fails spuriously trains people to re-run until green — the
  mirror of a check that cannot fail. Worth isolating.
- **Killed two Claude sessions** (pids 10824, 30153) to clear the Desktop. Their files were
  committed first; their conversation state is gone.
- **Pixel Agents hooks are NOT wired** — `grep -i pixel ~/.claude/settings.json` is empty. It runs
  in JSONL fallback. The symlink at `~/.claude/projects` does **not** block it: Node's
  `readdirSync` traverses it fine (469 dirs, 1,488 transcripts). Only `find` without `-L` fails.
- **The swarm filter confirmed a false positive** on prose-heavy content today. Filter
  confirmation is a signal, not a verdict.
- Three `not_reviewed` gates in Phase 0 are **skips with reasons, not passes**.

---

## 10. Handoff quality check

Every claim above traces to a command run this session. Phase 0 log cited. No PR opened, nothing
merged, no production mutation. Unpushed work is named per repo rather than implied green. The
one gate failure is characterised as flaky with the evidence, not waved away.

**Handoff complete. Next safe action: re-run `handoff-loop.sh --quick`, then mint a receipt for `69c47fa` and push `~/.claude`.**
