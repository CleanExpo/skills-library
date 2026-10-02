# Three branches that existed on this laptop and nowhere else

Backed up 2026-09-22. **Nothing here has been pushed.** A bundle is a plain file,
so this captures the work without making any release decision.

**What this does and does not protect against.** These bundles sit on the same
disk as the branches they copy, so they do **not** survive a disk failure. What
they do survive is the likely way this work actually disappears: a branch deleted,
a worktree removed, a checkout re-cloned, or git garbage-collecting an unreferenced
commit. Off-machine safety still requires pushing the branches, which is a release
decision and therefore the founder's.

Found while checking whether `estate-stranded-work-2026-09-02` was stale enough to
retire. It warned these branches had never been pushed. Twenty days later that was
still true, which is why the note was kept rather than archived.

Each was confirmed absent from `origin` with `git ls-remote --heads origin <branch>`
returning zero rows, with `ls-remote ... main` run first as a positive control so
"absent" could not simply mean "could not reach the remote". Every bundle passed
`git bundle verify`.

| Bundle | Repo | Branch | Commits |
| --- | --- | --- | --- |
| `restoreassist--overnight-lifecycle-exit-gate-evidence.bundle` | RestoreAssist | `overnight/lifecycle-exit-gate-evidence` | 1 |
| `ato--fix-user-tenant-access-rls-escalation.bundle` | ATO | `fix/user-tenant-access-rls-escalation` | 5 |
| `unite-group--fix-dab-1047.bundle` | Unite-Group | `fix-dab-1047` | 3 |

## The one that matters

**ATO — five security commits, backed up nowhere until today:**

- close `user_tenant_access` privilege escalation, and the RLS recursion hiding it
- apply that fix to production, org-aware
- enable RLS on seven unprotected public tables, and close a view bypass
- remove sixteen always-true RLS policies, **closing anon access to Xero tokens**
- repair UTF-8 corruption in CLAUDE.md

That is production database permission work. Merging it is founder-only and needs
its own independent review bound to its own HEAD. Backing it up is neither.

## Uncommitted work, which a bundle cannot hold

Unite-Group's checkout had 17 untracked files. Sixteen are disposable handoff logs
and readiness artefacts. One is real work and is preserved under
`unite-group-uncommitted/`:

- `apps/web/src/lib/advisory/__tests__/concurrency-binding.test.ts`

RestoreAssist and ATO checkouts were clean.

## Restoring one

    git -C <repo> fetch <path-to>.bundle <branch>:<branch>

## Noticed, not fixed

`git status` in `~/Unite-Group` prints `warning: refname 'HEAD' is ambiguous` — a
ref named `HEAD` exists alongside the real one. Harmless here, but it makes every
`HEAD` in that checkout mean two things, so resolve it before trusting a diff there.
