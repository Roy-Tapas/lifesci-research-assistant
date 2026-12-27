"""Tests for ingestion.pipeline. Database tests use a throwaway database and a fake embedder."""

import hashlib
import json
from pathlib import Path
from typing import Self

import psycopg
import pytest
from embedders import FakeEmbedder
from ingestion.manifest import Document, Manifest, StudyType
from ingestion.synonyms import SynonymReport

from ingestion import pipeline


def jats(
    pmcid: str, body: str = "The trial enrolled 100 adults. It ran for 52 weeks."
) -> str:
    return (
        "<article><front><article-meta>"
        f'<article-id pub-id-type="pmcid">{pmcid}</article-id>'
        "<title-group><article-title>A trial</article-title></title-group>"
        "</article-meta></front><body>"
        f"<sec><title>Methods</title><p>{body}</p></sec>"
        "<sec><title>Results</title><p>Weight fell by 10 kg.</p></sec>"
        "</body></article>"
    )


def make_corpus(tmp_path: Path, pmcids: list[str]) -> tuple[Manifest, Path]:
    raw = tmp_path / "raw"
    raw.mkdir()
    checksums = {}
    for pmcid in pmcids:
        data = jats(pmcid).encode()
        (raw / f"{pmcid}.xml").write_bytes(data)
        checksums[f"{pmcid}.xml"] = hashlib.sha256(data).hexdigest()
    (raw / "checksums.json").write_text(json.dumps(checksums))
    manifest = Manifest(
        manifest_version=1,
        created="2026-12-20",  # type: ignore[arg-type]
        selection_rule="test",
        documents=[
            Document(
                pmcid=p,
                doi="10.1/x",
                title="A trial",
                year=2024,
                license="cc by",
                study_type=StudyType.RCT,
            )
            for p in pmcids
        ],
        rejected=[],
    )
    return manifest, raw


def count(conn: psycopg.Connection, table: str) -> int:
    row = conn.execute(f"SELECT count(*) FROM knowledge.{table}").fetchone()
    conn.rollback()
    assert row is not None
    return int(row[0])


def test_vector_literal() -> None:
    assert pipeline.vector_literal([1, 0.5]) == "[1.0,0.5]"


def test_loads_documents_and_passages(conn: psycopg.Connection, tmp_path: Path) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1", "PMC2"])
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert (report.documents_loaded, report.passages_loaded, report.skipped) == (
        2,
        4,
        0,
    )
    row = conn.execute(
        "SELECT section, section_title, ordinal, token_count, chunk_ver, embed_model, "
        "embedding IS NOT NULL FROM knowledge.passages WHERE document_id='PMC1' "
        "ORDER BY ordinal"
    ).fetchall()
    assert row[0][:6] == ("methods", "Methods", 0, row[0][3], "1", "fake-embed")
    assert row[0][3] > 0 and row[0][6] is True
    assert row[1][:3] == ("results", "Results", 1)
    doc = conn.execute(
        "SELECT pipeline_ver, pub_year, study_type, checksum, version "
        "FROM knowledge.documents WHERE document_id='PMC1'"
    ).fetchone()
    assert doc is not None
    assert doc[0] == "1" and doc[1] == 2024 and doc[2] == "randomised_controlled_trial"
    assert doc[4] == doc[3][:12]


def test_second_run_skips_and_does_not_embed(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1", "PMC2"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    fake = FakeEmbedder()
    report = pipeline.run(manifest, raw, conn, fake)
    assert (report.documents_loaded, report.skipped) == (0, 2)
    assert fake.calls == [] and report.embed_calls == 0
    assert count(conn, "passages") == 4


def test_new_pipeline_version_reloads_and_replaces(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    monkeypatch.setattr(pipeline, "PIPELINE_VER", "2")
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert report.documents_loaded == 1
    assert count(conn, "passages") == 2
    row = conn.execute("SELECT pipeline_ver FROM knowledge.documents").fetchone()
    assert row == ("2",)


def test_new_chunk_version_reloads_without_a_pipeline_bump(
    conn: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    monkeypatch.setattr(pipeline, "CHUNK_VER", "2")
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert (report.documents_loaded, report.skipped) == (1, 0)
    rows = conn.execute("SELECT DISTINCT chunk_ver FROM knowledge.passages").fetchall()
    assert rows == [("2",)]


def test_new_embed_model_reloads_without_a_pipeline_bump(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    other = FakeEmbedder()
    other.model = "other-embed"
    report = pipeline.run(manifest, raw, conn, other)
    assert (report.documents_loaded, report.skipped) == (1, 0)
    rows = conn.execute(
        "SELECT DISTINCT embed_model FROM knowledge.passages"
    ).fetchall()
    assert rows == [("other-embed",)]


def test_document_without_passages_is_reloaded(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    conn.execute("DELETE FROM knowledge.passages")
    conn.commit()
    assert pipeline.run(manifest, raw, conn, FakeEmbedder()).documents_loaded == 1


def test_checksum_mismatch_is_rejected_and_next_paper_loads(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1", "PMC2"])
    (raw / "PMC1.xml").write_text(jats("PMC1", "tampered"))
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert [(r.pmcid, r.stage) for r in report.rejections] == [("PMC1", "checksum")]
    assert report.documents_loaded == 1
    row = conn.execute(
        "SELECT document_id, stage, pipeline_ver FROM knowledge.rejections"
    ).fetchall()
    assert row == [("PMC1", "checksum", "1")]


def test_malformed_xml_is_rejected(conn: psycopg.Connection, tmp_path: Path) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    bad = b"<article><front>"
    (raw / "PMC1.xml").write_bytes(bad)
    (raw / "checksums.json").write_text(
        json.dumps({"PMC1.xml": hashlib.sha256(bad).hexdigest()})
    )
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert [r.stage for r in report.rejections] == ["parse"]
    assert count(conn, "documents") == 0


def test_missing_file_is_rejected(conn: psycopg.Connection, tmp_path: Path) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    (raw / "PMC1.xml").unlink()
    report = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert [r.stage for r in report.rejections] == ["read"]


def test_embedder_failure_leaves_no_partial_rows(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    report = pipeline.run(manifest, raw, conn, FakeEmbedder(fail_on="trial"))
    assert [r.stage for r in report.rejections] == ["embed"]
    assert count(conn, "documents") == 0 and count(conn, "passages") == 0
    assert count(conn, "rejections") == 1
    # A rejected paper is retried on the next run.
    again = pipeline.run(manifest, raw, conn, FakeEmbedder())
    assert again.documents_loaded == 1


def test_database_failure_rolls_back_the_paper(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])

    class ShortVectors(FakeEmbedder):
        def embed_documents(self, texts):  # type: ignore[no-untyped-def]
            return [[1.0, 0.0] for _ in texts]  # wrong dimension: the INSERT fails

    report = pipeline.run(manifest, raw, conn, ShortVectors())
    assert [r.stage for r in report.rejections] == ["load"]
    assert count(conn, "documents") == 0 and count(conn, "passages") == 0


def test_embedder_returning_wrong_count_is_rejected(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    manifest, raw = make_corpus(tmp_path, ["PMC1"])

    class Few(FakeEmbedder):
        def embed_documents(self, texts):  # type: ignore[no-untyped-def]
            return super().embed_documents(texts)[:1]

    report = pipeline.run(manifest, raw, conn, Few())
    assert [r.stage for r in report.rejections] == ["embed"]


class _FakeConn:
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _patch_main(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[list[str], list[str]]:
    """Run pipeline.main() with no database, model or network; return what was called."""
    from retrieval import migrate as m

    manifest, raw = make_corpus(tmp_path, ["PMC1"])
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(manifest.model_dump_json())
    calls: list[str] = []
    monkeypatch.setattr(m, "database_url", lambda: "postgresql://unused")

    def fake_migrate(conn: object, migrations: object) -> None:
        calls.append("migrate")

    def fake_run(*args: object, **kwargs: object) -> pipeline.IngestReport:
        calls.append("run")
        return pipeline.IngestReport()

    def fake_load_synonyms(conn: object, rows: object) -> SynonymReport:
        calls.append("synonyms")
        return SynonymReport(total=11)

    monkeypatch.setattr(m, "migrate", fake_migrate)
    monkeypatch.setattr(pipeline.psycopg, "connect", lambda url: _FakeConn())
    monkeypatch.setattr(pipeline, "Embedder", lambda: object())
    monkeypatch.setattr(pipeline, "ModelEmbedder", lambda inner: FakeEmbedder())
    monkeypatch.setattr(pipeline, "run", fake_run)
    monkeypatch.setattr(pipeline, "read_synonyms", lambda path: [])
    monkeypatch.setattr(pipeline, "load_synonyms", fake_load_synonyms)
    return calls, ["--manifest", str(manifest_path), "--raw-dir", str(raw)]


def test_main_migrates_by_default_for_local_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls, argv = _patch_main(monkeypatch, tmp_path)
    assert pipeline.main(argv) == 0
    assert calls == ["migrate", "run", "synonyms"]


def test_main_with_no_migrate_never_touches_the_schema(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls, argv = _patch_main(monkeypatch, tmp_path)
    assert pipeline.main([*argv, "--no-migrate"]) == 0
    assert calls == ["run", "synonyms"]


def test_synonyms_only_reads_no_paper_embeds_nothing_and_never_migrates_in_the_cloud(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls, _ = _patch_main(monkeypatch, tmp_path)
    monkeypatch.setattr(
        pipeline, "Embedder", lambda: pytest.fail("an embedder was created")
    )
    # no manifest file at all: it must not be read
    assert pipeline.main(["--manifest", str(tmp_path / "none.json"), "--no-migrate", "--synonyms-only"]) == 0
    assert calls == ["synonyms"]
    assert "Rows in knowledge.synonyms: 11" in capsys.readouterr().out


def test_the_ingest_role_cannot_migrate_but_can_load_papers(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    """The cloud failure: as lifesci_ingest, migrate() is refused, while run() works."""
    from retrieval import migrate as m

    row = conn.execute(
        "SELECT rolsuper OR pg_has_role('lifesci_ingest', 'MEMBER') FROM pg_roles"
        " WHERE rolname = current_user"
    ).fetchone()
    conn.commit()
    if not row or not row[0]:
        pytest.skip("test user cannot SET ROLE lifesci_ingest")
    manifest, raw = make_corpus(tmp_path, ["PMC1", "PMC2"])
    conn.execute("SET ROLE lifesci_ingest")
    conn.commit()
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            m.migrate(conn, m.load_migrations())
        conn.rollback()
        report = pipeline.run(manifest, raw, conn, FakeEmbedder())
        assert (report.documents_loaded, report.rejections) == (2, [])
        again = pipeline.run(manifest, raw, conn, FakeEmbedder())
        assert (again.documents_loaded, again.skipped) == (0, 2)  # a rerun is free
    finally:
        conn.rollback()
        conn.execute("RESET ROLE")
        conn.commit()


def test_the_ingest_login_loads_synonyms_without_touching_papers_and_search_improves(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    """The cloud case: papers are in, synonyms are empty. As lifesci_ingest (no DDL, no extra
    rights) load only the synonyms; the papers and passages stay as they were, and a keyword search
    for a brand name now also finds the passage that says only the generic name."""
    from ingestion.synonyms import DEFAULT_CSV, load_synonyms, read_synonyms
    from retrieval.search import expand_query, lexical_search

    row = conn.execute(
        "SELECT rolsuper OR pg_has_role('lifesci_ingest', 'MEMBER') FROM pg_roles"
        " WHERE rolname = current_user"
    ).fetchone()
    conn.commit()
    if not row or not row[0]:
        pytest.skip("test user cannot SET ROLE lifesci_ingest")
    manifest, raw = make_corpus(tmp_path, ["PMC1", "PMC2"])
    pipeline.run(manifest, raw, conn, FakeEmbedder())
    conn.execute("DELETE FROM knowledge.synonyms")
    conn.execute(
        "UPDATE knowledge.passages SET text = 'semaglutide reduced body weight' "
        "WHERE document_id = 'PMC1' AND ordinal = (SELECT min(ordinal) FROM knowledge.passages "
        "WHERE document_id = 'PMC1')"
    )
    conn.commit()
    snapshot = conn.execute(
        "SELECT (SELECT count(*) FROM knowledge.documents), count(*),"
        " md5(string_agg(document_id || ordinal || text, ',' ORDER BY document_id, ordinal)),"
        " (SELECT count(*) FROM knowledge.synonyms) FROM knowledge.passages"
    ).fetchone()
    assert snapshot is not None and snapshot[3] == 0
    question = "Wegovy weight loss"
    before = expand_query(conn, question)
    target_row = conn.execute(
        "SELECT passage_id FROM knowledge.passages WHERE text = 'semaglutide reduced body weight'"
    ).fetchone()
    assert target_row is not None
    target = target_row[0]
    found_before = lexical_search(conn, before, limit=10)
    hits_before = {s.passage_id for s in found_before}

    conn.execute("SET ROLE lifesci_ingest")
    conn.commit()
    try:
        report = load_synonyms(conn, read_synonyms(DEFAULT_CSV))
        conn.commit()
        assert report.inserted == report.total == 11 and report.removed == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE TABLE knowledge.nope (x int)")
        conn.rollback()
    finally:
        conn.rollback()
        conn.execute("RESET ROLE")
        conn.commit()

    after_snapshot = conn.execute(
        "SELECT (SELECT count(*) FROM knowledge.documents), count(*),"
        " md5(string_agg(document_id || ordinal || text, ',' ORDER BY document_id, ordinal)),"
        " (SELECT count(*) FROM knowledge.synonyms) FROM knowledge.passages"
    ).fetchone()
    assert after_snapshot is not None
    assert after_snapshot[:3] == snapshot[:3]  # documents, passages, every passage text: unchanged
    after = expand_query(conn, question)
    assert before == "wegovy weight loss" and after.endswith("semaglutide")
    found_after = lexical_search(conn, after, limit=10)
    hits_after = {s.passage_id for s in found_after}
    assert hits_before <= hits_after  # nothing that was found is lost
    ids_before = [s.passage_id for s in found_before]
    ids_after = [s.passage_id for s in found_after]
    # the passage that names only the generic drug now scores much higher and ranks first; the
    # others score exactly as before
    score_before = {s.passage_id: s.score for s in found_before}
    score_after = {s.passage_id: s.score for s in found_after}
    assert ids_after[0] == target
    assert score_after[target] > 2 * score_before[target]
    assert {k: v for k, v in score_after.items() if k != target} == {
        k: v for k, v in score_before.items() if k != target
    }
    assert ids_after.index(target) <= ids_before.index(target)  # never worse
