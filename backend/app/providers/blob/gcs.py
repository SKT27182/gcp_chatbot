"""GCS blob adapter — signed URLs via IAM signBlob (Cloud Run SA)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import BinaryIO

from google.api_core.exceptions import NotFound
from google.auth import default as google_auth_default
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.cloud import storage

from app.core.config import Settings
from app.providers.blob.base import BlobChecksum, BlobHead, BlobWritePolicy, SignedUrl
from app.utils.logger import get_logger

logger = get_logger(__name__)


class GcsBlobStore:
    def __init__(self, settings: Settings) -> None:
        bucket = settings.gcs_documents_bucket.strip()
        if not bucket:
            raise ValueError("GCS_DOCUMENTS_BUCKET is required")
        self._bucket_name = bucket
        self._client = storage.Client(project=settings.gcp_project_id or None)
        self._bucket = self._client.bucket(bucket)
        self._sign_credentials = None
        self._sign_email: str | None = None
        logger.info("Initialized GcsBlobStore bucket=%s", bucket)

    def _blob(self, path: str) -> storage.Blob:
        return self._bucket.blob(path)

    def _signing_creds(self):
        if self._sign_credentials is None:
            credentials, _ = google_auth_default()
            credentials.refresh(GoogleAuthRequest())
            self._sign_credentials = credentials
            self._sign_email = getattr(credentials, "service_account_email", None)
        elif getattr(self._sign_credentials, "expired", False):
            self._sign_credentials.refresh(GoogleAuthRequest())
        return self._sign_credentials, self._sign_email

    async def head(self, path: str) -> BlobHead | None:
        blob = self._blob(path)

        def _reload() -> BlobHead | None:
            try:
                blob.reload()
            except NotFound:
                return None
            checksum = None
            if blob.md5_hash:
                checksum = BlobChecksum(algorithm="md5", value=blob.md5_hash)
            elif blob.crc32c:
                checksum = BlobChecksum(algorithm="crc32c", value=blob.crc32c)
            return BlobHead(
                path=path,
                size=int(blob.size or 0),
                content_type=blob.content_type,
                checksum=checksum,
            )

        return await asyncio.to_thread(_reload)

    async def download(self, path: str) -> bytes:
        blob = self._blob(path)

        def _download() -> bytes:
            try:
                return blob.download_as_bytes()
            except NotFound as exc:
                raise FileNotFoundError(path) from exc

        return await asyncio.to_thread(_download)

    async def download_to_file(self, path: str, dest: BinaryIO) -> int:
        blob = self._blob(path)

        def _download() -> int:
            try:
                blob.download_to_file(dest)
            except NotFound as exc:
                raise FileNotFoundError(path) from exc
            return int(blob.size or dest.tell())

        return await asyncio.to_thread(_download)

    async def upload(self, path: str, data: bytes, *, content_type: str) -> None:
        blob = self._blob(path)

        def _upload() -> None:
            blob.upload_from_string(data, content_type=content_type)

        await asyncio.to_thread(_upload)

    async def delete(self, path: str) -> None:
        def _delete_all() -> None:
            for blob in self._client.list_blobs(
                self._bucket_name,
                prefix=path,
                versions=True,
            ):
                if blob.name == path:
                    try:
                        blob.delete(if_generation_match=blob.generation)
                    except NotFound:
                        # A concurrent retry may have already removed this generation.
                        pass

        await asyncio.to_thread(_delete_all)

    async def delete_prefix(self, prefix: str) -> int:
        def _delete() -> int:
            deleted = 0
            blobs = self._client.list_blobs(
                self._bucket_name,
                prefix=prefix,
                versions=True,
            )
            for blob in blobs:
                try:
                    blob.delete(if_generation_match=blob.generation)
                except NotFound:
                    # A concurrent retry may have already removed this generation.
                    continue
                deleted += 1
            return deleted

        return await asyncio.to_thread(_delete)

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
        extra_headers: dict[str, str] = {}
        headers = {"Content-Type": content_type}
        if content_length is not None:
            extra_headers["Content-Length"] = str(content_length)
            headers["Content-Length"] = str(content_length)
        elif max_bytes is not None:
            bound = f"0,{max_bytes}"
            extra_headers["x-goog-content-length-range"] = bound
            headers["x-goog-content-length-range"] = bound
        if write_policy == "create_only":
            extra_headers["x-goog-if-generation-match"] = "0"
            headers["x-goog-if-generation-match"] = "0"
        url = await asyncio.to_thread(
            self._signed_url,
            path,
            "PUT",
            expires_in_seconds,
            content_type,
            None,
            extra_headers,
        )
        return SignedUrl(
            url=url,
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
        url = await asyncio.to_thread(
            self._signed_url,
            path,
            "GET",
            expires_in_seconds,
            None,
            response_disposition,
        )
        return SignedUrl(url=url, headers={}, expires_in_seconds=expires_in_seconds)

    def _signed_url(
        self,
        path: str,
        method: str,
        expires_in_seconds: int,
        content_type: str | None,
        response_disposition: str | None,
        extra_headers: dict[str, str] | None = None,
    ) -> str:
        credentials, service_account_email = self._signing_creds()
        kwargs: dict[str, object] = {
            "version": "v4",
            "expiration": timedelta(seconds=expires_in_seconds),
            "method": method,
        }
        if content_type:
            kwargs["content_type"] = content_type
        if response_disposition:
            kwargs["response_disposition"] = response_disposition
        if extra_headers:
            kwargs["headers"] = extra_headers
        if service_account_email:
            kwargs["service_account_email"] = service_account_email
            token = getattr(credentials, "token", None)
            if token:
                kwargs["access_token"] = token
        return self._blob(path).generate_signed_url(**kwargs)

    async def close(self) -> None:
        self._client.close()
