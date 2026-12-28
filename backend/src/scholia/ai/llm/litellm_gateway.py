"""In-process LiteLLM implementation of ``LLMGateway`` with tier routing, caching, and retries.

Implements Section 4 of ``docs/specs/06-agentic-architecture-and-llm-ops.md``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import random
import re
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, TypeVar
from uuid import UUID

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import litellm
from loguru import logger
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.budget import ZERO_USD, BudgetGuard, quantize_usd
from scholia.ai.llm.cache import LLMResponseCacheRepository, compute_cache_key
from scholia.ai.llm.protocol import (
    BudgetStatus,
    LLMResponse,
    LLMTextResponse,
    ModelTier,
    StructuredLLMRequest,
)
from scholia.core.config import Settings

TModel = TypeVar("TModel", bound=BaseModel)
CompletionCallable = Callable[..., Awaitable[Any]]
CostCallable = Callable[..., float]

CACHEABLE_TIERS: frozenset[ModelTier] = frozenset({"fast", "vision"})
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)
_TRANSIENT_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})
_TRANSIENT_ERROR_NAMES: frozenset[str] = frozenset(
    {
        "RateLimitError",
        "APIConnectionError",
        "ServiceUnavailableError",
        "InternalServerError",
        "Timeout",
        "APITimeoutError",
    }
)


def strip_markdown_json_fences(raw_text: str) -> str:
    """Remove surrounding Markdown `` ```json `` fences when providers wrap JSON outputs.

    Args:
        raw_text (str): Raw completion text returned by an LLM provider.

    Returns:
        str: Trimmed inner JSON string ready for Pydantic validation.
    """
    stripped = raw_text.strip()
    match = _CODE_FENCE_RE.match(stripped)
    if match is not None:
        return match.group(1).strip()
    return stripped


def is_transient_llm_error(exc: Exception) -> bool:
    """Determine whether an LLM provider exception is transient and eligible for retry.

    Args:
        exc (Exception): Raised provider or network exception.

    Returns:
        bool: ``True`` for HTTP 429/5xx, rate limits, timeouts, and transient connection errors.
    """
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if exc.__class__.__name__ in _TRANSIENT_ERROR_NAMES:
        return True
    status_code = getattr(exc, "status_code", None)
    return isinstance(status_code, int) and status_code in _TRANSIENT_STATUS_CODES


def _extract_message_content(response: Any) -> str:
    """Extract text content from a LiteLLM ``ModelResponse`` or dict-like response."""
    choices = (
        response.get("choices")
        if isinstance(response, dict)
        else getattr(response, "choices", None)
    )
    if not choices:
        raise ValueError("LLM completion returned no choices.")

    first = choices[0]
    message = first.get("message") if isinstance(first, dict) else getattr(first, "message", None)
    content = (
        message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
    )
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        return "\n".join(parts)
    raise ValueError("LLM completion message content is empty or unsupported.")


def _extract_usage_tokens(response: Any) -> tuple[int, int]:
    """Extract ``(prompt_tokens, completion_tokens)`` from a LiteLLM response."""
    usage = (
        response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
    )
    if usage is None:
        return 0, 0
    prompt_tokens = (
        usage.get("prompt_tokens", 0)
        if isinstance(usage, dict)
        else getattr(usage, "prompt_tokens", 0)
    )
    completion_tokens = (
        usage.get("completion_tokens", 0)
        if isinstance(usage, dict)
        else getattr(usage, "completion_tokens", 0)
    )
    return int(prompt_tokens or 0), int(completion_tokens or 0)


def _extract_model_name(response: Any, fallback: str) -> str:
    """Extract resolved model string from a LiteLLM response with fallback."""
    model = (
        response.get("model") if isinstance(response, dict) else getattr(response, "model", None)
    )
    if isinstance(model, str) and model.strip():
        return model.strip()
    return fallback


class LiteLLMGateway:
    """In-process ``LLMGateway`` adapter powered by LiteLLM with budget caps, cache, and retries.

    Enforces ``MAX_DAILY_COST_USD`` and ``MAX_COST_USD_PER_JOB`` before every uncached external
    provider invocation, caches deterministic ``fast`` and ``vision`` calls in PostgreSQL,
    retries transient 429/5xx failures with exponential backoff, and attempts at most one JSON
    repair round when a provider emits malformed structured output.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        budget_guard: BudgetGuard | None = None,
        cache_repository: LLMResponseCacheRepository | None = None,
        completion_fn: CompletionCallable | None = None,
        cost_fn: CostCallable | None = None,
        retry_base_delay_seconds: float = 2.0,
        retry_jitter_max_seconds: float = 1.0,
    ) -> None:
        """Initialize the in-process LiteLLM gateway.

        Args:
            settings (Settings): Validated runtime configuration with model tiers, caps, and keys.
            session_factory (async_sessionmaker[AsyncSession]): Factory for isolated accounting
                and cache database transactions.
            budget_guard (BudgetGuard | None, optional): Budget guard override for tests.
                Defaults to ``BudgetGuard`` configured from ``settings``.
            cache_repository (LLMResponseCacheRepository | None, optional): Cache repository
                override. Defaults to a fresh ``LLMResponseCacheRepository``.
            completion_fn (CompletionCallable | None, optional): Injectable async completion
                callable (defaults to ``litellm.acompletion``).
            cost_fn (CostCallable | None, optional): Injectable cost estimator (defaults to
                ``litellm.completion_cost``).
            retry_base_delay_seconds (float, optional): Base exponential backoff delay in seconds
                (``base * 2^(attempt)``). Defaults to ``2.0``.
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
        self._cache = (
            cache_repository if cache_repository is not None else LLMResponseCacheRepository()
        )
        self._completion_fn = completion_fn
        self._cost_fn = cost_fn
        self._retry_base_delay = max(retry_base_delay_seconds, 0.0)
        self._retry_jitter_max = max(retry_jitter_max_seconds, 0.0)

    def resolve_model(self, tier: ModelTier) -> str:
        """Resolve a logical ``ModelTier`` to its configured LiteLLM provider/model string.

        Args:
            tier (ModelTier): Logical tier (``fast``, ``strong``, ``critic``, or ``vision``).

        Returns:
            str: Canonical provider-prefixed model name (e.g., ``gemini/gemini-2.5-flash``).
        """
        if tier == "fast":
            return self._settings.llm_model_fast
        if tier == "strong":
            return self._settings.llm_model_strong
        if tier == "critic":
            return self._settings.resolved_critic_model
        return self._settings.resolved_vision_model

    def _resolve_provider_api_key(self, model: str) -> str | None:
        """Resolve the explicit API key for ``model`` from ``Settings`` without mutating env."""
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

    def _estimate_cost(self, response: Any, model: str) -> Decimal:
        """Compute USD spend via ``litellm.completion_cost``, falling back safely to ``0``."""
        estimator = self._cost_fn if self._cost_fn is not None else litellm.completion_cost
        try:
            raw_cost = estimator(completion_response=response)
            return quantize_usd(raw_cost)
        except Exception as exc:
            logger.warning(
                "Could not compute LiteLLM cost for model '{}'; recording $0.000000 ({}).",
                model,
                exc,
            )
            return ZERO_USD

    async def _call_with_retries(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        temperature: float,
        response_format: type[BaseModel] | None = None,
    ) -> Any:
        """Invoke ``litellm.acompletion`` with timeout and backoff on transient errors."""
        caller = self._completion_fn if self._completion_fn is not None else litellm.acompletion
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "timeout": self._settings.llm_request_timeout_seconds,
        }
        api_key = self._resolve_provider_api_key(model)
        if api_key is not None:
            kwargs["api_key"] = api_key
        if response_format is not None:
            kwargs["response_format"] = response_format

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
                    "Transient LLM error on model '{}' (attempt {}/{}): {}; retrying in {:.2f}s.",
                    model,
                    attempt + 1,
                    max_retries + 1,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        raise RuntimeError("Unreachable retry exhaustion in LiteLLMGateway.")  # pragma: no cover

    async def check_budget(self, owner_id: UUID, job_id: UUID | None = None) -> BudgetStatus:
        """Evaluate current UTC daily and per-job spend against configured hard caps.

        Args:
            owner_id (UUID): Owner whose daily spend ledger is checked.
            job_id (UUID | None, optional): Active job UUID. Defaults to ``None``.

        Returns:
            BudgetStatus: Current spend totals, caps, and authorization flag.
        """
        async with self._session_factory() as session:
            return await self._budget.check_budget(session, owner_id=owner_id, job_id=job_id)

    async def complete_structured(
        self,
        request: StructuredLLMRequest[TModel],
        response_model: type[TModel],
        *,
        context: UsageContext,
    ) -> LLMResponse[TModel]:
        """Execute a structured completion validated against ``response_model``.

        Checks PostgreSQL cache for ``fast``/``vision`` tiers when ``cache_key_seed`` is set,
        enforces hard USD caps prior to uncached calls, performs at most one JSON repair pass on
        malformed outputs, and records accounting in ``llm_usage_logs``.

        Args:
            request (StructuredLLMRequest[TModel]): Tier, prompts, limits, and optional cache seed.
            response_model (type[TModel]): Target Pydantic schema for structured output.
            context (UsageContext): Correlation metadata for ledger and budget guards.

        Returns:
            LLMResponse[TModel]: Validated schema instance and token/cost metadata.

        Raises:
            BudgetExceededError: If daily or per-job USD caps are reached prior to dispatch.
            ValidationError: If the model output fails schema validation even after one repair pass.
        """
        resolved_model = self.resolve_model(request.tier)
        use_cache = (
            self._settings.llm_cache_enabled
            and request.tier in CACHEABLE_TIERS
            and bool(request.cache_key_seed)
        )
        cache_key = (
            compute_cache_key(
                model=resolved_model,
                prompt_version=context.prompt_version,
                cache_key_seed=request.cache_key_seed or "",
            )
            if use_cache
            else None
        )

        started = time.perf_counter()

        if cache_key is not None:
            async with self._session_factory() as session:
                cached_payload = await self._cache.get(session, cache_key=cache_key)
                if cached_payload is not None:
                    try:
                        parsed = response_model.model_validate(cached_payload)
                    except ValidationError:
                        logger.warning(
                            "Cached LLM payload for key '{}' failed validation; regenerating.",
                            cache_key[:12],
                        )
                    else:
                        latency_ms = int((time.perf_counter() - started) * 1000)
                        await self._budget.record_usage(
                            session,
                            context=context,
                            model=resolved_model,
                            tier=request.tier,
                            prompt_tokens=0,
                            completion_tokens=0,
                            estimated_cost_usd=ZERO_USD,
                            latency_ms=latency_ms,
                            cached=True,
                        )
                        await session.commit()
                        return LLMResponse(
                            data=parsed,
                            model_used=resolved_model,
                            prompt_tokens=0,
                            completion_tokens=0,
                            estimated_cost_usd=ZERO_USD,
                            latency_ms=latency_ms,
                            cached=True,
                        )

        async with self._session_factory() as session:
            await self._budget.enforce_budget(
                session,
                owner_id=context.owner_id,
                job_id=context.job_id,
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": request.system_prompt},
            {"role": "user", "content": request.user_prompt},
        ]

        raw_response = await self._call_with_retries(
            model=resolved_model,
            messages=messages,
            max_tokens=request.max_tokens,
            temperature=request.temperature,
            response_format=response_model,
        )
        total_prompt_tokens, total_completion_tokens = _extract_usage_tokens(raw_response)
        total_cost = self._estimate_cost(raw_response, resolved_model)
        model_used = _extract_model_name(raw_response, resolved_model)
        raw_content = _extract_message_content(raw_response)

        try:
            parsed_model = response_model.model_validate_json(
                strip_markdown_json_fences(raw_content)
            )
        except (ValidationError, ValueError) as first_exc:
            logger.warning(
                "Structured output from '{}' failed Pydantic validation ({}); attempting 1 repair.",
                model_used,
                first_exc,
            )
            schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
            repair_messages: list[dict[str, Any]] = [
                *messages,
                {"role": "assistant", "content": raw_content},
                {
                    "role": "user",
                    "content": (
                        "Your previous response did not match the required JSON schema.\n"
                        f"Validation error:\n{first_exc}\n\n"
                        f"Expected JSON schema:\n{schema_json}\n\n"
                        "Return ONLY valid JSON conforming strictly to the schema."
                    ),
                },
            ]
            repair_response = await self._call_with_retries(
                model=resolved_model,
                messages=repair_messages,
                max_tokens=request.max_tokens,
                temperature=0.0,
                response_format=response_model,
            )
            rep_prompt, rep_completion = _extract_usage_tokens(repair_response)
            total_prompt_tokens += rep_prompt
            total_completion_tokens += rep_completion
            total_cost = quantize_usd(
                total_cost + self._estimate_cost(repair_response, resolved_model)
            )
            model_used = _extract_model_name(repair_response, model_used)
            repair_content = _extract_message_content(repair_response)

            try:
                parsed_model = response_model.model_validate_json(
                    strip_markdown_json_fences(repair_content)
                )
            except (ValidationError, ValueError):
                # Record spend even when repair fails so budget caps cannot be bypassed.
                latency_ms = int((time.perf_counter() - started) * 1000)
                async with self._session_factory() as session:
                    await self._budget.record_usage(
                        session,
                        context=context,
                        model=model_used,
                        tier=request.tier,
                        prompt_tokens=total_prompt_tokens,
                        completion_tokens=total_completion_tokens,
                        estimated_cost_usd=total_cost,
                        latency_ms=latency_ms,
                        cached=False,
                    )
                    await session.commit()
                raise

        latency_ms = int((time.perf_counter() - started) * 1000)
        async with self._session_factory() as session:
            if cache_key is not None:
                await self._cache.put(
                    session,
                    cache_key=cache_key,
                    model=model_used,
                    prompt_version=context.prompt_version,
                    response_json=parsed_model.model_dump(mode="json"),
                )
            await self._budget.record_usage(
                session,
                context=context,
                model=model_used,
                tier=request.tier,
                prompt_tokens=total_prompt_tokens,
                completion_tokens=total_completion_tokens,
                estimated_cost_usd=total_cost,
                latency_ms=latency_ms,
                cached=False,
            )
            await session.commit()

        return LLMResponse(
            data=parsed_model,
            model_used=model_used,
            prompt_tokens=total_prompt_tokens,
            completion_tokens=total_completion_tokens,
            estimated_cost_usd=total_cost,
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
        """Convert a rendered PDF page PNG into clean Markdown/LaTeX via the Vision tier.

        Args:
            image_bytes (bytes): Raw PNG bytes of the rendered page.
            prompt (str): Extraction instructions specifying Markdown/LaTeX formatting.
            cache_key_seed (str | None): Deterministic hash enabling page-level response caching.
            context (UsageContext): Correlation context for ledger and budget checks.

        Returns:
            LLMTextResponse: Extracted Markdown/LaTeX text and accounting metadata.

        Raises:
            BudgetExceededError: If daily or per-job USD caps are reached prior to dispatch.
        """
        resolved_model = self.resolve_model("vision")
        use_cache = self._settings.llm_cache_enabled and bool(cache_key_seed)
        cache_key = (
            compute_cache_key(
                model=resolved_model,
                prompt_version=context.prompt_version,
                cache_key_seed=cache_key_seed or "",
            )
            if use_cache
            else None
        )

        started = time.perf_counter()

        if cache_key is not None:
            async with self._session_factory() as session:
                cached_payload = await self._cache.get(session, cache_key=cache_key)
                if cached_payload is not None and isinstance(cached_payload.get("text"), str):
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    await self._budget.record_usage(
                        session,
                        context=context,
                        model=resolved_model,
                        tier="vision",
                        prompt_tokens=0,
                        completion_tokens=0,
                        estimated_cost_usd=ZERO_USD,
                        latency_ms=latency_ms,
                        cached=True,
                    )
                    await session.commit()
                    return LLMTextResponse(
                        text=cached_payload["text"],
                        model_used=resolved_model,
                        prompt_tokens=0,
                        completion_tokens=0,
                        estimated_cost_usd=ZERO_USD,
                        latency_ms=latency_ms,
                        cached=True,
                    )

        async with self._session_factory() as session:
            await self._budget.enforce_budget(
                session,
                owner_id=context.owner_id,
                job_id=context.job_id,
            )

        encoded_png = base64.b64encode(image_bytes).decode("ascii")
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{encoded_png}"},
                    },
                ],
            }
        ]

        raw_response = await self._call_with_retries(
            model=resolved_model,
            messages=messages,
            max_tokens=4096,
            temperature=0.0,
            response_format=None,
        )
        prompt_tokens, completion_tokens = _extract_usage_tokens(raw_response)
        cost = self._estimate_cost(raw_response, resolved_model)
        model_used = _extract_model_name(raw_response, resolved_model)
        extracted_text = _extract_message_content(raw_response)
        latency_ms = int((time.perf_counter() - started) * 1000)

        async with self._session_factory() as session:
            if cache_key is not None:
                await self._cache.put(
                    session,
                    cache_key=cache_key,
                    model=model_used,
                    prompt_version=context.prompt_version,
                    response_json={"text": extracted_text},
                )
            await self._budget.record_usage(
                session,
                context=context,
                model=model_used,
                tier="vision",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                estimated_cost_usd=cost,
                latency_ms=latency_ms,
                cached=False,
            )
            await session.commit()

        return LLMTextResponse(
            text=extracted_text,
            model_used=model_used,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated_cost_usd=cost,
            latency_ms=latency_ms,
            cached=False,
        )
