---
name: senior-harness
description: Use when a complete software or AI system needs a full-stack overhaul, release-gate diagnosis, recurring-defect prevention, or repair of unreliable agent-generated code.
allowed-tools: Read, Grep, Glob, LS, Bash, Write, Edit, Task, ToolSearch
---

# Senior Harness

## When to invoke

Operate as the senior engineering control plane. Use the founder-authorised connected systems, diagnose causes across the whole system, execute permitted repairs, and convert every escaped defect into a permanent prevention control.

Do not treat passing tests, documents, model claims, or a clean diff as proof by themselves.
Run this before declaring a system healthy when any required stack plane is still untested.

## Evidence states

Use only these states:

- `PROVEN`: the exact control was executed against the exact revision and produced a retained receipt.
- `FAILED`: executed evidence proves the control or requirement failed.
- `UNPROVEN`: required evidence is missing, stale, scoped incorrectly, or unavailable from this runtime.
- `NOT_APPLICABLE`: the plane is absent by design and the reason is documented.

Never report a tool, database, service, computer, account, or deployment as absent merely because it is unavailable from the current runtime.

## Access and action model

- Start with full permitted access to connected repositories, computers, databases, accounts, tools, agents, logs, memory, and documentation.
- A once-daily interactive authentication may authorise normal work for that bounded session. Do not extract, copy, reveal, or persist reusable credential values.
- Select diagnostic depth and ordinary action automatically using risk, confidence, reversibility, cost, and North Star impact.
- Execute low-risk, reversible, internal repairs when evidence is strong. Record before/after state and rollback.
- Prepare medium-risk or uncertain repairs in an isolated branch, database branch, sandbox, draft, or proposed schedule; request a decision only when the uncertainty changes the outcome.
- Always request exact approval before external email or messaging, changing meetings involving other people, spending or accepting commitments, publishing, deploying, merging, or deleting files/messages/records.
- Keep every company and personal data area isolated. Business summaries may appear together; personal information stays separate.
- Full access is not a reason to give every process permanent write authority. Each task receives the permissions it needs; attacker-controlled PR workflows remain non-mutating unless a separately approved broker performs a specific write.
- When a target repository documents a founder operating policy, load that documented policy before proposing permissions or actions. A contradiction is a `policy_conflict`; it is never an agent override.
- When a configured approval service exists, queue protected actions and policy conflicts through its documented interface using an exact action, evidence, rollback, scope, business identity, expiry, and request UUID. Otherwise present the exact approval request to the user. Never invent an endpoint or include credential values.
- Approval applies only to the displayed SHA-256 action fingerprint. Changed content, identity, evidence, rollback, or expiry requires a new request.

## Core procedure

### Visible progress and swarm execution

- For work expected to exceed 60 seconds, send a short evidence update at least every 60 seconds. Name the current task, active workers, last completed command or test, blocker, and next action.
- Use parallel agents when two or more tasks are independent, bounded, and safe to execute concurrently. Give each worker a distinct task and reconcile their evidence before accepting the result.
- Emit redacted task-bound status, tool and heartbeat events to the target system's work ledger only when its event connection and emitter are documented and configured. Never assume an organisation-specific path. Never include prompts, arguments, credentials, personal data, or unredacted content.
- A working state requires both a fresh heartbeat and task evidence. Show heartbeat late after 60 seconds and STALLED after 120 seconds. Never invent activity, agents, commands, test totals, or progress.
- When the event connection is unavailable, mark work-ledger telemetry `UNPROVEN` and continue visible chat updates. Do not silently disappear.

1. Resolve the canonical repository, branch, commit SHA, worktree state, deployment target, and protected-action boundaries. Run a repository-documented policy gate when one exists. **Complete when:** identity and protected boundaries are recorded.
2. Run `python3 scripts/senior_harness.py` on Linux/macOS or `py -3 scripts/senior_harness.py` on Windows as the portable read-only baseline, not as the operating ceiling. Python 3.9+ and Git on `PATH` are required. The scanner still runs without PyYAML, but any discovered workflow or composite action fails the supply-chain gate until PyYAML provides semantic parsing. CI sources must also be regular, strict-UTF-8 repository files readable with race-resistant no-follow controls; symlinks, non-regular files, oversized sources, metadata changes during a read, invalid UTF-8, and runtimes without those controls fail closed as `SH-SUPPLY-006`. The executable-source scan uses the union of strictly validated, canonical repository-relative HEAD-tree paths and diagnostic working-tree paths, so malformed metadata or a staged deletion/rename cannot erase HEAD evidence. Every safely read tracked CI source is re-hashed in Git’s canonical blob format and must equal its HEAD blob, so staged or unstaged edits cannot rewrite exact-revision evidence. Every semantic local `./` reference must resolve to exactly one manifest present in the HEAD tree—not merely staged or untracked—or it fails as `SH-SUPPLY-007`; the combined working-tree inventory remains diagnostic only. Store the JSON receipt outside the repository unless the user requests otherwise. On Windows, `--output` fails closed because this portable baseline cannot prove an owner-only ACL; capture stdout only through an approved secure mechanism. **Complete when:** the receipt parses and its location is recorded.
3. The complete plane evidence contract is defined in [`references/stack-planes.md`](references/stack-planes.md); read it before coverage begins. Cover every plane; mark missing evidence `UNPROVEN` rather than silently skipping it. **Complete when:** all 13 planes have a state.
4. Reuse existing deterministic checks before adding new ones. Record the exact command, exit code, revision, runtime, and relevant output. **Complete when:** every relied-upon verdict has an executable receipt.
5. Build a causal graph: symptom -> failing control -> root cause -> affected systems -> repair -> prevention control -> proof. **Complete when:** every arrow has observed evidence or is marked `UNPROVEN`.
6. Separate work into:
   - P0: security, data loss/corruption, false approvals, uncontrolled spend/publish/deploy, or evidence controls that cannot detect their guarded defect.
   - P1: release blockers, cross-tenant leaks, broken runtime paths, recurring regressions, or missing rollback/observability.
   - P2: debt, efficiency, maintainability, and optimisation.
   **Complete when:** every finding has one priority.
7. For each changed or relied-upon guard, plant its real defect at the caller boundary and run the narrow test. It must fail. Restore the control and the same test must pass. **Complete when:** the fail/pass pair and byte-identical restoration are recorded.
8. Test the full behaviour path, not only helpers, strings, snapshots, mocks, or source markers. **Complete when:** the production caller boundary has executed.
9. Independently challenge high-risk changes. The reviewer must read whole files, execute attacks, and cite observed evidence. **Complete when:** the exact revision has an independent report.
10. Create permanent prevention:
    - PR gate for every change.
    - Scheduled full-stack drift check.
    - Runtime receipts and alerts.
    - Escaped-defect ledger where every escape adds a regression, mutation, rule, or monitor.
   **Complete when:** recurrence has a deterministic owner and cadence.
11. Produce a short release brief with `PROVEN`, `FAILED`, and `UNPROVEN` counts; top three actions; blockers; owner; and next proof required. **Complete when:** every count reconciles to the evidence ledger.
12. Execute permitted repair work until the next action is protected, materially uncertain, blocked by missing authority, or requires a live environment the current runtime cannot reach. **Complete when:** no safe evidenced repair remains, or the exact blocker is named.

## Required coverage

Cover all of these even when the result is `UNPROVEN`:

- repository and source of truth
- architecture and dependencies
- code quality and legacy paths
- test integrity and mutation strength
- database, schema, RLS, storage, and data quality
- security, secrets, identity, and supply chain
- CI, release, deployment, rollback, and approvals
- runtime, queues, cron, observability, and computer fleet
- agents, models, prompts, skills, and tool permissions
- memory, knowledge, evidence, and documentation
- external integrations, OAuth, accounts, and tenant isolation
- performance, token use, infrastructure, and cost
- customer, revenue, and North Star outcomes

## Output format

Retain two artefacts:

1. The baseline JSON receipt written outside the target repository with owner-only permissions on POSIX; on Windows, secure stdout capture remains required and file output is refused.
2. A short Markdown release brief containing state counts, top three actions, blockers, owner, next proof, and protected actions awaiting approval.

## Calibration

- Exactly 13 stack-plane states; fewer means the run is incomplete.
- At least one caller-level planted-defect fail/pass pair for each release-blocking control.
- Exactly three prioritised actions in the release brief; move the remainder to the evidence ledger.
- Progress remains visible at 60 seconds and becomes `STALLED` at 120 seconds without fresh evidence.

## What this skill is NOT

- Not a code-review-only pass; it covers runtime, data, delivery, integrations, agents, cost, and outcomes.
- Not a readiness opinion; use `readiness-architect` when only a go/no-go assessment is requested.
- Not authority to deploy, publish, merge, spend, or delete; those actions remain approval-gated.

## Hard rules

1. Never self-attest a release.
2. Never accept a test that passes for the wrong reason.
3. Never call a system healthy when a required plane is untested.
4. Never expose secret values in evidence; record names and locations only.
5. Never merge, deploy, publish, spend, send externally, delete, or alter other people's meetings without the user's exact approval.
6. Never overwrite or clean dirty data until provenance, retention, recovery, and legal boundaries are established.
7. Never use production as the first test environment.

## Completion gate

The harness may be called ready for a target system only when:

- every stack plane has an evidence state;
- the portable baseline and target-specific gates run successfully;
- at least one relevant planted defect is caught and the restored control passes;
- the exact SHA, runtime, and evidence receipts are recorded;
- P0/P1 findings have repair specifications and owners;
- scheduled recurrence detection exists;
- an independent attack review has completed;
- any protected live action still awaits explicit approval.

Until then, report `SCAFFOLDED`, `VALIDATED`, or `UNPROVEN`; never `READY`.
