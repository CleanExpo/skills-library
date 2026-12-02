# Auto-publish of earned receipts

`scripts/receipt_autopublish.py` (launchd, every 2 minutes) runs `publish` for a green PR whose
receipt this machine holds, so a PR does not sit BLOCKED when nobody re-ran it (Unite-Group #1247,
skills-library #131, RestoreAssist #2543).

## One receipt-reader policy

`RECEIPT_DESCRIPTION` is the shared full-description predicate for autopublish and
final readiness, including the shepherd and merge controller. Reviewer identities
come from `lane_registry.py`: enabled owned-subscription CLI lanes with binary
credentials and shell or file-review capability. Unknown, disabled, API/metered and
incapable lanes do not count. The registry is a statically visible dependency of
the Tier 1 merge machinery, so its policy cannot authorise its own automatic merge.

The status retains the actual reviewer and 12-character report digest. The release
gate must first admit a genuine independent exact-head/base review under the
applicable B2 or B5 process; parsing a status never establishes that admission.
Only the latest successful status from the authenticated publisher counts.
Readiness additionally requires matching listed/combined reads, CI, resolved
threads and the normal human ready/merge boundary. A foreign or malformed status
never substitutes for a review. Historical disabled-lane labels remain history.

## Which repos it checks

Repos are discovered, not hand-listed. Unite-Group and skills-library are always checked. Any other
repo is found from the git checkouts and linked worktrees under `~/.claude`, `~/*`,
`/Volumes/Mini Mini 2T Storage/code/*`, `/Volumes/MacBook SSD EXT/agent-work/*`,
`/Volumes/MacBook SSD EXT/claude-worktrees/*`, the Unite-Group worktree roots, and any paths in
`RECEIPT_AUTOPUBLISH_ROOTS` (`os.pathsep`-separated), grouped by `origin` URL.

A discovered repo is asked about on GitHub only while one of its worktrees here holds a
`pr-release-gate.json` receipt, and only when `pr_release_gate.py`'s own `publication_policy`
(classic protection plus repository/organisation rulesets) says `main` requires
`nexus/release-receipt`; otherwise it is skipped.

## Names and failures

Every repo name (origin URLs, `RECEIPT_AUTOPUBLISH_REPO`, `_THREAD_REPOS`, `_EXCLUDE`) goes through
one strict github.com parser; an unparseable name is dropped (excluded names fail closed). A broken
checkout root is logged, makes the pass exit 1, and never stops the other repos.

## Excluded repos

`CleanExpo/CCW-CRM` is excluded (founder lock, 13/11/2026): it is dropped before any `gh` call and
cannot be publish-targeted, including through `RECEIPT_AUTOPUBLISH_REPO`. The floor is the
`EXCLUDED_REPOS` constant; `RECEIPT_AUTOPUBLISH_EXCLUDE` (comma-separated `owner/repo`) can add to
it, never remove from it. `RECEIPT_AUTOPUBLISH_REPO` still means that one repo only.
