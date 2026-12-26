"""Abstract binary object storage protocol supporting local CAS volumes and future S3/R2.

Implements the canonical ``StorageService`` contract defined in
``docs/specs/02-system-architecture.md`` (Section 5.1) and
``docs/specs/03-data-storage-and-async.md`` (Section 4).
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class StoredBlob:
    """Metadata returned after storing a raw binary blob in content-addressed storage.

    Attributes:
        sha256 (str): Lowercase 64-character hexadecimal SHA-256 digest of the payload.
        storage_key (str): Backend-relative key locating the stored object.
        size_bytes (int): Exact byte length of the stored binary payload.
        already_existed (bool): Whether an identical blob was already present in storage.
    """

    sha256: str
    storage_key: str
    size_bytes: int
    already_existed: bool


class StorageService(Protocol):
    """Abstract binary object storage contract supporting local volumes and future S3/R2."""

    async def put_blob(self, data: bytes, content_type: str) -> StoredBlob:
        """Persist a raw file using content-addressed SHA-256 deduplication.

        Args:
            data (bytes): Raw binary file content to store.
            content_type (str): Validated MIME type of the uploaded file.

        Returns:
            StoredBlob: Storage key, SHA-256 hash, byte size, and deduplication flag.
        """
        ...

    async def put_derived(self, document_id: UUID, relative_path: str, data: bytes) -> str:
        """Persist a derived artifact (such as an extracted figure) scoped to a document.

        Args:
            document_id (UUID): Logical document identifier owning the derived artifact.
            relative_path (str): Safe relative file path under the document namespace.
            data (bytes): Raw binary payload of the derived artifact.

        Returns:
            str: Canonical storage key of the saved derived artifact.

        Raises:
            ValueError: If ``relative_path`` attempts path traversal or is empty.
        """
        ...

    async def get_bytes(self, storage_key: str) -> bytes:
        """Read the complete binary payload of a stored object.

        Args:
            storage_key (str): Canonical storage key previously returned by the service.

        Returns:
            bytes: Complete raw content of the object.

        Raises:
            FileNotFoundError: If ``storage_key`` does not exist in storage.
            ValueError: If ``storage_key`` attempts path traversal.
        """
        ...

    async def exists(self, storage_key: str) -> bool:
        """Check whether an object exists under the specified storage key.

        Args:
            storage_key (str): Canonical storage key to verify.

        Returns:
            bool: ``True`` if the object exists, ``False`` otherwise.

        Raises:
            ValueError: If ``storage_key`` attempts path traversal.
        """
        ...

    async def delete(self, storage_key: str) -> None:
        """Delete a stored object idempotently if it exists.

        Args:
            storage_key (str): Canonical storage key to remove.

        Raises:
            ValueError: If ``storage_key`` attempts path traversal.
        """
        ...

    async def delete_derived_dir(self, document_id: UUID) -> None:
        """Delete all derived artifacts associated with a logical document idempotently.

        Args:
            document_id (UUID): Logical document identifier whose derived assets should be purged.
        """
        ...

    def open_local_path(self, storage_key: str) -> AbstractAsyncContextManager[Path]:
        """Yield a readable local filesystem path for libraries requiring file paths.

        Args:
            storage_key (str): Canonical storage key of the target file.

        Returns:
            AbstractAsyncContextManager[Path]: Async context manager yielding a local ``Path``.

        Raises:
            FileNotFoundError: If ``storage_key`` does not exist in storage.
            ValueError: If ``storage_key`` attempts path traversal.
        """
        ...
