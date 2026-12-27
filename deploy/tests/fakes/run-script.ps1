# Test wrapper: runs one deployment script start to finish inside Windows PowerShell, with Read-Host
# answered from a queue (hidden prompts cannot be piped). The script under test is dot-sourced, so
# its own exit code is this process's exit code. Not part of the deployment scripts.
$ErrorActionPreference = 'Stop'
$script:Answers = @()
if ($env:LSCI_ANSWERS) { $script:Answers = @(ConvertFrom-Json $env:LSCI_ANSWERS | ForEach-Object { $_ }) }
function Read-Host {
    param([string]$Prompt, [switch]$AsSecureString)
    $a = ''
    if ($script:Answers.Count -gt 0) { $a = [string]$script:Answers[0]; $script:Answers = @($script:Answers | Select-Object -Skip 1) }
    else { Write-Host "<no answer queued for: $Prompt>" }
    Write-Host "$Prompt  <answered>"
    if ($AsSecureString) {
        $s = New-Object Security.SecureString
        foreach ($c in $a.ToCharArray()) { $s.AppendChar($c) }
        return $s
    }
    return $a
}
$splat = @{}
if ($env:LSCI_ARGS) {
    $o = ConvertFrom-Json $env:LSCI_ARGS
    foreach ($p in $o.PSObject.Properties) { $splat[$p.Name] = $p.Value }
}
.  $env:LSCI_SCRIPT @splat
if ((Test-Path variable:global:LifesciExit)) { exit $global:LifesciExit }
exit 0
