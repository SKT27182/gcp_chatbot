"""Regression checks for idempotent GCS object deletion."""

from __future__ import annotations

import pytest
from google.api_core.exceptions import NotFound

from app.providers.blob.gcs import GcsBlobStore


class _Blob:
    def __init__(self, name: str, generation: int, *, already_deleted: bool = False) -> None:
        self.name = name
        self.generation = generation
        self.already_deleted = already_deleted
        self.deleted = False

    def delete(self, *, if_generation_match: int) -> None:
        assert if_generation_match == self.generation
        if self.already_deleted:
            raise NotFound("already deleted")
        self.deleted = True


class _Client:
    def __init__(self, blobs: list[_Blob]) -> None:
        self.blobs = blobs

    def list_blobs(self, bucket_name: str, *, prefix: str, versions: bool) -> list[_Blob]:
        assert bucket_name == "test-bucket"
        assert versions is True
        return [blob for blob in self.blobs if blob.name.startswith(prefix)]


def _store(blobs: list[_Blob]) -> GcsBlobStore:
    store = object.__new__(GcsBlobStore)
    store._bucket_name = "test-bucket"
    store._client = _Client(blobs)
    return store


@pytest.mark.asyncio
async def test_delete_prefix_skips_generation_removed_by_another_attempt() -> None:
    present = _Blob("user/document/file.pdf", 11)
    gone = _Blob("user/document/figure.png", 12, already_deleted=True)
    store = _store([present, gone])

    assert await store.delete_prefix("user/document/") == 1
    assert present.deleted
    assert not gone.deleted


@pytest.mark.asyncio
async def test_delete_removes_only_exact_path_and_ignores_not_found() -> None:
    gone = _Blob("user/document/file.pdf", 11, already_deleted=True)
    present = _Blob("user/document/file.pdf", 12)
    other = _Blob("user/document/file.pdf.backup", 13)
    store = _store([gone, present, other])

    await store.delete("user/document/file.pdf")

    assert present.deleted
    assert not other.deleted
