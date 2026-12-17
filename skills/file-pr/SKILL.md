---
name: file-pr
description: "Writes and files a short pull request that leads with the problem in plain words, not an inventory of changes, with a Verification section and model attribution. Opens it as a draft through pr-release-gate. Use when asked to file, open or create a PR, or when full-stop, takeover or catch-up reach the PR step."
---

# File PR

Adapted from Theo Browne's `file-pr` (t3dotgg/tstack, MIT; see [NOTICE.md](NOTICE.md)).
Filing runs inside `pr-release-gate`: its receipt, checks and push rules still apply.

## Before filing

- Check whether a PR for this branch already exists (`gh pr list --head <branch>`, REST if
  GraphQL is limited). Related changes update one existing PR, not a new one.
- Review the diff against the base (usually `origin/main`) and confirm it matches the goal.

## Title

Titles often become commit messages, so follow the repo's conventions (read recent merged PRs).
Say why it matters, not what you typed:

- Weak: `perf(server): negotiate permessage-deflate on the websocket`
- Strong: `perf(server): cut websocket frame size by 70%+ with gzipping`

## Body

1. **Problem first,** in Phill's own terms from the original request, then the fix in a
   sentence or two. Do not open with a list of renamed functions.
   - Weak: "Removed implicit workspace carry-over from every new-thread entry point…"
   - Strong: "My 'new worktree' default was ignored when starting new threads. Now your
     preferences always apply."
2. **Verification:** how the change was proved (repro output, a test watched failing then
   passing, before/after captures). If no permanent test cleared the repo's bar, write
   `Tests kept: none` and show the proof. Local results are "local checks pass", never "green".
3. **Ground-truth lines** where /spm requires them (`Grounded <date>: <fact> — <source>`).
4. **Attribution last:** `Created with <model> in <harness>.` Name subagent models that wrote
   part of it. Use the model name the harness reports; never substitute another.

Check the title, body, quotes and attachments for secrets and private details before filing.
AU English in prose.

## Filing

- Open as a **draft**, after GitHub has run the pushed SHA green (pr-release-gate step 7). No
  agent readies or merges a PR; that is Phill's.
- If `gh pr create` fails on the GraphQL limit, use REST:
  `gh api repos/<owner>/<repo>/pulls -f title=... -f head=... -f base=... -F body=@<file> -F draft=true`.
- If watching was asked for, continue with `babysit-pr`. Post no follow-up comment unless it
  serves the request; when one is needed, use `leaving-pr-comments`.
