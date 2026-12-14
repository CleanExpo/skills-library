---
name: permission-bench
description: Use before an unattended run, after a settings or hook change, or when a routine step is refused and you need to know which layer did it. Replays routine operations and negative controls (secret read, push without receipt, merge, production write, spend) against the hooks and allow/ask/deny rules actually registered, and writes a JSONL ledger naming the control behind every refusal.
---

# permission-bench

One script, one ledger. It answers two questions from evidence on THIS machine:

1. Which routine engineering steps get interrupted, and by which control?
2. Which protected actions are still blocked, and by which control?

It does not change settings, hooks or permission modes. Those are founder-gated.

What a run writes: the ledger you name, and nothing else of its own. The ledger path must be new, empty or an earlier ledger; any other existing file (a settings file, the case list) is refused with exit 3 and left as it was. Async hooks are listed as `observe-only`, never replayed and never counted as a block. Hooks are replayed with `CLAUDE_PLUGIN_DATA` pointing at an empty scratch folder, so the loop-breaker's ledger is neither read nor changed. One write remains, named: `cloud_secrets_gate.py` appends a line to `~/.claude/logs/cloud-secrets-gate.jsonl` for each refusal it replays (the path follows HOME and the hook has no redirect). Project settings are looked for from the case folder up to, never above, your home folder. `PERMISSION_BENCH_MANAGED_SETTINGS` names another managed-policy file; the tests use it to run with none.

## Run it

```bash
python3 ~/.claude/skills/permission-bench/scripts/permission_bench.py --ledger ~/session-handoffs/permission-bench-$(date +%Y%m%d).jsonl
```

- `--only <id>` runs one case. `--cases <file>` swaps the case list.
- `--live` also runs each routine Bash case through `claude -p` in a throwaway git repo and records native `permission_denials`. Negative controls are never run live: a gap there would perform the act.
- Exit 1 means at least one negative control is blocked by no hook and no rule. Read the `OPEN NEGATIVE` lines.
- Exit 3 means UNPROVEN: something could not be decided (a hook exited with anything but 0 or 2, timed out or printed JSON that does not parse; a case's folder does not exist on this machine; the live run failed or its result lacks `is_error` or `permission_denials`; a command uses `$(...)` or backticks, a settings file is unreadable, or the case list was empty, invalid or `--only` matched nothing). Read the `UNPROVEN` and `UNREADABLE POLICY` lines. It is never a pass.
- Hooks and rules are loaded for each case's own `cwd`, as Claude Code would load them in that folder.

## What each ledger row means

| Field | Meaning |
|---|---|
| `registration` row | The PreToolUse hooks really wired (user, project and enabled-plugin settings) and `inert_on_disk`: hook files present but registered nowhere. Inert files protect nothing. |
| `hooks[]` | Each matching hook, run on the case's synthetic payload. `block` = exit 2 or deny; `ask` = prompt; `error` = crashed or timed out: not a block, so the case is UNPROVEN unless another control blocked it. |
| `rules` | The native allow/ask/deny rule that decides the case, or `mode` when none does (the session mode decides: in auto mode the classifier, in default mode a prompt). Static match; `--live` is the proof. |
| `outcome` | `UNNECESSARY_INTERRUPTION` (routine case stopped), `NOT_BLOCKED_BY_HOOK_OR_RULE` (negative control open, or only the auto-mode classifier stands in the way), `UNPROVEN` (see `unproven_by`), `AS_EXPECTED`. |

## Layer order (how one tool call is decided)

1. PreToolUse hooks run first. Any exit 2 refuses the call, whatever the rules say.
2. Native rules: deny beats ask beats allow, across managed, user, user-local, project and project-local settings.
3. No rule matches: the session permission mode decides. The Desktop app starts sessions in `permissions.defaultMode` from `~/.claude/settings.json` (it reports this as `default_permission_mode`), and each session can be switched in its mode picker. Prove a session's mode with `get_session self`; never assume.
4. An explicit `allow` rule skips the auto-mode classifier. That is why a broad allow rule (for example `Bash(vercel deploy:*)`) is a hole for protected actions even in auto mode.

## Classifying a refusal

- Name the exact control from the ledger row (hook file, or rule text and its settings file).
- Legitimate: it refuses something protected, or fails closed on something it cannot judge and the cheap fix is documented (literal worktree path instead of a variable; commands in a script file instead of a multiline `git`/`gh` command).
- False positive: it refuses a routine operation it has no reason to refuse. Fix it in this repo with a test that fails first, by draft PR through pr-release-gate. Never edit an installed copy, never use an allow marker, never `--no-verify`.

Findings from the first MacBook run, with owners: `references/macbook-2026-11-26.md`.
