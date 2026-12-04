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
### K-C Acting on remembered state (PR already merged)
- fix: read live state first: gh pr view N --json state,isDraft,headRefOid,mergeStateStatus; MERGED, CLOSED or other head: stop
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
### K-G Branch queued on a red main (CARSI, 5/12/2026)
- fix: issue and preflight read main's push CI first and refuse a red main; a branch that repairs main waives it with --allow-red-base <sha> --red-base-reason, recorded in the receipt
- test: skills/pr-release-gate/tests/test_base_ci_red.py
- status: fixed
- matches: pr_release_gate::is red|Fix main first
