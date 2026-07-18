# Independent reviewer report

The independent reviewer writes this JSON itself after reviewing the exact two-dot diff and
test evidence. The implementing agent must not create or edit it.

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

`PASS` means zero unresolved P0-P2 findings. Warnings may be documented separately but cannot
contradict the verdict. Any changed HEAD or base invalidates the report.

