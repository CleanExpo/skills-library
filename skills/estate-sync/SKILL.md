---
name: estate-sync
description: Use when fleet machines have stale/diverged skills or config ("update didn't reach the other computer"), when setting up a new machine, or when the estate-sync log shows CONFLICT/FAIL. Owns the automatic two-way propagation of the skills-library hub (~/.claude) across all machines.
---

# estate-sync — every machine pulls and pushes the hub automatically

The skills-library repo (`~/.claude`, allowlist-gitignored: only `skills/`, CLAUDE.md,
AGENTS.md, bootstrap.sh sync — settings/projects/secrets never leave a machine) is the
estate's update bus. A 15-minute agent on every machine keeps it flowing both ways:
pull --rebase from main, then a safe selective push of local changes (symlinks never
staged — they carry machine-absolute paths, [[feedback-skills-library-symlink-commits]]).
Trunk-based: main only; a repo sitting on a feature branch is fetched but never touched.

## Install (once per machine)

- macOS: `zsh ~/.claude/skills/estate-sync/scripts/install-launchagent.sh`
  → LaunchAgent `com.unite.estate-sync`, every 15 min + at load.
- Windows: `powershell -ExecutionPolicy Bypass -File %USERPROFILE%\.claude\skills\estate-sync\scripts\install-task.ps1`
  → Task Scheduler job "Unite Estate Sync", every 15 min.
- New machine bootstrap: clone `CleanExpo/skills-library` to `~/.claude` (or run its
  bootstrap.sh), authenticate `gh`, then install the agent.
- **Completion criterion:** `~/.claude/logs/estate-sync.log` shows an `ok: in sync`
  line within 15 minutes of install.

## Publishing is gated (16/08/2026)

`origin` (CleanExpo/skills-library) is a **public** repo, and until 16/08/2026 the timer ran
`git add .` and published whatever was on disk — third-party edits included (proof: `aac5efe`,
a `skills/session-handoff/SKILL.md` edit an agent had deliberately not committed). The Windows
timer can no longer commit anything it was not explicitly given a receipt for.

- **Pull is ungated and unchanged.** `skills/`, `agents/` and everything else still arrive from
  origin every cycle. Only the unattended *push* is gated.
- **To publish**, name the files yourself:
  `powershell -File ~/.claude/skills/estate-sync/scripts/estate-sync.ps1 -Receipt -Path skills/a/SKILL.md,agents/b.md`
  → writes `.estate-sync-receipt` (path + sha256, untracked). The next cycle commits exactly
  those files, then deletes the receipt. One-shot, expires after 1h, and a file whose content
  changed after signing is refused — a receipt authorises a *version*, not a filename.
- **Everything else is refused by name in the log**, never committed: `REFUSED: <path> (reason)`.
  A `REFUSED` line is normal, not a fault — it means someone edited a file and did not ask for
  it to be published.
- **Never publishable, receipt or not:** `.github/`, `docs/session-handoffs/`, `bootstrap.sh`,
  the enforcement-script dirs, and `skills/estate-sync/scripts/` itself. Commit those by hand.
- **Every push is secret-scanned** against the diff it is about to publish; one hit refuses the
  whole push (exit 1) and logs the pattern name and file, never the value.
- ⚠️ `estate-sync.sh` (macOS/Mac Mini) has **not** received this gate yet — that machine can
  still publish ungated work to the same public repo.

## Health check / troubleshooting

1. `tail -5 ~/.claude/logs/estate-sync.log` — expect `ok: in sync` lines every ~15 min.
2. `HEALTH: tracked deletion(s) present` → a tracked path is missing locally. The cycle
   exits non-zero before staging or pushing and does not emit `ok: in sync`; restore the
   path or deliberately commit its removal after review.
3. `CONFLICT` line → the machine has local commits that no longer rebase: reconcile by
   hand (`git status`, resolve, `git rebase --continue`), then the next cycle resumes.
   The agent never force-pushes and never resolves conflicts itself.
4. `skip: on branch <x>` → a session is mid-work on a feature branch; normal. If it
   persists for days, the branch was abandoned — merge or reset it to main.
5. Nothing in the log → the agent isn't installed/loaded on this machine; run install.
6. Network layer: machines need not reach each other — sync rides GitHub. Tailscale is
   for direct machine-to-machine work (`tailscale status`); a peer shown `offline` for
   months is a stale node to remove in the admin console (founder action).
- **Completion criterion:** the same commit SHA at `git -C ~/.claude log -1 main` on
  every online machine within one cycle.

## Boundaries

The agent only ever touches `~/.claude` on `main`. It never force-pushes, never deletes
remote branches, never resolves conflicts autonomously, and never syncs untracked paths
(the allowlist gitignore is the contract). Product repos are NOT its business — they
ship via PRs and merge lanes.
