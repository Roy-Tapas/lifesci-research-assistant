# Step 5. Deploy in TWO stages (docs/adr/0021). Safe to run again: a stage that is already done
# says so and changes nothing.
#   -Stage 1  creates ONLY the migrate job. Cloud Run refuses a service or job whose secret has no
#             version, and the migrate job is what writes api-database-url, mcp-database-url and
#             ingest-database-url. After it: run-job.ps1 -Name migrate
#   -Stage 2  creates the four services (the ui stays PRIVATE), the other jobs and the Scheduler
#             jobs. It first checks that every secret they read has an enabled version.
# Each stage shows its plan, STOPS if the plan would destroy or replace anything, and waits for you
# to type DEPLOY.
# Cost: Cloud Run scales to zero and bills only while a request runs; Scheduler is free for the
# first 3 jobs (we use 2). See docs/deploy-runbook.md.
param([ValidateSet(1, 2)][int]$Stage = 0)
. "$PSScriptRoot\common.ps1"
if ($Stage -eq 0) { Stop-Script 'Say which stage: 05-deploy.ps1 -Stage 1 (the migrate job only), then run-job.ps1 -Name migrate, then 05-deploy.ps1 -Stage 2.' }
Assert-GcloudContext
Test-TfInit

$migrateJob = 'google_cloud_run_v2_job.ops["migrate"]'
$planName = "stage$Stage.tfplan"
$planFile = Join-Path $script:TfDir $planName
Remove-Item $planFile -ErrorAction SilentlyContinue

Write-Step 'Pinned images'
$imagesFile = Join-Path $script:TfDir 'images.auto.tfvars.json'
if (-not (Test-Path $imagesFile)) { Stop-Script 'No images are pinned yet. Run 04-build-push.ps1 first.' }
try { $pinned = Get-Content $imagesFile -Raw | ConvertFrom-Json } catch { Stop-Script 'images.auto.tfvars.json is not valid JSON. Run 04-build-push.ps1 again.' }
$images = Get-Prop $pinned 'images'
foreach ($n in 'api', 'ui', 'agent', 'mcp', 'ingestion') {
    $ref = [string](Get-Prop $images $n '')
    if ($ref -notmatch '@sha256:[0-9a-f]{64}$') { Stop-Script "The pinned image '$n' is missing or not pinned by digest. Run 04-build-push.ps1 again." }
}
Write-Ok 'all five images are pinned by digest'

Write-Step 'What exists already (Terraform state, read-only)'
$state = @((Invoke-Tf @('state', 'list')) -split "`r?`n" | Where-Object { $_ })
if ($state.Count -eq 0) { Stop-Script 'Terraform state is empty. Run 02-foundations.ps1 first.' }
$servicesExist = (@($state | Where-Object { $_.StartsWith('google_cloud_run_v2_service.app') }).Count -gt 0)
$migrateExists = (@($state | Where-Object { $_ -ceq $migrateJob }).Count -gt 0)
$publicBinding = 'google_cloud_run_v2_service_iam_member.ui_public'
$uiIsPublic = (@($state | Where-Object { $_.StartsWith($publicBinding) }).Count -gt 0)
Write-Ok "$($state.Count) resources in the state; migrate job exists: $migrateExists; services exist: $servicesExist"
if ($uiIsPublic) { Write-Ok 'the ui is PUBLIC now; a plan that would remove that is refused below' } else { Write-Ok 'the ui is private now' }
if ($Stage -eq 1 -and $servicesExist) { Stop-Script 'The services already exist, so stage 1 is behind you. A stage 1 plan would DELETE them. Run: 05-deploy.ps1 -Stage 2' }
if ($Stage -eq 2 -and -not $migrateExists) { Stop-Script 'The migrate job does not exist yet. Run 05-deploy.ps1 -Stage 1, then run-job.ps1 -Name migrate, then this.' }

Write-Step "Secrets that stage $Stage reads (names and versions only; no value is read)"
Assert-SecretsReady $script:StageSecrets["$Stage"] "Stage $Stage"
if ($Stage -eq 2) { Write-Ok 'every secret the services and jobs read has an enabled version' }

Write-Step "Plan for stage $Stage (read-only)"
$code = Invoke-LiveCode (Find-Tool 'terraform') @("-chdir=$script:TfDir", 'plan', '-input=false', '-detailed-exitcode', '-var', "deploy_stage=$Stage", "-out=$planName") @(0, 2)
try {
    if ($code -eq 0) {
        Write-Ok "Nothing to change: stage $Stage is already deployed."
        if ($uiIsPublic) { Write-Ok 'public access is kept' }
    } else {
        $changes = Get-PlanChanges $planFile
        $destroys = @($changes | Where-Object { Test-ChangeDestroys $_ })
        $removesPublic = @($destroys | Where-Object { $_.Address.StartsWith($publicBinding) })
        if ($removesPublic.Count -gt 0) {
            Stop-Script 'This plan would REMOVE the ui''s public access (ui_public is false in the plan but the ui is public). Nothing was changed. Check infra\terraform\public.auto.tfvars.json says {"ui_public": true}, then run this again.'
        }
        if ($destroys.Count -gt 0) {
            foreach ($c in $destroys) { Write-Host "   WOULD DESTROY OR REPLACE: $($c.Address) ($($c.Actions -join ', '))" -ForegroundColor Red }
            Stop-Script 'The plan would destroy or replace the resources listed above. Nothing was changed. Do not force it: show this list to Claude.'
        }
        $real = @($changes | Where-Object { Test-ChangeIsReal $_ })
        if ($Stage -eq 1) {
            $other = @($real | Where-Object { $_.Address -cne $migrateJob })
            if ($other.Count -gt 0) {
                foreach ($c in $other) { Write-Host "   NOT EXPECTED IN STAGE 1: $($c.Address) ($($c.Actions -join ', '))" -ForegroundColor Red }
                Stop-Script 'Stage 1 may only create the migrate job, and the plan touches more. Nothing was changed.'
            }
        }
        if ($real.Count -eq 0) {
            Write-Ok "Nothing to change: stage $Stage is already deployed."
            if ($uiIsPublic) { Write-Ok 'public access is kept' }
        } else {
            Write-Host ''
            if ($uiIsPublic) { Write-Ok 'public access is kept: the plan does not touch the ui''s public binding' }
            Write-Host "Stage $Stage will change $($real.Count) resource(s); none is destroyed or replaced:" -ForegroundColor Cyan
            foreach ($c in $real) { Write-Host "   $($c.Actions -join ',')  $($c.Address)" }
            $what = if ($Stage -eq 1) { 'This will create the migrate job only.' } else { 'This will create or update the services and jobs in the plan above. The ui keeps its present state, private or public.' }
            Confirm-Typed 'DEPLOY' $what
            # From here the stage may exist in the cloud, so later plain applies (rollback, go-public) must keep it.
            Set-TfAutoVar 'deploy_stage.auto.tfvars.json' ([ordered]@{ deploy_stage = $Stage })
            Invoke-Live (Find-Tool 'terraform') @("-chdir=$script:TfDir", 'apply', '-input=false', $planName)
            Write-Ok "stage $Stage applied"
        }
    }
} finally {
    Remove-Item $planFile -ErrorAction SilentlyContinue
}

Write-Host ''
if ($Stage -eq 1) {
    Write-Host 'Stage 1 done. Next, create the schema and the three limited roles (this writes the three database-url secrets):' -ForegroundColor Green
    Write-Host '  powershell -ExecutionPolicy Bypass -File scripts\deploy\run-job.ps1 -Name migrate' -ForegroundColor Green
    Write-Host 'Then: scripts\deploy\05-deploy.ps1 -Stage 2' -ForegroundColor Green
} else {
    Write-Host 'Stage 2 done. The services are deployed; the ui is public only if it already was. Next: scripts\deploy\07-upload-corpus.ps1, then run-job.ps1 -Name ingest, then 06-smoke-test.ps1' -ForegroundColor Green
}
