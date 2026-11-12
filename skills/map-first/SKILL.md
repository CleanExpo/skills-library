---
name: map-first
description: Builds a touch map of every reader and writer of shared data or a shared rule before any code changes, so review rounds check a complete list instead of finding one more reader each round. Use before changing a table, field, status, list, config key or gate that more than one module touches, before the first review of such a change, and after any second failed review.
---

# map-first

The founder rule is in `~/.claude/CLAUDE.md` ("HARD RULE - map first"). This skill is how to
follow it.

**Why it exists.** RA-8327 (12/11/2026) took five Codex rounds. Rounds 2, 3 and 4 each found
another module reading the same make-safe rows: the submit gate, the `applySeed` path, the
stabilisation guard. It passed in round 5 once every reader had been listed by grep, routed
through one owner function, and pinned by a structural test proven to fail on a planted reader.
Listing the readers first would have made it a one or two round job.

## 1. Build the map (before code)

Name the data every way the code names it: model, table, relation, column, constant, status
string, prompt wording. Then run:

```bash
python3 ~/.claude/skills/map-first/scripts/touch_map.py --repo <repo> --out <scratch>/touch-map.md \
  <modelName> <relationName> <table_name> <STATUS_CONST>
```

It reads only `git ls-files`, so untracked build output and scratch files stay out. Each hit is
one row: file, line, symbol, a read/write guess, the kind of file (code, test, schema/sql,
prompt/doc, config) and an empty Decision column. Exit 2 means no rows: an empty map is not
evidence, so check the other names the data goes by.

Look past the obvious query sites. RA-8327's misses were an imperative seed path, a progress
guard and a submit gate. Also check AI prompts and report templates that describe the data.

## 2. Decide every row

| Decision | Meaning | Needs |
|---|---|---|
| convert | this row changes to use the new rule or the owner function | a test for this path |
| leave | this row stays as it is | the reason, written in the row |
| not-a-reader | the name matches but the row does not touch the data | nothing |

When several modules judge the same rows, route them through one owner function and copy the
structural test in [references/structural-test-template.md](references/structural-test-template.md).
Plant a reader in a scratch copy, watch the test fail, restore it.

## 3. Hand the map to the reviewer

Paste the decided map into the review brief (it is the readers-and-writers part of a
failure-path inventory). The first review round checks the map is complete and looks for the
whole defect class: every way this kind of change can go wrong, not only the lines in the diff.

## 4. On a second failed review

Stop patching. Write the kind table (every finding from every round, grouped by defect class),
go back to the map and find what it missed, research how the problem is normally solved, and
change the design so the class cannot occur. Land the lesson as a structural test, lint or hook.

## Checks

```bash
python3 ~/.claude/skills/map-first/scripts/touch_map.py --self-test
python3 -m unittest ~/.claude/skills/map-first/tests/test_touch_map.py
```

The self-test plants readers, writers, a prompt, a test, a near-miss name, a binary file and an
untracked file, and fails on any missing or extra row. The unit tests run it against mutants
(disk walk instead of git, no word boundary, no write guess, prompts skipped) and require each
to fail.

## Completion

- [ ] Map built with every name the data goes by; exit 0, or the empty result explained
- [ ] Every row decided; every convert row names its test
- [ ] Shared readers routed through one owner, with a structural test seen failing on a plant
- [ ] Map in the review brief; review rounds recorded in the PR body (target 1 to 2)
