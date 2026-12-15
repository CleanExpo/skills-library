---
name: seo-page-fix
description: On-Page SEO audit + concrete fix list for a single URL. Closes the data-rich, implementation-poor gap our DataForSEO suite leaves — produces an itemised "fix this, then this, then this" PDF a client can hand to a developer (or the swarm can execute autonomously on a Unite-Group-managed site). Use when the user says "analyze this page", "check page SEO", "page audit", "fix this page", "on-page SEO for {url}", requests a single-URL review or needs the first audit for a new client engagement.
---

# On-Page SEO Page-Fix

The Synthex flagship deliverable. Every other SEO skill in the stack is data-out — this one is fix-out: a developer (or the swarm) can read the output top-to-bottom and ship the changes in one PR.

## When to invoke

- "audit this page", "analyse this page" or "check page SEO" with a URL
- "fix the SEO on {url}"
- "on-page audit for {brand}"
- First deliverable after a new client kickoff (`client-portal-provision` complete)

## What it does

Start with a single URL. The target query is optional.
- **URL only** — Run the page audit and issue the scored fix list. Mark keyword placement, density, variants and competitor comparisons as N/A. Exclude them from scoring. Use page-type minimums for length. Go straight from the signal audit to the fix list.
- **URL and target query** — Also check the supplied keyword and compare the page with its top three competitors.

1. **Crawl the URL** via DataForSEO On-Page (or fall back to direct fetch + parse).
2. **Audit the 18 critical on-page signals** in priority order:
   - Title tag (unique, 50-60 characters required, primary keyword in first 30 chars, brand suffix)
   - H1 (single, matches title intent, contains primary keyword)
   - Meta description (150-160 characters required, compelling CTA, primary keyword, no duplication)
   - URL slug (short, descriptive, no parameters, lowercase, hyphens, keyword-first, ≤ 5 segments)
   - Canonical tag (self-referential unless intentional)
   - Heading hierarchy (descriptive H2-H6, logical order, no skipped levels)
   - Word count (meet page-type minimums and, with a query, the competitors' median capped at 2,000 unless the query is long-form)
   - Internal links (≥ 3, relevant, descriptive anchors, no orphans, NOT "click here")
   - Outbound authority links (reasonable count, ≥ 1 to .gov / .edu / a Wikipedia-tier authority)
   - Image alt text (every image, descriptive, keyword where natural)
   - Schema markup (detect all types, prefer JSON-LD, validate required properties and flag gaps such as LocalBusiness or Service)
   - Open Graph tags (og:title, og:description, og:image, og:url)
   - Twitter Card (twitter:card set to summary_large_image, twitter:title, twitter:description)
   - LCP / CLS / INP (Web Vitals — flag if poor)
   - Mobile viewport meta + responsive breakpoints
   - HTTPS + canonical https
   - Robots meta (index, follow unless intentional)
   - Hreflang (verify correct implementation for multi-locale sites)
3. **With a target query only**, compare against the top 3 ranking pages — surface gaps (their word count, their schema, their internal-link depth).
4. **Emit a fix list:**
   - `~/2nd Brain/2nd Brain/Wiki/seo-page-fix-{slug}-{YYYY-MM-DD}.md`
   - One Linear issue per P0 / P1 fix
   - PDF (Gun Metal + Candy Red brand tokens) if `--pdf` requested
   - Optional: `.harness/seo-page-fixes/{slug}.diff` — actual file diff the swarm can apply

## Detail behind the 18 signals

- **Content quality** — Check [page-type minimums](../seo/references/quality-gates.md) and compare competitor length when a query is supplied. Record Flesch Reading Ease and grade level. With a target query, require natural keyword use at 1-3% density and check semantic variants. Check author bio, credentials, first-hand experience, publication and update dates.
- **Images** — Flag files above 200 KB as warnings and above 500 KB as critical. Prefer WebP or AVIF to JPEG or PNG. Require width and height for layout stability and `loading="lazy"` below the fold.
- **Core Web Vitals** — HTML alone only suggests risks. Check oversized heroes and render-blocking resources for LCP, heavy scripts missing async/defer for INP, missing dimensions and injected content for CLS. Distinguish these from measured results.
- **Schema** — Never recommend HowTo (deprecated) or FAQ markup (restricted to government and health). Supply ready-to-use JSON-LD for eligible opportunities.

## Steps

```
1. Fetch the URL via DataForSEO On-Page (caches the parsed DOM + headers).
2. Parse the 18 signals into a structured audit JSON.
3. If a target query is supplied, pull its three top-ranking pages (seo-rankings skill).
4. If step 3 ran, compare their median with the audited page.
5. Sort fixes by impact × ease (P0 = high impact, low effort).
6. Render Markdown audit + optional PDF.
7. File Linear issues per P0/P1.
8. If the target URL is on a Unite-Group-managed Next.js site, write a `.diff` the swarm's PR-triggered Proof Video pipeline can pick up.
```

## Constraints

- **Never** invent client copy. Suggest edits with rationale; let `marketing-copywriter` produce final words.
- **Never** silently change canonical, robots, or hreflang — those carry ranking weight; surface them as decisions.
- AU-specific: schema `LocalBusiness` MUST include AU postcode + suburb when applicable.
- Respect `[[design-preferences]]` — no Lucide icons in the PDF; Gun Metal + Candy Red only.
- Respect `[[no-slack]]` — never recommend Slack-based collaboration in fix steps.
- Skip social-media schema unless the page IS a social-share target.

## Output

Start the report with a page score card. Use a ten-cell bar for each dimension.

```text
Overall Score: XX/100
On-Page SEO:     XX/100  ████████░░
Content Quality: XX/100  ██████████
Technical:       XX/100  ███████░░░
Schema:          XX/100  █████░░░░░
Images:          XX/100  ████████░░
```

Group **Issues Found** by severity (Critical → High → Medium → Low). Follow with **Recommendations** in fix order, each with its expected impact, then **Schema Suggestions** with the snippets. End with one explicit recommendation per `[[always-recommend]]`.

## Related

- Companion: `[[seo-gbp-audit]]` (Prompt #2 — local map-pack lever)
- Companion: `[[seo-gbp-posting]]` (Prompt #7 — recurring posting plan)
- Underlying: existing `seo` skill pack (DataForSEO On-Page, SERP, Backlinks)
- Source: `[[research-22-claude-seo-prompts-2026-05-14]]` Prompt #14 (highest-leverage prompt of the 22)

Merged from seo-page (15/12/2026) — page targets, content, image and Web Vitals checks, schema limits and scored report.
