"""Structured past-exam question batch extraction agent backed by ``LLMGateway``.

Implements Section 2.2 of ``docs/specs/06-agentic-architecture-and-llm-ops.md``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, Field

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.protocol import LLMGateway, LLMResponse, StructuredLLMRequest
from scholia.ai.prompts.loader import load_prompt
from scholia.modules.ingestion.chunkers.past_exam_segmenter import SegmentedQuestion

PAST_QUESTION_EXTRACTOR_ROLE = "past_question_extractor"
PAST_QUESTION_EXTRACTOR_PROMPT_VERSION = "past_question_extractor:v1"
PAST_QUESTION_EXTRACTOR_MAX_TOKENS = 4096


class ExtractedOptionDraft(BaseModel):
    """Single multiple-choice option extracted from a past exam.

    Attributes:
        label (str): Single uppercase option letter ``A`` through ``E``.
        text (str): Cleaned option statement text.
    """

    label: str = Field(pattern=r"^[A-E]$")
    text: str = Field(min_length=1)


class ExtractedPastQuestionDraft(BaseModel):
    """Normalized past exam question ready for relational storage and atomic indexing.

    Attributes:
        question_number (str | None): Original question number in the booklet.
        question_type (Literal["multiple_choice", "true_false"]): Canonical item format.
        stem (str): Complete self-contained stem (including any shared passage context).
        options (list[ExtractedOptionDraft]): Multiple-choice alternatives (empty for true/false).
        correct_answer (str | None): Official answer (``A``-``E``, ``TRUE``, ``FALSE``, or
            ``None``).
        has_visual_dependency (bool): Whether the item requires an image/chart/figure to answer.
        page_number (int | None): 1-based page number where the question starts.
    """

    question_number: str | None = None
    question_type: Literal["multiple_choice", "true_false"]
    stem: str = Field(min_length=10)
    options: list[ExtractedOptionDraft] = Field(default_factory=list)
    correct_answer: str | None = None
    has_visual_dependency: bool = False
    page_number: int | None = None


class ExtractedQuestionBatchOutput(BaseModel):
    """Batch output emitted by ``PastQuestionExtractorAgent``.

    Attributes:
        questions (list[ExtractedPastQuestionDraft]): Normalized questions in booklet order.
    """

    questions: list[ExtractedPastQuestionDraft]


def _render_batch_user_prompt(
    batch: Sequence[SegmentedQuestion],
    answer_key_slice: Mapping[str, str | None],
) -> str:
    """Build deterministic prompt payload pairing segmented questions with their answer slice."""
    blocks: list[str] = []
    for item in batch:
        q_label = item.question_number or "unknown"
        has_imgs = "yes" if item.derived_image_keys else "no"
        blocks.append(
            f"[QUESTION_NUMBER: {q_label} | PAGE: {item.page_number} | "
            f"PAGE_HAS_FIGURES: {has_imgs}]\n{item.raw_text}"
        )

    key_json = json.dumps(
        dict(sorted(answer_key_slice.items())), ensure_ascii=False, sort_keys=True
    )
    return (
        "Normalize the following batch of segmented past-exam questions and pair them with "
        "the official answer key slice.\n\n"
        f"OFFICIAL_ANSWER_KEY_SLICE: {key_json}\n\n" + "\n\n---\n\n".join(blocks)
    )


class PastQuestionExtractorAgent:
    """Deterministic fast-tier agent normalizing past-exam question batches via ``LLMGateway``."""

    def __init__(self, llm_gateway: LLMGateway) -> None:
        """Initialize the past-question extractor agent.

        Args:
            llm_gateway (LLMGateway): Abstract LLM gateway handling routing, cache, and budget.
        """
        self._llm = llm_gateway
        self._system_prompt = load_prompt("v1", "past_question_extractor")

    async def extract_batch(
        self,
        batch: Sequence[SegmentedQuestion],
        answer_key_slice: Mapping[str, str | None],
        *,
        context: UsageContext,
    ) -> tuple[LLMResponse[ExtractedQuestionBatchOutput], list[dict[str, str]]]:
        """Normalize a batch of 5-10 segmented past-exam questions into structured records.

        Args:
            batch (Sequence[SegmentedQuestion]): Ordered slice of segmented raw questions.
            answer_key_slice (Mapping[str, str | None]): Official answer key entries covering
                the question numbers in ``batch``.
            context (UsageContext): Accounting correlation context.

        Returns:
            tuple[LLMResponse[ExtractedQuestionBatchOutput], list[dict[str, str]]]: Validated
                batch output and raw prompt messages for ``agent_execution_traces``.
        """
        user_prompt = _render_batch_user_prompt(batch, answer_key_slice)
        cache_seed = hashlib.sha256(user_prompt.encode("utf-8")).hexdigest()

        agent_context = UsageContext(
            owner_id=context.owner_id,
            exam_id=context.exam_id,
            job_id=context.job_id,
            agent_role=PAST_QUESTION_EXTRACTOR_ROLE,
            prompt_version=PAST_QUESTION_EXTRACTOR_PROMPT_VERSION,
        )
        request: StructuredLLMRequest[ExtractedQuestionBatchOutput] = StructuredLLMRequest(
            tier="fast",
            system_prompt=self._system_prompt,
            user_prompt=user_prompt,
            max_tokens=PAST_QUESTION_EXTRACTOR_MAX_TOKENS,
            temperature=0.0,
            cache_key_seed=cache_seed,
        )
        raw_messages = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        response = await self._llm.complete_structured(
            request,
            ExtractedQuestionBatchOutput,
            context=agent_context,
        )
        return response, raw_messages
