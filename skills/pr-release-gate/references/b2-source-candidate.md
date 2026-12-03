# UNI-3696 B2 source candidate — 03/12/2026

Tier 1: this changes admission to an independent release review. Owner B2 permits a
commandless reviewer from a different vendor, with code supplying complete files
and deterministic test results. Any actual refusal means no verdict. This source
candidate cannot certify its own release.

Owner decision, 03/12/2026: Phill selected "Keep B2 and follow B5" and authorised
proper source resolution of the missing review route. B5 grants this route change
one review under the process the release gate already accepts, from a different
vendor's registered lane on the exact commit, with complete event capture and no
refused or denied action. The new B2 transport cannot review its own introduction.
This decision neither installs this candidate nor creates a review verdict.

The registry names Claude as an explicit subscription-only file-review lane. The
default shell lane chain is unchanged. The normal entry point accepts this route
only with `--lane claude --implementation-agent codex --b2-evidence <manifest>` in
whole-diff verdict mode. Existing brief, clean-head, discovery, static and output
guards still run. The explicit route makes one attempt and never falls back.

The evidence manifest contains exact `base_sha`, `head_sha` and nonempty `tests`.
Each test has its complete `argv`, direct integer `exit_code: 0`, an absolute
`output` file and its `sha256`. The driver captures and hashes the actual bytes,
the complete diff and both complete revisions of every changed text file,
including deletions. It refuses unreadable inputs and excess context instead of
truncating. Binary inputs that cannot be decoded as UTF-8 are unreviewable here.

The candidate's project settings and installed hooks remain in scope: the CLI
starts in that candidate worktree. No settings sources are suppressed. The
reviewer gets no built-in tools; strict empty MCP configuration, connector
disablement and actual empty init inventories are required. Subscription auth is
checked without changing settings or forwarding API-key environment variables.
Account-level prevention of paid extra usage is a separate prerequisite.

The driver captures its own session stream, process exit and cleanup record. It
requires completed successful hook records, same-session empty init inventories,
text-only assistant content, one final successful result and an explicitly empty
terminal denial list. Missing, unknown, refused, failed or incomplete events,
tool attempts, stderr and residual descendants mean no verdict. Quoted prose is
not treated as a native refusal. Exact SHA, vendor, session, report schema,
coverage, checklist and freshness checks follow admission. An existing report is
never overwritten. Native transport evidence is retained beside the report.

The verified empty tool inventory also prevents a personal mutation-execution
claim: mutation-control must be N/A and cannot carry a mutants record, including
an empty one. This rule follows the actual commandless role, never a vendor-name
exception in the legacy validator. Code-supplied execution remains separately
attributed in the deterministic evidence. A diagnostic finding from the denied
B5 review was reproduced with three failing source controls before this repair;
that denied run remains no verdict and cannot certify the changed commit.

Hook progress and completion share one output reader: all three output fields
must be readable strings, and any observed block/stop/permission refusal at
either stage prevents a verdict. A later empty successful completion cannot
erase a refusal in progress. Synthetic controls first demonstrated both refused
and unreadable progress being accepted on the old candidate, then rejected after
the shared-reader correction. This is local predicate proof, not native-stream
completeness or independent acceptance.

Local controls use synthetic streams and mocked native processes. They exercise
the real entry point, capture real temporary Git fixtures and preserve complete
test output. Deliberate fail-open mutations must fail the targeted assertions.
These controls do **not** establish completeness of a real vendor stream,
availability of pinned CLI flags, a real denied-action control, model defect
detection, account controls or independent acceptance. Those remain UNPROVEN.

Before this lane is used for release evidence, a lawful independent owner must
establish those native controls on the exact candidate, without retrying a held
command or bypassing hooks. Then obtain genuine different-vendor exact-commit
review through the authorised process. Fresh repository checks, the normal
release receipt, exact-head GitHub checks and Phill's merge remain mandatory.
No installed copy, SDK hold, factory spec or diagnostic counter is changed by
this candidate.

## Receipt readers — owner-authorised source correction, 03/12/2026

Phill explicitly directed resolution of the conflicting release-policy readers,
keeping B2 and B5 intact. Final readiness and autopublish now share the same full
receipt-description predicate. Its reviewer identities come from enabled,
owned-subscription CLI review rows in the existing registry that offer shell or
file-review capability and authenticate through an installed binary. The current
rows are Codex and Claude. Disabled Cursor, unknown labels, API and metered rows
do not gain receipt authority. No extra lane or transport is created.

Publication continues to retain the actual admitted reviewer's identity and report
digest. A receipt parser does not replace review admission: independent vendor,
exact head/base, full event record, no refusal, freshness and coverage remain
mandatory before publication. The latest status, authenticated publisher, complete
description, dual-read agreement, CI, threads and human merge requirements remain
unchanged. The historical codex_blockers function name stays for API compatibility;
its rule no longer independently hard-codes a vendor.

The previous B5 report applies only to 76151747 and cannot review this changed
commit. Fresh B5 review and the normal release process remain necessary. Installed
readers are unchanged until human merge and governed installation. The native
UNI-3696 ledger remains BLOCKED at strategy 3 / attempt 3, with no reset or new
model invocation. Local test success is neither release nor VERIFIED_SHIPPED.
