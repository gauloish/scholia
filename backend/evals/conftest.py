"""Pytest fixtures and local report persistence for the offline DeepEval suite.

Loads configuration from the repository ``.env`` without requiring a live PostgreSQL
instance, guards against accidental execution without ``deepeval`` or live provider API
keys, and persists JSON + Markdown summaries to ``backend/evals/reports/`` at teardown.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from evals.dataset_loader import DEFAULT_DATASET_VERSION, GoldenDataset, load_golden_dataset
from evals.live_adapters import (
    EvalCostTracker,
    EvalLiteLLMEmbeddingService,
    EvalLiteLLMGateway,
    resolve_deepeval_judge_model,
)
from evals.reporting import EvalCaseReport, build_suite_report, write_eval_reports
from scholia.ai.agents.critic import QUESTION_CRITIC_PROMPT_VERSION
from scholia.ai.agents.generator import QUESTION_GENERATOR_PROMPT_VERSION
from scholia.core.config import PROVIDER_KEY_MAP, Settings

_REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class EvalSessionCollector:
    """Mutable session-wide accumulator collecting per-case eval metrics for final reporting.

    Attributes:
        dataset_version (str): Golden Dataset version under evaluation.
        prompt_version (str): Composite prompt version tag written into report filenames.
        models (dict[str, str]): Logical model tier mapping for the current run.
        cost_tracker (EvalCostTracker): Shared USD spend ledger.
        cases (list[EvalCaseReport]): Accumulated retrieval and generation case reports.
    """

    dataset_version: str
    prompt_version: str
    models: dict[str, str]
    cost_tracker: EvalCostTracker
    cases: list[EvalCaseReport] = field(default_factory=list)


def _load_eval_settings() -> Settings:
    """Load ``Settings`` from repository ``.env`` without requiring PostgreSQL credentials."""
    env_file = _REPO_ROOT / ".env"
    prev_app_env = os.environ.get("APP_ENV")
    os.environ["APP_ENV"] = "test"
    try:
        if env_file.is_file():
            return Settings(_env_file=env_file)
        return Settings()
    finally:
        if prev_app_env is None:
            os.environ.pop("APP_ENV", None)
        else:
            os.environ["APP_ENV"] = prev_app_env


def _missing_live_api_keys(settings: Settings) -> list[str]:
    """Return environment variable names missing for the active eval models."""
    needed_models = (
        settings.embedding_model,
        settings.llm_model_strong,
        settings.resolved_critic_model,
    )
    missing: list[str] = []
    for model in needed_models:
        for prefix, (attr_name, env_name) in PROVIDER_KEY_MAP.items():
            if model.startswith(prefix):
                secret = getattr(settings, attr_name)
                if (
                    secret is None or not secret.get_secret_value().strip()
                ) and env_name not in missing:
                    missing.append(env_name)
    return sorted(missing)


@pytest.fixture(scope="session")
def deepeval_module() -> Any:
    """Ensure ``deepeval`` is installed via ``uv run --group eval`` before running evals.

    Returns:
        Any: Imported ``deepeval`` package module.
    """
    return pytest.importorskip(
        "deepeval",
        reason="Offline evals require the isolated 'eval' dependency group (`task eval`).",
    )


@pytest.fixture(scope="session")
def eval_settings(deepeval_module: Any) -> Settings:
    """Load validated settings and verify required live provider API keys are configured.

    Args:
        deepeval_module (Any): Guard fixture ensuring ``deepeval`` is importable.

    Returns:
        Settings: Runtime configuration with active live provider credentials.
    """
    _ = deepeval_module
    settings = _load_eval_settings()
    missing = _missing_live_api_keys(settings)
    if missing:
        pytest.skip(
            "Skipping offline live evaluation: missing required API key(s) in .env/environment: "
            f"{', '.join(missing)}."
        )
    return settings


@pytest.fixture(scope="session")
def golden_dataset() -> GoldenDataset:
    """Load the versioned synthetic Golden Dataset v1.

    Returns:
        GoldenDataset: Loaded Golden Dataset bundle.
    """
    return load_golden_dataset(DEFAULT_DATASET_VERSION)


@pytest.fixture(scope="session")
def eval_cost_tracker(eval_settings: Settings) -> EvalCostTracker:
    """Create the session-wide in-memory USD cost tracker enforcing hard budget caps.

    Args:
        eval_settings (Settings): Validated eval settings carrying budget limits.

    Returns:
        EvalCostTracker: Shared spend accumulator across embeddings, generator, and critic.
    """
    return EvalCostTracker(
        daily_cap_usd=eval_settings.max_daily_cost_usd,
        job_cap_usd=eval_settings.max_cost_usd_per_job,
    )


@pytest.fixture(scope="session")
def eval_embedding_service(
    eval_settings: Settings,
    eval_cost_tracker: EvalCostTracker,
) -> EvalLiteLLMEmbeddingService:
    """Create a live LiteLLM embedding service for hybrid retrieval evaluation.

    Args:
        eval_settings (Settings): Validated runtime settings.
        eval_cost_tracker (EvalCostTracker): Shared USD cost tracker.

    Returns:
        EvalLiteLLMEmbeddingService: Live ``EmbeddingService`` adapter.
    """
    return EvalLiteLLMEmbeddingService(
        settings=eval_settings,
        cost_tracker=eval_cost_tracker,
    )


@pytest.fixture(scope="session")
def eval_llm_gateway(
    eval_settings: Settings,
    eval_cost_tracker: EvalCostTracker,
) -> EvalLiteLLMGateway:
    """Create a live LiteLLM gateway for production ``SimulationGenerationWorkflow`` runs.

    Args:
        eval_settings (Settings): Validated runtime settings.
        eval_cost_tracker (EvalCostTracker): Shared USD cost tracker.

    Returns:
        EvalLiteLLMGateway: Live ``LLMGateway`` adapter.
    """
    return EvalLiteLLMGateway(
        settings=eval_settings,
        cost_tracker=eval_cost_tracker,
    )


@pytest.fixture(scope="session")
def eval_judge_model(eval_settings: Settings) -> str:
    """Resolve the LLM-as-a-Judge model identifier for DeepEval metrics.

    Args:
        eval_settings (Settings): Validated runtime settings.

    Returns:
        str: Judge model name passed to DeepEval metrics.
    """
    return resolve_deepeval_judge_model(eval_settings)


@pytest.fixture(scope="session")
def eval_report_collector(
    eval_settings: Settings,
    golden_dataset: GoldenDataset,
    eval_cost_tracker: EvalCostTracker,
    eval_judge_model: str,
) -> Generator[EvalSessionCollector, None, None]:
    """Collect eval metrics across the pytest session and persist JSON + Markdown reports.

    Args:
        eval_settings (Settings): Active runtime settings.
        golden_dataset (GoldenDataset): Loaded Golden Dataset.
        eval_cost_tracker (EvalCostTracker): Shared USD cost accumulator.
        eval_judge_model (str): Resolved DeepEval LLM judge model.

    Yields:
        EvalSessionCollector: Mutable collector populated by eval test cases.
    """
    prompt_tag = f"{QUESTION_GENERATOR_PROMPT_VERSION}_{QUESTION_CRITIC_PROMPT_VERSION}".replace(
        "question_generator:", "gen-"
    ).replace("question_critic:", "critic-")
    collector = EvalSessionCollector(
        dataset_version=golden_dataset.version,
        prompt_version=prompt_tag,
        models={
            "embedding": eval_settings.embedding_model,
            "strong": eval_settings.llm_model_strong,
            "critic": eval_settings.resolved_critic_model,
            "judge": eval_judge_model,
        },
        cost_tracker=eval_cost_tracker,
    )
    yield collector

    if collector.cases:
        report = build_suite_report(
            dataset_version=collector.dataset_version,
            prompt_version=collector.prompt_version,
            models=collector.models,
            total_cost_usd=collector.cost_tracker.total_cost_usd,
            cases=collector.cases,
        )
        json_path, md_path = write_eval_reports(report)
        print(
            f"\n[scholia-eval] Saved offline evaluation reports:\n"
            f"  JSON: {json_path}\n"
            f"  MD:   {md_path}\n"
            f"  Total estimated cost (USD): ${report.total_cost_usd:.6f}"
        )
