# Skills Library Board

The standing board in charge of the skills library. It sits first in every /spm run: the
preflight prints its `board` line before the model reads anything else. Founder goal,
22/10/2026: work from one clean folder, stay current with the vendors, and keep the
Markdown from stalling agents.

## Seats and standing checks

| Seat | Check | Looks at | Gated when |
|---|---|---|---|
| Librarian | **home** | the canonical clone on the Mini SSD (`/Volumes/Mini Mini 2T Storage/code/skills-library`), this machine's `~/.claude` worktrees | the clone has tracked changes or `main` is behind origin; prunable or detached (leftover review) worktrees exist |
| Scout | **fresh** | installed Claude Code, Codex and Cursor CLI against npm and Cursor's installer; the newest Claude Code changelog entry | any installed version is behind the latest |
| Gatekeeper | **md** | `CLAUDE.md`, `AGENTS.md`, `rules/` and every skill's Markdown in `~/.claude` | any finding below |

Markdown classes the Gatekeeper reports (each has a planted-defect test in `test_board.py`):

- `gate-refused`: shell substitution around git or gh in a code block. The release gate's own detector decides, so the check cannot drift from the gate.
- `refused-cmd`: hook bypasses, force pushes, skipped permissions, ssh spellings the permission rules do not match.
- `secret-read`: reading or sourcing a `.env`-style file, or a tool that dumps variables.
- `abs-path`: a path that names one machine's home folder.
- `dead-link`, `dangling-skill`, `no-skill-md`, `frontmatter`, `oversize`: things that cannot load or route.
- `retired-model`: a model ID on `scripts/retired-models.txt`.

Lines that forbid something ("never …", "do not …") are not counted as instructions to do it.

## How it runs

- `scripts/board.py refresh` does the live work: version lookups, changelog, the md scan and the home check. It takes about 3 s and writes `~/.local/state/spm/board.json`.
- `scripts/board.py probe` is what preflight calls. It is offline, takes under 0.1 s and reads the cache. When the cache is more than 24 h old, it starts a detached refresh. So the first /spm of the day shows yesterday's reading marked `UNPROVEN … refreshing`, and the next /spm shows today's.
- `scripts/board.py report` prints every finding with file:line examples. Use it when a `board` item is gated.

## What the Board may do

- **Read, report and propose.** Board items go in the founder batch. Like every other preflight item, they never block the request.
- **Fix in passing.** When the task already touches a file that carries a finding, fix the finding there, inside that change.
- **Batch the rest.** Any other md fixes go as one library PR through the release gate. On skills-library, a push is a merge, so it waits for review.
- **Founder-only:**
  - deleting or retiring worktrees, branches or skills;
  - updating CLIs on another machine;
  - any change to hooks or permissions.

  For each, propose the exact list (paths, counts, how to recover) and wait for the yes.
- **Never:**
  - delete without that list;
  - push past a gate;
  - treat a stale or unproven reading as clean.

## Clean home

There is one canonical clone per repo on the Mini SSD (`code/<Repo>`) and one worktree folder (`worktrees/<Repo>/<branch>`). The 22/10/2026 consolidation imported every branch, stash, worktree HEAD and uncommitted change from the Mini, the MacBook and the Windows PC into the canonical clone, under `import/<machine>/…`, with snapshots in its ignored `_imports/` folder. New work starts from that clone, not from a machine's `~/.claude` checkout.
