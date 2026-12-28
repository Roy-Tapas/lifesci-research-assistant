# evals

The evaluation set and the tools that measure the system against it.

- `golden_v1.jsonl`: 40 questions (34 with an expected passage, 6 that should be declined), with expected PMCID and quote, in eight categories. `corpus_manifest_v1.json` and `candidates.csv` describe the corpus.
- `rubric.md` and `judge_prompt.md`: how an answer is scored and the prompt for a model judge. No record of the judge's agreement with a human is in the repository.
- `src/evals/golden.py`: loads and validates the golden file.
- `src/evals/metrics.py`: Recall@k, MRR and nDCG. `src/evals/run_retrieval.py`: runs the retrieval configurations (paid embedding calls).
- `src/evals/compare.py` and `scripts/compare_modes.py`: run questions through the local API in baseline, quote-first or agent mode, with a spend limit, and record the results. Results are in [docs/results](../docs/results).
- `src/evals/judge.py`: the judge's verdict model.

## Run the tests

    uv run pytest -q evals

The tests make no paid call. Running `scripts/compare_modes.py --run` or `python -m evals.run_retrieval` does; without `--run` the compare script only prints the plan and the estimated cost.
