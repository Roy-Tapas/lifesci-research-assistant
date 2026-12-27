# Step 3. Put values into the empty Secret Manager secrets WITHOUT showing them.
#  - Generated here (never shown): the database password, mcp-token, visitor-assertion-key, ui-secret.
#  - Typed by you, hidden as you type: the Anthropic API key and the Turnstile secret key.
# Values travel only inside HTTPS requests made by this process. They are never written to a
# file, to Terraform, to a log or to a command line. A secret that already has a usable value is
# left alone unless you name it in -Replace (for example: -Replace anthropic-api-key).
#
# The database password and the database-url secret must always agree. Order of work for it:
#   1. mark the secret "half-written"   2. set the database password   3. store the new URL
#   4. remove the mark.
# If anything stops in between (an error, Ctrl+C, a closed window) the mark stays, this script
# redoes the whole thing on the next run, and 05-deploy.ps1 refuses to start anything that reads it.
# Cost: Secret Manager is free up to 6 secret versions (about $0.06 each a month after that).
param([string[]]$Replace = @())
. "$PSScriptRoot\common.ps1"
Assert-GcloudContext
Test-TfInit

$writes = @('mcp-token', 'visitor-assertion-key', 'ui-secret', 'anthropic-api-key', 'turnstile-secret', 'database-url')
foreach ($r in $Replace) {
    if ($writes -notcontains $r) { Stop-Script "-Replace '$r' is not a secret this script writes. Choose from: $($writes -join ', '). (api-, mcp- and ingest-database-url come from run-job.ps1 -Name migrate.)" }
}

function New-RandomHex([int]$Bytes) {
    $b = New-Object byte[] $Bytes
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($b); $rng.Dispose()
    return (($b | ForEach-Object { $_.ToString('x2') }) -join '')
}

function Read-Hidden([string]$Prompt) {
    $s = Read-Host -Prompt $Prompt -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Add-Version([string]$Name, [string]$Value) {
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Value))
    $reply = Invoke-GoogleApi 'POST' ((Get-SecretUrl $Name) + ':addVersion') @{ payload = @{ data = $b64 } }
    $state = [string](Get-Prop $reply 'state' 'ENABLED')
    if (-not (Get-Prop $reply 'name') -or $state -ne 'ENABLED') { Stop-Script "Secret Manager did not confirm an enabled new version of $Name." }
    Write-Ok "$Name : value stored"
}

function Need([string]$Name) {
    if ($Replace -contains $Name) { return $true }
    $s = Get-SecretState $Name
    if (-not $s.Exists) { Stop-Script "The secret '$Name' does not exist. Run scripts\deploy\02-foundations.ps1 and let it finish." }
    return (-not (Test-SecretReady $s))
}

# Set or clear the "half-written" mark on database-url, keeping any other annotation it has.
function Set-SyncMarker([bool]$On) {
    $secret = Invoke-GoogleApi 'GET' (Get-SecretUrl 'database-url')
    $ann = [ordered]@{}
    $current = Get-Prop $secret 'annotations'
    if ($null -ne $current) { foreach ($p in $current.PSObject.Properties) { if ($p.Name -ne $script:SyncMarker) { $ann[$p.Name] = [string]$p.Value } } }
    if ($On) { $ann[$script:SyncMarker] = 'true' }
    $null = Invoke-GoogleApi 'PATCH' ((Get-SecretUrl 'database-url') + '?updateMask=annotations') @{ annotations = $ann }
}

# The Cloud SQL call that changes a password answers at once with an operation that finishes later.
function Wait-SqlOperation($Operation) {
    $pause = 5
    if ($env:LIFESCI_API_RETRY_DELAY) { $pause = [int]$env:LIFESCI_API_RETRY_DELAY }
    $name = [string](Get-Prop $Operation 'name' '')
    $current = $Operation
    for ($i = 0; $i -lt 60; $i++) {
        if ([string](Get-Prop $current 'status' '') -eq 'DONE') {
            $errors = ConvertTo-Array (Get-Prop (Get-Prop $current 'error') 'errors')
            if ($errors.Count -gt 0) { Stop-Script "Cloud SQL could not set the password (operation error code: $([string](Get-Prop $errors[0] 'code' 'unknown'))). The database-url secret is marked half-written; run this script again." }
            return
        }
        if (-not $name) { Stop-Script 'Cloud SQL did not return an operation to wait for. The database-url secret is marked half-written; run this script again.' }
        Start-Sleep -Seconds $pause
        $current = Invoke-GoogleApi 'GET' "https://sqladmin.googleapis.com/v1/projects/$($script:Project)/operations/$name"
    }
    Stop-Script 'Cloud SQL did not finish setting the password in time. The database-url secret is marked half-written; run this script again.'
}

Write-Step 'Generated secrets'
foreach ($pair in @(@('mcp-token', 24), @('visitor-assertion-key', 32), @('ui-secret', 32))) {
    if (Need $pair[0]) { Add-Version $pair[0] (New-RandomHex $pair[1]) } else { Write-Ok "$($pair[0]) : already has a value, left alone" }
}

Write-Step 'Secrets you type (hidden)'
if (Need 'anthropic-api-key') {
    $v = Read-Hidden 'Anthropic API key (starts with sk-ant-)'
    if ($v -notmatch '^sk-ant-[A-Za-z0-9_-]{20,}$') { Stop-Script 'That does not look like an Anthropic key. Nothing was stored.' }
    Add-Version 'anthropic-api-key' $v; $v = $null
} else { Write-Ok 'anthropic-api-key : already has a value, left alone' }

if (Need 'turnstile-secret') {
    $v = Read-Hidden 'Cloudflare Turnstile SECRET key'
    if ($v.Length -lt 20) { Stop-Script 'That is too short for a Turnstile secret key. Nothing was stored.' }
    Add-Version 'turnstile-secret' $v; $v = $null
} else { Write-Ok 'turnstile-secret : already has a value, left alone' }

Write-Step 'Database password and connection URL (kept in step)'
if (Need 'database-url') {
    $ip   = Get-TfOutput 'db_private_ip'
    $inst = Get-TfOutput 'db_instance'
    $user = Get-TfOutput 'db_user'
    $name = Get-TfOutput 'db_name'
    if ($ip -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { Stop-Script 'The database has no private address yet. Run step 2 first.' }
    foreach ($part in @($inst, $user, $name)) { if ($part -notmatch '^[A-Za-z0-9_.-]+$') { Stop-Script 'A database name from Terraform has an unexpected character. Nothing was changed.' } }
    $password = New-RandomHex 24
    Set-SyncMarker $true
    Write-Ok 'database-url marked half-written until both steps below are done'
    # Cloud SQL Admin API: set the password of the built-in user. The password is only in this request.
    $op = Invoke-GoogleApi 'PUT' "https://sqladmin.googleapis.com/v1/projects/$($script:Project)/instances/${inst}/users?name=${user}" @{ name = $user; password = $password }
    Wait-SqlOperation $op
    Write-Ok 'database user password set'
    Add-Version 'database-url' "postgresql://${user}:${password}@${ip}:5432/${name}?sslmode=require"
    $password = $null
    Set-SyncMarker $false
    $check = Get-SecretState 'database-url'
    if (-not (Test-SecretReady $check)) { Stop-Script 'database-url is still marked half-written. Run this script again.' }
    Write-Ok 'database password and database-url agree'
} else { Write-Ok 'database-url : already has a value, left alone' }

Write-Host ''
Write-Host 'api-, mcp- and ingest-database-url are written by the migration job (run-job.ps1 -Name migrate), not here.' -ForegroundColor Gray
Write-Host 'Done. No value was printed. Next: scripts\deploy\04-build-push.ps1' -ForegroundColor Green
