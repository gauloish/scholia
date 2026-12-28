from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.budget import ZERO_USD
from scholia.ai.llm.cache import compute_cache_key
from scholia.ai.llm.litellm_gateway import LiteLLMGateway
from scholia.ai.llm.protocol import StructuredLLMRequest
from scholia.ai.llm.traces import AgentTraceRecord, AgentTraceRepository
from scholia.core.config import Settings
from scholia.core.errors import BudgetExceededError
from scholia.db.base import JobType, TraceStatus, utc_now
from scholia.db.models.operations import (
    AgentExecutionTrace,
    Job,
    LLMResponseCache,
    LLMUsageLog,
)
from scholia.db.session import create_session_factory
from scholia.modules.jobs.repository import JobRepository
from scholia.modules.jobs.runner import JobWorker


class _ExtractedTopic(BaseModel):
    code: str
    title: str


async def _cleanup_ops(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    owner_ids: list[UUID],
    cache_keys: list[str],
) -> None:
    async with session_factory() as session:
        if owner_ids:
            await session.execute(delete(LLMUsageLog).where(LLMUsageLog.owner_id.in_(owner_ids)))
            await session.execute(delete(Job).where(Job.owner_id.in_(owner_ids)))
        if cache_keys:
            await session.execute(
                delete(LLMResponseCache).where(LLMResponseCache.cache_key.in_(cache_keys))
            )
        await session.commit()


@pytest.mark.integration
async def test_litellm_gateway_postgres_cache_ledger_and_budget_caps(
    pg_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(pg_engine)
    owner_id = uuid4()
    job_repo = JobRepository()
    cache_keys: list[str] = []
    provider_calls = 0

    async def _mock_completion(**kwargs: Any) -> dict[str, Any]:
        nonlocal provider_calls
        provider_calls += 1
        return {
            "model": kwargs["model"],
            "choices": [{"message": {"content": '{"code": "1.1", "title": "Principios"}'}}],
            "usage": {"prompt_tokens": 200, "completion_tokens": 50},
        }

    settings = Settings(
        app_env="test",
        llm_model_fast="gemini/gemini-2.5-flash",
        llm_model_strong="gemini/gemini-2.5-pro",
        llm_cache_enabled=True,
        max_cost_usd_per_job=Decimal("0.05"),
        max_daily_cost_usd=Decimal("0.08"),
    )
    gw = LiteLLMGateway(
        settings=settings,
        session_factory=session_factory,
        completion_fn=_mock_completion,
        cost_fn=lambda **_kw: 0.05,
    )

    try:
        async with session_factory() as session:
            job_1 = await job_repo.create_job(
                session,
                owner_id=owner_id,
                job_type=JobType.INGEST_SYLLABUS,
            )
            job_2 = await job_repo.create_job(
                session,
                owner_id=owner_id,
                job_type=JobType.GENERATE_SIMULATION,
            )
            # Yesterday's spend must NOT count against today's UTC daily cap
            session.add(
                LLMUsageLog(
                    owner_id=owner_id,
                    exam_id=None,
                    job_id=None,
                    agent_role="old_run",
                    model="gemini/gemini-2.5-pro",
                    tier="strong",
                    prompt_tokens=100,
                    completion_tokens=50,
                    estimated_cost_usd=Decimal("4.990000"),
                    latency_ms=100,
                    cached=False,
                    created_at=utc_now() - timedelta(days=2),
                )
            )
            await session.commit()

        seed = f"seed-{uuid4()}"
        cache_keys.append(
            compute_cache_key(
                model="gemini/gemini-2.5-flash",
                prompt_version="v1",
                cache_key_seed=seed,
            )
        )

        ctx_1 = UsageContext(
            owner_id=owner_id,
            exam_id=None,
            job_id=job_1.id,
            agent_role="syllabus_extractor",
            prompt_version="v1",
        )
        req_fast = StructuredLLMRequest[_ExtractedTopic](
            tier="fast",
            system_prompt="Extract topic.",
            user_prompt="1.1 Principios",
            max_tokens=200,
            cache_key_seed=seed,
        )

        # 1. First call misses cache, persists cache row + $0.05 ledger entry (hits job_1 cap!)
        r1 = await gw.complete_structured(req_fast, _ExtractedTopic, context=ctx_1)
        assert r1.cached is False
        assert r1.data == _ExtractedTopic(code="1.1", title="Principios")
        assert provider_calls == 1

        # 2. Second identical call hits PostgreSQL llm_response_cache -> $0 cost, 0 provider calls
        r2 = await gw.complete_structured(req_fast, _ExtractedTopic, context=ctx_1)
        assert r2.cached is True
        assert r2.estimated_cost_usd == ZERO_USD
        assert provider_calls == 1

        # 3. Uncached call on job_1 is blocked by MAX_COST_USD_PER_JOB ($0.05)
        req_uncached = StructuredLLMRequest[_ExtractedTopic](
            tier="strong",
            system_prompt="Generate.",
            user_prompt="New prompt",
            max_tokens=200,
        )
        with pytest.raises(BudgetExceededError) as job_exc:
            await gw.complete_structured(req_uncached, _ExtractedTopic, context=ctx_1)
        assert job_exc.value.error_code == "budget_exceeded"
        assert provider_calls == 1

        # 4. Call on job_2 succeeds ($0.05 -> daily total $0.10 >= $0.08 daily cap)
        ctx_2 = UsageContext(
            owner_id=owner_id,
            exam_id=None,
            job_id=job_2.id,
            agent_role="question_generator",
            prompt_version="v1",
        )
        r3 = await gw.complete_structured(req_uncached, _ExtractedTopic, context=ctx_2)
        assert r3.cached is False
        assert provider_calls == 2

        # 5. Next call on a fresh job is blocked by MAX_DAILY_COST_USD ($0.08)
        budget_status = await gw.check_budget(owner_id)
        assert budget_status.allowed is False
        assert budget_status.daily_spent_usd == Decimal("0.100000")
        with pytest.raises(BudgetExceededError):
            await gw.complete_structured(
                req_uncached,
                _ExtractedTopic,
                context=UsageContext(
                    owner_id=owner_id,
                    exam_id=None,
                    job_id=None,
                    agent_role="question_generator",
                    prompt_version="v1",
                ),
            )
        assert provider_calls == 2
    finally:
        await _cleanup_ops(session_factory, owner_ids=[owner_id], cache_keys=cache_keys)


@pytest.mark.integration
async def test_agent_trace_persistence_and_retention_pruning(pg_engine: AsyncEngine) -> None:
    session_factory = create_session_factory(pg_engine)
    owner_id = uuid4()
    job_repo = JobRepository()
    trace_repo = AgentTraceRepository()

    try:
        async with session_factory() as session:
            job = await job_repo.create_job(
                session,
                owner_id=owner_id,
                job_type=JobType.GENERATE_SIMULATION,
            )
            trace_id = uuid4()

            # 1. Expired trace (45 days old) with raw_prompt_messages -> must be pruned
            old_trace = await trace_repo.record_trace(
                session,
                record=AgentTraceRecord(
                    owner_id=owner_id,
                    exam_id=None,
                    job_id=job.id,
                    trace_id=trace_id,
                    step_index=0,
                    agent_role="question_generator",
                    prompt_version="v1",
                    model="gemini/gemini-2.5-pro",
                    latency_ms=820,
                    status=TraceStatus.SUCCESS,
                    retrieved_chunks_json=[{"chunk_id": str(uuid4()), "rrf_score": 0.031}],
                    raw_prompt_messages=[{"role": "user", "content": "Old full prompt"}],
                    structured_output_json={"stem": "Questao antiga"},
                ),
                store_full_prompts=True,
            )
            old_trace.created_at = utc_now() - timedelta(days=45)

            # 2. Recent trace with store_full_prompts=True -> raw_prompt_messages preserved
            recent_trace = await trace_repo.record_trace(
                session,
                record=AgentTraceRecord(
                    owner_id=owner_id,
                    exam_id=None,
                    job_id=job.id,
                    trace_id=trace_id,
                    step_index=1,
                    agent_role="question_critic",
                    prompt_version="v1",
                    model="gemini/gemini-2.5-pro",
                    latency_ms=410,
                    status=TraceStatus.SUCCESS,
                    raw_prompt_messages=[{"role": "user", "content": "Recent prompt"}],
                    critic_verdict_json={"approved": True},
                ),
                store_full_prompts=True,
            )

            # 3. Trace recorded with store_full_prompts=False -> raw_prompt_messages stored as NULL
            stripped_trace = await trace_repo.record_trace(
                session,
                record=AgentTraceRecord(
                    owner_id=owner_id,
                    exam_id=None,
                    job_id=job.id,
                    trace_id=trace_id,
                    step_index=2,
                    agent_role="question_critic",
                    prompt_version="v1",
                    model="gemini/gemini-2.5-pro",
                    latency_ms=300,
                    status=TraceStatus.REJECTED,
                    raw_prompt_messages=[{"role": "user", "content": "Should not be stored"}],
                ),
                store_full_prompts=False,
            )
            await session.commit()
            old_id, recent_id, stripped_id = old_trace.id, recent_trace.id, stripped_trace.id

        worker = JobWorker(
            settings=Settings(app_env="test", trace_retention_days=30),
            session_factory=session_factory,
            trace_repository=trace_repo,
        )
        pruned_count = await worker.prune_expired_traces_once()
        assert pruned_count >= 1

        async with session_factory() as session:
            rows = {
                row.id: row
                for row in (
                    await session.scalars(
                        select(AgentExecutionTrace).where(
                            AgentExecutionTrace.id.in_([old_id, recent_id, stripped_id])
                        )
                    )
                ).all()
            }
            assert rows[old_id].raw_prompt_messages is None
            # Statistical & audit metadata remains intact after raw prompt pruning
            assert rows[old_id].structured_output_json == {"stem": "Questao antiga"}
            assert len(rows[old_id].retrieved_chunks_json) == 1

            assert rows[recent_id].raw_prompt_messages == [
                {"role": "user", "content": "Recent prompt"}
            ]
            assert rows[stripped_id].raw_prompt_messages is None
    finally:
        await _cleanup_ops(session_factory, owner_ids=[owner_id], cache_keys=[])
