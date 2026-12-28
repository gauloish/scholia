from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from scholia.core.config import Settings
from scholia.db.base import JobStatus, JobType, TraceStatus, utc_now
from scholia.db.models.operations import AgentExecutionTrace, Job
from scholia.db.session import create_session_factory
from scholia.main import create_app
from scholia.modules.jobs.broker import JobEventBroker
from scholia.modules.jobs.errors import JobExecutionError
from scholia.modules.jobs.repository import JobRepository
from scholia.modules.jobs.runner import JobContext, JobWorker


async def _cleanup_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    job_ids: list[UUID],
) -> None:
    if not job_ids:
        return
    async with session_factory() as session:
        await session.execute(delete(Job).where(Job.id.in_(job_ids)))
        await session.commit()


@pytest.mark.integration
async def test_skip_locked_concurrent_claims_do_not_duplicate(pg_engine: AsyncEngine) -> None:
    session_factory = create_session_factory(pg_engine)
    repo = JobRepository()
    owner_id = uuid4()
    created_ids: list[UUID] = []

    try:
        async with session_factory() as session:
            job_1 = await repo.create_job(
                session,
                owner_id=owner_id,
                job_type=JobType.GENERATE_SIMULATION,
                priority=10,
            )
            job_2 = await repo.create_job(
                session,
                owner_id=owner_id,
                job_type=JobType.GENERATE_SIMULATION,
                priority=5,
            )
            await session.commit()
            created_ids.extend([job_1.id, job_2.id])

        async def _claim_in_tx(worker_id: str, hold_seconds: float) -> UUID | None:
            async with session_factory() as session:
                claimed = await repo.claim_next_job(
                    session,
                    worker_id=worker_id,
                    allow_ingestion=True,
                )
                await asyncio.sleep(hold_seconds)
                await session.commit()
                return claimed.id if claimed is not None else None

        claimed_a, claimed_b = await asyncio.gather(
            _claim_in_tx("worker-a", 0.15),
            _claim_in_tx("worker-b", 0.05),
        )
        assert claimed_a is not None
        assert claimed_b is not None
        assert {claimed_a, claimed_b} == {job_1.id, job_2.id}

        # No third claimable job remains.
        claimed_c = await _claim_in_tx("worker-c", 0.0)
        assert claimed_c is None
    finally:
        await _cleanup_jobs(session_factory, created_ids)


@pytest.mark.integration
async def test_ingestion_semaphore_serializes_ingestion_while_allowing_parallel_non_ingestion(
    pg_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(pg_engine)
    repo = JobRepository()
    owner_id = uuid4()
    created_ids: list[UUID] = []

    first_ingest_started = asyncio.Event()
    release_first_ingest = asyncio.Event()
    simulation_started_while_ingest_running = False
    concurrent_ingest_count = 0
    max_concurrent_ingest = 0

    async def _ingest_handler(_ctx: JobContext) -> dict[str, Any]:
        nonlocal concurrent_ingest_count, max_concurrent_ingest
        concurrent_ingest_count += 1
        max_concurrent_ingest = max(max_concurrent_ingest, concurrent_ingest_count)
        if not first_ingest_started.is_set():
            first_ingest_started.set()
            await asyncio.wait_for(release_first_ingest.wait(), timeout=5.0)
        else:
            await asyncio.sleep(0.05)
        concurrent_ingest_count -= 1
        return {"ingested": True}

    async def _sim_handler(_ctx: JobContext) -> dict[str, Any]:
        nonlocal simulation_started_while_ingest_running
        if first_ingest_started.is_set() and not release_first_ingest.is_set():
            simulation_started_while_ingest_running = True
        release_first_ingest.set()
        return {"generated": True}

    settings = Settings(
        app_env="test",
        worker_max_concurrent_jobs=2,
        worker_max_concurrent_ingestion_jobs=1,
    )
    worker = JobWorker(
        settings=settings,
        session_factory=session_factory,
        handlers={
            JobType.INGEST_BIBLIOGRAPHY: _ingest_handler,
            JobType.GENERATE_SIMULATION: _sim_handler,
        },
        heartbeat_interval_seconds=0.2,
    )

    try:
        async with session_factory() as session:
            ing_1 = await repo.create_job(
                session,
                owner_id=owner_id,
                job_type=JobType.INGEST_BIBLIOGRAPHY,
                priority=10,
            )
            ing_2 = await repo.create_job(
                session,
                owner_id=owner_id,
                job_type=JobType.INGEST_BIBLIOGRAPHY,
                priority=9,
            )
            sim_1 = await repo.create_job(
                session,
                owner_id=owner_id,
                job_type=JobType.GENERATE_SIMULATION,
                priority=1,
            )
            await session.commit()
            created_ids.extend([ing_1.id, ing_2.id, sim_1.id])

        # First poll claims ing_1 (occupies ingestion slot 1/1 and global slot 1/2).
        assert await worker.poll_once() is True
        await asyncio.wait_for(first_ingest_started.wait(), timeout=5.0)

        # Second poll must skip ing_2 (ingestion slot busy) and claim sim_1 in parallel.
        assert await worker.poll_once() is True
        await worker.wait_for_active_jobs()

        # Third poll now claims ing_2 after ing_1 freed the ingestion semaphore.
        assert await worker.poll_once() is True
        await worker.wait_for_active_jobs()

        assert max_concurrent_ingest == 1
        assert simulation_started_while_ingest_running is True

        async with session_factory() as session:
            rows = list((await session.scalars(select(Job).where(Job.id.in_(created_ids)))).all())
            assert len(rows) == 3
            assert all(row.status == JobStatus.READY.value for row in rows)
    finally:
        await _cleanup_jobs(session_factory, created_ids)


@pytest.mark.integration
async def test_stale_heartbeat_recovery_requeues_or_marks_worker_timeout(
    pg_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(pg_engine)
    repo = JobRepository()
    owner_id = uuid4()
    created_ids: list[UUID] = []

    try:
        expired_ts = utc_now() - timedelta(seconds=900)
        async with session_factory() as session:
            requeue_job = Job(
                owner_id=owner_id,
                job_type=JobType.GENERATE_SIMULATION.value,
                status=JobStatus.PROCESSING.value,
                attempts=1,
                max_attempts=3,
                locked_by="dead-worker-1",
                locked_at=expired_ts,
                heartbeat_at=expired_ts,
            )
            timeout_job = Job(
                owner_id=owner_id,
                job_type=JobType.GENERATE_SIMULATION.value,
                status=JobStatus.PROCESSING.value,
                attempts=3,
                max_attempts=3,
                locked_by="dead-worker-2",
                locked_at=expired_ts,
                heartbeat_at=expired_ts,
            )
            session.add_all([requeue_job, timeout_job])
            await session.commit()
            created_ids.extend([requeue_job.id, timeout_job.id])

        async with session_factory() as session:
            recovered = await repo.recover_stale_jobs(session, lock_timeout_seconds=600)
            await session.commit()
            recovered_ids = {job.id for job in recovered}
            assert {requeue_job.id, timeout_job.id}.issubset(recovered_ids)

        async with session_factory() as session:
            refreshed_requeue = await session.get(Job, requeue_job.id)
            refreshed_timeout = await session.get(Job, timeout_job.id)
            assert refreshed_requeue is not None
            assert refreshed_timeout is not None

            assert refreshed_requeue.status == JobStatus.PENDING.value
            assert refreshed_requeue.locked_by is None
            assert refreshed_requeue.stage_code == "requeued"

            assert refreshed_timeout.status == JobStatus.FAILED.value
            assert refreshed_timeout.error_code == "worker_timeout"
            assert refreshed_timeout.completed_at is not None
    finally:
        await _cleanup_jobs(session_factory, created_ids)


@pytest.mark.integration
async def test_retry_backoff_on_transient_failure_and_no_retry_on_fatal_error(
    pg_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(pg_engine)
    repo = JobRepository()
    owner_id = uuid4()
    created_ids: list[UUID] = []
    transient_calls = 0

    async def _transient_then_ok(_ctx: JobContext) -> dict[str, Any]:
        nonlocal transient_calls
        transient_calls += 1
        if transient_calls == 1:
            raise JobExecutionError("llm_rate_limit", "HTTP 429 rate limited", retryable=True)
        return {"attempt": transient_calls}

    async def _fatal_budget(_ctx: JobContext) -> dict[str, Any]:
        raise JobExecutionError("budget_exceeded", "Daily spend cap reached")

    worker = JobWorker(
        settings=Settings(app_env="test"),
        session_factory=session_factory,
        handlers={
            JobType.REINDEX_EMBEDDINGS: _transient_then_ok,
            JobType.GENERATE_SIMULATION: _fatal_budget,
        },
        retry_backoff_override_seconds=0.05,
    )

    try:
        async with session_factory() as session:
            transient_job = await repo.create_job(
                session,
                owner_id=owner_id,
                job_type=JobType.REINDEX_EMBEDDINGS,
                max_attempts=3,
            )
            fatal_job = await repo.create_job(
                session,
                owner_id=owner_id,
                job_type=JobType.GENERATE_SIMULATION,
                max_attempts=3,
            )
            await session.commit()
            created_ids.extend([transient_job.id, fatal_job.id])

        # Attempt 1 for both jobs
        assert await worker.poll_once() is True
        assert await worker.poll_once() is True
        await worker.wait_for_active_jobs()

        async with session_factory() as session:
            t_row = await session.get(Job, transient_job.id)
            f_row = await session.get(Job, fatal_job.id)
            assert t_row is not None and f_row is not None
            assert t_row.status == JobStatus.PENDING.value
            assert t_row.attempts == 1
            assert t_row.error_code == "llm_rate_limit"

            assert f_row.status == JobStatus.FAILED.value
            assert f_row.attempts == 1
            assert f_row.error_code == "budget_exceeded"
            assert f_row.completed_at is not None

        # Wait past short backoff override and verify attempt 2 succeeds
        await asyncio.sleep(0.1)
        assert await worker.poll_once() is True
        await worker.wait_for_active_jobs()

        async with session_factory() as session:
            t_done = await session.get(Job, transient_job.id)
            assert t_done is not None
            assert t_done.status == JobStatus.READY.value
            assert t_done.attempts == 2
            assert t_done.result_json == {"attempt": 2}
    finally:
        await _cleanup_jobs(session_factory, created_ids)


@pytest.mark.integration
async def test_cooperative_cancellation_and_realtime_sse_via_listen_notify(
    pg_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(pg_engine)
    db_url = str(pg_engine.url.render_as_string(hide_password=False))
    owner_id = uuid4()
    other_owner_id = uuid4()
    created_ids: list[UUID] = []

    settings = Settings(
        app_env="test",
        database_url=db_url,
        default_local_user_id=owner_id,
        sse_keepalive_seconds=5,
    )
    app = create_app(settings, enable_db=True)

    cancel_started = asyncio.Event()
    proceed_cancel_check = asyncio.Event()

    async def _cancellable_handler(ctx: JobContext) -> dict[str, Any]:
        cancel_started.set()
        await asyncio.wait_for(proceed_cancel_check.wait(), timeout=5.0)
        await ctx.check_cancelled()
        return {"should_not_finish": True}

    async def _progressive_handler(ctx: JobContext) -> dict[str, Any]:
        await ctx.report_progress(
            current=1,
            total=2,
            stage_code="parsing_pdf",
            stage_message="Extraindo página 1 de 2",
        )
        await asyncio.sleep(0.05)
        await ctx.report_progress(
            current=2,
            total=2,
            stage_code="indexing",
            stage_message="Indexando chunks",
        )
        return {"chunks_indexed": 12}

    worker = JobWorker(
        settings=settings,
        session_factory=session_factory,
        handlers={
            JobType.INGEST_SYLLABUS: _cancellable_handler,
            JobType.INGEST_BIBLIOGRAPHY: _progressive_handler,
        },
        heartbeat_interval_seconds=0.2,
    )
    repo = JobRepository()

    try:
        async with app.router.lifespan_context(app):
            broker: JobEventBroker = app.state.job_event_broker
            await asyncio.wait_for(broker.wait_until_listening(), timeout=5.0)

            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                async with session_factory() as session:
                    sse_job = await repo.create_job(
                        session,
                        owner_id=owner_id,
                        job_type=JobType.INGEST_BIBLIOGRAPHY,
                    )
                    cancel_job = await repo.create_job(
                        session,
                        owner_id=owner_id,
                        job_type=JobType.INGEST_SYLLABUS,
                    )
                    other_owner_job = await repo.create_job(
                        session,
                        owner_id=other_owner_id,
                        job_type=JobType.GENERATE_SIMULATION,
                    )
                    session.add(
                        AgentExecutionTrace(
                            owner_id=owner_id,
                            job_id=sse_job.id,
                            trace_id=uuid4(),
                            step_index=0,
                            agent_role="syllabus_extractor",
                            prompt_version="v1",
                            model="gemini/gemini-2.5-flash",
                            latency_ms=150,
                            status=TraceStatus.SUCCESS.value,
                        )
                    )
                    await session.commit()
                    created_ids.extend([sse_job.id, cancel_job.id, other_owner_job.id])

                # Owner isolation: other owner's job must return 404 across REST and SSE
                assert (await client.get(f"/api/v1/jobs/{other_owner_job.id}")).status_code == 404
                assert (
                    await client.get(f"/api/v1/jobs/{other_owner_job.id}/traces")
                ).status_code == 404
                assert (
                    await client.get(f"/api/v1/jobs/{other_owner_job.id}/events")
                ).status_code == 404

                # Traces endpoint returns ordered trace for owner's job
                traces_res = await client.get(f"/api/v1/jobs/{sse_job.id}/traces")
                assert traces_res.status_code == 200
                assert len(traces_res.json()) == 1
                assert traces_res.json()[0]["agent_role"] == "syllabus_extractor"

                # Live SSE stream backed by real PostgreSQL LISTEN/NOTIFY
                async def _drive_sse_job() -> None:
                    await asyncio.sleep(0.1)
                    assert await worker.poll_once() is True
                    await worker.wait_for_active_jobs()

                driver_task = asyncio.create_task(_drive_sse_job())
                sse_res = await client.get(f"/api/v1/jobs/{sse_job.id}/events")
                await driver_task

                assert sse_res.status_code == 200
                assert "event: snapshot\n" in sse_res.text
                assert "event: progress\n" in sse_res.text
                assert "event: ready\n" in sse_res.text
                assert "Extraindo página 1 de 2" in sse_res.text

                # Cooperative cancellation of running job via REST POST /cancel
                assert await worker.poll_once() is True
                await asyncio.wait_for(cancel_started.wait(), timeout=5.0)

                cancel_res = await client.post(f"/api/v1/jobs/{cancel_job.id}/cancel")
                assert cancel_res.status_code == 202
                assert cancel_res.json()["cancel_requested"] is True

                proceed_cancel_check.set()
                await worker.wait_for_active_jobs()

                final_res = await client.get(f"/api/v1/jobs/{cancel_job.id}")
                assert final_res.status_code == 200
                assert final_res.json()["status"] == "cancelled"
    finally:
        await _cleanup_jobs(session_factory, created_ids)
