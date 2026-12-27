# 0021: Two-stage deployment, and how the deployment scripts are tested

## Status

Accepted

## Date

2026-12-25

## Context

Cloud Run refuses to create a service or a job that reads a secret with no version yet. Three secrets (`api-database-url`, `mcp-database-url`, `ingest-database-url`) are written by the migrate job, so the migrate job has to exist and run before anything that reads them can be created. The first version of `05-deploy.ps1` created everything at once. It also assumed Secret Manager always answers with a `versions` list: for a secret with no versions the API answers an empty object, and under `Set-StrictMode` reading the missing property stopped `03-add-secrets.ps1`. The same kind of mistake (an empty object, an empty list, one item instead of a list, a missing property) could sit in any script.

## Options considered

- **Create everything and rerun on failure.** Simple, but Cloud Run stops half-way and leaves a partial state to reason about.
- **Make the services tolerate a missing secret.** Not possible: the reference is checked when the revision is created.
- **Two stages driven by one Terraform variable (`deploy_stage`).** Stage 1 creates only the migrate job; stage 2 the rest. One state, one set of files, and a plan for each step.
- **Two Terraform roots.** Cleaner separation, but two states and duplicated references.

## Decision

`deploy_stage` (1 or 2, default 1) gates the services, the other jobs and the Scheduler jobs; the migrate job exists from stage 1. `05-deploy.ps1 -Stage N` checks that the images are pinned by digest, that every secret the stage reads has an **enabled** version and is not marked half-written, shows the plan, **stops if the plan would destroy or replace anything** (or, in stage 1, touch anything but the migrate job), asks for `DEPLOY`, and only then writes `deploy_stage.auto.tfvars.json` and applies the saved plan. A finished stage is a no-op, and stage 1 refuses to run once services exist, because its plan would delete them.

The database password and `database-url` are kept in step by marking the secret (annotation `lifesci-db-sync-pending`) before the password is changed and clearing the mark after the new URL is stored. Any stop in between leaves the mark; `03-add-secrets.ps1` redoes the pair on the next run, and every readiness check treats a marked secret as not ready.

Scripts read optional JSON properties with `Get-Prop` and lists with `ConvertTo-Array`, never directly. Every script is run start to finish under Windows PowerShell 5.1 by `deploy/tests/test_ps_scripts*.py`, with fake `gcloud`, `terraform`, `docker`, `gitleaks` and `uv` first on PATH and a fake Google REST server on 127.0.0.1 (`LIFESCI_GOOGLE_API_BASE`, honoured only for a loopback address). Hidden prompts cannot be piped, so the tests answer `Read-Host` with a function in a wrapper; the scripts have no test switch for secret input.

## Consequences

### Positive

A secret that is missing, empty, disabled-only or half-written stops the deployment with one message naming each secret and the script that fills it. A rerun after any stop is safe. The scripts are checked against empty, one-item, many-item and error replies.

### Negative

One more manual step (stage 1, then the migrate job, then stage 2). The fakes only know what we taught them; they cannot prove Google's real behaviour.

### Risks

- The annotation call (`PATCH ...?updateMask=annotations`) is documented but was not run against the real service (nothing may be created or changed there during testing). If Google rejects it, `03-add-secrets.ps1` stops before it changes the database password.
- Whether `versions/latest` skips a disabled newest version is not settled; the check demands an enabled version and the scripts never disable one.

## Evidence (fill in later)

First real run of `03-add-secrets.ps1`, `05-deploy.ps1 -Stage 1` and `-Stage 2`.

## Revisit when

Terraform or Cloud Run starts accepting a secret without a version, or the migrate job's secrets move into Terraform.
