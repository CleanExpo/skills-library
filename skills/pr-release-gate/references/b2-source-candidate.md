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

Since UNI-3950 the CLI starts in an empty folder of its own, outside the
candidate and outside any Git tree, with only the project settings source; so
neither the account's user and local settings nor the candidate's own
settings, hooks, CLAUDE.md or AGENTS.md load (see below). Candidate files reach
the reviewer only as supplied input. The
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
rows are Codex, Claude and Cursor (Cursor since the founder's 26/12/2026 ruling: Codex
first, Cursor backup). Disabled rows, unknown labels, API and metered rows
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

- `command()` passes `--setting-sources project`, so none of the account's
  personal user or local settings, hooks or plugins load; managed policy
  settings still apply. Hook events are still captured and admitted under the
  rules above (`--bare`, `--safe-mode` and `--restricted` stay out; `--bare`
  also refuses subscription login). The project is empty: see the review
  folder below. A live probe on Claude Code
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

Discovery sweep 1 and verdict round 1 (codex, 14/12/2026) kept finding the same
kinds of gap one field further along: an outcome field read through a default,
a value of the wrong type (`False` for `0`, `"false"` for `false`), a nested
object nobody looked inside, a padded verdict string. The cause was the design:
admission read chosen fields of loosely typed records and refused the bad
values it knew about. It is now an allow-list:

- Every record kind admission accepts has one schema in `NATIVE_EVENTS` or
  `INFORMATIONAL_EVENTS`, checked by one function, `_record_problem`. Each field
  is named with a predicate, the fields admission relies on are required, nested
  records (message, content blocks, rate-limit windows, hook answers) are checked
  the same way, and `_eq` compares type as well as value. A field the schema does
  not name is no verdict. The field sets are those the installed CLI wrote in
  real runs on Claude Code 2.1.346. A CLI release that adds a field makes B2
  refuse until the field is added with a test.
- What the schemas require, beyond the earlier rules: init reports no tools, no
  MCP servers, `apiKeySource` `none` (subscription login) and a permission mode
  of `default`, `auto` or `plan`; every assistant message is role `assistant`
  with an id and a stop reason of null or `end_turn`, and holds only text or
  thinking blocks; the result records one completed turn (`end_turn`,
  `completed`, no API error, `result_index` 0, `num_turns` 1, no queued turn, no
  safety stop, no denial).
- Order and agreement are checked after the schemas: init once and first, the
  result last except informational records, every hook finished, and the final
  assistant message's text equal to the result. A later message with no text
  leaves nothing to compare.
- One decoder, `_json`, refuses duplicate keys, `NaN`, `Infinity` and numbers
  that overflow to infinity (`1e400`); deep nesting is no verdict, not a crash.
  The report is serialised with `allow_nan=False` before its file exists.
- The checklist of a commandless reviewer must use exact ids and verdicts: desk
  items `PASS` or `N/A`, every execution item `N/A`, no `mutants`, evidence and
  reasons as real text.
- Records are framed on line feeds only. `str.splitlines` also breaks on U+2028,
  U+2029 and U+0085, which are legal inside a JSON string, and split one record
  in two. The report is written and closed in the private run folder and then
  published with a hard link, which refuses an existing destination. A failed
  write leaves nothing at the output path, and nothing there is ever replaced.

Verdict round 2 (codex, 14/12/2026) found the same two kinds a third time: a
record that omitted a value admission relied on was read as clean (queued turns,
safety stops, a PermissionRequest answer without its decision), and a field the
schema named but did not read (`_any` usage telemetry carrying tool requests).
It also found that the checklist was read item by item, so two answers for one
item were settled by list order. The design rule is now:

- Nothing is accepted unread. `_any` is gone. Usage, per-model usage and
  subagent telemetry have exact schemas in which every field is required, and
  the server tool, web search and subagent counters must be exactly `0`. Init
  inventories are typed, and skills and slash commands must be empty.
- A value that decides the outcome is required, never defaulted: the result must
  carry `queued_turn_count` and `safety_stops` (both `0`) and its usage records.
- The lane has no tools, so only session hooks are admitted (`SessionStart`,
  `UserPromptSubmit`, `Stop`). A tool or permission hook (`PreToolUse`,
  `PostToolUse`, `PostToolUseFailure`, `PermissionRequest` or any other event) is
  no verdict even when it succeeds. A hook's event and name are required and
  must match from start to response. Its JSON answer may only approve
  (`continue` true, `decision` `approve`) and carry context for its own event
  (`hookSpecificOutput.hookEventName` equal to the event). A permission decision
  key of any kind is refused as unknown.
- The checklist is read as a whole: each of the eight ids exactly once, before
  any verdict is read.

Discovery sweep 3 (codex, 14/12/2026, on f99c8f7e) found the same kinds one
level further in. Each is now closed as a class:

- Meaning of "empty" and "text". Only JSON whitespace is blank, in a stream line
  and in a hook stream; any other character is decoded and refused unless it is
  JSON. Text is visible text: at least one character that is not a separator, a
  control or a format character (a zero-width space is not evidence).
- Every required inventory and label is present and exact: init lists `skills`
  and `slash_commands` (both empty); each usage iteration is one `message`; each
  model entry is labelled `costBasis` `list` and `provider` `firstParty`, the
  values real subscription runs carry; both usage views list the same models,
  including the model of every assistant message. Elapsed times, costs and
  utilisation are never negative.
- Hooks: a hook id is used once per run; a hook's name is its event or
  `<event>:<matcher>`; a non-empty answer must approve or give context.
- Assistant records: each message is one contiguous run of records from one
  request. A message id never comes back after another, and nothing follows a
  record that ended its turn.
- The report rules run for PASS and FAIL alike before the verdict is read:
  schema 2, no `mutants` anywhere, a `reviewed_at` neither stale nor more than
  five minutes ahead of this clock, well-formed blocking findings (the fields
  `accept_verdict.py` requires), warnings only P2 or P3, and the checklist rules
  (a FAIL may record a FAIL on a desk item).
- The driver reads the captured stream as bytes, with no newline translation. It
  refuses an absent or relative evidence path, and an absent output folder, with
  a reason, not an exception. It publishes a copy of the reviewer's bytes, so
  the runner stamping the published report never changes the private record.

Controls: `tests/test_b2_review.py` replays the real stream from
`tests/fixtures/b2_real_stream_20261214.jsonl` (hook records and everything the
Stop hook caused removed; identifiers, usage and rate-limit numbers made
synthetic; thinking, the plugin log line and every narrative string in the
report (warnings, checklist evidence and reasons, attack-list answers) replaced
with short synthetic text). It keeps the event order and types, the report keys,
verdict, SHAs, coverage list and checklist ids and verdicts, and the code fence.
It is admitted once the report is bare JSON. The same stream as recorded (fenced) is refused, and each
rule above has a refusal test that failed on the head before it. 118 deliberate
weakenings of the driver, the citation check, the path owner and the recorder's path readers each import cleanly and turn a named test red. A live run with this
driver on a throwaway Codex-made commit admitted a real PASS; an earlier one
admitted a real FAIL.

Verdict round 3 (codex, on 42796d8f) failed with two findings, which used the
total of three failed rounds. Phill then ruled on the pass rule (15/12/2026,
"Yes, all four"): a finding is P1 only if a real Claude Code run started by the
driver, or the candidate repository's own content, could get a wrong verdict
admitted or release a change. A finding that needs a hand-built stream the CLI
never produces is P2. One further round under that rule is allowed. Both
findings were fixed anyway, each with a test that failed on 42796d8f:

- The run is one turn. Once any assistant record ends it, every later assistant
  record is refused, whatever its message id. Before, only a fragment of the
  same message was refused, so a second message after the end was admitted.
- Linking the report to the output name is the commit point. A failure to drop
  the private second name afterwards no longer returns "no verdict" while a
  PASS sits unstamped at the output; the lane returns the published report so
  the runner stamps and records it.

The live run on that head then exposed a third gap: a real review refused as
"reviewed_at is in the future". The reviewer has no clock, so it dated the
review from the local calendar day (15/12, AEST) as midnight UTC, 4 h 40 min
ahead. The driver now puts the run's start instant, in UTC from the machine
clock, into the run facts and tells the reviewer to copy it exactly; the
future-time refusal stays as the check.

The Claude discovery sweep on a7904c29 then found that the reviewer still
started in the candidate worktree, so the candidate's own committed
`.claude/settings.json` (model, environment, hooks whose additionalContext is
admitted), CLAUDE.md and AGENTS.md could steer the review of that same
candidate. Under the 15/12 rule that is the candidate's own content reaching a
verdict. This reverses the choice, carried from the first B2 source on
03/12/2026, that candidate hooks stay in scope: the reviewer has no tools, so no
tool hook can ever act as a control there, and only session hooks that add
context remain. `run()` now starts the CLI in an empty folder made for the run
outside any Git tree, refuses one inside a Git tree, removes it afterwards and
refuses the run if anything was left there; `admit()` refuses an init record
whose `cwd` is not that folder.

The live run from the empty folder then refused a real FAIL because its finding
had no reproduction and no fix: admission held findings to fields the driver
had never asked for, the same gap as the clock. The prompt now states the
finding fields, built from `accept_verdict.REQUIRED_FINDING_FIELDS` and
`REQUIRED_FINDING_ALTERNATIVES`, so the rule and the instruction have one
owner. A run that stops early also removes its empty review folder.

The ruled verdict round on bed535f0 failed twice on one kind: B2 admitted a real
FAIL that the shared recorder refuses (desk checklist items marked FAIL, and a
blocking finding cited under `quote` with no `quoted_line`). B2 had kept its own
copy of the recorder's rules, and the copy drifted. Phill approved the design
change on 15/12/2026 ("Yes, both"), which also confirms the empty-folder
reversal above. B2 now has no copy:

- Before publication, `run()` writes the private `report.json` and calls
  `accept_verdict.check` (the recorder's own decision) and
  `verify_reviewer_citations.unanchored` on it. Only a report both accept is
  linked to the output; otherwise the run is "no verdict" and nothing is
  published.
- `verify_reviewer_citations.py` holds its rule in `unanchored()`, which its
  own command line calls (output unchanged), and names the citation field in
  `QUOTED_FIELD`.
- B2's checklist check takes the desk vocabulary from the recorder's
  `CHECKLIST_VERDICTS`, and the prompt states the checklist vocabulary and the
  citation field from the same owners.

Replaying the real FAIL's own events through `run()` publishes it with the
bed535f0 driver and refuses it now.

The discovery sweep on 05a8bc23 then found two kinds of defect, both in code
older than this change, that let the candidate's own files get a wrong verdict
admitted:

- Paths read as text. A changed file named `:spec.py` was handed to
  `git ls-tree` as a pathspec, matched nothing, and went to review with no
  source copy and still passed. An unquoted header such as
  `diff --git a/new copy.py b/new copy.py` was split on spaces, so that
  file's added line was filed under `copy.py`.
- Lines split at more than LF. `str.splitlines` (and text-mode reading, for a
  lone CR) broke a removed line at U+2028, U+0085, VT, CR and others, so its
  tail counted as an added line.

Each kind now has one owner. B2 finds files with `_tree()` (NUL-delimited
`ls-tree -r --full-tree`, exact path, content by object id) and refuses a
changed path that is not a file or has no copy at either revision; the
NUL-delimited changed list must equal the paths `diff.patch` names. The
verifier reads a header exactly (a same-path header has a fixed length, and the
`---`/`+++` lines name each side in full), and `read_exact()` and `lf_lines()`
read strict UTF-8 and split on LF only, for B2 and the command line alike. A
diff that is not UTF-8 is refused. The command line's output on the three real
reports is unchanged.

The sweep on cc5441ca found the same kind a third time (UNI-3950-D7-01): the
citation checker trimmed the finding's `file`, so ` one.py` and `one.py` were one
file, and the shared recorder's `changed_files` and coverage keys trimmed paths
too. Phill approved the design change on 15/12/2026 ("Yes, fix it there"). Path
identity now has one owner, `repo_paths.py`: a repository path is the exact string
Git names, byte for byte, with no strip, normalisation, case folding or prefix
handling, and any difference is another (unknown) path. The citation checker's
`resolve`, the recorder's `changed_files` (now NUL-delimited) and
`check_review_coverage`, and B2's coverage check all call it. The checker's
allowances for an `a/`/`b/` prefix and a shortened path went with it. B2 also
writes the patch with `--text --no-textconv`, so a candidate's `* -diff`
attribute cannot turn it into a binary patch that no citation can anchor to.

PR 438 (merged 15/12/2026 as 74bedaab) carried two holes that two review bots found and
live probes confirmed. Phill approved fixing both ("Yes, fix both"):

- **A CLAUDE.md above the reviewer's folder.** The CLI loads every CLAUDE.md in the
  folders above its working folder, even with `--setting-sources project`. The empty
  folder sat in the shared system temp folder, and the candidate's own tests run as the
  same user before the lane starts, so they could write one there and steer the
  verdict. Live probe with the real CLI: a planted file returned its marker word, and
  the control returned NONE. The fix:
  - `reviewer_env()` sets `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` for the auth probe and the
    review. The docs say it prevents loading any CLAUDE.md memory files
    (code.claude.com/docs/en/env-vars).
  - The reviewer starts in `review/`, a 0700 folder inside a fresh 0700 parent this run
    made.
  - The run refuses with no verdict when any folder above that holds a CLAUDE.md,
    CLAUDE.local.md, AGENTS.md or .claude/CLAUDE.md.
  - The same live probe returned NONE with `reviewer_env()`.
- **A hidden submodule pointer change.** `ignore = all` in the candidate's own
  `.gitmodules`, or `diff.ignoreSubmodules` in Git config, removed a changed submodule
  pointer from B2's changed list, its patch and the recorder's changed set together.
  The change could then ship with nobody shown it. The fix:
  - `repo_paths.git_diff` is now the one owner of those `git diff` arguments, and it
    always passes `--ignore-submodules=none`.
  - B2's list and patch call it, and so do the recorder's `changed_files` and
    `has_content_delta`.
  - B2 then refuses the pointer as "not a file".
