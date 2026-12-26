"""Validate GitHub Pull Request bodies against Scholia's official PR template.

Enforces the governance rules specified in ``docs/specs/07-engineering-governance-and-testing.md``
(Section 2), while explicitly exempting automated release PRs created by ``release-please``
that carry the ``autorelease: pending`` label.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

EXEMPT_LABEL = "autorelease: pending"
REQUIRED_SECTIONS = (
    "Resumo",
    "Especificações Relacionadas",
    "Tipo de Mudança",
    "Como Foi Testado",
    "Checklist de Qualidade e Governança",
)
NON_EMPTY_PROSE_SECTIONS = (
    "Resumo",
    "Especificações Relacionadas",
    "Como Foi Testado",
)
EXPECTED_GOVERNANCE_CHECKBOXES = 5

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
HEADING_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
CHECKED_BOX_RE = re.compile(r"^\s*-\s*\[[xX]\]\s+.+$", re.MULTILINE)
UNCHECKED_BOX_RE = re.compile(r"^\s*-\s*\[\s\]\s+.+$", re.MULTILINE)


def parse_sections(markdown_body: str) -> dict[str, str]:
    """Split a Markdown PR description into a mapping of ``##`` heading to body text.

    Args:
        markdown_body (str): Raw Markdown pull request body.

    Returns:
        dict[str, str]: Mapping from normalized section title to raw section body content.
    """
    matches = list(HEADING_RE.finditer(markdown_body))
    sections: dict[str, str] = {}
    for idx, match in enumerate(matches):
        title = match.group(1).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(markdown_body)
        sections[title] = markdown_body[start:end].strip()
    return sections


def strip_html_comments(text: str) -> str:
    """Remove HTML template comments and surrounding whitespace from a Markdown section.

    Args:
        text (str): Section body text potentially containing ``<!-- ... -->`` placeholders.

    Returns:
        str: Cleaned text with all HTML comments removed.
    """
    return HTML_COMMENT_RE.sub("", text).strip()


def validate_pr_body(body: str, labels: list[str] | None = None) -> list[str]:
    """Validate a pull request body against Scholia's required template contract.

    Args:
        body (str): Raw Markdown body of the pull request.
        labels (list[str] | None, optional): List of GitHub label names attached to the PR.
            Defaults to ``None``.

    Returns:
        list[str]: Validation failure messages; empty list when the PR body complies.
    """
    normalized_labels = {label.strip().lower() for label in (labels or []) if label.strip()}
    if EXEMPT_LABEL in normalized_labels:
        return []

    if not body.strip():
        return ["Pull request body cannot be empty; fill out .github/pull_request_template.md."]

    sections = parse_sections(body)
    errors: list[str] = []

    for heading in REQUIRED_SECTIONS:
        if heading not in sections:
            errors.append(f"Missing required section header: '## {heading}'.")

    for heading in NON_EMPTY_PROSE_SECTIONS:
        if heading in sections and not strip_html_comments(sections[heading]):
            errors.append(
                f"Section '## {heading}' must contain meaningful text beyond HTML comments."
            )

    change_type_section = sections.get("Tipo de Mudança", "")
    if "Tipo de Mudança" in sections:
        checked_types = CHECKED_BOX_RE.findall(strip_html_comments(change_type_section))
        if len(checked_types) < 1:
            errors.append(
                "Section '## Tipo de Mudança' requires at least one checked item ('- [x]')."
            )

    checklist_section = sections.get("Checklist de Qualidade e Governança", "")
    if "Checklist de Qualidade e Governança" in sections:
        cleaned_checklist = strip_html_comments(checklist_section)
        checked_items = CHECKED_BOX_RE.findall(cleaned_checklist)
        unchecked_items = UNCHECKED_BOX_RE.findall(cleaned_checklist)
        if unchecked_items:
            errors.append(
                "Section '## Checklist de Qualidade e Governança' contains "
                f"{len(unchecked_items)} unchecked item(s); all governance checks must be checked."
            )
        if len(checked_items) < EXPECTED_GOVERNANCE_CHECKBOXES:
            errors.append(
                "Section '## Checklist de Qualidade e Governança' must have all "
                f"{EXPECTED_GOVERNANCE_CHECKBOXES} required checkboxes checked "
                f"(found {len(checked_items)})."
            )

    return errors


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint reading PR body and labels from arguments or environment variables.

    Args:
        argv (list[str] | None, optional): Argument list override for testing.
            Defaults to ``None`` (uses ``sys.argv[1:]``).

    Returns:
        int: Process exit code (``0`` on compliance or exemption, ``1`` on failure).
    """
    parser = argparse.ArgumentParser(
        description="Validate GitHub Pull Request body against Scholia's PR template."
    )
    parser.add_argument(
        "--body-file",
        type=Path,
        default=None,
        help="Optional path to a file containing the PR body. Defaults to PR_BODY env var.",
    )
    parser.add_argument(
        "--labels",
        type=str,
        default=None,
        help="Comma-separated PR labels. Defaults to PR_LABELS env var.",
    )
    args = parser.parse_args(argv)

    body = (
        args.body_file.read_text(encoding="utf-8")
        if args.body_file is not None
        else os.environ.get("PR_BODY", "")
    )
    raw_labels = args.labels if args.labels is not None else os.environ.get("PR_LABELS", "")
    labels = [item.strip() for item in raw_labels.split(",") if item.strip()]

    errors = validate_pr_body(body=body, labels=labels)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1

    if EXEMPT_LABEL in {label.lower() for label in labels}:
        print(f"Skipping PR template validation for exempt label '{EXEMPT_LABEL}'.")
    else:
        print("PR template validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
