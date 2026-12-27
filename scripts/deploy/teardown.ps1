# Tear down EVERYTHING Terraform created in this project: the database (and all its data and
# backups), the services, jobs, secrets, network, registry and images. It cannot be undone.
# It does not delete the project, does not disable APIs and does not touch your local Docker
# containers or volumes. The corpus bucket (your papers) is deleted too; your local data\raw files are not touched, and 07-upload-corpus.ps1 puts them back. To keep a copy of the data first, run a dump from the local database or
# see "Tear down" in the runbook (Cloud SQL export needs a storage bucket, which we do not create).
. "$PSScriptRoot\common.ps1"
Assert-GcloudContext
Test-TfInit
Write-Step 'What exists (read-only)'
Invoke-Live (Find-Tool 'terraform') @("-chdir=$script:TfDir", 'state', 'list')
Write-Cost 'Destroying stops all charges for these resources. Secret versions and Cloud SQL backups are deleted with them.'
Confirm-Typed "DELETE $script:Project" "This permanently deletes the cloud database and everything else Terraform created in $script:Project."
Write-Step 'Turn off the database delete lock and the corpus bucket lock, then destroy'
Invoke-Live (Find-Tool 'terraform') @("-chdir=$script:TfDir", 'apply', '-input=false', '-auto-approve', '-var', 'db_deletion_protection=false', '-var', 'corpus_force_destroy=true', '-target=google_sql_database_instance.main', '-target=google_storage_bucket.corpus')
Invoke-Live (Find-Tool 'terraform') @("-chdir=$script:TfDir", 'destroy', '-input=false', '-auto-approve', '-var', 'db_deletion_protection=false', '-var', 'corpus_force_destroy=true')
Write-Host 'Everything Terraform created is gone. The project and its APIs remain.' -ForegroundColor Green
