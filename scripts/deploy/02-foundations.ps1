# Step 2. Phase 1: APIs, Artifact Registry, network, Cloud SQL, service accounts, EMPTY secrets,
# the Model Armor template, log retention and alerts. No Cloud Run service yet (no images).
# THIS CREATES BILLABLE RESOURCES. It shows the plan and waits for a typed confirmation.
. "$PSScriptRoot\common.ps1"
Assert-GcloudContext
Test-TfInit

# Terraform needs these two APIs before it can read or enable anything else (the first run failed
# without them). Enabling an API is free and changes nothing else; it is asked first anyway.
Write-Step 'Bootstrap APIs'
$boot = @('cloudresourcemanager.googleapis.com', 'serviceusage.googleapis.com')
$enabled = (Invoke-Gcloud @('services', 'list', '--enabled', '--format=value(config.name)', "--project=$script:Project")) -split '\s+'
$missing = @($boot | Where-Object { $enabled -notcontains $_ })
if ($missing.Count -gt 0) {
    Confirm-Typed 'ENABLE' "This will enable these Google APIs in project ${script:Project} (free): $($missing -join ', ')."
    Invoke-Gcloud (@('services', 'enable') + $missing + @("--project=$script:Project")) | Out-Null
    Write-Ok "enabled: $($missing -join ', ')"
} else { Write-Ok 'cloudresourcemanager and serviceusage are already enabled' }

Write-Step 'Plan (read-only)'
Invoke-Live (Find-Tool 'terraform') @("-chdir=$script:TfDir", 'plan', '-input=false', '-out=phase1.tfplan')

Write-Cost 'Cloud SQL db-g1-small about $26 a month plus about $2 of disk, and about $0 to a few dollars for the rest. It bills by the hour from the moment it is created, whether or not anyone uses the demo. See docs/deploy-runbook.md for the table.'
Write-Host 'Creating the database takes about 10 to 15 minutes.'
Confirm-Typed 'CREATE' "This will create the resources in the plan above in project $script:Project."
Invoke-Live (Find-Tool 'terraform') @("-chdir=$script:TfDir", 'apply', '-input=false', 'phase1.tfplan')
Remove-Item (Join-Path $script:TfDir 'phase1.tfplan') -ErrorAction SilentlyContinue

Write-Host ''
Write-Host 'Foundations are ready. Next: scripts\deploy\03-add-secrets.ps1' -ForegroundColor Green
