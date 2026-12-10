---
name: supabase-write-gate
description: Fail-closed PreToolUse gate on Supabase MCP writes. Read tools stay open; every write is denied unless a founder break-glass file names the project. Fires automatically on any call that could change a Supabase project, whatever the tool is called — you do not invoke it. Read this when a Supabase write is blocked, when adding a machine to the fleet, when a new Supabase read tool needs allowlisting, or when deciding how a schema change should reach production.
version: 1
updated: 2026-07-29
---

# supabase-write-gate — the door the sequence didn't cover

## Why it exists

2026-07-28 02:54 UTC. An agent created `ClientPasswordResetToken` in RestoreAssist
**production** through `apply_migration`. No branch, no PR, no independent review, no
release receipt — and **no code artifact on any machine**. The MacBook, the Mac Mini,
and both the Codex and Claude session corpora were searched with passing positive
controls. Nothing. The table stored reset tokens verbatim with no unique constraint.

Nobody violated the sequence. `settings.json` proved why: `Bash` fires
`pr_release_gate.py`; `mcp__claude_ai_Supabase__apply_migration` fired **nothing**. The
estate's entire review chain hangs off Bash and git, and an MCP call is neither.

"Green tests grant authority to commit" cannot apply here either — `apply_migration`
produces no diff, no SHA and no test that could go red. There is nothing for evidence
to bind to.

Ten `ACTIVE_HEALTHY` projects were reachable this way, including RestoreAssist prod,
Unite-Group, ATO and ITR-Dimitri.

## How it decides

**Positive proof, not detection.** It does not hunt for dangerous tools — it permits a
named set of read tools and denies everything else. A write tool Supabase ships next
month is denied on arrival because it is absent from the allowlist, not because someone
predicted its name. Verified: a fabricated `obliterate_everything` is blocked.

`execute_sql` is the one read-and-write tool, so it must prove itself: the statement
has to parse as a read AND contain no mutating or privileged construct anywhere.
`SELECT 1; DROP TABLE "Foo";` is blocked. So is a `WITH … DELETE … RETURNING` CTE.
Unparseable is denied, never allowed.

**Which calls are ours** (UNI-3634): the word "supabase" in the tool's name, or a write action
with the inputs only that action takes, or any action on a project reference (20 lowercase
letters). The desktop app names its connector by an id, so a name alone decided nothing. Any
tool that carries a `command` or `cmd` is read as a shell, whatever it is called.

Every decision is appended to `~/.claude/logs/supabase-write-gate.jsonl`.

## Shell commands (Bash and PowerShell, one rule)

Since grill 18 (07/11/2026) the gate checks a shell command only when it, or a script file
it names, names a database surface: a PostgreSQL client, the supabase CLI or a migration
tool, a `*.supabase.*` or `api.supabase.com` host, a postgres URL, or a database driver.
Neither pass reads shell text itself: both take segments from one walker (`_walk`), in
execution order, with the program, the folder each segment runs in (earlier `cd` /
`Set-Location` only), the files it names and its payloads. A property test runs every
shell command the gate tests send through both passes and fails if the early pass lets
through anything the full check refuses. The early pass uses the same payload decoders as the full check (PowerShell
`-EncodedCommand` UTF-16LE in every spelling PowerShell accepts: `-e`, `-ec`, and any
prefix such as `-en` or `-encoded`, decoded by one owner, `_encoded_payloads`, only where
PowerShell reads it: as the first word, or after `powershell` / `pwsh`. `grep -e` and
`sed -e` take a pattern, so their argument is data; and an inline
program that decodes then executes). A parity test takes every program the full check
unwraps from `full_check_unwraps()` and fails if the early pass ever skips a payload the
full check refuses.
If a named script cannot be read (oversize, IO, or nested deeper than this gate
reads), the command is blocked rather than permitted; the full check resolves
relative scripts from the last `cd` / `Set-Location`, same as the early pass.
A script is read the same way behind a wrapper or prefix the gate knows (`env X=1`,
`timeout`, `sudo`, an assignment, a redirection, `if`, `!`, `case` arms and the like).
Reading it only adds a refusal: the rules on the program's name still apply afterwards.
Comments are read as the shell reads them, a `#` only where a word starts, by one owner
(`_split_unquoted_newlines`).
Every command substitution the shell runs (`$( )` and backticks unquoted or in double quotes,
`<( )` and `>( )`, and those in an unquoted-delimiter heredoc such as `cat <<EOF`) is read
as a command of its own, before the command around it and in that command's folder, so a
write cannot hide behind `cat`, `diff`, a script runner or quotes. Nothing in single quotes,
a comment or a `<<'EOF'` heredoc runs, so it is not read. An unterminated substitution, a
quoted, heredoc or backtick one holding a `case` statement, or nesting deeper than 8 cannot
be bounded and is refused. Write that case as an unquoted `out=$( case ... esac )`.
Such a command gets the full fail-closed check. Any other command passes through to Claude
Code's own permission system and the auto-mode classifier. Before this, 269 of 573 logged
blocks were "cannot read the command" on commands with no database in them, while the
same commands ran unchecked through PowerShell.

Named limit: a database reached with no surface named anywhere the gate can read (a URL only
in an environment variable, a script inside WSL's own filesystem) is not seen. The lock that
closes it is a read-only database login per project:
[references/read-only-db-login.md](references/read-only-db-login.md). Creating one is Phill's
credential action. Tests: `tests/test_write_gate_scope.py`.

## Break-glass

`~/.claude/.supabase-write-approved.json`:

```json
{"project_id": "<ref>", "expires_at": <unix seconds>, "reason": "..."}
```

A file, not an environment variable, because an env var is trivially set by the agent
it is meant to restrain. It must name the exact project and be unexpired; a malformed
grant is no grant. Every use is logged as `PERMIT_BREAK_GLASS`.

**An agent creating this file is a violation, not a workaround.** It is a path the
founder writes by hand.

## Where schema change goes instead

A Prisma migration, on a branch, in a PR, with an independent review bound to the exact
SHA and a `PR_RELEASE_GATE_PASS` receipt. That path leaves an artifact; this one did
not, which is why the 2026-07-28 change took four hours and three machines to
reconstruct and still yielded no author.

Do not reach for Supabase database branches as the alternative without checking them
first: on 2026-07-29 two of Unite-Group's three branches (`e2e-gate`,
`pilot-v1-scratch`) had been sitting in `MIGRATIONS_FAILED` for five weeks unnoticed.
The mandated branch-first validation was not running.

## A local throwaway database (walks and local tests)

RA-8946 (09/12/2026). Every migration command is refused, including one with a loopback
URL: a migration tool reads its target from its own config, and RestoreAssist's
`prisma.config.ts` prefers `DIRECT_URL` from `.env` over an inline `DATABASE_URL`. The
one sanctioned way to migrate a local database is `scripts/throwaway_db.py`, run by its
installed path:

```bash
/opt/homebrew/bin/python3 -I -S ~/.claude/skills/supabase-write-gate/scripts/throwaway_db.py up --dir <new folder>
/opt/homebrew/bin/python3 -I -S ~/.claude/skills/supabase-write-gate/scripts/throwaway_db.py run --dir <folder> -- npx --no-install prisma migrate deploy
/opt/homebrew/bin/python3 -I -S ~/.claude/skills/supabase-write-gate/scripts/throwaway_db.py url --dir <folder>
/opt/homebrew/bin/python3 -I -S ~/.claude/skills/supabase-write-gate/scripts/throwaway_db.py down --dir <folder>
```

`up` prints `postgresql://walk:walk@127.0.0.1:<port>/walk`; `url` prints it again for the
local app server; `down` stops and removes the walk database container, once Docker shows it
carries the folder's token, and nothing else. It never deletes a file or a folder: the
folder and its marker are left in place, and removing them is your step when you no longer
need them (`down` says so). If Docker cannot be asked, it removes nothing and says so; run
`down` again. Write the interpreter and the
launcher path in full: the gate reads the command text, so a `$VAR` standing for either is
not recognised.

`up` creates the folder (it must not exist yet; its parent must) and starts its own Docker container
(`pgvector/pgvector:pg16` pinned by digest, the image RestoreAssist CI uses) published on
the two loopback addresses only (127.0.0.1 and `[::1]`, one port), labelled with a random token kept in the folder. The marker also records the folder it was
written for, so a copy in another folder acts on nothing. `up` writes the marker before the
container exists, so no container is ever left that nothing records; if `up` fails or is
interrupted it removes its container only through the same proven teardown as `down`; the
folder always stays, and if the container's removal cannot be proven it tells you to run
`down`. Docker runs outside the
sandbox, so nothing about it is the caller's choice: there is no image option, and Docker
is run from its install location with a fixed environment. `run`
checks that the container is still that one and that only its database answers on either
loopback address at the walk port (see below), sets `DATABASE_URL` and `DIRECT_URL` to it,
removes every other database variable, points `.env` loading at an empty file, and runs
one allow-listed Prisma command (`migrate deploy|status|resolve`, `migrate reset
--skip-seed`, `db push`) under `sandbox-exec`, which lets the process tree connect only to
that container's port. A remote host, a pooler and any other loopback port are refused at
the socket.

The gate recognises it only as `<python3 at /usr/bin, /opt/homebrew/bin or /usr/local/bin>
-I -S <absolute or ~ path>` resolving to this file beside the gate, in a command whose
every other part is a plain `cd <literal folder>`: a variable, function, alias or sourced
file in the same command makes it an ordinary script. `-I -S` keeps any code
of the caller's (PYTHONPATH, sitecustomize) from running before the launcher confines its
child. A copy elsewhere, a relative path, a bare `python3`, or a variable or wrapper in
front is an ordinary script, and a script handed a migration tool's write subcommand is
refused. A migration tool's subcommand is read at the front of its arguments only:
`prisma db push --schema generate` is a write.

Named limits: macOS only (no `sandbox-exec` elsewhere, so the launcher refuses); Docker
must be running; the app server itself is not confined, it is simply pointed at the
throwaway database by `url`.

Both loopback addresses (Codex final round, 10/12/2026). The sandbox rule names
`localhost:<port>` because `sandbox-exec` refuses a literal address, and that covers
127.0.0.1 and `[::1]` alike. So the container holds the walk port on BOTH: `up` picks a port
free on both and publishes on `127.0.0.1` and `[::1]`, and refuses if either bind fails;
while Docker holds them, no other process can listen at either address. Before every `run`
and `url`, the launcher also asks each address, over the Postgres protocol, for a token `up`
stored in the database through `docker exec` on the inspected container Id; a foreign server,
a non-database listener or no answer is refused and the command does not start. The walk
login uses cleartext password authentication (`POSTGRES_HOST_AUTH_METHOD=password`) so this
check needs no client library; it is a local test database (user and password `walk`)
reachable only on loopback.

Named limit of the gate (RA-8946 round 3): it decides from command text by known routes, so
two kinds of migration command are not seen. One is a command assembled only when it runs
(`"pri"+"sma"`, a value from argv or a variable, `os.execvp`, `awk system()`, `lua -e`,
`tsx -e`). The other is a literal command carried by a route the parser does not reach
(`trap`, `fish -c`, `osascript`, `tmux`, a tool run by its `node_modules` path). Every one of
these was already let through before this change, which opens none of them. Adding words does
not close the kind; the lock is the read-only database login above, which leaves nothing for
such a command to write with (RA-9026, Phill's credential action).

## Installing on a machine

```bash
python3 ~/.claude/skills/supabase-write-gate/scripts/install_supabase_write_gate.py
```

Registers one matcher, once: every tool except `Read`, `Edit`, `Write`, `NotebookEdit`, `Glob`
and `Grep` (`hooks/lib/tool_call.py`). Entries under the older matchers are moved to it.
Those six stay out so a broken gate can still be read and repaired. Idempotent, backs up `settings.json`, validates the JSON
before writing. `bootstrap.sh`
calls it, so a fresh machine is covered without anyone remembering — `hooks/` and
`settings.json` are gitignored and do **not** sync with this repo. Installed and
proven on the MacBook and the Mac Mini, 19/19 controls each.

## Adding a read tool

Add the bare name to `READ_TOOLS` in `hooks/PreToolUse/supabase_write_gate.py`, then
re-run `scratchpad/test_supabase_gate.sh`. Never widen it to a prefix or a directory —
that is how the route-safety scanner nearly grew a permanent blind spot the same day.

## Proving it works

`test_supabase_gate.sh` covers 19 cases: eleven must-block including default-deny and a
malformed payload, eight must-permit including reads, a read-only CTE, and
non-Supabase tools passing through untouched. **Run the permits as well as the blocks.**
A gate that only ever blocks is an outage, and this estate has already shipped one
reviewer that returned 545 NO and 0 PASS.

Related: [[agent-wrote-prod-schema-via-mcp]] · [[enforcement-wiring-contract]] ·
[[heuristic-boundary-loses-to-adversarial-review]] · [[proof-discipline]]

## Field lessons (moved from local memories, UNI-3365)

- Break-glass does not unlock SQL writes through the local Supabase MCP: the write gate decides `execute_sql` on statement shape alone, the local server has no `apply_migration`, and Bash with psql is blocked too. Do not ask the founder for an unlock that buys nothing; ship data and schema fixes as a repo migration through the release gate, and ask for break-glass only when a write-capable connector is actually loaded. The grant file must be root-owned. In a public repo, target rows by id, never by email or business domain.
- In a throwaway-Postgres migration proof, model the hosted default privileges first (alter default privileges granting all on public tables, functions and sequences to anon, authenticated and service_role), run fixtures after `set role service_role`, revoke all from public and the API roles before granting, use `clock_timestamp()` for deadline checks, and put RPC-only side effects in triggers. Add a planted-defect control that turns the proof red.
