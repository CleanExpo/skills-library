[CmdletBinding()]
param(
    [string]$ProjectDir,
    [string]$SourceRemote = "git@github.com:CleanExpo/nexus-task-bootstrap.git",
    [string]$SourceBranch = "main",
    [string]$CacheRoot,
    [string]$BootstrapRegistryPath,
    [ValidateRange(2, 20)]
    [int]$GitTimeoutSeconds = 7,
    [switch]$LibraryMode
)

$ErrorActionPreference = 'Stop'
$script:Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$script:MaxContextCharacters = 9000
$script:MaxManifestBytes = 32768
$script:MaxPayloadCount = 32
$script:MaxContextPathCount = 8
$script:MaxAggregatePayloadBytes = 262144
[Console]::OutputEncoding = $script:Utf8NoBom
$global:OutputEncoding = $script:Utf8NoBom

function Write-NexusJson {
    param([Parameter(Mandatory = $true)]$Value)
    $json = $Value | ConvertTo-Json -Depth 20 -Compress
    [Console]::Out.WriteLine($json)
}

function Write-NexusLog {
    param([string]$Root, [string]$Message)
    try {
        if (-not (Test-Path -LiteralPath $Root)) {
            New-Item -ItemType Directory -Path $Root -Force | Out-Null
        }
        $line = "{0}`t{1}" -f ([DateTime]::UtcNow.ToString("o")), $Message
        [System.IO.File]::AppendAllText((Join-Path $Root "bootstrap.log"), $line + [Environment]::NewLine, $script:Utf8NoBom)
    } catch {
        # Logging must never block a task.
    }
}

function ConvertTo-ProcessArguments {
    param([string[]]$Values)
    $quoted = foreach ($value in $Values) {
        if ($null -eq $value) { '""'; continue }
        '"' + ($value -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
    }
    return ($quoted -join ' ')
}

function Invoke-BoundedProcess {
    param(
        [Parameter(Mandatory = $true)][string]$FileName,
        [Parameter(Mandatory = $true)][string[]]$ArgumentValues,
        [string]$WorkingDirectory,
        [int]$TimeoutSeconds = 7
    )

    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $FileName
    $startInfo.Arguments = ConvertTo-ProcessArguments $ArgumentValues
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $startInfo.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    if ($WorkingDirectory) { $startInfo.WorkingDirectory = $WorkingDirectory }
    $startInfo.EnvironmentVariables["GIT_TERMINAL_PROMPT"] = "0"
    $startInfo.EnvironmentVariables["GCM_INTERACTIVE"] = "Never"
    $startInfo.EnvironmentVariables["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=$TimeoutSeconds"
    $startInfo.EnvironmentVariables["SSH_ASKPASS_REQUIRE"] = "never"
    $startInfo.EnvironmentVariables["LC_ALL"] = "C"

    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $startInfo
    try {
        if (-not $process.Start()) { throw "Process failed to start" }
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        $finished = $process.WaitForExit($TimeoutSeconds * 1000)
        if (-not $finished) {
            try { $process.Kill() } catch {}
            $process.WaitForExit()
            return [pscustomobject]@{ ExitCode = -1; StdOut = $stdoutTask.Result; StdErr = "Timed out"; TimedOut = $true }
        }
        return [pscustomobject]@{ ExitCode = $process.ExitCode; StdOut = $stdoutTask.Result; StdErr = $stderrTask.Result; TimedOut = $false }
    } catch {
        return [pscustomobject]@{ ExitCode = -1; StdOut = ""; StdErr = $_.Exception.Message; TimedOut = $false }
    } finally {
        $process.Dispose()
    }
}

function Get-GitExecutable {
    $command = Get-Command git.exe -ErrorAction SilentlyContinue
    if (-not $command) { $command = Get-Command git -ErrorAction SilentlyContinue }
    if (-not $command) { return $null }
    return $command.Source
}

function Invoke-NexusGit {
    param([string[]]$ArgumentValues, [string]$WorkingDirectory, [int]$TimeoutSeconds = 7)
    $git = Get-GitExecutable
    if (-not $git) {
        return [pscustomobject]@{ ExitCode = -1; StdOut = ""; StdErr = "Git not found"; TimedOut = $false }
    }
    return Invoke-BoundedProcess -FileName $git -ArgumentValues $ArgumentValues -WorkingDirectory $WorkingDirectory -TimeoutSeconds $TimeoutSeconds
}

function Get-GitHubRepositoryIdentity {
    param([string]$Remote)
    if (-not $Remote) { return $null }
    $value = $Remote.Trim()
    $patterns = @(
        '^(?i)https?://github\.com/(?<owner>[^/]+)/(?<repo>[^/]+?)(?:\.git)?/?$',
        '^(?i)ssh://git@github\.com/(?<owner>[^/]+)/(?<repo>[^/]+?)(?:\.git)?/?$',
        '^(?i)git@github\.com:(?<owner>[^/]+)/(?<repo>[^/]+?)(?:\.git)?$'
    )
    foreach ($pattern in $patterns) {
        if ($value -match $pattern) {
            return ("{0}/{1}" -f $Matches.owner, $Matches.repo).ToLowerInvariant()
        }
    }
    return $null
}

function Get-RemoteIdentity {
    param([string]$Remote)
    $github = Get-GitHubRepositoryIdentity $Remote
    if ($github) { return "github:$github" }
    try {
        $full = [System.IO.Path]::GetFullPath($Remote.Trim().TrimEnd('/', '\'))
        return "path:" + $full.ToLowerInvariant()
    } catch {
        return "raw:" + $Remote.Trim().TrimEnd('/', '\').ToLowerInvariant()
    }
}

function Get-Sha256Text {
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Text)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = $script:Utf8NoBom.GetBytes($Text)
        return ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant()
    } finally {
        $sha.Dispose()
    }
}

function Write-AtomicText {
    param([string]$Path, [string]$Content)
    $directory = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $directory)) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }
    $temp = Join-Path $directory (".{0}.{1}.tmp" -f ([System.IO.Path]::GetFileName($Path)), ([Guid]::NewGuid().ToString('N')))
    [System.IO.File]::WriteAllText($temp, $Content, $script:Utf8NoBom)
    Move-Item -LiteralPath $temp -Destination $Path -Force
}

function Test-RelativePayloadPath {
    param([string]$Path)
    if (-not $Path -or $Path.Contains('..') -or [System.IO.Path]::IsPathRooted($Path)) { return $false }
    if ($Path -notmatch '^[A-Za-z0-9._/-]+$') { return $false }
    $extension = [System.IO.Path]::GetExtension($Path).ToLowerInvariant()
    return $extension -in @('.md', '.json')
}

function Test-PortfolioRegistry {
    param([string]$RegistryText)
    try {
        $registry = $RegistryText | ConvertFrom-Json
        if ($registry.schemaVersion -ne 1 -or -not $registry.repositories) { return $false }
        $seen = @{}
        foreach ($repository in @($registry.repositories)) {
            $value = [string]$repository
            if ($value -notmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$') { return $false }
            $key = $value.ToLowerInvariant()
            if ($seen.ContainsKey($key)) { return $false }
            $seen[$key] = $true
        }
        return $seen.Count -gt 0
    } catch {
        return $false
    }
}

function Get-BlobText {
    param([string]$BareRepository, [string]$Commit, [string]$Path, [int]$TimeoutSeconds)
    $spec = "{0}:{1}" -f $Commit, $Path
    $result = Invoke-NexusGit -ArgumentValues @("--git-dir=$BareRepository", "show", $spec) -TimeoutSeconds $TimeoutSeconds
    if ($result.ExitCode -ne 0) { throw "Cannot read $Path at $Commit" }
    return $result.StdOut
}

function Get-BlobSize {
    param([string]$BareRepository, [string]$Commit, [string]$Path, [int]$TimeoutSeconds)
    $spec = "{0}:{1}" -f $Commit, $Path
    $result = Invoke-NexusGit -ArgumentValues @("--git-dir=$BareRepository", 'cat-file', '-s', $spec) -TimeoutSeconds $TimeoutSeconds
    if ($result.ExitCode -ne 0 -or $result.StdOut.Trim() -notmatch '^\d+$') { throw "Cannot size $Path at $Commit" }
    return [long]$result.StdOut.Trim()
}

function Test-Snapshot {
    param([string]$SnapshotPath, [string]$ExpectedManifestHash)
    try {
        $manifestPath = Join-Path $SnapshotPath 'manifest.json'
        if (-not (Test-Path -LiteralPath $manifestPath)) { return $null }
        if ((Get-Item -LiteralPath $manifestPath).Length -gt $script:MaxManifestBytes) { return $null }
        $manifestText = [System.IO.File]::ReadAllText($manifestPath)
        if ($ExpectedManifestHash -and (Get-Sha256Text $manifestText) -ne $ExpectedManifestHash.ToLowerInvariant()) { return $null }
        $manifest = $manifestText | ConvertFrom-Json
        if ($manifest.schemaVersion -ne 1 -or -not $manifest.payloads -or -not $manifest.registryPath -or -not $manifest.contextPaths) { return $null }
        if (@($manifest.payloads).Count -gt $script:MaxPayloadCount -or @($manifest.contextPaths).Count -gt $script:MaxContextPathCount) { return $null }
        $declared = @{}
        $aggregateLimit = 0L
        foreach ($payload in $manifest.payloads) {
            if (-not (Test-RelativePayloadPath $payload.path)) { return $null }
            $canonicalPath = ([string]$payload.path).ToLowerInvariant()
            if ($declared.ContainsKey($canonicalPath)) { return $null }
            if ([string]$payload.sha256 -notmatch '^[0-9a-fA-F]{64}$') { return $null }
            if ([int]$payload.maxBytes -lt 1 -or [int]$payload.maxBytes -gt 131072) { return $null }
            $aggregateLimit += [int]$payload.maxBytes
            if ($aggregateLimit -gt $script:MaxAggregatePayloadBytes) { return $null }
            $declared[$canonicalPath] = $true
            $payloadPath = Join-Path $SnapshotPath ($payload.path -replace '/', '\')
            if (-not (Test-Path -LiteralPath $payloadPath -PathType Leaf)) { return $null }
            $text = [System.IO.File]::ReadAllText($payloadPath)
            if ($script:Utf8NoBom.GetByteCount($text) -gt [int]$payload.maxBytes) { return $null }
            if ((Get-Sha256Text $text) -ne ([string]$payload.sha256).ToLowerInvariant()) { return $null }
        }
        if (-not (Test-RelativePayloadPath ([string]$manifest.registryPath))) { return $null }
        if (-not $declared.ContainsKey(([string]$manifest.registryPath).ToLowerInvariant())) { return $null }
        foreach ($contextPath in @($manifest.contextPaths)) {
            if (-not (Test-RelativePayloadPath ([string]$contextPath))) { return $null }
            if (-not $declared.ContainsKey(([string]$contextPath).ToLowerInvariant())) { return $null }
        }
        $registryPath = Join-Path $SnapshotPath (([string]$manifest.registryPath) -replace '/', '\')
        if (-not (Test-Path -LiteralPath $registryPath -PathType Leaf)) { return $null }
        if (-not (Test-PortfolioRegistry ([System.IO.File]::ReadAllText($registryPath)))) { return $null }
        return [pscustomobject]@{ Path = $SnapshotPath; Manifest = $manifest; ManifestText = $manifestText }
    } catch {
        return $null
    }
}

function Read-PointerSnapshot {
    param([string]$Cache, [string]$PointerName, [string]$ExpectedSourceIdentity, [string]$ExpectedBranch)
    try {
        $pointerPath = Join-Path $Cache $PointerName
        if (-not (Test-Path -LiteralPath $pointerPath)) { return $null }
        $pointer = [System.IO.File]::ReadAllText($pointerPath) | ConvertFrom-Json
        if ([string]$pointer.sha -notmatch '^[0-9a-f]{40,64}$') { return $null }
        if ([string]$pointer.sourceIdentity -ne $ExpectedSourceIdentity -or [string]$pointer.sourceBranch -ne $ExpectedBranch) { return $null }
        if ([string]$pointer.manifestSha256 -notmatch '^[0-9a-f]{64}$') { return $null }
        $snapshot = Test-Snapshot -SnapshotPath (Join-Path (Join-Path $Cache 'snapshots') ([string]$pointer.sha)) -ExpectedManifestHash ([string]$pointer.manifestSha256)
        if (-not $snapshot) { return $null }
        $snapshot | Add-Member -NotePropertyName Sha -NotePropertyValue ([string]$pointer.sha)
        $snapshot | Add-Member -NotePropertyName PromotedAt -NotePropertyValue ([string]$pointer.promotedAt)
        return $snapshot
    } catch {
        return $null
    }
}

function Get-LastKnownGoodSnapshot {
    param([string]$Cache, [string]$ExpectedSourceIdentity, [string]$ExpectedBranch)
    $current = Read-PointerSnapshot -Cache $Cache -PointerName 'current.json' -ExpectedSourceIdentity $ExpectedSourceIdentity -ExpectedBranch $ExpectedBranch
    if ($current) { return $current }
    return Read-PointerSnapshot -Cache $Cache -PointerName 'previous.json' -ExpectedSourceIdentity $ExpectedSourceIdentity -ExpectedBranch $ExpectedBranch
}

function Publish-Snapshot {
    param([string]$Cache, [string]$BareRepository, [string]$Commit, [string]$SourceIdentity, [string]$SourceBranch, [int]$TimeoutSeconds)
    if ((Get-BlobSize -BareRepository $BareRepository -Commit $Commit -Path 'manifest.json' -TimeoutSeconds $TimeoutSeconds) -gt $script:MaxManifestBytes) {
        throw 'Manifest exceeds the size limit'
    }
    $manifestText = Get-BlobText -BareRepository $BareRepository -Commit $Commit -Path 'manifest.json' -TimeoutSeconds $TimeoutSeconds
    $manifest = $manifestText | ConvertFrom-Json
    if ($manifest.schemaVersion -ne 1 -or -not $manifest.registryPath -or -not $manifest.contextPaths -or -not $manifest.payloads) {
        throw 'Invalid manifest schema'
    }

    if (@($manifest.payloads).Count -gt $script:MaxPayloadCount -or @($manifest.contextPaths).Count -gt $script:MaxContextPathCount) { throw 'Manifest entry count exceeds limits' }
    $declared = @{}
    $aggregateLimit = 0L
    foreach ($payload in $manifest.payloads) {
        if (-not (Test-RelativePayloadPath $payload.path)) { throw "Unsafe payload path: $($payload.path)" }
        if ([string]$payload.sha256 -notmatch '^[0-9a-fA-F]{64}$') { throw "Invalid payload hash: $($payload.path)" }
        if ([int]$payload.maxBytes -lt 1 -or [int]$payload.maxBytes -gt 131072) { throw "Invalid payload limit: $($payload.path)" }
        $canonicalPath = ([string]$payload.path).ToLowerInvariant()
        if ($declared.ContainsKey($canonicalPath)) { throw "Duplicate payload path: $($payload.path)" }
        $aggregateLimit += [int]$payload.maxBytes
        if ($aggregateLimit -gt $script:MaxAggregatePayloadBytes) { throw 'Aggregate payload limit exceeded' }
        $declared[$canonicalPath] = $payload
    }
    if (-not (Test-RelativePayloadPath ([string]$manifest.registryPath))) { throw 'Unsafe registry path' }
    if (-not $declared.ContainsKey(([string]$manifest.registryPath).ToLowerInvariant())) { throw 'Registry is not a declared payload' }
    foreach ($contextPath in $manifest.contextPaths) {
        if (-not (Test-RelativePayloadPath ([string]$contextPath))) { throw "Unsafe context path: $contextPath" }
        if (-not $declared.ContainsKey(([string]$contextPath).ToLowerInvariant())) { throw "Context is not a declared payload: $contextPath" }
    }

    $snapshotsRoot = Join-Path $Cache 'snapshots'
    New-Item -ItemType Directory -Path $snapshotsRoot -Force | Out-Null
    $stage = Join-Path $snapshotsRoot ('.stage-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $stage -Force | Out-Null
    try {
        [System.IO.File]::WriteAllText((Join-Path $stage 'manifest.json'), $manifestText, $script:Utf8NoBom)
        $aggregateActual = 0L
        foreach ($payload in $manifest.payloads) {
            $blobSize = Get-BlobSize -BareRepository $BareRepository -Commit $Commit -Path $payload.path -TimeoutSeconds $TimeoutSeconds
            if ($blobSize -gt [int]$payload.maxBytes) { throw "Payload too large: $($payload.path)" }
            $aggregateActual += $blobSize
            if ($aggregateActual -gt $script:MaxAggregatePayloadBytes) { throw 'Aggregate payload data exceeds limit' }
            $text = Get-BlobText -BareRepository $BareRepository -Commit $Commit -Path $payload.path -TimeoutSeconds $TimeoutSeconds
            if ($script:Utf8NoBom.GetByteCount($text) -gt [int]$payload.maxBytes) { throw "Payload too large: $($payload.path)" }
            if ((Get-Sha256Text $text) -ne ([string]$payload.sha256).ToLowerInvariant()) { throw "Hash mismatch: $($payload.path)" }
            $destination = Join-Path $stage ($payload.path -replace '/', '\')
            $destinationDirectory = Split-Path -Parent $destination
            New-Item -ItemType Directory -Path $destinationDirectory -Force | Out-Null
            [System.IO.File]::WriteAllText($destination, $text, $script:Utf8NoBom)
        }
        $manifestHash = Get-Sha256Text $manifestText
        if (-not (Test-Snapshot -SnapshotPath $stage -ExpectedManifestHash $manifestHash)) { throw 'Staged snapshot validation failed' }

        $final = Join-Path $snapshotsRoot $Commit
        if (Test-Path -LiteralPath $final) {
            if (Test-Snapshot -SnapshotPath $final -ExpectedManifestHash $manifestHash) {
                Remove-Item -LiteralPath $stage -Recurse -Force
            } else {
                $quarantine = $final + '.invalid-' + [Guid]::NewGuid().ToString('N')
                Move-Item -LiteralPath $final -Destination $quarantine
                Move-Item -LiteralPath $stage -Destination $final
            }
        } else {
            Move-Item -LiteralPath $stage -Destination $final
        }

        $oldPointerPath = Join-Path $Cache 'current.json'
        if (Test-Path -LiteralPath $oldPointerPath) {
            try {
                $oldPointer = [System.IO.File]::ReadAllText($oldPointerPath) | ConvertFrom-Json
                if ($oldPointer.sha -and $oldPointer.sha -ne $Commit -and [string]$oldPointer.sourceIdentity -eq $SourceIdentity -and [string]$oldPointer.sourceBranch -eq $SourceBranch -and (Test-Snapshot -SnapshotPath (Join-Path $snapshotsRoot ([string]$oldPointer.sha)) -ExpectedManifestHash ([string]$oldPointer.manifestSha256))) {
                    Write-AtomicText -Path (Join-Path $Cache 'previous.json') -Content ($oldPointer | ConvertTo-Json -Depth 5 -Compress)
                }
            } catch {}
        }
        $pointer = [ordered]@{ sha = $Commit; manifestSha256 = $manifestHash; sourceIdentity = $SourceIdentity; sourceBranch = $SourceBranch; promotedAt = [DateTime]::UtcNow.ToString('o') }
        Write-AtomicText -Path $oldPointerPath -Content ($pointer | ConvertTo-Json -Compress)
        return Test-Snapshot -SnapshotPath $final -ExpectedManifestHash $manifestHash
    } catch {
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue }
        throw
    }
}

function Update-NexusCache {
    param([string]$Cache, [string]$Remote, [string]$Branch, [int]$TimeoutSeconds)
    $source = Join-Path $Cache 'source.git'
    New-Item -ItemType Directory -Path $Cache -Force | Out-Null

    $justCloned = $false
    if (-not (Test-Path -LiteralPath $source)) {
        $clone = Invoke-NexusGit -ArgumentValues @('clone', '--bare', '--no-tags', $Remote, $source) -TimeoutSeconds $TimeoutSeconds
        if ($clone.ExitCode -ne 0) { throw "Clone failed: $($clone.StdErr.Trim())" }
        $justCloned = $true
    } else {
        $origin = Invoke-NexusGit -ArgumentValues @("--git-dir=$source", 'remote', 'get-url', 'origin') -TimeoutSeconds 2
        if ($origin.ExitCode -ne 0 -or (Get-RemoteIdentity $origin.StdOut) -ne (Get-RemoteIdentity $Remote)) {
            throw 'Cache remote does not match the configured source'
        }
    }

    if ($justCloned) {
        $revisionRef = "refs/heads/$Branch"
    } else {
        $fetchRef = "+refs/heads/$Branch`:refs/remotes/origin/$Branch"
        $fetch = Invoke-NexusGit -ArgumentValues @("--git-dir=$source", 'fetch', '--no-tags', '--prune', 'origin', $fetchRef) -TimeoutSeconds $TimeoutSeconds
        if ($fetch.ExitCode -ne 0) { throw "Fetch failed: $($fetch.StdErr.Trim())" }
        $revisionRef = "refs/remotes/origin/$Branch"
    }
    $revision = Invoke-NexusGit -ArgumentValues @("--git-dir=$source", 'rev-parse', $revisionRef) -TimeoutSeconds 2
    if ($revision.ExitCode -ne 0) { throw 'Fetched branch cannot be resolved' }
    $commit = $revision.StdOut.Trim()
    if ($commit -notmatch '^[0-9a-f]{40,64}$') { throw 'Fetched revision is invalid' }

    $sourceIdentity = Get-RemoteIdentity $Remote
    $last = Get-LastKnownGoodSnapshot -Cache $Cache -ExpectedSourceIdentity $sourceIdentity -ExpectedBranch $Branch
    if ($last -and $last.Sha -ne $commit) {
        $ancestor = Invoke-NexusGit -ArgumentValues @("--git-dir=$source", 'merge-base', '--is-ancestor', $last.Sha, $commit) -TimeoutSeconds 2
        if ($ancestor.ExitCode -ne 0) { throw 'Central history is not a fast-forward from last-known-good' }
    }
    $published = Publish-Snapshot -Cache $Cache -BareRepository $source -Commit $commit -SourceIdentity $sourceIdentity -SourceBranch $Branch -TimeoutSeconds $TimeoutSeconds
    if (-not $published) { throw 'Snapshot promotion did not produce a valid snapshot' }
    return [pscustomobject]@{ Sha = $commit; Snapshot = $published }
}

function Test-RepositoryAllowed {
    param([string]$SnapshotPath, [string]$RegistryPath, [string]$RepositoryIdentity)
    try {
        $registry = [System.IO.File]::ReadAllText((Join-Path $SnapshotPath ($RegistryPath -replace '/', '\'))) | ConvertFrom-Json
        foreach ($repository in $registry.repositories) {
            if (([string]$repository).ToLowerInvariant() -eq $RepositoryIdentity) { return $true }
        }
    } catch {}
    return $false
}

function Test-BootstrapRepositoryAllowed {
    param([string]$RegistryPath, [string]$RepositoryIdentity)
    try {
        if (-not $RegistryPath -or -not (Test-Path -LiteralPath $RegistryPath -PathType Leaf)) { return $false }
        $text = [System.IO.File]::ReadAllText($RegistryPath)
        if (-not (Test-PortfolioRegistry $text)) { return $false }
        $registry = $text | ConvertFrom-Json
        foreach ($repository in @($registry.repositories)) {
            if (([string]$repository).ToLowerInvariant() -eq $RepositoryIdentity) { return $true }
        }
    } catch {}
    return $false
}

function Get-SessionKey {
    param($HookInput)
    if ($HookInput.session_id) { return [string]$HookInput.session_id }
    if ($HookInput.transcript_path) { return [string]$HookInput.transcript_path }
    return $null
}

function Test-AndMarkInjection {
    param([string]$Cache, [string]$SessionKey, [string]$PayloadSha)
    if (-not $SessionKey) { return $true }
    $markerRoot = Join-Path $Cache 'injected'
    New-Item -ItemType Directory -Path $markerRoot -Force | Out-Null
    $name = Get-Sha256Text ($SessionKey + '|' + $PayloadSha)
    $marker = Join-Path $markerRoot $name
    if (Test-Path -LiteralPath $marker) { return $false }
    try {
        $stream = [System.IO.File]::Open($marker, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::Read)
        $stream.Dispose()
        return $true
    } catch {
        return $false
    }
}

function Get-NexusContext {
    param($Snapshot, [bool]$Stale)
    $parts = New-Object System.Collections.Generic.List[string]
    foreach ($path in $Snapshot.Manifest.contextPaths) {
        $text = [System.IO.File]::ReadAllText((Join-Path $Snapshot.Path ($path -replace '/', '\')))
        $parts.Add($text.Trim())
    }
    $status = if ($Stale) { 'stale last-known-good cache' } else { 'current validated cache' }
    $header = "NEXUS TASK BOOTSTRAP | policy $($Snapshot.Manifest.policyVersion) | commit $($Snapshot.Sha) | $status"
    $context = $header + [Environment]::NewLine + [Environment]::NewLine + ($parts -join ([Environment]::NewLine + [Environment]::NewLine))
    if ($context.Length -gt $script:MaxContextCharacters) { $context = $context.Substring(0, $script:MaxContextCharacters) }
    return $context
}

function Invoke-NexusTaskStart {
    param([string]$InputJson)
    if (-not $CacheRoot) {
        $base = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { $env:TEMP }
        $script:CacheRoot = Join-Path (Join-Path $base 'Unite-Group') 'nexus-task-bootstrap'
    } else {
        $script:CacheRoot = $CacheRoot
    }

    try {
        $hookInput = if ($InputJson) { $InputJson | ConvertFrom-Json } else { [pscustomobject]@{} }
        $working = $ProjectDir
        if (-not $working -and $hookInput.cwd) { $working = [string]$hookInput.cwd }
        if (-not $working -and $env:CLAUDE_PROJECT_DIR) { $working = $env:CLAUDE_PROJECT_DIR }
        if (-not $working) { $working = (Get-Location).Path }

        $remoteResult = Invoke-NexusGit -ArgumentValues @('-C', $working, 'remote', 'get-url', 'origin') -TimeoutSeconds 2
        if ($remoteResult.ExitCode -ne 0) { Write-NexusJson @{}; return }
        $repositoryIdentity = Get-GitHubRepositoryIdentity $remoteResult.StdOut
        if (-not $repositoryIdentity) { Write-NexusJson @{}; return }

        if (-not $BootstrapRegistryPath) {
            $script:BootstrapRegistryPath = Join-Path $PSScriptRoot 'nexus-portfolio-bootstrap.json'
        } else {
            $script:BootstrapRegistryPath = $BootstrapRegistryPath
        }

        $expectedSourceIdentity = Get-RemoteIdentity $SourceRemote
        $snapshotBeforeUpdate = Get-LastKnownGoodSnapshot -Cache $script:CacheRoot -ExpectedSourceIdentity $expectedSourceIdentity -ExpectedBranch $SourceBranch
        $allowedBeforeUpdate = if ($snapshotBeforeUpdate) {
            Test-RepositoryAllowed -SnapshotPath $snapshotBeforeUpdate.Path -RegistryPath $snapshotBeforeUpdate.Manifest.registryPath -RepositoryIdentity $repositoryIdentity
        } else {
            Test-BootstrapRepositoryAllowed -RegistryPath $script:BootstrapRegistryPath -RepositoryIdentity $repositoryIdentity
        }
        if (-not $allowedBeforeUpdate) { Write-NexusJson @{}; return }

        New-Item -ItemType Directory -Path $script:CacheRoot -Force | Out-Null
        $mutexHash = (Get-Sha256Text $script:CacheRoot).Substring(0, 24)
        $mutex = New-Object System.Threading.Mutex($false, "Local\NexusTaskBootstrap-$mutexHash")
        $lockTaken = $false
        $fresh = $false
        try {
            try {
                $lockTaken = $mutex.WaitOne(1500)
            } catch [System.Threading.AbandonedMutexException] {
                $lockTaken = $true
                Write-NexusLog $script:CacheRoot "abandoned-lock-recovered repo=$repositoryIdentity"
            }
            if ($lockTaken) {
                try {
                    $null = Update-NexusCache -Cache $script:CacheRoot -Remote $SourceRemote -Branch $SourceBranch -TimeoutSeconds $GitTimeoutSeconds
                    $fresh = $true
                    Write-NexusLog $script:CacheRoot "update-ok repo=$repositoryIdentity"
                } catch {
                    Write-NexusLog $script:CacheRoot ("update-fallback repo={0} error={1}" -f $repositoryIdentity, $_.Exception.Message.Replace("`r", ' ').Replace("`n", ' '))
                }
            } else {
                Write-NexusLog $script:CacheRoot "lock-timeout repo=$repositoryIdentity"
            }
        } finally {
            if ($lockTaken) { try { $mutex.ReleaseMutex() } catch {} }
            $mutex.Dispose()
        }

        $snapshot = Get-LastKnownGoodSnapshot -Cache $script:CacheRoot -ExpectedSourceIdentity $expectedSourceIdentity -ExpectedBranch $SourceBranch
        if (-not $snapshot) { Write-NexusJson @{}; return }
        if (-not (Test-RepositoryAllowed -SnapshotPath $snapshot.Path -RegistryPath $snapshot.Manifest.registryPath -RepositoryIdentity $repositoryIdentity)) {
            Write-NexusJson @{}; return
        }
        $payloadSha = Get-Sha256Text $snapshot.ManifestText
        $additionalContext = Get-NexusContext -Snapshot $snapshot -Stale (-not $fresh)
        if (-not (Test-AndMarkInjection -Cache $script:CacheRoot -SessionKey (Get-SessionKey $hookInput) -PayloadSha $payloadSha)) {
            Write-NexusJson @{}; return
        }
        $output = [ordered]@{
            hookSpecificOutput = [ordered]@{
                hookEventName = 'UserPromptSubmit'
                additionalContext = $additionalContext
            }
        }
        Write-NexusJson $output
    } catch {
        try { Write-NexusLog $script:CacheRoot ("runner-fallback error=" + $_.Exception.Message.Replace("`r", ' ').Replace("`n", ' ')) } catch {}
        Write-NexusJson @{}
    }
}

if (-not $LibraryMode) {
    $rawInput = [Console]::In.ReadToEnd()
    Invoke-NexusTaskStart -InputJson $rawInput
}
