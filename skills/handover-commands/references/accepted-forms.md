# Accepted forms for refused shapes (detail for rules/lessons.md)

## What this check is not

The handover checker does not decide whether a command is safe. It checks that the command names its machine, uses absolute paths, and uses only a short list of programs and subcommands. Those allowed programs can still run code that comes from repository config, hooks, aliases or merge drivers. That is a named limit (L1), not a finding: do not keep testing for it, and do not add another refusal for it.

## Kind table for the handover checker and weekly review (UNI-3365 review rounds)

K1 "check trusts text shape over structure". Design change: accept one grammar, refuse everything else.
- r1a weekly review printed the raw rule field -> output allow-list (ids, known hook names, counts, 16-hex digest)
- r1b guard regex matched anywhere -> exact guard text first, joined by &&
- r1c tilde only at the start of a value -> ~ or $HOME anywhere in any word
- r2a newline treated as whitespace, so line 2 ran unguarded -> character allow-list, one line only
- r2b nested shell word (bash -c) opaque -> first-word allow-list in machines.json, flags -c -e -x --eval --exec refused
- r2c 8-hex digest ids could collide -> 16 hex
- r3 allowed program had code-running subcommands (filter-branch, submodule foreach, gh api, gh alias) -> program+subcommand allow-list (_allowed_commands); residual code execution through repo config/hooks = named limit L1
- r4 path judged by text shape (any word with a / was a path) -> real git refs like origin/main refused; fix: path-ness by position (machines.json _path_positions) + positive corpus references/good-commands.txt that must pass
Grammar: `GUARD && STEP (&& STEP)*`. Text outside the guard is limited to letters, digits, space and `_ . / - = : , + @ % ' " ~`. A shape the grammar does not decide is refused; do not add another refusal for the next shape, widen the allow-list only with a test.

Observed 11-12/11/2026. In every case the safeguard is right: use the accepted form, never reword and retry.

- K-B1: the release hook refuses multiline git or gh commands and `$(...)` around them, even inside a larger command. Put the commands in a script file and run the script.
- K-B2: `gh pr ...` with `--repo` is refused; run it from the target repo's folder. `cd <dir> && gh pr ready` is two segments and is refused. The session's working folder must be the PR's worktree: change the session directory, or run from a worktree session.
- K-B3: the autonomy-ladder gate rates `git merge` as L3 and refuses it even with the founder's relayed yes. The founder runs it himself: hand him one command checked by check_handover_cmd.py.
- K-B4: the secrets gate refuses a script that reads a session transcript `.jsonl`; to recover a subagent's full id, list the session's `tasks/` folder (`<full-id>.output` files). It also refuses a vendor tool name typed in a command or note text: carry that text in a file (UNI-3352 narrows this for note flags once merged).
- K-B5: removal (rm) inside a shell script blocks the whole Bash call. Keep it out of scripts and batches.
- K-C: instances #1017 and #1018 were already merged when acted on. Read `gh pr view <n> --json state,isDraft,headRefOid,mergeStateStatus` from the PR's folder first. After any approval from Phill, read the live state again before acting.
- K-E (UNI-3355): a review tool treated an unfinished review as PASS. Accept only reports whose checklist items are all in a final state.
- Accepted handover shape (K-A): `[ "$(hostname -s)" = Phills-MacBook-Pro ] && git -C /Users/phillmcgurk/<path> status`; the Mini is Phills-Mac-mini, user phill-mac.
