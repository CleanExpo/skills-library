# File shapes

You write these in the run folder `D`. `tandem.py` validates them and writes the Astra versions.

It numbers its own records (`lock-1.json`, `challenge-astra-2.json`, `finish-3.json`). The newest `lock` and
`finish` count; every attack and look counts. It never overwrites or deletes a file it finds: a name already
taken stops the command or moves it to the next number.

**proposal-claude.json** - at least one assumption, one test and fifteen next moves

    {"session": "<id of the subagent that wrote it>",
     "approach": "...", "alternative": "...", "why_not_alternative": "...",
     "assumptions": [{"claim": "...", "how_to_disprove": "..."}],
     "failure_cases": ["..."],
     "tests": ["a check that could prove this plan wrong"],
     "next_moves": [{"move": "...", "caused_by": "...", "prepare_now": "..."}]}

**ledger.json** - a list, one line per item

    {"id": "D1", "kind": "disagreement", "topic": "...", "status": "open|resolved",
     "decision": "...", "evidence": "file:line, or the command and what it printed"}

| kind | extra field |
|---|---|
| `disagreement`, `shared-assumption` | none |
| `defect` | `regression_test`: test path, or `none: <reason>` |
| `unchecked` | `covers`: the criterion id the attacker could not test; `head` and `lock`: the commit and lock you proved it on; `evidence`: your own proof. New commit or lock, new proof |
| `dismissed` | `covers`: the fault's `F-...` id, from an attack or a look, as the script printed it; `head`, `lock`; `evidence`: what you ran that shows it is wrong or unrealistic. P0 also needs `"approved_by": "Phill"`, only after he has said yes. Finish lists every one for the report |
| `test-change` | `covers`: path of a test added during this job and later edited or removed; `head`; `evidence`: why it is not weaker |

**build-claude.json** (a later repair by another session adds `build-claude-2.json`; never replace one) - `{"builder": "claude", "sessions": ["<every Claude session that changed the code>"]}`. If Claude
repaired a failed Astra attempt, add `"took_over": ["build-astra-1.json"]`.

**challenge-claude.json** (every later one is numbered: `challenge-claude-2.json`, `-3`; never replace one) - written by a fresh Claude subagent that neither planned nor built

    {"by": "claude", "session": "<its id>", "lock": "<lock value printed by T lock>",
     "base": "<base commit from lock>", "head": "<commit>",
     "requirements": [{"id": "<every Done criterion id>", "status": "holds|broken|not-checked", "how": "..."}],
     "checks_run": [{"what": "...", "result": "passed|failed|could-not-run", "observed": "..."}],
     "files_reviewed": ["every path from git -c core.quotepath=false diff --name-only base head"],
     "findings": [{"severity": "P0|P1|P2", "what": "...", "proof": "command or steps", "observed": "..."}],
     "not_checked": ["..."]}

P0: data, money, access or security. P1: a required behaviour is broken. P2: everything else,
including faults that need values this product would never realistically meet.

Brief for that subagent: "Try to break base..head in a throwaway copy. Read the whole diff, test
inputs the existing tests miss, report only what you can demonstrate. Finding nothing is a good answer
if you tried." Give it the spec, the criteria and the shape above, not the builder's reasoning.
