"""Deterministic hash-based ``EmbeddingService`` fake for $0 CI hybrid retrieval tests.

Implements the canonical test double specified in
``docs/specs/07-engineering-governance-and-testing.md`` (Section 7.2).
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.embeddings.sparse_bm25 import tokenize_lexical


class FakeEmbeddingService:
    """Deterministic unit-vector embedding fake preserving token-overlap cosine affinity."""

    def __init__(
        self,
        *,
        model_name: str = "fake/text-embedding-3-small",
        dimensions: int = 64,
    ) -> None:
        """Initialize the deterministic embedding fake.

        Args:
            model_name (str, optional): Simulated model identifier.
            dimensions (int, optional): Fixed output vector dimensionality. Defaults to ``64``.
        """
        self._model_name = model_name
        self._dimensions = dimensions
        self.call_count = 0

    @property
    def model_name(self) -> str:
        """Return the simulated embedding model name."""
        return self._model_name

    @property
    def dimensions(self) -> int:
        """Return the configured vector dimensionality."""
        return self._dimensions

    def _encode_one(self, text: str) -> list[float]:
        """Project lexical tokens onto a deterministic L2-normalized vector."""
        vec = [0.0] * self._dimensions
        tokens = tokenize_lexical(text)
        if not tokens:
            tokens = [text.strip().lower() or "_empty_"]

        for token in tokens:
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % self._dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            vec[0] = 1.0
            return vec
        return [v / norm for v in vec]

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        context: UsageContext,
    ) -> list[list[float]]:
        """Encode a batch of texts into deterministic unit vectors."""
        if not texts:
            return []
        self.call_count += 1
        return [self._encode_one(text) for text in texts]

    async def embed_query(self, text: str, *, context: UsageContext) -> list[float]:
        """Encode a single retrieval query into a deterministic unit vector."""
        self.call_count += 1
        return self._encode_one(text)
