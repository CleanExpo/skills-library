---
name: frontier-radar
description: Always-on radar for model and tool releases (Anthropic, OpenAI, Google/Gemini/DeepMind, DeepSeek, open weights, the estate's tools). Each run collects what is new from primary sources, scores how it would improve RestoreAssist, Colosseum, CARSI, Synthex, Pi-Dev-Ops or Lucas, files proposals, and messages Phill only when something clears the bar. Use for the scheduled radar run, a check of new model drops, or Phill's reply to a radar digest.
updated: 2026-12-18
---

# frontier-radar

Phill's words (18/12/2026): the system must know how fast things are changing, find the
releases worth using, and work out how to use them, "without me being the bottleneck". He
describes the goal once; for the first week he reviews and corrects; then the radar runs on
the same trajectory by itself.

The design follows Anthropic's "Building always-on agents" (13 Nov 2026) and its
multi-agent governance research (9 Dec 2026). Sources and the mapping to this estate are
in `references/always-on-design.md`.

## The five pieces, as this skill uses them

| Piece | Here |
|---|---|
| Event inbox | `inbox.jsonl`. Every lane and every timer writes there; one run drains it in a batch. Duplicate keys are dropped on the way in. |
| Timers | `timers.json`. Follow-ups the radar sets for itself ("re-check when the API leaves beta") and schedules. `timers-due` moves due ones into the inbox, so nothing starts twice. The schedule itself is a Claude scheduled task (cloud) or the Mini's launchd. |
| Memory | Four kinds, only what can't be looked up again: `SKILL.md` + `sources.json` (instructions), `learned.md` (Phill's corrections, written only from his replies), `told.jsonl` (what he has already been told), `items/<key>.json` (progress per item). Pointers, never copies of vendor pages. |
| Outbox | Every run ends one of three ways: one digest, nothing worth sending, or a question. `outbox` decides; the default bar is 70 and at most one digest a day. Start quiet; earn attention. |
| Permissions | Read the web; write only the state folder and proposals. Never install, buy, upgrade, merge, change settings, or call an API-key lane. Adoption is a proposal Phill approves, built later through `spm` and `pr-release-gate`. |

## One run

State: `$FRONTIER_RADAR_HOME` (default `~/.claude/state/frontier-radar`). In a cloud
scheduled task the container is fresh each time, so the state folder must be a checkout of
the private state store named in the task prompt, committed at the end of the run.

```
R="python3 ~/.claude/skills/frontier-radar/scripts/radar_state.py"
RUN="radar-$(date -u +%Y%m%dT%H%MZ)"
$R init                      # idempotent
$R timers-due                # due follow-ups and schedules -> inbox
```

1. **Collect.** For each lane in `references/sources.json`, read its pages with WebFetch
   (WebSearch only to find the vendor's own page). For each item newer than the last run,
   `$R enqueue --source <lane> --key <lane>:<slug> --title ... --url <vendor url> --date ...`.
   A lane that fails is written into the run note as "could not check: <lane>, <reason>".
   **Done when:** every lane is either read or listed as could-not-check.
2. **Drain.** `$R drain` returns only unseen items, in one batch.
3. **Claim, verify, score.** Per item: `$R claim --key K --run $RUN` (90-minute claim; a
   claim from a dead run expires and another run takes over). Read the primary page. Score
   0-100 with `references/scoring.md`. Write it with `$R item ...`. A score of 60+ needs
   the verified vendor URL. Then `$R release`.
   **Done when:** every fresh item has a score or is released with a reason.
4. **Propose.** Items at 70+ become proposals: one entry each in the proposals queue named
   in the task prompt (a Linear issue in the agreed team, or `proposals/` in the state
   store). Each says what changed, the system it helps, the concrete use, effort S/M/L,
   cost to the client or to Phill, and the source link. Items that need a recheck get a
   timer (`$R timer-add`).
5. **Outbox.** `$R outbox --bar 70 --max 5 --quiet-days 1`. If `send` is true, send ONE
   message (format below), then `$R mark-told` each item. If false, send nothing.
   `$R run-log --run $RUN --outcome sent|quiet|asked|failed`.
6. **Learn.** When Phill replies, record it in his words:
   `$R feedback --key K --reply yes|no|more|less --note "<his words>"`. Read `learned.md`
   at the start of every run; it changes the scoring, never the hard rules.

## The digest (the only message)

Plain English, five items at most, each two lines:

> **[system] What changed** (vendor, date). How we'd use it: one sentence. Effort S/M/L. Link.

End with: "Reply yes, no, more like this, or less like this." Never send a digest of
things already told, a "nothing new" message, or a long report. A weekly deep-dive (the
second schedule) writes the trend file and goes through the same outbox bar.

## Rules that do not bend

1. Primary sources only for a score of 60+. A news story is a lead, never the evidence.
2. A lane that could not be read is reported, never shown as quiet.
3. Subscription accounts only; no API-key lanes (estate rule). Typed decision models
   (e.g. TypeSafe Jev) only under the standing Jev exception and its caps.
4. No spend, installs, upgrades, merges, settings, production or messages to anyone but
   Phill. A proposal to adopt something is built later through `spm`.
5. One run at a time owns an item (expiring claims). Shared rate limits: at most 12 page
   fetches per lane per run, and back off a lane for 24 hours after a refusal.
6. `learned.md` is written only from Phill's replies.

## Tests

`python3 skills/frontier-radar/tests/test_radar_state.py` and
`python3 skills/frontier-radar/scripts/radar_state.py selftest`. Each guard has a test that
was made to fail by sabotaging it.

## Related

- `daily-intel-brief`: broad raw signal (GitHub, X, YouTube) for a morning read. The radar
  is narrower: vendor primary sources, scored against our systems, quiet unless it matters.
- `skill-watch`: watches what we already installed and each Claude Code release. The radar
  watches what we have not adopted yet.
- `deep-loop`: one-topic depth when a proposal needs research before Phill decides.
