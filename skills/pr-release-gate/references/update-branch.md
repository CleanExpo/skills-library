# A receipted PR shown BEHIND main

When a repository requires branches to be up to date, a green, receipted PR can show
`mergeStateStatus` BEHIND. Bring it up to date in two steps, never by a local merge and push.

1. From the worktree, run `gh pr update-branch <n>`. The hook allows it only as one plain
   command in merge mode (no `--rebase`, no `--repo`, nothing chained), and only when local
   HEAD holds a valid receipt and is the PR head.
2. When GitHub's checks on the new merge commit have finished and are green, run
   `pr_release_gate.py resign-after-update --repo-path <worktree>`.

`resign-after-update` fast-forwards the worktree and re-signs the receipt for the merge
commit only when all of these hold:

- the commit is GitHub's two-parent merge of main into the receipted head;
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
