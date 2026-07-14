# estate-sync (Windows) — propagate skills-library updates in BOTH directions.
# Runs via Task Scheduler every 15 min (install-task.ps1). Trunk-based: main only;
# feature branches are fetched but never disturbed. Conflicts abort + skip push.
$ErrorActionPreference = 'Continue'
$repo = Join-Path $env:USERPROFILE '.claude'
$logDir = Join-Path $repo 'logs'
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$log = Join-Path $logDir 'estate-sync.log'
function Log($m) { "[{0}] {1}" -f (Get-Date -Format 'dd/MM/yyyy HH:mm:ss'), $m | Add-Content $log }

Set-Location $repo
git fetch origin main --quiet 2>> $log
if ($LASTEXITCODE -ne 0) { Log 'FAIL: fetch'; exit 1 }

$branch = git branch --show-current
if ($branch -ne 'main') { Log "skip: on branch $branch (session working) — fetched only"; exit 0 }

git pull --rebase --autostash origin main --quiet 2>> $log
if ($LASTEXITCODE -ne 0) {
  git rebase --abort 2>$null
  Log 'CONFLICT: pull --rebase failed — manual reconcile needed; push skipped'
  exit 1
}

# Never stage deletions (symlinked-away dirs read as deleted) nor symlinks
git add --ignore-removal . 2>> $log
# Never stage symlinks (they carry machine-absolute targets)
git diff --cached --name-only | ForEach-Object {
  $p = Join-Path $repo $_
  if ((Test-Path $p) -and ((Get-Item $p -Force).LinkType)) { git restore --staged $_; Log "unstaged symlink: $_" }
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
