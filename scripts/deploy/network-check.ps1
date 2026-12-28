# The runbook's per-network check ("does the network limit see real visitors, not one shared
# address?"), run for you. It counts today's questions per network, from inside the private network.
#
# How: it creates a TEMPORARY Cloud Run job, lifesci-netcheck, from the pinned api image, runs it
# once, reads its log, and ALWAYS deletes the job at the end, also after an error.
#   - read-only: the job opens one read-only database session and runs one SELECT
#     (scripts/deploy/netcheck_report.py), the same query as the runbook;
#   - the ops service account (the one lifesci-admin uses) and the secret api-database-url BY
#     REFERENCE (Secret Manager hands it to the job; the script never reads or prints it);
#   - it prints 6 characters of each network hash and a count. Never a full hash, a row, a
#     question or an address.
# Cost: a few seconds of Cloud Run, well under one cent. No Claude call, no Vertex AI call.
# You must type NETCHECK first. Nothing else is changed: no service, secret or IAM binding.
. "$PSScriptRoot\common.ps1"

$NetJob     = 'lifesci-netcheck'
$OpsAccount = "lifesci-ops@$($script:Project).iam.gserviceaccount.com"

# The newest execution of the job: the job is new, so normally there is exactly one.
function Get-NetcheckExecution {
    $listed = Invoke-Gcloud @('run', 'jobs', 'executions', 'list', '--job', $NetJob, '--project', $script:Project, '--region', $script:Region, '--format=value(metadata.name)')
    $names = @($listed -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^[a-z0-9-]+$' })
    if ($names.Count -eq 0) { return '' }
    return $names[0]
}

# The report lines of one execution. Only lines of the exact shape "NETCHECK net <6 hex> <count>",
# "NETCHECK rows <n>" and "NETCHECK err <ClassName>" are ever shown.
function Read-NetcheckLines([string]$Execution) {
    $delay = 4
    if ($env:LIFESCI_API_RETRY_DELAY) { $delay = [int]$env:LIFESCI_API_RETRY_DELAY }
    $filter = 'resource.type="cloud_run_job" AND resource.labels.job_name="' + $NetJob + '" AND labels."run.googleapis.com/execution_name"="' + $Execution + '"'
    # Windows PowerShell 5.1 drops double quotes inside an argument; a backslash keeps them.
    $filter = $filter.Replace('"', '\"')
    for ($i = 0; $i -lt 30; $i++) {
        $text = Invoke-Gcloud @('logging', 'read', $filter, '--project', $script:Project, '--order=asc', '--freshness=1h', '--format=value(textPayload)')
        $lines = @($text -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^NETCHECK ' })
        if (@($lines | Where-Object { $_ -eq 'NETCHECK done' }).Count -gt 0) { return $lines }
        Start-Sleep -Seconds $delay
    }
    return $null
}

Assert-GcloudContext

# The pinned api image (a digest, never a tag): the same one the services run.
$image = ''
$imagesFile = Join-Path $script:TfDir 'images.auto.tfvars.json'
if (Test-Path $imagesFile) { $image = [string](Get-Prop (Get-Prop ((Get-Content $imagesFile -Raw) | ConvertFrom-Json) 'images') 'api' '') }
if ($image -notmatch '@sha256:[0-9a-f]{64}$') { Stop-Script 'infra\terraform\images.auto.tfvars.json has no pinned api image. Run 04-build-push.ps1 first.' }
$code = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'netcheck_report.py'))
Assert-SecretsReady @('api-database-url') 'The network check'

Write-Cost 'a few seconds of Cloud Run, well under one cent. No Claude call, no Vertex AI call.'
Confirm-Typed 'NETCHECK' "This creates the temporary job $NetJob (read-only, ops service account, secret api-database-url by reference), runs it once, prints 6 characters of each network hash with a count, and deletes the job."

$failure = ''
$lines = $null
$flags = Join-Path ([IO.Path]::GetTempPath()) ("netcheck-flags-" + [Guid]::NewGuid().ToString('N') + '.json')
try {
    # The flags file holds only our own read-only code: no secret, no address.
    (@{ '--args' = @('-c', $code) } | ConvertTo-Json -Compress) | Set-Content -Path $flags -Encoding ascii
    Write-Step "Creating the temporary job $NetJob"
    $c = Get-ExitCode (Find-Tool 'gcloud') @('run', 'jobs', 'deploy', $NetJob, '--project', $script:Project, '--region', $script:Region,
        '--image', $image, '--command', 'python', "--flags-file=$flags", '--service-account', $OpsAccount,
        '--network', 'lifesci', '--subnet', 'lifesci-run', '--vpc-egress', 'private-ranges-only',
        '--set-secrets', 'DATABASE_URL=api-database-url:latest',
        '--max-retries', '0', '--task-timeout', '120s', '--cpu', '1', '--memory', '512Mi')
    if ($c -ne 0) { throw "creating $NetJob failed (gcloud exit code $c)" }

    Write-Step 'Running it (waits until it finishes)'
    $c = Get-ExitCode (Find-Tool 'gcloud') @('run', 'jobs', 'execute', $NetJob, '--project', $script:Project, '--region', $script:Region, '--wait')
    if ($c -ne 0) { Write-Warn2 "The job ended with exit code $c; its report lines below say why." }

    $execution = Get-NetcheckExecution
    if (-not $execution) { throw "the job ran, but its execution name could not be read" }
    $lines = Read-NetcheckLines $execution
    if ($null -eq $lines) { throw "the report (execution $execution) did not appear in Cloud Logging within two minutes" }
} catch {
    # only our own message: never the raw exception text of a native program
    $failure = [string]$_.Exception.Message
} finally {
    # ALWAYS: delete the temporary job, also after an error. Exit codes are read, not thrown.
    Write-Step "Deleting the temporary job $NetJob"
    if (Test-Path $flags) { Remove-Item -Force $flags }
    $null = Get-ExitCode (Find-Tool 'gcloud') @('run', 'jobs', 'delete', $NetJob, '--project', $script:Project, '--region', $script:Region, '--quiet')
}
$stillThere = ((Get-ExitCode (Find-Tool 'gcloud') @('run', 'jobs', 'describe', $NetJob, '--project', $script:Project, '--region', $script:Region)) -eq 0)
if ($stillThere) {
    Write-Warn2 "$NetJob still exists. Delete it by hand: gcloud run jobs delete $NetJob --region $script:Region --project $script:Project --quiet"
} else {
    Write-Ok "$NetJob is gone"
}

if ($failure) { Stop-Script "Network check failed: $failure." }
if ($stillThere) { Stop-Script "The network check ran, but $NetJob was not deleted." }

Write-Step "Questions today (UTC) per network: 6 characters of each hash, and a count"
$net = @($lines | Where-Object { $_ -match '^NETCHECK net [0-9a-f]{6} [0-9]+$' })
$errs = @($lines | Where-Object { $_ -match '^NETCHECK err [A-Za-z0-9_]{1,60}$' })
if ($errs.Count -gt 0) { Stop-Script "The job could not read the database ($(($errs[0] -split ' ')[2]))." }
foreach ($l in $net) { $p = $l -split ' '; Write-Host "   network $($p[2])  :  $($p[3])" }
if ($net.Count -eq 0) {
    Write-Warn2 'No rows: the UI is not sending the network hash. Run pause-demo.ps1 and tell Claude (runbook, step 13).'
} elseif ($net.Count -eq 1 -and [int](($net[0] -split ' ')[3]) -ge 2) {
    Write-Warn2 'One row holds two or more questions. If they came from different networks, everyone is counted as one network: run pause-demo.ps1 and tell Claude.'
} else {
    Write-Ok "$($net.Count) network row(s). Expected: one row per network you asked from, one question each."
}
