# Senior Harness Stack Planes

Every run must cover every plane. A missing connection or unavailable tool is
`UNPROVEN`, not a silent pass and not proof that the system is absent.

| Plane | Minimum evidence | Common false-green pattern |
| --- | --- | --- |
| Repository and source of truth | Canonical remote, exact SHA, branch, dirty state, ownership files | Auditing a stale clone or wrong worktree |
| Architecture and dependencies | Package/service graph, runtime boundaries, lockfile ownership, dependency cycles | Checking only the root package |
| Code and legacy paths | Entry points, duplicate implementations, dead routes, TODO debt, generated artefacts | Counting files without tracing callers |
| Test integrity | Unit/integration/E2E inventory, caller-level controls, planted-defect result | Source-string tests and mocks pass while behaviour is broken |
| Database and data quality | Migration lineage, live schema receipt, RLS, storage, constraints, duplicates, recovery | Reading migrations but never comparing the live database |
| Security and supply chain | Secrets boundary, permissions, pinned actions/images, SAST/dependency/secret scans | Tool unavailable is reported as scan passed |
| Delivery and approvals | CI events, job conditions, merge rules, protected actions, deployment and rollback receipts | Workflow exists but never fires or cannot publish evidence |
| Runtime and fleet | Exact-SHA health, queues, cron, workers, logs, alerts, computers and network route | Local tests are treated as production health |
| Agents and models | Router, budgets, permissions, prompt/skill versions, independence, fallback and failure receipts | Multiple labels route to one model or agents self-review |
| Memory and knowledge | Storage classes, provenance, retention, retrieval quality, stale/duplicate checks | Full copies become an unbounded context dump |
| Integrations and tenancy | OAuth scopes, account identity, tenant keys, webhook verification, revocation | Correct API but wrong company/account identity |
| Performance and cost | Latency, token usage, paid/free routing, queue depth, infrastructure cost | Optimising token price while retries and spirals dominate |
| Business outcome | Customer/revenue link, readiness, deadline, owner, North Star priority | Engineering activity has no launch or revenue effect |

## Required receipt fields

Each executed control records:

- timestamp in UTC
- canonical repository or system identifier
- exact commit or deployment revision
- runtime/host identity
- command or probe name
- exit code and status
- concise observed evidence
- evidence location and content hash when retained
- owner and next action for `FAILED` or `UNPROVEN`

## Mutation proof

For every release-blocking control:

1. Identify the concrete escaped defect the control claims to prevent.
2. Plant that defect at the production caller boundary.
3. Run the smallest relevant test and prove it fails for the intended reason.
4. Restore the control without weakening the test.
5. Run the same test and prove it passes.
6. Run the wider gate to detect collateral failures.

A helper-only test is insufficient when the risk is that callers omit or bypass
the helper. A source marker is insufficient when code can express the same
unsafe behaviour using aliases, dynamic imports, computed properties, wrappers,
or a different executable path.

## Prevention loop

Every escaped defect produces at least one durable asset:

- a behaviour regression test;
- a planted-defect mutation case;
- a static policy with semantic coverage;
- a runtime monitor or reconciliation probe;
- a schema constraint or permission boundary;
- a runbook update tied to executable evidence.

Record the defect class, first affected revision, detection gap, control added,
proof receipt, and responsible owner in an escaped-defect ledger.
