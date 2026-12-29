"""Local Markdown / TXT splitter (~500 tokens, 50 overlap, cap 1000)."""

from __future__ import annotations

from app.schema import DocumentChunk, DocumentError, ParsedDocument
from app.services.chunking import split_text


class LocalTextParser:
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
        _ = mime_type, source_uri, source_path, on_progress
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DocumentError("invalid_utf8") from exc
        pieces = split_text(text)
        if not pieces:
            raise DocumentError("empty_document")
        chunks = [
            DocumentChunk(
                chunk_id=f"{document_id}:{ordinal:04d}",
                document_id=document_id,
                ordinal=ordinal,
                kind="text",
                text=piece,
                token_count=max(1, len(piece.split())),
            )
            for ordinal, piece in enumerate(pieces)
        ]
        return ParsedDocument(chunks=chunks, blocks=[DocumentChunk(chunk_id=f"{document_id}:source", document_id=document_id, ordinal=0, text=text)])

    async def close(self) -> None:
        return None
