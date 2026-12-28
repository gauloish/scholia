"""Question generation agent producing grounded questions with verifiable scholia.

Implements Section 2.3 of ``docs/specs/06-agentic-architecture-and-llm-ops.md``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.protocol import LLMGateway, LLMResponse, StructuredLLMRequest
from scholia.ai.prompts.loader import load_prompt

QUESTION_GENERATOR_ROLE = "question_generator"
QUESTION_GENERATOR_PROMPT_VERSION = "question_generator:v1"
QUESTION_GENERATOR_MAX_TOKENS = 2500
QUESTION_GENERATOR_TEMPERATURE = 0.4


class GeneratedOptionDraft(BaseModel):
    """Option with mandatory scholium explanation for multiple-choice or true/false items.

    Attributes:
        label (str): Option label (``A``-``E``, ``TRUE``, or ``FALSE``).
        text (str): Option statement text in the exam's ``target_language``.
        explanation (str): Grounded justification explaining why this option is right or wrong.
    """

    label: str = Field(pattern=r"^([A-E]|TRUE|FALSE)$")
    text: str = Field(min_length=1)
    explanation: str = Field(min_length=15)


class CitationDraft(BaseModel):
    """Verifiable bibliographic reference bound to a retrieved document chunk.

    Attributes:
        chunk_id (UUID): Canonical ``document_chunks.id`` from the retrieved bibliography set.
        option_label (str): Option label supported by this citation, or ``"GENERAL"``.
        quoted_excerpt (str): Verbatim or near-verbatim excerpt taken from the referenced chunk.
    """

    chunk_id: UUID
    option_label: str = Field(pattern=r"^([A-E]|TRUE|FALSE|GENERAL)$")
    quoted_excerpt: str = Field(min_length=15, max_length=600)


class GeneratedQuestionDraft(BaseModel):
    """Complete newly generated exam question with verifiable bibliographic scholia.

    Attributes:
        question_type (Literal["multiple_choice", "true_false"]): Generated question format.
        difficulty (Literal["easy", "medium", "hard"]): Target difficulty level.
        stem (str): Complete self-contained question stem in Markdown/LaTeX.
        options (list[GeneratedOptionDraft]): Structured options with per-option explanations.
        correct_answer (str): Canonical unique answer (``A``-``E``, ``TRUE``, or ``FALSE``).
        general_scholium (str): Overall bibliographic commentary synthesizing the solution.
        citations (list[CitationDraft]): One or more verifiable source chunk citations.
    """

    question_type: Literal["multiple_choice", "true_false"]
    difficulty: Literal["easy", "medium", "hard"]
    stem: str = Field(min_length=20)
    options: list[GeneratedOptionDraft] = Field(min_length=2, max_length=5)
    correct_answer: str = Field(pattern=r"^([A-E]|TRUE|FALSE)$")
    general_scholium: str = Field(min_length=30)
    citations: list[CitationDraft] = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class BibliographyChunkContext:
    """Verified bibliographic chunk injected into the generator and critic prompts.

    Attributes:
        chunk_id (UUID): Canonical ``document_chunks.id`` verified active in PostgreSQL.
        content (str): Full verbatim chunk text.
        work_title (str): Source work title for scholia display.
        author (str | None): Optional author name.
        chapter (str | None): Optional chapter title.
        section (str | None): Optional section title.
        page_start (int | None): Optional 1-based starting page number.
        page_end (int | None): Optional 1-based ending page number.
        rrf_score (float): Hybrid RRF retrieval relevance score for execution traces.
    """

    chunk_id: UUID
    content: str
    work_title: str
    author: str | None = None
    chapter: str | None = None
    section: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    rrf_score: float = 0.0

    def format_header(self) -> str:
        """Render the rigid citation header required by ``06`` (§2.3).

        Returns:
            str: Formatted header ``[CHUNK_ID: <uuid> | Work: ... | Chapter: ... | Pages: ...]``.
        """
        chapter_str = self.chapter or "N/A"
        if self.page_start is not None and self.page_end is not None:
            pages_str = f"{self.page_start}-{self.page_end}"
        elif self.page_start is not None:
            pages_str = str(self.page_start)
        else:
            pages_str = "N/A"
        return (
            f"[CHUNK_ID: {self.chunk_id} | Work: {self.work_title} | "
            f"Chapter: {chapter_str} | Pages: {pages_str}]"
        )

    def to_trace_dict(self) -> dict[str, Any]:
        """Serialize retrieval provenance for ``agent_execution_traces.retrieved_chunks_json``."""
        return {
            "chunk_id": str(self.chunk_id),
            "rrf_score": round(self.rrf_score, 6),
            "work_title": self.work_title,
            "page_start": self.page_start,
        }


@dataclass(frozen=True, slots=True)
class FewShotExampleContext:
    """Active past-exam question injected strictly as stylistic few-shot inspiration.

    Attributes:
        question_id (UUID): Canonical ``past_questions.id`` recorded in trace metadata.
        stem (str): Past question stem.
        options (list[dict[str, Any]]): Formatted option dicts (``label``, ``text``).
        correct_answer (str | None): Official answer key.
        board (str | None): Examination board name.
        exam_year (int | None): Administration year.
    """

    question_id: UUID
    stem: str
    options: list[dict[str, Any]] = field(default_factory=list)
    correct_answer: str | None = None
    board: str | None = None
    exam_year: int | None = None


@dataclass(frozen=True, slots=True)
class QuestionGenerationInput:
    """Deterministic prompt input payload assembled by ``SimulationGenerationWorkflow``.

    Attributes:
        target_language (str): BCP 47 target language from ``exam.language`` (e.g., ``"pt-BR"``).
        board (str | None): Target examination board style (e.g., ``"FGV"``, ``"Cebraspe"``).
        question_format (Literal["multiple_choice", "true_false"]): Required item format.
        options_count (int): Required option count for ``multiple_choice`` (``4`` or ``5``).
        difficulty (Literal["easy", "medium", "hard"]): Target difficulty for this slot.
        topic_path (str): Full hierarchical syllabus path (``Discipline > Topic > Subtopic``).
        chunks (Sequence[BibliographyChunkContext]): Retrieved active bibliographic chunks.
        few_shot_examples (Sequence[FewShotExampleContext]): Up to 3 stylistic past examples.
        previous_stems (Sequence[str]): Short summaries of stems already approved in this run.
        refinement_feedback (Sequence[str]): Deterministic/critic feedback from prior round.
    """

    target_language: str
    board: str | None
    question_format: Literal["multiple_choice", "true_false"]
    options_count: int
    difficulty: Literal["easy", "medium", "hard"]
    topic_path: str
    chunks: Sequence[BibliographyChunkContext]
    few_shot_examples: Sequence[FewShotExampleContext] = ()
    previous_stems: Sequence[str] = ()
    refinement_feedback: Sequence[str] = ()


def render_generator_user_prompt(payload: QuestionGenerationInput) -> str:
    """Render all deterministic inputs into the structured user prompt for question generation.

    Args:
        payload (QuestionGenerationInput): Assembled generation specification and RAG context.

    Returns:
        str: Formatted prompt containing metadata, rigid chunk headers, few-shots, and feedback.
    """
    board_label = payload.board.strip() if payload.board and payload.board.strip() else "General"
    lines: list[str] = [
        "GENERATION_PARAMETERS:",
        f"- target_language: {payload.target_language}",
        f"- board: {board_label}",
        f"- question_format: {payload.question_format}",
        f"- options_count: {payload.options_count}",
        f"- difficulty: {payload.difficulty}",
        f"- syllabus_topic_path: {payload.topic_path}",
        "",
        "RETRIEVED_BIBLIOGRAPHIC_CHUNKS:",
    ]

    for chunk in payload.chunks:
        lines.append(chunk.format_header())
        lines.append(chunk.content.strip())
        lines.append("")

    if payload.few_shot_examples:
        lines.append("FEW_SHOT_PAST_EXAM_STYLE_EXAMPLES (inspiration only; do not copy):")
        for idx, example in enumerate(payload.few_shot_examples, start=1):
            meta = f"{example.board or 'Exam'} {example.exam_year or ''}".strip()
            lines.append(f"Example {idx} ({meta}):")
            lines.append(example.stem.strip())
            for opt in example.options:
                label = str(opt.get("label", "")).strip()
                text = str(opt.get("text", "")).strip()
                if label and text:
                    lines.append(f"  {label}) {text}")
            if example.correct_answer:
                lines.append(f"  Answer: {example.correct_answer}")
            lines.append("")

    if payload.previous_stems:
        lines.append("PREVIOUSLY_APPROVED_STEMS (avoid repeating topic angle or wording):")
        for idx, stem in enumerate(payload.previous_stems, start=1):
            preview = " ".join(stem.split())[:220]
            lines.append(f"{idx}. {preview}")
        lines.append("")

    if payload.refinement_feedback:
        lines.append("REFINEMENT_FEEDBACK (fix ALL issues below in your revised draft):")
        for idx, item in enumerate(payload.refinement_feedback, start=1):
            lines.append(f"{idx}. {item}")
        lines.append("")

    return "\n".join(lines).strip()


class QuestionGeneratorAgent:
    """Strong-tier agent generating novel exam questions strictly grounded in retrieved chunks."""

    def __init__(self, llm_gateway: LLMGateway) -> None:
        """Initialize the question generator agent.

        Args:
            llm_gateway (LLMGateway): Abstract LLM gateway handling routing and cost caps.
        """
        self._llm = llm_gateway
        self._system_prompt = load_prompt("v1", "question_generator")

    async def generate(
        self,
        payload: QuestionGenerationInput,
        *,
        context: UsageContext,
    ) -> tuple[LLMResponse[GeneratedQuestionDraft], list[dict[str, str]]]:
        """Generate one candidate ``GeneratedQuestionDraft`` without response caching.

        Args:
            payload (QuestionGenerationInput): Topic, format, chunks, few-shots, and feedback.
            context (UsageContext): Accounting correlation metadata.

        Returns:
            tuple[LLMResponse[GeneratedQuestionDraft], list[dict[str, str]]]: Validated draft
                response and raw prompt messages for ``agent_execution_traces``.
        """
        user_prompt = render_generator_user_prompt(payload)
        agent_context = UsageContext(
            owner_id=context.owner_id,
            exam_id=context.exam_id,
            job_id=context.job_id,
            agent_role=QUESTION_GENERATOR_ROLE,
            prompt_version=QUESTION_GENERATOR_PROMPT_VERSION,
        )
        request: StructuredLLMRequest[GeneratedQuestionDraft] = StructuredLLMRequest(
            tier="strong",
            system_prompt=self._system_prompt,
            user_prompt=user_prompt,
            max_tokens=QUESTION_GENERATOR_MAX_TOKENS,
            temperature=QUESTION_GENERATOR_TEMPERATURE,
            cache_key_seed=None,
        )
        raw_messages = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        response = await self._llm.complete_structured(
            request,
            GeneratedQuestionDraft,
            context=agent_context,
        )
        return response, raw_messages
