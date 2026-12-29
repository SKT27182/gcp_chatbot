"""Route a document to Layout Parser, local text, or local image parsing."""

from __future__ import annotations

from app.providers.document_parser.base import DocumentParser, ParseProgress
from app.providers.document_parser.layout_parser import LayoutParserAdapter
from app.providers.document_parser.local_image import LocalImageParser
from app.providers.document_parser.local_text import LocalTextParser
from app.schema import (
    DOCAI_MIME_TYPES,
    IMAGE_MIME_TYPES,
    TEXT_MIME_TYPES,
    DocumentError,
    ParsedDocument,
)


class ParserRouter:
    def __init__(
        self,
        *,
        layout: LayoutParserAdapter,
        text: LocalTextParser | None = None,
        image: LocalImageParser | None = None,
    ) -> None:
        self._layout = layout
        self._text = text or LocalTextParser()
        self._image = image or LocalImageParser()

    async def parse(
        self,
        *,
        data: bytes,
        mime_type: str,
        filename: str,
        document_id: str,
        source_uri: str,
        source_path: str,
        on_progress: ParseProgress | None = None,
    ) -> ParsedDocument:
        parser: DocumentParser
        if mime_type in DOCAI_MIME_TYPES:
            parser = self._layout
        elif mime_type in TEXT_MIME_TYPES:
            parser = self._text
        elif mime_type in IMAGE_MIME_TYPES:
            parser = self._image
        else:
            raise DocumentError("unsupported_mime")
        return await parser.parse(
            data=data,
            mime_type=mime_type,
            filename=filename,
            document_id=document_id,
            source_uri=source_uri,
            source_path=source_path,
            on_progress=on_progress,
        )

    async def close(self) -> None:
        await self._layout.close()
