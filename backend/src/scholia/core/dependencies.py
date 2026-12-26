"""Centralized FastAPI dependency accessors for settings and future infrastructure protocols."""

from __future__ import annotations

from fastapi import Request

from scholia.core.config import Settings, get_settings


def get_app_settings(request: Request) -> Settings:
    """Resolve the active ``Settings`` instance attached to the FastAPI application state.

    Args:
        request (Request): Incoming FastAPI request object.

    Returns:
        Settings: Application configuration attached during ``create_app`` (or cached default).
    """
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is not None:
        return settings
    return get_settings()
