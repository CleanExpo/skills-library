# Lanes: what the map has to cover

Read this when writing or reviewing a world file, so the map is the whole business and not
only the happy path. A lane is a kind of risk. Each lane adds cells to the same map; none
has a queue of its own.

## Contents

- How to use this list
- Product lanes
- Business lanes
- The variation catalogue
- What a lane is not

## How to use this list

For each lane ask the question, add the cells it finds, rank them, and name the estate
asset that can prove them. Where the product already has a test of that kind, point the
cell at it (`tests`) and tag the test with its cell; do not write a second test.
RestoreAssist's six kinds of test (stress, capability, product, packages, systems,
walkthrough, set out in `docs/testing/SECTION-TEST-MATRIX.md`) already cover several lanes.
The map's job there is to say which customer decisions those tests stand behind.

## Product lanes

| Lane | The question | Typical cells | Usual rank |
|---|---|---|---|
| Journeys | Can each persona finish the job they came to do? | every `ok` step from first screen to goal | core |
| Roles and isolation | Does each role see only what it should, and never another business's data? | a `by: world` cell after any screen that lists records: "only this business's data is shown" | exposed |
| Money | Is every charge right, once, and visible? | pay, declined card, double press on pay, refund, plan change, webhook late or twice | exposed |
| Data integrity | Is anything typed ever lost or duplicated? | double submit, back button, two tabs, save during a dropped connection | exposed |
| AI features | Does the AI help, and can a person always overrule it? | accept, edit, reject, AI unavailable, AI wrong | core; legal where the output goes to an insurer |
| Mobile and offline | Does it work on a phone, on site, with a poor signal? | connection drops mid-save, app reopened later, sync conflict | exposed |
| Integrations | What happens when a system we depend on is slow, down or wrong? | each third party as a `by: world` state with its faults | core |
| Platform and jobs | Do scheduled and background jobs run, once, and say so when they fail? | a cron missed, a job retried, a queue backed up | undetected |
| Database | Do migrations and constraints hold under real data? | upgrade with existing records, concurrent writes | exposed |
| Performance and load | Is it fast enough when busy? | the main screens under the stated load and threshold | core |
| Security | Can someone get in, or get more than they should? | guessed link, expired or reused invite, rate limit, privilege change | exposed |
| Accessibility and design | Can everyone read and operate it, on every size of screen? | keyboard-only, contrast, small screen; owner visual acceptance where Phill has set a reference | core or other |
| Observability and support | When it breaks, do we know before the customer tells us? | an alarm fires on a planted fault; a support request reaches a person | undetected |
| Legal and privacy | Can it lawfully be sold and used here? | consent, deletion, records the law requires, wording that makes a claim | legal |

## Business lanes

The same map carries the business around the product. These cells are mostly proven by
people and real numbers, so they stay `untested` in the lab for longer. That is correct:
the lab should show how much of the business is still a guess.

| Lane | The question | How it appears on the map |
|---|---|---|
| Acquisition | Do the right people arrive, and does the first screen keep them? | states before sign-up (ad or referral, landing page, pricing) with `exit` options; message or page variants as separate world files compared pack against pack |
| First win | How long from sign-up to the first thing of value, and where do people stall? | the onboarding states, with "comes back later" and "gives up" options |
| Conversion | Does a trial become a paying customer? | the subscribe decision and every reason not to |
| Retention and renewal | Do they come back, and renew? | a returning-customer persona whose journey starts at sign-in |
| Network and referral | Does one customer bring the next (a client, an insurer, another trade)? | personas who arrive through another persona's action, such as a portal invite |
| Operations and support | Can the business deliver, bill and support at volume? | support request, refund, account change, offboarding |

For these lanes the crowd is a hypothesis generator. A simulated lift from one landing page
over another is a reason to run a real experiment, never a result. Marketing work inside
Unite-Group is done by Synthex, which is an internal agency, not a product: do not map
Synthex itself as something to launch or sell. Every decision is still weighed the way the
founder intent weighs it: network, engagement, data, revenue, consistency, moat and
acquisition value.

## The variation catalogue

When a screen has only an `ok` option, walk this list. Keep the ones a real customer or a
real network would plausibly do there, and give each a `consequence` saying what should
happen.

| At a screen where a person... | Consider |
|---|---|
| fills a form | wrong or missing value, stops half-way and returns, presses submit twice, goes back |
| pays | card declined, abandons checkout and returns, presses pay twice, pays on a second device |
| captures on site | leaves fields blank, enters then corrects a value, loses signal mid-save |
| uploads | loses signal mid-upload, wrong file type or size, uploads the same thing twice |
| uses an AI suggestion | accepts, edits, rejects, the AI is unavailable, the AI is confidently wrong |
| signs or approves | declines, defers, signs as the wrong person |
| follows a link or invite | link expired, already used, mistyped, opened by someone else |
| waits for something | it never arrives, it arrives twice, it arrives late |

## What a lane is not

A lane is not a phase, a team or a checklist to tick. A lane with no cells on the map has
not been covered, whatever else has been done about it.
