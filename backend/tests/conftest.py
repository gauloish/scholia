import importlib
import os
from collections.abc import AsyncIterator
from typing import Any

# Prevent LiteLLM from attempting an external GitHub fetch for model pricing at import time.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from scholia.core.config import Settings
from scholia.main import create_app

FORBIDDEN_LLM_HOSTS: frozenset[str] = frozenset(
    {
        "api.openai.com",
        "generativelanguage.googleapis.com",
        "api.anthropic.com",
        "openrouter.ai",
        "api.cohere.ai",
    }
)
LLM_GUARD_ERROR = "Real LLM/Embedding network calls are forbidden in CI tests"


def _forbid_real_llm_call(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError(LLM_GUARD_ERROR)


def _is_forbidden_llm_host(host: str | None) -> bool:
    if not host:
        return False
    normalized = host.lower()
    return any(
        normalized == forbidden or normalized.endswith(f".{forbidden}")
        for forbidden in FORBIDDEN_LLM_HOSTS
    )


@pytest.fixture(autouse=True)
def block_real_llm_network_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enforce RNF-09 ($0 deterministic CI) by blocking real LLM/Embedding calls globally."""
    for env_var in ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(env_var, raising=False)

    try:
        litellm_mod = importlib.import_module("litellm")
    except ModuleNotFoundError:
        litellm_mod = None

    if litellm_mod is not None:
        for attr in ("acompletion", "aembedding", "completion", "embedding"):
            if hasattr(litellm_mod, attr):
                monkeypatch.setattr(litellm_mod, attr, _forbid_real_llm_call)

    original_async_send = httpx.AsyncClient.send
    original_sync_send = httpx.Client.send

    async def guarded_async_send(
        self: httpx.AsyncClient,
        request: httpx.Request,
        *args: Any,
        **kwargs: Any,
    ) -> httpx.Response:
        if _is_forbidden_llm_host(request.url.host):
            raise AssertionError(f"{LLM_GUARD_ERROR}: blocked host {request.url.host!r}")
        return await original_async_send(self, request, *args, **kwargs)

    def guarded_sync_send(
        self: httpx.Client,
        request: httpx.Request,
        *args: Any,
        **kwargs: Any,
    ) -> httpx.Response:
        if _is_forbidden_llm_host(request.url.host):
            raise AssertionError(f"{LLM_GUARD_ERROR}: blocked host {request.url.host!r}")
        return original_sync_send(self, request, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", guarded_async_send)
    monkeypatch.setattr(httpx.Client, "send", guarded_sync_send)


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        app_env="test",
        cors_origins=["http://localhost:5173"],
        log_level="DEBUG",
        log_format="json",
    )


@pytest.fixture
def app(test_settings: Settings) -> FastAPI:
    return create_app(test_settings)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client
