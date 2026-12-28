"""Hybrid PDF, Markdown, and plain-text document parsers with deterministic triage."""

from scholia.modules.ingestion.parsers.hybrid_pdf_parser import (
    DEFAULT_VLM_EXTRACTION_PROMPT,
    HybridDocumentParser,
    format_table_as_markdown,
)
from scholia.modules.ingestion.parsers.protocol import (
    DocumentParser,
    ParsedDocument,
    ParsedPage,
    ParseOptions,
)
from scholia.modules.ingestion.parsers.text_parser import (
    decode_text_bytes,
    extract_markdown_toc,
    parse_text_file,
)
from scholia.modules.ingestion.parsers.triage import (
    TriageResult,
    TriageThresholds,
    evaluate_page_triage,
    should_abort_for_vlm_limit,
)

__all__ = [
    "DEFAULT_VLM_EXTRACTION_PROMPT",
    "DocumentParser",
    "HybridDocumentParser",
    "ParseOptions",
    "ParsedDocument",
    "ParsedPage",
    "TriageResult",
    "TriageThresholds",
    "decode_text_bytes",
    "evaluate_page_triage",
    "extract_markdown_toc",
    "format_table_as_markdown",
    "parse_text_file",
    "should_abort_for_vlm_limit",
]
