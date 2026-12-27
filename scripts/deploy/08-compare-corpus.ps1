# Step 8. Prove the cloud database holds the same passages as your local one. READ-ONLY, free.
# Prints the counts and a fingerprint of every passage's id, section, order and text from both
# databases and says whether they match. No text is printed. Needs the local stack to be running.
. "$PSScriptRoot\common.ps1"
Assert-GcloudContext
$env:GCP_PROJECT_ID = $script:Project
Push-Location $script:RepoRoot
try {
    Write-Step 'Local database'
    $local = (Invoke-Native (Find-Tool 'docker') @('compose', 'exec', '-T', 'api', 'python', '-m', 'api.admin', 'stats')).Trim()
    Write-Host "   $local"
    Write-Step 'Cloud database (runs the lifesci-admin job; its log is read back)'
    $cloud = (Invoke-Native (Find-Tool 'uv') @('run', 'python', '-m', 'api.admin', '--remote', 'stats')).Trim()
    Write-Host "   $cloud"
} finally { Pop-Location }
function Get-Part([string]$Text, [string]$Key) { if ($Text -match "$Key=(\S+)") { return $Matches[1] } return '' }
$same = $true
foreach ($k in 'documents', 'passages', 'fingerprint') {
    $a = Get-Part $local $k; $b = Get-Part $cloud $k
    if ($a -and $a -eq $b) { Write-Ok "$k matches ($a)" } else { Write-Warn2 "$k differs: local=$a cloud=$b"; $same = $false }
}
if (-not $same) { Stop-Script 'The cloud corpus is not the same as the local one. Do not run the evaluations on it yet.' }
Write-Host 'Same 50 papers and the same passages in both places.' -ForegroundColor Green
