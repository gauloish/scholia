"""Independent question critic agent auditing syllabus alignment, answer uniqueness, and scholia.

Implements Section 2.4 of ``docs/specs/06-agentic-architecture-and-llm-ops.md``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from scholia.ai.agents.generator import (
    BibliographyChunkContext,
    GeneratedQuestionDraft,
)
from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.protocol import LLMGateway, LLMResponse, StructuredLLMRequest
from scholia.ai.prompts.loader import load_prompt

QUESTION_CRITIC_ROLE = "question_critic"
QUESTION_CRITIC_PROMPT_VERSION = "question_critic:v1"
QUESTION_CRITIC_MAX_TOKENS = 1500


class CriticIssue(BaseModel):
    """Specific actionable defect identified by ``QuestionCriticAgent``.

    Attributes:
        severity (Literal["blocking", "minor"]): Whether the issue prevents acceptance.
        field (Literal["stem", "options", "correct_answer", "citations", "scholium", "syllabus"]):
            Target draft field needing revision.
        reason (str): Concise explanation of why the field failed inspection.
        fix_instruction (str): Concrete instruction guiding the next refinement round.
    """

    severity: Literal["blocking", "minor"]
    field: Literal["stem", "options", "correct_answer", "citations", "scholium", "syllabus"]
    reason: str = Field(min_length=10)
    fix_instruction: str = Field(min_length=10)


class CriticVerdict(BaseModel):
    """Structured quality audit verdict governing acceptance or refinement.

    Attributes:
        syllabus_alignment_ok (bool): Whether the question accurately tests the target topic.
        single_unambiguous_answer_ok (bool): Whether exactly one answer is unambiguously correct.
        scholia_faithfulness_ok (bool): Whether explanations/citations match the source chunks.
        language_and_style_ok (bool): Whether language, Markdown/LaTeX, and tone meet standards.
        approved (bool): LLM-reported approval flag (always cross-checked in Python code).
        issues (list[CriticIssue]): Actionable blocking and minor defects discovered.
    """

    syllabus_alignment_ok: bool
    single_unambiguous_answer_ok: bool
    scholia_faithfulness_ok: bool
    language_and_style_ok: bool
    approved: bool
    issues: list[CriticIssue] = Field(default_factory=list)


def is_verdict_approved(verdict: CriticVerdict) -> bool:
    """Enforce the strict programmatic approval rule over ``CriticVerdict`` (``06`` §2.4).

    Never trusts ``verdict.approved`` alone: requires all four audit dimensions to be ``True``
    and zero ``blocking`` issues in ``verdict.issues``.

    Args:
        verdict (CriticVerdict): Structured verdict emitted by ``QuestionCriticAgent``.

    Returns:
        bool: ``True`` if and only if the candidate question passes every critic gate.
    """
    if not (
        verdict.approved
        and verdict.syllabus_alignment_ok
        and verdict.single_unambiguous_answer_ok
        and verdict.scholia_faithfulness_ok
        and verdict.language_and_style_ok
    ):
        return False
    return not any(issue.severity == "blocking" for issue in verdict.issues)


def format_critic_feedback(verdict: CriticVerdict) -> list[str]:
    """Convert a rejected ``CriticVerdict`` into actionable feedback strings for refinement.

    Args:
        verdict (CriticVerdict): Rejected critic verdict.

    Returns:
        list[str]: Ordered list of human-readable refinement instructions.
    """
    feedback: list[str] = []
    for issue in verdict.issues:
        feedback.append(
            f"[Critic {issue.severity.upper()} - {issue.field}] "
            f"{issue.reason} Fix: {issue.fix_instruction}"
        )

    if not feedback:
        failed_dims: list[str] = []
        if not verdict.syllabus_alignment_ok:
            failed_dims.append("syllabus alignment")
        if not verdict.single_unambiguous_answer_ok:
            failed_dims.append("single unambiguous answer")
        if not verdict.scholia_faithfulness_ok:
            failed_dims.append("scholia faithfulness to source chunks")
        if not verdict.language_and_style_ok:
            failed_dims.append("target language and exam style")
        dims_str = ", ".join(failed_dims) if failed_dims else "overall quality"
        feedback.append(
            f"[Critic BLOCKING] Draft rejected on {dims_str}; revise stem, options, "
            "and citations to strictly satisfy all four quality gates."
        )

    return feedback


def render_critic_user_prompt(
    *,
    draft: GeneratedQuestionDraft,
    topic_path: str,
    target_language: str,
    difficulty: str,
    chunks: Sequence[BibliographyChunkContext],
) -> str:
    """Render the audit prompt pairing the candidate draft with exact source chunks.

    Args:
        draft (GeneratedQuestionDraft): Candidate question draft to audit.
        topic_path (str): Required syllabus topic path.
        target_language (str): Required BCP 47 output language.
        difficulty (str): Target difficulty level.
        chunks (Sequence[BibliographyChunkContext]): Ground-truth retrieved chunks.

    Returns:
        str: Formatted critic user prompt.
    """
    lines: list[str] = [
        "AUDIT_CONTEXT:",
        f"- target_language: {target_language}",
        f"- difficulty: {difficulty}",
        f"- syllabus_topic_path: {topic_path}",
        "",
        "SOURCE_BIBLIOGRAPHIC_CHUNKS:",
    ]
    for chunk in chunks:
        lines.append(chunk.format_header())
        lines.append(chunk.content.strip())
        lines.append("")

    lines.append("CANDIDATE_QUESTION_DRAFT_JSON:")
    lines.append(json.dumps(draft.model_dump(mode="json"), ensure_ascii=False, indent=2))
    return "\n".join(lines).strip()


class QuestionCriticAgent:
    """Critic-tier agent auditing candidate questions against source chunks and syllabus."""

    def __init__(self, llm_gateway: LLMGateway) -> None:
        """Initialize the question critic agent.

        Args:
            llm_gateway (LLMGateway): Abstract LLM gateway routing to the ``critic`` tier.
        """
        self._llm = llm_gateway
        self._system_prompt = load_prompt("v1", "question_critic")

    async def audit(
        self,
        *,
        draft: GeneratedQuestionDraft,
        topic_path: str,
        target_language: str,
        difficulty: str,
        chunks: Sequence[BibliographyChunkContext],
        context: UsageContext,
    ) -> tuple[LLMResponse[CriticVerdict], list[dict[str, str]]]:
        """Audit a candidate ``GeneratedQuestionDraft`` and return a structured verdict.

        Args:
            draft (GeneratedQuestionDraft): Candidate question that passed programmatic checks.
            topic_path (str): Full syllabus path for alignment verification.
            target_language (str): Expected output language (e.g., ``"pt-BR"``).
            difficulty (str): Expected difficulty tier.
            chunks (Sequence[BibliographyChunkContext]): Retrieved bibliographic chunks.
            context (UsageContext): Accounting correlation metadata.

        Returns:
            tuple[LLMResponse[CriticVerdict], list[dict[str, str]]]: Structured audit verdict
                and raw prompt messages for ``agent_execution_traces``.
        """
        user_prompt = render_critic_user_prompt(
            draft=draft,
            topic_path=topic_path,
            target_language=target_language,
            difficulty=difficulty,
            chunks=chunks,
        )
        agent_context = UsageContext(
            owner_id=context.owner_id,
            exam_id=context.exam_id,
            job_id=context.job_id,
            agent_role=QUESTION_CRITIC_ROLE,
            prompt_version=QUESTION_CRITIC_PROMPT_VERSION,
        )
        request: StructuredLLMRequest[CriticVerdict] = StructuredLLMRequest(
            tier="critic",
            system_prompt=self._system_prompt,
            user_prompt=user_prompt,
            max_tokens=QUESTION_CRITIC_MAX_TOKENS,
            temperature=0.0,
            cache_key_seed=None,
        )
        raw_messages = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        response = await self._llm.complete_structured(
            request,
            CriticVerdict,
            context=agent_context,
        )
        return response, raw_messages
