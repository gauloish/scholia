"""Shared Pydantic response schemas reused across domain routers."""

from __future__ import annotations

import math

from pydantic import BaseModel, Field


class PaginatedResponse[TItem](BaseModel):
    """Canonical paginated list envelope (``docs/specs/04-api-and-frontend-contract.md``).

    Attributes:
        items (list[TItem]): Page slice of domain records matching the active filters.
        total (int): Total count of matching records across all pages.
        page (int): Current 1-based page number.
        page_size (int): Maximum number of items requested per page.
        total_pages (int): Total number of pages available (``0`` when ``total == 0``).
    """

    items: list[TItem]
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    total_pages: int = Field(ge=0)

    @classmethod
    def create(
        cls,
        *,
        items: list[TItem],
        total: int,
        page: int,
        page_size: int,
    ) -> PaginatedResponse[TItem]:
        """Construct a ``PaginatedResponse`` computing ``total_pages`` deterministically.

        Args:
            items (list[TItem]): Records belonging to the requested page.
            total (int): Total matching record count across all pages (non-negative).
            page (int): Requested 1-based page index (``>= 1``).
            page_size (int): Maximum page size requested (``>= 1``).

        Returns:
            PaginatedResponse[TItem]: Validated paginated response envelope.
        """
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return cls(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )
