# Start the five images in CLOUD MODE with fakes and check them. Free: no Google call, no Claude
# call. It uses its own Docker project (lifesci-cloudcheck) and in-memory database, so your normal
# local stack, its data and its volumes are not touched. It never removes volumes.
#   powershell -File deploy\cloud-check\run.ps1 [-Build] [-KeepRunning]
param([switch]$Build, [switch]$KeepRunning)
. "$PSScriptRoot\..\..\scripts\deploy\common.ps1"
# Docker writes progress to stderr; Windows PowerShell 5.1 would turn that into errors. Every
# command below is checked by its exit code or by what it prints instead.
$ErrorActionPreference = 'Continue'
$docker = Find-Tool 'docker'
$compose = @('compose', '-f', (Join-Path $PSScriptRoot 'compose.yaml'))
$failed = 0
function Check([string]$What, [bool]$Pass) {
    if ($Pass) { Write-Ok $What } else { Write-Host "   FAIL: $What" -ForegroundColor Red; $script:failed++ }
}
function Run-Compose([string[]]$More) { return Invoke-Native $docker ($compose + $More) }
function Wait-For([scriptblock]$Test, [string]$What, [int]$Seconds = 120) {
    $end = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $end) { if (& $Test) { return $true }; Start-Sleep -Seconds 3 }
    Write-Host "   timed out waiting for $What" -ForegroundColor Red
    return $false
}

if ($Build) {
    foreach ($n in 'api', 'ui', 'agent', 'mcp', 'ingestion') {
        Write-Step "Build $n for linux/amd64"
        Invoke-Live $docker @('build', '--platform', 'linux/amd64', '-f', (Join-Path $script:RepoRoot "deploy\docker\$n.Dockerfile"), '-t', "lifesci-cloudcheck/${n}:local", $script:RepoRoot)
    }
}

try {
    Write-Step 'Start the fakes and the throwaway database'
    Run-Compose @('up', '-d', '--build', 'fake', 'db') | Out-Null
    Run-Compose @('--profile', 'tools', 'run', '--rm', 'migrate') | Out-Null
    Write-Ok 'migrations 001 to 009 applied to the throwaway database'
    Run-Compose @('exec', '-T', 'db', 'psql', '-U', 'lifesci', '-d', 'lifesci', '-c', "ALTER ROLE lifesci_mcp PASSWORD 'cloudcheck-mcp-password'") | Out-Null
    Run-Compose @('exec', '-T', 'db', 'psql', '-U', 'lifesci', '-d', 'lifesci', '-c', "ALTER ROLE lifesci_api PASSWORD 'cloudcheck-api-password'") | Out-Null
    Run-Compose @('exec', '-T', 'db', 'psql', '-U', 'lifesci', '-d', 'lifesci', '-c', "ALTER ROLE lifesci_ingest PASSWORD 'cloudcheck-ingest-password'") | Out-Null

    Write-Step 'Start mcp, agent, api and ui in cloud mode'
    Run-Compose @('up', '-d', 'mcp', 'agent', 'api', 'ui') | Out-Null
    $apiUp = Wait-For { (Get-HttpStatus 'http://127.0.0.1:18000/readyz') -eq 200 } 'api /readyz'
    Check 'api is ready in cloud mode (database reachable, Model Armor template accepted)' $apiUp
    $uiUp = Wait-For { (Get-HttpStatus 'http://127.0.0.1:17860/healthz') -eq 200 } 'ui /healthz'
    Check 'ui is healthy in production mode (keys required and present)' $uiUp

    $probe = "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8080/healthz', timeout=20).status)"
    $mcpOk = Wait-For { (Run-Compose @('exec', '-T', 'mcp', 'python', '-c', $probe)) -match '200' } 'mcp /healthz'
    Check 'mcp is healthy' $mcpOk
    $agentOk = Wait-For { (Run-Compose @('exec', '-T', 'agent', 'python', '-c', $probe)) -match '200' } 'agent /healthz'
    Check 'agent is healthy (its health check calls mcp with a service identity)' $agentOk

    Write-Step 'The services authenticate to each other'
    $seen = Invoke-RestMethod 'http://127.0.0.1:18080/_seen'
    Check "agent asked for an ID token for the mcp service ($($seen -join ', '))" ($seen -contains 'https://mcp:8080')

    Write-Step 'Screening in the real api image (real adapter, fake Model Armor)'
    $script = Get-Content -Raw (Join-Path $PSScriptRoot 'check_screener.py')
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $out = $script | & $docker @($compose + @('exec', '-T', 'api', 'python', '-')) 2>&1 | Out-String
    $code = $LASTEXITCODE
    $ErrorActionPreference = $old
    Write-Host ($out.TrimEnd() -replace '(?m)^', '   ')
    Check 'all screening cases behave (match, no match, partial, error, over the limit)' ($code -eq 0)

    Write-Step 'The limited database roles: allowed work works, forbidden work is refused'
    $roles = Get-Content -Raw (Join-Path $PSScriptRoot 'check_roles.py')
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $out = $roles | & $docker @($compose + @('exec', '-T', 'api', 'python', '-')) 2>&1 | Out-String
    $code = $LASTEXITCODE
    $ErrorActionPreference = $old
    Write-Host ($out.TrimEnd() -replace '(?m)^', '   ')
    Check 'the api and ingestion roles can do their work and are refused everything else' ($code -eq 0)

    Write-Step 'Cloud mode refuses to start with the local stand-in'
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $neg = & $docker @($compose + @('--profile', 'negative', 'run', '--rm', 'api-no-armor')) 2>&1 | Out-String
    $negCode = $LASTEXITCODE
    $ErrorActionPreference = $old
    Check 'api without MODEL_ARMOR_TEMPLATE exits with an error' ($negCode -ne 0)
    Check 'and says why' ($neg -match 'MODEL_ARMOR_TEMPLATE')

    Write-Step 'Logs hold no token or key'
    $logs = Run-Compose @('logs', '--no-color')
    foreach ($needle in 'fake-access-token', 'cloudcheck-assertion-key', 'cloudcheck-owner-password', 'cloudcheck-api-password', 'cloudcheck-ingest-password', 'cloudcheck-mcp-token', 'cloudcheck-ui-secret') {
        Check "no '$needle' in any log" ($logs -notmatch [regex]::Escape($needle))
    }
} finally {
    if (-not $KeepRunning) {
        Write-Step 'Stop the check stack (containers and network only; no volumes exist)'
        & $docker @($compose + @('--profile', 'tools', '--profile', 'negative', 'down', '--remove-orphans')) 2>&1 | Out-Null
    }
}

Write-Host ''
if ($failed -eq 0) { Write-Host 'Cloud-mode check passed.' -ForegroundColor Green } else { Stop-Script "$failed check(s) failed." }
