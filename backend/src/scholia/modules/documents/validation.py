"""Pure upload validation helpers: bounded reads, MIME/magic-byte checks, page ranges, and UUIDs.

Enforces ``400 invalid_page_range``, ``413 file_too_large``, and ``415 unsupported_media_type``
as defined in ``docs/specs/04-api-and-frontend-contract.md`` (Sections 1 and 2.4).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from fastapi import UploadFile, status

from scholia.core.errors import (
    FileTooLargeError,
    InvalidPageRangeError,
    ScholiaError,
    UnsupportedMediaTypeError,
)

PRIMARY_ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "text/markdown",
        "text/plain",
    }
)
ANSWER_KEY_ALLOWED_MIME_TYPES: frozenset[str] = PRIMARY_ALLOWED_MIME_TYPES | frozenset(
    {
        "text/csv",
    }
)

_MIME_ALIASES: dict[str, str] = {
    "text/x-markdown": "text/markdown",
    "application/x-pdf": "application/pdf",
    "application/csv": "text/csv",
    "text/comma-separated-values": "text/csv",
}

_EXTENSION_TO_MIME: dict[str, str] = {
    ".pdf": "application/pdf",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".csv": "text/csv",
}

_FORBIDDEN_TEXT_SIGNATURES: tuple[bytes, ...] = (
    b"%PDF-",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"PK\x03\x04",
    b"\x7fELF",
    b"GIF87a",
    b"GIF89a",
)

_READ_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming chunks to cap memory usage during upload checks.


@dataclass(frozen=True, slots=True)
class ValidatedUpload:
    """Result of validating an uploaded multipart file's size, MIME type, and magic signature.

    Attributes:
        filename (str): Sanitized original filename (at most 255 characters).
        mime_type (str): Canonical validated MIME type.
        data (bytes): Raw binary file bytes within the configured size cap.
    """

    filename: str
    mime_type: str
    data: bytes


def sanitize_filename(raw_filename: str | None, *, fallback: str = "upload.bin") -> str:
    """Strip directory components and clamp an uploaded filename to 255 characters.

    Args:
        raw_filename (str | None): Raw filename header from the multipart upload.
        fallback (str, optional): Safe default name when blank. Defaults to ``"upload.bin"``.

    Returns:
        str: Basename-only filename safe for relational persistence.
    """
    if not raw_filename or not raw_filename.strip():
        return fallback
    cleaned = Path(raw_filename.replace("\\", "/")).name.strip()
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned[:255]


def resolve_and_validate_mime(
    *,
    content_type: str | None,
    filename: str,
    data: bytes,
    allow_csv: bool = False,
) -> str:
    """Resolve canonical MIME type and verify magic-byte/content consistency.

    Args:
        content_type (str | None): Raw HTTP ``Content-Type`` header from the multipart part.
        filename (str): Sanitized filename used as fallback when ``Content-Type`` is generic.
        data (bytes): Non-empty raw file bytes to inspect for magic signatures.
        allow_csv (bool, optional): Whether ``text/csv`` is permitted (true for answer keys).
            Defaults to ``False``.

    Returns:
        str: Canonical allowed MIME type (``application/pdf``, ``text/markdown``,
            ``text/plain``, or ``text/csv``).

    Raises:
        ScholiaError: With status ``422`` when ``data`` is empty.
        UnsupportedMediaTypeError: When the declared MIME or binary signature is not permitted.
    """
    if not data:
        raise ScholiaError(
            "Uploaded file cannot be empty.",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="validation_error",
            title="Validation Error",
        )

    allowed = ANSWER_KEY_ALLOWED_MIME_TYPES if allow_csv else PRIMARY_ALLOWED_MIME_TYPES
    raw_mime = (content_type or "").split(";", 1)[0].strip().lower()
    normalized_mime = _MIME_ALIASES.get(raw_mime, raw_mime)
    ext = Path(filename).suffix.lower()

    if not normalized_mime or normalized_mime == "application/octet-stream":
        normalized_mime = _EXTENSION_TO_MIME.get(ext, "")
    elif normalized_mime == "text/plain" and ext in {".md", ".markdown"}:
        normalized_mime = "text/markdown"
    elif normalized_mime == "text/plain" and ext == ".csv" and allow_csv:
        normalized_mime = "text/csv"

    if normalized_mime not in allowed:
        raise UnsupportedMediaTypeError(
            f"Unsupported media type '{content_type or 'unknown'}' for file '{filename}'. "
            f"Allowed types: {', '.join(sorted(allowed))}."
        )

    head = data[:1024]
    if normalized_mime == "application/pdf":
        if b"%PDF-" not in head:
            raise UnsupportedMediaTypeError(
                f"File '{filename}' does not contain a valid PDF '%PDF-' signature."
            )
        return normalized_mime

    # Text formats (Markdown, plain text, CSV) must not contain NUL bytes or binary headers.
    if b"\x00" in data[:8192] or any(head.startswith(sig) for sig in _FORBIDDEN_TEXT_SIGNATURES):
        raise UnsupportedMediaTypeError(
            f"File '{filename}' appears to be binary and does not match '{normalized_mime}'."
        )
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            data.decode("latin-1")
        except UnicodeDecodeError as exc:  # pragma: no cover - latin-1 covers all byte values
            raise UnsupportedMediaTypeError(
                f"File '{filename}' could not be decoded as valid text."
            ) from exc

    return normalized_mime


async def read_and_validate_upload(
    upload: UploadFile,
    *,
    max_file_size_mb: int,
    allow_csv: bool = False,
) -> ValidatedUpload:
    """Read an ``UploadFile`` with an upper byte bound and validate MIME/magic signatures.

    Args:
        upload (UploadFile): FastAPI multipart upload stream.
        max_file_size_mb (int): Maximum permitted file size in megabytes.
        allow_csv (bool, optional): Whether ``text/csv`` is permitted. Defaults to ``False``.

    Returns:
        ValidatedUpload: Sanitized filename, validated MIME type, and raw bytes.

    Raises:
        FileTooLargeError: If the uploaded stream exceeds ``max_file_size_mb``.
        UnsupportedMediaTypeError: If the MIME type or file signature is invalid.
        ScholiaError: With status ``422`` if the uploaded file is empty.
    """
    max_bytes = max_file_size_mb * 1024 * 1024
    chunks: list[bytes] = []
    total_bytes = 0

    while True:
        chunk = await upload.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise FileTooLargeError(
                f"Uploaded file exceeds the maximum allowed size of {max_file_size_mb} MB."
            )
        chunks.append(chunk)

    data = b"".join(chunks)
    filename = sanitize_filename(upload.filename)
    mime_type = resolve_and_validate_mime(
        content_type=upload.content_type,
        filename=filename,
        data=data,
        allow_csv=allow_csv,
    )
    return ValidatedUpload(filename=filename, mime_type=mime_type, data=data)


def validate_page_range(
    page_range_start: int | None,
    page_range_end: int | None,
) -> tuple[int | None, int | None]:
    """Validate optional 1-based inclusive PDF page range bounds.

    Args:
        page_range_start (int | None): Optional 1-based inclusive starting page.
        page_range_end (int | None): Optional 1-based inclusive ending page.

    Returns:
        tuple[int | None, int | None]: Validated ``(page_range_start, page_range_end)`` pair.

    Raises:
        InvalidPageRangeError: If either bound is ``< 1`` or ``start > end``.
    """
    if page_range_start is not None and page_range_start < 1:
        raise InvalidPageRangeError("page_range_start must be greater than or equal to 1.")
    if page_range_end is not None and page_range_end < 1:
        raise InvalidPageRangeError("page_range_end must be greater than or equal to 1.")
    if (
        page_range_start is not None
        and page_range_end is not None
        and page_range_start > page_range_end
    ):
        raise InvalidPageRangeError(
            f"page_range_start ({page_range_start}) cannot be greater than "
            f"page_range_end ({page_range_end})."
        )
    return page_range_start, page_range_end


def parse_topic_ids_form_field(raw_values: list[str] | None) -> list[UUID]:
    """Parse multipart ``topic_ids`` values encoded as JSON array, CSV, or repeated fields.

    Args:
        raw_values (list[str] | None): Raw form field entries submitted by the client.

    Returns:
        list[UUID]: Deduplicated ordered list of validated topic UUIDs.

    Raises:
        ScholiaError: With status ``422`` if any token is not a valid UUID or JSON list.
    """
    if not raw_values:
        return []

    tokens: list[str] = []
    for raw in raw_values:
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ScholiaError(
                    f"Invalid JSON array in topic_ids: {exc.msg}.",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    error_code="validation_error",
                    title="Validation Error",
                ) from exc
            if not isinstance(parsed, list):
                raise ScholiaError(
                    "topic_ids JSON value must be a list of UUID strings.",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    error_code="validation_error",
                    title="Validation Error",
                )
            for item in parsed:
                if not isinstance(item, str):
                    raise ScholiaError(
                        "All entries in topic_ids must be UUID strings.",
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        error_code="validation_error",
                        title="Validation Error",
                    )
                tokens.append(item.strip())
        else:
            tokens.extend(part.strip() for part in stripped.split(",") if part.strip())

    deduplicated: list[UUID] = []
    seen: set[UUID] = set()
    for token in tokens:
        try:
            uid = UUID(token)
        except ValueError as exc:
            raise ScholiaError(
                f"Invalid UUID in topic_ids: '{token}'.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="validation_error",
                title="Validation Error",
            ) from exc
        if uid not in seen:
            seen.add(uid)
            deduplicated.append(uid)

    return deduplicated
