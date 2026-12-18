# Lessons: one entry per failure kind (UNI-3365)
Never reword a refused command and retry; never route around a safeguard. Detail: skills/handover-commands/references/accepted-forms.md. Weekly count: scripts/weekly-failure-review.py.
### K-A Handover commands name no machine, use ~ paths
- fix: run skills/handover-commands/scripts/check_handover_cmd.py before handing over
- test: skills/handover-commands/scripts/test_check_handover_cmd.py
- status: fixed
- matches: none
### K-B1 Multiline or $(...) git/gh refused
- fix: put the commands in a script file and run it
- test: skills/pr-release-gate/tests/test_pr_release_gate.py
- status: fixed
- matches: pr_release_gate::multi|titu|Git/PR|/PR <c>|bidden
### K-B2 gh pr with --repo, or cd then gh, refused
- fix: run from the PR's own worktree folder, no --repo
- test: skills/pr-release-gate/tests/test_pr_release_gate.py
- status: fixed
- matches: pr_release_gate::--repo|target.{0,12}(repo|<c>)|explicit<c>|explicit repository|literal|ogni
### K-B3 Local merge reserved
- fix: no git merge; to take main use take-main (update-branch.md), else K-A; card refusals
- test: skills/pr-release-gate/tests/test_behind_main_receipt.py
- status: partial
- matches: phone_pretooluse_gate::
### K-B4 Secrets gate: transcript reads, vendor names in typed text
- fix: list the session tasks/ folder for ids; carry vendor-name text in a file
- test: tests/test_cloud_secrets_gate.py
- status: partial
- matches: cloud_secrets_gate::
### K-B5 rm inside a shell script refused
- fix: keep removal out of scripts and batches
- test: none: built-in check
- status: rule-only
- matches: none
### K-C Acting on remembered PR state
- fix: gh pr view N first; MERGED, CLOSED or other head: stop; ready only on pr_merge_ready.py PR_MERGE_READY
- test: none: rule only
- status: rule-only
- matches: none
### K-D Same review-finding kind returns
- fix: founder rule in CLAUDE.md: fix the design, keep a kind table
- test: none: founder rule
- status: rule-only
- matches: none
### K-E Review tool took an unfinished review as PASS (UNI-3355)
- fix: a PASS leaving coverage-ledger or 2+ desk items N/A is refused; a run refuses to start over a leftover report
- test: skills/pr-release-gate/tests/test_unfinished_review.py
- status: fixed
- matches: none
### K-F Release gate: stale receipt or checks unfinished
- fix: re-issue the receipt after the last commit; wait for GitHub checks on that head
- test: none: gate works as designed
- status: rule-only
- matches: pr_release_gate::stale|in_progress|refused until|advisory|Publication|no GitHub Actions run
### K-G Handed Phill a step that was never tested at his end (19/12/2026)
- what happened: told Phill to open iCloud Drive > Documents > work-queue-macbook on the MacBook; the folder was written on the Mac Mini only, nobody checked it synced, and the MacBook is on a different iCloud account. He hunted for a folder that could not exist.
- fix: before any step goes to Phill, run it end to end from the receiving side, or prove arrival with a read from a second place (for a shared folder or repo: list it from the other machine or via the API). If the receiving end can't be checked, say "UNTESTED at your end" and use a channel that can be checked (GitHub branch confirmed by gh api).
- test: none: rule only
- status: rule-only
- matches: none
### K-H One queue job blocked every other job for 2 hours (19/12/2026)
- what happened: a job with no REPO header took the shared lane at 06:47; the runner's _shared_ claim held back every other job, so the top-priority CARSI CEC job never started.
- fix: queue-runner.sh lets jobs that name a REPO run beside a shared-lane job; a job must name a REPO unless it really touches everything
- test: fake shared-lane job plus a REPO job; the REPO job must start in the same scan (fails on the old runner)
- status: partial (fix in progress on the Mac Mini, Linear UNI-4113)
- matches: none
### K-I Jobs ran 2+ hours, stalled or silent, and nobody noticed (19/12/2026)
- what happened: 15-push-uni-4100 (141 min) and 14-push-runners-tradehall (125 min) ended with no status line; the only check was a person looking
- fix: the runner flags a job whose log hasn't grown in 20 minutes; past 2x its normal time it is stopped and requeued once, then parked with evidence. An hourly supervisor scheduled task rewrites stuck job prompts at the cause.
- test: fake job that sleeps and writes nothing must be flagged within 20 minutes (fails on the old runner)
- status: partial (Linear UNI-4113)
- matches: none
