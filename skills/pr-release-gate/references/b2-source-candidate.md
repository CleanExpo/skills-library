# UNI-3696 B2 source candidate — 03/12/2026

## Contents
- [Receipt readers — owner-authorised source correction, 03/12/2026](#receipt-readers--owner-authorised-source-correction-03122026)
- [UNI-3950 — real Claude Code runs admitted, 14/12/2026](#uni-3950--real-claude-code-runs-admitted-14122026)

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
starts in that candidate worktree. Since UNI-3950 only the project settings
source loads; the account's user and local settings do not (see below). The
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

## UNI-3950 — real Claude Code runs admitted, 14/12/2026

Owner ruling, 14/12/2026. Phill was asked "Build UNI-3950 as Tier 1, and let
Claude verdicts count once it merges?" and answered "Yes, build it". This is
Tier 1, and his B5 ruling is that B2 Claude verdicts count as release evidence
once this fix is merged. The normal receipt, exact-head GitHub checks and his
merge still apply.

The defect: every real run on the MacBook was refused. A recorded stream
(14/12/2026, reviewing skills-library #426) held plain-text SessionStart output
from two personal hooks, a personal Stop hook that returned `{"decision":"block"}`
and forced a second, prose-wrapped turn, a `notification` reporting that hook
error, and five content-free record types the driver did not know.

What changed, each with one owner in `b2_review.py`:

- `command()` passes `--setting-sources project`. The reviewer loads the
  candidate's project settings and hooks, plus managed policy settings, and
  none of the account's personal user or local settings, hooks or plugins.
  Hook events are still captured and admitted under the rules above; candidate
  hooks are not switched off (`--bare`, `--safe-mode` and `--restricted` stay
  out; `--bare` also refuses subscription login). A live probe on Claude Code
  2.1.346 in a skills-library worktree showed 25 hook starts and 25 responses
  without the flag and none with it.
- `INFORMATIONAL_EVENTS` admits exactly `system/thinking_tokens`,
  `system/ui_log`, `system/ui_invalidate` and `rate_limit_event`, in the
  run's session, each only when the whole record matches its schema: every
  field known and typed, required fields present, nested records checked to
  the bottom. A rate limit must be `allowed` or `allowed_warning` in every
  window and must not be using paid extra usage. Notifications are not on the
  list: the only one observed reported a hook error. Any other type or subtype
  is still "refused or unknown native event". Admitted records are set aside
  before the existing rules run, so "the result is the last event" reads the
  remaining events only (the CLI writes a `ui_invalidate` after the result).
- The prompt tells the reviewer its final message is parsed with `json.loads`
  alone. The parser stays strict, and now also refuses `NaN` and `Infinity`;
  deep nesting is no verdict rather than a crash. A fenced or prose-wrapped
  report is still no verdict. `--json-schema` was rejected because it adds a
  `StructuredOutput` tool, which the empty-tool rule correctly refuses.

Discovery sweep round 1 (codex, 14/12/2026) found the existing admission rules
read too little of the native record. The same change now also requires:

- the result to record one completed turn: `stop_reason` `end_turn`,
  `terminal_reason` `completed`, no API error status, `result_index` 0 and
  `num_turns` exactly 1;
- the final assistant message (role `assistant`, an id, no subtype) to carry
  text, and that text to equal the result exactly;
- init to report a permission mode that bypasses nothing (`default`, `auto`
  or `plan`);
- a hook's decision to be an explicit approval, including the
  `PermissionRequest` form `{"decision": {"behavior": "allow"}}`, at progress
  and completion alike;
- every checklist item that needs execution to be N/A, with evidence and
  reasons that are real text.

Controls: `tests/test_b2_review.py` replays the real stream from
`tests/fixtures/b2_real_stream_20261214.jsonl` (hook records and everything the
Stop hook caused removed; identifiers, usage and rate-limit numbers made
synthetic; free text redacted for a public repository) and admits it once the
report is bare JSON. The same stream as recorded (fenced) is refused, and each
rule above has a refusal test. 25 deliberate weakenings of the driver each
turned a named test red, and every new test class failed on the previous head.
