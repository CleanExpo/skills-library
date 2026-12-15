# Who builds, and how to use Persistent mode

Checked 15/12/2026. Model rankings age fast: re-check before relying on them after a new release.

## Choosing the builder

| Work | Start with | Why |
|---|---|---|
| Migration, large port, greenfield web build, long test-and-repair job with a clear pass command | Astra, Persistent | Leads published code-migration results; built for long single assignments |
| Long sessions in an existing codebase, small precise fixes | Claude | Led an independent long-session comparison (bito.ai); tighter diffs |
| Security, auth, payments, data migrations | Either builds; lock with `--risk high` so both attack | One model's blind spot is too expensive here |
| Several approaches are plausible and guessing wrong is costly | `build-tournament` | Already does competing builds |

These are starting points. If this project's own ledger shows otherwise, follow the ledger.

## Persistent mode

Use it for one bounded deliverable with a command that proves success. Do not use it for planning,
reviewing, vague goals or small fixes: it costs more and, with an open goal, wanders into other files.

The goal file needs these four headings exactly, with the text underneath. The script refuses without
them:

    ## Outcome
    The result, not the activity.

    ## Constraints
    Boundaries, compatibility, what to avoid.

    ## Verification
    The exact commands that must pass.

    ## Stop
    When to stop: the checks pass, or the same blocker repeats.

Nobody answers questions during a run, so put every decision in the goal file. Keep the goal lean: OpenAI advises removing broad style and
step-by-step rules for Astra, and stating the outcome and proof instead.

Done recipes run on a restricted path. On Windows name Python by its full path, or the check fails
however good the code is.

The PC must stay awake. Usage comes off the ChatGPT plan and can hit its limit; the script reports
`LIMITED` as exit 2. Never switch to an API key to get past it.

## Seeing the product

The Codex command line did not accept video when tested on this machine (0.177.4, 15/12/2026), so
`look` sends timed frames. It catches layout, flow and missing states, not sound or fast flicker. Say
so in the report when that matters.
