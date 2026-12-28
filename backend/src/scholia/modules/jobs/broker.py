"""In-process PostgreSQL ``LISTEN/NOTIFY`` broker and SSE framing utilities.

Implements the single-connection fan-out architecture specified in
``docs/specs/03-data-storage-and-async.md`` (Section 5.3) to serve multiple
concurrent SSE clients without exhausting PostgreSQL's connection pool.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import psycopg
from loguru import logger
from pydantic import ValidationError

from scholia.db.base import JobStatus
from scholia.modules.jobs.repository import JOB_EVENTS_CHANNEL
from scholia.modules.jobs.schemas import JobEventPayload

DEFAULT_SUBSCRIBER_QUEUE_SIZE = 128
SSE_KEEPALIVE_FRAME = ": ping\n\n"


def to_psycopg_dsn(database_url: str) -> str:
    """Convert a SQLAlchemy async PostgreSQL URL into a native ``psycopg`` connection DSN.

    Args:
        database_url (str): SQLAlchemy URL (e.g. ``postgresql+psycopg://user:pass@host/db``).

    Returns:
        str: Native libpq/``psycopg`` URI starting with ``postgresql://``.
    """
    for prefix in ("postgresql+psycopg://", "postgresql+psycopg_async://"):
        if database_url.startswith(prefix):
            return "postgresql://" + database_url[len(prefix) :]
    return database_url


def sse_event_name_for_status(status: JobStatus) -> str:
    """Map a job lifecycle status to its canonical SSE ``event:`` name.

    Args:
        status (JobStatus): Current lifecycle status of the job event.

    Returns:
        str: Canonical SSE event name (``progress``, ``ready``, ``failed``, or ``cancelled``).
    """
    if status == JobStatus.READY:
        return "ready"
    if status == JobStatus.FAILED:
        return "failed"
    if status == JobStatus.CANCELLED:
        return "cancelled"
    return "progress"


def format_sse_event(event_name: str, payload: JobEventPayload) -> str:
    """Serialize a ``JobEventPayload`` into a Server-Sent Events wire frame.

    Args:
        event_name (str): SSE event identifier (e.g., ``snapshot``, ``progress``, ``ready``).
        payload (JobEventPayload): Compact JSON-serializable job event payload.

    Returns:
        str: Complete SSE frame terminated by a blank line.
    """
    return f"event: {event_name}\ndata: {payload.model_dump_json()}\n\n"


class JobEventBroker:
    """Single-connection PostgreSQL ``LISTEN`` fan-out broker feeding in-memory SSE queues.

    Maintains at most one dedicated ``psycopg`` async connection listening on
    ``scholia_job_events`` across the entire FastAPI process, automatically reconnecting
    on transient database interruptions.
    """

    def __init__(
        self,
        database_url: str,
        *,
        channel: str = JOB_EVENTS_CHANNEL,
        queue_maxsize: int = DEFAULT_SUBSCRIBER_QUEUE_SIZE,
        reconnect_base_seconds: float = 1.0,
        reconnect_max_seconds: float = 15.0,
    ) -> None:
        """Initialize the in-process job event broker.

        Args:
            database_url (str): Database URL (SQLAlchemy or native ``psycopg`` format).
            channel (str, optional): PostgreSQL ``LISTEN`` channel name.
                Defaults to ``"scholia_job_events"``.
            queue_maxsize (int, optional): Per-subscriber bounded queue capacity.
                Defaults to ``128``.
            reconnect_base_seconds (float, optional): Initial reconnect delay on disconnect.
                Defaults to ``1.0``.
            reconnect_max_seconds (float, optional): Upper bound for reconnect backoff.
                Defaults to ``15.0``.
        """
        self._dsn = to_psycopg_dsn(database_url)
        self._channel = channel
        self._queue_maxsize = queue_maxsize
        self._reconnect_base_seconds = reconnect_base_seconds
        self._reconnect_max_seconds = reconnect_max_seconds
        self._subscribers: dict[UUID, set[asyncio.Queue[JobEventPayload]]] = {}
        self._stop_event = asyncio.Event()
        self._ready_event = asyncio.Event()
        self._listener_task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        """Return whether the background PostgreSQL ``LISTEN`` loop is active.

        Returns:
            bool: ``True`` when the listener task is running and not finished.
        """
        return self._listener_task is not None and not self._listener_task.done()

    async def start(self) -> None:
        """Start the single background PostgreSQL ``LISTEN`` task if not already running."""
        if self.is_running:
            return
        self._stop_event.clear()
        self._ready_event.clear()
        self._listener_task = asyncio.create_task(
            self._listen_loop(),
            name="scholia-job-event-broker",
        )

    async def wait_until_listening(self) -> None:
        """Wait until the dedicated PostgreSQL ``LISTEN`` connection is established."""
        await self._ready_event.wait()

    async def stop(self) -> None:
        """Gracefully terminate the background ``LISTEN`` task and close its connection."""
        self._stop_event.set()
        if self._listener_task is not None:
            self._listener_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener_task
            self._listener_task = None
        self._ready_event.clear()

    @asynccontextmanager
    async def subscribe(self, job_id: UUID) -> AsyncIterator[asyncio.Queue[JobEventPayload]]:
        """Register a bounded in-memory queue receiving live events for ``job_id``.

        Args:
            job_id (UUID): Target job UUID to subscribe to.

        Yields:
            asyncio.Queue[JobEventPayload]: Queue populated whenever an event for ``job_id``
                arrives from PostgreSQL or ``publish()``.
        """
        queue: asyncio.Queue[JobEventPayload] = asyncio.Queue(maxsize=self._queue_maxsize)
        subscribers = self._subscribers.setdefault(job_id, set())
        subscribers.add(queue)
        try:
            yield queue
        finally:
            subscribers.discard(queue)
            if not subscribers:
                self._subscribers.pop(job_id, None)

    def publish(self, event: JobEventPayload) -> int:
        """Fan out a ``JobEventPayload`` to all active subscribers of ``event.job_id``.

        When a slow subscriber's bounded queue is full, the oldest unread event is evicted
        so the single ``LISTEN`` loop is never blocked by a stalled HTTP client.

        Args:
            event (JobEventPayload): Validated event payload to deliver.

        Returns:
            int: Number of subscriber queues that received the event.
        """
        subscribers = self._subscribers.get(event.job_id)
        if not subscribers:
            return 0

        delivered = 0
        for queue in list(subscribers):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)
                delivered += 1
        return delivered

    def handle_raw_notification(self, raw_payload: str) -> bool:
        """Parse a raw JSON ``NOTIFY`` payload string and publish it to matching subscribers.

        Args:
            raw_payload (str): Raw JSON string received from PostgreSQL ``NOTIFY``.

        Returns:
            bool: ``True`` if the payload parsed cleanly, ``False`` if malformed and ignored.
        """
        try:
            event = JobEventPayload.model_validate_json(raw_payload)
        except ValidationError as exc:
            logger.warning("Ignoring malformed job event payload on {}: {}", self._channel, exc)
            return False

        self.publish(event)
        return True

    async def _listen_loop(self) -> None:
        """Maintain the dedicated ``psycopg`` ``LISTEN`` connection with auto-reconnect."""
        backoff = self._reconnect_base_seconds
        while not self._stop_event.is_set():
            try:
                async with await psycopg.AsyncConnection.connect(
                    self._dsn,
                    autocommit=True,
                ) as conn:
                    await conn.execute(f"LISTEN {self._channel}")
                    backoff = self._reconnect_base_seconds
                    self._ready_event.set()
                    logger.info(
                        "JobEventBroker listening on PostgreSQL channel '{}'.",
                        self._channel,
                    )

                    while not self._stop_event.is_set():
                        async for notify in conn.notifies(timeout=1.0):
                            self.handle_raw_notification(notify.payload)
                            if self._stop_event.is_set():
                                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._ready_event.clear()
                if self._stop_event.is_set():
                    break
                logger.warning(
                    "JobEventBroker connection lost ({}); reconnecting in {:.1f}s.",
                    exc,
                    backoff,
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except TimeoutError:
                    backoff = min(backoff * 2.0, self._reconnect_max_seconds)
