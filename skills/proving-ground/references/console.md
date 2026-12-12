# The Nexus Simulation Lab console

Read this before opening the console for Phill, and before any work on the Mission Control
screen.

## Contents

- What exists today
- The benchmark
- The three views
- Opening it, and the Operations Centre on six monitors
- The laws of the screen
- The Mission Control screen: brief for the build
- Live frames
- Checks before saying it is ready

## What exists today

`assets/lab-console.html` is one self-contained page. A lab cycle writes a copy with the
run pack embedded at `cycles/<stamp>/console.html`, with screenshots beside it under
`frames/`, so it opens from a double-click. Served over the web it loads `run-pack.json`
from beside itself, or lists several products from `packs.json`
(`[{"title": "RestoreAssist", "path": "restoreassist/run-pack.json"}]`), and looks for a
newer pack every 20 seconds.

It is read-only. It starts nothing and writes nothing.

## The benchmark

Phill's reference image of 12/12/2026 ("Simulation Lab", the Simulation Theatre concept)
sets the layout, and the console follows it part for part:

| In the image | In the console | Fed by |
|---|---|---|
| Tabs: Simulation Lab, Engineering Recovery, Operations Centre | the three views | the page |
| Product selector, environment, Run button | product list, where the run ran, Copy run command | `packs.json`, the run's `env`, the world's `evidence.rerun` |
| "Demo data" chip | a chip and a note whenever the pack carries a `label` | the world's `label` |
| Journey steps with a tick, a cross or a pending ring, and a time | the left panel | each recorded step's result and `ms` |
| Browser window showing the product | the screenshot recorded for the step | the run's own screenshot |
| Step N of M, Expected, Actual, where it ran, Inspect failure | the right panel | the cell's `consequence`, the step's note, the run's env and commit |
| Replay bar, failure flag, thumbnail per step | the bottom panel | step times and screenshots |

Two things differ, on purpose. The N mark in the image is not an approved logo, so the
console shows the name in plain type and leaves branding to the Mission Control shell. The
Run button copies the command instead of starting a run (see the laws below).

## The three views

- **Simulation Lab** (`#simulation-lab`): one journey at a time. A recorded run shows its
  screenshots. A simulated customer shows the decision map instead, labelled SIMULATED,
  with a scenario switch that moves the point where the customer is stopped.
- **Engineering Recovery** (`#engineering-recovery`): Fix next, Prove next and the lab bar
  gate by gate. Choosing a row shows the cell's expectation, evidence, screenshot and
  evidence file, and a brief to copy into a ticket.
- **Operations Centre** (`#operations-centre`): up to six journeys playing at once.

"Compare with" loads an earlier pack and shows what moved: gates passed, cells proven and
both ends of the band.

## Opening it, and the Operations Centre on six monitors

Give Phill the file path of `console.html` or the published link, never a description.
For the wall, open the page once per monitor with `#operations-centre-1` to
`#operations-centre-6`; each shows one tile full screen.

## The laws of the screen

These follow the Live Wall's law (Pi-Dev-Ops `docs/briefs/live-wall-v1.md`): a screen that
shows fake or self-reported good news is worse than no screen.

1. **Nothing starts green.** A cell is green only when a run on the target commit passed.
2. **Absent is unknown.** No pack, a stale pack or a missing figure is shown as such, never
   as zero and never as a pass. Past 30 minutes the page says the snapshot is old.
3. **Simulated never looks measured.** Every simulated figure carries the SIMULATED tag and
   every stated guess the ASSUMED tag. No simulated number is shown in green.
4. **No invented rows.** A pack of invented data must carry a `label`, and the page shows it
   on every view.
5. **No control that does nothing.** Until a run can really be started from the page, the
   button copies the command.
6. **No narration.** If a narrated demonstration is ever made from lab recordings, the
   estate's video-sync rule applies first (`~/.unite-group/video-sync/VIDEO-SYNC-RULE.md`).

## The Mission Control screen: brief for the build

Status: a brief, not a build. It goes through Pi-Dev-Ops' normal flow, including review by
a different vendor before any code.

Verified on 12/12/2026 at Pi-Dev-Ops `9753a47`:

| Fact | Where |
|---|---|
| Mission Control is the Next.js app in `dashboard/`; pages live under `app/(main)/` | `dashboard/package.json`, the folder |
| The Live Wall is the pattern to copy: a kiosk page that polls one session-gated snapshot route and writes nothing | `app/(main)/command-centre/wall/page.tsx`, `app/api/mesh-fleet/wall/route.ts`, `lib/wall/` |
| The light tokens the console uses come from here | `app/globals.css` (`--background #f5f6f8`, `--accent #b23c0b`, radius 6px; Inter and JetBrains Mono) |
| The dashboard's Playwright is `^1.55.0` | `dashboard/package.json` |

What to build, smallest first:

1. A page `app/(main)/command-centre/lab/page.tsx` that renders the three views from one
   pack, as a port of `assets/lab-console.html`. Same laws, same labels.
2. A session-gated, cached route that returns the latest pack for a product with a
   `generated_at` stamp, as the wall's route does. The browser greys stale data.
3. A way for packs to reach it. The lab writes packs on the machine that ran the cycle;
   the dashboard cannot read that disk. Decide where packs are published (the store the
   wall already reads from, or object storage) before writing the page. The route must
   state its source honestly when there is none.
4. Kiosk addresses per monitor, as the wall has: `?screen=<n>`.

Not in the first version: starting a run from the page. That is a control, not a display;
it needs the estate's dispatch and its own review.

Do not build a second orchestrator, a second fleet view or a second data store for this.
The founder intent is explicit that Mission Control is extended, not duplicated.

## Live frames

The standalone console replays recorded steps. Live observation is a later step for the
Mission Control screen. Playwright's `page.screencast` can stream it: `start({ onFrame })`
delivers JPEG frames, and `showActions()` and `showChapter()` draw the action and chapter
overlays. Confirmed by running it on Playwright 1.63.0 on 12/12/2026 (frames arrived with
`data`, `timestamp`, `viewportWidth`, `viewportHeight`). RestoreAssist is on `^1.65.2`; the
dashboard's `^1.55.0` predates it. Re-read the Playwright release notes before relying on
any of this.

## Checks before saying it is ready

Look at it; do not read the code. In a real browser at desktop and phone width, and in a
wide window under 700 px tall:

- each view renders with no console error;
- in the short window the page scrolls and the stage keeps its height. On 12/12/2026 the
  first published copy squashed the stage to a strip there, and only looking caught it;
- a failed step shows the red row, the Failed chip, Expected against Actual and the flag on
  the replay bar;
- a simulated customer shows the SIMULATED tag in the window and no green figure;
- with no pack, the page says so and offers to open one;
- the label note is visible on every view when the pack has one.

`python3 ${CLAUDE_SKILL_DIR}/scripts/lab.py selftest` checks that the console carries a pack
faithfully. It does not look at the page. Final visual acceptance is Phill's.
