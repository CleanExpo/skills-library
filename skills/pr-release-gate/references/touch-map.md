# Touch map: filling the readers-and-writers rows

The founder rule is "HARD RULE - map first" in `~/.claude/CLAUDE.md`. The enforced mechanism is
the `FAILURE-PATH INVENTORY` section of the review brief (`failure-path-inventory.md` beside this
file, from PR #208). This page covers only the tool that produces the inventory's readers-and-writers
rows, and the structural test that pins them.

**Why.** RA-8327 (12/11/2026) took five Codex rounds. Rounds 2, 3 and 4 each found another module
reading the same make-safe rows: the submit gate, the `applySeed` path, the stabilisation guard.
It passed once every reader was listed by grep, routed through one owner function, and pinned by a
structural test proven to fail on a planted reader.

## Build the rows before code

Name the data every way the code names it (model, table, relation, column, constant, status
string, prompt wording), then run:

```bash
python3 ~/.claude/skills/pr-release-gate/scripts/touch_map.py --repo <repo> \
  --out <scratch>/<ticket>-inventory.md <modelName> <relationName> <table_name> <STATUS_CONST>
```

It prints a `FAILURE-PATH INVENTORY` section: Exits and Races lines for you to fill, then one row
per tracked line naming a symbol, with an empty Decision column. It reads content from git's
object store (the blob each index entry names), never the working tree, so no symlink or
symlinked folder can bring in content from outside the repo. Stage your edits (`git add`) before
mapping them. Every tracked entry it does not read (symlink, submodule, oversized, binary) is
listed under the table with the reason. Exit 2 means no rows: an
empty map is not evidence, so try the other names the data goes by.

Decide every row: convert (name its test), leave (give the reason), or not-a-reader. Paste the
decided section into the review brief.

Shared files outside the repo count too. On 12/11/2026 two agents of one session both wrote
`scratchpad/pr-body.md`, and one agent's text went out as the body of another repo's PR
(RestoreAssist #2544). Before writing a scratch, handoff or status file, list who else reads or
writes that path, and prefix your own files with the ticket id (`uni3366-pr-body.md`).

## One owner, pinned by a structural test

When several modules judge the same rows, route them through one owner function and copy the
test in [structural-test-template.md](structural-test-template.md). Plant a reader in a scratch
copy, watch the test fail, restore it.

## Checks

```bash
python3 ~/.claude/skills/pr-release-gate/scripts/touch_map.py --self-test
python3 -m unittest ~/.claude/skills/pr-release-gate/tests/test_touch_map.py
```

The self-test plants readers, writers, a prompt, a config file, a test, a near-miss name, a
binary file, an oversized file, a symlink to a file outside the repo, a broken symlink, a
submodule entry, a tracked file whose folder is then swapped for a symlink, and an untracked file,
and fails on any missing or extra row or skip or any outside content. The unit tests run it
against mutants (working-tree reads, untracked files taken, no word boundary, no write guess,
prompts skipped, silent skip, symlinks or submodules dropped) and require each to fail.
