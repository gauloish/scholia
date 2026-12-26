"""Fail-fast application settings backed by pydantic-settings.

Implements the canonical backend environment variable catalog defined in
``docs/specs/02-system-architecture.md`` (Section 7).
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["development", "production", "test"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
LogFormat = Literal["pretty", "json"]
StorageBackend = Literal["local"]

PROVIDER_KEY_MAP: dict[str, tuple[str, str]] = {
    "openai/": ("openai_api_key", "OPENAI_API_KEY"),
    "gemini/": ("gemini_api_key", "GEMINI_API_KEY"),
    "anthropic/": ("anthropic_api_key", "ANTHROPIC_API_KEY"),
}


class Settings(BaseSettings):
    """Validated runtime configuration for the Scholia API and async worker.

    All fields correspond directly to the master ``.env.example`` catalog and
    enforce fail-fast validation during service startup.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application & HTTP API
    app_env: AppEnv = "development"
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8000, ge=1, le=65535)
    api_v1_prefix: str = "/api/v1"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    default_local_user_id: UUID = UUID("00000000-0000-4000-8000-000000000001")
    upload_max_file_size_mb: int = Field(default=100, ge=1, le=1024)

    # PostgreSQL 17
    postgres_db: str = "scholia"
    postgres_user: str = "scholia"
    postgres_password: SecretStr = SecretStr("")
    database_url: str = "postgresql+psycopg://scholia:local@postgres:5432/scholia"
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)

    # Vector Database (Qdrant)
    qdrant_url: str = "http://qdrant:6333"
    qdrant_api_key: SecretStr | None = None
    qdrant_collection_name: str = "scholia_knowledge"

    # File Storage (CAS)
    storage_backend: StorageBackend = "local"
    storage_local_root: Path = Path("/data/storage")

    # Async Worker & SSE
    worker_poll_interval_seconds: float = Field(default=2.0, gt=0.0, le=60.0)
    worker_max_concurrent_jobs: int = Field(default=2, ge=1, le=16)
    worker_max_concurrent_ingestion_jobs: int = Field(default=1, ge=1, le=8)
    worker_lock_timeout_seconds: int = Field(default=600, ge=30, le=86400)
    worker_heartbeat_interval_seconds: int = Field(default=30, ge=5, le=300)
    job_default_max_attempts: int = Field(default=3, ge=1, le=10)
    sse_keepalive_seconds: int = Field(default=15, ge=5, le=120)

    # Document Parsing & Selective Multimodal Fallback (VLM)
    max_vlm_pages_per_doc: int = Field(default=15, ge=0, le=200)
    vlm_render_dpi: int = Field(default=150, ge=72, le=300)
    pdf_min_chars_per_page: int = Field(default=80, ge=0, le=2000)
    pdf_max_corrupted_char_ratio: float = Field(default=0.05, ge=0.0, le=1.0)

    # Embeddings (LiteLLM)
    embedding_model: str = "openai/text-embedding-3-small"
    embedding_dimensions: int = Field(default=1536, ge=64, le=8192)
    embedding_batch_size: int = Field(default=64, ge=1, le=512)

    # LLM Provider Credentials
    openai_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None

    # LLM Routing Tiers, Retries, Caching & Cost Caps
    llm_model_fast: str = "gemini/gemini-2.5-flash"
    llm_model_strong: str = "gemini/gemini-2.5-pro"
    llm_model_critic: str | None = None
    llm_model_vision: str | None = None
    llm_request_timeout_seconds: int = Field(default=90, ge=5, le=600)
    llm_max_retries: int = Field(default=3, ge=0, le=10)
    llm_cache_enabled: bool = True
    max_cost_usd_per_job: Decimal = Field(default=Decimal("1.00"), ge=Decimal("0.01"))
    max_daily_cost_usd: Decimal = Field(default=Decimal("5.00"), ge=Decimal("0.01"))
    max_refinement_rounds: int = Field(default=2, ge=0, le=5)

    # Local Observability & Traces
    log_level: LogLevel = "INFO"
    log_format: LogFormat = "pretty"
    trace_store_full_prompts: bool = True
    trace_retention_days: int = Field(default=30, ge=1, le=365)

    @property
    def resolved_critic_model(self) -> str:
        """Return the effective critic model, inheriting ``llm_model_strong`` when unset.

        Returns:
            str: Canonical provider/model identifier for ``QuestionCriticAgent``.
        """
        if self.llm_model_critic and self.llm_model_critic.strip():
            return self.llm_model_critic.strip()
        return self.llm_model_strong

    @property
    def resolved_vision_model(self) -> str:
        """Return the effective Vision model, inheriting ``llm_model_fast`` when unset.

        Returns:
            str: Canonical provider/model identifier for multimodal VLM page fallback.
        """
        if self.llm_model_vision and self.llm_model_vision.strip():
            return self.llm_model_vision.strip()
        return self.llm_model_fast

    @property
    def active_models(self) -> tuple[str, ...]:
        """Return all active embedding and LLM models requiring provider credentials.

        Returns:
            tuple[str, ...]: Tuple of resolved model identifiers across all tiers.
        """
        return (
            self.embedding_model,
            self.llm_model_fast,
            self.llm_model_strong,
            self.resolved_critic_model,
            self.resolved_vision_model,
        )

    @model_validator(mode="after")
    def validate_operational_invariants(self) -> Settings:
        """Validate cross-field safety invariants and fail-fast provider credentials.

        Returns:
            Settings: Validated settings instance.

        Raises:
            ValueError: If CORS wildcards, concurrency bounds, or required secrets are invalid.
        """
        if "*" in self.cors_origins:
            raise ValueError("Wildcard '*' is forbidden in CORS_ORIGINS; specify explicit origins.")

        if self.worker_max_concurrent_ingestion_jobs > self.worker_max_concurrent_jobs:
            raise ValueError(
                "WORKER_MAX_CONCURRENT_INGESTION_JOBS cannot exceed WORKER_MAX_CONCURRENT_JOBS."
            )

        if self.worker_heartbeat_interval_seconds >= self.worker_lock_timeout_seconds:
            raise ValueError(
                "WORKER_HEARTBEAT_INTERVAL_SECONDS must be strictly lower than "
                "WORKER_LOCK_TIMEOUT_SECONDS."
            )

        if self.max_cost_usd_per_job > self.max_daily_cost_usd:
            raise ValueError("MAX_COST_USD_PER_JOB cannot exceed MAX_DAILY_COST_USD.")

        if self.app_env != "test":
            if not self.postgres_password.get_secret_value().strip():
                raise ValueError("POSTGRES_PASSWORD must be configured when APP_ENV != 'test'.")

            missing_env_vars: list[str] = []
            for model in self.active_models:
                for prefix, (attr_name, env_name) in PROVIDER_KEY_MAP.items():
                    if model.startswith(prefix):
                        secret: SecretStr | None = getattr(self, attr_name)
                        has_value = secret is not None and bool(secret.get_secret_value().strip())
                        if not has_value and env_name not in missing_env_vars:
                            missing_env_vars.append(env_name)

            if missing_env_vars:
                missing_str = ", ".join(sorted(missing_env_vars))
                raise ValueError(
                    f"Missing required provider API key(s) for active models: {missing_str}."
                )

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load and cache the singleton ``Settings`` instance for the running process.

    Returns:
        Settings: Cached validated configuration loaded from environment variables.
    """
    return Settings()
