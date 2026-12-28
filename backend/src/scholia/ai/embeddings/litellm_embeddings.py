"""In-process LiteLLM implementation of ``EmbeddingService`` with batching and budget guards.

Implements Section 4.1 of ``docs/specs/05-ingestion-and-rag.md``.
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal
from typing import Any

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import litellm
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.budget import ZERO_USD, BudgetGuard, quantize_usd
from scholia.ai.llm.litellm_gateway import is_transient_llm_error
from scholia.core.config import Settings

EmbeddingCallable = Callable[..., Awaitable[Any]]
EmbeddingCostCallable = Callable[..., float]


def _extract_vectors(response: Any) -> list[list[float]]:
    """Extract ordered float vectors from a LiteLLM embedding response."""
    data = response.get("data") if isinstance(response, dict) else getattr(response, "data", None)
    if not data:
        raise ValueError("LiteLLM embedding response returned no data entries.")

    ordered = sorted(
        data,
        key=lambda item: (
            item.get("index", 0) if isinstance(item, dict) else getattr(item, "index", 0)
        ),
    )
    vectors: list[list[float]] = []
    for item in ordered:
        vec = item.get("embedding") if isinstance(item, dict) else getattr(item, "embedding", None)
        if not isinstance(vec, list):
            raise ValueError("LiteLLM embedding entry is missing a numeric vector list.")
        vectors.append([float(x) for x in vec])
    return vectors


def _extract_prompt_tokens(response: Any) -> int:
    """Extract total input token count reported by an embedding response."""
    usage = (
        response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
    )
    if usage is None:
        return 0
    prompt_tokens = (
        usage.get("prompt_tokens", 0)
        if isinstance(usage, dict)
        else getattr(usage, "prompt_tokens", 0)
    )
    if prompt_tokens:
        return int(prompt_tokens)
    total_tokens = (
        usage.get("total_tokens", 0)
        if isinstance(usage, dict)
        else getattr(usage, "total_tokens", 0)
    )
    return int(total_tokens or 0)


class LiteLLMEmbeddingService:
    """Batched LiteLLM dense embedding adapter enforcing USD budget caps and dimensionality."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        budget_guard: BudgetGuard | None = None,
        embedding_fn: EmbeddingCallable | None = None,
        cost_fn: EmbeddingCostCallable | None = None,
        retry_base_delay_seconds: float = 2.0,
        retry_jitter_max_seconds: float = 1.0,
    ) -> None:
        """Initialize the LiteLLM embedding service.

        Args:
            settings (Settings): Validated runtime configuration with embedding model/dimensions.
            session_factory (async_sessionmaker[AsyncSession]): Factory for budget/ledger writes.
            budget_guard (BudgetGuard | None, optional): Budget guard override for tests.
                Defaults to ``BudgetGuard`` configured from ``settings``.
            embedding_fn (EmbeddingCallable | None, optional): Injectable async embedding callable
                (defaults to ``litellm.aembedding``).
            cost_fn (EmbeddingCostCallable | None, optional): Injectable cost estimator (defaults
                to ``litellm.completion_cost``).
            retry_base_delay_seconds (float, optional): Base exponential backoff delay in seconds.
                Defaults to ``2.0``.
            retry_jitter_max_seconds (float, optional): Upper bound for random retry jitter.
                Defaults to ``1.0``.
        """
        self._settings = settings
        self._session_factory = session_factory
        self._budget = (
            budget_guard
            if budget_guard is not None
            else BudgetGuard(
                daily_cap_usd=settings.max_daily_cost_usd,
                job_cap_usd=settings.max_cost_usd_per_job,
            )
        )
        self._embedding_fn = embedding_fn
        self._cost_fn = cost_fn
        self._retry_base_delay = max(retry_base_delay_seconds, 0.0)
        self._retry_jitter_max = max(retry_jitter_max_seconds, 0.0)

    @property
    def model_name(self) -> str:
        """Return the configured canonical embedding model identifier."""
        return self._settings.embedding_model

    @property
    def dimensions(self) -> int:
        """Return the fixed output vector dimensionality expected from the active model."""
        return self._settings.embedding_dimensions

    def _resolve_api_key(self) -> str | None:
        """Resolve provider API key for ``self.model_name`` from ``Settings``."""
        model = self.model_name
        if model.startswith("openai/") and self._settings.openai_api_key is not None:
            secret = self._settings.openai_api_key.get_secret_value().strip()
            return secret or None
        if model.startswith("gemini/") and self._settings.gemini_api_key is not None:
            secret = self._settings.gemini_api_key.get_secret_value().strip()
            return secret or None
        if model.startswith("anthropic/") and self._settings.anthropic_api_key is not None:
            secret = self._settings.anthropic_api_key.get_secret_value().strip()
            return secret or None
        return None

    def _estimate_cost(self, response: Any) -> Decimal:
        """Estimate USD cost via ``litellm.completion_cost`` with safe zero fallback."""
        estimator = self._cost_fn if self._cost_fn is not None else litellm.completion_cost
        try:
            return quantize_usd(estimator(completion_response=response))
        except Exception as exc:
            logger.warning(
                "Could not compute LiteLLM embedding cost for '{}'; recording $0.000000 ({}).",
                self.model_name,
                exc,
            )
            return ZERO_USD

    async def _call_batch_with_retries(self, batch: list[str]) -> Any:
        """Call ``litellm.aembedding`` for one batch with retries on transient errors."""
        caller = self._embedding_fn if self._embedding_fn is not None else litellm.aembedding
        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "input": batch,
            "dimensions": self.dimensions,
            "timeout": self._settings.llm_request_timeout_seconds,
        }
        api_key = self._resolve_api_key()
        if api_key is not None:
            kwargs["api_key"] = api_key

        max_retries = self._settings.llm_max_retries
        for attempt in range(max_retries + 1):
            try:
                return await caller(**kwargs)
            except Exception as exc:
                if not is_transient_llm_error(exc) or attempt >= max_retries:
                    raise
                delay = (self._retry_base_delay * (2**attempt)) + (
                    random.uniform(0.0, self._retry_jitter_max)
                    if self._retry_jitter_max > 0.0
                    else 0.0
                )
                logger.warning(
                    "Transient embedding error on '{}' (attempt {}/{}): {}; retrying in {:.2f}s.",
                    self.model_name,
                    attempt + 1,
                    max_retries + 1,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        raise RuntimeError("Unreachable embedding retry exhaustion.")  # pragma: no cover

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        context: UsageContext,
    ) -> list[list[float]]:
        """Generate dense embedding vectors in configured batches while enforcing USD caps.

        Args:
            texts (Sequence[str]): Ordered texts to embed (returns ``[]`` when empty).
            context (UsageContext): Accounting and budget correlation metadata.

        Returns:
            list[list[float]]: Dense float vectors matching the order and count of ``texts``.

        Raises:
            BudgetExceededError: If daily or per-job USD caps are reached prior to any batch.
            ValueError: If the provider returns unexpected vector counts or dimensionality.
        """
        if not texts:
            return []

        all_vectors: list[list[float]] = []
        batch_size = self._settings.embedding_batch_size

        for start_idx in range(0, len(texts), batch_size):
            batch = list(texts[start_idx : start_idx + batch_size])

            async with self._session_factory() as session:
                await self._budget.enforce_budget(
                    session,
                    owner_id=context.owner_id,
                    job_id=context.job_id,
                )

            started = time.perf_counter()
            raw_response = await self._call_batch_with_retries(batch)
            latency_ms = int((time.perf_counter() - started) * 1000)

            vectors = _extract_vectors(raw_response)
            if len(vectors) != len(batch):
                raise ValueError(
                    f"Embedding count mismatch: expected {len(batch)} vectors, got {len(vectors)}."
                )
            for vec in vectors:
                if len(vec) != self.dimensions:
                    raise ValueError(
                        f"Embedding dimension mismatch: expected {self.dimensions}, got {len(vec)}."
                    )

            prompt_tokens = _extract_prompt_tokens(raw_response)
            cost = self._estimate_cost(raw_response)
            async with self._session_factory() as session:
                await self._budget.record_usage(
                    session,
                    context=context,
                    model=self.model_name,
                    tier="embedding",
                    prompt_tokens=prompt_tokens,
                    completion_tokens=0,
                    estimated_cost_usd=cost,
                    latency_ms=latency_ms,
                    cached=False,
                )
                await session.commit()

            all_vectors.extend(vectors)

        return all_vectors

    async def embed_query(self, text: str, *, context: UsageContext) -> list[float]:
        """Generate a dense embedding vector for a single retrieval query.

        Args:
            text (str): Query text to encode.
            context (UsageContext): Accounting and budget correlation metadata.

        Returns:
            list[float]: Dense float vector with length equal to ``self.dimensions``.
        """
        vectors = await self.embed_texts([text], context=context)
        return vectors[0]
