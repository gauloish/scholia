"""Binary object storage protocol and local content-addressed filesystem backend."""

from scholia.core.storage.local import LocalFilesystemStorage
from scholia.core.storage.protocol import StorageService, StoredBlob

__all__ = ["LocalFilesystemStorage", "StorageService", "StoredBlob"]
