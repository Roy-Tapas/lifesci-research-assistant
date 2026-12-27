# Pause the demo: the ui stops accepting anonymous visitors (about a minute) and the app's own
# kill switch can also be turned on. Nothing is deleted; Cloud SQL keeps running (and billing).
# Cost: none. Reverse with go-public.ps1.
param([switch]$KillSwitch)
. "$PSScriptRoot\common.ps1"
Assert-GcloudContext
Test-TfInit
Set-TfAutoVar 'public.auto.tfvars.json' ([ordered]@{ ui_public = $false })
Invoke-Live (Find-Tool 'terraform') @("-chdir=$script:TfDir", 'apply', '-input=false', '-auto-approve', '-target=google_cloud_run_v2_service_iam_member.ui_public')
$urls = Get-ServiceUrls
$code = Get-HttpStatus "$($urls.ui)/health"
if ($code -eq 403 -or $code -eq 401) { Write-Ok "ui is private again (anonymous calls get $code)" } else { Write-Warn2 "ui answered $code; IAM can take a minute. Check again shortly." }
if ($KillSwitch) {
    $env:GCP_PROJECT_ID = $script:Project
    Push-Location $script:RepoRoot
    try { & (Find-Tool 'uv') run python -m api.admin --remote kill-switch on } finally { Pop-Location }
}
Write-Host 'Paused. To stop the Cloud SQL bill as well, see "Tear down" in the runbook.' -ForegroundColor Green
