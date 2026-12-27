"""restore-drill.ps1 start to finish under Windows PowerShell 5.1, against fake gcloud/terraform.

Same machinery as test_ps_scripts.py. Nothing here touches Google Cloud.
"""

import json

import pytest
from ps_harness import PS51, Sandbox

pytestmark = pytest.mark.skipif(
    not PS51.exists(), reason="needs Windows PowerShell 5.1"
)
SCRIPT = "restore-drill.ps1"


def gcloud_calls(sb: Sandbox, *words: str) -> list[list[str]]:
    return [
        c["argv"]
        for c in sb.calls()
        if c["tool"] == "gcloud" and all(w in c["argv"] for w in words)
    ]


def ready(sb: Sandbox) -> None:
    sb.pin_images()


def record(sb: Sandbox) -> dict:
    return json.loads((sb.root / "backups/restore-drill/last-drill.json").read_text())


# ------------------------------------------------------------------ refusals
@pytest.mark.parametrize("name", ["lifesci-pg", "LIFESCI-PG", "lifesci-prod", "x"])
def test_refuses_the_real_instance_and_odd_names_before_any_call(sb, name):
    r = sb.run(SCRIPT, args={"DrillName": name}, answers=["RESTORE"])
    assert r.rc == 1 and "Refusing" in r.out
    assert sb.calls() == []


def test_cleanup_refuses_the_real_instance_too(sb):
    r = sb.run(
        SCRIPT,
        args={"DrillName": "lifesci-pg", "Cleanup": True},
        answers=["lifesci-pg"],
    )
    assert r.rc == 1 and "Refusing" in r.out
    assert sb.calls() == []


def test_compare_and_cleanup_together_are_refused(sb):
    r = sb.run(SCRIPT, args={"Compare": True, "Cleanup": True})
    assert r.rc == 1 and "not both" in r.out


def test_no_successful_backup_stops_first_and_creates_nothing(sb):
    ready(sb)
    sb.add_scenario(
        backups=[{"id": "1", "status": "FAILED", "endTime": "2026-12-26T02:00:00Z"}]
    )
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 1 and "NO successful backup" in r.out
    assert not gcloud_calls(sb, "create") and not gcloud_calls(sb, "restore")


def test_unknown_backup_id_is_refused(sb):
    ready(sb)
    r = sb.run(SCRIPT, args={"BackupId": "999"}, answers=["RESTORE"])
    assert r.rc == 1 and "not a SUCCESSFUL backup" in r.out
    assert not gcloud_calls(sb, "create")


def test_live_database_not_running_is_refused(sb):
    ready(sb)
    sb.add_scenario(sql_state="SUSPENDED", real_sql={"state": "SUSPENDED"})
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 1 and "not RUNNABLE" in r.out
    assert not gcloud_calls(sb, "create")


def test_existing_drill_instance_is_never_overwritten(sb):
    ready(sb)
    assert sb.run(SCRIPT, answers=["RESTORE"]).rc == 0
    again = sb.run(SCRIPT, answers=["RESTORE"])
    assert again.rc == 1 and "already exists" in again.out
    assert len(gcloud_calls(sb, "instances", "create")) == 1


def test_wrong_confirmation_changes_nothing(sb):
    ready(sb)
    r = sb.run(SCRIPT, answers=["restore"])
    assert r.rc == 0 and "Cancelled" in r.out
    assert not gcloud_calls(sb, "create") and not gcloud_calls(sb, "restore")
    assert not (sb.root / "backups/restore-drill/last-drill.json").exists()


def test_unpinned_images_stop_before_the_job_but_after_nothing_is_lost(sb):
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 1 and "no pinned api image" in r.out


# ------------------------------------------------------------------ the restore
def test_restore_creates_a_private_temporary_instance_and_compares(sb):
    ready(sb)
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 0, r.text
    # what the user saw before typing RESTORE
    assert "1798254000000" in r.out and "lifesci-pg-drill" in r.out and "COST:" in r.out
    assert "no public address" in r.out.lower() or "NO public address" in r.out
    (create,) = gcloud_calls(sb, "instances", "create")
    assert create[3] == "lifesci-pg-drill"
    assert "--no-assign-ip" in create and "--no-backup" in create
    assert "projects/your-gcp-project-id/global/networks/lifesci" in create
    assert "ENCRYPTED_ONLY" in create and "POSTGRES_17" in create
    (restore,) = gcloud_calls(sb, "backups", "restore")
    assert restore[3] == "1798254000000"  # the newest successful backup
    assert restore[restore.index("--restore-instance") + 1] == "lifesci-pg-drill"
    assert restore[restore.index("--backup-instance") + 1] == "lifesci-pg"
    # the comparison, labelled
    assert "EXPECTED (app data grew after the backup)" in r.out
    assert "MATCH" in r.out and "UNEXPECTED" not in r.out
    # timing is recorded
    rec = record(sb)
    assert rec["instance"] == "lifesci-pg-drill" and rec["backupId"] == "1798254000000"
    assert rec["backupAgeMinutesAtStart"] > 0 and rec["restoreSeconds"] >= 0
    assert rec["state"] == "restored" and rec["unexpectedDifferences"] == 0


def test_the_real_database_is_never_a_target_of_a_change(sb):
    ready(sb)
    assert sb.run(SCRIPT, answers=["RESTORE"]).rc == 0
    for argv in (
        gcloud_calls(sb, "instances", "create")
        + gcloud_calls(sb, "instances", "delete")
        + gcloud_calls(sb, "backups", "restore")
    ):
        assert argv[3] != "lifesci-pg" or argv[:3] == ["sql", "backups", "restore"]
        if argv[:3] == ["sql", "backups", "restore"]:
            assert argv[argv.index("--restore-instance") + 1] != "lifesci-pg"
    assert not gcloud_calls(sb, "instances", "patch")


def test_job_gets_the_secret_by_reference_and_no_value_on_a_command_line(sb):
    ready(sb)
    assert sb.run(SCRIPT, answers=["RESTORE"]).rc == 0
    (deploy,) = gcloud_calls(sb, "jobs", "deploy")
    assert "DATABASE_URL=api-database-url:latest" in deploy
    assert "DRILL_HOST=10.40.91.9" in deploy or "DRILL_HOST=10.1.2.3" in deploy
    text = json.dumps(sb.calls())
    assert "postgresql://" not in text and "postgres://" not in text
    assert not list((sb.root / "scripts/deploy").glob("drill-flags*"))


def test_an_unexpected_difference_fails_the_drill(sb):
    ready(sb)
    lines = [
        "DRILLREPORT ext live vector 0.8.0",
        "DRILLREPORT ext drill vector 0.7.0",
        "DRILLREPORT mig live 009_app_roles.sql 9",
        "DRILLREPORT mig drill 009_app_roles.sql 9",
        "DRILLREPORT tbl live knowledge.passages 794",
        "DRILLREPORT tbl drill knowledge.passages 700",
        "DRILLREPORT fp live 50 794 aaaa",
        "DRILLREPORT fp drill 50 700 bbbb",
    ]
    sb.add_scenario(drill_lines=lines)
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 1 and "UNEXPECTED" in r.out and "unexpected difference" in r.out
    assert (
        record(sb)["unexpectedDifferences"] == 3
    )  # extension, corpus table, fingerprint
    assert "The restored copy matches" not in r.out


def test_a_newer_migration_on_live_is_labelled_expected(sb):
    ready(sb)
    lines = [
        "DRILLREPORT mig live 010_new.sql 10",
        "DRILLREPORT mig drill 009_app_roles.sql 9",
        "DRILLREPORT tbl live app.extra 3",
        "DRILLREPORT fp live 50 794 aaaa",
        "DRILLREPORT fp drill 50 794 aaaa",
    ]
    sb.add_scenario(drill_lines=lines)
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 0, r.text
    assert (
        "a migration ran after the backup" in r.out
        and "table added by a later migration" in r.out
    )


def test_an_error_line_from_the_job_fails_and_prints_only_its_words(sb):
    ready(sb)
    sb.add_scenario(drill_lines=["DRILLREPORT err drill connect OperationalError"])
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 1 and "ERROR: drill connect OperationalError" in r.out


def test_a_public_address_on_the_new_instance_stops_the_drill(sb):
    ready(sb)
    sb.add_scenario(drill_fail="public_ip")
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 1 and "public address" in r.out and "-Cleanup" in r.out
    assert not gcloud_calls(sb, "backups", "restore")


def test_failed_create_or_restore_stops_with_the_record_showing_where(sb):
    ready(sb)
    sb.add_scenario(drill_fail="restore")
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 1
    assert record(sb)["state"] == "restoring"
    assert not gcloud_calls(sb, "jobs", "deploy")


# ------------------------------------------------------------------ -Compare and -Cleanup
def test_compare_alone_needs_the_instance(sb):
    ready(sb)
    r = sb.run(SCRIPT, args={"Compare": True})
    assert r.rc == 1 and "does not exist" in r.out
    assert sb.run(SCRIPT, answers=["RESTORE"]).rc == 0
    assert sb.run(SCRIPT, args={"Compare": True}).rc == 0


def test_cleanup_needs_the_exact_name_then_deletes_only_the_drill(sb):
    ready(sb)
    assert sb.run(SCRIPT, answers=["RESTORE"]).rc == 0
    wrong = sb.run(SCRIPT, args={"Cleanup": True}, answers=["lifesci-pg"])
    assert wrong.rc == 0 and "Cancelled" in wrong.out
    assert not gcloud_calls(sb, "instances", "delete")
    r = sb.run(SCRIPT, args={"Cleanup": True}, answers=["lifesci-pg-drill"])
    assert r.rc == 0, r.text
    (delete,) = gcloud_calls(sb, "instances", "delete")
    assert delete[3] == "lifesci-pg-drill"
    (job,) = gcloud_calls(sb, "jobs", "delete")
    assert job[3] == "lifesci-drill-compare"
    assert "lifesci-pg is RUNNABLE" in r.out and "point-in-time recovery on" in r.out
    assert "lifesci-pg-drill is gone" in r.out
    assert record(sb)["state"] == "cleaned"
    assert sb.state()["drill"]["instances"] == {} and sb.state()["drill"]["jobs"] == []


def test_cleanup_stops_loudly_if_the_live_database_is_not_running(sb):
    ready(sb)
    assert sb.run(SCRIPT, answers=["RESTORE"]).rc == 0
    sb.add_scenario(real_sql={"state": "STOPPED"})
    r = sb.run(SCRIPT, args={"Cleanup": True}, answers=["lifesci-pg-drill"])
    assert r.rc == 1 and "STOPPED, not RUNNABLE" in r.out


def test_cleanup_with_nothing_to_delete_still_proves_the_live_database(sb):
    ready(sb)
    r = sb.run(SCRIPT, args={"Cleanup": True})
    assert r.rc == 0 and "not found" in r.out and "lifesci-pg is RUNNABLE" in r.out
    assert not gcloud_calls(sb, "instances", "delete")


def test_the_log_filter_keeps_its_quotes_and_names_the_newest_execution(sb):
    # Windows PowerShell 5.1 strips the double quotes from a program argument; the log filter then
    # matches nothing and the report "never appears". The fake log answers only to a quoted filter.
    ready(sb)
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 0, r.text
    (read,) = gcloud_calls(sb, "logging", "read")
    flt = read[2]
    assert 'job_name="lifesci-drill-compare"' in flt
    assert 'execution_name"="lifesci-drill-compare-abc12"' in flt  # the newest, not the first listed


def test_a_report_that_never_arrives_names_the_execution_and_stops(sb):
    ready(sb)
    sb.add_scenario(drill_lines=[], no_logs=True)
    r = sb.run(SCRIPT, answers=["RESTORE"], timeout=600)
    assert r.rc == 1 and "did not appear in Cloud Logging" in r.out
    assert "lifesci-drill-compare-abc12" in r.out


def test_an_unreadable_migration_table_is_not_checked_and_is_not_a_difference(sb):
    ready(sb)
    lines = [
        "DRILLREPORT skip live migrations",
        "DRILLREPORT skip drill migrations",
        "DRILLREPORT tbl live knowledge.passages 794",
        "DRILLREPORT tbl drill knowledge.passages 794",
        "DRILLREPORT fp live 50 794 aaaa",
        "DRILLREPORT fp drill 50 794 aaaa",
    ]
    sb.add_scenario(drill_lines=lines)
    r = sb.run(SCRIPT, answers=["RESTORE"])
    assert r.rc == 0, r.text
    assert "NOT CHECKED" in r.out and "migration table" in r.out
    assert "UNEXPECTED" not in r.out and "ERROR" not in r.out
    assert record(sb)["unexpectedDifferences"] == 0
    assert "The restored copy matches" in r.out
    # nothing in the drill changes anyone's rights
    assert not any("grant" in " ".join(c["argv"]).lower() for c in sb.calls())
