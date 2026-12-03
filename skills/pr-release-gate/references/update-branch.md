# A receipted PR shown BEHIND main

When a repository requires branches to be up to date, a green, receipted PR can show
`mergeStateStatus` BEHIND. Bring it up to date in two steps, never by a local merge and push.

1. From the worktree, run `gh pr update-branch <n>`. The hook allows it only as one plain
   command in merge mode (no `--rebase`, no `--repo`, nothing chained), and only when local
   HEAD holds a valid receipt and the PR head is that receipted head, or GitHub's merges of
   main on top of it (the chain rule below; `git fetch origin` first so the clone has them).
2. When GitHub's checks on the new merge commit have finished and are green, run
   `pr_release_gate.py resign-after-update --repo-path <worktree>`.

`resign-after-update` fast-forwards the worktree and re-signs the receipt for the merge
commit only when all of these hold:

- the chain rule: walking first parents from the new head back to the receipted head, every
  commit is a two-parent merge whose second parent is on main, and the walk ends on the
  receipted head. Each merge's tree must also be exactly git's clean merge of its two
  parents (`git merge-tree --write-tree`, git 2.38+), because `patch-id` ignores line numbers
  and cannot see a merge that moves the reviewed edit; a conflicted merge refuses too.
  One merge is a single update. Several are the same update repeated
  because main moved again before a re-sign was possible (for example a red main and then
  its fix; CARSI #1254, #1255, #1257, #1258, #1260 and #1261 on 23/11/2026). A commit of the
  branch's own, or a merge of any branch but main, anywhere in the chain refuses;
- the PR's diff against main has the same `git patch-id --verbatim` as the reviewed diff
  (`--verbatim`, because the default patch-id ignores whitespace);
- every GitHub check on the new head passed.

It then publishes the receipt status as `publish` does.

Anything else refuses with nothing changed, and needs a fresh independent review and `issue`.
That covers a conflict resolution, main touching the PR's lines or their context, and red or
unfinished checks.

The carried receipt keeps the original review and mirror report. `verify` re-derives the
patch-id and ancestry on every call, so a carried receipt cannot outlive a content change.
GitHub's "Update branch" button does the same merge, so step 2 also follows a click.

Tests: `tests/test_update_branch.py`.

# No receipt, and behind a repair on main: take-main

`issue` tests the branch on its own before it tests it merged with main. A branch that is
missing a repair main already holds is refused there, and with no receipt neither a push nor
`gh pr update-branch` is available (RestoreAssist#2758, 3/12/2026, UNI-3749). On the founder's
ruling of that day, one command is the agent route. A typed `git merge` stays reserved
(lesson K-B3).

From inside the pull request's own worktree:

```bash
python3 ~/.claude/skills/pr-release-gate/scripts/pr_release_gate.py take-main --repo-path .
```

It makes one merge commit (first parent your head, second parent GitHub's main, tree equal to
git's own clean merge) under the worktree's git identity, and fast-forwards your branch to it.
It pushes nothing. **No receipt or review covers the new head**: write it on your card, then run
the whole of `issue` with a fresh independent review, push and publish.

It refuses, changing no branch and no file (exit 2), unless all of these hold:

- run from inside the named worktree; not exempt; no redirecting `GIT_*` or `GH_*` variable;
- the branch and its upstream are not main, master or sandbox, HEAD is not detached, the tree
  is clean, and no receipt names HEAD (a receipted head uses `update-branch` above);
- the branch name was never used by a closed or merged PR;
- GitHub reports exactly one open PR for the branch: base main, base and head repository both
  origin, opened by the logged-in account, and its head is in your branch (unpushed commits of
  your own are fine);
- main merges with no conflict, is the main GitHub reports, and is not already in the branch.

Exit 3, `TAKE-MAIN INCOMPLETE`, means the move started and did not end as intended. Read the
report. **Do not commit files it lists**: they may be main's, half written. Nothing is reset
for you; the report names the commands.

Limits, stated so nobody assumes otherwise:

- A `git switch` typed in the instant before the move is detected afterwards, not prevented.
- A process killed between the move and the ledger line leaves only the line printed before the
  move, with its `git reset --keep` undo (good while the commit is unpushed).
- Every lane shares one GitHub login, so "your own PR" cannot tell lanes apart. The worktree you
  run it from is the boundary.
- The commit looks like GitHub's update-branch merge. If one is pushed without a receipt, a
  clone holding a receipt for its first parent can carry to it under the `resign-after-update`
  rules above, and only those.
- The commit is not signed, so a repository that requires signed commits would refuse the push.

A refusal from the command, or from Claude Code's own permission check, goes on the lane's card
with its exact words. Do not reshape the command to get past a permission check; a permission
rule is the founder's to add. The command is unproven on a real branch until one
`PR_RELEASE_GATE_TOOK_MAIN` line has been followed by an `issue` receipt for that head.

Tests: `tests/test_behind_main_receipt.py`.
