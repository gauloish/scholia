"""Embedding configuration compatibility guard backed by ``system_embedding_config``.

Implements ``RNF-08`` and Section 4.1 of ``docs/specs/05-ingestion-and-rag.md`` to prevent
silent vector-space corruption when ``EMBEDDING_MODEL`` or ``EMBEDDING_DIMENSIONS`` changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.config import Settings
from scholia.core.errors import EmbeddingConfigMismatchError
from scholia.db.base import utc_now
from scholia.db.models.operations import SystemEmbeddingConfig

SINGLETON_CONFIG_ID = 1


@dataclass(frozen=True, slots=True)
class EmbeddingConfigStatus:
    """Comparison result between active runtime settings and ``system_embedding_config``.

    Attributes:
        aligned (bool): ``True`` when runtime settings match persisted vector-space config
            (or no persisted config row exists yet).
        initialized (bool): ``True`` when a persisted ``system_embedding_config`` row exists.
        configured_model (str): Active ``Settings.embedding_model``.
        configured_dimensions (int): Active ``Settings.embedding_dimensions``.
        configured_collection (str): Active ``Settings.qdrant_collection_name``.
        stored_model (str | None): Persisted ``embedding_model`` in PostgreSQL, if any.
        stored_dimensions (int | None): Persisted ``embedding_dimensions`` in PostgreSQL, if any.
        stored_collection (str | None): Persisted ``qdrant_collection_name`` in PostgreSQL, if any.
    """

    aligned: bool
    initialized: bool
    configured_model: str
    configured_dimensions: int
    configured_collection: str
    stored_model: str | None = None
    stored_dimensions: int | None = None
    stored_collection: str | None = None

    def mismatch_meta(self) -> dict[str, Any]:
        """Build structured diagnostic metadata for RFC 9457 ``503`` error payloads.

        Returns:
            dict[str, Any]: Dictionary describing expected vs. persisted embedding settings
                and the remediation endpoint.
        """
        return {
            "configured": {
                "embedding_model": self.configured_model,
                "embedding_dimensions": self.configured_dimensions,
                "qdrant_collection_name": self.configured_collection,
            },
            "persisted": {
                "embedding_model": self.stored_model,
                "embedding_dimensions": self.stored_dimensions,
                "qdrant_collection_name": self.stored_collection,
            },
            "action_required": "POST /api/v1/system/reindex-embeddings",
        }


class EmbeddingConfigGuard:
    """Guard verifying consistency between ``.env`` embedding settings and PostgreSQL state."""

    async def get_status(
        self,
        session: AsyncSession,
        settings: Settings,
    ) -> EmbeddingConfigStatus:
        """Compare active ``settings`` against the persisted singleton config row.

        Args:
            session (AsyncSession): Active async PostgreSQL session.
            settings (Settings): Active runtime application settings.

        Returns:
            EmbeddingConfigStatus: Alignment diagnosis without mutating database state.
        """
        row = await session.scalar(
            select(SystemEmbeddingConfig).where(SystemEmbeddingConfig.id == SINGLETON_CONFIG_ID)
        )
        if row is None:
            return EmbeddingConfigStatus(
                aligned=True,
                initialized=False,
                configured_model=settings.embedding_model,
                configured_dimensions=settings.embedding_dimensions,
                configured_collection=settings.qdrant_collection_name,
            )

        is_aligned = (
            row.embedding_model == settings.embedding_model
            and row.embedding_dimensions == settings.embedding_dimensions
            and row.qdrant_collection_name == settings.qdrant_collection_name
        )
        return EmbeddingConfigStatus(
            aligned=is_aligned,
            initialized=True,
            configured_model=settings.embedding_model,
            configured_dimensions=settings.embedding_dimensions,
            configured_collection=settings.qdrant_collection_name,
            stored_model=row.embedding_model,
            stored_dimensions=row.embedding_dimensions,
            stored_collection=row.qdrant_collection_name,
        )

    async def initialize_or_check(
        self,
        session: AsyncSession,
        settings: Settings,
    ) -> EmbeddingConfigStatus:
        """Persist initial embedding config on first boot, or verify alignment on subsequent boots.

        Uses ``INSERT ... ON CONFLICT (id) DO NOTHING`` so concurrent API and worker startups
        initialize ``system_embedding_config (id = 1)`` safely without race errors.

        Args:
            session (AsyncSession): Active async PostgreSQL session (caller commits).
            settings (Settings): Active runtime application settings.

        Returns:
            EmbeddingConfigStatus: Post-check alignment diagnosis.
        """
        stmt = (
            pg_insert(SystemEmbeddingConfig)
            .values(
                id=SINGLETON_CONFIG_ID,
                embedding_model=settings.embedding_model,
                embedding_dimensions=settings.embedding_dimensions,
                qdrant_collection_name=settings.qdrant_collection_name,
                updated_at=utc_now(),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        await session.execute(stmt)
        await session.flush()
        return await self.get_status(session, settings)

    async def assert_aligned(
        self,
        session: AsyncSession,
        settings: Settings,
    ) -> None:
        """Ensure active runtime embedding settings match ``system_embedding_config``.

        Args:
            session (AsyncSession): Active async PostgreSQL session.
            settings (Settings): Active runtime application settings.

        Raises:
            EmbeddingConfigMismatchError: If ``system_embedding_config`` diverges from
                ``settings`` (HTTP ``503 embedding_config_mismatch``).
        """
        status = await self.get_status(session, settings)
        if not status.aligned:
            raise EmbeddingConfigMismatchError(
                "Active embedding configuration diverges from indexed vector space; "
                "run POST /api/v1/system/reindex-embeddings before ingesting or generating.",
                meta=status.mismatch_meta(),
            )

    async def sync_config(
        self,
        session: AsyncSession,
        settings: Settings,
    ) -> SystemEmbeddingConfig:
        """Upsert ``system_embedding_config (id = 1)`` to match ``settings`` after reindexing.

        Args:
            session (AsyncSession): Active async PostgreSQL session (caller commits).
            settings (Settings): Newly active runtime settings matching the rebuilt collection.

        Returns:
            SystemEmbeddingConfig: Updated singleton configuration ORM row.
        """
        now = utc_now()
        stmt = (
            pg_insert(SystemEmbeddingConfig)
            .values(
                id=SINGLETON_CONFIG_ID,
                embedding_model=settings.embedding_model,
                embedding_dimensions=settings.embedding_dimensions,
                qdrant_collection_name=settings.qdrant_collection_name,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=["id"],
                set_={
                    "embedding_model": settings.embedding_model,
                    "embedding_dimensions": settings.embedding_dimensions,
                    "qdrant_collection_name": settings.qdrant_collection_name,
                    "updated_at": now,
                },
            )
        )
        await session.execute(stmt)
        await session.flush()
        row = await session.scalar(
            select(SystemEmbeddingConfig).where(SystemEmbeddingConfig.id == SINGLETON_CONFIG_ID)
        )
        if row is None:  # pragma: no cover - guarded by upsert above
            raise RuntimeError("Failed to reload system_embedding_config after upsert.")
        return row
