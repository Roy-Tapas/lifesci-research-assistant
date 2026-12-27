# Secret scan for the build step. Dot-source it after common.ps1. Plain ASCII (Windows PowerShell 5.1).
#
# It scans exactly what matters, with the gitleaks default rules and NO path allowlist:
#   1. every file Git tracks plus every untracked file Git does not ignore (what a commit could take),
#   2. everything Docker would copy into the images (the build context after .dockerignore),
#   3. the committed Git history.
# A local file that Git ignores and Docker does not copy (.env, .venv, tfvars, state) is in none of
# these, so it is never read. A real secret that Git ignores but Docker WOULD copy is found by (2).
# A false positive in a file is allowed one finding at a time in .gitleaksignore (fingerprint plus a
# comment saying why); nothing else is skipped. Output: file, line and rule only, never the value.

# Tracked + untracked-not-ignored files, relative to the repository, that exist on disk.
function Get-GitScanFiles([string]$RepoRoot) {
    $git = Find-Tool 'git'
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $lines = & $git -C $RepoRoot -c core.quotepath=off ls-files --cached --others --exclude-standard 2>$null }
    finally { $ErrorActionPreference = $old }
    if ($LASTEXITCODE -ne 0) { throw "git ls-files failed in $RepoRoot" }
    $files = New-Object System.Collections.Generic.List[string]
    foreach ($l in @($lines)) {
        $rel = "$l".Trim()
        if ($rel -and (Test-Path -LiteralPath (Join-Path $RepoRoot $rel) -PathType Leaf)) { $files.Add($rel) }
    }
    return , $files.ToArray()
}

# Run gitleaks and return the findings as "scope: file:line (rule)". Throws when gitleaks itself fails.
function Invoke-Gitleaks([string]$Scope, [string[]]$Command, [string]$RepoRoot, [string]$Report, [string]$StripPrefix) {
    $args2 = @($Command) + @('--no-banner', '--redact', '--config', (Join-Path $RepoRoot '.gitleaks.toml'),
                             '--report-format', 'json', '--report-path', $Report)
    $ignore = Join-Path $RepoRoot '.gitleaksignore'
    if (Test-Path -LiteralPath $ignore) { $args2 += @('--gitleaks-ignore-path', $ignore) }
    # A directory scan runs from inside that directory, so file names (and .gitleaksignore
    # fingerprints such as "path/file.txt:rule:line") are relative and the same on every run.
    $isDir = ($Command[0] -eq 'dir')
    if ($isDir) { $args2[1] = '.'; Push-Location -LiteralPath $Command[1] }
    try { $code = Get-ExitCode (Find-Tool 'gitleaks') $args2 } finally { if ($isDir) { Pop-Location } }
    $found = @()
    if (Test-Path -LiteralPath $Report) {
        $raw = (Get-Content -LiteralPath $Report -Raw)
        if ($raw -and $raw.Trim()) {
            foreach ($f in (ConvertTo-Array ($raw | ConvertFrom-Json))) {
                $file = ("$(Get-Prop $f 'File' '?')" -replace '\\', '/')
                if ($StripPrefix -and $file.StartsWith($StripPrefix, [StringComparison]::OrdinalIgnoreCase)) { $file = $file.Substring($StripPrefix.Length) }
                $found += ("{0}: {1}:{2} ({3})" -f $Scope, $file.TrimStart('/'), (Get-Prop $f 'StartLine' '?'), (Get-Prop $f 'RuleID' '?'))
            }
        }
    }
    if ($code -ne 0 -and $found.Count -eq 0) {
        if ($code -eq 1) { $found += "${Scope}: gitleaks reported a leak but no details" }
        else { throw "gitleaks ($Scope) failed with exit code $code" }
    }
    return $found
}

# Returns the list of findings (empty = clean). Throws when a scan cannot run.
function Invoke-SecretScan([string]$RepoRoot, [string]$DockerExe) {
    if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot '.gitleaks.toml'))) { throw '.gitleaks.toml is missing' }
    # A Dockerfile-specific ignore file would change what an image gets; this scan assumes one .dockerignore.
    $special = @(Get-ChildItem -LiteralPath $RepoRoot -Recurse -Filter '*.Dockerfile.dockerignore' -File -ErrorAction SilentlyContinue)
    if ($special.Count -gt 0) { throw 'A *.Dockerfile.dockerignore file exists; this scan does not model it. Remove it or extend the scan.' }

    $work = Join-Path ([IO.Path]::GetTempPath()) ('lifesci-scan-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    $findings = @()
    try {
        # 1. Git's view: tracked and untracked-not-ignored files, copied to a scratch folder.
        $stage = Join-Path $work 'git-files'
        New-Item -ItemType Directory -Path $stage | Out-Null
        foreach ($rel in (Get-GitScanFiles $RepoRoot)) {
            $dest = Join-Path $stage $rel
            $dir = Split-Path -Parent $dest
            if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
            Copy-Item -LiteralPath (Join-Path $RepoRoot $rel) -Destination $dest
        }
        $findings += @(Invoke-Gitleaks 'git files' @('dir', $stage) $RepoRoot (Join-Path $work 'r1.json') (($stage -replace '\\', '/') + '/'))

        # 2. Docker's view: export exactly what "COPY . /app" copies (the context minus .dockerignore).
        $df = Join-Path $work 'context.Dockerfile'
        Set-Content -LiteralPath $df -Value "FROM scratch`nCOPY . /ctx" -Encoding ascii
        $ctxOut = Join-Path $work 'image-context'
        New-Item -ItemType Directory -Path $ctxOut | Out-Null
        $code = Get-ExitCode $DockerExe @('build', '-q', '-f', $df, '--output', "type=local,dest=$ctxOut", $RepoRoot)
        if ($code -ne 0) { throw "could not export the Docker build context (docker exit $code). Is Docker running?" }
        $ctx = Join-Path $ctxOut 'ctx'
        if (-not (Test-Path -LiteralPath $ctx)) { New-Item -ItemType Directory -Path $ctx | Out-Null }
        $findings += @(Invoke-Gitleaks 'image context' @('dir', $ctx) $RepoRoot (Join-Path $work 'r2.json') (($ctx -replace '\\', '/') + '/'))

        # 3. Committed history (skipped only in a repository with no commit yet).
        if ((Get-ExitCode (Find-Tool 'git') @('-C', $RepoRoot, 'rev-parse', '--verify', '-q', 'HEAD')) -eq 0) {
            $findings += @(Invoke-Gitleaks 'git history' @('git', $RepoRoot) $RepoRoot (Join-Path $work 'r3.json') '')
        }
    } finally {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }
    return $findings
}
