"""A fake embedder shared by the ingestion tests (no paid calls)."""

import math
from collections.abc import Sequence

DIM = 1536


class FakeEmbedder:
    model = "fake-embed"

    def __init__(self, fail_on: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.fail_on = fail_on

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.fail_on and any(self.fail_on in t for t in texts):
            raise RuntimeError("embedding service down")
        vectors = []
        for i, _ in enumerate(texts):
            v = [0.0] * DIM
            v[i % DIM] = 1.0
            vectors.append(v)
        assert math.isclose(sum(x * x for x in vectors[0]), 1.0)
        return vectors
