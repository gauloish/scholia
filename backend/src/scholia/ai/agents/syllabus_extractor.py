"""Structured syllabus tree extraction agent backed by ``LLMGateway``.

Implements Section 2.1 of ``docs/specs/06-agentic-architecture-and-llm-ops.md``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

from pydantic import BaseModel, Field

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.protocol import LLMGateway, LLMResponse, StructuredLLMRequest
from scholia.ai.prompts.loader import load_prompt
from scholia.modules.ingestion.parsers.protocol import ParsedPage

SYLLABUS_EXTRACTOR_ROLE = "syllabus_extractor"
SYLLABUS_EXTRACTOR_PROMPT_VERSION = "syllabus_extractor:v1"
SYLLABUS_EXTRACTOR_MAX_TOKENS = 4096


class SyllabusNodeDraft(BaseModel):
    """Single hierarchical syllabus node emitted by ``SyllabusExtractorAgent``.

    Attributes:
        code (str | None): Optional hierarchical numbering code (e.g., ``"1.2"``).
        title (str): Topic or discipline title (2..300 characters).
        description (str | None): Optional detailed syllabus scope or legal references.
        children (list[SyllabusNodeDraft]): Nested child subtopics.
    """

    code: str | None = Field(default=None, max_length=40)
    title: str = Field(min_length=2, max_length=300)
    description: str | None = None
    children: list[SyllabusNodeDraft] = Field(default_factory=list)


class SyllabusTreeOutput(BaseModel):
    """Root structured output containing top-level syllabus disciplines and nested topics.

    Attributes:
        topics (list[SyllabusNodeDraft]): Non-empty list of top-level syllabus branches.
    """

    topics: list[SyllabusNodeDraft] = Field(min_length=1)


def _render_syllabus_user_prompt(pages: Sequence[ParsedPage]) -> str:
    """Format parsed syllabus pages into a deterministic user prompt string."""
    sections = [
        f"--- PAGE {page.page_number} ---\n{page.markdown.strip()}"
        for page in pages
        if page.markdown.strip()
    ]
    joined = "\n\n".join(sections)
    return (
        "Extract the complete hierarchical study syllabus from the following official "
        "exam notice pages:\n\n"
        f"{joined}"
    )


class SyllabusExtractorAgent:
    """Deterministic fast-tier agent extracting hierarchical syllabus trees via ``LLMGateway``."""

    def __init__(self, llm_gateway: LLMGateway) -> None:
        """Initialize the syllabus extractor agent.

        Args:
            llm_gateway (LLMGateway): Abstract LLM gateway handling routing, cache, and budget.
        """
        self._llm = llm_gateway
        self._system_prompt = load_prompt("v1", "syllabus_extractor")

    async def extract(
        self,
        pages: Sequence[ParsedPage],
        *,
        context: UsageContext,
    ) -> tuple[LLMResponse[SyllabusTreeOutput], list[dict[str, str]]]:
        """Extract a structured ``SyllabusTreeOutput`` from parsed notice pages.

        Args:
            pages (Sequence[ParsedPage]): Selected syllabus pages to extract topics from.
            context (UsageContext): Accounting correlation context (``owner_id``, ``exam_id``,
                ``job_id``); ``agent_role`` and ``prompt_version`` are normalized automatically.

        Returns:
            tuple[LLMResponse[SyllabusTreeOutput], list[dict[str, str]]]: Validated structured
                response and raw prompt messages for ``agent_execution_traces``.
        """
        user_prompt = _render_syllabus_user_prompt(pages)
        cache_seed = hashlib.sha256(user_prompt.encode("utf-8")).hexdigest()

        agent_context = UsageContext(
            owner_id=context.owner_id,
            exam_id=context.exam_id,
            job_id=context.job_id,
            agent_role=SYLLABUS_EXTRACTOR_ROLE,
            prompt_version=SYLLABUS_EXTRACTOR_PROMPT_VERSION,
        )
        request: StructuredLLMRequest[SyllabusTreeOutput] = StructuredLLMRequest(
            tier="fast",
            system_prompt=self._system_prompt,
            user_prompt=user_prompt,
            max_tokens=SYLLABUS_EXTRACTOR_MAX_TOKENS,
            temperature=0.0,
            cache_key_seed=cache_seed,
        )
        raw_messages = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        response = await self._llm.complete_structured(
            request,
            SyllabusTreeOutput,
            context=agent_context,
        )
        return response, raw_messages
