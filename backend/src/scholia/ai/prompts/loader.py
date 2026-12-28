"""Cached filesystem loader for versioned Markdown system prompt templates."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_PROMPTS_ROOT = Path(__file__).resolve().parent


@lru_cache(maxsize=32)
def load_prompt(version: str, name: str) -> str:
    """Load and cache a versioned system prompt template from ``scholia/ai/prompts/``.

    Args:
        version (str): Prompt version directory (e.g., ``"v1"``).
        name (str): Prompt stem filename without ``.md`` extension (e.g., ``"syllabus_extractor"``).

    Returns:
        str: Trimmed English system prompt text.

    Raises:
        FileNotFoundError: If the requested versioned prompt template does not exist.
    """
    prompt_path = _PROMPTS_ROOT / version / f"{name}.md"
    if not prompt_path.is_file():
        raise FileNotFoundError(f"Prompt template not found: '{prompt_path}'.")
    return prompt_path.read_text(encoding="utf-8").strip()
