# Anthropic skill authoring rules — what the house standard adds from upstream

Source: Anthropic, "Skill authoring best practices" (Agent Skills docs,
https://docs.claude.com/en/docs/agents-and-tools/agent-skills/best-practices), adopted 05 Oct 2026.
Where this file and the house gates disagree, the stricter rule wins.

## Contents
- [Hard limits](#hard-limits)
- [Description](#description)
- [Progressive disclosure](#progressive-disclosure)
- [Degrees of freedom](#degrees-of-freedom)
- [Workflows and feedback loops](#workflows-and-feedback-loops)
- [Evaluations](#evaluations)
- [Scripts](#scripts)
- [Anti-patterns](#anti-patterns)
- [Machine check](#machine-check)

## Hard limits
- `name`: at most 64 characters; lowercase letters, numbers and hyphens only; no XML tags;
  must not contain the reserved words "anthropic" or "claude".
- `description`: non-empty, at most 1024 characters, no XML tags.
- `SKILL.md` body under 500 lines (the house cap of 200 is stricter and still applies to new skills).

## Description
- Third person always ("Processes Excel files…", never "I can…" or "You can…"). The description is
  injected into the system prompt; mixed point of view hurts discovery.
- State both **what** the skill does and **when** to use it, with the concrete triggers: user
  phrases, file types, situations. House form: one line of what, then a `Use when …` sentence.
- Discovery picks one skill from possibly 100+ by description alone, so be specific; vague
  descriptions ("Helps with documents") are never chosen.
- User-invoked skills (`disable-model-invocation: true`) are not discovered by the model; a one-line
  human summary is enough.

## Progressive disclosure
- `SKILL.md` is the table of contents; detail lives in reference files loaded only when needed.
- Keep references **one level deep**: every reference file is linked directly from `SKILL.md`.
  Claude may only preview (`head`) a file reached through another reference and miss content.
- Any reference file over 100 lines starts with a `## Contents` list so a partial read still
  shows its scope.
- Name files for their content (`references/finance.md`, not `doc2.md`); use forward slashes.
- Organise by domain when a skill spans several (one file per domain), so a task loads only one.

## Degrees of freedom
Match specificity to fragility: prose for open judgement tasks, a template or pseudocode where a
preferred pattern exists, an exact script with "do not modify" where consistency is critical.

## Workflows and feedback loops
- Break complex tasks into numbered steps; for long ones give a copyable checklist the agent ticks.
- Build in a validate → fix → repeat loop (run the validator, fix, re-run until it passes).
- For destructive or batch work: plan file → validate the plan → execute → verify.

## Evaluations
- Write evaluations **before** extensive documentation: run the task without the skill, record
  the failures, write at least three scenarios that test them, then write the minimum
  instructions that pass.
- House location: `evals/evals.json` inside the skill folder, a JSON list of
  `{"skills": [...], "query": "...", "files": [...], "expected_behavior": ["..."]}`.
- Test with every model tier the skill will run on (Haiku, Sonnet, Opus): what is enough for
  Opus may be too thin for Haiku.
- Iterate with two agents: one refines the skill, a fresh one uses it on real tasks; watch which
  files it reads, what it skips and where it goes off course.

## Scripts
- Scripts solve the problem instead of punting errors back to the agent; handle missing files and
  bad input with a clear message.
- No unexplained constants: every timeout or limit says why.
- Say whether the agent should **run** a script or **read** it as reference.
- List required packages; do not assume they are installed. Use fully qualified MCP tool names
  (`ServerName:tool_name`).

## Anti-patterns
- Time-sensitive instructions ("before August use the old API"); move old patterns to a
  collapsed "Old patterns" section instead.
- Inconsistent terms for one thing; pick one and use it everywhere.
- Offering several equivalent options; give one default with one escape hatch.
- Explaining what the model already knows; every paragraph must justify its token cost.
- Windows-style paths.

## Machine check
`python3 scripts/check-skill-best-practices.py` (run in CI by estate-checks.yml) parses each
SKILL.md's frontmatter with a YAML parser and reports: frontmatter that does not parse, no-description, description-too-long,
xml-in-description, not-third-person, no-when-to-use (model-invoked only), reserved-word-name,
body-over-500, nested-reference and long-ref-no-toc. Vendored skills are fixed upstream in
Pi-Dev-Ops and re-vendored; external third-party skills are left as their upstream ships them.
