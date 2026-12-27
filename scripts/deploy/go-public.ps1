# Open the ui to the internet. Only the ui becomes public; api, agent and mcp stay private.
# The daily limits and spend caps in the database apply from the first question: $5 a day for the
# public pool and $5 for recruiter links. Anthropic's own monthly cap must already be set.
. "$PSScriptRoot\common.ps1"
Assert-GcloudContext
Test-TfInit
Write-Host 'Before you continue, confirm these are done (the runbook says how):' -ForegroundColor Yellow
Write-Host '  - Anthropic monthly cap is $50 with auto-reload off, and 50% / 80% emails are on'
Write-Host '  - The private smoke test (06-smoke-test.ps1) passed'
Write-Host '  - scripts\run_screening_live.py passed against Model Armor'
Write-Host '  - Turnstile widget allows the ui hostname, and terraform.tfvars has turnstile_site_key'
Confirm-Typed 'GO PUBLIC' 'This lets anyone with the link open the ui.'
Set-TfAutoVar 'public.auto.tfvars.json' ([ordered]@{ ui_public = $true })
Invoke-Live (Find-Tool 'terraform') @("-chdir=$script:TfDir", 'apply', '-input=false', '-auto-approve', '-target=google_cloud_run_v2_service_iam_member.ui_public')
# A targeted apply prints Terraform's outputs from the state it did not refresh, so a line such as
# "ui_public = false" may be old. The truth is the ui's access list at Google, read here.
$uiMembers = [string](Invoke-Gcloud @('run', 'services', 'get-iam-policy', 'lifesci-ui', '--region', $script:Region, '--project', $script:Project, '--format=value(bindings.members)'))
if ($uiMembers -match 'allUsers') { Write-Ok 'Confirmed from Google: the ui is public (allUsers may invoke lifesci-ui). Ignore any older "ui_public = false" line printed above.' }
else { Write-Warn2 'Google does not list allUsers on lifesci-ui yet. IAM can take a minute; run 06-smoke-test.ps1 to see the real state.' }
$urls = Get-ServiceUrls
$code = Get-HttpStatus "$($urls.ui)/health"
if ($code -eq 200) { Write-Ok "ui is public: $($urls.ui)" } else { Write-Warn2 "ui answered $code; IAM can take a minute to apply. Try again shortly." }
foreach ($n in 'api', 'agent', 'mcp') {
    $c = Get-HttpStatus "$($urls.$n)/health"
    if ($c -ne 403 -and $c -ne 401) { Stop-Script "$n answered $c without a token. Run pause-demo.ps1 now." }
}
Write-Ok 'api, agent and mcp still refuse anonymous calls'
Write-Host "Pause at any time with: powershell -File scripts\deploy\pause-demo.ps1" -ForegroundColor Green
