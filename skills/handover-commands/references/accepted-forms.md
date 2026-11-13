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
- r4 path judged by text shape (any word with a / was a path) -> refs refused; fix: path-ness by position + positive corpus references/good-commands.txt
- r5 option value classed by shape; `git diff --output=<file>` overwrote a file; `git show HEAD~1` and `gh pr view 990 --json fields` wrongly refused -> strategy change S3 below
- r6 `--render` refused the real MacBook worktree folder "/Volumes/MacBook SSD EXT/..." (path with spaces); fix inside S3: path slots render with shlex.quote and the checker accepts only that exact form (bare, or single-quoted with no quote, $, backtick or backslash inside), then applies the same home, no-.. and exists checks to the decoded path
S3 (third distinct strategy): byte-exact templates; parsing other programs' grammar retired. templates.json holds the allowed command forms with typed slots (strict regex each, in SLOT_RE). A step is accepted only if it equals one template once filled; there is no option or flag handling anywhere. Agents build commands with `--render`. A new form is a new template plus a corpus line, never a new refusal rule. Planted-fault test: widening a slot regex to .* lets a bad shape pass.
Grammar: `GUARD && STEP (&& STEP)*` on one line, runs of spaces folded; anything the templates do not decide is refused.

Observed 11-12/11/2026. In every case the safeguard is right: use the accepted form, never reword and retry.

- K-B1: the release hook refuses multiline git or gh commands and `$(...)` around them, even inside a larger command. Put the commands in a script file and run the script.
- K-B2: `gh pr ...` with `--repo` is refused; run it from the target repo's folder. `cd <dir> && gh pr ready` is two segments and is refused. The session's working folder must be the PR's worktree: change the session directory, or run from a worktree session.
- K-B3: the autonomy-ladder gate rates `git merge` as L3 and refuses it even with the founder's relayed yes. The founder runs it himself: hand him one command checked by check_handover_cmd.py.
- K-B4: the secrets gate refuses a script that reads a session transcript `.jsonl`; to recover a subagent's full id, list the session's `tasks/` folder (`<full-id>.output` files). It also refuses a vendor tool name typed in a command or note text: carry that text in a file (UNI-3352 narrows this for note flags once merged).
- K-B5: removal (rm) inside a shell script blocks the whole Bash call. Keep it out of scripts and batches.
- K-C: instances #1017 and #1018 were already merged when acted on. Read `gh pr view <n> --json state,isDraft,headRefOid,mergeStateStatus` from the PR's folder first. After any approval from Phill, read the live state again before acting.
- K-E (UNI-3355): a review tool treated an unfinished review as PASS. Accept only reports whose checklist items are all in a final state.
- Accepted handover shape (K-A): `[ "$(hostname -s)" = Phills-MacBook-Pro ] && git -C /Users/phillmcgurk/<path> status`; the Mini is Phills-Mac-mini, user phill-mac.
