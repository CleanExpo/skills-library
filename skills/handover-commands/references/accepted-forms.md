# Accepted forms for refused shapes (detail for rules/lessons.md)

Observed 11-12/11/2026. In every case the safeguard is right: use the accepted form, never reword and retry.

- K-B1: the release hook refuses multiline git or gh commands and `$(...)` around them, even inside a larger command. Put the commands in a script file and run the script.
- K-B2: `gh pr ...` with `--repo` is refused; run it from the target repo's folder. `cd <dir> && gh pr ready` is two segments and is refused. The session's working folder must be the PR's worktree: change the session directory, or run from a worktree session.
- K-B3: the autonomy-ladder gate rates `git merge` as L3 and refuses it even with the founder's relayed yes. The founder runs it himself: hand him one command checked by check_handover_cmd.py.
- K-B4: the secrets gate refuses a script that reads a session transcript `.jsonl`; to recover a subagent's full id, list the session's `tasks/` folder (`<full-id>.output` files). It also refuses a vendor tool name typed in a command or note text: carry that text in a file (UNI-3352 narrows this for note flags once merged).
- K-B5: removal (rm) inside a shell script blocks the whole Bash call. Keep it out of scripts and batches.
- K-C: instances #1017 and #1018 were already merged when acted on. Read `gh pr view <n> --json state,isDraft,headRefOid,mergeStateStatus` from the PR's folder first. After any approval from Phill, read the live state again before acting.
- K-E (UNI-3355): a review tool treated an unfinished review as PASS. Accept only reports whose checklist items are all in a final state.
- Accepted handover shape (K-A): `[ "$(hostname -s)" = Phills-MacBook-Pro ] && git -C /Users/phillmcgurk/<path> status`; the Mini is Phills-Mac-mini, user phill-mac.
