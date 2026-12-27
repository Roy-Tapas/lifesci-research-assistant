# Step 1. Checks before anything is created. READ-ONLY: it creates, changes and enables nothing.
# Costs nothing. Run: powershell -File scripts\deploy\01-check.ps1   [-RunTests]
param([switch]$RunTests)
. "$PSScriptRoot\common.ps1"

Write-Step 'Tools'
foreach ($t in 'gcloud', 'terraform', 'docker', 'git', 'uv', 'gitleaks') { Write-Ok "$t -> $(Find-Tool $t)" }

Write-Step 'Google Cloud login and project (read-only)'
Assert-GcloudContext
$state = (Invoke-Gcloud @('projects', 'describe', $script:Project, '--format=value(lifecycleState)')).Trim()
if ($state -ne 'ACTIVE') { Stop-Script "Project state is '$state'." }
$billing = (Invoke-Gcloud @('billing', 'projects', 'describe', $script:Project, '--format=value(billingEnabled)')).Trim()
if ($billing -ne 'True') { Stop-Script 'Billing is not enabled on the project (you must do this in the console).' }
Write-Ok 'project active, billing enabled'
$null = Invoke-Gcloud @('auth', 'application-default', 'print-access-token')
Write-Ok 'application default credentials work'

Write-Step 'Organization policies that could block the plan (read-only)'
foreach ($c in 'iam.allowedPolicyMemberDomains', 'run.allowedIngress', 'sql.restrictPublicIp', 'iam.disableServiceAccountKeyCreation') {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $o = & (Find-Tool 'gcloud') resource-manager org-policies describe $c --effective --project $script:Project 2>&1 | Out-String
    $ErrorActionPreference = $old
    $line = ($o -split "`n" | Where-Object { $_ -match 'allValues|enforced|deniedValues|allowedValues' } | Select-Object -First 1)
    Write-Host "   $c : $(if ($line) { $line.Trim() } else { 'not set' })"
}

Write-Step 'Git: clean tree, no backups or state tracked, no secrets (gitleaks)'
Push-Location $script:RepoRoot
try {
    $dirty = (git status --porcelain)
    if ($dirty) { Write-Warn2 'The working tree has uncommitted changes. The images are built from the files on disk.' } else { Write-Ok 'working tree clean' }
    $bad = git ls-files | Select-String -Pattern '\.(dump|backup|tfstate|tfvars)(\.|$)|^backups/|\.sql\.gz$|\.pgdump$' | Where-Object { $_ -notmatch 'tfvars\.example' }
    if ($bad) { Stop-Script "Files that must not be in Git are tracked: $($bad -join ', ')" } else { Write-Ok 'no database backups, state or tfvars tracked' }
    if ((Get-ExitCode (Find-Tool 'gitleaks') @('git', '--no-banner', '--redact')) -ne 0) { Stop-Script 'gitleaks found something in the Git history. Run: gitleaks git --redact' }
    Write-Ok 'gitleaks: no leaks in history'
} finally { Pop-Location }

Write-Step 'terraform.tfvars (your own values; Git ignores it)'
$tfvars = Join-Path $script:TfDir 'terraform.tfvars'
if (-not (Test-Path $tfvars)) { Stop-Script 'infra\terraform\terraform.tfvars is missing. Copy terraform.tfvars.example to it and fill it in.' }
$text = Get-Content $tfvars -Raw
if ($text -match 'REPLACE_ME') { Stop-Script 'terraform.tfvars still has the Turnstile placeholder. Put your PUBLIC Turnstile site key (starts with 0x) in turnstile_site_key.' }
if ($text -match 'you@example\.com') { Stop-Script 'terraform.tfvars still has the example email address.' }
Write-Ok 'terraform.tfvars exists and has no placeholder'
if (Test-GitIgnored $script:RepoRoot 'infra/terraform/terraform.tfvars') { Write-Ok 'Git ignores terraform.tfvars and the Terraform state' } else { Stop-Script 'Git does NOT ignore terraform.tfvars.' }

Write-Step 'The local papers match checksums.json (read-only, free)'
Push-Location $script:RepoRoot
try {
    Invoke-Live (Find-Tool 'uv') @('run', 'python', '-c', 'import json,sys,pathlib,hashlib; c=json.loads(pathlib.Path(''data/raw/checksums.json'').read_text()); bad=[k for k,v in c.items() if hashlib.sha256(pathlib.Path(''data/raw'',k).read_bytes()).hexdigest()!=v]; print(len(c),''files,'',len(bad),''differ''); sys.exit(1 if bad or len(c)!=50 else 0)')
} finally { Pop-Location }

Write-Step 'Terraform: format and validate (offline, free)'
Test-TfInit
Invoke-Tf @('fmt', '-check', '-recursive') | Out-Null
Invoke-Tf @('validate') | Out-Null
Write-Ok 'terraform fmt and validate pass'

if ($RunTests) {
    Write-Step 'Tests and linters (local, free)'
    Push-Location $script:RepoRoot
    try {
        Invoke-Live (Find-Tool 'uv') @('run', 'pytest', '-q')
        Invoke-Live (Find-Tool 'uv') @('run', 'mypy')
        Invoke-Live (Find-Tool 'uv') @('run', 'ruff', 'check', '.')
    } finally { Pop-Location }
}

Write-Host ''
Write-Host 'All checks passed. Nothing was created. Next: scripts\deploy\02-foundations.ps1' -ForegroundColor Green
