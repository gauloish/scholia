"""Decoupled owner identity dependency prepared for future multi-user authentication.

Implements ``RNF-11`` and Section 6 of ``docs/specs/02-system-architecture.md``.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import Depends

from scholia.core.config import Settings
from scholia.core.dependencies import get_app_settings


def get_current_user_id(
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> UUID:
    """Return the active ``owner_id`` used to scope all relational and vector queries.

    In the local single-user MVP, this resolves to ``settings.default_local_user_id``.
    Replacing this dependency with JWT/OIDC validation enables multi-user isolation
    without altering downstream repositories or vector filters.

    Args:
        settings (Settings): Active runtime application configuration.

    Returns:
        UUID: Stable owner identifier scoping the current request.
    """
    return settings.default_local_user_id


CurrentUserId = Annotated[UUID, Depends(get_current_user_id)]
