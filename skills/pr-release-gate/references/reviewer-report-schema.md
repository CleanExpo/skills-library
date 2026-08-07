# Independent reviewer report

The independent reviewer writes this JSON itself after reviewing the exact two-dot diff and
test evidence. The implementing agent must not create or edit it.

## Check the citations before you act on the findings

```bash
python3 ~/.claude/skills/pr-release-gate/scripts/verify_reviewer_citations.py <report.json> <diff.txt>
# exit 0 = every blocking finding anchors to a real line; exit 2 = at least one does not
```

A blocking finding must quote a line that exists in the diff **under the file it names**, and
the verifier indexes the **post-image only** (`+` and context lines).

This is not defensive paranoia — it is measured. Over eight rounds on one CARSI branch
(2026-08-07) the fallback reviewer produced: a P0 that quoted a real import line but
attributed it to the **wrong file**; a P0 that quoted a `-` line and reported the branch's own
**fix** as the defect; and two findings naming patterns with **zero occurrences** in the
repository. Each is caught mechanically here, without argument. Findings that fail the check
are discarded unread, so a fabricated citation cannot block a release — and, just as
importantly, cannot be talked past either.

The verifier says nothing about whether a PASS is trustworthy. In the same eight rounds two
PASSes were returned over heads that each contained a licence-critical guard bypass. Absence
of anchored findings is not evidence of absence — for a guard or allow-list, plant the bad
string and run it rather than reading the regex.

```json
{
  "schema": 1,
  "implementation_agent": "claude",
  "reviewer_agent": "codex",
  "reviewer_session_id": "independent-session-id",
  "base_sha": "40-character SHA",
  "head_sha": "40-character SHA",
  "verdict": "PASS",
  "blocking_findings": [],
  "reviewed_dimensions": [
    "architecture",
    "correctness",
    "security",
    "tests",
    "error-handling",
    "duplication",
    "conventions"
  ],
  "reviewed_at": "ISO-8601 timestamp"
}
```

`PASS` means zero unresolved P0/P1 findings. P2 findings do not block (founder stopping
rule, 03/08/2026): record them as documented warnings outside `blocking_findings`, each
with a tracked-ticket reference — they may not contradict the verdict. `blocking_findings`
is reserved for P0/P1. Any changed HEAD or base invalidates the report.
