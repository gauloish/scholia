from decimal import Decimal

import pytest
from pydantic import SecretStr, ValidationError

from scholia.core.config import Settings, get_settings


def test_settings_test_env_allows_empty_secrets() -> None:
    settings = Settings(app_env="test")
    assert settings.app_env == "test"
    assert settings.resolved_critic_model == settings.llm_model_strong
    assert settings.resolved_vision_model == settings.llm_model_fast
    assert len(settings.active_models) == 5


def test_settings_explicit_critic_and_vision_models() -> None:
    settings = Settings(
        app_env="test",
        llm_model_critic="anthropic/claude-sonnet-4-5",
        llm_model_vision="openai/gpt-4o-mini",
    )
    assert settings.resolved_critic_model == "anthropic/claude-sonnet-4-5"
    assert settings.resolved_vision_model == "openai/gpt-4o-mini"


def test_settings_fail_fast_missing_postgres_password_in_dev() -> None:
    with pytest.raises(ValidationError, match="POSTGRES_PASSWORD"):
        Settings(
            app_env="development",
            postgres_password=SecretStr(""),
            openai_api_key=SecretStr("sk-test-1234567890"),
            gemini_api_key=SecretStr("AIzaSyTest1234567890"),
        )


def test_settings_fail_fast_missing_provider_keys_in_dev() -> None:
    with pytest.raises(ValidationError, match="GEMINI_API_KEY, OPENAI_API_KEY"):
        Settings(
            app_env="development",
            postgres_password=SecretStr("strong-pass"),
            embedding_model="openai/text-embedding-3-small",
            llm_model_fast="gemini/gemini-2.5-flash",
            llm_model_strong="gemini/gemini-2.5-pro",
        )


def test_settings_fail_fast_checks_critic_anthropic_key() -> None:
    with pytest.raises(ValidationError, match="ANTHROPIC_API_KEY"):
        Settings(
            app_env="production",
            postgres_password=SecretStr("strong-pass"),
            embedding_model="openai/text-embedding-3-small",
            llm_model_fast="gemini/gemini-2.5-flash",
            llm_model_strong="gemini/gemini-2.5-pro",
            llm_model_critic="anthropic/claude-sonnet-4-5",
            openai_api_key=SecretStr("sk-test-1234567890"),
            gemini_api_key=SecretStr("AIzaSyTest1234567890"),
        )


def test_settings_succeeds_when_all_active_provider_keys_present() -> None:
    settings = Settings(
        app_env="development",
        postgres_password=SecretStr("strong-pass"),
        openai_api_key=SecretStr("sk-test-1234567890"),
        gemini_api_key=SecretStr("AIzaSyTest1234567890"),
    )
    assert settings.app_env == "development"


def test_settings_rejects_wildcard_cors() -> None:
    with pytest.raises(ValidationError, match="CORS_ORIGINS"):
        Settings(app_env="test", cors_origins=["*"])


def test_settings_rejects_ingestion_concurrency_exceeding_total() -> None:
    with pytest.raises(ValidationError, match="WORKER_MAX_CONCURRENT_INGESTION_JOBS"):
        Settings(
            app_env="test",
            worker_max_concurrent_jobs=1,
            worker_max_concurrent_ingestion_jobs=2,
        )


def test_settings_rejects_invalid_heartbeat_timeout_relation() -> None:
    with pytest.raises(ValidationError, match="WORKER_HEARTBEAT_INTERVAL_SECONDS"):
        Settings(
            app_env="test",
            worker_heartbeat_interval_seconds=60,
            worker_lock_timeout_seconds=60,
        )


def test_settings_rejects_job_cap_higher_than_daily_cap() -> None:
    with pytest.raises(ValidationError, match="MAX_COST_USD_PER_JOB"):
        Settings(
            app_env="test",
            max_cost_usd_per_job=Decimal("10.00"),
            max_daily_cost_usd=Decimal("5.00"),
        )


def test_get_settings_returns_cached_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("APP_ENV", "test")
    first = get_settings()
    second = get_settings()
    assert first is second
    get_settings.cache_clear()
