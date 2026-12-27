# Read-only status. Creates, changes and deletes NOTHING and prints no secret value.
#  1. Are the foundations (step 2) complete? Terraform's state is compared with what must exist,
#     then Google is asked (read-only) whether the database, bucket and registry really are there.
#  2. Which secrets have a version? Names and version counts only: the list call never returns a value.
#  3. What is deployed so far (stage 1 migrate job, stage 2 services)?
# Run: powershell -ExecutionPolicy Bypass -File scripts\deploy\status.ps1
# Exit code 0 when the foundations are complete, 1 when something is missing. Cost: none.
. "$PSScriptRoot\common.ps1"
Assert-GcloudContext
Test-TfInit
$missing = New-Object Collections.Generic.List[string]

Write-Step 'Foundations in Terraform state (local file, read-only)'
$state = @((Invoke-Tf @('state', 'list')) -split "`r?`n" | Where-Object { $_ })
function Get-StateCount([string]$Prefix) { return @($state | Where-Object { $_.StartsWith($Prefix) }).Count }
$apis = @([regex]::Matches((Get-Content (Join-Path $script:TfDir 'apis.tf') -Raw), '"([a-z]+\.googleapis\.com)"') | ForEach-Object { $_.Groups[1].Value })
$expected = [ordered]@{
    'google_project_service.apis'                      = $apis.Count
    'google_secret_manager_secret.app'                 = @($script:SecretWriter.Keys).Count
    'google_service_account.app'                       = 8
    'google_sql_database_instance.main'                = 1
    'google_sql_database.app'                          = 1
    'google_sql_user.app'                              = 1
    'google_storage_bucket.corpus'                     = 1
    'google_artifact_registry_repository.images'       = 1
    'google_compute_network.main'                      = 1
    'google_compute_subnetwork.run'                    = 1
    'google_service_networking_connection.private_services' = 1
    'google_model_armor_template.screening'            = 1
    'google_project_iam_custom_role.embedding_caller'  = 1
}
foreach ($k in $expected.Keys) {
    $n = Get-StateCount $k
    if ($n -ge $expected[$k]) { Write-Ok "$k : $n of $($expected[$k])" }
    else { Write-Host "   MISSING: $k : $n of $($expected[$k])" -ForegroundColor Red; $missing.Add($k) }
}

Write-Step 'Google, asked read-only'
$enabled = @((Invoke-Gcloud @('services', 'list', '--enabled', '--format=value(config.name)', "--project=$script:Project")) -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
$off = @($apis | Where-Object { $enabled -notcontains $_ })
if ($off.Count -eq 0) { Write-Ok "all $($apis.Count) APIs are enabled" } else { Write-Host "   MISSING: APIs not enabled: $($off -join ', ')" -ForegroundColor Red; $missing.Add('apis') }

$inst = (Invoke-Tf @('output', '-raw', 'db_instance')).Trim()
$ip   = (Invoke-Tf @('output', '-raw', 'db_private_ip')).Trim()
$dbState = if ($inst) { (Invoke-Gcloud @('sql', 'instances', 'describe', $inst, '--project', $script:Project, '--format=value(state)')).Trim() } else { '' }
if ($dbState -eq 'RUNNABLE' -and $ip -match '^\d{1,3}(\.\d{1,3}){3}$') { Write-Ok "Cloud SQL $inst is RUNNABLE with a private address" }
else { Write-Host "   MISSING: Cloud SQL '$inst' state '$dbState', private address '$ip'" -ForegroundColor Red; $missing.Add('cloud sql') }

$bucket = (Invoke-Tf @('output', '-raw', 'corpus_bucket')).Trim()
if ($bucket -and (Get-ExitCode (Find-Tool 'gcloud') @('storage', 'buckets', 'describe', "gs://$bucket", '--project', $script:Project)) -eq 0) { Write-Ok "corpus bucket gs://$bucket exists" }
else { Write-Host "   MISSING: corpus bucket '$bucket'" -ForegroundColor Red; $missing.Add('corpus bucket') }

$registry = (Invoke-Tf @('output', '-raw', 'artifact_registry')).Trim()
$repo = if ($registry) { $registry.Split('/')[-1] } else { '' }
if ($repo -and (Get-ExitCode (Find-Tool 'gcloud') @('artifacts', 'repositories', 'describe', $repo, '--location', $script:Region, '--project', $script:Project)) -eq 0) { Write-Ok "Artifact Registry repository $repo exists" }
else { Write-Host "   MISSING: Artifact Registry repository '$repo'" -ForegroundColor Red; $missing.Add('artifact registry') }

Write-Step 'Secrets: which have a version (counts only, never a value)'
$rows = foreach ($name in $script:SecretWriter.Keys) {
    $s = Get-SecretState $name
    $note = if (-not $s.Exists) { 'secret does not exist' } elseif ($s.SyncPending) { 'HALF-WRITTEN: run 03-add-secrets.ps1 -Replace database-url' } elseif ($s.Enabled -eq 0) { "no value yet: $($script:SecretWriter[$name])" } else { 'ready' }
    if (-not $s.Exists) { $missing.Add("secret $name") }
    [pscustomobject]@{ Secret = $name; Enabled = $s.Enabled; Disabled = $s.Disabled; Destroyed = $s.Destroyed; Status = $note }
}
$rows | Format-Table -AutoSize | Out-String | Write-Host

Write-Step 'Deployed so far'
$migrate = (Get-StateCount 'google_cloud_run_v2_job.ops["migrate"]') -gt 0
$services = Get-StateCount 'google_cloud_run_v2_service.app'
Write-Host "   migrate job (stage 1): $(if ($migrate) { 'created' } else { 'not yet' })"
Write-Host "   services (stage 2): $(if ($services -gt 0) { "$services created" } else { 'not yet' })"

Write-Host ''
if ($missing.Count -eq 0) { Write-Host 'Foundations are complete. Nothing was changed and no value was printed.' -ForegroundColor Green }
else { Stop-Script "Foundations are NOT complete: $($missing -join '; '). Run 02-foundations.ps1 (it is safe to repeat)." }
