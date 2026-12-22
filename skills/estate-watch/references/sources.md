# Sources for estate-watch

Read 18/12/2026. Each line names what the code relies on. UNVERIFIED means the fetched page
did not state it and the behaviour was observed instead.

| Claim the code relies on | Source | Status |
|---|---|---|
| Check runs for a ref: `GET /repos/{o}/{r}/commits/{ref}/check-runs`, `per_page` max 100, `filter=latest\|all`, `check_name` filter, `app.slug`, `check_suite.id` | https://docs.github.com/en/rest/checks/runs?apiVersion=2022-11-28#list-check-runs-for-a-git-reference | Confirmed (fields); `conclusion` list for the list response UNVERIFIED, read defensively |
| Annotations: `annotation_level` (notice, warning, failure), `message`, `title` | https://docs.github.com/en/rest/checks/runs?apiVersion=2022-11-28#list-check-run-annotations | Fields confirmed; endpoint observed working on CleanExpo/ATO check run 151075672616 |
| Combined status is failure if any context reports error or failure; statuses `per_page` max 100 | https://docs.github.com/en/rest/commits/statuses?apiVersion=2022-11-28 | Confirmed |
| Repository secrets endpoint lists secrets "without revealing their encrypted values" (name, created_at, updated_at) | https://docs.github.com/en/rest/actions/secrets?apiVersion=2022-11-28 | Confirmed |
| Workflow runs: `branch`, `event`, `status`, `head_sha`, `exclude_pull_requests`, `check_suite_id`; logs via a 302 redirect that expires after one minute | https://docs.github.com/en/rest/actions/workflow-runs?apiVersion=2022-11-28 | Confirmed; `event=schedule` value UNVERIFIED on the page, observed in run data |
| `GET /users/{u}/repos` "Lists public repositories"; `GET /user/repos` with `affiliation=owner` includes private ones | https://docs.github.com/en/rest/repos/repos?apiVersion=2022-11-28 | Confirmed; CleanExpo is a User account (`gh api users/CleanExpo`), 83 owned, 29 private |
| Actions included usage is a monetary amount; without a payment method "usage is blocked once you use up your quota"; a reached budget blocks GitHub-hosted runners; standard runners on public repositories are free | https://docs.github.com/en/billing/concepts/product-billing/github-actions and https://docs.github.com/en/billing/tutorials/set-up-budgets | Confirmed in substance; dollar amounts per plan UNVERIFIED |
| Text of a budget-blocked job: "The job was not started because an Actions budget is preventing further use." | Observed on CleanExpo/ATO check run 151075672616 annotation, 18/12/2026 | Not in GitHub docs (UNVERIFIED there); the older "spending limit needs to be increased" wording is matched too |
| `StartCalendarInterval` runs a job missed during sleep on wake, coalescing several; a job missed while powered off waits for the next time | `man launchd.plist` (local) and https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/ScheduledJobs.html | Confirmed |
| `RunAtLoad` launches once when loaded; `StandardOutPath` creates the file | `man launchd.plist` (local) | Confirmed |

WebFetch returns a model-summarised page; quotes above were not byte-compared with the page.
