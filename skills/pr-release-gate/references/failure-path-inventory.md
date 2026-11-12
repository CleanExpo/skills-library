# Failure-path inventory and accepted command forms

Detail for the "Before the first review" section of `SKILL.md`.

## Why

Review rounds kept finding new variants of a defect already fixed once: another exit path, timing
race, or other reader or writer of the same data. The builder fixed only the case the reviewer named.

## The inventory

Before the first review the builder writes a section headed `FAILURE-PATH INVENTORY` in the
review brief. It lists, each with the test that covers it:

- every exit of the changed code (return, raise, timeout, kill, early stop);
- every async or timing race, and for each async read, every await in it, not only the first;
- every reader and every writer of the affected data.

The reviewer is told to check the list is complete and to name each missing row as a finding.
`independent_review.py` refuses a brief without the section (at least 3 non-empty lines before
the next ALL-CAPS heading): it prints the rule, exits 3 and runs no lane. A docs-only change may use
one line: `FAILURE-PATH INVENTORY: not applicable - <reason>` (the reason must not be empty).

If a review finds the same KIND of defect twice, the inventory missed a class. Stop patching
instances; change the design so the class cannot occur (see the repeated-finding rule).

## Command forms the release hooks accept

| Step | Accepted form |
|---|---|
| push | `git -C <worktree> push -u origin <branch>`: one command, nothing chained |
| pr | run `gh pr create` with the shell already in the PR worktree, never `--repo`, and only after GitHub checks on the pushed head have finished |
| substitution | no `$(...)` around git or gh |
| files | no heredoc or inline script containing git words; write files with the editor tools |
| results | never capture raw `donectl` or receipt output whole and read it back; read per-criterion logs and named fields |
