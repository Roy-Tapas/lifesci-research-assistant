# Run one of the heavy jobs by hand and wait for it: migrate (schema, extensions, the three limited
# database roles) or ingest (copy your 50 checked papers from the private bucket and embed them;
# it does not download anything from the internet).
# Cost: migrate is a few seconds of Cloud Run. ingest runs for minutes (2 vCPU, 4 GiB) and calls
# Vertex AI embeddings, which is a PAID call (a small corpus costs cents; see the runbook).
# With -SynonymsOnly (ingest only) the job loads db/seed/synonyms.csv into knowledge.synonyms and does
# nothing else: it reads no paper from the bucket, embeds nothing and makes no Vertex AI call. Cost:
# well under one cent (about 10 seconds of Cloud Run). The ingest login already may write knowledge.
param([Parameter(Mandatory)][ValidateSet('migrate', 'ingest')][string]$Name, [switch]$SynonymsOnly)
. "$PSScriptRoot\common.ps1"
if ($SynonymsOnly -and $Name -ne 'ingest') { Stop-Script '-SynonymsOnly goes with -Name ingest.' }
Assert-GcloudContext
Test-TfInit

# The job must exist and the secret it reads must have a value, or Cloud Run fails with a message
# that does not say why.
$needs = if ($Name -eq 'migrate') { 'database-url' } else { 'ingest-database-url' }
$jobs = @((Invoke-Gcloud @('run', 'jobs', 'list', '--region', $script:Region, '--project', $script:Project, '--format=value(name)')) -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if ($jobs -notcontains "lifesci-$Name") {
    $fix = if ($Name -eq 'migrate') { '05-deploy.ps1 -Stage 1' } else { '05-deploy.ps1 -Stage 2' }
    Stop-Script "The job lifesci-$Name does not exist. Run scripts\deploy\$fix first."
}
Assert-SecretsReady @($needs) "The job lifesci-$Name"
if ($Name -eq 'ingest' -and $SynonymsOnly) {
    Write-Cost 'under one cent: about 10 seconds of Cloud Run. No Vertex AI call, no paper read, no embedding.'
    Confirm-Typed 'SYNONYMS' 'This loads the synonym list into the cloud database (knowledge.synonyms). It does not touch the papers or passages.'
} elseif ($Name -eq 'ingest') {
    $bucket = Get-TfOutput 'corpus_bucket'
    if ((Get-ExitCode (Find-Tool 'gcloud') @('storage', 'ls', "gs://$bucket/corpus-v1/checksums.json", '--project', $script:Project)) -ne 0) {
        Stop-Script 'The corpus bucket has no corpus-v1/checksums.json. Run 07-upload-corpus.ps1 first.'
    }
    Write-Cost 'Vertex AI embedding calls (paid, a few cents for about 800 passages) plus a few minutes of Cloud Run.'
    Confirm-Typed 'INGEST' 'This copies the papers from the corpus bucket (run 07-upload-corpus.ps1 first) and writes them to the cloud database.'
}
Write-Step "Running job lifesci-$Name (this waits until it finishes)"
$executeArgs = @('run', 'jobs', 'execute', "lifesci-$Name", '--region', $script:Region, '--project', $script:Project, '--wait')
# the job runs "sh -c <one argument>": this replaces that one argument for this run only
if ($SynonymsOnly) { $executeArgs += '--args=python -m ingestion.pipeline --no-migrate --synonyms-only' }
$code = Invoke-LiveCode (Find-Tool 'gcloud') $executeArgs @(0, 1)
if ($code -ne 0) { Stop-Script "lifesci-$Name failed. Read its log (names and counts only): gcloud run jobs executions list --job lifesci-$Name --region $script:Region. See docs/deploy-runbook.md, 'If a check fails'." }
if ($Name -eq 'migrate') {
    Write-Step 'The migration job must have written the three limited-role URLs (names and versions only)'
    Assert-SecretsReady @('api-database-url', 'mcp-database-url', 'ingest-database-url') 'Stage 2'
    Write-Host 'Next: scripts\deploy\05-deploy.ps1 -Stage 2' -ForegroundColor Green
}
Write-Ok "lifesci-$Name finished. Its log (names and counts only): gcloud run jobs executions list --job lifesci-$Name --region $script:Region"
