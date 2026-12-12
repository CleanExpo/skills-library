# The world file: writing a product's Decision Map

Read this when a product has no `proving-ground/world.json`, or when a cycle reports drift.

## Contents

- Where it lives and who may change it
- Build it from the product, not from memory
- The format
- Options, kinds and ranks
- Personas and traits
- Tying evidence to cells
- The bar and the stated chances
- Size, and when to split
- Checks before you rely on it

## Where it lives and who may change it

`proving-ground/world.json` in the product's own repository, on `main`. It is a design file:
it changes through the product's normal reviewed pull request, never by a lab run. The lab
reads it and writes only to its state folder. Changing a rank, removing a cell or loosening
`bar` to reach a pass is weakening a check; it needs Phill's merge like any other bar change.

## Build it from the product, not from memory

Work through these in order and write down what you read. A map drawn from a description of
the product is a guess about the product.

1. **Screens.** List the real routes (`lab.py surfaces --next <app dir>` for a Next.js app).
   Every customer-facing route belongs to a state, or is covered by a `surface` ending in `*`.
2. **Roles.** Read the role and permission checks. Each role that sees a different product
   is a persona.
3. **What already exists.** Read the product's own journey tests first. RestoreAssist's
   `e2e/walkthrough/steps.json` already names 39 steps for three personas; those are states.
   A test file that exists for a deviation (an expired invite, an unknown portal link) is a
   cell someone already thought worth testing.
4. **Decisions.** At each screen ask what a person can do other than the intended thing:
   enter something wrong, stop half-way, press twice, go back, leave. Keep the ones a real
   customer would plausibly do.
5. **The outside world.** Where the product waits on something it does not control (a card
   network, a mobile connection, an AI provider, an email) add a `by: "world"` state with
   the normal outcome and each fault.
6. **Money, data, access, law.** Walk the map once more asking only: where could this
   expose or lose a customer's data, money or access, and where does the law or a contract
   require something? Rank those cells `exposed` or `legal`.

## The format

```json
{
  "schema": "proving-ground.world/1",
  "product": "sample-job-desk",
  "title": "Sample Job Desk",
  "label": "shown as a banner on every console; say what the reader must not assume",
  "traits":   { "experience": { "novice": 0.4, "seasoned": 0.6 } },
  "phrases":  { "novice": "New to this kind of software and unsure of the steps." },
  "personas": { "owner": { "name": "Owner", "label": "...", "about": "...", "start": "S1",
                           "share": 0.5, "fixed": ["desktop"] } },
  "states": {
    "S2": { "title": "Sign-up form", "section": "auth", "surface": "/signup",
            "context": "What is on the screen, for the Jev card.",
            "options": {
              "ok":         { "label": "Fills the form correctly and submits once", "to": "S3",
                              "weight": 80, "rank": "core" },
              "bad_number": { "label": "Types the business number with a digit missing",
                              "to": "S2", "weight": 12, "kind": "deviation", "rank": "core",
                              "bias": { "novice": 2.0 },
                              "consequence": "The form should say which field is wrong." },
              "leave":      { "label": "Gives up on the form", "to": "end:left",
                              "weight": 3, "kind": "exit" } } },
    "end:left": { "title": "Left before finishing", "end": "lost" }
  }
}
```

`assets/sample-world/world.json` is a complete small example. `lab.py validate` names every
problem in a file; fix them all before anything else.

## Options, kinds and ranks

An option that needs the product to respond correctly is a **cell**, written `state/option`.

| Field | Meaning |
|---|---|
| `label` | What the person does, or what happens, in plain words. Shown everywhere. |
| `to` | The state reached when the product handles it. |
| `on_fail` | Where the customer ends up when it does not. Default `end:blocked`. |
| `weight`, `bias` | The prior chance of this option, and multipliers for trait values or fixed tags. Assumptions until Jev or observed behaviour replaces them. |
| `kind` | `intended`, `deviation` (a person doing something else), `exit` (leaving; nothing to prove), `fault` (the world misbehaving; only in a `by: "world"` state). |
| `rank` | gauntlet-ship's ship-blocking rank: `exposed` (data, money or access exposed, lost or wrongly charged), `legal` (cannot legally or contractually be sold), `core` (a paying customer cannot complete the core job), `undetected` (a failure nobody would see), `other`. |
| `impact` | `blocks` (default) or `degrades`: the customer carries on, worse off. |
| `prove` | `false` when choosing this needs nothing from the product. Default: false only for exits. |
| `consequence` | What should happen next, written from the product's rules. Printed on the Jev card, so Jev never has to guess an outcome. |
| `tests` | Test files believed to exercise the cell. A pointer for the next agent, not evidence. |
| `keys` | Evidence keys that map recorded results to this cell (see below). |

End states carry `"end"`: `goal`, `lost` (the customer chose to leave) or `blocked`.

## Personas and traits

A persona is a role with a starting state and a `share` of the crowd. `traits` are axes with
shares; each simulated person draws one value per axis, and a persona may reweight an axis.
Trait values are unique across axes so that `bias` can name them. `fixed` tags are constant
for a persona. `phrases` turns a trait value into the sentence a Jev card uses.

Use traits for the things that change behaviour and that you can later measure: experience,
device, connection quality, size of business. Do not add a trait no option is biased by.

## Tying evidence to cells

Recorded results reach a cell in one of three ways, tried in this order:

1. The result names it: a `cell` field on a walkthrough line, a Playwright annotation
   `{ type: "cell", description: "S2/double_submit" }`, or a tag `@cell:S2/double_submit`.
2. An option lists the result's key under `keys` (a walkthrough step id such as `"O4"`).
3. The key is a state id and that state has an option called `ok`.

Results that reach no cell are reported as unmapped and count for nothing. That is the
prompt to map them, not to drop them.

## The bar and the stated chances

`bar.gates` replaces the default gates (see `scripts/pglab/gates.py` for the kinds). Leave it
out to use the defaults. `p_works` sets the chance an unknown cell works in the expected
scenario: `{"stale": 0.9, "untested": 0.6, "unmeasured": 0.6, "flaky": 0.5}` by default.
These are assumptions and the console labels them so.

## Size, and when to split

A journey is usually 8 to 20 states and a product 30 to 80, with two to four options at a
decision state. Past about 150 states the file stops being reviewable: give each persona
its own world file and run a cycle for each. Fewer than five states means the map is a
checklist, not a map; go back to step 4.

## Checks before you rely on it

- `lab.py validate` exits 0 with no warnings (a warning means a state nobody can reach).
- `lab.py cycle --surfaces <routes file>` shows the map gate as PASS, or lists what is off it.
- Someone who knows the product has read the labels and the ranks. A persona's journey that
  surprises them is wrong.
