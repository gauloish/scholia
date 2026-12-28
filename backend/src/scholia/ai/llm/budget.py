"""USD budget guardrails and financial usage ledger backed by ``llm_usage_logs``.

Implements Section 4.3 of ``docs/specs/06-agentic-architecture-and-llm-ops.md`` and ``RNF-05``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.protocol import BudgetStatus
from scholia.core.errors import BudgetExceededError
from scholia.db.base import utc_now
from scholia.db.models.operations import LLMUsageLog

_SIX_DECIMALS = Decimal("0.000001")
ZERO_USD = Decimal("0.000000")


def quantize_usd(amount: Decimal | float | int) -> Decimal:
    """Clamp and quantize a USD monetary amount to 6 decimal places matching ``NUMERIC(10,6)``.

    Args:
        amount (Decimal | float | int): Raw estimated USD cost.

    Returns:
        Decimal: Non-negative ``Decimal`` rounded to 6 decimal places.
    """
    raw = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    if raw <= ZERO_USD:
        return ZERO_USD
    return raw.quantize(_SIX_DECIMALS, rounding=ROUND_HALF_UP)


def utc_day_start(reference: datetime | None = None) -> datetime:
    """Return the inclusive UTC midnight boundary for the current or supplied timestamp.

    Args:
        reference (datetime | None, optional): Reference timestamp. Defaults to ``utc_now()``.

    Returns:
        datetime: Timezone-aware UTC timestamp at ``00:00:00``.
    """
    now = reference if reference is not None else utc_now()
    now_utc = now.astimezone(UTC)
    return datetime(now_utc.year, now_utc.month, now_utc.day, tzinfo=UTC)


class BudgetGuard:
    """Evaluates UTC daily and per-job USD caps and persists usage entries in ``llm_usage_logs``."""

    def __init__(self, *, daily_cap_usd: Decimal, job_cap_usd: Decimal) -> None:
        """Initialize the budget guard with configured hard USD ceilings.

        Args:
            daily_cap_usd (Decimal): Configured ``MAX_DAILY_COST_USD`` cap per owner per UTC day.
            job_cap_usd (Decimal): Configured ``MAX_COST_USD_PER_JOB`` cap per job.
        """
        self._daily_cap_usd = quantize_usd(daily_cap_usd)
        self._job_cap_usd = quantize_usd(job_cap_usd)

    async def check_budget(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        job_id: UUID | None = None,
    ) -> BudgetStatus:
        """Compute cumulative UTC daily and per-job spend against configured hard caps.

        Args:
            session (AsyncSession): Active async database session.
            owner_id (UUID): Owner whose daily spend ledger is queried.
            job_id (UUID | None, optional): Active job UUID for per-job cap evaluation.
                Defaults to ``None``.

        Returns:
            BudgetStatus: Current spend totals, caps, and authorization flag.
        """
        day_start = utc_day_start()
        daily_raw = await session.scalar(
            select(func.coalesce(func.sum(LLMUsageLog.estimated_cost_usd), ZERO_USD)).where(
                LLMUsageLog.owner_id == owner_id,
                LLMUsageLog.created_at >= day_start,
            )
        )
        daily_spent = quantize_usd(daily_raw if daily_raw is not None else ZERO_USD)

        job_spent = ZERO_USD
        if job_id is not None:
            job_raw = await session.scalar(
                select(func.coalesce(func.sum(LLMUsageLog.estimated_cost_usd), ZERO_USD)).where(
                    LLMUsageLog.owner_id == owner_id,
                    LLMUsageLog.job_id == job_id,
                )
            )
            job_spent = quantize_usd(job_raw if job_raw is not None else ZERO_USD)

        allowed = daily_spent < self._daily_cap_usd and (
            job_id is None or job_spent < self._job_cap_usd
        )
        return BudgetStatus(
            daily_spent_usd=daily_spent,
            daily_cap_usd=self._daily_cap_usd,
            job_spent_usd=job_spent,
            job_cap_usd=self._job_cap_usd,
            allowed=allowed,
        )

    async def enforce_budget(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        job_id: UUID | None = None,
    ) -> BudgetStatus:
        """Verify spend caps and raise ``BudgetExceededError`` before dispatching paid AI calls.

        Args:
            session (AsyncSession): Active async database session.
            owner_id (UUID): Owner whose daily spend ledger is queried.
            job_id (UUID | None, optional): Active job UUID. Defaults to ``None``.

        Returns:
            BudgetStatus: Authorized budget snapshot.

        Raises:
            BudgetExceededError: If either ``MAX_DAILY_COST_USD`` or ``MAX_COST_USD_PER_JOB``
                has been reached or exceeded.
        """
        budget = await self.check_budget(session, owner_id=owner_id, job_id=job_id)
        if not budget.allowed:
            meta = {
                "daily_spent_usd": str(budget.daily_spent_usd),
                "daily_cap_usd": str(budget.daily_cap_usd),
                "job_spent_usd": str(budget.job_spent_usd),
                "job_cap_usd": str(budget.job_cap_usd),
            }
            if budget.daily_spent_usd >= budget.daily_cap_usd:
                raise BudgetExceededError(
                    f"Daily USD budget cap ({budget.daily_cap_usd}) reached "
                    f"(spent: {budget.daily_spent_usd}).",
                    meta=meta,
                )
            raise BudgetExceededError(
                f"Per-job USD budget cap ({budget.job_cap_usd}) reached "
                f"(spent: {budget.job_spent_usd}).",
                meta=meta,
            )
        return budget

    async def record_usage(
        self,
        session: AsyncSession,
        *,
        context: UsageContext,
        model: str,
        tier: str,
        prompt_tokens: int,
        completion_tokens: int,
        estimated_cost_usd: Decimal,
        latency_ms: int,
        cached: bool = False,
    ) -> LLMUsageLog:
        """Append a financial accounting row to ``llm_usage_logs`` and flush.

        Args:
            session (AsyncSession): Active async database session.
            context (UsageContext): Correlation context (owner, exam, job, agent role).
            model (str): Resolved provider/model identifier.
            tier (str): Logical tier name (``fast``, ``strong``, ``critic``, ``vision``, etc.).
            prompt_tokens (int): Input token count (clamped to ``>= 0``).
            completion_tokens (int): Output token count (clamped to ``>= 0``).
            estimated_cost_usd (Decimal): Estimated USD spend (forced to ``0`` when ``cached``).
            latency_ms (int): End-to-end call duration in milliseconds (clamped to ``>= 0``).
            cached (bool, optional): Whether served from ``llm_response_cache``.
                Defaults to ``False``.

        Returns:
            LLMUsageLog: Flushed ORM ledger row.
        """
        entry = LLMUsageLog(
            owner_id=context.owner_id,
            exam_id=context.exam_id,
            job_id=context.job_id,
            agent_role=context.agent_role,
            model=model,
            tier=tier,
            prompt_tokens=max(prompt_tokens, 0),
            completion_tokens=max(completion_tokens, 0),
            estimated_cost_usd=ZERO_USD if cached else quantize_usd(estimated_cost_usd),
            latency_ms=max(latency_ms, 0),
            cached=cached,
        )
        session.add(entry)
        await session.flush()
        return entry
