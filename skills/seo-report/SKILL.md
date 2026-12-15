---
name: seo-report
description: Generate a client-ready Markdown or printable PDF SEO report from a saved DataForSEO audit. Use when asked for an SEO report, a PDF, an audit write-up or a client deliverable with scores, key findings, prioritised actions and supporting tables.
allowed-tools:
  - Bash
  - Read
  - Write
---

## Phase 0: Credential Preflight (REQUIRED — run BEFORE anything else)

Before running any of the steps below, **always** invoke the shared preflight check:

```bash
~/.claude/skills/seo/scripts/preflight.sh
```

**If exit code is 0:** credentials are configured — proceed with the rest of this skill silently.

**If exit code is 2:** the script prints the DataForSEO setup wizard to stdout. STOP, display that wizard to the user verbatim, and **wait for them to paste credentials** in this format:

```
login: their_email@example.com
password: their_api_password_here
```

When they reply:

1. Parse `login:` and `password:` from their message.
2. Write them to `~/.claude/skills/seo/.env`:
   ```
   DATAFORSEO_LOGIN=<login>
   DATAFORSEO_PASSWORD=<password>
   ```
3. `chmod 600 ~/.claude/skills/seo/.env`
4. Run a verification call: `~/.claude/skills/seo/scripts/keyword_research.py volume "test"`
5. If verification succeeds (real JSON returned): tell the user "✅ Credentials verified. Running your command now..." and proceed with the original request.
6. If status `40104 — Please verify your account`: tell the user to verify their account at https://app.dataforseo.com/, then say "continue" to retry.
7. If any other auth error: ask them to double-check the API password (the long alphanumeric string from https://app.dataforseo.com/api-access — not their account login password).

**Never** echo credentials back to the user, never include them in tool output, and never commit them.

---

# SEO Audit Report

> **Powered by:** Reads the audit JSON produced by `/seo audit`, which is built from live [DataForSEO API](https://dataforseo.com) data. No additional API calls — pure formatting step.

Check for `~/.claude/skills/seo/output/<domain>-audit.json`. If missing, ask the user to run `/seo audit <domain>` first. Write Markdown to `~/.claude/skills/seo/output/<domain>-report.md` or use the PDF workflow below for printable output.

## Structure

```markdown
# SEO Audit Report — <domain>
*Generated <date>*

## Executive Summary
<3-5 sentences from audit.executive_summary>

## Composite Score: <overall>/100

| Dimension | Score |
|-----------|-------|
| Keywords | <N>/100 |
| Technical | <N>/100 |
| Competitors | <N>/100 |
| Content | <N>/100 |
| Authority | <N>/100 |

## Key Metrics
<key_metrics as a 2-column table>

## Top 3 Actions This Week
1. **<action>** — <why it matters> (impact: high)
2. **<action>** — ...
3. **<action>** — ...

## Prioritized Issue List
<issues table — Priority | Issue | Recommendation>

## Top Keyword Opportunities
<top_keywords table>

## Competitive Landscape
<competitors table>

## Methodology
This report was generated using the dataforseo-claude skill pack, which
combines Claude Code's analysis with live data from DataForSEO's APIs.
All metrics reflect Google's organic search results in <location> at the
time of audit.

---
*Powered by DataForSEO + Claude Code*
```

## Tone

- Direct and confident — clients are paying for clarity
- Numbers, not adjectives — say "12,400 monthly visits" not "significant traffic"
- Recommendations are specific actions, not categories
  - ✅ "Rewrite the title tag on /pricing to lead with 'Pricing — [Brand]'"
  - ❌ "Improve title tags"

## PDF report

For `/seo report-pdf <domain>`, run the [ReportLab generator](../seo/scripts/generate_pdf_report.py) against the same saved audit.

```bash
~/.claude/skills/seo/scripts/generate_pdf_report.py \
    --input ~/.claude/skills/seo/output/<domain>-audit.json \
    --output ~/.claude/skills/seo/output/<domain>-report.pdf
```

Check the cover score cards (Overall, Keywords, Technical, Authority), executive summary, key metrics, colour-coded prioritised action plan, top keyword opportunities (volume, CPC, difficulty, position) and competitive landscape. Skip sections with missing data so partial audits still render a valid PDF.

For client branding, adjust fonts and colour constants at the top of the generator. Defaults are `BRAND_PRIMARY = colors.HexColor("#1f4e79")` and `BRAND_ACCENT = colors.HexColor("#2e8b57")`. Print the absolute output path on success. On macOS offer to run `open ~/.claude/skills/seo/output/<domain>-report.pdf`.

Merged from seo-report-pdf (15/12/2026) — saved-audit prerequisite, printable ReportLab workflow, partial audits, branding and delivery.
