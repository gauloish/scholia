"""In-memory ``StorageService`` fake for fast, deterministic CI tests."""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from scholia.core.storage.local import sanitize_relative_path
from scholia.core.storage.protocol import StoredBlob


class InMemoryStorageService:
    """In-memory dictionary-backed implementation of ``StorageService`` for tests."""

    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}

    async def put_blob(self, data: bytes, content_type: str) -> StoredBlob:
        if not content_type.strip():
            raise ValueError("content_type must be a non-empty MIME type string.")

        digest = hashlib.sha256(data).hexdigest()
        storage_key = f"blobs/{digest[:2]}/{digest}"
        already_existed = storage_key in self._objects
        if not already_existed:
            self._objects[storage_key] = bytes(data)
        return StoredBlob(
            sha256=digest,
            storage_key=storage_key,
            size_bytes=len(data),
            already_existed=already_existed,
        )

    async def put_derived(self, document_id: UUID, relative_path: str, data: bytes) -> str:
        safe_rel = sanitize_relative_path(relative_path)
        storage_key = f"derived/{document_id}/{safe_rel.as_posix()}"
        self._objects[storage_key] = bytes(data)
        return storage_key

    async def get_bytes(self, storage_key: str) -> bytes:
        normalized = sanitize_relative_path(storage_key).as_posix()
        if normalized not in self._objects:
            raise FileNotFoundError(f"Storage object not found: {storage_key}")
        return self._objects[normalized]

    async def exists(self, storage_key: str) -> bool:
        normalized = sanitize_relative_path(storage_key).as_posix()
        return normalized in self._objects

    async def delete(self, storage_key: str) -> None:
        normalized = sanitize_relative_path(storage_key).as_posix()
        self._objects.pop(normalized, None)

    async def delete_derived_dir(self, document_id: UUID) -> None:
        prefix = f"derived/{document_id}/"
        for key in [k for k in self._objects if k.startswith(prefix)]:
            del self._objects[key]

    @asynccontextmanager
    async def open_local_path(self, storage_key: str) -> AsyncIterator[Path]:
        payload = await self.get_bytes(storage_key)
        with tempfile.TemporaryDirectory(prefix="scholia_mem_storage_") as tmp_dir:
            tmp_file = Path(tmp_dir) / Path(storage_key).name
            tmp_file.write_bytes(payload)
            yield tmp_file
