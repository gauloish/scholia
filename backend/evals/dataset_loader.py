"""Loader and parser utilities for Scholia's versioned synthetic Golden Datasets.

Provides zero-network helpers shared by the offline DeepEval suite (``task eval``)
and deterministic ``$0`` CI validation tests without importing ``deepeval``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from scholia.modules.ingestion.chunkers.bibliography_chunker import (
    BibliographyChunkDraft,
    ChunkingConfig,
    chunk_bibliography_document,
)
from scholia.modules.ingestion.parsers.protocol import ParseOptions
from scholia.modules.ingestion.parsers.text_parser import parse_text_file

DEFAULT_DATASET_VERSION = "v1"
DATASETS_ROOT = Path(__file__).resolve().parent / "datasets"

_DISCIPLINE_HEADING_RE = re.compile(r"^##\s+\d+\.\s+(.+?)\s*$")
_TOPIC_BULLET_RE = re.compile(r"^-\s+\*\*(\d+(?:\.\d+)*)\*\*\s+(.+?)\s*$")


class GoldenRetrievalCase(BaseModel):
    """Ground-truth retrieval case mapping a syllabus query to expected bibliography evidence.

    Attributes:
        id (str): Unique stable identifier for the retrieval test case.
        topic_code (str): Syllabus leaf topic code (e.g., ``"1.2"`` or ``"2.3"``).
        language (str): BCP 47 language code of the query and target passage (``pt-BR``/``en-US``).
        query (str): Realistic retrieval query combining domain concepts and legal/technical terms.
        expected_chapter (str): Canonical chapter heading containing the reference passage.
        expected_substrings (list[str]): Substrings that must appear across top-k retrieved chunks.
    """

    id: str = Field(min_length=1)
    topic_code: str = Field(min_length=1)
    language: str = Field(pattern=r"^[a-z]{2}-[A-Z]{2}$")
    query: str = Field(min_length=5)
    expected_chapter: str = Field(min_length=3)
    expected_substrings: list[str] = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class GoldenTopic:
    """Normalized syllabus leaf topic parsed from a Golden Dataset ``syllabus.md``.

    Attributes:
        code (str): Hierarchical numeric code (e.g., ``"1.2"``).
        discipline (str): Parent discipline heading.
        title (str): Leaf topic title.
        topic_path (str): Canonical path ``"<discipline> > <code> <title>"``.
        language (str): Resolved BCP 47 language code (``"en-US"`` or ``"pt-BR"``).
    """

    code: str
    discipline: str
    title: str
    topic_path: str
    language: str


@dataclass(frozen=True, slots=True)
class GoldenDataset:
    """Loaded versioned synthetic Golden Dataset artifacts.

    Attributes:
        version (str): Dataset version directory name (e.g., ``"v1"``).
        root_dir (Path): Filesystem directory containing the dataset files.
        syllabus_markdown (str): Raw Markdown content of ``syllabus.md``.
        topics (list[GoldenTopic]): Parsed leaf syllabus topics.
        bibliography_files (list[Path]): Ordered paths to bibliographic Markdown sources.
        past_exam_path (Path): Path to ``past_exam.md``.
        answer_key_text (str): Raw text content of ``answer_key.txt``.
        retrieval_cases (list[GoldenRetrievalCase]): Validated retrieval ground-truth cases.
    """

    version: str
    root_dir: Path
    syllabus_markdown: str
    topics: list[GoldenTopic]
    bibliography_files: list[Path]
    past_exam_path: Path
    answer_key_text: str
    retrieval_cases: list[GoldenRetrievalCase]

    def get_topic(self, code: str) -> GoldenTopic:
        """Look up a syllabus leaf topic by its hierarchical numeric code.

        Args:
            code (str): Topic code such as ``"1.2"`` or ``"2.3"``.

        Returns:
            GoldenTopic: Matching leaf topic metadata.

        Raises:
            KeyError: If no topic with ``code`` exists in this dataset.
        """
        for topic in self.topics:
            if topic.code == code:
                return topic
        raise KeyError(f"Golden dataset '{self.version}' has no topic with code '{code}'.")


def parse_syllabus_topics(syllabus_markdown: str) -> list[GoldenTopic]:
    """Extract ordered leaf topics and parent disciplines from ``syllabus.md``.

    Args:
        syllabus_markdown (str): Decoded Markdown content of a Golden Dataset syllabus file.

    Returns:
        list[GoldenTopic]: Parsed leaf topics with canonical ``topic_path`` and language tags.
    """
    topics: list[GoldenTopic] = []
    current_discipline = "Geral"

    for raw_line in syllabus_markdown.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        discipline_match = _DISCIPLINE_HEADING_RE.match(line)
        if discipline_match is not None:
            current_discipline = discipline_match.group(1).strip()
            continue

        topic_match = _TOPIC_BULLET_RE.match(line)
        if topic_match is not None:
            code = topic_match.group(1).strip()
            title = topic_match.group(2).strip()
            language = "en-US" if "(EN-US)" in title.upper() else "pt-BR"
            topics.append(
                GoldenTopic(
                    code=code,
                    discipline=current_discipline,
                    title=title,
                    topic_path=f"{current_discipline} > {code} {title}",
                    language=language,
                )
            )

    return topics


def load_golden_dataset(
    version: str = DEFAULT_DATASET_VERSION,
    *,
    datasets_root: Path | None = None,
) -> GoldenDataset:
    """Load and validate all synthetic Golden Dataset files for ``version``.

    Args:
        version (str, optional): Dataset version folder name. Defaults to ``"v1"``.
        datasets_root (Path | None, optional): Optional override for the datasets parent folder.
            Defaults to ``backend/evals/datasets``.

    Returns:
        GoldenDataset: Validated bundle containing syllabus, bibliography, past exam, answer key,
            and retrieval ground truth.

    Raises:
        FileNotFoundError: If the version directory or any required dataset file is missing.
        ValueError: If the syllabus defines no topics or the ground truth JSON is empty/invalid.
    """
    root_base = datasets_root if datasets_root is not None else DATASETS_ROOT
    dataset_dir = root_base / version
    if not dataset_dir.is_dir():
        raise FileNotFoundError(f"Golden dataset directory not found: '{dataset_dir}'.")

    syllabus_path = dataset_dir / "syllabus.md"
    bib_part1 = dataset_dir / "bibliography_part1.md"
    bib_part2 = dataset_dir / "bibliography_part2.md"
    past_exam_path = dataset_dir / "past_exam.md"
    answer_key_path = dataset_dir / "answer_key.txt"
    ground_truth_path = dataset_dir / "retrieval_ground_truth.json"

    required_files = [
        syllabus_path,
        bib_part1,
        bib_part2,
        past_exam_path,
        answer_key_path,
        ground_truth_path,
    ]
    for required in required_files:
        if not required.is_file():
            raise FileNotFoundError(f"Missing required Golden Dataset artifact: '{required}'.")

    syllabus_markdown = syllabus_path.read_text(encoding="utf-8")
    topics = parse_syllabus_topics(syllabus_markdown)
    if not topics:
        raise ValueError(f"Golden dataset '{version}' syllabus produced zero leaf topics.")

    answer_key_text = answer_key_path.read_text(encoding="utf-8")
    raw_cases = json.loads(ground_truth_path.read_text(encoding="utf-8"))
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError(
            f"Golden dataset '{version}' retrieval_ground_truth.json must be non-empty."
        )
    retrieval_cases = [GoldenRetrievalCase.model_validate(item) for item in raw_cases]

    return GoldenDataset(
        version=version,
        root_dir=dataset_dir,
        syllabus_markdown=syllabus_markdown,
        topics=topics,
        bibliography_files=[bib_part1, bib_part2],
        past_exam_path=past_exam_path,
        answer_key_text=answer_key_text,
        retrieval_cases=retrieval_cases,
    )


def build_bibliography_chunks(
    dataset: GoldenDataset,
    *,
    config: ChunkingConfig | None = None,
) -> list[BibliographyChunkDraft]:
    """Parse and chunk all bibliography files in ``dataset`` using the production chunker.

    Args:
        dataset (GoldenDataset): Loaded Golden Dataset whose bibliography files will be chunked.
        config (ChunkingConfig | None, optional): Optional chunking window override. Defaults to
            the canonical production ``ChunkingConfig`` (400-600 target tokens).

    Returns:
        list[BibliographyChunkDraft]: Ordered bibliographic chunks across all dataset works.
    """
    all_chunks: list[BibliographyChunkDraft] = []
    for bib_path in dataset.bibliography_files:
        parsed = parse_text_file(bib_path, "text/markdown", ParseOptions())
        work_title = (
            "Manual Sintético de Direito Administrativo (Golden v1)"
            if bib_path.name == "bibliography_part1.md"
            else "Distributed Systems & Hybrid Retrieval Handbook (Golden v1)"
        )
        author = "Scholia Synthetic Corpus"
        chunks = chunk_bibliography_document(
            parsed,
            work_title=work_title,
            author=author,
            config=config,
        )
        all_chunks.extend(chunks)
    return all_chunks
