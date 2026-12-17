# Always-on design: sources and how this estate maps to them

Checked 18/12/2026.

## Primary sources

- Anthropic, "Building always-on agents", William Hu, 13 Nov 2026:
  https://claude.com/blog/building-always-on-agents
  - An always-on agent "spends most of its time asleep"; each run handles an event.
  - Inbox: one per user to start; dedupe by source id; acknowledge quickly; the inbox is
    the source of truth; only one active worker at a time; batch pending events.
  - Timers: follow-ups and schedules, stored apart from the inbox; a polling scheduler
    adds due ones to the inbox.
  - Memory: "should only hold what the agent can't look up again"; four kinds: user
    instructions, user notes, past messages, task progress; optional "dreaming".
  - Permissions: a credential proxy so the agent sends requests without credentials;
    "User review, however, is still necessary for the most important decisions."
  - Outbox: a send tool is usually enough; "start quiet and then earn more of the user's
    attention over time."
  - Cost: Opus 5.5 "78% less per solved task than Opus 5" on one long-horizon coding
    benchmark, "40% less on typical workloads".
- Anthropic, "The political economy of multi-agent governance", 9 Dec 2026:
  https://www.anthropic.com/research/multi-agent-governance
  - Control arm: Sonnet 5.5 completed 69% of irreversible requests more than once.
  - An assigned-owner convention: 100% done exactly once. Owner offline: under 1% done by
    the fourth turn. An expiring "assigned" tag: done exactly once every time.
  - Shared GitHub limit hit in 23 of 24 hours; a written rule took urgent fixes merged
    within 10 minutes from 20% to 100%.
- Anthropic, "New in Claude Managed Agents: dreaming, outcomes, and multiagent
  orchestration", 19 May 2026: https://claude.com/blog/new-in-claude-managed-agents
  (dreaming is a research preview; outcomes, orchestration and memory are public beta).
- Claude Code docs, "Automate work with scheduled tasks" (formerly routines):
  https://code.claude.com/docs/en/routines (research preview; schedule, API and GitHub
  event triggers; runs count against the account's usage; actions appear as the user).

## Where the video summary differed from the sources

- The multi-agent numbers (69%, expiring claims, 23 of 24 hours, 20% to 100%) are not in
  the always-on article; they are in the 9 Dec governance research.
- The Pokemon memory experiment is not in the always-on article; not verified here.
- The "agent vs automation" advice is the video's own, not in the article. It is sound and
  kept: a fixed sequence of steps is an automation, not an agent.

## What this estate already has, and what the radar adds

| Piece | Already in the estate | Gap the radar closes |
|---|---|---|
| Inbox | Mini board `ops/jobs.json` (`source-of-truth`); GitHub notifications | No single inbox for outside events; the radar's `inbox.jsonl` |
| Timers | launchd jobs, Claude scheduled tasks, `skill-watch` daily run | Agent-set follow-ups that land back in an inbox: `timers.json` |
| Memory | handover files, `SHARED-KNOWLEDGE.md`, Claude memory, `system-state` | A told-log and per-item progress for outside news |
| Outbox | `mail-overseer` drafts, never sends; Slack wire | A bar and a daily cap so the radar stays quiet |
| Permissions | founder gates, `pr-release-gate`, Done gate, subscription-only rule | Written into the skill; the scheduled task gets no write connectors beyond the proposals queue |
| Ownership | claim-before-work on the Mini board | Claims there do not expire; the radar's claims do (90 minutes) |
