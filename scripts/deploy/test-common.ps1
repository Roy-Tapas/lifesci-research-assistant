# Offline test of the helpers in common.ps1 (no cloud, no real tfvars touched).
# Run: powershell -ExecutionPolicy Bypass -File scripts\deploy\test-common.ps1
. "$PSScriptRoot\common.ps1"
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("ignoretest-" + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
$failures = 0
function Assert-Equal($Actual, $Expected, [string]$What) {
    if ($Actual -eq $Expected) { Write-Ok $What } else { Write-Host "   FAIL: $What (got $Actual)" -ForegroundColor Red; $script:failures++ }
}
try {
    Invoke-Native (Find-Tool 'git') @('-C', $tmp, 'init', '-q') | Out-Null
    Set-Content -Path (Join-Path $tmp '.gitignore') -Value 'secret.tfvars' -Encoding ascii
    Assert-Equal (Test-GitIgnored $tmp 'secret.tfvars') $true 'ignored file is reported as ignored'
    Assert-Equal (Test-GitIgnored $tmp 'other.tfvars') $false 'file that is not ignored is reported as not ignored'
    Assert-Equal (Test-GitIgnored $script:RepoRoot 'infra/terraform/terraform.tfvars') $true 'real repo ignores terraform.tfvars'
    # Optional properties, empty objects and one-item lists under Set-StrictMode (the 03-add-secrets.ps1 bug).
    $empty = '{}' | ConvertFrom-Json
    Assert-Equal (Get-Prop $empty 'versions' 'none') 'none' 'a missing property gives the default'
    Assert-Equal (ConvertTo-Array (Get-Prop $empty 'versions')).Count 0 'a missing list is an empty array'
    $one = '{"versions":{"state":"ENABLED"}}' | ConvertFrom-Json
    Assert-Equal (ConvertTo-Array (Get-Prop $one 'versions')).Count 1 'a single item is a list of one'
    $many = '{"versions":[1,2,3]}' | ConvertFrom-Json
    Assert-Equal (ConvertTo-Array (Get-Prop $many 'versions')).Count 3 'a list stays a list'
    $d = 'sha256:' + ('0123456789abcdef' * 4)
    Assert-Equal (Get-PushDigest "r1: digest: $d size: 5") $d 'the digest is read from push output'
    Assert-Equal (Get-PushDigest 'denied') '' 'no digest gives an empty string'
} finally { Remove-Item -Recurse -Force $tmp }
if ($failures) { Stop-Script "$failures test(s) failed." }
Write-Host 'All common.ps1 tests passed.' -ForegroundColor Green
