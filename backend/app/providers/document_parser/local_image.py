"""Standalone image parser — one figure chunk; embed the source object."""

from __future__ import annotations

import asyncio
import io

from PIL import Image, UnidentifiedImageError

from app.schema import DocumentChunk, DocumentError, IMAGE_MIME_TYPES, ParsedDocument
from app.services.content_sniff import sniff_mime


class LocalImageParser:
    async def parse(
        self,
        *,
        data: bytes,
        mime_type: str,
        filename: str,
        document_id: str,
        source_uri: str,
        source_path: str,
        on_progress=None,
    ) -> ParsedDocument:
        _ = source_uri, filename, on_progress
        sniffed = sniff_mime(data, mime_type)
        if sniffed not in IMAGE_MIME_TYPES:
            raise DocumentError("unsupported_mime")
        mime_type = sniffed
        if not data:
            raise DocumentError("empty_document")

        def _verify() -> None:
            with Image.open(io.BytesIO(data)) as image:
                image.verify()

        try:
            await asyncio.to_thread(_verify)
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise DocumentError("parse_failed", permanent=True)
        chunk = DocumentChunk(
            chunk_id=f"{document_id}:0000",
            document_id=document_id,
            ordinal=0,
            kind="figure",
            text=f"Image: {filename}",
            image_path=source_path,
        )
        return ParsedDocument(
            chunks=[chunk],
            figure_bytes={source_path: data},
            figure_mime={source_path: mime_type},
        )

    async def close(self) -> None:
        return None
