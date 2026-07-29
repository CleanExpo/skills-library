# estate-sync (Windows) - propagate skills-library updates in BOTH directions.
# Runs via Task Scheduler every 15 min (install-task.ps1). Trunk-based: main only;
# feature branches are fetched but never disturbed. Conflicts abort + skip push.
$ErrorActionPreference = 'Continue'
# Test-only override. Task Scheduler never sets this, so production is unchanged.
$repo = if ($env:ESTATE_SYNC_REPO) { $env:ESTATE_SYNC_REPO } else { Join-Path $env:USERPROFILE '.claude' }
$logDir = Join-Path $repo 'logs'
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$log = Join-Path $logDir 'estate-sync.log'
# A session actively editing the estate must not have its work swept into a
# "chore(sync)" commit. Both overridable for tests only, mirroring estate-sync.sh.
$quietSecs = if ($env:ESTATE_SYNC_QUIET_SECS) { [int]$env:ESTATE_SYNC_QUIET_SECS } else { 300 }
$holdMaxSecs = if ($env:ESTATE_SYNC_HOLD_MAX_SECS) { [int]$env:ESTATE_SYNC_HOLD_MAX_SECS } else { 3600 }
$hold = Join-Path $repo '.estate-sync-hold'
function Log($m) { "[{0}] {1}" -f (Get-Date -Format 'dd/MM/yyyy HH:mm:ss'), $m | Add-Content $log }
function AgeSecs($path) { [int]((Get-Date) - (Get-Item $path).LastWriteTime).TotalSeconds }

Set-Location $repo
git fetch origin main --quiet 2>> $log
if ($LASTEXITCODE -ne 0) { Log 'FAIL: fetch'; exit 1 }

$branch = git branch --show-current
if ($branch -ne 'main') { Log "skip: on branch $branch (session working) - fetched only"; exit 0 }

git pull --rebase --autostash origin main --quiet 2>> $log
if ($LASTEXITCODE -ne 0) {
  git rebase --abort 2>$null
  Log 'CONFLICT: pull --rebase failed - manual reconcile needed; push skipped'
  exit 1
}

# A tracked deletion is unresolved estate drift, not an in-sync state. Fail closed
# before staging or pushing anything; restoration/removal requires deliberate review.
$deleted = @(git diff --name-only --diff-filter=D HEAD -- 2>> $log)
if ($LASTEXITCODE -ne 0) {
  Log 'FAIL: tracked deletion health check'
  exit 1
}
if ($deleted.Count -gt 0) {
  Log 'HEALTH: tracked deletion(s) present - manual reconcile needed; push skipped'
  $deleted | ForEach-Object { Log "tracked deletion: $_" }
  exit 1
}

# An explicit hold beats any heuristic: a session that knows it is mid-task takes it
# and the timer stays off its work. Capped by age so a crashed session cannot wedge the
# estate out of sync indefinitely.
if (Test-Path $hold) {
  $holdAge = AgeSecs $hold
  if ($holdAge -lt $holdMaxSecs) {
    Log ("skip: hold held for {0}s (<{1}s) - session working; nothing staged" -f $holdAge, $holdMaxSecs)
    exit 0
  }
  Log ("hold is stale ({0}s >= {1}s) - ignoring it and syncing" -f $holdAge, $holdMaxSecs)
}

# Quiescence. `git add .` below sweeps whatever is on disk at this instant, so a file
# written seconds ago by a running session becomes a chore(sync) commit - the change
# lands under a message that explains nothing and the author's own commit finds nothing
# left to record. Observed twice on 2026-07-29. Skipping the whole cycle rather than the
# recent files is deliberate: staging a subset would commit a partial change set.
# `seen` is the sentinel, not the age - a file written in the same second has age 0, and
# using 0 to mean "nothing measured" would disable the guard for the freshest edit.
$seen = $false; $newest = 0; $recent = ''
foreach ($line in @(git status --porcelain 2>> $log)) {
  if ($line.Length -le 3) { continue }
  $f = $line.Substring(3)
  $full = Join-Path $repo $f
  if (-not (Test-Path $full)) { continue }
  $a = AgeSecs $full
  if ((-not $seen) -or ($a -lt $newest)) { $newest = $a; $recent = $f; $seen = $true }
}
if ($seen -and ($newest -lt $quietSecs)) {
  Log ("skip: {0} changed {1}s ago (<{2}s) - session may be mid-edit; nothing staged" -f $recent, $newest, $quietSecs)
  exit 0
}

# Never stage deletions (symlinked-away dirs read as deleted) nor symlinks
git add --ignore-removal . 2>> $log
# Never stage symlinks (they carry machine-absolute targets)
git diff --cached --name-only | ForEach-Object {
  $p = Join-Path $repo $_
  if ((Test-Path $p) -and ((Get-Item $p -Force).LinkType)) { git restore --staged $_; Log "unstaged symlink: $_" }
}
# Pull .github changes down, but never auto-commit executable CI configuration.
git diff --cached --quiet -- .github 2>$null
if ($LASTEXITCODE -ne 0) {
  git restore --staged .github 2>> $log
  if ($LASTEXITCODE -ne 0) {
    Log 'FAIL: could not unstage .github; commit and push skipped'
    exit 1
  }
  Log 'skipped .github (CI config must be committed deliberately, not auto-synced)'
}
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
  git commit --quiet -m ("chore(sync): {0} auto-sync {1}" -f $env:COMPUTERNAME, (Get-Date -Format 'dd/MM/yyyy HH:mm:ss')) 2>> $log
  Log 'committed local changes'
}
$ahead = git log origin/main..main --oneline 2>$null
if ($ahead) {
  git push origin main --quiet 2>> $log
  if ($LASTEXITCODE -eq 0) { Log 'pushed to origin/main' } else { Log 'FAIL: push (retry next cycle)'; exit 1 }
}
Log 'ok: in sync'
