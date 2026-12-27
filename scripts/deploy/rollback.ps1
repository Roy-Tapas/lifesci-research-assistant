# Roll a service back to its previous Cloud Run revision at once (seconds, no rebuild), or return
# every service to an earlier release.
#   rollback.ps1 -Service api            move traffic to the revision before the latest
#   rollback.ps1 -Release r20261225-1030-abc1234   re-apply that release's pinned images
# Cost: none. Database migrations are forward-only, so a rollback only works when the older
# image still runs on the newer schema (the runbook explains the rule).
param([ValidateSet('ui', 'api', 'agent', 'mcp')][string]$Service, [string]$Release)
. "$PSScriptRoot\common.ps1"
Assert-GcloudContext
if ($Service -and $Release) { Stop-Script 'Give -Service or -Release, not both.' }
if (-not $Service -and -not $Release) {
    Write-Host 'Releases on this computer:'
    Get-ChildItem (Join-Path $script:TfDir 'releases') -Filter *.json -ErrorAction SilentlyContinue | Sort-Object Name | ForEach-Object { Write-Host "  $($_.BaseName)" }
    Stop-Script 'Give -Service <name> or -Release <name>.'
}
if ($Service) {
    $names = @((Invoke-Gcloud @('run', 'revisions', 'list', '--service', "lifesci-$Service", '--region', $script:Region, '--project', $script:Project, '--format=value(name)', '--sort-by=~metadata.creationTimestamp', '--limit=2')) -split "`r?`n" | Where-Object { $_ })
    if ($names.Count -lt 2) { Stop-Script 'There is no earlier revision to return to.' }
    Confirm-Typed 'ROLLBACK' "Send all traffic of lifesci-$Service to revision $($names[1]) (now: $($names[0]))."
    Invoke-Live (Find-Tool 'gcloud') @('run', 'services', 'update-traffic', "lifesci-$Service", '--to-revisions', "$($names[1])=100", '--region', $script:Region, '--project', $script:Project)
    Write-Warn2 'Terraform still points at the newer image. To make this permanent run -Release, or the next 05-deploy.ps1 will move traffic to the newest revision again.'
} else {
    $file = Join-Path $script:TfDir "releases\$Release.json"
    if (-not (Test-Path $file)) { Stop-Script "No such release: $Release" }
    Confirm-Typed 'ROLLBACK' "Pin every image to release $Release and apply."
    Copy-Item $file (Join-Path $script:TfDir 'images.auto.tfvars.json') -Force
    Test-TfInit
    Invoke-Live (Find-Tool 'terraform') @("-chdir=$script:TfDir", 'apply', '-input=false', '-auto-approve')
}
Write-Host 'Rolled back. Turn on the kill switch first if answers are wrong: pause-demo.ps1 -KillSwitch' -ForegroundColor Green
