# Blessed skills — production-signed register

Skills that have passed a fresh blessing gate (self-scan clean + validators fire +
catalogue lint green) and are cleared for production use. The hash locks the blessed
content; recompute with:
`find <skill> -type f \( -name "*.md" -o -name "*.py" \) -exec sha256sum {} \; | sort | sha256sum`
A hash mismatch means the skill changed since blessing — re-run the gate before trusting it.

| Skill | Blessed (UTC) | Content hash | Gate evidence |
|---|---|---|---|
| pantheon | 2026-07-06T11:36Z | `6384d1d32a7dbd08671c8a56606a565f7f92034f1d172e2d592d1c922369135f` | scan PASS, card-validator refuses uncited, live demo-VERDICT |
| forge | 2026-07-06T11:36Z | `bedd9bf146a92aca316c52c856fd47a89a09c44612f6a309ddffc2415023d2c3` | scan PASS (self + 3 fixtures blocked), eval-first demo green |

Run-stamped gate artifacts: `in-progress/pantheon-forge-build/evidence/BLESS-*.json`.
Full build record: brain-1 `Specs/pantheon-forge/`.
