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
