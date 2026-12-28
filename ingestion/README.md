# ingestion

Turns the 50 licensed papers into passages in Postgres. Each paper is one transaction: check the file's checksum, parse the JATS XML, chunk it, embed the chunks and upsert them. A paper that fails goes to `knowledge.rejections` and the run continues.

## Main files

- `src/ingestion/discover.py`, `topup.py`, `manifest.py`: finding candidates in Europe PMC and recording the chosen 50 with their licence (`evals/corpus_manifest_v1.json`).
- `src/ingestion/fetch.py`: downloads papers and writes `checksums.json`.
- `src/ingestion/parse.py`, `chunk.py`: parsing and chunking.
- `src/ingestion/pipeline.py`: the load (`uv run python -m ingestion.pipeline`). `synonyms.py` loads the synonym list.
- `src/ingestion/stage.py`: copies the papers to and from a private bucket with checksums, so the cloud job loads exactly the files that were loaded locally ([ADR 0020](../docs/adr/0020-google-cloud-deployment.md)).
- `src/ingestion/golden_check.py`: checks that every golden quote is in the loaded passages.

The papers themselves are not in Git (`data/raw/*` is ignored).

## Run the tests

    uv run pytest -q ingestion

Most tests use fixtures and fakes. Those that need Postgres use the local database and are skipped if it is not reachable. Running the pipeline itself calls the embedding service and costs money: do not run it without a reason.
