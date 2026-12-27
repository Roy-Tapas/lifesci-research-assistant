# Step 6. Smoke test. Works in both states, and says which one it found:
#   private - nobody without a login can reach any service;
#   public  - only the ui answers without a login; the api, agent and mcp must still refuse.
# It reads the ui's access list first (read-only) to know which state to expect, then checks the
# real answers against it. Calls every service with YOUR login (add your account to
# operator_members in terraform.tfvars). Read-only; costs a few requests (far inside the free
# tier). It asks no question and makes no Claude or Model Armor call.
. "$PSScriptRoot\common.ps1"
Assert-GcloudContext
Test-TfInit
$urls = Get-ServiceUrls
$failed = 0
function Check([string]$What, [bool]$Pass) {
    if ($Pass) { Write-Ok $What } else { Write-Host "   FAIL: $What" -ForegroundColor Red; $script:failed++ }
}

# Cloud Run answers some paths ending in "z" (/healthz is one) with its own 404 and never forwards
# them to the container, so every call through a run.app address uses /health and /ready. A 404 is
# never a pass: before the container is reached IAM answers 401 or 403 on a real path.
function Get-ServiceMembers([string]$Name) {
    return [string](Invoke-Gcloud @('run', 'services', 'get-iam-policy', "lifesci-$Name", '--region', $script:Region, '--project', $script:Project, '--format=value(bindings.members)'))
}
$anyone = 'allUsers|allAuthenticatedUsers'
$uiIsPublic = ((Get-ServiceMembers 'ui') -match $anyone)
if ($uiIsPublic) { Write-Step 'The ui is PUBLIC. Expected: the ui answers without a login; api, agent and mcp refuse' }
else { Write-Step 'The ui is PRIVATE. Expected: nobody without a login can reach any service' }

Write-Step 'Without a login (the ui 200 only when public; every other service 403 or 401)'
foreach ($n in 'ui', 'api', 'agent', 'mcp') {
    $code = Get-HttpStatus "$($urls.$n)/health"
    if ($n -eq 'ui' -and $uiIsPublic) { Check "ui without a token -> $code (public: expect 200)" ($code -eq 200) }
    else { Check "$n without a token -> $code (expect refusal)" ($code -eq 403 -or $code -eq 401) }
}

Write-Step 'With your own identity token (expect 200)'
$token = (Invoke-Gcloud @('auth', 'print-identity-token')).Trim()
foreach ($p in @(@('ui', '/health'), @('api', '/health'), @('api', '/ready'), @('agent', '/health'), @('agent', '/ready'), @('mcp', '/health'))) {
    $code = Get-HttpStatus "$($urls.($p[0]))$($p[1])" $token
    Check "$($p[0])$($p[1]) -> $code" ($code -eq 200)
}
$token = $null

Write-Step 'Who may call each service (access lists)'
foreach ($n in 'ui', 'api', 'agent', 'mcp') {
    $policy = Get-ServiceMembers $n
    if ($n -eq 'ui' -and $uiIsPublic) { Check 'lifesci-ui is open to everyone (that is the one public door)' ($policy -match 'allUsers') }
    else { Check "lifesci-$n has no allUsers or allAuthenticatedUsers" ($policy -notmatch $anyone) }
}

Write-Step 'Database path through the admin job'
$env:GCP_PROJECT_ID = $script:Project
Push-Location $script:RepoRoot
try {
    & (Find-Tool 'uv') run python -m api.admin --remote link report
    Check 'admin job ran and read the database' ($LASTEXITCODE -eq 0)
} finally { Pop-Location }

Write-Host ''
if ($failed -eq 0) {
    if ($uiIsPublic) { Write-Host 'Smoke test passed. The ui is public; the api, agent and mcp still refuse anonymous calls.' -ForegroundColor Green }
    else { Write-Host 'Private smoke test passed. Still private. Next: check the screening (runbook), then go-public.ps1.' -ForegroundColor Green }
} else {
    Stop-Script "$failed check(s) failed. If the demo is public, run pause-demo.ps1; if not, do not go public. See docs/deploy-runbook.md, 'If a check fails'."
}
