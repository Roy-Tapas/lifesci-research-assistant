# Backup restore drill. Proves a Cloud SQL backup of lifesci-pg can really be restored, how long it
# takes, and that the restored copy matches the live database. The live database is NEVER touched:
# the backup goes into a NEW temporary instance (default name lifesci-pg-drill) on the same private
# network, with no public address. Services keep using lifesci-pg the whole time.
#
#   restore (default): shows the backup, the target, the size and the estimated cost, waits for you
#                      to type RESTORE, creates the temporary instance, restores the backup into it
#                      (timed), then compares the two databases read-only.
#   -Compare         : compares again (the temporary instance must still exist).
#   -Cleanup         : after you type the exact instance name, deletes ONLY the temporary instance and
#                      the one comparison job the drill made, then proves lifesci-pg is still running.
#
# The comparison runs as a one-off Cloud Run job INSIDE the private network (nothing is opened to the
# internet and no password reaches this computer). It prints counts and names only: extensions,
# newest migration, row counts per table, corpus fingerprint. Never a question, answer, secret or URL.
# Run: powershell -ExecutionPolicy Bypass -File scripts\deploy\restore-drill.ps1
# Cost: about $0.04 per hour while the temporary instance exists (see the estimate it prints).
param(
    [string]$DrillName = 'lifesci-pg-drill',
    [string]$BackupId = '',
    [switch]$Compare,
    [switch]$Cleanup
)
. "$PSScriptRoot\common.ps1"

$RealInstance = 'lifesci-pg'
$CompareJob   = 'lifesci-drill-compare'
$OpsAccount   = "lifesci-ops@$($script:Project).iam.gserviceaccount.com"
$RecordDir    = Join-Path $script:RepoRoot 'backups\restore-drill'
$RecordFile   = Join-Path $RecordDir 'last-drill.json'
# Prices checked 2026-12-25 (docs/deploy-runbook.md, "What it costs"), per hour, us-central1.
$TierPerHour  = @{ 'db-g1-small' = 0.035; 'db-f1-micro' = 0.0105 }
$SsdPerGbHour = 0.17 / 730

# ---------------------------------------------------------------- the refusal rules (before ANY call)
function Assert-DrillName([string]$Name) {
    if ($Name -ieq $RealInstance) { Stop-Script "Refusing: '$Name' is the real database. The drill only ever creates or deletes a temporary instance." }
    if ($Name -cnotmatch '^lifesci-pg-drill[a-z0-9-]{0,16}$') { Stop-Script "Refusing: the temporary instance name must start with lifesci-pg-drill (lowercase letters, digits, hyphens). Got '$Name'." }
}
# The one door every instance-changing command goes through. It checks the target again, so a
# future edit cannot point a create, restore or delete at the real database by accident.
function Invoke-DrillChange([string]$Target, [string[]]$Arguments, [switch]$Live) {
    Assert-DrillName $Target
    if ($Live) { Invoke-Live (Find-Tool 'gcloud') $Arguments } else { return (Invoke-Gcloud $Arguments) }
}

Assert-DrillName $DrillName
if ($Compare -and $Cleanup) { Stop-Script 'Use -Compare or -Cleanup, not both.' }
if ($BackupId -and $BackupId -notmatch '^[A-Za-z0-9_-]{1,64}$') { Stop-Script 'BackupId has odd characters.' }

Assert-GcloudContext
Test-TfInit
$tfInstance = Get-TfOutput 'db_instance'
if ($tfInstance -ne $RealInstance) { Stop-Script "Terraform says the database is '$tfInstance', not '$RealInstance'. Fix scripts\deploy\restore-drill.ps1 before using it." }

# ---------------------------------------------------------------- read-only helpers
function Get-InstanceJson([string]$Name) {
    $code = Get-ExitCode (Find-Tool 'gcloud') @('sql', 'instances', 'describe', $Name, '--project', $script:Project, '--format=value(name)')
    if ($code -ne 0) { return $null }
    return ((Invoke-Gcloud @('sql', 'instances', 'describe', $Name, '--project', $script:Project, '--format=json')) | ConvertFrom-Json)
}
function Get-PrivateIp($Instance) {
    foreach ($a in (ConvertTo-Array (Get-Prop $Instance 'ipAddresses'))) {
        if ((Get-Prop $a 'type') -eq 'PRIVATE') { return [string](Get-Prop $a 'ipAddress' '') }
    }
    return ''
}
function Test-HasPublicIp($Instance) {
    foreach ($a in (ConvertTo-Array (Get-Prop $Instance 'ipAddresses'))) {
        if ((Get-Prop $a 'type') -ne 'PRIVATE') { return $true }
    }
    return [bool](Get-Prop (Get-Prop (Get-Prop $Instance 'settings') 'ipConfiguration') 'ipv4Enabled' $false)
}
function ConvertTo-Utc([string]$Text) {
    return [DateTime]::Parse($Text, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::RoundtripKind).ToUniversalTime()
}
function Format-Utc([DateTime]$When) { return $When.ToString('yyyy-MM-dd HH:mm:ss') + ' UTC' }
function Format-Age([TimeSpan]$Span) {
    if ($Span.TotalHours -ge 1) { return ('{0:N1} hours' -f $Span.TotalHours) }
    return ('{0:N0} minutes' -f $Span.TotalMinutes)
}
function Get-Backups {
    $json = Invoke-Gcloud @('sql', 'backups', 'list', '--instance', $RealInstance, '--project', $script:Project, '--format=json')
    return (ConvertTo-Array ($json | ConvertFrom-Json))
}
function Get-DrillRecord {
    if (-not (Test-Path $RecordFile)) { return $null }
    return ((Get-Content $RecordFile -Raw) | ConvertFrom-Json)
}
function Save-DrillRecord([hashtable]$Values) {
    if (-not (Test-GitIgnored $script:RepoRoot 'backups/restore-drill/last-drill.json')) { Stop-Script 'Git does not ignore backups\restore-drill. Not writing the record.' }
    New-Item -ItemType Directory -Force -Path $RecordDir | Out-Null
    $current = @{}
    $old = Get-DrillRecord
    if ($null -ne $old) { foreach ($p in $old.PSObject.Properties) { $current[$p.Name] = $p.Value } }
    foreach ($k in $Values.Keys) { $current[$k] = $Values[$k] }
    ($current | ConvertTo-Json -Depth 4) | Set-Content -Path $RecordFile -Encoding ascii
}

# ---------------------------------------------------------------- the comparison
function Read-DrillLines([string]$Execution) {
    $delay = 4
    if ($env:LIFESCI_API_RETRY_DELAY) { $delay = [int]$env:LIFESCI_API_RETRY_DELAY }
    $filter = 'resource.type="cloud_run_job" AND resource.labels.job_name="' + $CompareJob + '" AND labels."run.googleapis.com/execution_name"="' + $Execution + '"'
    # Windows PowerShell 5.1 drops the double quotes inside an argument it hands to a program, and
    # the log filter then matches nothing (this is why the report once "never appeared" although the
    # lines were in Cloud Logging). A backslash before each quote keeps them.
    $filter = $filter.Replace('"', '\"')
    $lines = @()
    # Cloud Logging can take a minute or more to show a job's last lines: wait up to about two minutes.
    for ($i = 0; $i -lt 30; $i++) {
        $text = Invoke-Gcloud @('logging', 'read', $filter, '--project', $script:Project, '--order=asc', '--freshness=1h', '--format=value(textPayload)')
        $lines = @($text -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^DRILLREPORT ' })
        if (@($lines | Where-Object { $_ -eq 'DRILLREPORT done' }).Count -gt 0) { return $lines }
        Start-Sleep -Seconds $delay
    }
    Stop-Script "The comparison job finished but its report (execution $Execution) did not appear in Cloud Logging within two minutes. Try -Compare again in a minute."
}

# The name of the newest execution in "name<TAB>creation time" lines, or '' when none is readable.
function Get-NewestExecution([string]$Listed) {
    $best = ''; $bestTime = ''
    foreach ($row in ($Listed -split "`r?`n")) {
        $p = @($row.Trim() -split '\s+')
        if ($p.Count -lt 1 -or $p[0] -notmatch '^[a-z0-9-]+$') { continue }
        $when = if ($p.Count -ge 2) { $p[1] } else { '' }
        if (-not $best -or [string]::CompareOrdinal($when, $bestTime) -gt 0) { $best = $p[0]; $bestTime = $when }
    }
    return $best
}

# Runs the read-only comparison job and returns its report lines.
function Invoke-DrillReport([string]$DrillIp) {
    $image = ''
    $imagesFile = Join-Path $script:TfDir 'images.auto.tfvars.json'
    if (Test-Path $imagesFile) { $image = [string](Get-Prop (Get-Prop ((Get-Content $imagesFile -Raw) | ConvertFrom-Json) 'images') 'api' '') }
    if ($image -notmatch '@sha256:[0-9a-f]{64}$') { Stop-Script 'infra\terraform\images.auto.tfvars.json has no pinned api image. Run 04-build-push.ps1 first.' }
    $code = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'drill_report.py'))
    $flags = Join-Path ([IO.Path]::GetTempPath()) ("drill-flags-" + [Guid]::NewGuid().ToString('N') + '.json')
    try {
        # The flags file holds only our own read-only code: no secret, no address of the live database.
        (@{ '--args' = @('-c', $code) } | ConvertTo-Json -Compress) | Set-Content -Path $flags -Encoding ascii
        Write-Step "Creating the comparison job $CompareJob (read-only, inside the private network)"
        Invoke-Live (Find-Tool 'gcloud') @('run', 'jobs', 'deploy', $CompareJob, '--project', $script:Project, '--region', $script:Region,
            '--image', $image, '--command', 'python', "--flags-file=$flags", '--service-account', $OpsAccount,
            '--network', 'lifesci', '--subnet', 'lifesci-run', '--vpc-egress', 'private-ranges-only',
            '--set-secrets', 'DATABASE_URL=api-database-url:latest', '--set-env-vars', "DRILL_HOST=$DrillIp",
            '--max-retries', '0', '--task-timeout', '300s', '--cpu', '1', '--memory', '512Mi')
    } finally { if (Test-Path $flags) { Remove-Item -Force $flags } }
    Save-DrillRecord @{ compareJob = $CompareJob }
    Write-Step 'Running the comparison (waits until it finishes)'
    $exit = Invoke-LiveCode (Find-Tool 'gcloud') @('run', 'jobs', 'execute', $CompareJob, '--project', $script:Project, '--region', $script:Region, '--wait') @(0, 1)
    # Every execution with its start time; the newest is picked here, not by gcloud's --limit/--sort-by
    # (which may cut the list before sorting it, and then give an older run).
    $listed = Invoke-Gcloud @('run', 'jobs', 'executions', 'list', '--job', $CompareJob, '--project', $script:Project, '--region', $script:Region,
        '--format=value(metadata.name,metadata.creationTimestamp)')
    $execution = Get-NewestExecution $listed
    if (-not $execution) { Stop-Script 'The comparison job ran, but its execution name could not be read.' }
    $lines = Read-DrillLines $execution
    if ($exit -ne 0) { Write-Warn2 'The job reported a problem; the lines below say which side failed.' }
    return $lines
}

function ConvertFrom-DrillLines([string[]]$Lines) {
    $r = @{ ext = @{ live = @{}; drill = @{} }; mig = @{}; skip = @{}; tbl = @{ live = @{}; drill = @{} }; fp = @{}; err = (New-Object Collections.Generic.List[string]) }
    foreach ($l in $Lines) {
        $p = $l -split ' '
        if ($p.Count -lt 3) { continue }
        $kind = $p[1]
        if ($kind -eq 'err') { $r.err.Add(($p[2..($p.Count - 1)] -join ' ')); continue }
        if ($p.Count -lt 4 -or @('live', 'drill') -notcontains $p[2]) { continue }
        $side = $p[2]
        switch ($kind) {
            'ext' { if ($p.Count -ge 5) { $r.ext[$side][$p[3]] = $p[4] } }
            'mig' { if ($p.Count -ge 5) { $r.mig[$side] = @{ Name = $p[3]; Count = $p[4] } } }
            'skip' { $r.skip[$side + ' ' + $p[3]] = $true }
            'tbl' { if ($p.Count -ge 5) { $r.tbl[$side][$p[3]] = [long]$p[4] } }
            'fp'  { if ($p.Count -ge 6) { $r.fp[$side] = @{ Docs = $p[3]; Passages = $p[4]; Digest = $p[5] } } }
        }
    }
    return $r
}

# Prints the comparison. Returns the number of UNEXPECTED differences.
function Show-DrillComparison($R) {
    $bad = 0
    foreach ($e in $R.err) { Write-Host "   ERROR: $e" -ForegroundColor Red; $bad++ }
    if ($bad -gt 0) { return $bad }
    Write-Step 'Extensions (name and version)'
    foreach ($n in (@($R.ext.live.Keys) + @($R.ext.drill.Keys) | Sort-Object -Unique)) {
        $a = Get-Prop $R.ext.live $n '(missing)'; $b = Get-Prop $R.ext.drill $n '(missing)'
        if ($a -eq $b) { Write-Ok "$n $a : MATCH" } else { Write-Host "   UNEXPECTED: $n live=$a drill=$b" -ForegroundColor Red; $bad++ }
    }
    Write-Step 'Migration version (newest migration and how many are recorded)'
    $ml = $R.mig['live']; $md = $R.mig['drill']
    $newerLive = $false
    if ($R.skip.ContainsKey('live migrations') -or $R.skip.ContainsKey('drill migrations')) {
        # The app's database login may not read the migration table, and is not given more rights for
        # the drill. This is "not checked", not a difference: the row counts and the corpus fingerprint
        # below still show whether the copy is complete.
        Write-Warn2 'NOT CHECKED: the app''s database login may not read the migration table (and is not given more rights for this). Everything else below is still compared.'
    }
    elseif ($null -eq $ml -or $null -eq $md) { Write-Host '   UNEXPECTED: a migration record could not be read' -ForegroundColor Red; $bad++ }
    elseif ($ml.Name -eq $md.Name -and $ml.Count -eq $md.Count) { Write-Ok "live and drill both at $($ml.Name) ($($ml.Count) recorded) : MATCH" }
    elseif ([string]::CompareOrdinal($ml.Name, $md.Name) -gt 0) { $newerLive = $true; Write-Host "   EXPECTED: live is at $($ml.Name), the backup at $($md.Name) (a migration ran after the backup)" -ForegroundColor Yellow }
    else { Write-Host "   UNEXPECTED: drill $($md.Name) is newer than live $($ml.Name)" -ForegroundColor Red; $bad++ }
    Write-Step 'Table row counts (counts only)'
    $rows = foreach ($n in (@($R.tbl.live.Keys) + @($R.tbl.drill.Keys) | Sort-Object -Unique)) {
        $a = Get-Prop $R.tbl.live $n $null; $b = Get-Prop $R.tbl.drill $n $null
        $label = 'MATCH'
        if ($null -eq $a -or $null -eq $b) {
            if ($newerLive) { $label = 'EXPECTED (table added by a later migration)' } else { $label = 'UNEXPECTED (table on one side only)'; $bad++ }
        } elseif ($a -ne $b) {
            if ($n.StartsWith('app.')) {
                if ($a -gt $b) { $label = 'EXPECTED (app data grew after the backup)' } else { $label = 'EXPECTED (rows deleted after the backup, e.g. retention)' }
            } else { $label = 'UNEXPECTED (corpus table differs)'; $bad++ }
        }
        [pscustomobject]@{ Table = $n; Live = $(if ($null -eq $a) { '-' } else { $a }); Drill = $(if ($null -eq $b) { '-' } else { $b }); Result = $label }
    }
    $rows | Format-Table -AutoSize | Out-String | Write-Host
    Write-Step 'Corpus fingerprint (documents, passages, hash of every passage)'
    $fl = $R.fp['live']; $fd = $R.fp['drill']
    if ($null -eq $fl -or $null -eq $fd) { Write-Host '   UNEXPECTED: a fingerprint could not be read' -ForegroundColor Red; $bad++ }
    elseif ($fl.Docs -eq $fd.Docs -and $fl.Passages -eq $fd.Passages -and $fl.Digest -eq $fd.Digest) { Write-Ok "documents=$($fl.Docs) passages=$($fl.Passages) fingerprint=$($fl.Digest) : MATCH" }
    else { Write-Host "   UNEXPECTED: live documents=$($fl.Docs) passages=$($fl.Passages) fingerprint=$($fl.Digest); drill documents=$($fd.Docs) passages=$($fd.Passages) fingerprint=$($fd.Digest)" -ForegroundColor Red; $bad++ }
    return $bad
}

function Invoke-DrillCompare([string]$DrillIp) {
    $lines = Invoke-DrillReport $DrillIp
    $bad = Show-DrillComparison (ConvertFrom-DrillLines $lines)
    Save-DrillRecord @{ comparedUtc = (Format-Utc ([DateTime]::UtcNow)); unexpectedDifferences = $bad }
    Write-Host ''
    if ($bad -gt 0) { Stop-Script "$bad unexpected difference(s) between the restored copy and the live database (listed above). Differences in app tables after the backup are normal; anything else is not." }
    Write-Host 'The restored copy matches the live database apart from the differences labelled EXPECTED.' -ForegroundColor Green
}

# ---------------------------------------------------------------- -Cleanup
if ($Cleanup) {
    Write-Step 'What the drill made (read-only look)'
    $inst = Get-InstanceJson $DrillName
    $jobExists = ((Get-ExitCode (Find-Tool 'gcloud') @('run', 'jobs', 'describe', $CompareJob, '--project', $script:Project, '--region', $script:Region)) -eq 0)
    $record = Get-DrillRecord
    if ($null -ne $record -and (Get-Prop $record 'instance' '') -and (Get-Prop $record 'instance') -ne $DrillName -and $null -ne $inst) {
        Stop-Script "The drill record names '$(Get-Prop $record 'instance')', not '$DrillName'. Pass -DrillName with the name the record shows, or delete the instance by hand."
    }
    Write-Host "   temporary instance $DrillName : $(if ($null -ne $inst) { 'exists' } else { 'not found' })"
    Write-Host "   comparison job $CompareJob : $(if ($jobExists) { 'exists' } else { 'not found' })"
    Write-Host "   NOT touched: $RealInstance, its backups, its secrets, the services."
    if ($null -ne $inst -or $jobExists) {
        Confirm-Typed $DrillName "This permanently deletes the temporary instance $DrillName and the job $CompareJob. It does not touch $RealInstance."
        if ($jobExists) { Invoke-Gcloud @('run', 'jobs', 'delete', $CompareJob, '--project', $script:Project, '--region', $script:Region, '--quiet') | Out-Null; Write-Ok "job $CompareJob deleted" }
        if ($null -ne $inst) {
            if (Get-Prop (Get-Prop $inst 'settings') 'deletionProtectionEnabled' $false) { Stop-Script "$DrillName has delete protection on. It was not made by this drill; delete it by hand if you are sure." }
            Invoke-DrillChange $DrillName @('sql', 'instances', 'delete', $DrillName, '--project', $script:Project, '--quiet') -Live
        }
    }
    Write-Step 'Proof: the drill is gone and the live database is untouched'
    if ($null -ne (Get-InstanceJson $DrillName)) { Stop-Script "$DrillName still exists." }
    Write-Ok "$DrillName is gone"
    if ((Get-ExitCode (Find-Tool 'gcloud') @('run', 'jobs', 'describe', $CompareJob, '--project', $script:Project, '--region', $script:Region)) -eq 0) { Stop-Script "$CompareJob still exists." }
    Write-Ok "$CompareJob is gone"
    $live = Get-InstanceJson $RealInstance
    if ($null -eq $live) { Stop-Script "$RealInstance was not found. Look at it in the console now." }
    $liveState = [string](Get-Prop $live 'state' '')
    if ($liveState -ne 'RUNNABLE') { Stop-Script "$RealInstance is $liveState, not RUNNABLE." }
    $pitr = [bool](Get-Prop (Get-Prop (Get-Prop $live 'settings') 'backupConfiguration') 'pointInTimeRecoveryEnabled' $false)
    $liveIp = Get-PrivateIp $live
    $tfIp = Get-TfOutput 'db_private_ip'
    if ($liveIp -ne $tfIp) { Stop-Script "$RealInstance has private address $liveIp but Terraform says $tfIp." }
    Write-Ok "$RealInstance is RUNNABLE at its usual private address; point-in-time recovery $(if ($pitr) { 'on' } else { 'OFF' })"
    if (-not $pitr) { Write-Warn2 'point-in-time recovery is off on the live database. Nothing in the drill changes it; check Terraform.' }
    Save-DrillRecord @{ cleanedUtc = (Format-Utc ([DateTime]::UtcNow)); state = 'cleaned' }
    Write-Host 'Cleanup done. Only the temporary instance and its job were deleted.' -ForegroundColor Green
    exit 0
}

# ---------------------------------------------------------------- -Compare
if ($Compare) {
    $inst = Get-InstanceJson $DrillName
    if ($null -eq $inst) { Stop-Script "$DrillName does not exist. Run the drill first (no switches)." }
    $ip = Get-PrivateIp $inst
    if (-not $ip) { Stop-Script "$DrillName has no private address yet." }
    Invoke-DrillCompare $ip
    exit 0
}

# ---------------------------------------------------------------- restore
Write-Step "The real database $RealInstance (read-only look)"
$src = Get-InstanceJson $RealInstance
if ($null -eq $src) { Stop-Script "$RealInstance was not found." }
$settings = Get-Prop $src 'settings'
$srcState = [string](Get-Prop $src 'state' '')
if ($srcState -ne 'RUNNABLE') { Stop-Script "$RealInstance is $srcState, not RUNNABLE." }
$tier = [string](Get-Prop $settings 'tier' '')
$version = [string](Get-Prop $src 'databaseVersion' '')
$edition = [string](Get-Prop $settings 'edition' 'ENTERPRISE')
$diskGb = [int](Get-Prop $settings 'dataDiskSizeGb' 10)
$network = [string](Get-Prop (Get-Prop $settings 'ipConfiguration') 'privateNetwork' '')
$backupConfig = Get-Prop $settings 'backupConfiguration'
$pitr = [bool](Get-Prop $backupConfig 'pointInTimeRecoveryEnabled' $false)
if (-not $network) { Stop-Script "$RealInstance has no private network recorded; cannot copy its network setting." }
if (-not $TierPerHour.ContainsKey($tier)) { Stop-Script "The price of tier '$tier' is not in this script. Add it from the pricing page first, so the estimate is honest." }
Write-Ok "$RealInstance : $version, $tier, $diskGb GB disk, private network $(($network -split '/')[-1]), point-in-time recovery $(if ($pitr) { 'ON' } else { 'OFF' })"

Write-Step 'Backups of the real database (read-only)'
$all = @(Get-Backups)
$good = @($all | Where-Object { (Get-Prop $_ 'status') -eq 'SUCCESSFUL' } | Sort-Object { ConvertTo-Utc ([string](Get-Prop $_ 'endTime' (Get-Prop $_ 'windowStartTime'))) } -Descending)
if ($good.Count -eq 0) { Stop-Script "There is NO successful backup of $RealInstance. Nothing can be restored. Do not go public until one exists." }
if ($BackupId) {
    $chosen = @($good | Where-Object { [string](Get-Prop $_ 'id') -eq $BackupId } | Select-Object -First 1)
    if ($chosen.Count -eq 0) { Stop-Script "Backup $BackupId is not a SUCCESSFUL backup of $RealInstance." }
    $backup = $chosen[0]
} else { $backup = $good[0] }
$backupEnd = ConvertTo-Utc ([string](Get-Prop $backup 'endTime' (Get-Prop $backup 'windowStartTime')))
$backupAge = [DateTime]::UtcNow - $backupEnd
$id = [string](Get-Prop $backup 'id')
$detail = (Invoke-Gcloud @('sql', 'backups', 'describe', $id, '--instance', $RealInstance, '--project', $script:Project, '--format=json')) | ConvertFrom-Json
$bytes = [double](Get-Prop $detail 'maxChargeableBytes' 0)

if ((Get-ExitCode (Find-Tool 'gcloud') @('sql', 'instances', 'describe', $DrillName, '--project', $script:Project, '--format=value(name)')) -eq 0) {
    Stop-Script "$DrillName already exists. Look at it, then run with -Cleanup (or -Compare) first. Nothing was changed."
}

$perHour = $TierPerHour[$tier] + $SsdPerGbHour * $diskGb
$hours = 1
Write-Step 'The plan'
Write-Host "   Backup      : $id ($([string](Get-Prop $backup 'type')), $([string](Get-Prop $backup 'status')))"
Write-Host "   Taken       : finished $(Format-Utc $backupEnd), that is $(Format-Age $backupAge) ago"
Write-Host "   Target      : NEW instance $DrillName ($version, $tier, $diskGb GB SSD, $edition, zonal)"
Write-Host "   Network     : the same private network, NO public address, encrypted connections only, no backups of its own"
Write-Host "   Size        : about $([math]::Round($bytes / 1MB, 1)) MB of data in the backup; the new disk is $diskGb GB"
Write-Host "   Live        : $RealInstance is not changed. The services keep using it."
Write-Host "   Time        : about 10 to 20 minutes in all (the script times it)"
Write-Cost ("estimated about `${0:N2} for {1} hour (about `${2:N3} per hour while $DrillName exists, so about `${3:N2} a day if you forget it). The comparison job costs about `$0." -f ($perHour * $hours), $hours, $perHour, ($perHour * 24))
Confirm-Typed 'RESTORE' "This creates the temporary instance $DrillName and restores backup $id into it. $RealInstance is not touched."

$watch = [Diagnostics.Stopwatch]::StartNew()
Save-DrillRecord @{ instance = $DrillName; backupId = $id; backupFinishedUtc = (Format-Utc $backupEnd); backupAgeMinutesAtStart = [math]::Round($backupAge.TotalMinutes, 0)
    startedUtc = (Format-Utc ([DateTime]::UtcNow)); state = 'creating'; compareJob = ''; cleanedUtc = ''; restoreSeconds = 0; createSeconds = 0; unexpectedDifferences = -1 }

Write-Step "Creating the empty instance $DrillName (the slow part, several minutes)"
Invoke-DrillChange $DrillName @('sql', 'instances', 'create', $DrillName, '--project', $script:Project, '--region', $script:Region,
    '--database-version', $version, '--edition', $edition, '--tier', $tier, '--availability-type', 'ZONAL',
    '--storage-type', 'SSD', '--storage-size', "$diskGb", '--network', $network, '--no-assign-ip', '--ssl-mode', 'ENCRYPTED_ONLY',
    '--no-backup', '--database-flags', 'cloudsql.enable_pg_textsearch=on', '--quiet') -Live
$createSeconds = [math]::Round($watch.Elapsed.TotalSeconds, 0)
Save-DrillRecord @{ createSeconds = $createSeconds; state = 'restoring' }

$new = Get-InstanceJson $DrillName
if ($null -eq $new) { Stop-Script "$DrillName was not created. Nothing else was changed." }
if (Test-HasPublicIp $new) { Stop-Script "$DrillName has a public address, which must not happen. Run -Cleanup now." }
$ip = Get-PrivateIp $new
if (-not $ip) { Stop-Script "$DrillName has no private address. Run -Cleanup, then try again." }
Write-Ok "$DrillName is up with a private address only"

Write-Step "Restoring backup $id into $DrillName (timed)"
$restore = [Diagnostics.Stopwatch]::StartNew()
Invoke-DrillChange $DrillName @('sql', 'backups', 'restore', $id, '--backup-instance', $RealInstance, '--restore-instance', $DrillName, '--project', $script:Project, '--quiet') -Live
$restoreSeconds = [math]::Round($restore.Elapsed.TotalSeconds, 0)
Save-DrillRecord @{ restoreSeconds = $restoreSeconds; state = 'restored' }
Write-Ok ("restore took {0:N0} min {1:N0} s (instance creation {2:N0} s)" -f [math]::Floor($restoreSeconds / 60), ($restoreSeconds % 60), $createSeconds)
Write-Ok "backup was $(Format-Age $backupAge) old when the drill started"

Invoke-DrillCompare $ip
Write-Host ''
Write-Host "The temporary instance still costs money. When you have read the result: scripts\deploy\restore-drill.ps1 -Cleanup" -ForegroundColor Yellow
