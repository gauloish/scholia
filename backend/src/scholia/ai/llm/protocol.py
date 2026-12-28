"""Abstract ``LLMGateway`` protocol and canonical request/response/budget dataclasses.

Implements Section 5.5 of ``docs/specs/02-system-architecture.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol, TypeVar
from uuid import UUID

from pydantic import BaseModel

from scholia.ai.embeddings.protocol import UsageContext

ModelTier = Literal["fast", "strong", "critic", "vision"]
TModel = TypeVar("TModel", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class StructuredLLMRequest[TModel: BaseModel]:
    """Request payload for a structured LLM completion routed through LiteLLM.

    Attributes:
        tier (ModelTier): Logical model tier resolved via environment configuration.
        system_prompt (str): Versioned English system instructions.
        user_prompt (str): Rendered task input prompt.
        max_tokens (int): Hard output token limit for the call.
        temperature (float): Sampling temperature (low for extractors/critics).
        cache_key_seed (str | None): Deterministic seed enabling cache lookup for idempotent steps.
    """

    tier: ModelTier
    system_prompt: str
    user_prompt: str
    max_tokens: int
    temperature: float = 0.2
    cache_key_seed: str | None = None


@dataclass(frozen=True, slots=True)
class LLMResponse[TModel: BaseModel]:
    """Validated structured response and accounting metadata returned by ``LLMGateway``.

    Attributes:
        data (TModel): Parsed Pydantic model instance.
        model_used (str): Resolved provider/model identifier returned by LiteLLM.
        prompt_tokens (int): Input token count reported by the provider.
        completion_tokens (int): Output token count reported by the provider.
        estimated_cost_usd (Decimal): Estimated USD cost computed via ``litellm.completion_cost``.
        latency_ms (int): End-to-end call duration in milliseconds.
        cached (bool): Whether the result was served from ``llm_response_cache``.
    """

    data: TModel
    model_used: str
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: Decimal
    latency_ms: int
    cached: bool = False


@dataclass(frozen=True, slots=True)
class LLMTextResponse:
    """Plain Markdown/text response returned by multimodal VLM page extraction.

    Attributes:
        text (str): Extracted Markdown and LaTeX representation of the rendered page.
        model_used (str): Resolved Vision model identifier.
        prompt_tokens (int): Input token count.
        completion_tokens (int): Output token count.
        estimated_cost_usd (Decimal): Estimated USD cost of the call.
        latency_ms (int): End-to-end call duration in milliseconds.
        cached (bool): Whether the result was served from ``llm_response_cache``.
    """

    text: str
    model_used: str
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: Decimal
    latency_ms: int
    cached: bool = False


@dataclass(frozen=True, slots=True)
class BudgetStatus:
    """Current spend versus configured hard caps for an owner and optional job.

    Attributes:
        daily_spent_usd (Decimal): Cumulative UTC daily spend for the owner.
        daily_cap_usd (Decimal): Configured ``MAX_DAILY_COST_USD`` cap.
        job_spent_usd (Decimal): Cumulative spend for the current job (zero if no job).
        job_cap_usd (Decimal): Configured ``MAX_COST_USD_PER_JOB`` cap.
        allowed (bool): ``True`` when both daily and job spend remain below their caps.
    """

    daily_spent_usd: Decimal
    daily_cap_usd: Decimal
    job_spent_usd: Decimal
    job_cap_usd: Decimal
    allowed: bool


class LLMGateway(Protocol):
    """Abstract gateway encapsulating LiteLLM routing, caching, retries, and budget guards."""

    async def complete_structured(
        self,
        request: StructuredLLMRequest[TModel],
        response_model: type[TModel],
        *,
        context: UsageContext,
    ) -> LLMResponse[TModel]:
        """Execute a structured completion validated against ``response_model``.

        Args:
            request (StructuredLLMRequest[TModel]): Tier, prompts, limits, and optional cache seed.
            response_model (type[TModel]): Target Pydantic schema for structured output.
            context (UsageContext): Correlation context for ledger and budget checks.

        Returns:
            LLMResponse[TModel]: Validated schema instance and token/cost accounting.

        Raises:
            BudgetExceededError: If daily or per-job USD caps are reached prior to dispatch.
        """
        ...

    async def extract_from_image(
        self,
        image_bytes: bytes,
        prompt: str,
        *,
        cache_key_seed: str | None,
        context: UsageContext,
    ) -> LLMTextResponse:
        """Convert a rendered PDF page PNG into clean Markdown and LaTeX using the Vision tier.

        Args:
            image_bytes (bytes): PNG bytes of the rendered page.
            prompt (str): Extraction instructions specifying Markdown/LaTeX formatting.
            cache_key_seed (str | None): Deterministic hash enabling page-level response caching.
            context (UsageContext): Correlation context for ledger and budget checks.

        Returns:
            LLMTextResponse: Extracted Markdown/LaTeX content and accounting metadata.

        Raises:
            BudgetExceededError: If daily or per-job USD caps are reached prior to dispatch.
        """
        ...

    async def check_budget(self, owner_id: UUID, job_id: UUID | None = None) -> BudgetStatus:
        """Evaluate current daily and job spend against configured hard caps.

        Args:
            owner_id (UUID): Owner whose daily spend ledger is checked.
            job_id (UUID | None, optional): Active job identifier. Defaults to ``None``.

        Returns:
            BudgetStatus: Current spend totals, caps, and authorization flag.
        """
        ...
