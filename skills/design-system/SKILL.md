---
name: design-system
description: Design stack orchestrator for Pi-CEO. Routes UI work to the correct specialist skill (design-intelligence, ui-component-builder, impeccable, visual-qa). Start here for any design task. Use when starting any UI or design task in the Nexus (building or updating a component, asking whether something looks right, polishing, matching a brand or site, or checking visual regressions), so it can route to design-intelligence, ui-component-builder, impeccable or visual-qa and keep decisions grounded in DESIGN.md.
automation: manual
intents: design, feature, review
---

# Design System Skill

The entry point for all UI work in the Unite-Group Nexus. This skill does not build components directly — it routes to the correct specialist and ensures every design decision is grounded in `DESIGN.md`.

**The four-layer design stack:**

| Layer | Skill | When |
|-------|-------|------|
| 1. Context | `design-intelligence` | Start of any UI work — read/create DESIGN.md |
| 2. Build | `ui-component-builder` | Building or updating React components |
| 3. Audit | `impeccable` (installed skill) | Before marking any component done |
| 4. Verify | `visual-qa` | After build — screenshot + regression check |

**Audit dependency** — Check for [impeccable](../impeccable/SKILL.md) (pbakaus v3.9.1) at `~/.claude/skills/impeccable`. Install it before auditing if absent.

---

## Quick Routing Guide

**"Build me a [component]"**
→ `design-intelligence` (read DESIGN.md) → `ui-component-builder` (generate 3 variants) → `/impeccable audit` → `visual-qa` (screenshot matrix)

**"Does this look right?"**
→ `/impeccable critique` — UX + visual review, no edits

**"Make this better"**
→ `/impeccable polish` — targeted improvements, or `/impeccable bolder` for more presence

**"Match the look of [brand/site]"**
→ `design-intelligence` (reference brand archetypes, run `npx skillui`) → update DESIGN.md

**"Check for visual regressions"**
→ `visual-qa` — run screenshot matrix, diff against baselines

---

## Project Design Tokens (summary)

Defined in full at `Pi-Dev-Ops/DESIGN.md`. Key values for quick reference:

```
Canvas:    #09090b   Surface-1: #18181b   Surface-2: #27272a
Accent:    #f59e0b   (amber — only accent colour)
Text:      #fafafa (primary) · #a1a1aa (secondary) · #71717a (tertiary)
Border:    rgba(255,255,255,0.06) subtle · rgba(255,255,255,0.10) default
Font:      Geist (UI) + Geist Mono (data/code/IDs)
Status:    #22c55e success · #ef4444 error · #3b82f6 info · #f59e0b warning
```

---

## Stack Requirements

- `DESIGN.md` must exist in the project root before any UI work starts
- Run `npx impeccable detect src/` after every component build to catch anti-patterns
- Visual baselines must be generated on Linux (CI), not macOS — font hinting differs

---

## Full workflow for new pages, design sprints and system extensions

Follow all four layers for substantial work. Use the quick routes for targeted tasks and critique alone for read-only reviews. Skip this workflow for copy or icon swaps, one-off scripts and non-UI code.

### Context and brief

Spend five minutes with `design-intelligence` confirming tokens, fonts and motion in `DESIGN.md`. For a reference brand run `npx getdesign@latest add <brand>`. For a reference site run `npx skillui --url https://reference.example.com --mode ultra`.

| Reference | Visual cues |
|---|---|
| linear.app | #08090a canvas, #5e6ad2 accent, Berkeley Mono |
| vercel.com | #000 canvas, Geist, no decoration |
| raycast.com | Dark chrome, vibrant gradient accents |
| stripe.com | Purple gradient, weight 300, white |
| superhuman.com | Purple glow, keyboard first |
| Pi-CEO | Amber, zinc, Geist and terminal styling from the project tokens |

Before coding, set layout complexity, motion richness and information density from 1–10, in that order. Defaults are dashboard 3/4/7, landing page 6/6/3 and settings 2/2/5. Write the brief using this template.

```text
Component: [name]
Context: [where it lives in the product]
Dials: DESIGN_VARIANCE=[x] MOTION_INTENSITY=[y] VISUAL_DENSITY=[z]
States required: default, hover, active, loading, empty, error, disabled, focus
Data shape: [interface or mock data]
Reference: [brand archetype or URL]
DESIGN.md tokens: [specific tokens]
```

### Build and audit

1. With `ui-component-builder`, search 21st.dev Magic via `21st_magic_component_inspiration("[component description]")` before `21st_magic_component_builder("[brief]", variants=3)`. Select one variant.
2. Write `dashboard/components/[Name].tsx` with a named export and TypeScript props interface. Implement every brief state, skeletons on all async surfaces, keyboard tab order, visible focus and `aria-label` on icon buttons. Replace placeholder copy and data.
3. Use Tailwind tokens or CSS variables throughout, no hardcoded hex. Confirm or update `DESIGN.md` for new tokens. Animate only transform and opacity, never top, left, width or height. Wrap all animations in `prefers-reduced-motion` handling.
4. Run `/impeccable audit [component-name]` before proceeding. Fix P0 and P1 and clear P2 where possible. Save the report in the PR description or `.harness/design-audits/[name].md`. Run `npx impeccable detect src/components/[ComponentName].tsx`. Document the rationale for any marginal findings (at most two during review). Apply the stricter shipping limits below.

### Visual QA before every PR

Use `visual-qa` to capture four full-page sizes and dark mode. Adjust the URL to the surface under review.

```bash
for config in 375,812,mobile 768,1024,tablet 1280,800,desktop 1920,1080,wide; do
  npx playwright screenshot http://localhost:3000 "qa-${config##*,}.png" \
    --full-page --viewport-size "${config%,*}" --wait-for-timeout 1500
done
npx playwright screenshot http://localhost:3000 qa-dark.png \
  --full-page --viewport-size "1280,800" --color-scheme dark
```

For existing baselines run `npx playwright test tests/visual/ --project chromium-desktop`. Update baselines for intentional changes in Linux CI. Save a sixth image comparing the component with the Figma export or reference. Ask a vision model to list spacing and alignment differences, type size, weight and colour, colour deviations from tokens, missing states and proportional differences.

| Pre-PR check | Minimum to ship | Full workflow target |
|---|---|---|
| Audit Health Score | 16/20, no P0 or P1 | 18/20, no P0–P2 |
| Anti-patterns | At most one documented | Zero |
| States | 6/8 minimum for existing components | All eight required for new work |
| WCAG | AA | AA with AAA typography |
| Screenshot widths | 375 and 1280 | 375, 768, 1280 and 1920 |
| Regression images | Baseline exists | Light and dark baselines |

## What This Skill No Longer Does

The old `design-system` skill referenced `anthropic-skills:design-system-to-production-quick-start`
and generic shadcn/ui scaffolding. That is retired. The Nexus design stack is now:
- Token-first (DESIGN.md → Tailwind CSS variables)
- OKLCH colour evaluation (not HSL)
- Anti-pattern detection (impeccable v3.9.1 rule set)
- Visual regression CI (Playwright, always Linux)
- Brand archetype grounded (getdesign.md + 66 references)

Merged from ui-ux-pro-max (15/12/2026) — full brief, reference brands, component checks, audit thresholds, screenshot matrix and PR evidence.
