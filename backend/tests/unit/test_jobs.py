from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.config import Settings
from scholia.core.dependencies import get_job_service
from scholia.core.errors import (
    BudgetExceededError,
    InvalidStateTransitionError,
    ResourceNotFoundError,
)
from scholia.core.schemas import PaginatedResponse
from scholia.db.base import JobStatus, JobType, TraceStatus, utc_now
from scholia.db.models.operations import Job
from scholia.db.session import get_db_session
from scholia.main import create_app
from scholia.modules.jobs.broker import (
    JobEventBroker,
    format_sse_event,
    sse_event_name_for_status,
    to_psycopg_dsn,
)
from scholia.modules.jobs.errors import (
    NON_RETRYABLE_ERROR_CODES,
    JobCancelledError,
    JobExecutionError,
    is_retryable_error_code,
)
from scholia.modules.jobs.repository import compute_retry_backoff_seconds
from scholia.modules.jobs.runner import JobContext, JobWorker, is_ingestion_job_type
from scholia.modules.jobs.schemas import (
    AgentExecutionTraceRead,
    JobEventPayload,
    JobRead,
)
from scholia.modules.jobs.service import JobService
from scholia.worker import build_default_handlers


def _make_job_read(
    *,
    job_id: UUID | None = None,
    exam_id: UUID | None = None,
    job_type: JobType = JobType.INGEST_BIBLIOGRAPHY,
    status: JobStatus = JobStatus.PENDING,
    progress_current: int = 0,
    progress_total: int = 0,
    cancel_requested: bool = False,
) -> JobRead:
    now: datetime = utc_now()
    return JobRead(
        id=job_id or uuid4(),
        exam_id=exam_id,
        job_type=job_type,
        status=status,
        priority=0,
        progress_current=progress_current,
        progress_total=progress_total,
        stage_code="queued",
        stage_message="Aguardando worker",
        payload_json={},
        result_json=None,
        error_code=None,
        error_message=None,
        attempts=0,
        max_attempts=3,
        next_run_at=now,
        locked_by=None,
        locked_at=None,
        heartbeat_at=None,
        cancel_requested=cancel_requested,
        completed_at=None,
        created_at=now,
        updated_at=now,
    )


def _make_event(
    *,
    job_id: UUID,
    owner_id: UUID,
    status: JobStatus = JobStatus.PROCESSING,
    progress_current: int = 1,
    progress_total: int = 4,
    stage_code: str | None = "parsing_pdf",
    stage_message: str | None = "Page 1 of 4",
    error_code: str | None = None,
) -> JobEventPayload:
    return JobEventPayload(
        job_id=job_id,
        owner_id=owner_id,
        exam_id=None,
        job_type=JobType.INGEST_BIBLIOGRAPHY,
        status=status,
        progress_current=progress_current,
        progress_total=progress_total,
        stage_code=stage_code,
        stage_message=stage_message,
        error_code=error_code,
    )


def test_paginated_response_computes_total_pages() -> None:
    empty = PaginatedResponse[int].create(items=[], total=0, page=1, page_size=20)
    assert empty.total_pages == 0

    exact = PaginatedResponse[int].create(items=[1, 2], total=40, page=1, page_size=20)
    assert exact.total_pages == 2

    partial = PaginatedResponse[int].create(items=[1], total=41, page=3, page_size=20)
    assert partial.total_pages == 3


def test_to_psycopg_dsn_strips_sqlalchemy_driver_prefix() -> None:
    assert (
        to_psycopg_dsn("postgresql+psycopg://scholia:secret@localhost:5432/scholia_test")
        == "postgresql://scholia:secret@localhost:5432/scholia_test"
    )
    assert (
        to_psycopg_dsn("postgresql+psycopg_async://u:p@db/app?sslmode=disable")
        == "postgresql://u:p@db/app?sslmode=disable"
    )
    assert to_psycopg_dsn("postgresql://u:p@db/app") == "postgresql://u:p@db/app"


def test_retry_backoff_and_error_classification() -> None:
    assert compute_retry_backoff_seconds(1, jitter_seconds=0.0) == 10.0
    assert compute_retry_backoff_seconds(2, jitter_seconds=1.5) == 21.5
    assert compute_retry_backoff_seconds(3, jitter_seconds=0.0) == 40.0
    random_delay = compute_retry_backoff_seconds(1)
    assert 10.0 <= random_delay <= 12.0

    for code in NON_RETRYABLE_ERROR_CODES:
        assert is_retryable_error_code(code) is False
    assert is_retryable_error_code("llm_rate_limit") is True

    non_retry = JobExecutionError("budget_exceeded", "Daily cap hit")
    assert non_retry.retryable is False
    transient = JobExecutionError("llm_timeout", "Upstream timed out")
    assert transient.retryable is True
    overridden = JobExecutionError("llm_timeout", "Permanent config error", retryable=False)
    assert overridden.retryable is False


def test_ingestion_job_type_classification_and_sse_framing() -> None:
    assert is_ingestion_job_type(JobType.INGEST_SYLLABUS) is True
    assert is_ingestion_job_type(JobType.INGEST_BIBLIOGRAPHY) is True
    assert is_ingestion_job_type(JobType.INGEST_PAST_EXAM) is True
    assert is_ingestion_job_type(JobType.GENERATE_SIMULATION) is False
    assert is_ingestion_job_type(JobType.REINDEX_EMBEDDINGS) is False
    assert build_default_handlers() == {}

    assert sse_event_name_for_status(JobStatus.PENDING) == "progress"
    assert sse_event_name_for_status(JobStatus.PROCESSING) == "progress"
    assert sse_event_name_for_status(JobStatus.READY) == "ready"
    assert sse_event_name_for_status(JobStatus.FAILED) == "failed"
    assert sse_event_name_for_status(JobStatus.CANCELLED) == "cancelled"

    event = _make_event(job_id=uuid4(), owner_id=uuid4(), status=JobStatus.READY)
    assert event.is_terminal is True
    frame = format_sse_event("ready", event)
    assert frame.startswith("event: ready\ndata: ")
    assert frame.endswith("\n\n")


async def test_job_event_broker_fanout_isolation_and_backpressure() -> None:
    broker = JobEventBroker("postgresql+psycopg://u:p@localhost:5432/db", queue_maxsize=2)
    job_a = uuid4()
    job_b = uuid4()
    owner_id = uuid4()

    assert broker.publish(_make_event(job_id=job_a, owner_id=owner_id)) == 0
    assert broker.handle_raw_notification("not-valid-json") is False

    async with (
        broker.subscribe(job_a) as queue_a1,
        broker.subscribe(job_a) as queue_a2,
        broker.subscribe(job_b) as queue_b,
    ):
        ev1 = _make_event(job_id=job_a, owner_id=owner_id, progress_current=1)
        ev2 = _make_event(job_id=job_a, owner_id=owner_id, progress_current=2)
        ev3 = _make_event(job_id=job_a, owner_id=owner_id, progress_current=3)

        assert broker.handle_raw_notification(ev1.model_dump_json()) is True
        assert broker.publish(ev2) == 2
        # Queue capacity is 2; ev3 evicts oldest unread event (ev1) without blocking.
        assert broker.publish(ev3) == 2

        assert (await queue_a1.get()).progress_current == 2
        assert (await queue_a1.get()).progress_current == 3
        assert (await queue_a2.get()).progress_current == 2
        assert (await queue_a2.get()).progress_current == 3
        assert queue_b.empty()

    # Subscribers are pruned automatically upon context exit.
    assert broker.publish(_make_event(job_id=job_a, owner_id=owner_id)) == 0


class _StubJobService:
    def __init__(
        self,
        *,
        jobs: dict[UUID, JobRead],
        snapshots: dict[UUID, JobEventPayload],
        traces: dict[UUID, list[AgentExecutionTraceRead]],
        owner_id: UUID,
    ) -> None:
        self._jobs = jobs
        self._snapshots = snapshots
        self._traces = traces
        self._owner_id = owner_id

    async def list_jobs(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_id: UUID | None = None,
        status: JobStatus | None = None,
        job_type: JobType | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[JobRead]:
        if owner_id != self._owner_id:
            return PaginatedResponse.create(items=[], total=0, page=page, page_size=page_size)
        items = [
            job
            for job in self._jobs.values()
            if (exam_id is None or job.exam_id == exam_id)
            and (status is None or job.status == status)
            and (job_type is None or job.job_type == job_type)
        ]
        return PaginatedResponse.create(
            items=items,
            total=len(items),
            page=page,
            page_size=page_size,
        )

    async def get_job(self, _session: Any, *, owner_id: UUID, job_id: UUID) -> JobRead:
        if owner_id != self._owner_id or job_id not in self._jobs:
            raise ResourceNotFoundError(f"Job '{job_id}' was not found.")
        return self._jobs[job_id]

    async def cancel_job(self, _session: Any, *, owner_id: UUID, job_id: UUID) -> JobRead:
        if owner_id != self._owner_id or job_id not in self._jobs:
            raise ResourceNotFoundError(f"Job '{job_id}' was not found.")
        job = self._jobs[job_id]
        if job.status in {JobStatus.READY, JobStatus.FAILED, JobStatus.CANCELLED}:
            raise InvalidStateTransitionError("Job is already terminal.")
        updated = job.model_copy(update={"status": JobStatus.CANCELLED, "cancel_requested": True})
        self._jobs[job_id] = updated
        return updated

    async def list_job_traces(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        job_id: UUID,
    ) -> list[AgentExecutionTraceRead]:
        if owner_id != self._owner_id or job_id not in self._jobs:
            raise ResourceNotFoundError(f"Job '{job_id}' was not found.")
        return self._traces.get(job_id, [])

    async def get_job_snapshot(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        job_id: UUID,
    ) -> JobEventPayload:
        if owner_id != self._owner_id or job_id not in self._snapshots:
            raise ResourceNotFoundError(f"Job '{job_id}' was not found.")
        return self._snapshots[job_id]


async def _dummy_db_session() -> AsyncIterator[AsyncSession]:
    yield None  # type: ignore[misc]


async def test_jobs_rest_and_sse_endpoints_unit() -> None:
    settings = Settings(app_env="test", sse_keepalive_seconds=5)
    owner_id = settings.default_local_user_id
    pending_job = _make_job_read(status=JobStatus.PENDING)
    ready_job = _make_job_read(status=JobStatus.READY)
    running_job = _make_job_read(status=JobStatus.PROCESSING)

    trace_read = AgentExecutionTraceRead(
        id=uuid4(),
        exam_id=None,
        job_id=ready_job.id,
        trace_id=uuid4(),
        step_index=0,
        agent_role="question_generator",
        prompt_version="v1",
        model="gemini/gemini-2.5-pro",
        retrieved_chunks_json=[{"chunk_id": str(uuid4()), "score": 0.91}],
        few_shot_question_ids=[],
        tool_calls_json=[],
        raw_prompt_messages=None,
        structured_output_json={"ok": True},
        critic_verdict_json={"approved": True},
        latency_ms=420,
        status=TraceStatus.SUCCESS,
        error_message=None,
        created_at=utc_now(),
    )

    stub_service = _StubJobService(
        jobs={
            pending_job.id: pending_job,
            ready_job.id: ready_job,
            running_job.id: running_job,
        },
        snapshots={
            ready_job.id: _make_event(
                job_id=ready_job.id,
                owner_id=owner_id,
                status=JobStatus.READY,
                progress_current=4,
                progress_total=4,
            ),
            running_job.id: _make_event(
                job_id=running_job.id,
                owner_id=owner_id,
                status=JobStatus.PROCESSING,
                progress_current=1,
                progress_total=4,
            ),
        },
        traces={ready_job.id: [trace_read]},
        owner_id=owner_id,
    )

    app: FastAPI = create_app(settings, enable_db=False)
    app.dependency_overrides[get_job_service] = lambda: stub_service
    app.dependency_overrides[get_db_session] = _dummy_db_session
    broker: JobEventBroker = app.state.job_event_broker

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. List jobs with filter
        res_list = await client.get("/api/v1/jobs", params={"status": "pending"})
        assert res_list.status_code == 200
        list_body = res_list.json()
        assert list_body["total"] == 1
        assert list_body["items"][0]["id"] == str(pending_job.id)

        # 2. Get single job & 404 RFC 9457
        res_get = await client.get(f"/api/v1/jobs/{ready_job.id}")
        assert res_get.status_code == 200
        assert res_get.json()["status"] == "ready"

        res_missing = await client.get(f"/api/v1/jobs/{uuid4()}")
        assert res_missing.status_code == 404
        assert res_missing.json()["error_code"] == "resource_not_found"

        # 3. Cancel pending -> 202, cancel terminal -> 400
        res_cancel = await client.post(f"/api/v1/jobs/{pending_job.id}/cancel")
        assert res_cancel.status_code == 202
        assert res_cancel.json()["status"] == "cancelled"

        res_cancel_again = await client.post(f"/api/v1/jobs/{pending_job.id}/cancel")
        assert res_cancel_again.status_code == 400
        assert res_cancel_again.json()["error_code"] == "invalid_state_transition"

        # 4. Traces endpoint
        res_traces = await client.get(f"/api/v1/jobs/{ready_job.id}/traces")
        assert res_traces.status_code == 200
        traces_body = res_traces.json()
        assert len(traces_body) == 1
        assert traces_body[0]["agent_role"] == "question_generator"

        # 5. SSE returns 404 before streaming for unknown job
        res_sse_404 = await client.get(f"/api/v1/jobs/{uuid4()}/events")
        assert res_sse_404.status_code == 404
        assert res_sse_404.json()["error_code"] == "resource_not_found"

        # 6. SSE for terminal job emits snapshot and closes immediately
        res_sse_ready = await client.get(f"/api/v1/jobs/{ready_job.id}/events")
        assert res_sse_ready.status_code == 200
        assert res_sse_ready.headers["content-type"].startswith("text/event-stream")
        assert "event: snapshot\n" in res_sse_ready.text
        assert '"status":"ready"' in res_sse_ready.text

        # 7. Live SSE stream delivers snapshot -> progress -> ready (ignoring other owners)
        async def _publish_live_events() -> None:
            await asyncio.sleep(0.05)
            # Event belonging to another owner must be filtered out
            broker.publish(
                _make_event(
                    job_id=running_job.id,
                    owner_id=uuid4(),
                    status=JobStatus.FAILED,
                )
            )
            broker.publish(
                _make_event(
                    job_id=running_job.id,
                    owner_id=owner_id,
                    status=JobStatus.PROCESSING,
                    progress_current=2,
                    progress_total=4,
                )
            )
            broker.publish(
                _make_event(
                    job_id=running_job.id,
                    owner_id=owner_id,
                    status=JobStatus.READY,
                    progress_current=4,
                    progress_total=4,
                )
            )

        publisher = asyncio.create_task(_publish_live_events())
        res_sse_live = await client.get(f"/api/v1/jobs/{running_job.id}/events")
        await publisher

        assert res_sse_live.status_code == 200
        assert "event: snapshot\n" in res_sse_live.text
        assert "event: progress\n" in res_sse_live.text
        assert "event: ready\n" in res_sse_live.text
        assert "event: failed\n" not in res_sse_live.text


class _DummyAsyncSession:
    async def __aenter__(self) -> _DummyAsyncSession:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def commit(self) -> None:
        return None


class _FakeWorkerRepository:
    def __init__(self, jobs: list[Job]) -> None:
        self._queue = list(jobs)
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.cancel_ids: set[UUID] = set()

    async def claim_next_job(
        self,
        _session: Any,
        *,
        worker_id: str,
        allow_ingestion: bool,
    ) -> Job | None:
        for idx, job in enumerate(self._queue):
            if not allow_ingestion and is_ingestion_job_type(job.job_type):
                continue
            claimed = self._queue.pop(idx)
            claimed.locked_by = worker_id
            claimed.attempts = (claimed.attempts or 0) + 1
            return claimed
        return None

    async def touch_heartbeat(self, _session: Any, *, job_id: UUID, worker_id: str) -> bool:
        self.events.append(("heartbeat", {"job_id": job_id, "worker_id": worker_id}))
        return True

    async def is_cancel_requested(self, _session: Any, *, job_id: UUID) -> bool:
        return job_id in self.cancel_ids

    async def update_progress(
        self,
        _session: Any,
        *,
        job_id: UUID,
        progress_current: int,
        progress_total: int,
        stage_code: str | None = None,
        stage_message: str | None = None,
    ) -> None:
        self.events.append(
            (
                "progress",
                {
                    "job_id": job_id,
                    "current": progress_current,
                    "total": progress_total,
                    "stage_code": stage_code,
                    "stage_message": stage_message,
                },
            )
        )

    async def mark_ready(
        self,
        _session: Any,
        *,
        job_id: UUID,
        result_json: dict[str, Any] | None = None,
    ) -> None:
        self.events.append(("ready", {"job_id": job_id, "result_json": result_json}))

    async def mark_cancelled(self, _session: Any, *, job_id: UUID) -> None:
        self.events.append(("cancelled", {"job_id": job_id}))

    async def mark_failed_or_retry(
        self,
        _session: Any,
        *,
        job_id: UUID,
        error_code: str,
        error_message: str,
        retryable: bool,
        backoff_seconds: float | None = None,
    ) -> None:
        self.events.append(
            (
                "failed_or_retry",
                {
                    "job_id": job_id,
                    "error_code": error_code,
                    "error_message": error_message,
                    "retryable": retryable,
                    "backoff_seconds": backoff_seconds,
                },
            )
        )

    async def recover_stale_jobs(self, _session: Any, *, lock_timeout_seconds: int) -> list[Job]:
        self.events.append(("recover", {"lock_timeout_seconds": lock_timeout_seconds}))
        return []


def _fake_orm_job(job_type: JobType) -> Job:
    return Job(
        id=uuid4(),
        owner_id=uuid4(),
        exam_id=None,
        job_type=job_type.value,
        status=JobStatus.PENDING.value,
        attempts=0,
        max_attempts=3,
    )


async def test_job_worker_error_classification_and_cooperative_cancel_unit() -> None:
    job_unregistered = _fake_orm_job(JobType.REINDEX_EMBEDDINGS)
    job_budget = _fake_orm_job(JobType.GENERATE_SIMULATION)
    job_unexpected = _fake_orm_job(JobType.INGEST_SYLLABUS)
    job_cancelled = _fake_orm_job(JobType.INGEST_PAST_EXAM)
    job_success = _fake_orm_job(JobType.INGEST_BIBLIOGRAPHY)

    repo = _FakeWorkerRepository(
        [job_unregistered, job_budget, job_unexpected, job_cancelled, job_success]
    )
    repo.cancel_ids.add(job_cancelled.id)

    async def _budget_handler(_ctx: JobContext) -> dict[str, Any] | None:
        raise BudgetExceededError("Daily USD budget reached.")

    async def _crash_handler(_ctx: JobContext) -> dict[str, Any] | None:
        raise RuntimeError("Transient network drop")

    async def _cancel_handler(ctx: JobContext) -> dict[str, Any] | None:
        await ctx.check_cancelled()
        return None

    async def _ok_handler(ctx: JobContext) -> dict[str, Any]:
        await ctx.report_progress(current=1, total=1, stage_code="done", stage_message="Done")
        return {"chunks": 5}

    worker = JobWorker(
        settings=Settings(app_env="test"),
        session_factory=_DummyAsyncSession,  # type: ignore[arg-type]
        repository=repo,  # type: ignore[arg-type]
        heartbeat_interval_seconds=0.05,
        retry_backoff_override_seconds=1.0,
    )
    worker.register_handler(JobType.GENERATE_SIMULATION, _budget_handler)
    worker.register_handler(JobType.INGEST_SYLLABUS, _crash_handler)
    worker.register_handler(JobType.INGEST_PAST_EXAM, _cancel_handler)
    worker.register_handler(JobType.INGEST_BIBLIOGRAPHY, _ok_handler)

    while await worker.poll_once():
        await worker.wait_for_active_jobs()

    await worker.recover_stale_once()

    by_job: dict[UUID, list[tuple[str, dict[str, Any]]]] = {}
    for event_type, data in repo.events:
        if "job_id" in data:
            by_job.setdefault(data["job_id"], []).append((event_type, data))

    assert by_job[job_unregistered.id][-1][0] == "failed_or_retry"
    assert by_job[job_unregistered.id][-1][1]["error_code"] == "unregistered_job_handler"
    assert by_job[job_unregistered.id][-1][1]["retryable"] is False

    assert by_job[job_budget.id][-1][1]["error_code"] == "budget_exceeded"
    assert by_job[job_budget.id][-1][1]["retryable"] is False

    assert by_job[job_unexpected.id][-1][1]["error_code"] == "unexpected_worker_error"
    assert by_job[job_unexpected.id][-1][1]["retryable"] is True

    assert by_job[job_cancelled.id][-1][0] == "cancelled"

    assert any(ev[0] == "progress" for ev in by_job[job_success.id])
    assert by_job[job_success.id][-1] == (
        "ready",
        {"job_id": job_success.id, "result_json": {"chunks": 5}},
    )


async def test_job_context_check_cancelled_raises() -> None:
    job = _fake_orm_job(JobType.GENERATE_SIMULATION)
    repo = _FakeWorkerRepository([])
    repo.cancel_ids.add(job.id)
    ctx = JobContext(
        job=job,
        settings=Settings(app_env="test"),
        session_factory=_DummyAsyncSession,  # type: ignore[arg-type]
        repository=repo,  # type: ignore[arg-type]
        worker_id="w-1",
    )
    with pytest.raises(JobCancelledError):
        await ctx.check_cancelled()


class _FakeJobServiceRepository:
    def __init__(self) -> None:
        self.jobs: dict[UUID, Job] = {}
        self.traces: dict[UUID, list[Any]] = {}

    async def create_job(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        job_type: JobType,
        exam_id: UUID | None = None,
        payload_json: dict[str, Any] | None = None,
        priority: int = 0,
        max_attempts: int = 3,
        stage_code: str | None = "queued",
        stage_message: str | None = None,
    ) -> Job:
        now = utc_now()
        job = Job(
            id=uuid4(),
            owner_id=owner_id,
            exam_id=exam_id,
            job_type=job_type.value,
            status=JobStatus.PENDING.value,
            priority=priority,
            progress_current=0,
            progress_total=0,
            stage_code=stage_code,
            stage_message=stage_message,
            payload_json=payload_json or {},
            result_json=None,
            error_code=None,
            error_message=None,
            attempts=0,
            max_attempts=max_attempts,
            next_run_at=now,
            locked_by=None,
            locked_at=None,
            heartbeat_at=None,
            cancel_requested=False,
            completed_at=None,
            created_at=now,
            updated_at=now,
        )
        self.jobs[job.id] = job
        return job

    async def list_jobs(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_id: UUID | None = None,
        status: JobStatus | None = None,
        job_type: JobType | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Job], int]:
        rows = [
            j
            for j in self.jobs.values()
            if j.owner_id == owner_id
            and (exam_id is None or j.exam_id == exam_id)
            and (status is None or j.status == status.value)
            and (job_type is None or j.job_type == job_type.value)
        ]
        return rows[(page - 1) * page_size : page * page_size], len(rows)

    async def get_by_id(self, _session: Any, *, owner_id: UUID, job_id: UUID) -> Job | None:
        job = self.jobs.get(job_id)
        if job is None or job.owner_id != owner_id:
            return None
        return job

    async def request_cancel(self, _session: Any, *, owner_id: UUID, job_id: UUID) -> Job:
        job = await self.get_by_id(_session, owner_id=owner_id, job_id=job_id)
        if job is None:
            raise ResourceNotFoundError(f"Job '{job_id}' was not found.")
        job.status = JobStatus.CANCELLED.value
        job.cancel_requested = True
        return job

    async def list_traces(self, _session: Any, *, owner_id: UUID, job_id: UUID) -> list[Any]:
        return list(self.traces.get(job_id, []))


async def test_job_service_orchestrates_crud_cancel_snapshot_and_traces() -> None:
    repo = _FakeJobServiceRepository()
    service = JobService(repository=repo)  # type: ignore[arg-type]
    session = _DummyAsyncSession()
    owner_id = uuid4()
    other_owner_id = uuid4()

    created = await service.enqueue_job(
        session,  # type: ignore[arg-type]
        owner_id=owner_id,
        job_type=JobType.INGEST_BIBLIOGRAPHY,
        payload_json={"document_id": str(uuid4())},
    )
    assert created.status == JobStatus.PENDING

    listed = await service.list_jobs(
        session,  # type: ignore[arg-type]
        owner_id=owner_id,
        job_type=JobType.INGEST_BIBLIOGRAPHY,
    )
    assert listed.total == 1
    assert listed.items[0].id == created.id

    fetched = await service.get_job(
        session,  # type: ignore[arg-type]
        owner_id=owner_id,
        job_id=created.id,
    )
    assert fetched.id == created.id

    snapshot = await service.get_job_snapshot(
        session,  # type: ignore[arg-type]
        owner_id=owner_id,
        job_id=created.id,
    )
    assert snapshot.job_id == created.id
    assert snapshot.owner_id == owner_id

    traces = await service.list_job_traces(
        session,  # type: ignore[arg-type]
        owner_id=owner_id,
        job_id=created.id,
    )
    assert traces == []

    with pytest.raises(ResourceNotFoundError):
        await service.get_job(
            session,  # type: ignore[arg-type]
            owner_id=other_owner_id,
            job_id=created.id,
        )
    with pytest.raises(ResourceNotFoundError):
        await service.get_job_snapshot(
            session,  # type: ignore[arg-type]
            owner_id=other_owner_id,
            job_id=created.id,
        )
    with pytest.raises(ResourceNotFoundError):
        await service.list_job_traces(
            session,  # type: ignore[arg-type]
            owner_id=other_owner_id,
            job_id=created.id,
        )

    cancelled = await service.cancel_job(
        session,  # type: ignore[arg-type]
        owner_id=owner_id,
        job_id=created.id,
    )
    assert cancelled.status == JobStatus.CANCELLED
    assert cancelled.cancel_requested is True


async def test_job_worker_run_loop_heartbeat_and_stale_recovery_unit() -> None:
    job = _fake_orm_job(JobType.INGEST_BIBLIOGRAPHY)
    repo = _FakeWorkerRepository([job])
    stop_event = asyncio.Event()

    async def _slow_handler(_ctx: JobContext) -> dict[str, Any]:
        # Hold briefly so at least one heartbeat fires before completion.
        await asyncio.sleep(0.08)
        stop_event.set()
        return {"ok": True}

    worker = JobWorker(
        settings=Settings(app_env="test", worker_poll_interval_seconds=0.05),
        session_factory=_DummyAsyncSession,  # type: ignore[arg-type]
        repository=repo,  # type: ignore[arg-type]
        handlers={JobType.INGEST_BIBLIOGRAPHY: _slow_handler},
        heartbeat_interval_seconds=0.03,
        stale_sweep_interval_seconds=0.05,
    )

    await asyncio.wait_for(worker.run(stop_event), timeout=3.0)

    event_types = [ev[0] for ev in repo.events]
    assert "heartbeat" in event_types
    assert "recover" in event_types
    assert "ready" in event_types


async def test_job_event_broker_start_reconnect_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = JobEventBroker(
        "postgresql+psycopg://u:p@localhost:5432/db",
        reconnect_base_seconds=0.02,
        reconnect_max_seconds=0.05,
    )
    job_id = uuid4()
    owner_id = uuid4()
    sample_event = _make_event(job_id=job_id, owner_id=owner_id, status=JobStatus.READY)
    connect_calls = 0

    class _FakeNotify:
        def __init__(self, payload: str) -> None:
            self.payload = payload

    class _FakeConn:
        def __init__(self) -> None:
            self._emitted = False

        async def __aenter__(self) -> _FakeConn:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def execute(self, _sql: str) -> None:
            return None

        async def notifies(self, **_kwargs: Any) -> AsyncIterator[_FakeNotify]:
            if not self._emitted:
                self._emitted = True
                yield _FakeNotify(sample_event.model_dump_json())
            else:
                await asyncio.sleep(0.05)

    async def _fake_connect(_dsn: str, *, autocommit: bool = True) -> _FakeConn:
        nonlocal connect_calls
        assert autocommit is True
        connect_calls += 1
        if connect_calls == 1:
            raise OSError("Simulated transient disconnect")
        return _FakeConn()

    monkeypatch.setattr("psycopg.AsyncConnection.connect", _fake_connect)

    async with broker.subscribe(job_id) as queue:
        await broker.start()
        assert broker.is_running is True
        # Calling start() a second time is idempotent.
        await broker.start()
        await asyncio.wait_for(broker.wait_until_listening(), timeout=2.0)
        received = await asyncio.wait_for(queue.get(), timeout=2.0)
        assert received.job_id == job_id
        assert received.status == JobStatus.READY
        await broker.stop()
        assert broker.is_running is False
    assert connect_calls >= 2
