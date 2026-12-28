"""Shared AI usage correlation context and dense embedding service protocol.

Implements Section 5.3 of ``docs/specs/02-system-architecture.md``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class UsageContext:
    """Correlation metadata propagated to LLM and embedding calls for cost and trace accounting.

    Attributes:
        owner_id (UUID): Owner identifier used for daily budget enforcement and isolation.
        exam_id (UUID | None): Exam identifier associated with the operation, if applicable.
        job_id (UUID | None): Async job identifier enforcing per-job cost caps, if applicable.
        agent_role (str): Logical caller role (e.g., ``embedding``, ``question_generator``).
        prompt_version (str | None): Version tag of the prompt template, when applicable.
    """

    owner_id: UUID
    exam_id: UUID | None
    job_id: UUID | None
    agent_role: str
    prompt_version: str | None = None


class EmbeddingService(Protocol):
    """Abstract dense text embedding provider backed by LiteLLM APIs."""

    @property
    def model_name(self) -> str:
        """Return the configured canonical embedding model identifier."""
        ...

    @property
    def dimensions(self) -> int:
        """Return the fixed output vector dimensionality of the active embedding model."""
        ...

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        context: UsageContext,
    ) -> list[list[float]]:
        """Generate dense embedding vectors for a batch of document texts.

        Args:
            texts (Sequence[str]): Non-empty ordered texts to embed.
            context (UsageContext): Accounting and budget correlation metadata.

        Returns:
            list[list[float]]: Dense float vectors matching the order of ``texts``.
        """
        ...

    async def embed_query(self, text: str, *, context: UsageContext) -> list[float]:
        """Generate a dense embedding vector for a single retrieval query.

        Args:
            text (str): Query text to encode.
            context (UsageContext): Accounting and budget correlation metadata.

        Returns:
            list[float]: Dense vector with length equal to ``self.dimensions``.
        """
        ...
