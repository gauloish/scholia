import os
import sys
import types

import httpx
import pytest


@pytest.mark.parametrize(
    "url",
    [
        "https://api.openai.com/v1/chat/completions",
        "https://generativelanguage.googleapis.com/v1beta/models",
        "https://api.anthropic.com/v1/messages",
    ],
)
async def test_autouse_guard_blocks_async_llm_hosts(url: str) -> None:
    async with httpx.AsyncClient() as async_client:
        with pytest.raises(AssertionError, match="Real LLM/Embedding network calls are forbidden"):
            await async_client.post(url, json={})


@pytest.mark.parametrize(
    "url",
    [
        "https://api.openai.com/v1/chat/completions",
        "https://generativelanguage.googleapis.com/v1beta/models",
        "https://api.anthropic.com/v1/messages",
    ],
)
def test_autouse_guard_blocks_sync_llm_hosts(url: str) -> None:
    with (
        httpx.Client() as sync_client,
        pytest.raises(AssertionError, match="Real LLM/Embedding network calls are forbidden"),
    ):
        sync_client.post(url, json={})


def test_autouse_guard_scrubs_provider_api_key_env_vars() -> None:
    assert "OPENAI_API_KEY" not in os.environ
    assert "GEMINI_API_KEY" not in os.environ
    assert "ANTHROPIC_API_KEY" not in os.environ


def test_autouse_guard_patches_litellm_module_when_present(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.conftest import block_real_llm_network_calls

    fake_litellm = types.ModuleType("litellm")
    fake_litellm.acompletion = lambda *_a, **_kw: "should-never-run"  # type: ignore[attr-defined]
    fake_litellm.aembedding = lambda *_a, **_kw: "should-never-run"  # type: ignore[attr-defined]
    fake_litellm.completion = lambda *_a, **_kw: "should-never-run"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litellm", fake_litellm)

    block_real_llm_network_calls.__wrapped__(monkeypatch)  # type: ignore[attr-defined]

    with pytest.raises(AssertionError, match="Real LLM/Embedding network calls are forbidden"):
        fake_litellm.acompletion()  # type: ignore[attr-defined]
    with pytest.raises(AssertionError, match="Real LLM/Embedding network calls are forbidden"):
        fake_litellm.aembedding()  # type: ignore[attr-defined]
    with pytest.raises(AssertionError, match="Real LLM/Embedding network calls are forbidden"):
        fake_litellm.completion()  # type: ignore[attr-defined]
