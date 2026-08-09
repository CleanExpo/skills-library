# Which P1s survive against `8aa436f` — re-derivation, 2026-08-09

Twelve findings across two reviews, re-tested against the code as it actually stands on
both lineages. Anchors are the reviewers' own `quoted_line` values, grepped against
`git show <ref>:<path>`.

`8aa436f` touches exactly three files: `scripts/handoff-loop.sh`,
`skills/pr-release-gate/scripts/pr_release_gate.py`,
`skills/pr-release-gate/tests/test_pr_release_gate.py`.

Outcome: the portable half is done and committed as `7f85d64` on
`fix/receipt-core-on-8aa436f`. See §D.

---

## A. Gate P1s — review of `68187061`, base `695d24f`, verdict FAIL

`origin/main` (621 lines) is **486 lines smaller** than the local gate branch (1107 lines).
It forks at `695d24f`, before all five local hardening commits. Most of these findings
describe code `origin/main` never received — they did not survive `8aa436f`, they were
never there.

| # | Finding | Local (`d2c0d2c`) | `origin/main` (`8aa436f`) |
| --- | --- | --- | --- |
| 1 | Combined-output redirection can hide a real push | LIVE — `FD_REDIRECT` L58 | LIVE — L56, byte-identical |
| 2 | Wrapper options hide computed Git executables | LIVE | Absent — no `EXEC_WRAPPERS` |
| 3 | Git allowlist blocks ordinary non-publishing commands | LIVE | Absent — no `GIT_NON_PUSH_SUBCOMMANDS` |
| 4 | Hook blocks unrelated computed executables | LIVE | Absent — message string not present |
| 5 | Malformed/absent test records pass the no-rerun path | FIXED by `d2c0d2c` | **WAS LIVE** — fixed here by `7f85d64` |
| 6 | Positive control credits wrong-reason catches | LIVE | Absent — no such file (added at `609cc55`, unreleased) |

### P1 #5 was live on `origin/main`, measured not inferred

A probe run against pristine `8aa436f` and against the fix, same cases:

```
PRISTINE 8aa436f     4 incorrect: empty list, exit_code False, exit_code 0.0, one-good-one-bad
                     PART B: only validator is run_tests(), guarded by `if rerun_tests:`,
                             2 callers pass rerun_tests=False -> no-rerun paths validate nothing
AFTER 7f85d64        0 incorrect; validator called before the guard, on every path
```

Both axes were real. The exit-code half is the symptom; the unreachability half is the
finding.

### CORRECTION — the `gh pr` false positives are not findings #2/#3/#4

An earlier version of this note claimed the rebase "retires findings #2, #3 and #4" and
cited two over-blocks hit while writing it as evidence. **That conflation was wrong.**

The over-blocks come from `GH_PR_ANY` + `literal_gh_pr_actions`, which predate the fork and
are present on *both* lineages. Probed directly, with controls:

```
                                              origin/main    local d2c0d2c
gh api ... --jq '{pr:(...)}'                  BLOCKED        BLOCKED
grep -n -E '<gh pr create>|--auto' file       BLOCKED        BLOCKED
CONTROL: a real release push                  BLOCKED        BLOCKED
CONTROL: `ls -la /tmp`                        ALLOWED        ALLOWED
```

Identical on both. The second case is a `grep` *pattern* — no command was ever going to
run. The controls matter: without them, "ALLOWED" could not be distinguished from a gate
that admits everything.

So the rebase retires #2/#3/#4's **anchored mechanisms** (that code is genuinely absent
from `origin/main`) but fixes nothing about this over-blocking, which is a **separate,
unfiled, shared pre-fork defect**. It is currently attributed to findings it does not
belong to.

---

## B. estate-sync P1s — review of `301d5d8`, base `695d24f`, verdict FAIL

Acceptance-checked first: `accept_verdict.py` exits 0, so this FAIL is a usable verdict.

`8aa436f` touches **none** of the four files these findings live in. Branch tip is
`301c48a`, one commit past `301d5d8`, touching only the workflow YAML.

| # | Finding | Status |
| --- | --- | --- |
| 1 | The claimed base-controlled authority is false | Half fixed — below |
| 2 | Authoritative checker accepts quoted protected paths | LIVE — `check_sync_delivery.py:81` still `--name-only` + `.splitlines()` |
| 3 | Shipping the proposer before registering the required check | LIVE — live protection reports `status_checks: False` |
| 4 | `GITHUB_TOKEN` cannot drive the claimed unattended check | LIVE — `merge-sync-branch.yml:68` unchanged |
| 5 | PR/auto-merge failures make the scheduled job green forever | LIVE — `merge_sync_deliveries.py:113` returns `"proposed"` on the failure path |
| 6 | Delayed auto-merge does not delete the delivery branch | LIVE — L109–110 unchanged |

### Finding #1 — the handoff's open question, answered

`301c48a` satisfies the mechanism clause and not the control clause. From the YAML, not
its comment: `pull_request_target`, `permissions: contents: read`, `actions/checkout` with
no `ref:` override (so the base tree), head SHA fetched as data only, and the **base's**
checker executed. That is what the reviewer prescribed.

Unmet: "add a same-repository PR control that rewrites both the YAML and checker and prove
the required check still refuses it." No such control exists.

And it has never executed. `origin/main` carries one workflow, `enforcement-loop.yml`; the
15 most recent runs on the repository are all `enforcement-loop`. A `pull_request_target`
workflow absent from the base branch does not trigger for any PR — so #1's authority
question is presently moot as well as unproven.

**Structurally addressed, behaviourally unproven** — the same shape as the handoff's own
admission that it called a workflow verified having never executed it.

---

## C. The two lineages do not merge

Tested, not argued. `git merge --no-commit origin/main` into `d2c0d2c`:

```
CONFLICT (content): skills/pr-release-gate/scripts/pr_release_gate.py     4 hunks
CONFLICT (content): skills/pr-release-gate/tests/test_pr_release_gate.py  1 hunk
```

The conflicts are not incidental. Two of the four land on `normalize_origin` and the push
`hook()` exemption — where both lineages solved one problem by opposite means. Local
narrowed a URL classifier across seven review rounds whose blocker counts never converged
(2, 2, —, 3, 3, 1, 3); remote deleted 169 lines of it for a committed
`.pr-release-gate-exempt` marker. The test file conflicts because both created a file of
that name from nothing.

Neither design closes the Northstar gap. That gap is `main` having no PR requirement and
no required checks — a server-side setting. Both lineages are client-side hooks that
`--no-verify` never reaches.

---

## D. What was done

Rebase the **finding**, not the commits: `fix/receipt-core-on-8aa436f` @ `7f85d64`,
branched from `8aa436f`, re-expressing P1 #5 against origin's simpler structure.

The local positive control was **not** ported. Its 20 sabotages name `must_catch` tests
with **zero overlap** against origin's 28 test names, and several patch the exemption code
`8aa436f` deleted — every anchor would miss. A control whose anchors do not match is
disarmed, not strict. A new five-sabotage control was written for the fix actually added,
each requiring its paired test to flip PASS → FAIL run *alone*.

```
suite                     34 tests OK exit 0   (pristine 8aa436f: 28 tests, 1 error)
positive control          5/5 caught by their own test, exit 0
handoff-loop.sh           13 passed, 3 skipped, 0 failed, exit 0
registration proof        control hollowed -> 12 passed, 1 failed, exit 1, gate named
```

**Not done, and not hidden:** RA-7134 is untouched — the five unreleased commits still need
a ruling. The `gh pr` over-blocking (§A correction) is unfiled. The five marker-mutation
sabotages named in `8aa436f`'s message are not reproduced. `7f85d64` is unpushed and
unreviewed; the release gate requires review evidence bound to that exact SHA.
