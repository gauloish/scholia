from pathlib import Path
from uuid import uuid4

import pytest
from tests.fakes.storage import InMemoryStorageService

from scholia.core.storage import LocalFilesystemStorage, StorageService


@pytest.fixture(params=["local", "memory"])
def storage(request: pytest.FixtureRequest, tmp_path: Path) -> StorageService:
    if request.param == "local":
        return LocalFilesystemStorage(tmp_path / "storage_root")
    return InMemoryStorageService()


async def test_put_blob_deduplicates_identical_payloads_by_sha256(storage: StorageService) -> None:
    payload = b"%PDF-1.4 sample document bytes"

    first = await storage.put_blob(payload, "application/pdf")
    second = await storage.put_blob(payload, "application/pdf")

    assert first.already_existed is False
    assert second.already_existed is True
    assert first.sha256 == second.sha256
    assert first.storage_key == f"blobs/{first.sha256[:2]}/{first.sha256}"
    assert first.size_bytes == len(payload)
    assert await storage.exists(first.storage_key) is True
    assert await storage.get_bytes(first.storage_key) == payload


async def test_put_blob_rejects_empty_content_type(storage: StorageService) -> None:
    with pytest.raises(ValueError, match="content_type"):
        await storage.put_blob(b"abc", "   ")


async def test_put_derived_and_delete_derived_dir(storage: StorageService) -> None:
    doc_id = uuid4()
    other_doc_id = uuid4()

    key1 = await storage.put_derived(doc_id, "page_1_img_0.png", b"png-1")
    key2 = await storage.put_derived(doc_id, "nested/page_2_img_0.png", b"png-2")
    other_key = await storage.put_derived(other_doc_id, "page_1_img_0.png", b"png-other")

    assert key1 == f"derived/{doc_id}/page_1_img_0.png"
    assert await storage.get_bytes(key2) == b"png-2"

    await storage.delete_derived_dir(doc_id)

    assert await storage.exists(key1) is False
    assert await storage.exists(key2) is False
    assert await storage.exists(other_key) is True


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "../secret.txt",
        "subdir/../../etc/passwd",
        "/etc/passwd",
        "windows\\path.png",
        "null\x00byte.png",
    ],
)
async def test_storage_blocks_path_traversal_attacks(
    storage: StorageService,
    bad_path: str,
) -> None:
    doc_id = uuid4()
    with pytest.raises(ValueError):
        await storage.put_derived(doc_id, bad_path, b"x")

    with pytest.raises(ValueError):
        await storage.exists(bad_path)

    with pytest.raises(ValueError):
        await storage.get_bytes(bad_path)

    with pytest.raises(ValueError):
        await storage.delete(bad_path)


async def test_delete_is_idempotent_and_missing_read_raises(storage: StorageService) -> None:
    blob = await storage.put_blob(b"ephemeral", "text/plain")
    await storage.delete(blob.storage_key)
    await storage.delete(blob.storage_key)

    assert await storage.exists(blob.storage_key) is False
    with pytest.raises(FileNotFoundError):
        await storage.get_bytes(blob.storage_key)
    with pytest.raises(FileNotFoundError):
        async with storage.open_local_path(blob.storage_key):
            pass


async def test_open_local_path_yields_readable_file(storage: StorageService) -> None:
    payload = b"readable content for pymupdf"
    blob = await storage.put_blob(payload, "application/pdf")

    async with storage.open_local_path(blob.storage_key) as local_path:
        assert local_path.is_file()
        assert local_path.read_bytes() == payload


async def test_local_filesystem_storage_leaves_no_tmp_files_and_blocks_symlinks(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cas"
    outside = tmp_path / "outside_secret.txt"
    outside.write_bytes(b"top-secret")

    store = LocalFilesystemStorage(root)
    blob = await store.put_blob(b"atomic payload", "text/plain")

    assert list((root / "tmp").iterdir()) == []
    assert (root / blob.storage_key).read_bytes() == b"atomic payload"

    symlink_escape = root / "blobs" / "escape.txt"
    symlink_escape.symlink_to(outside)
    with pytest.raises(ValueError, match="escapes"):
        await store.get_bytes("blobs/escape.txt")
