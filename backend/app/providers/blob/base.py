"""Blob store protocol — cloud-agnostic object storage."""

from __future__ import annotations

from dataclasses import dataclass
from typing import BinaryIO, Literal, Protocol, runtime_checkable

BlobWritePolicy = Literal["create_only", "overwrite"]


@dataclass(frozen=True)
class BlobChecksum:
    algorithm: str
    value: str


@dataclass(frozen=True)
class BlobHead:
    path: str
    size: int
    content_type: str | None = None
    checksum: BlobChecksum | None = None


@dataclass(frozen=True)
class SignedUrl:
    url: str
    headers: dict[str, str]
    expires_in_seconds: int


@runtime_checkable
class BlobStore(Protocol):
    """Private object storage for document sources and figure crops."""

    async def head(self, path: str) -> BlobHead | None: ...

    async def download(self, path: str) -> bytes: ...

    async def download_to_file(self, path: str, dest: BinaryIO) -> int: ...

    async def upload(
        self,
        path: str,
        data: bytes,
        *,
        content_type: str,
    ) -> None: ...

    async def delete(self, path: str) -> None: ...

    async def delete_prefix(self, prefix: str) -> int: ...

    async def sign_put(
        self,
        path: str,
        *,
        content_type: str,
        expires_in_seconds: int,
        content_length: int | None = None,
        max_bytes: int | None = None,
        write_policy: BlobWritePolicy = "create_only",
    ) -> SignedUrl: ...

    async def sign_get(
        self,
        path: str,
        *,
        expires_in_seconds: int,
        response_disposition: str | None = None,
    ) -> SignedUrl: ...

    async def close(self) -> None: ...
