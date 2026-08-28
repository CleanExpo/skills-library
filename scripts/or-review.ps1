# or-review.ps1 — independent (non-Claude) code review via OpenRouter.
# Usage: .\or-review.ps1 -Path <file> [-Model openai/gpt-5.5] [-Context "..."]
# Prints the reviewer's raw findings. Never awards a score by design.
param(
  [Parameter(Mandatory=$true)][string]$Path,
  [string]$Model = "qwen/qwen3.8-max",
  [string]$Context = "",
  [int]$MaxTokens = 16000
)

$k = $env:OPENROUTER_API_KEY
if (-not $k) { $k = [System.Environment]::GetEnvironmentVariable("OPENROUTER_API_KEY","User") }
if (-not $k) {
  foreach ($p in @("$env:USERPROFILE\.claude\secrets\openrouter.key","$env:LOCALAPPDATA\hermes\.env","$env:LOCALAPPDATA\hermes\config.json","$env:USERPROFILE\Pi-CEO\.env")) {
    if (Test-Path $p) { $m = [regex]::Match((Get-Content $p -Raw), 'sk-or-v1-[A-Za-z0-9]+'); if ($m.Success) { $k = $m.Value; break } }
  }
}
if (-not $k) { Write-Error "No OpenRouter key found"; exit 1 }

if (-not (Test-Path $Path)) { Write-Error "No such file: $Path"; exit 1 }
# -Encoding UTF8 is load-bearing: PS 5.1's Get-Content defaults to the ANSI codepage for
# BOM-less files, which mojibakes em dashes/emoji/curly quotes before the reviewer sees them
# and produces phantom "garbled characters" findings.
$code = Get-Content $Path -Raw -Encoding UTF8

$sys = @"
You are a senior engineer doing adversarial code review. You did NOT write this code.
Report ONLY concrete defects. For each: the failure scenario (specific inputs/state ->
wrong output/crash), the file line, and why it is wrong.
Rules:
- Do NOT award a score. Do NOT say "looks good". Scores are forbidden.
- If you find nothing, say exactly: NO DEFECTS FOUND.
- Prefer 1 real defect over 5 speculative ones. Do not invent style nits.
"@

$user = "File: $Path`n$(if($Context){"Context: $Context`n"})`n``````n$code`n``````"

# max_tokens is load-bearing on reasoning models. qwen3.8-max spends completion
# tokens on an internal reasoning trace BEFORE it writes any content, so with no
# budget (or a small one) the call returns finish_reason=length and content="".
# Measured 2026-08-16 on a 171-line diff: max_tokens 3000 -> 11k chars of
# reasoning, 0 chars of content; 16000 -> still 0. A blank review is the
# dangerous failure here, because it reads exactly like "nothing found".
$body = @{
  model = $Model
  max_tokens = $MaxTokens
  messages = @(
    @{ role = "system"; content = $sys },
    @{ role = "user";   content = $user }
  )
} | ConvertTo-Json -Depth 8

$bytes = [System.Text.Encoding]::UTF8.GetBytes($body)
try {
  $r = Invoke-RestMethod -Uri "https://openrouter.ai/api/v1/chat/completions" `
        -Method Post -Headers @{Authorization="Bearer $k"; "Content-Type"="application/json"} `
        -Body $bytes -TimeoutSec 180
  $content = $r.choices[0].message.content
  $finish  = $r.choices[0].finish_reason
  # An empty review must never be mistaken for a clean review. If the model
  # burned its whole budget on reasoning, say so and exit non-zero — a caller
  # that treats silence as approval is exactly the anti-gate this script exists
  # to avoid being.
  if ([string]::IsNullOrWhiteSpace($content)) {
    Write-Error ("REVIEW UNUSABLE - reviewer returned no content " +
      "(model=$($r.model) finish_reason=$finish completion_tokens=$($r.usage.completion_tokens)). " +
      "This is NOT 'no defects found'. Raise -MaxTokens, shrink the input, or use a different -Model.")
    exit 1
  }
  Write-Output "=== REVIEWER: $($r.model) (finish=$finish) ==="
  Write-Output $content
} catch {
  Write-Error "Review call failed: $($_.Exception.Message)"
  exit 1
}
