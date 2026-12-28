# 0027: Practise restoring a backup into a temporary instance

## Status

Accepted

## Date

2026-12-26

## Context

`lifesci-pg` has automated daily backups (7 kept) and point-in-time recovery (Terraform `database.tf`; checked read-only on 2026-12-26: two SUCCESSFUL backups, PITR on). ADR 0019 and ADR 0020 require one restore rehearsal before going public. A backup nobody has restored is a hope, not a control. Constraints: the live database and services must not be touched; the owner runs every command that changes Google Cloud ([CLAUDE.md](../../CLAUDE.md): no cloud changes or spending without asking); the database has no public address; passwords never reach the laptop; reports must carry counts only.

## Options considered

| Option | Strength | Weakness |
|---|---|---|
| Restore in place on `lifesci-pg` | Real recovery path | Overwrites live data; unacceptable for practice |
| `gcloud sql instances clone` (point in time) | One command | Tests PITR, not a named backup; private-IP flags **[Confirm]** |
| Create an empty temporary instance, restore a named backup into it (chosen) | Tests the backup you would really use; live untouched; cleanup is one delete | Two steps; behaviour with this private network **[Confirm]** on first run |
| Compare from the laptop with a proxy | Simple | Needs a public path or a password on the laptop |
| Compare in a one-off Cloud Run job in the VPC (chosen) | Private path, secret by reference, same pattern as `lifesci-admin` | Creates a job (deleted at cleanup) |

## Decision

`scripts/deploy/restore-drill.ps1` creates `lifesci-pg-drill` (same version, tier, disk, network; no public address; no backups of its own), restores the newest SUCCESSFUL backup, times it, and compares both databases with `scripts/deploy/drill_report.py` run as the job `lifesci-drill-compare`. The report holds counts and names only; a failing query reports its exception class, never its message. Safety lives in code: the target name must start with `lifesci-pg-drill` and may never be `lifesci-pg`, checked at the start and again at the single function every instance-changing command passes through; nothing is created until the owner types `RESTORE`; `-Cleanup` needs the exact instance name, deletes only that instance and that job, and then proves `lifesci-pg` is `RUNNABLE` at the address Terraform records. Differences in `app` tables and from a later migration are labelled EXPECTED; anything else fails the drill. Timing and backup age are written to the git-ignored `backups/restore-drill/last-drill.json`.

## Consequences

### Positive

The backup is proven to restore, with a measured restore time and a measured backup age. The path is repeatable and tested offline against fakes, including the refusal cases.

### Negative

A forgotten instance costs about $0.04 an hour. The drill proves the data, not that the services work against a restored instance.

### Risks

Restoring a backup by id into a new private-IP instance is documented but was not run here: **[Confirm]** on the first drill. *Update 2026-12-27: a drill was run (`backups/restore-drill/last-drill.json`: restore of a backup into `lifesci-pg-drill` in 338 s, instance cleaned up). That record has no comparison result, so the question of whether the restored data matched is still open.* Real recovery onto a new address needs a repoint script that does not exist yet (runbook, "Real recovery").
