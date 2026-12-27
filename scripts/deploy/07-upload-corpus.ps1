# Step 7. Copy YOUR 50 local papers to the private corpus bucket, so the cloud ingestion job uses
# exactly the files behind your local database instead of downloading them again.
#  - Checks every file against data\raw\checksums.json first, and stops on any difference.
#  - The papers go only to the private bucket (no public access, your login only). They are never
#    in Git or in an image.
#  - Run it after 02-foundations.ps1 (the bucket is created there) and before run-job.ps1 ingest.
# Cost: about 6 MB stored (a fraction of a cent a month) and no network charge from a laptop upload
# worth mentioning. Safe to run again: unchanged files are simply copied over; the bucket keeps
# older versions for 30 days.
. "$PSScriptRoot\common.ps1"
Assert-GcloudContext
Test-TfInit
$bucket = Get-TfOutput 'corpus_bucket'
Write-Step "Upload data\raw to gs://$bucket/corpus-v1 (checksums checked first)"
Write-Cost 'about 6 MB in a private bucket: well under a cent a month.'
Push-Location $script:RepoRoot
try {
    Invoke-Live (Find-Tool 'uv') @('run', 'python', '-m', 'ingestion.stage', 'push', "gs://$bucket/corpus-v1", '--expect', '50')
} finally { Pop-Location }
Write-Step 'Read back what is in the bucket (names and sizes only)'
$listing = Invoke-Native (Find-Tool 'gcloud') @('storage', 'ls', '--long', "gs://$bucket/corpus-v1/", '--project', $script:Project)
Write-Host $listing
$objects = @($listing -split "`r?`n" | Where-Object { $_ -match 'gs://' }).Count
if ($objects -ne 51) { Stop-Script "The bucket holds $objects object(s) under corpus-v1, not 51 (50 papers and checksums.json). Run this script again." }
Write-Ok '51 objects in the bucket'
Write-Host ''
Write-Host 'Done. After the ingestion job runs, compare the fingerprint: scripts\deploy\08-compare-corpus.ps1' -ForegroundColor Green
