# Shared helpers for the deployment scripts. Dot-source it: . "$PSScriptRoot\common.ps1"
# Plain ASCII on purpose: it must run in Windows PowerShell 5.1 and PowerShell 7.
# Nothing here prints, logs or passes a secret on a command line.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$script:Project = 'your-gcp-project-id'
$script:Region  = 'us-central1'
$script:RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$script:TfDir    = Join-Path $script:RepoRoot 'infra\terraform'

# Tools installed by hand into %USERPROFILE%\tools\bin are found too.
$userBin = Join-Path $env:USERPROFILE 'tools\bin'
if (Test-Path $userBin) { $env:PATH = "$userBin;$env:PATH" }

function Write-Step([string]$Text)  { Write-Host ""; Write-Host "== $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text)    { Write-Host "   ok: $Text" -ForegroundColor Green }
function Write-Warn2([string]$Text) { Write-Host "   WARNING: $Text" -ForegroundColor Yellow }
function Write-Cost([string]$Text)  { Write-Host "   COST: $Text" -ForegroundColor Magenta }
# Tests that run a script inside another script read $global:LifesciExit, because "exit" in a
# dot-sourced script only ends that script.
function Stop-Script([string]$Text) { Write-Host "   STOP: $Text" -ForegroundColor Red; $global:LifesciExit = 1; exit 1 }

function Find-Tool([string]$Name) {
    $found = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $found) { Stop-Script "$Name was not found on PATH. See docs/deploy-runbook.md, 'Tools'." }
    return $found.Source
}

# Helpers for data that comes back from JSON or from a pipeline. Under Set-StrictMode a missing
# property is an error, an empty JSON object has no properties, and a one-item list arrives as
# the bare item. Always read optional properties with Get-Prop and lists with ConvertTo-Array.
function Get-Prop($Object, [string]$Name, $Default = $null) {
    if ($null -eq $Object) { return $Default }
    if ($Object -is [Collections.IDictionary]) {
        if (@($Object.Keys) -contains $Name) { return $Object[$Name] }
        return $Default
    }
    $p = $Object.PSObject.Properties[$Name]
    if ($null -eq $p) { return $Default }
    return $p.Value
}

# Always an array, never $null: nothing -> empty, one item -> one item, a list -> the list.
# Use it WITHOUT wrapping it in @() (the comma keeps an empty array from vanishing).
function ConvertTo-Array($Value) {
    if ($null -eq $Value) { return , @() }
    if ($Value -is [string] -or $Value -is [Collections.IDictionary]) { return , @($Value) }
    if ($Value -is [Collections.IEnumerable]) {
        $list = New-Object Collections.Generic.List[object]
        foreach ($item in $Value) { if ($null -ne $item) { $list.Add($item) } }
        return , $list.ToArray()
    }
    return , @($Value)
}

# A short name for a command in an error message: the first word that is not an option or a path
# (git -C <path> rev-parse -> rev-parse).
function Get-ArgLabel([string[]]$Arguments) {
    foreach ($a in @($Arguments)) { if ($a -and $a -notmatch '^-' -and $a -notmatch '[\\/:]') { return $a } }
    return ''
}

# Run a native program and stop on a non-zero exit code. Returns what it wrote to STANDARD OUTPUT
# as text. What it wrote to standard error is shown only when it fails, so a notice such as "update
# available" can never end up inside a value (a project id, an address, a digest).
function Invoke-Native([string]$Exe, [string[]]$Arguments) {
    # Windows PowerShell 5.1 turns a program's stderr text into error records; take them apart.
    $global:LASTEXITCODE = 0
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $all = @(& $Exe @Arguments 2>&1) } finally { $ErrorActionPreference = $old }
    $code = $LASTEXITCODE
    $out = New-Object Collections.Generic.List[string]
    $err = New-Object Collections.Generic.List[string]
    foreach ($item in $all) {
        if ($item -is [Management.Automation.ErrorRecord]) { $err.Add($item.ToString()) } else { $out.Add([string]$item) }
    }
    if ($code -ne 0) {
        foreach ($line in @($out) + @($err)) { Write-Host "   $line" }
        Stop-Script "$([IO.Path]::GetFileName($Exe)) $(Get-ArgLabel $Arguments) failed (exit code $code)."
    }
    return (($out -join "`n")).TrimEnd()
}

function Invoke-Gcloud([string[]]$Arguments) { return Invoke-Native (Find-Tool 'gcloud') $Arguments }
function Invoke-Tf([string[]]$Arguments)     { return Invoke-Native (Find-Tool 'terraform') (@("-chdir=$script:TfDir") + $Arguments) }

# Run a program, hide its output and return only its exit code (for checks).
function Get-ExitCode([string]$Exe, [string[]]$Arguments) {
    $global:LASTEXITCODE = 0
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $Exe @Arguments 2>&1 | Out-Null } finally { $ErrorActionPreference = $old }
    return $LASTEXITCODE
}

# True when Git ignores the path (relative to the repository). Reads the exit code, not the text:
# "git check-ignore -q" prints nothing, so using it directly in an if() is always false.
function Test-GitIgnored([string]$RepoRoot, [string]$RelativePath) {
    return ((Get-ExitCode (Find-Tool 'git') @('-C', $RepoRoot, 'check-ignore', '-q', '--', $RelativePath)) -eq 0)
}

# Like Invoke-Native but the output goes straight to the screen (long commands). Exit codes in
# $AllowedCodes count as success (terraform plan -detailed-exitcode uses 0 and 2). Returns the code
# through Invoke-LiveCode; Invoke-Live returns nothing.
function Invoke-LiveCode([string]$Exe, [string[]]$Arguments, [int[]]$AllowedCodes = @(0)) {
    $global:LASTEXITCODE = 0
    & $Exe @Arguments | Out-Host
    $code = $LASTEXITCODE
    if ($AllowedCodes -notcontains $code) {
        Stop-Script "$([IO.Path]::GetFileName($Exe)) $(Get-ArgLabel $Arguments) failed (exit code $code)."
    }
    return $code
}
function Invoke-Live([string]$Exe, [string[]]$Arguments) { $null = Invoke-LiveCode $Exe $Arguments }

function Get-TfOutput([string]$Name) {
    $value = (Invoke-Tf @('output', '-raw', $Name)).Trim()
    if (-not $value) { Stop-Script "Terraform output '$Name' is empty. Run 02-foundations.ps1 and let it finish." }
    return $value
}

function Assert-GcloudContext {
    $account = (Invoke-Gcloud @('config', 'get-value', 'account')).Trim()
    $project = (Invoke-Gcloud @('config', 'get-value', 'project')).Trim()
    if ($project -ne $script:Project) {
        Stop-Script "gcloud's project is '$project', not '$($script:Project)'. Run: gcloud config set project $($script:Project)"
    }
    if (-not $account) { Stop-Script 'Not logged in. Run: gcloud auth login' }
    Write-Ok "gcloud project $project, region $($script:Region)"
}

function Confirm-Typed([string]$Phrase, [string]$What) {
    Write-Host ""
    Write-Host $What -ForegroundColor Yellow
    $answer = Read-Host "Type exactly  $Phrase  to continue, or press Enter to cancel"
    if ($answer -cne $Phrase) { Write-Host 'Cancelled. Nothing was changed.'; $global:LifesciExit = 0; exit 0 }
}

function Confirm-YesNo([string]$What) {
    $answer = Read-Host "$What [y/N]"
    return ($answer -match '^(y|yes)$')
}

# A short-lived access token for REST calls made inside this process (never printed, never put
# on a command line, kept in memory for 20 minutes).
$script:Token = $null
$script:TokenTime = [DateTime]::MinValue
function Get-AccessToken {
    if ($script:Token -and ([DateTime]::UtcNow - $script:TokenTime).TotalMinutes -lt 20) { return $script:Token }
    $script:Token = (Invoke-Gcloud @('auth', 'print-access-token')).Trim()
    if (-not $script:Token) { Stop-Script 'gcloud returned no access token. Run: gcloud auth login' }
    $script:TokenTime = [DateTime]::UtcNow
    return $script:Token
}

# Offline tests send the REST calls to a fake server on this computer. The override is honoured
# only for a loopback address, so a stray variable can never send the access token elsewhere.
function Get-ApiTarget([string]$Url) {
    $base = $env:LIFESCI_GOOGLE_API_BASE
    if (-not $base) { return $Url }
    if ($base -notmatch '^http://(127\.0\.0\.1|localhost):\d+$') { Stop-Script 'LIFESCI_GOOGLE_API_BASE must be http://127.0.0.1:<port>. Unset it.' }
    $u = [Uri]$Url
    return "$base/$($u.Host)$($u.PathAndQuery)"
}

# Calls a Google REST API with this process's own token. Returns the reply as an object; an empty
# reply (HTTP 200 with {} or no body) is an EMPTY OBJECT, never $null, so read it with Get-Prop.
# With -NotFoundOk a 404 returns $null. Any other failure stops with the status code (never the
# request or its body, which can hold a secret). Temporary failures (429, 5xx, no answer) are
# tried again up to three times; every call here is safe to repeat with the same body.
function Invoke-GoogleApi([string]$Method, [string]$Url, $Body = $null, [switch]$NotFoundOk) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $target = Get-ApiTarget $Url
    $json = $null
    if ($null -ne $Body) { $json = ($Body | ConvertTo-Json -Depth 6 -Compress) }
    $delay = 2
    if ($env:LIFESCI_API_RETRY_DELAY) { $delay = [int]$env:LIFESCI_API_RETRY_DELAY }
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $headers = @{ Authorization = "Bearer $(Get-AccessToken)" }
        $status = 0; $reason = ''
        try {
            if ($null -eq $json) { $r = Invoke-RestMethod -Method $Method -Uri $target -Headers $headers -TimeoutSec 120 }
            else { $r = Invoke-RestMethod -Method $Method -Uri $target -Headers $headers -TimeoutSec 120 -ContentType 'application/json' -Body $json }
            if ($null -eq $r -or $r -is [string]) { return (New-Object PSObject) }
            return $r
        } catch {
            $reason = $_.Exception.Message
            $resp = Get-Prop $_.Exception 'Response'
            if ($null -ne $resp) { $status = [int](Get-Prop $resp 'StatusCode' 0) }
        }
        if ($status -eq 404 -and $NotFoundOk) { return $null }
        $temporary = ($status -eq 0 -or $status -eq 429 -or $status -ge 500)
        if ($temporary -and $attempt -lt 3) { Start-Sleep -Seconds $delay; continue }
        $path = ([Uri]$Url).AbsolutePath
        Stop-Script "Google API $Method $path failed: HTTP $status. $reason"
    }
}

function Get-HttpStatus([string]$Url, [string]$Token = '') {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $headers = @{}
    if ($Token) { $headers['Authorization'] = "Bearer $Token" }
    try {
        $r = Invoke-WebRequest -Uri $Url -Headers $headers -UseBasicParsing -TimeoutSec 60
        return [int]$r.StatusCode
    } catch {
        $resp = Get-Prop $_.Exception 'Response'
        if ($null -ne $resp) { return [int](Get-Prop $resp 'StatusCode' 0) }
        return 0
    }
}

# The four service URLs from Terraform. Stops with a clear message when they are missing.
function Get-ServiceUrls {
    $json = Invoke-Tf @('output', '-json', 'service_urls')
    try { $urls = $json | ConvertFrom-Json } catch { Stop-Script 'terraform output service_urls is not valid JSON. Run 02-foundations.ps1 first.' }
    foreach ($n in 'ui', 'api', 'agent', 'mcp') {
        if (-not (Get-Prop $urls $n)) { Stop-Script "terraform output service_urls has no '$n' address. Run 02-foundations.ps1 first." }
    }
    return $urls
}

function Set-TfAutoVar([string]$FileName, $Object) {
    $path = Join-Path $script:TfDir $FileName
    ($Object | ConvertTo-Json -Depth 5) | Set-Content -Path $path -Encoding ascii
}

function Test-TfInit {
    if (-not (Test-Path (Join-Path $script:TfDir '.terraform'))) {
        Write-Step 'terraform init (downloads the Google provider; free)'
        Invoke-Tf @('init', '-input=false') | Out-Null
    }
}

# ------------------------------------------------------------------------------ secrets
# Every secret a stage needs, and the script that fills it. docs/adr/0021: Cloud Run refuses a
# service or job that reads a secret with no version, so these are checked BEFORE a stage runs.
$script:SecretWriter = [ordered]@{
    'database-url'          = 'scripts\deploy\03-add-secrets.ps1'
    'anthropic-api-key'     = 'scripts\deploy\03-add-secrets.ps1'
    'mcp-token'             = 'scripts\deploy\03-add-secrets.ps1'
    'visitor-assertion-key' = 'scripts\deploy\03-add-secrets.ps1'
    'ui-secret'             = 'scripts\deploy\03-add-secrets.ps1'
    'turnstile-secret'      = 'scripts\deploy\03-add-secrets.ps1'
    'api-database-url'      = 'scripts\deploy\run-job.ps1 -Name migrate'
    'mcp-database-url'      = 'scripts\deploy\run-job.ps1 -Name migrate'
    'ingest-database-url'   = 'scripts\deploy\run-job.ps1 -Name migrate'
}
# Stage 1 creates only the migrate job (it reads the owner URL). Stage 2 creates everything else.
$script:StageSecrets = @{ '1' = @('database-url'); '2' = @($script:SecretWriter.Keys) }

# Marker kept on the database-url secret while the database password and the stored URL could
# disagree: set before the password is changed, cleared after the new URL is stored.
$script:SyncMarker = 'lifesci-db-sync-pending'

function Get-SecretUrl([string]$Name) { return 'https://secretmanager.googleapis.com/v1/projects/' + $script:Project + '/secrets/' + $Name }

# What Secret Manager holds for one secret, without ever reading a value (the list call returns
# names and states only). Exists=$false when the secret itself is missing.
function Get-SecretState([string]$Name) {
    $secret = Invoke-GoogleApi 'GET' (Get-SecretUrl $Name) -NotFoundOk
    if ($null -eq $secret) {
        return [pscustomobject]@{ Name = $Name; Exists = $false; Enabled = 0; Disabled = 0; Destroyed = 0; SyncPending = $false }
    }
    $enabled = 0; $disabled = 0; $destroyed = 0
    $token = ''
    for ($page = 0; $page -lt 20; $page++) {
        $url = (Get-SecretUrl $Name) + '/versions?pageSize=100'
        if ($token) { $url += '&pageToken=' + [Uri]::EscapeDataString($token) }
        $reply = Invoke-GoogleApi 'GET' $url
        $versions = ConvertTo-Array (Get-Prop $reply 'versions')
        foreach ($v in $versions) {
            switch ([string](Get-Prop $v 'state' '')) {
                'ENABLED'   { $enabled++ }
                'DISABLED'  { $disabled++ }
                'DESTROYED' { $destroyed++ }
            }
        }
        $token = [string](Get-Prop $reply 'nextPageToken' '')
        if (-not $token) { break }
    }
    $pending = ($null -ne (Get-Prop (Get-Prop $secret 'annotations') $script:SyncMarker))
    return [pscustomobject]@{ Name = $Name; Exists = $true; Enabled = $enabled; Disabled = $disabled; Destroyed = $destroyed; SyncPending = $pending }
}

function Test-SecretReady($State) { return ($State.Exists -and $State.Enabled -gt 0 -and -not $State.SyncPending) }

# Stops with one clear message naming every secret that is missing, empty or half-written.
function Assert-SecretsReady([string[]]$Names, [string]$Because) {
    $problems = New-Object Collections.Generic.List[string]
    foreach ($n in $Names) {
        $s = Get-SecretState $n
        $writer = $script:SecretWriter[$n]
        if (-not $s.Exists) { $problems.Add("'$n' does not exist in Secret Manager. Run scripts\deploy\02-foundations.ps1 and let it finish.") }
        elseif ($s.SyncPending) { $problems.Add("'$n' is half-written (the database password and the stored URL may not match). Run $writer -Replace $n") }
        elseif ($s.Enabled -eq 0) { $problems.Add("'$n' has no enabled version. Run $writer") }
        else { Write-Ok "$n : $($s.Enabled) enabled version(s)" }
    }
    if ($problems.Count -gt 0) {
        foreach ($p in $problems) { Write-Host "   MISSING: $p" -ForegroundColor Red }
        Stop-Script "$Because needs secrets that are not ready (listed above). Nothing was changed."
    }
}

# ------------------------------------------------------------------------------ images
# The digest that "docker push" prints: "<tag>: digest: sha256:<64 hex> size: <n>". Returns '' when
# there is none, or when the output names more than one different digest (do not guess).
function Get-PushDigest([string]$Text) {
    $found = @([regex]::Matches($Text, 'digest:\s*(sha256:[0-9a-f]{64})') | ForEach-Object { $_.Groups[1].Value } | Select-Object -Unique)
    if ($found.Count -ne 1) { return '' }
    return $found[0]
}

# ------------------------------------------------------------------------------ terraform plans
# Reads "terraform show -json <plan>" into a list of changes: Address and Actions (a list of
# create, update, delete, read, no-op). A replace is ["delete","create"] or ["create","delete"].
# The text is parsed in memory and never printed. The plan holds no secret value, but it is large.
function Get-PlanChanges([string]$PlanFile) {
    $json = Invoke-Tf @('show', '-json', $PlanFile)
    Add-Type -AssemblyName System.Web.Extensions
    $serializer = New-Object System.Web.Script.Serialization.JavaScriptSerializer
    $serializer.MaxJsonLength = [int]::MaxValue
    $plan = $serializer.DeserializeObject($json)
    $changes = New-Object Collections.Generic.List[object]
    $resourceChanges = ConvertTo-Array (Get-Prop $plan 'resource_changes')
    foreach ($rc in $resourceChanges) {
        $change = Get-Prop $rc 'change'
        $actionList = ConvertTo-Array (Get-Prop $change 'actions')
        $actions = @(foreach ($a in $actionList) { [string]$a })
        $changes.Add([pscustomobject]@{ Address = [string](Get-Prop $rc 'address' '?'); Actions = $actions })
    }
    return , $changes.ToArray()
}

function Test-ChangeDestroys($Change) { return (@($Change.Actions) -contains 'delete') }
function Test-ChangeIsReal($Change)   { return (@($Change.Actions | Where-Object { $_ -ne 'no-op' -and $_ -ne 'read' }).Count -gt 0) }
