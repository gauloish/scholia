"""Deterministic metric helpers and JSON/Markdown local reporting for offline evaluations.

Implements the quality gates and local report specification from
``docs/specs/07-engineering-governance-and-testing.md`` (Section 8).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from evals.dataset_loader import GoldenRetrievalCase

REPORTS_DIR = Path(__file__).resolve().parent / "reports"

THRESHOLD_CITATION_FAITHFULNESS = 0.90
THRESHOLD_SYLLABUS_ALIGNMENT = 0.90
THRESHOLD_ANSWER_UNIQUENESS = 0.90
THRESHOLD_RETRIEVAL_RECALL_AT_6 = 0.85

_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True, slots=True)
class MetricResult:
    """Single evaluated quality metric outcome for a retrieval or generation case.

    Attributes:
        name (str): Canonical metric display name (e.g., ``"Citation Faithfulness"``).
        score (float): Normalized metric score in ``[0.0, 1.0]``.
        threshold (float): Target pass threshold defined by Spec ``07`` Section 8.
        passed (bool): Whether ``score >= threshold`` and metric evaluation succeeded.
        reason (str | None): Optional judge rationale or diagnostic explanation.
    """

    name: str
    score: float
    threshold: float
    passed: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class EvalCaseReport:
    """Aggregated evaluation outcome for a single retrieval query or generated question.

    Attributes:
        case_id (str): Stable identifier of the evaluated case.
        category (str): Case group (``"retrieval"`` or ``"generation"``).
        language (str): BCP 47 target language (``"pt-BR"`` or ``"en-US"``).
        passed (bool): ``True`` when every metric attached to this case passed.
        metrics (list[MetricResult]): Individual metric scores evaluated on this case.
        details (dict[str, Any]): Additional diagnostic payload (topic path, stem, retrieved IDs).
    """

    case_id: str
    category: str
    language: str
    passed: bool
    metrics: list[MetricResult]
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EvalSuiteReport:
    """Complete offline evaluation suite summary persisted to JSON and Markdown.

    Attributes:
        dataset_version (str): Golden Dataset version evaluated (e.g., ``"v1"``).
        prompt_version (str): Active prompt/rubric version tag (e.g., ``"v1"``).
        generated_at_utc (str): ISO-8601 UTC timestamp when the report was generated.
        models (dict[str, str]): Mapping of logical roles (``embedding``, ``strong``, ``critic``,
            ``judge``) to resolved provider/model identifiers.
        total_cost_usd (Decimal): Cumulative estimated USD spend across the entire eval run.
        metric_averages (dict[str, float]): Mean score per metric name across all cases.
        cases (list[EvalCaseReport]): Ordered per-case metric outcomes and diagnostics.
        passed (bool): Overall suite pass flag (``True`` if every case passed).
    """

    dataset_version: str
    prompt_version: str
    generated_at_utc: str
    models: dict[str, str]
    total_cost_usd: Decimal
    metric_averages: dict[str, float]
    cases: list[EvalCaseReport]
    passed: bool


def compute_deterministic_recall_at_k(
    cases: Sequence[GoldenRetrievalCase],
    retrieved_texts_by_case_id: Mapping[str, Sequence[str]],
    *,
    k: int = 6,
) -> tuple[float, dict[str, bool]]:
    """Compute deterministic Recall@k over Golden Dataset ground-truth substrings.

    A retrieval case counts as a hit (``True``) if and only if every required substring in
    ``case.expected_substrings`` appears (case-insensitively) within the concatenated top-``k``
    retrieved chunk contents for that case.

    Args:
        cases (Sequence[GoldenRetrievalCase]): Ground-truth retrieval cases to score.
        retrieved_texts_by_case_id (Mapping[str, Sequence[str]]): Map from ``case.id`` to ordered
            retrieved chunk contents.
        k (int, optional): Cutoff rank evaluated. Defaults to ``6``.

    Returns:
        tuple[float, dict[str, bool]]: Tuple ``(mean_recall, per_case_hits)`` where
            ``mean_recall`` is in ``[0.0, 1.0]``.

    Raises:
        ValueError: If ``cases`` is empty or ``k <= 0``.
    """
    if not cases:
        raise ValueError("At least one GoldenRetrievalCase is required to compute Recall@k.")
    if k <= 0:
        raise ValueError(f"k must be positive, got {k}.")

    hits: dict[str, bool] = {}
    for case in cases:
        top_k_texts = list(retrieved_texts_by_case_id.get(case.id, ()))[:k]
        combined_lower = "\n".join(top_k_texts).lower()
        hits[case.id] = all(sub.lower() in combined_lower for sub in case.expected_substrings)

    hit_count = sum(1 for matched in hits.values() if matched)
    return hit_count / len(cases), hits


def aggregate_metric_averages(cases: Sequence[EvalCaseReport]) -> dict[str, float]:
    """Compute average score per metric name across all evaluated cases.

    Args:
        cases (Sequence[EvalCaseReport]): Evaluated case reports containing metric results.

    Returns:
        dict[str, float]: Ordered dictionary mapping metric names to rounded 4-decimal averages.
    """
    buckets: dict[str, list[float]] = defaultdict(list)
    for case in cases:
        for metric in case.metrics:
            buckets[metric.name].append(metric.score)

    return {name: round(sum(scores) / len(scores), 4) for name, scores in buckets.items() if scores}


def build_suite_report(
    *,
    dataset_version: str,
    prompt_version: str,
    models: dict[str, str],
    total_cost_usd: Decimal,
    cases: Sequence[EvalCaseReport],
    generated_at: datetime | None = None,
) -> EvalSuiteReport:
    """Assemble an immutable ``EvalSuiteReport`` with computed averages and overall verdict.

    Args:
        dataset_version (str): Golden Dataset version identifier.
        prompt_version (str): Prompt bundle version identifier.
        models (dict[str, str]): Active models used during evaluation.
        total_cost_usd (Decimal): Cumulative estimated USD spend for the run.
        cases (Sequence[EvalCaseReport]): Collected retrieval and generation case reports.
        generated_at (datetime | None, optional): Explicit UTC timestamp override for tests.
            Defaults to ``datetime.now(UTC)``.

    Returns:
        EvalSuiteReport: Complete suite summary ready for JSON/Markdown serialization.
    """
    now_utc = generated_at if generated_at is not None else datetime.now(UTC)
    case_list = list(cases)
    averages = aggregate_metric_averages(case_list)
    overall_passed = bool(case_list) and all(case.passed for case in case_list)
    return EvalSuiteReport(
        dataset_version=dataset_version,
        prompt_version=prompt_version,
        generated_at_utc=now_utc.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        models=dict(models),
        total_cost_usd=total_cost_usd,
        metric_averages=averages,
        cases=case_list,
        passed=overall_passed,
    )


def _sanitize_filename_token(token: str) -> str:
    """Sanitize a prompt version tag into a filesystem-safe filename segment."""
    cleaned = _FILENAME_SAFE_RE.sub("-", token.strip()).strip("-")
    return cleaned or "v1"


def render_markdown_summary(report: EvalSuiteReport) -> str:
    """Render an ``EvalSuiteReport`` into a concise human-readable Markdown report.

    Args:
        report (EvalSuiteReport): Completed suite report to format.

    Returns:
        str: Markdown document containing run metadata, metric averages, cost, and failures.
    """
    status_label = "PASS" if report.passed else "FAIL"
    lines: list[str] = [
        f"# Scholia Offline Evaluation Report ({status_label})",
        "",
        f"- **Dataset Version:** `{report.dataset_version}`",
        f"- **Prompt Version:** `{report.prompt_version}`",
        f"- **Generated At (UTC):** `{report.generated_at_utc}`",
        f"- **Estimated Total Cost (USD):** `${report.total_cost_usd:.6f}`",
        f"- **Total Cases:** `{len(report.cases)}`",
        "",
        "## Models",
        "",
        "| Role | Model |",
        "| :--- | :--- |",
    ]
    for role, model_name in sorted(report.models.items()):
        lines.append(f"| `{role}` | `{model_name}` |")

    lines.extend(
        [
            "",
            "## Metric Averages",
            "",
            "| Metric | Average Score |",
            "| :--- | :---: |",
        ]
    )
    for metric_name, avg_score in report.metric_averages.items():
        lines.append(f"| {metric_name} | `{avg_score:.4f}` |")

    lines.extend(
        [
            "",
            "## Case Breakdown",
            "",
            "| Case ID | Category | Language | Status | Metrics |",
            "| :--- | :--- | :---: | :---: | :--- |",
        ]
    )
    for case in report.cases:
        case_status = "PASS" if case.passed else "FAIL"
        metric_summary = ", ".join(
            f"{m.name}={m.score:.2f} ({'ok' if m.passed else 'fail'})" for m in case.metrics
        )
        lines.append(
            f"| `{case.case_id}` | `{case.category}` | `{case.language}` | "
            f"{case_status} | {metric_summary} |"
        )

    failed_cases = [case for case in report.cases if not case.passed]
    if failed_cases:
        lines.extend(["", "## Detailed Failures", ""])
        for case in failed_cases:
            lines.append(f"### `{case.case_id}` ({case.category}, `{case.language}`)")
            for metric in case.metrics:
                if not metric.passed:
                    reason_text = metric.reason or "No judge rationale recorded."
                    lines.append(
                        f"- **{metric.name}**: score `{metric.score:.4f}` < threshold "
                        f"`{metric.threshold:.2f}` — {reason_text}"
                    )
            lines.append("")

    return "\n".join(lines).strip() + "\n"


def write_eval_reports(
    report: EvalSuiteReport,
    *,
    reports_dir: Path | None = None,
    timestamp_slug: str | None = None,
) -> tuple[Path, Path]:
    """Persist ``report`` as paired JSON and Markdown files in ``backend/evals/reports/``.

    Files follow the canonical naming convention from ``docs/specs/07`` Section 8:
    ``eval_<timestamp>_<prompt_version>.json`` and ``eval_<timestamp>_<prompt_version>.md``.

    Args:
        report (EvalSuiteReport): Completed suite report to serialize.
        reports_dir (Path | None, optional): Target output directory. Defaults to
            ``backend/evals/reports``.
        timestamp_slug (str | None, optional): Optional compact UTC timestamp string
            (e.g., ``"20261228T183000Z"``) for deterministic tests.

    Returns:
        tuple[Path, Path]: Paths to the written ``(json_path, markdown_path)`` files.
    """
    out_dir = reports_dir if reports_dir is not None else REPORTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    slug = (
        timestamp_slug
        if timestamp_slug is not None
        else datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    )
    prompt_token = _sanitize_filename_token(report.prompt_version)
    stem = f"eval_{slug}_{prompt_token}"

    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"

    payload = asdict(report)
    payload["total_cost_usd"] = f"{report.total_cost_usd:.6f}"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_markdown_summary(report), encoding="utf-8")

    return json_path, md_path
