"""In-memory blob store for tests."""

from __future__ import annotations

from typing import BinaryIO

from app.providers.blob.base import BlobChecksum, BlobHead, BlobWritePolicy, SignedUrl


class MemoryBlobStore:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def head(self, path: str) -> BlobHead | None:
        item = self.objects.get(path)
        if item is None:
            return None
        data, content_type = item
        return BlobHead(
            path=path,
            size=len(data),
            content_type=content_type,
            checksum=BlobChecksum(algorithm="size", value=str(len(data))),
        )

    async def download(self, path: str) -> bytes:
        item = self.objects.get(path)
        if item is None:
            raise FileNotFoundError(path)
        return item[0]

    async def download_to_file(self, path: str, dest: BinaryIO) -> int:
        data = await self.download(path)
        dest.write(data)
        dest.flush()
        return len(data)

    async def upload(self, path: str, data: bytes, *, content_type: str) -> None:
        self.objects[path] = (data, content_type)

    async def delete(self, path: str) -> None:
        self.objects.pop(path, None)

    async def delete_prefix(self, prefix: str) -> int:
        keys = [key for key in self.objects if key.startswith(prefix)]
        for key in keys:
            del self.objects[key]
        return len(keys)

    async def sign_put(
        self,
        path: str,
        *,
        content_type: str,
        expires_in_seconds: int,
        content_length: int | None = None,
        max_bytes: int | None = None,
        write_policy: BlobWritePolicy = "create_only",
    ) -> SignedUrl:
        headers = {"Content-Type": content_type}
        if content_length is not None:
            headers["Content-Length"] = str(content_length)
        elif max_bytes is not None:
            headers["Content-Length"] = str(max_bytes)
        if write_policy == "create_only":
            headers["If-None-Match"] = "*"
        return SignedUrl(
            url=f"memory://put/{path}",
            headers=headers,
            expires_in_seconds=expires_in_seconds,
        )

    async def sign_get(
        self,
        path: str,
        *,
        expires_in_seconds: int,
        response_disposition: str | None = None,
    ) -> SignedUrl:
        _ = response_disposition
        return SignedUrl(
            url=f"memory://get/{path}",
            headers={},
            expires_in_seconds=expires_in_seconds,
        )

    async def close(self) -> None:
        return None
