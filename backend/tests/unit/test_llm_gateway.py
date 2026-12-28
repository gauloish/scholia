from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, Field, ValidationError
from tests.fakes.llm import FakeLLMGateway

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.budget import ZERO_USD, quantize_usd, utc_day_start
from scholia.ai.llm.cache import compute_cache_key
from scholia.ai.llm.litellm_gateway import (
    LiteLLMGateway,
    is_transient_llm_error,
    strip_markdown_json_fences,
)
from scholia.ai.llm.protocol import (
    BudgetStatus,
    StructuredLLMRequest,
)
from scholia.core.config import Settings
from scholia.core.errors import BudgetExceededError


class _SampleOutput(BaseModel):
    title: str = Field(min_length=2)
    score: int = Field(ge=1, le=10)


class _DummyAsyncSession:
    async def __aenter__(self) -> _DummyAsyncSession:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def commit(self) -> None:
        return None


class _FakeBudgetGuard:
    def __init__(
        self, *, daily_cap: Decimal = Decimal("5.00"), job_cap: Decimal = Decimal("1.00")
    ) -> None:
        self.daily_cap = quantize_usd(daily_cap)
        self.job_cap = quantize_usd(job_cap)
        self.daily_spent: dict[UUID, Decimal] = {}
        self.job_spent: dict[UUID, Decimal] = {}
        self.recorded_entries: list[dict[str, Any]] = []

    async def check_budget(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        job_id: UUID | None = None,
    ) -> BudgetStatus:
        daily = self.daily_spent.get(owner_id, ZERO_USD)
        job = self.job_spent.get(job_id, ZERO_USD) if job_id is not None else ZERO_USD
        allowed = daily < self.daily_cap and (job_id is None or job < self.job_cap)
        return BudgetStatus(
            daily_spent_usd=daily,
            daily_cap_usd=self.daily_cap,
            job_spent_usd=job,
            job_cap_usd=self.job_cap,
            allowed=allowed,
        )

    async def enforce_budget(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        job_id: UUID | None = None,
    ) -> BudgetStatus:
        status = await self.check_budget(_session, owner_id=owner_id, job_id=job_id)
        if not status.allowed:
            raise BudgetExceededError("Budget cap reached.")
        return status

    async def record_usage(
        self,
        _session: Any,
        *,
        context: UsageContext,
        model: str,
        tier: str,
        prompt_tokens: int,
        completion_tokens: int,
        estimated_cost_usd: Decimal,
        latency_ms: int,
        cached: bool = False,
    ) -> None:
        cost = ZERO_USD if cached else quantize_usd(estimated_cost_usd)
        self.daily_spent[context.owner_id] = quantize_usd(
            self.daily_spent.get(context.owner_id, ZERO_USD) + cost
        )
        if context.job_id is not None:
            self.job_spent[context.job_id] = quantize_usd(
                self.job_spent.get(context.job_id, ZERO_USD) + cost
            )
        self.recorded_entries.append(
            {
                "owner_id": context.owner_id,
                "job_id": context.job_id,
                "model": model,
                "tier": tier,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "estimated_cost_usd": cost,
                "latency_ms": latency_ms,
                "cached": cached,
            }
        )


class _FakeCacheRepo:
    def __init__(self) -> None:
        self.store: dict[str, dict[str, Any]] = {}

    async def get(self, _session: Any, *, cache_key: str) -> dict[str, Any] | None:
        return self.store.get(cache_key)

    async def put(
        self,
        _session: Any,
        *,
        cache_key: str,
        model: str,
        prompt_version: str | None,
        response_json: dict[str, Any],
    ) -> None:
        self.store[cache_key] = dict(response_json)


class _Transient429Error(Exception):
    status_code = 429


def _make_litellm_resp(
    content: str,
    *,
    model: str = "gemini/gemini-2.5-flash",
    prompt_tokens: int = 120,
    completion_tokens: int = 45,
) -> dict[str, Any]:
    return {
        "model": model,
        "choices": [{"message": {"content": content}}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        },
    }


def test_helper_utilities_for_budget_cache_and_errors() -> None:
    assert quantize_usd(-1) == ZERO_USD
    assert quantize_usd(Decimal("0.1234567")) == Decimal("0.123457")

    ref = datetime(2026, 6, 15, 18, 42, 10, tzinfo=UTC)
    assert utc_day_start(ref) == datetime(2026, 6, 15, 0, 0, 0, tzinfo=UTC)

    k1 = compute_cache_key(
        model="gemini/gemini-2.5-flash",
        prompt_version="v1",
        cache_key_seed="abc",
    )
    k2 = compute_cache_key(
        model="gemini/gemini-2.5-flash",
        prompt_version="v1",
        cache_key_seed="abc",
    )
    k3 = compute_cache_key(
        model="gemini/gemini-2.5-flash",
        prompt_version="v2",
        cache_key_seed="abc",
    )
    assert len(k1) == 64
    assert k1 == k2
    assert k1 != k3

    assert strip_markdown_json_fences('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert strip_markdown_json_fences('  {"a": 1}  ') == '{"a": 1}'

    assert is_transient_llm_error(_Transient429Error("rate limit")) is True
    assert is_transient_llm_error(TimeoutError("timeout")) is True
    assert is_transient_llm_error(ValueError("bad schema")) is False


def test_litellm_gateway_tier_resolution_and_fallbacks() -> None:
    inherited = Settings(
        app_env="test",
        llm_model_fast="gemini/gemini-2.5-flash",
        llm_model_strong="gemini/gemini-2.5-pro",
        llm_model_critic=None,
        llm_model_vision="",
    )
    gw_inherited = LiteLLMGateway(
        settings=inherited,
        session_factory=_DummyAsyncSession,  # type: ignore[arg-type]
    )
    assert gw_inherited.resolve_model("fast") == "gemini/gemini-2.5-flash"
    assert gw_inherited.resolve_model("strong") == "gemini/gemini-2.5-pro"
    assert gw_inherited.resolve_model("critic") == "gemini/gemini-2.5-pro"
    assert gw_inherited.resolve_model("vision") == "gemini/gemini-2.5-flash"

    explicit = Settings(
        app_env="test",
        llm_model_fast="openai/gpt-4o-mini",
        llm_model_strong="anthropic/claude-sonnet-4-20250514",
        llm_model_critic="openai/gpt-4o",
        llm_model_vision="gemini/gemini-2.5-flash",
    )
    gw_explicit = LiteLLMGateway(
        settings=explicit,
        session_factory=_DummyAsyncSession,  # type: ignore[arg-type]
    )
    assert gw_explicit.resolve_model("critic") == "openai/gpt-4o"
    assert gw_explicit.resolve_model("vision") == "gemini/gemini-2.5-flash"


async def test_litellm_gateway_cache_hit_and_non_cacheable_strong_tier() -> None:
    calls = 0

    async def _mock_completion(**kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return _make_litellm_resp(
            '```json\n{"title": "Direito Constitucional", "score": 9}\n```',
            model=kwargs["model"],
        )

    budget = _FakeBudgetGuard()
    cache = _FakeCacheRepo()
    gw = LiteLLMGateway(
        settings=Settings(app_env="test", llm_cache_enabled=True),
        session_factory=_DummyAsyncSession,  # type: ignore[arg-type]
        budget_guard=budget,  # type: ignore[arg-type]
        cache_repository=cache,  # type: ignore[arg-type]
        completion_fn=_mock_completion,
        cost_fn=lambda **_kw: 0.0125,
    )
    ctx = UsageContext(
        owner_id=uuid4(),
        exam_id=uuid4(),
        job_id=uuid4(),
        agent_role="syllabus_extractor",
        prompt_version="v1",
    )
    req = StructuredLLMRequest[_SampleOutput](
        tier="fast",
        system_prompt="Extract JSON.",
        user_prompt="Input text",
        max_tokens=500,
        cache_key_seed="doc-sha256-page-1",
    )

    first = await gw.complete_structured(req, _SampleOutput, context=ctx)
    assert first.cached is False
    assert first.data.title == "Direito Constitucional"
    assert first.estimated_cost_usd == Decimal("0.012500")
    assert calls == 1

    # Second call with same seed must hit cache and record $0 cost without invoking provider.
    second = await gw.complete_structured(req, _SampleOutput, context=ctx)
    assert second.cached is True
    assert second.data == first.data
    assert second.estimated_cost_usd == ZERO_USD
    assert calls == 1
    assert budget.recorded_entries[-1]["cached"] is True
    assert budget.recorded_entries[-1]["estimated_cost_usd"] == ZERO_USD

    # Strong tier must NEVER use cache even when cache_key_seed is supplied.
    strong_req = StructuredLLMRequest[_SampleOutput](
        tier="strong",
        system_prompt="Generate.",
        user_prompt="Topic 1",
        max_tokens=500,
        cache_key_seed="same-seed",
    )
    await gw.complete_structured(strong_req, _SampleOutput, context=ctx)
    await gw.complete_structured(strong_req, _SampleOutput, context=ctx)
    assert calls == 3


async def test_litellm_gateway_json_repair_retry_and_429_backoff() -> None:
    attempts = 0

    async def _flaky_and_repairable(**kwargs: Any) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _Transient429Error("HTTP 429 rate limited")
        if attempts == 2:
            # First real output fails Pydantic validation (score > 10)
            return _make_litellm_resp('{"title": "Bad", "score": 99}', model=kwargs["model"])
        # Repair pass succeeds
        return _make_litellm_resp('{"title": "Repaired", "score": 8}', model=kwargs["model"])

    budget = _FakeBudgetGuard()
    gw = LiteLLMGateway(
        settings=Settings(app_env="test", llm_max_retries=2),
        session_factory=_DummyAsyncSession,  # type: ignore[arg-type]
        budget_guard=budget,  # type: ignore[arg-type]
        cache_repository=_FakeCacheRepo(),  # type: ignore[arg-type]
        completion_fn=_flaky_and_repairable,
        cost_fn=lambda **_kw: 0.005,
        retry_base_delay_seconds=0.01,
        retry_jitter_max_seconds=0.0,
    )
    ctx = UsageContext(
        owner_id=uuid4(),
        exam_id=None,
        job_id=uuid4(),
        agent_role="question_generator",
        prompt_version="v1",
    )
    req = StructuredLLMRequest[_SampleOutput](
        tier="strong",
        system_prompt="Sys",
        user_prompt="User",
        max_tokens=300,
    )

    resp = await gw.complete_structured(req, _SampleOutput, context=ctx)
    assert resp.data == _SampleOutput(title="Repaired", score=8)
    assert attempts == 3
    # Both initial malformed attempt and repair attempt costs must be summed.
    assert resp.estimated_cost_usd == Decimal("0.010000")
    assert resp.prompt_tokens == 240
    assert resp.completion_tokens == 90


async def test_litellm_gateway_records_cost_even_when_repair_fails_and_blocks_over_budget() -> None:
    provider_calls = 0

    async def _always_invalid(**kwargs: Any) -> dict[str, Any]:
        nonlocal provider_calls
        provider_calls += 1
        return _make_litellm_resp("not-json-at-all", model=kwargs["model"])

    budget = _FakeBudgetGuard(daily_cap=Decimal("5.00"), job_cap=Decimal("0.02"))
    gw = LiteLLMGateway(
        settings=Settings(app_env="test", llm_max_retries=0),
        session_factory=_DummyAsyncSession,  # type: ignore[arg-type]
        budget_guard=budget,  # type: ignore[arg-type]
        cache_repository=_FakeCacheRepo(),  # type: ignore[arg-type]
        completion_fn=_always_invalid,
        cost_fn=lambda **_kw: 0.01,
    )
    ctx = UsageContext(
        owner_id=uuid4(),
        exam_id=None,
        job_id=uuid4(),
        agent_role="question_generator",
        prompt_version="v1",
    )
    req = StructuredLLMRequest[_SampleOutput](
        tier="strong",
        system_prompt="Sys",
        user_prompt="User",
        max_tokens=300,
    )

    with pytest.raises((ValidationError, ValueError)):
        await gw.complete_structured(req, _SampleOutput, context=ctx)

    # 2 provider calls (initial + 1 repair) spent $0.02 -> hits job_cap ($0.02).
    assert provider_calls == 2
    assert len(budget.recorded_entries) == 1
    assert budget.recorded_entries[0]["estimated_cost_usd"] == Decimal("0.020000")

    # Next call must be blocked BEFORE calling the provider.
    with pytest.raises(BudgetExceededError):
        await gw.complete_structured(req, _SampleOutput, context=ctx)
    assert provider_calls == 2

    status = await gw.check_budget(ctx.owner_id, ctx.job_id)
    assert status.allowed is False
    assert status.job_spent_usd == Decimal("0.020000")


async def test_litellm_gateway_vision_extraction_and_unknown_cost_fallback() -> None:
    calls = 0

    async def _vision_mock(**kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        user_content = kwargs["messages"][0]["content"]
        assert user_content[1]["image_url"]["url"].startswith("data:image/png;base64,")
        return _make_litellm_resp("# Page 1\n$$E = mc^2$$", model=kwargs["model"])

    def _failing_cost(**_kw: Any) -> float:
        raise KeyError("unknown custom model")

    budget = _FakeBudgetGuard()
    cache = _FakeCacheRepo()
    gw = LiteLLMGateway(
        settings=Settings(app_env="test", llm_cache_enabled=True),
        session_factory=_DummyAsyncSession,  # type: ignore[arg-type]
        budget_guard=budget,  # type: ignore[arg-type]
        cache_repository=cache,  # type: ignore[arg-type]
        completion_fn=_vision_mock,
        cost_fn=_failing_cost,
    )
    ctx = UsageContext(
        owner_id=uuid4(),
        exam_id=uuid4(),
        job_id=uuid4(),
        agent_role="vlm_parser",
        prompt_version="v1",
    )

    first = await gw.extract_from_image(
        b"\x89PNG\r\n\x1a\nfake",
        "Extract Markdown",
        cache_key_seed="png-sha-1",
        context=ctx,
    )
    assert first.cached is False
    assert "$$E = mc^2$$" in first.text
    assert first.estimated_cost_usd == ZERO_USD
    assert calls == 1

    second = await gw.extract_from_image(
        b"\x89PNG\r\n\x1a\nfake",
        "Extract Markdown",
        cache_key_seed="png-sha-1",
        context=ctx,
    )
    assert second.cached is True
    assert second.text == first.text
    assert calls == 1


async def test_fake_llm_gateway_queue_cache_and_fault_injection() -> None:
    fake = FakeLLMGateway(daily_cap_usd=Decimal("0.02"), job_cap_usd=Decimal("0.01"))
    owner_id = uuid4()
    job_id = uuid4()
    ctx = UsageContext(
        owner_id=owner_id,
        exam_id=None,
        job_id=job_id,
        agent_role="syllabus_extractor",
        prompt_version="v1",
    )

    fake.enqueue_structured(_SampleOutput(title="Topico A", score=7))
    req = StructuredLLMRequest[_SampleOutput](
        tier="fast",
        system_prompt="Sys",
        user_prompt="User",
        max_tokens=200,
        cache_key_seed="seed-1",
    )
    r1 = await fake.complete_structured(req, _SampleOutput, context=ctx)
    assert r1.data.title == "Topico A"
    assert r1.cached is False

    # Same seed hits FakeLLMGateway cache without popping queue or adding spend.
    r2 = await fake.complete_structured(req, _SampleOutput, context=ctx)
    assert r2.cached is True
    assert r2.data == r1.data

    # Inject a transient 429 error via vision queue
    fake.enqueue_text(_Transient429Error("429"))
    with pytest.raises(_Transient429Error):
        await fake.extract_from_image(b"png", "Extract", cache_key_seed=None, context=ctx)

    # Spend is now 2 * $0.005 = $0.01 == job_cap ($0.01) -> next call raises BudgetExceededError
    status = await fake.check_budget(owner_id, job_id)
    assert status.allowed is False
    fake.enqueue_text("Should not execute")
    with pytest.raises(BudgetExceededError):
        await fake.extract_from_image(b"png", "Extract", cache_key_seed=None, context=ctx)
