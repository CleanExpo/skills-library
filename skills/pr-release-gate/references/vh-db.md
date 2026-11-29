# Visual handoff: the one exempt failure, and a throwaway database

## Contents
- [Cancelled Next.js prefetches are counted, not failed](#cancelled-nextjs-prefetches-are-counted-not-failed)
- [Dev-only overlay noise is opt-in](#dev-only-overlay-noise-is-opt-in)
- [Throwaway database](#throwaway-database)

Detail for "Visual handoff" in `SKILL.md`. Phill approved both changes on 21/11/2026 (UNI-3506).
Neither one changes a guard.

## Cancelled Next.js prefetches are counted, not failed

Every signed-in RestoreAssist page failed the check on 26 to 31 "failed requests". Each one was
a sidebar `?_rsc=` prefetch that Chromium cancelled with `net::ERR_ABORTED`. An untouched
control page, /dashboard/help, failed in exactly the same way. CARSI hit the same thing on
every auth and admin page (GP-702, 32 sidebar `/admin?_rsc=` aborts on GP-689). The check
exempts one shape only (`failed_request()` in `visual_handoff.py`), and ALL of these must hold:

- same origin as `--base`;
- failure text exactly `net::ERR_ABORTED`;
- a Next.js prefetch: the `_rsc` query key, the `rsc: 1` / `next-router-prefetch` header, or a
  `purpose` / `sec-purpose` header naming `prefetch`;
- sent as `fetch`, `xhr` or `other`. An aborted document, script, stylesheet, image or font
  always fails, whatever its URL or headers say;
- cancelled after the main frame's document response arrived (including at page close). An
  abort before that fails. Not after `load`: when a slow image held `load` back 3 s, Next.js
  still hydrated and cancelled every prefetch at about 0.06 s, so a `load` anchor failed pages
  that main passed.

Each result records the count as `ignoredRscAborts` and lists the URLs. REPORT.md prints the
total. Page errors, console errors, HTTP >= 400 responses, broken images, videos that do not
play, a non-prefetch abort and a prefetch that fails any other way all still fail the check.
On a real Next.js 16.4.2 production build (21/11/2026), every sidebar prefetch abort was a
`fetch` with both RSC headers, fired before `goto` returned: about 0.5 s after `load` on a fast
page, and about 3 s before `load` when a slow image delayed it.

## Dev-only overlay noise is opt-in

In dev mode CARSI's Reticle overlay tries `ws://localhost:4400/reticle` and logs three
"WebSocket connection ... failed" console errors per view. These fail the check by default.
`--allow-dev-overlay-origin ws://localhost:4400` (repeatable) ignores only console errors that
start "WebSocket connection to '<URL>' failed" where the URL's scheme, host and port equal the
named origin exactly. The value must be `scheme://host:port` with an explicit port and no path.
Ignored errors are counted as `ignoredDevOverlayErrors` and the opted-in origins are listed in
report.json and REPORT.md. Never pass it for a production capture.

## Throwaway database

### When to use it

Use it when the page under review needs tables or columns that only exist after the PR's own
migration (RA-8495's intake page, for example). The host Postgres on 5432 is shared and
off-limits. Do not run `prisma migrate` from Bash yourself: the Supabase write gate refuses a
migration whose target it cannot prove is local, and that refusal is correct.

`scripts/ephemeral_db.py` is the approved route. It takes no database URL from the caller. It
starts its own container and migrates only that container. It runs your command with
`DATABASE_URL` and `DIRECT_URL` pointing at the container, then removes the container. Its
docstring lists every step, refusal and exit code.

### RestoreAssist: the exact sequence

1. **Build in the PR worktree** with the repository's Node (`.nvmrc`, 22.23.3 on the Mini):
   `npm ci`, then `npm run prisma:generate`, then `npm run build`. The build does not need the
   throwaway database.
2. **Write a capture script** (for example `capture.sh`, kept outside the repository). It must:
   - export `ALLOW_TEST_HELPERS=true`, `NEXTAUTH_URL` and `NEXT_PUBLIC_APP_URL`
     (`http://localhost:<port>`), and the placeholder values the production-image smoke run uses
     (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `NEXT_PUBLIC_GOOGLE_ANDROID_WEB_CLIENT_ID` and
     `STRIPE_WEBHOOK_SECRET` set to `ci-not-real`);
   - start `./node_modules/.bin/next start -p <port>` in the background, on a free port, and
     wait until the port answers;
   - run the visual check signed in, then stop the server and exit with the check's exit code.
   Do not set `DATABASE_URL` or `DIRECT_URL` in this script: `ephemeral_db.py` sets both, and
   Next.js does not let a `.env` file override a variable that is already set.
3. **Run it under the throwaway database:**

   ```bash
   ~/.local/share/visual-handoff-venv/bin/python ~/.claude/skills/pr-release-gate/scripts/ephemeral_db.py \
     --repo <RA worktree> --record ~/visual-handoff/<ISSUE>/db.json \
     --resolve-applied <each name in sketch-e2e.yml "Pre-resolve CONCURRENTLY migrations"> \
     -- bash <capture.sh>
   ```

   Read the four `--resolve-applied` names from that workflow step each time; do not copy them
   from here. Those migrations use `CREATE INDEX CONCURRENTLY`, which cannot run inside Prisma's
   per-migration transaction, so CI marks them applied. The indexes are not built, which does
   not matter for a visual check. If the page needs seeded data, pass the seeding command with
   `--after-migrate`. For example, `--after-migrate "npx --no-install tsx scripts/seed-e2e-user.ts"`
   mirrors the workflow's "Seed e2e login account" step.

**Signing in.** `visual_handoff.py` has no sign-in option. The RA-8503 run used a wrapper
(`visual_signed_in.py` in that job's scratch folder, which is not a durable location). It
works like this. POST `{"role":"ADMIN"}` to `/api/test/sign-in-as`, which only works when
`ALLOW_TEST_HELPERS=true`. Add the returned session cookies to every browser context that
`visual_handoff.py` creates. Under `next start` the helper names the cookie `__Secure-...`,
but over plain-http `NEXTAUTH_URL` the server reads the unprefixed name, so add both. If the
sign-in fails, exit non-zero. Without it the check photographs the login redirect, which is a
false pass. Nobody has yet checked whether the helper can sign in to an empty throwaway database
without a seeded user (UNPROVEN). If it cannot, seed with `--after-migrate` as described above.

### Proven

On 21/11/2026, on the Mini, the script was run against RestoreAssist `2ecc22b69` with the four
pre-resolved names. It applied 249 migrations to its own container at `127.0.0.1:<docker port>`.
The container was removed after a successful command (exit 0), after a failing command (the
command's exit 9 was passed back) and after SIGTERM during the command (exit 143, no container
and no child process left). These runs did not start the app or capture a page.

### Leftovers

The script cannot clean up after a SIGKILL. Every container it starts has `--rm` and the label
`skills-library.visual-handoff=ephemeral-db`. List leftovers with
`docker ps -a --filter label=skills-library.visual-handoff=ephemeral-db`.
