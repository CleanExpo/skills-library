# explore — what was measured

Measured on the Mac Mini, Claude Code 2.1.322, 17/11/2026, Claude Max login (no API key),
lead model `claude-opus-5-5`. Tracked as UNI-3449.

## Method

Each probe is a fresh headless session (`claude -p ... --output-format stream-json --verbose`)
in a small folder holding three Python files. The lead is told to call the Agent tool once
with `subagent_type: "Explore"` and the question "which file defines `compute_widget_total`".
The model is read from the `model` field of the subagent's own messages in the transcript,
never from what a model says about itself. "Scout context" is the subagent's input tokens
(new, cache-written and cache-read) summed over its turns.

Script: [`../scripts/probe_explore_model.py`](../scripts/probe_explore_model.py).

## Results

| Probe | Agent file in the folder | Explore ran on | Scout context (tokens) | Right answer |
|---|---|---|---|---|
| base | none (built-in Explore) | claude-opus-5-5 | 85,189 | yes |
| lower | `name: explore` (lower case), `model: haiku` | claude-opus-5-5 | 85,189 | yes |
| upper | `name: Explore`, `model: haiku`, four tools | claude-haiku-5-5 | 45,980 | yes |
| wide | `name: Explore`, `model: haiku`, `disallowedTools` list, `omitClaudeMd` | claude-haiku-5-5 | 86,695 | yes |
| final | the shipped `agents/Explore.md` | claude-haiku-5-5 | 20,049 | yes |
| plan skill | `upper` folder, `/plan` (forks with `agent: Explore`, `model: opus`) | claude-opus-5-5 | 48,000 | n/a |

What the rows show:

- **The name is case-sensitive.** `explore` did not replace the built-in; `Explore` did.
- **The tool list is the largest token lever.** Blocking a few tools (`disallowedTools`) left
  every connected tool's description in the scout's context, about 87,000 tokens. Naming six
  tools (`tools:`) with `omitClaudeMd: true` brought it to about 20,000.
- **A skill's own `model:` wins.** The `plan` skill, which then forked into Explore with
  `model: opus`, still ran on Opus. It would still have been given the scout's prompt and
  tools, so in the same change `plan` and `review` were moved to the `planner` and `reviewer`
  agents with `model: opus`. Those two forks were not probed after the move.

## Limits of this evidence

- One question, one machine, one run per row. Token counts vary a little between runs.
- The probes used a project-level agent file (`.claude/agents/`). The shipped file is
  user-level (`~/.claude/agents/`); Claude Code documents that both replace the built-in
  (https://code.claude.com/docs/en/sub-agents), but the user-level install was not probed
  before merge. Run the script on each machine after the pull to confirm.
- Answer quality on hard scouting was not compared. The skill's rule that a scout's report is
  a lead to reopen at the source exists because of this.
- The shipped tool list has no connected-service (MCP) tools, so a scout cannot search the
  2nd Brain or Linear. The lead does those lookups, or names a different agent.
