"""Deterministic in-memory ``LLMGateway`` fake for $0 CI unit and integration tests.

Implements the canonical test double specified in
``docs/specs/07-engineering-governance-and-testing.md`` (Section 7.2).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, TypeVar
from uuid import UUID

from pydantic import BaseModel

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.budget import ZERO_USD, quantize_usd
from scholia.ai.llm.protocol import (
    BudgetStatus,
    LLMResponse,
    LLMTextResponse,
    StructuredLLMRequest,
)
from scholia.core.errors import BudgetExceededError

TModel = TypeVar("TModel", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class RecordedLLMCall:
    """Captured invocation metadata recorded by ``FakeLLMGateway`` for test assertions."""

    kind: str
    tier: str
    context: UsageContext
    response_model_name: str | None = None
    cache_key_seed: str | None = None
    prompt_preview: str = ""


class FakeLLMGateway:
    """Programmable queue-based ``LLMGateway`` double with simulated spend and fault injection."""

    def __init__(
        self,
        *,
        daily_cap_usd: Decimal = Decimal("5.00"),
        job_cap_usd: Decimal = Decimal("1.00"),
        default_cost_per_call_usd: Decimal = Decimal("0.005000"),
        default_prompt_tokens: int = 250,
        default_completion_tokens: int = 120,
    ) -> None:
        """Initialize the fake gateway with configurable spend caps and token accounting."""
        self.daily_cap_usd = quantize_usd(daily_cap_usd)
        self.job_cap_usd = quantize_usd(job_cap_usd)
        self.default_cost_per_call_usd = quantize_usd(default_cost_per_call_usd)
        self.default_prompt_tokens = default_prompt_tokens
        self.default_completion_tokens = default_completion_tokens

        self._structured_queue: deque[BaseModel | Exception] = deque()
        self._text_queue: deque[str | Exception] = deque()
        self._daily_spent_by_owner: dict[UUID, Decimal] = {}
        self._job_spent_by_job: dict[UUID, Decimal] = {}
        self._cache: dict[str, BaseModel | str] = {}
        self.recorded_calls: list[RecordedLLMCall] = []

    def enqueue_structured(self, item: BaseModel | Exception) -> None:
        """Queue a Pydantic response or exception for the next ``complete_structured`` call."""
        self._structured_queue.append(item)

    def enqueue_text(self, item: str | Exception) -> None:
        """Queue a Markdown string or exception for the next ``extract_from_image`` call."""
        self._text_queue.append(item)

    def set_owner_spend(self, owner_id: UUID, amount_usd: Decimal) -> None:
        """Override simulated daily spend for ``owner_id`` to test budget guardrails."""
        self._daily_spent_by_owner[owner_id] = quantize_usd(amount_usd)

    def set_job_spend(self, job_id: UUID, amount_usd: Decimal) -> None:
        """Override simulated per-job spend for ``job_id`` to test per-job caps."""
        self._job_spent_by_job[job_id] = quantize_usd(amount_usd)

    async def check_budget(self, owner_id: UUID, job_id: UUID | None = None) -> BudgetStatus:
        """Evaluate simulated daily and per-job spend against configured caps."""
        daily_spent = self._daily_spent_by_owner.get(owner_id, ZERO_USD)
        job_spent = self._job_spent_by_job.get(job_id, ZERO_USD) if job_id is not None else ZERO_USD
        allowed = daily_spent < self.daily_cap_usd and (
            job_id is None or job_spent < self.job_cap_usd
        )
        return BudgetStatus(
            daily_spent_usd=daily_spent,
            daily_cap_usd=self.daily_cap_usd,
            job_spent_usd=job_spent,
            job_cap_usd=self.job_cap_usd,
            allowed=allowed,
        )

    def _enforce_and_charge(self, context: UsageContext) -> Decimal:
        daily_spent = self._daily_spent_by_owner.get(context.owner_id, ZERO_USD)
        job_spent = (
            self._job_spent_by_job.get(context.job_id, ZERO_USD)
            if context.job_id is not None
            else ZERO_USD
        )
        if daily_spent >= self.daily_cap_usd or (
            context.job_id is not None and job_spent >= self.job_cap_usd
        ):
            raise BudgetExceededError("Simulated LLM budget cap exceeded.")

        cost = self.default_cost_per_call_usd
        self._daily_spent_by_owner[context.owner_id] = quantize_usd(daily_spent + cost)
        if context.job_id is not None:
            self._job_spent_by_job[context.job_id] = quantize_usd(job_spent + cost)
        return cost

    async def complete_structured(
        self,
        request: StructuredLLMRequest[TModel],
        response_model: type[TModel],
        *,
        context: UsageContext,
    ) -> LLMResponse[TModel]:
        """Return the next queued Pydantic response or raise the queued exception."""
        self.recorded_calls.append(
            RecordedLLMCall(
                kind="structured",
                tier=request.tier,
                context=context,
                response_model_name=response_model.__name__,
                cache_key_seed=request.cache_key_seed,
                prompt_preview=request.user_prompt[:120],
            )
        )

        cache_key = (
            f"{request.tier}:{context.prompt_version}:{request.cache_key_seed}"
            if request.tier in {"fast", "vision"} and request.cache_key_seed
            else None
        )
        if cache_key is not None and cache_key in self._cache:
            cached_obj = self._cache[cache_key]
            assert isinstance(cached_obj, response_model)
            return LLMResponse(
                data=cached_obj,
                model_used=f"fake/{request.tier}",
                prompt_tokens=0,
                completion_tokens=0,
                estimated_cost_usd=ZERO_USD,
                latency_ms=1,
                cached=True,
            )

        cost = self._enforce_and_charge(context)
        if not self._structured_queue:
            raise AssertionError(
                f"FakeLLMGateway structured queue exhausted for {response_model.__name__}."
            )

        next_item: Any = self._structured_queue.popleft()
        if isinstance(next_item, Exception):
            raise next_item

        validated = response_model.model_validate(next_item.model_dump())
        if cache_key is not None:
            self._cache[cache_key] = validated

        return LLMResponse(
            data=validated,
            model_used=f"fake/{request.tier}",
            prompt_tokens=self.default_prompt_tokens,
            completion_tokens=self.default_completion_tokens,
            estimated_cost_usd=cost,
            latency_ms=5,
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
        """Return the next queued Markdown text or raise the queued exception."""
        self.recorded_calls.append(
            RecordedLLMCall(
                kind="vision",
                tier="vision",
                context=context,
                cache_key_seed=cache_key_seed,
                prompt_preview=f"{len(image_bytes)}B:{prompt[:80]}",
            )
        )

        cache_key = f"vision:{context.prompt_version}:{cache_key_seed}" if cache_key_seed else None
        if cache_key is not None and cache_key in self._cache:
            cached_text = self._cache[cache_key]
            assert isinstance(cached_text, str)
            return LLMTextResponse(
                text=cached_text,
                model_used="fake/vision",
                prompt_tokens=0,
                completion_tokens=0,
                estimated_cost_usd=ZERO_USD,
                latency_ms=1,
                cached=True,
            )

        cost = self._enforce_and_charge(context)
        if not self._text_queue:
            raise AssertionError("FakeLLMGateway text queue exhausted for extract_from_image.")

        next_item = self._text_queue.popleft()
        if isinstance(next_item, Exception):
            raise next_item

        if cache_key is not None:
            self._cache[cache_key] = next_item

        return LLMTextResponse(
            text=next_item,
            model_used="fake/vision",
            prompt_tokens=self.default_prompt_tokens,
            completion_tokens=self.default_completion_tokens,
            estimated_cost_usd=cost,
            latency_ms=5,
            cached=False,
        )
