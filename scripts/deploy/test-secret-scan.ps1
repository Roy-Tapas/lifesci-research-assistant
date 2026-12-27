# Offline test of secret-scan.ps1 with FAKE secrets made up at run time. Needs the real gitleaks, git
# and a running Docker (it only builds a tiny scratch image locally; nothing is pushed or sent).
# Run: powershell -ExecutionPolicy Bypass -File scripts\deploy\test-secret-scan.ps1
. "$PSScriptRoot\common.ps1"
. "$PSScriptRoot\secret-scan.ps1"
$git = Find-Tool 'git'
$docker = Find-Tool 'docker'
$tmp = Join-Path ([IO.Path]::GetTempPath()) ('secscan-test-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
$failures = 0
function Assert-True($Cond, [string]$What) {
    if ($Cond) { Write-Ok $What } else { Write-Host "   FAIL: $What" -ForegroundColor Red; $script:failures++ }
}
function New-FakeKey {
    $chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.ToCharArray()
    $rnd = New-Object System.Random
    return 'AKIA' + (-join (1..16 | ForEach-Object { $chars[$rnd.Next($chars.Length)] }))
}
function Write-Fake([string]$Rel) {
    $p = Join-Path $tmp $Rel
    $d = Split-Path -Parent $p
    if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
    Set-Content -LiteralPath $p -Value ('aws_access_key_id = ' + (New-FakeKey)) -Encoding ascii
}
function Scan { Invoke-SecretScan $tmp $docker }
try {
    Copy-Item (Join-Path $script:RepoRoot '.gitleaks.toml') $tmp
    Copy-Item (Join-Path $script:RepoRoot '.dockerignore') $tmp
    Set-Content (Join-Path $tmp '.gitignore') -Value ".env`n.venv/`nlocalnotes.txt" -Encoding ascii
    Set-Content (Join-Path $tmp 'README.md') -Value 'clean' -Encoding ascii
    foreach ($c in @(@('init', '-q'), @('config', 'user.email', 't@example.test'), @('config', 'user.name', 't'), @('add', '-A'), @('commit', '-q', '-m', 'x'))) {
        Invoke-Native $git (@('-C', $tmp) + $c) | Out-Null
    }
    $r = @(Scan)
    Assert-True ($r.Count -eq 0) 'a clean repository passes'

    Write-Fake 'tracked.txt'
    Invoke-Native $git @('-C', $tmp, 'add', 'tracked.txt') | Out-Null
    $r = @(Scan)
    Assert-True ($r.Count -gt 0 -and ($r -join ' ') -match 'tracked\.txt') 'a fake secret in a tracked file stops the scan'
    Assert-True (-not (($r -join ' ') -match 'AKIA')) 'the secret value is never printed'
    Invoke-Native $git @('-C', $tmp, 'rm', '-q', '-f', 'tracked.txt') | Out-Null

    Write-Fake 'untracked.txt'
    $r = @(Scan)
    Assert-True (($r -join ' ') -match 'git files: untracked\.txt') 'a fake secret in an untracked, not ignored file stops the scan'
    Remove-Item (Join-Path $tmp 'untracked.txt')

    # Git ignores it but Docker would copy it into the images: only the image-context scan can see it.
    Write-Fake 'localnotes.txt'
    $r = @(Scan)
    Assert-True (($r -join ' ') -match 'image context: localnotes\.txt' -and -not (($r -join ' ') -match 'git files')) 'a fake secret that Git ignores but an image would contain stops the scan'
    Remove-Item (Join-Path $tmp 'localnotes.txt')

    # Ignored by Git AND kept out of the images by .dockerignore: never read, must not stop the scan.
    Write-Fake '.env'
    Write-Fake '.venv\lib\x.txt'
    $r = @(Scan)
    Assert-True ($r.Count -eq 0) 'fake secrets in ignored files that cannot enter an image do not stop the scan'

    # One exact finding can be allowed with its fingerprint; a second secret in another file still stops it.
    Write-Fake 'fp.txt'
    Write-Fake 'other.txt'
    Invoke-Native $git @('-C', $tmp, 'add', 'fp.txt', 'other.txt') | Out-Null
    Set-Content (Join-Path $tmp '.gitleaksignore') -Value "# test: pretend fp.txt line 1 is a false positive`nfp.txt:aws-access-token:1" -Encoding ascii
    $r = @(Scan)
    Assert-True (($r -join ' ') -match 'other\.txt' -and -not (($r -join ' ') -match 'fp\.txt')) 'an exact fingerprint allows only that finding'
} finally { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }
if ($failures) { Stop-Script "$failures test(s) failed." }
Write-Host 'All secret-scan tests passed.' -ForegroundColor Green
