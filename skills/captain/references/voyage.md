# The proof block on a card

One fenced `captain` JSON block in the card description. Save it as `item.json` next to its evidence files
and run `captain.py stage item.json`. Leave out what does not exist yet. Never write what was not observed.

```json
{
  "id": "RA-0000", "goal": "the named goal it belongs to",
  "idea": "in Phill's words", "who": "the person it helps", "result": "what they can do afterwards",
  "acceptance": ["one check per line"],
  "live_check": ["one step per line, as a customer on the live site"],
  "site": "https://the-real-live-address", "touches": ["app/inspections", "lib/billing/credits.ts"],
  "go": {"by": "founder", "answer": "yes", "words": "his words", "source": "chat link and date", "for": "stamp", "scope": ["app"]},
  "builder_family": "anthropic", "high_risk": true,
  "head": "full 40-character commit", "changed": ["every file the commit changes"],
  "tests": {"sha": "head", "passed": true, "evidence": {"path": "tests.log", "sha256": "..."}},
  "tests_without": {"sha": "head", "passed": true, "evidence": {"path": "tests-without.log", "sha256": "..."}},
  "simulation": {"sha": "head", "passed": true, "target": "product",
                 "evidence": {"path": "sim.log", "sha256": "..."}},
  "review": {"sha": "head", "passed": true, "family": "openai", "evidence": {"path": "review.json", "sha256": "..."}},
  "second_review": {"sha": "head", "passed": true, "family": "google", "evidence": {"path": "review2.json", "sha256": "..."}},
  "merge": {"sha": "from captain.py release", "head": "from captain.py release", "changed": "from captain.py release"},
  "live": {"sha": "commit the live site reports", "contains": "from captain.py release",
           "evidence": {"path": "live-walk.log", "sha256": "..."}},
  "accepted": {"by": "founder", "answer": "yes", "words": "his words", "source": "grill link and date", "for": "stamp"},
  "claimed_by": "session name", "needs": "spend",
  "attempts": [{"stage": "tested", "approach": "short name", "failure": "what happened", "fault": "only for a live fault: its name"}]
}
```

- **Stamps.** `captain.py stamp item.json go` (or `accept`) prints the fingerprint for `for`. Take it before asking
  Phill, and show him what it covers. If the plan or release changes, the stamp no longer matches and his yes no
  longer counts. A yes for a whole goal also carries `scope`, the parts of the product he was told it
  covers, and uses `stamp item.json goal`; work outside that scope needs its own yes. Copy his own words exactly.
  The whole reply must be a plain yes. "Yes, but..." or "is it done?" means go back to him.
- **Evidence** is written by the tool, not by hand: `captain.py prove item.json PROOF COMMIT TIMES -- COMMAND`. PROOF is
  `tests`, `tests-without`, `simulation`, `review`, `second-review` or `live` (for `live`, COMMIT is what the live site
  reports). It runs the command and records a pass only if every run exits 0. A run that passes its one-hour limit is a
  failure. Copy `passed` and `evidence` from what it prints.
- **Only that commit's code.** It refuses if the checkout is not that commit, or holds an edited file or a file in no
  commit. The card's own file and its evidence may sit there; keep other notes outside the checkout. Files git ignores,
  such as installed packages, are not compared, so install them fresh from the lockfile.
- **Seen failing is a run, not a word.** Put back the product files as they were before the change, leaving its tests:
  `git checkout $(git merge-base origin/main HEAD) -- FILES` (`git rm` a file the change added). Then run
  `prove item.json tests-without HEAD_COMMIT 1 -- COMMAND` with the same command as `tests`. It passes only if that
  command fails. The log names the files put back. Restore them with `git checkout HEAD -- FILES`. Not needed when only
  documents changed.
- **The latest run decides.** The tool keeps `<card id>-latest.json` beside the evidence files. An older pass stops
  counting once the same check is run again on the same commit. Keep that file with the logs: without it nothing counts.
- **The changed files come from git.** `prove tests` records what the commit changes from `origin/main`, so fetch first.
  `changed` on the card must match it exactly, with both the old and new name of a moved file.
- Simulation runs 3 times, and all three must agree. A review log must hold the reviewer's own `VERDICT: PASS`.
  The reviewer opens the files; the tool cannot spot a good forgery.
- **The file carries the plan's stamp**, so a changed plan puts every proof out of date, even under a yes for the goal.
- **Every check is shown, by name.** `captain.py checks item.json` lists the short name of each acceptance check and live
  step. The simulation prints `captain-check <name> pass` for each, in order, and the live walk does the same. Write the
  name into the script beside the step it performs: if the step's wording changes, the name changes and the script must too. The live walk
  also reads the site's error log for the time since release and prints `captain-new-errors 0`, or the number,
  and prints `captain-site <address it really opened> <commit that address reported>`. A preview does not count. Anything other than `pass` fails the stage.
  Results are read from that file. A "pass" typed on the card counts for nothing.
- Simulation is skipped only when every changed file is `README.md`, `CHANGELOG.md` or under `docs/` ending `.md`.
  `.mdx` pages run as code and skill files steer agents, so both are tested. Nobody can declare it unnecessary.
- The two reviewers come from two families, and neither is the builder's.
- Two reviewers are required for every change to code. `high_risk: false` drops the second one only when every changed file
  is a document, by the same list as the simulation rule. Money, sign-in, permissions, personal data,
  database changes and AI cost are always high risk, so never write `false` for them. The repository's own tier wins if it is stricter.
- `needs` is set only while the item waits on: spend, credentials, production-data, customer-message. Merge and accept
  are worked out from the proof, so never write them here.
- Find out which host really serves the domain before reading its commit. A preview site is not the live site.
- Walk the live check read-only, or with a test account and test-mode payment. Never with a customer's data.

# The estate file for `captain.py next`

```json
{"me": "this session", "items": [], "wip_limit": 3,
 "live_faults": [{"id": "RA-0000", "what": "the fault", "needs": null}],
 "repeats": [{"kind": "K-B1", "count": 1039, "claimed_fixed": true, "attempts": []}]}
```

Give `items` one entry per open card. All three lists are required. If a source could not be read, leave its list out:
the command then answers UNKNOWN, which is correct. An empty list means it was read and there was nothing.
