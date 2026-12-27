# Step 4. Build the five images for linux/amd64 on this computer, push them to Artifact Registry
# and pin them by DIGEST in infra\terraform\images.auto.tfvars.json (never by tag).
# Cost: building is free. Storing images in Artifact Registry is about $0.10 per GB a month
# (0.5 GB free); the five images are well under 3 GB in all, and old ones are cleaned up.
# Needs Docker running and step 2 done. Does not touch your local containers or volumes.
param([switch]$SkipScan)
. "$PSScriptRoot\common.ps1"
. "$PSScriptRoot\secret-scan.ps1"
Assert-GcloudContext
Test-TfInit

$registry = Get-TfOutput 'artifact_registry'
$host_ = $registry.Split('/')[0]
$docker = Find-Tool 'docker'

if (-not $SkipScan) {
    Write-Step 'Secret scan: Git files, everything Docker copies into the images, and Git history'
    try { $leaks = @(Invoke-SecretScan $script:RepoRoot $docker) } catch { Stop-Script "The secret scan could not run: $($_.Exception.Message)" }
    if ($leaks.Count -gt 0) {
        $leaks | ForEach-Object { Write-Host "   $_" -ForegroundColor Red }
        Stop-Script 'gitleaks found something (file, line and rule are listed above; values are never shown). Replace the key if it is real; for a false positive add its fingerprint with a reason to .gitleaksignore.'
    }
    Write-Ok 'no secrets found'
}

Write-Step "Let Docker log in to $host_ (adds a credential helper to your Docker settings; no key is created)"
Invoke-Gcloud @('auth', 'configure-docker', $host_, '--quiet') | Out-Null

$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$sha = (Invoke-Native (Find-Tool 'git') @('-C', $script:RepoRoot, 'rev-parse', '--short', 'HEAD')).Trim()
if ($sha -notmatch '^[0-9a-f]{4,40}$') { Stop-Script "Could not read the Git commit (got '$sha'). Is this a Git repository with a commit?" }
$tag = "r$stamp-$sha"
$images = [ordered]@{}

foreach ($name in 'api', 'ui', 'agent', 'mcp', 'ingestion') {
    Write-Step "Build and push $name"
    $ref = "$registry/${name}:$tag"
    Invoke-Live $docker @('build', '--platform', 'linux/amd64', '-f', (Join-Path $script:RepoRoot "deploy\docker\$name.Dockerfile"), '-t', $ref, $script:RepoRoot)
    $out = Invoke-Native $docker @('push', $ref)
    $digest = Get-PushDigest $out
    if (-not $digest) { Stop-Script "Could not read exactly one digest of $name from the push output. Nothing was pinned." }
    $images[$name] = "$registry/${name}@$digest"
    Write-Ok "$name -> $digest"
}
if ($images.Count -ne 5) { Stop-Script 'Not all five images were pushed. Nothing was pinned.' }

# Keep a record of every release, so rollback can return to the one before.
$releases = Join-Path $script:TfDir 'releases'
New-Item -ItemType Directory -Force -Path $releases | Out-Null
$record = [ordered]@{ images = $images }
Set-TfAutoVar 'images.auto.tfvars.json' $record
Set-TfAutoVar "releases\$tag.json" $record
Write-Host ''
Write-Host "Images pushed and pinned (release $tag). Next: scripts\deploy\05-deploy.ps1" -ForegroundColor Green
