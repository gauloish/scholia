"""Deterministic PostgreSQL response cache backed by ``llm_response_cache``.

Implements Section 4.2 of ``docs/specs/06-agentic-architecture-and-llm-ops.md`` so retries on
deterministic extraction and VLM page fallback steps cost $0.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.db.base import utc_now
from scholia.db.models.operations import LLMResponseCache


def compute_cache_key(
    *,
    model: str,
    prompt_version: str | None,
    cache_key_seed: str,
) -> str:
    """Compute the deterministic 64-char SHA-256 cache key for an idempotent LLM call.

    Args:
        model (str): Resolved provider/model identifier.
        prompt_version (str | None): Prompt template version tag (defaults to ``"unversioned"``).
        cache_key_seed (str): Deterministic seed derived from normalized input or image hash.

    Returns:
        str: Lowercase 64-character hexadecimal SHA-256 cache key.
    """
    version_tag = (prompt_version or "unversioned").strip() or "unversioned"
    raw = f"{model}:{version_tag}:{cache_key_seed}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class LLMResponseCacheRepository:
    """SQLAlchemy repository reading and upserting cached deterministic LLM JSON payloads."""

    async def get(self, session: AsyncSession, *, cache_key: str) -> dict[str, Any] | None:
        """Look up a cached JSON payload and refresh ``last_accessed_at`` on hit.

        Args:
            session (AsyncSession): Active async database session.
            cache_key (str): 64-character SHA-256 cache key.

        Returns:
            dict[str, Any] | None: Cached JSON payload dictionary, or ``None`` on cache miss.
        """
        entry = await session.scalar(
            select(LLMResponseCache).where(LLMResponseCache.cache_key == cache_key)
        )
        if entry is None:
            return None

        entry.last_accessed_at = utc_now()
        await session.flush()
        return dict(entry.response_json)

    async def put(
        self,
        session: AsyncSession,
        *,
        cache_key: str,
        model: str,
        prompt_version: str | None,
        response_json: dict[str, Any],
    ) -> None:
        """Idempotently store or refresh a cached JSON payload in ``llm_response_cache``.

        Args:
            session (AsyncSession): Active async database session.
            cache_key (str): 64-character SHA-256 cache key.
            model (str): Resolved provider/model identifier.
            prompt_version (str | None): Prompt template version tag.
            response_json (dict[str, Any]): Serializable JSON payload to persist.
        """
        now = utc_now()
        version_tag = (prompt_version or "unversioned").strip() or "unversioned"
        stmt = (
            pg_insert(LLMResponseCache)
            .values(
                cache_key=cache_key,
                model=model,
                prompt_version=version_tag,
                response_json=response_json,
                created_at=now,
                last_accessed_at=now,
            )
            .on_conflict_do_update(
                index_elements=["cache_key"],
                set_={
                    "response_json": response_json,
                    "last_accessed_at": now,
                },
            )
        )
        await session.execute(stmt)
        await session.flush()
