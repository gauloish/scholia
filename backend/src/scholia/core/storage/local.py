"""Content-addressed local filesystem implementation of ``StorageService``.

Stores raw blobs under ``<root>/blobs/<sha256[:2]>/<sha256>`` and derived artifacts
under ``<root>/derived/<document_id>/<relative_path>`` using atomic ``tmp/`` writes
and strict path-traversal validation.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from uuid import UUID, uuid4

from scholia.core.storage.protocol import StoredBlob


def sanitize_relative_path(relative_path: str) -> PurePosixPath:
    """Validate and normalize a storage-relative POSIX path preventing directory traversal.

    Args:
        relative_path (str): Caller-supplied relative path string.

    Returns:
        PurePosixPath: Validated normalized relative path free of ``..`` or leading slashes.

    Raises:
        ValueError: If the path is empty, absolute, contains backslashes, or traverses upward.
    """
    if not relative_path or "\\" in relative_path or "\x00" in relative_path:
        raise ValueError(f"Invalid storage path: {relative_path!r}")

    posix_path = PurePosixPath(relative_path)
    if posix_path.is_absolute():
        raise ValueError(f"Storage path must be relative: {relative_path!r}")

    parts = [part for part in posix_path.parts if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"Path traversal is forbidden in storage path: {relative_path!r}")

    return PurePosixPath(*parts)


class LocalFilesystemStorage:
    """Local Docker volume storage backend implementing content-addressed deduplication.

    Attributes:
        root_dir (Path): Resolved root directory hosting ``tmp/``, ``blobs/``, and ``derived/``.
    """

    def __init__(self, root_dir: Path) -> None:
        """Initialize the local storage root and ensure base directories exist.

        Args:
            root_dir (Path): Root filesystem directory (typically ``STORAGE_LOCAL_ROOT``).
        """
        self.root_dir = root_dir.resolve()
        self._tmp_dir = self.root_dir / "tmp"
        self._blobs_dir = self.root_dir / "blobs"
        self._derived_dir = self.root_dir / "derived"
        self._tmp_dir.mkdir(parents=True, exist_ok=True)
        self._blobs_dir.mkdir(parents=True, exist_ok=True)
        self._derived_dir.mkdir(parents=True, exist_ok=True)

    def _resolve_safe_path(self, storage_key: str) -> Path:
        """Resolve a canonical storage key ensuring the target remains inside ``root_dir``.

        Args:
            storage_key (str): Relative storage key (e.g., ``blobs/ab/ab12...``).

        Returns:
            Path: Resolved filesystem path verified to sit within ``self.root_dir``.

        Raises:
            ValueError: If ``storage_key`` escapes ``self.root_dir`` directly or via symlink.
        """
        safe_rel = sanitize_relative_path(storage_key)
        candidate = (self.root_dir / Path(*safe_rel.parts)).resolve()
        if not candidate.is_relative_to(self.root_dir) or candidate == self.root_dir:
            raise ValueError(f"Storage key escapes configured storage root: {storage_key!r}")
        return candidate

    def _atomic_write_sync(self, destination: Path, data: bytes) -> None:
        """Write bytes to a unique temporary file and atomically replace ``destination``.

        Args:
            destination (Path): Final target path inside ``self.root_dir``.
            data (bytes): Complete binary payload to persist.
        """
        destination.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._tmp_dir / f"{uuid4().hex}.part"
        try:
            with tmp_path.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, destination)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    async def put_blob(self, data: bytes, content_type: str) -> StoredBlob:
        """Persist a raw file using content-addressed SHA-256 deduplication.

        Args:
            data (bytes): Raw binary file content to store.
            content_type (str): Validated MIME type of the uploaded file.

        Returns:
            StoredBlob: Storage key, SHA-256 hash, byte size, and deduplication flag.

        Raises:
            ValueError: If ``content_type`` is blank.
        """
        if not content_type.strip():
            raise ValueError("content_type must be a non-empty MIME type string.")

        digest = hashlib.sha256(data).hexdigest()
        storage_key = f"blobs/{digest[:2]}/{digest}"
        target = self._resolve_safe_path(storage_key)

        if target.exists():
            return StoredBlob(
                sha256=digest,
                storage_key=storage_key,
                size_bytes=len(data),
                already_existed=True,
            )

        await asyncio.to_thread(self._atomic_write_sync, target, data)
        return StoredBlob(
            sha256=digest,
            storage_key=storage_key,
            size_bytes=len(data),
            already_existed=False,
        )

    async def put_derived(self, document_id: UUID, relative_path: str, data: bytes) -> str:
        """Persist a derived artifact scoped to a document namespace.

        Args:
            document_id (UUID): Logical document identifier owning the derived artifact.
            relative_path (str): Safe relative path under ``derived/<document_id>/``.
            data (bytes): Raw binary payload of the derived artifact.

        Returns:
            str: Canonical storage key of the persisted artifact.

        Raises:
            ValueError: If ``relative_path`` attempts path traversal or is invalid.
        """
        safe_rel = sanitize_relative_path(relative_path)
        storage_key = f"derived/{document_id}/{safe_rel.as_posix()}"
        target = self._resolve_safe_path(storage_key)
        await asyncio.to_thread(self._atomic_write_sync, target, data)
        return storage_key

    async def get_bytes(self, storage_key: str) -> bytes:
        """Read the complete binary payload of a stored object.

        Args:
            storage_key (str): Canonical storage key previously returned by the service.

        Returns:
            bytes: Complete raw content of the object.

        Raises:
            FileNotFoundError: If ``storage_key`` does not exist on disk.
            ValueError: If ``storage_key`` attempts path traversal.
        """
        target = self._resolve_safe_path(storage_key)
        if not target.is_file():
            raise FileNotFoundError(f"Storage object not found: {storage_key}")
        return await asyncio.to_thread(target.read_bytes)

    async def exists(self, storage_key: str) -> bool:
        """Check whether an object exists under the specified storage key.

        Args:
            storage_key (str): Canonical storage key to verify.

        Returns:
            bool: ``True`` if the file exists, ``False`` otherwise.

        Raises:
            ValueError: If ``storage_key`` attempts path traversal.
        """
        target = self._resolve_safe_path(storage_key)
        return await asyncio.to_thread(target.is_file)

    async def delete(self, storage_key: str) -> None:
        """Delete a stored object idempotently if it exists.

        Args:
            storage_key (str): Canonical storage key to remove.

        Raises:
            ValueError: If ``storage_key`` attempts path traversal.
        """
        target = self._resolve_safe_path(storage_key)
        await asyncio.to_thread(target.unlink, True)

    async def delete_derived_dir(self, document_id: UUID) -> None:
        """Delete all derived artifacts associated with a logical document idempotently.

        Args:
            document_id (UUID): Logical document identifier whose derived folder is purged.
        """
        derived_target = self._resolve_safe_path(f"derived/{document_id}")
        await asyncio.to_thread(shutil.rmtree, derived_target, True)

    @asynccontextmanager
    async def open_local_path(self, storage_key: str) -> AsyncIterator[Path]:
        """Yield a verified readable local path pointing to the stored object.

        Args:
            storage_key (str): Canonical storage key of the target object.

        Yields:
            Path: Readable local filesystem path within ``self.root_dir``.

        Raises:
            FileNotFoundError: If ``storage_key`` does not exist on disk.
            ValueError: If ``storage_key`` attempts path traversal.
        """
        target = self._resolve_safe_path(storage_key)
        if not target.is_file():
            raise FileNotFoundError(f"Storage object not found: {storage_key}")
        yield target
