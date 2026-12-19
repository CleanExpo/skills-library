# Install the shared status line into Windows-side Claude Code. Idempotent.
# usage: powershell -NoProfile -File install.ps1   (statusline.py must sit next to this file)
$ErrorActionPreference = 'Stop'
$src = Join-Path $PSScriptRoot 'statusline.py'
$cfg = if ($env:CLAUDE_CONFIG_DIR) { $env:CLAUDE_CONFIG_DIR } else { Join-Path $env:USERPROFILE '.claude' }
$py = (Get-Command python -ErrorAction Stop | Where-Object { $_.Source -notlike '*WindowsApps*' } | Select-Object -First 1).Source
if (-not $py) { $py = 'C:\Program Files\Python311\python.exe' }
Copy-Item $src (Join-Path $cfg 'statusline.py') -Force
$s = Join-Path $cfg 'settings.json'
Copy-Item $s "$s.bak-statusline-$(Get-Date -Format yyyyMMdd-HHmmss)"
$cmd = '"' + $py + '" "' + (Join-Path $cfg 'statusline.py') + '"'
$env:SL_SETTINGS = $s; $env:SL_CMD = $cmd   # env vars, not arguments: PowerShell mangles quotes in native args
& $py -c "import json,os; p=os.environ['SL_SETTINGS']; d=json.load(open(p,encoding='utf-8')); d['statusLine']={'type':'command','command':os.environ['SL_CMD'],'padding':0,'refreshInterval':5}; t=p+'.tmp'; json.dump(d,open(t,'w',encoding='utf-8'),indent=2); os.replace(t,p)"
"OK $cfg -> $cmd"
