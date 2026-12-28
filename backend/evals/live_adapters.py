"""Standalone in-memory LiteLLM adapters for manual offline evaluations (``task eval``).

Implements ``LLMGateway`` and ``EmbeddingService`` protocols without requiring a running
PostgreSQL container while preserving production model tier routing, Pydantic JSON repair,
in-memory USD budget guards, and cumulative spend tracking for local eval reports.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, TypeVar
from uuid import UUID

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import litellm
from pydantic import BaseModel, ValidationError

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.budget import ZERO_USD, quantize_usd
from scholia.ai.llm.litellm_gateway import strip_markdown_json_fences
from scholia.ai.llm.protocol import (
    BudgetStatus,
    LLMResponse,
    LLMTextResponse,
    ModelTier,
    StructuredLLMRequest,
)
from scholia.core.config import Settings
from scholia.core.errors import BudgetExceededError

TModel = TypeVar("TModel", bound=BaseModel)


class EvalCostTracker:
    """In-memory USD cost accumulator enforcing ``Settings`` hard caps during ``task eval``.

    Attributes:
        daily_cap_usd (Decimal): Hard maximum USD spend permitted across the evaluation run.
        job_cap_usd (Decimal): Hard maximum USD spend permitted per logical eval job.
        total_cost_usd (Decimal): Cumulative USD spend recorded across LLM and embedding calls.
    """

    def __init__(self, *, daily_cap_usd: Decimal, job_cap_usd: Decimal) -> None:
        """Initialize the evaluation cost tracker with hard USD caps.

        Args:
            daily_cap_usd (Decimal): Maximum cumulative USD spend for the session.
            job_cap_usd (Decimal): Maximum USD spend for a single evaluation job.
        """
        self.daily_cap_usd = quantize_usd(daily_cap_usd)
        self.job_cap_usd = quantize_usd(job_cap_usd)
        self.total_cost_usd: Decimal = ZERO_USD
        self._cost_by_job: dict[UUID, Decimal] = {}

    def check_budget(self, job_id: UUID | None = None) -> BudgetStatus:
        """Evaluate current in-memory spend against configured caps.

        Args:
            job_id (UUID | None, optional): Active evaluation job UUID. Defaults to ``None``.

        Returns:
            BudgetStatus: Current spend totals, caps, and authorization flag.
        """
        job_spent = self._cost_by_job.get(job_id, ZERO_USD) if job_id is not None else ZERO_USD
        allowed = self.total_cost_usd < self.daily_cap_usd and (
            job_id is None or job_spent < self.job_cap_usd
        )
        return BudgetStatus(
            daily_spent_usd=self.total_cost_usd,
            daily_cap_usd=self.daily_cap_usd,
            job_spent_usd=job_spent,
            job_cap_usd=self.job_cap_usd,
            allowed=allowed,
        )

    def enforce_budget(self, job_id: UUID | None = None) -> None:
        """Raise ``BudgetExceededError`` if cumulative or per-job USD caps are reached.

        Args:
            job_id (UUID | None, optional): Active evaluation job UUID.

        Raises:
            BudgetExceededError: If the spend cap is reached or exceeded.
        """
        status = self.check_budget(job_id)
        if not status.allowed:
            raise BudgetExceededError(
                f"Evaluation USD budget cap exceeded (total={status.daily_spent_usd}/"
                f"{status.daily_cap_usd}, job={status.job_spent_usd}/{status.job_cap_usd})."
            )

    def record_cost(self, cost_usd: Decimal, *, job_id: UUID | None = None) -> None:
        """Add ``cost_usd`` to the cumulative session and per-job ledgers.

        Args:
            cost_usd (Decimal): Estimated USD cost of a completed provider call.
            job_id (UUID | None, optional): Optional logical job identifier.
        """
        delta = quantize_usd(cost_usd)
        self.total_cost_usd = quantize_usd(self.total_cost_usd + delta)
        if job_id is not None:
            current = self._cost_by_job.get(job_id, ZERO_USD)
            self._cost_by_job[job_id] = quantize_usd(current + delta)


def _resolve_api_key(settings: Settings, model: str) -> str | None:
    """Resolve the provider API key matching ``model`` from validated ``Settings``."""
    if model.startswith("openai/") and settings.openai_api_key is not None:
        val = settings.openai_api_key.get_secret_value().strip()
        return val or None
    if model.startswith("gemini/") and settings.gemini_api_key is not None:
        val = settings.gemini_api_key.get_secret_value().strip()
        return val or None
    if model.startswith("anthropic/") and settings.anthropic_api_key is not None:
        val = settings.anthropic_api_key.get_secret_value().strip()
        return val or None
    return None


def _estimate_litellm_cost(response: Any) -> Decimal:
    """Estimate USD spend via ``litellm.completion_cost`` with safe zero fallback."""
    try:
        return quantize_usd(litellm.completion_cost(completion_response=response))
    except Exception:
        return ZERO_USD


class EvalLiteLLMEmbeddingService:
    """Standalone live ``EmbeddingService`` adapter backed by ``litellm.aembedding``."""

    def __init__(self, *, settings: Settings, cost_tracker: EvalCostTracker) -> None:
        """Initialize the live evaluation embedding adapter.

        Args:
            settings (Settings): Application configuration with embedding model and dimensions.
            cost_tracker (EvalCostTracker): Shared USD cost accumulator for the eval run.
        """
        self._settings = settings
        self._cost_tracker = cost_tracker

    @property
    def model_name(self) -> str:
        """Return the active embedding model identifier."""
        return self._settings.embedding_model

    @property
    def dimensions(self) -> int:
        """Return the configured dense vector dimensionality."""
        return self._settings.embedding_dimensions

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        context: UsageContext,
    ) -> list[list[float]]:
        """Generate dense vectors via live LiteLLM API while tracking USD cost.

        Args:
            texts (Sequence[str]): Ordered texts to embed.
            context (UsageContext): Correlation context carrying ``job_id``.

        Returns:
            list[list[float]]: Dense float vectors matching ``texts``.
        """
        if not texts:
            return []

        self._cost_tracker.enforce_budget(context.job_id)
        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "input": list(texts),
            "dimensions": self.dimensions,
            "timeout": self._settings.llm_request_timeout_seconds,
        }
        api_key = _resolve_api_key(self._settings, self.model_name)
        if api_key is not None:
            kwargs["api_key"] = api_key

        response = await litellm.aembedding(**kwargs)
        self._cost_tracker.record_cost(_estimate_litellm_cost(response), job_id=context.job_id)

        data = (
            response.get("data") if isinstance(response, dict) else getattr(response, "data", None)
        )
        if not isinstance(data, list) or not data:
            raise ValueError("LiteLLM embedding response returned no data entries.")
        ordered = sorted(
            data,
            key=lambda item: (
                item.get("index", 0) if isinstance(item, dict) else getattr(item, "index", 0)
            ),
        )
        vectors: list[list[float]] = []
        for item in ordered:
            raw_vec = (
                item.get("embedding")
                if isinstance(item, dict)
                else getattr(item, "embedding", None)
            )
            if not isinstance(raw_vec, list):
                raise ValueError("LiteLLM embedding entry is missing a numeric vector list.")
            vectors.append([float(x) for x in raw_vec])
        return vectors

    async def embed_query(self, text: str, *, context: UsageContext) -> list[float]:
        """Generate a single dense query vector via live LiteLLM API.

        Args:
            text (str): Query text to encode.
            context (UsageContext): Correlation context carrying ``job_id``.

        Returns:
            list[float]: Dense float vector with length ``self.dimensions``.
        """
        vectors = await self.embed_texts([text], context=context)
        return vectors[0]


class EvalLiteLLMGateway:
    """Standalone live ``LLMGateway`` adapter backed by ``litellm.acompletion``."""

    def __init__(self, *, settings: Settings, cost_tracker: EvalCostTracker) -> None:
        """Initialize the live evaluation LLM gateway.

        Args:
            settings (Settings): Application configuration with model tiers and API keys.
            cost_tracker (EvalCostTracker): Shared USD cost accumulator for the eval run.
        """
        self._settings = settings
        self._cost_tracker = cost_tracker

    def resolve_model(self, tier: ModelTier) -> str:
        """Resolve a logical ``ModelTier`` to its configured LiteLLM provider/model string.

        Args:
            tier (ModelTier): Logical tier (``fast``, ``strong``, ``critic``, or ``vision``).

        Returns:
            str: Resolved provider-prefixed model string.
        """
        if tier == "fast":
            return self._settings.llm_model_fast
        if tier == "strong":
            return self._settings.llm_model_strong
        if tier == "critic":
            return self._settings.resolved_critic_model
        return self._settings.resolved_vision_model

    async def check_budget(self, owner_id: UUID, job_id: UUID | None = None) -> BudgetStatus:
        """Return current in-memory spend status against hard USD caps.

        Args:
            owner_id (UUID): Owner identifier (unused in single-session eval tracker).
            job_id (UUID | None, optional): Logical eval job identifier.

        Returns:
            BudgetStatus: Current spend totals and authorization flag.
        """
        _ = owner_id
        return self._cost_tracker.check_budget(job_id)

    async def complete_structured(
        self,
        request: StructuredLLMRequest[TModel],
        response_model: type[TModel],
        *,
        context: UsageContext,
    ) -> LLMResponse[TModel]:
        """Execute a live structured LLM call with one automatic JSON repair fallback.

        Args:
            request (StructuredLLMRequest[TModel]): Prompts, tier, and token limits.
            response_model (type[TModel]): Target Pydantic schema.
            context (UsageContext): Accounting correlation metadata.

        Returns:
            LLMResponse[TModel]: Validated Pydantic output and usage/cost metadata.
        """
        self._cost_tracker.enforce_budget(context.job_id)
        model = self.resolve_model(request.tier)
        api_key = _resolve_api_key(self._settings, model)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": request.system_prompt},
            {"role": "user", "content": request.user_prompt},
        ]
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
            "response_format": response_model,
            "timeout": self._settings.llm_request_timeout_seconds,
        }
        if api_key is not None:
            kwargs["api_key"] = api_key

        started = time.perf_counter()
        raw_response = await litellm.acompletion(**kwargs)
        cost = _estimate_litellm_cost(raw_response)
        self._cost_tracker.record_cost(cost, job_id=context.job_id)

        choices = (
            raw_response.get("choices")
            if isinstance(raw_response, dict)
            else getattr(raw_response, "choices", None)
        )
        if not isinstance(choices, list) or not choices:
            raise ValueError("LiteLLM completion returned no choices.")
        first_choice = choices[0]
        first_msg = (
            first_choice.get("message")
            if isinstance(first_choice, dict)
            else getattr(first_choice, "message", None)
        )
        raw_content = str(
            (
                first_msg.get("content", "")
                if isinstance(first_msg, dict)
                else getattr(first_msg, "content", "")
            )
            or ""
        )

        try:
            parsed = response_model.model_validate_json(strip_markdown_json_fences(raw_content))
        except (ValidationError, ValueError) as exc:
            schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
            repair_kwargs = {
                **kwargs,
                "temperature": 0.0,
                "messages": [
                    *messages,
                    {"role": "assistant", "content": raw_content},
                    {
                        "role": "user",
                        "content": (
                            f"Your JSON failed validation:\n{exc}\n\n"
                            f"Expected schema:\n{schema_json}\n"
                            "Return ONLY valid JSON conforming strictly to the schema."
                        ),
                    },
                ],
            }
            repair_response = await litellm.acompletion(**repair_kwargs)
            repair_cost = _estimate_litellm_cost(repair_response)
            self._cost_tracker.record_cost(repair_cost, job_id=context.job_id)
            cost = quantize_usd(cost + repair_cost)

            rep_choices = (
                repair_response.get("choices")
                if isinstance(repair_response, dict)
                else getattr(repair_response, "choices", None)
            )
            if not isinstance(rep_choices, list) or not rep_choices:
                raise ValueError("LiteLLM JSON repair completion returned no choices.") from exc
            rep_first = rep_choices[0]
            rep_msg = (
                rep_first.get("message")
                if isinstance(rep_first, dict)
                else getattr(rep_first, "message", None)
            )
            rep_content = str(
                (
                    rep_msg.get("content", "")
                    if isinstance(rep_msg, dict)
                    else getattr(rep_msg, "content", "")
                )
                or ""
            )
            parsed = response_model.model_validate_json(strip_markdown_json_fences(rep_content))

        usage = (
            raw_response.get("usage")
            if isinstance(raw_response, dict)
            else getattr(raw_response, "usage", None)
        )
        prompt_tokens = int(
            (usage.get("prompt_tokens", 0) if isinstance(usage, dict) else 0)
            if usage is not None
            else 0
        )
        completion_tokens = int(
            (usage.get("completion_tokens", 0) if isinstance(usage, dict) else 0)
            if usage is not None
            else 0
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

        return LLMResponse(
            data=parsed,
            model_used=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated_cost_usd=cost,
            latency_ms=latency_ms,
            cached=False,
        )

    async def extract_from_image(
        self,
        image_bytes: bytes,
        prompt: str,
        *,
        cache_key_seed: str | None,
        context: UsageContext,
    ) -> LLMTextResponse:
        """Raise ``NotImplementedError`` since Golden Dataset v1 is Markdown-native.

        Args:
            image_bytes (bytes): Unused PNG bytes.
            prompt (str): Unused vision prompt.
            cache_key_seed (str | None): Unused cache seed.
            context (UsageContext): Unused usage context.

        Raises:
            NotImplementedError: Always raised; VLM fallback is not exercised in Golden v1.
        """
        _ = (image_bytes, prompt, cache_key_seed, context)
        raise NotImplementedError("VLM image extraction is not exercised by Golden Dataset v1.")


def resolve_deepeval_judge_model(settings: Settings) -> str:
    """Resolve the model name passed to DeepEval LLM-as-a-Judge metrics.

    Prefers explicit ``EVAL_JUDGE_MODEL`` env var; otherwise selects ``gpt-4o-mini`` when
    ``OPENAI_API_KEY`` is configured, or falls back to stripping the provider prefix from
    ``settings.resolved_critic_model``.

    Args:
        settings (Settings): Validated Scholia runtime settings.

    Returns:
        str: Model identifier suitable for DeepEval metric constructors.
    """
    explicit = os.getenv("EVAL_JUDGE_MODEL", "").strip()
    if explicit:
        return explicit
    if settings.openai_api_key is not None and settings.openai_api_key.get_secret_value().strip():
        return "gpt-4o-mini"
    critic_model = settings.resolved_critic_model
    return critic_model.split("/", 1)[-1] if "/" in critic_model else critic_model
