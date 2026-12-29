"""Document AI Layout Parser adapter for PDF / HTML."""

from __future__ import annotations

import asyncio
import io
from typing import Any

from app.core.config import Settings
from app.providers.deadline import with_deadline
from app.providers.document_parser.base import ParseProgress
from app.schema import DocumentChunk, DocumentError, ParsedDocument
from app.utils.logger import get_logger

logger = get_logger(__name__)


class LayoutParserClient:
    """Narrow client so tests inject fakes without Document AI."""

    async def process(
        self,
        *,
        mime_type: str,
        gcs_uri: str | None = None,
        data: bytes | None = None,
    ) -> Any: ...


class LayoutParserAdapter:
    def __init__(
        self,
        settings: Settings,
        *,
        client: LayoutParserClient | None = None,
        max_pdf_pages: int | None = None,
        max_chunks: int | None = None,
    ) -> None:
        self._settings = settings
        self._client = client
        self._max_pdf_pages = settings.max_pdf_pages if max_pdf_pages is None else max_pdf_pages
        self._max_pdf_total_pages = settings.max_pdf_total_pages
        self._docai_max_bytes = settings.docai_max_bytes
        self._max_chunks = settings.max_chunks_per_doc if max_chunks is None else max_chunks

    def _live_client(self) -> LayoutParserClient:
        if self._client is None:
            self._client = _DocumentAiClient(self._settings)
        return self._client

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
        _ = filename, source_path, source_uri
        if mime_type == "application/pdf":
            return await self._parse_pdf(
                data=data,
                document_id=document_id,
                on_progress=on_progress,
            )

        try:
            document = await with_deadline(
                self._live_client().process(mime_type=mime_type, data=data),
                seconds=self._settings.adapter_timeout_seconds,
                label="document_ai",
            )
        except DocumentError:
            raise
        except Exception as exc:
            _reraise_docai(exc, document_id=document_id)

        if on_progress is not None:
            await on_progress(1, 1)

        chunks, figure_bytes, figure_mime = _extract(document, document_id, self._max_chunks)
        if not chunks:
            raise DocumentError("empty_document")
        return ParsedDocument(
            chunks=chunks,
            blocks=_source_blocks(document, document_id, chunks),
            figure_bytes=figure_bytes,
            figure_mime=figure_mime,
        )

    async def _parse_pdf(
        self,
        *,
        data: bytes,
        document_id: str,
        on_progress: ParseProgress | None = None,
    ) -> ParsedDocument:
        source_page_count = await asyncio.to_thread(_pdf_page_count, data)
        page_count = source_page_count
        truncated = False
        truncation_reason: str | None = None
        if source_page_count > self._max_pdf_total_pages:
            logger.warning(
                "PDF truncated document_id=%s pages=%s cap=%s",
                document_id,
                source_page_count,
                self._max_pdf_total_pages,
            )
            data = await asyncio.to_thread(_pdf_first_pages, data, self._max_pdf_total_pages)
            page_count = self._max_pdf_total_pages
            truncated = True
            truncation_reason = "page_limit"

        batches = await asyncio.to_thread(
            split_pdf_for_docai,
            data,
            max_pages=self._max_pdf_pages,
            max_bytes=self._docai_max_bytes,
        )
        logger.info(
            "Layout Parser PDF document_id=%s pages=%s batches=%s",
            document_id,
            page_count,
            len(batches),
        )

        chunks: list[DocumentChunk] = []
        blocks: list[DocumentChunk] = []
        figure_bytes: dict[str, bytes] = {}
        figure_mime: dict[str, str] = {}
        ordinal = 0
        batch_count = len(batches)
        for index, (start_page, part) in enumerate(batches, start=1):
            if ordinal >= self._max_chunks:
                truncated = True
                truncation_reason = truncation_reason or "chunk_limit"
                break
            try:
                document = await with_deadline(
                    self._live_client().process(
                        mime_type="application/pdf",
                        data=part,
                    ),
                    seconds=self._settings.adapter_timeout_seconds,
                    label="document_ai",
                )
            except DocumentError:
                raise
            except Exception as exc:
                _reraise_docai(exc, document_id=document_id, start_page=start_page)

            remaining = self._max_chunks - ordinal
            part_chunks, part_figures, _part_mime = _extract(document, document_id, remaining)
            page_shift = start_page - 1
            for block in _source_blocks(document, document_id, part_chunks):
                if block.kind == "figure" and block.image_path in part_figures:
                    old_path = block.image_path
                    new_path = f"figures/source-{len(blocks)}"
                    figure_bytes[new_path] = part_figures[old_path]
                    figure_mime[new_path] = "image/png"
                    block = block.model_copy(update={"image_path": new_path})
                blocks.append(block.model_copy(update={"page": (block.page or 1) + page_shift}))
            for chunk in part_chunks:
                image_path = chunk.image_path
                if chunk.kind == "figure" and chunk.image_path and chunk.image_path in part_figures:
                    image_path = f"figures/{ordinal}"
                    figure_bytes[image_path] = part_figures[chunk.image_path]
                    figure_mime[image_path] = "image/png"
                page = chunk.page + page_shift if chunk.page else start_page
                chunks.append(
                    chunk.model_copy(
                        update={
                            "chunk_id": f"{document_id}:{ordinal:04d}",
                            "ordinal": ordinal,
                            "page": page,
                            "image_path": image_path,
                        }
                    )
                )
                ordinal += 1

            if on_progress is not None:
                await on_progress(index, batch_count)

        if not chunks:
            raise DocumentError("empty_document")
        return ParsedDocument(
            chunks=chunks,
            blocks=blocks,
            page_count=page_count,
            source_page_count=source_page_count,
            indexed_page_count=max((chunk.page or 0 for chunk in chunks), default=0),
            truncated=truncated,
            truncation_reason=truncation_reason,
            figure_bytes=figure_bytes,
            figure_mime=figure_mime,
        )

    async def close(self) -> None:
        return None


class _DocumentAiClient(LayoutParserClient):
    def __init__(self, settings: Settings) -> None:
        from google.cloud import documentai_v1 as documentai

        if not settings.document_ai_processor:
            raise ValueError("DOCUMENT_AI_PROCESSOR is required")
        self._documentai = documentai
        self._processor = settings.document_ai_processor
        self._client = documentai.DocumentProcessorServiceClient()

    async def process(
        self,
        *,
        mime_type: str,
        gcs_uri: str | None = None,
        data: bytes | None = None,
    ) -> Any:
        documentai = self._documentai
        layout = documentai.ProcessOptions.LayoutConfig(
            chunking_config=documentai.ProcessOptions.LayoutConfig.ChunkingConfig(
                chunk_size=512,
                include_ancestor_headings=True,
            ),
            enable_table_annotation=True,
            enable_image_annotation=False,
            return_images=True,
            return_bounding_boxes=True,
        )
        kwargs: dict[str, Any] = {
            "name": self._processor,
            "process_options": documentai.ProcessOptions(layout_config=layout),
            "imageless_mode": False,
        }
        if data is not None:
            kwargs["raw_document"] = documentai.RawDocument(content=data, mime_type=mime_type)
        elif gcs_uri:
            kwargs["gcs_document"] = documentai.GcsDocument(gcs_uri=gcs_uri, mime_type=mime_type)
        else:
            raise ValueError("Document AI process requires gcs_uri or data")
        request = documentai.ProcessRequest(**kwargs)

        def _process() -> Any:
            return self._client.process_document(request=request, retry=None).document

        return await asyncio.to_thread(_process)


def split_pdf_for_docai(
    data: bytes,
    *,
    max_pages: int = 15,
    max_bytes: int = 20 * 1024 * 1024,
) -> list[tuple[int, bytes]]:
    """Split a PDF into online Layout Parser slices.

    Each slice is at most `max_pages` pages and at most `max_bytes` (Document AI
    online process limits). Whichever bound hits first ends the slice. Returns
    ``(1-based start page, pdf bytes)``.
    """
    from pypdf import PdfReader, PdfWriter

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise DocumentError("parse_failed", permanent=True) from exc

    total = len(reader.pages)
    if total == 0:
        raise DocumentError("empty_document")
    if total <= max_pages and len(data) <= max_bytes:
        return [(1, data)]

    batches: list[tuple[int, bytes]] = []
    start = 0
    while start < total:
        writer = PdfWriter()
        chosen_count = 0
        chosen_bytes = b""
        limit = min(max_pages, total - start)
        for count in range(1, limit + 1):
            writer.add_page(reader.pages[start + count - 1])
            buf = io.BytesIO()
            writer.write(buf)
            encoded = buf.getvalue()
            if len(encoded) > max_bytes:
                break
            chosen_count = count
            chosen_bytes = encoded
        if chosen_count == 0:
            raise DocumentError("too_large")
        batches.append((start + 1, chosen_bytes))
        start += chosen_count
    return batches


def _pdf_first_pages(data: bytes, max_pages: int) -> bytes:
    from pypdf import PdfReader, PdfWriter

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise DocumentError("parse_failed", permanent=True) from exc
    writer = PdfWriter()
    for page in reader.pages[:max_pages]:
        writer.add_page(page)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _pdf_page_count(data: bytes) -> int:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        return len(reader.pages)
    except Exception as exc:
        raise DocumentError("parse_failed", permanent=True) from exc


def _extract(document: Any, document_id: str, max_chunks: int) -> tuple[
    list[DocumentChunk],
    dict[str, bytes],
    dict[str, str],
]:
    chunks: list[DocumentChunk] = []
    figure_bytes: dict[str, bytes] = {}
    figure_mime: dict[str, str] = {}
    ordinal = 0

    chunked = getattr(document, "chunked_document", None)
    raw_chunks = list(getattr(chunked, "chunks", None) or [])
    for item in raw_chunks:
        if ordinal >= max_chunks:
            break
        text = (getattr(item, "content", None) or "").strip()
        if not text:
            continue
        kind = "table" if _looks_like_table(text) else "text"
        page = _first_page(item)
        headings = list(getattr(item, "source_block_ids", None) or [])
        chunks.append(
            DocumentChunk(
                chunk_id=f"{document_id}:{ordinal:04d}",
                document_id=document_id,
                ordinal=ordinal,
                kind=kind,
                text=text,
                page=page,
                heading_path=[str(h) for h in headings[:8]],
            )
        )
        ordinal += 1

    for page_index, page in enumerate(getattr(document, "pages", None) or []):
        if ordinal >= max_chunks:
            break
        page_image = getattr(page, "image", None)
        content = getattr(page_image, "content", None) if page_image is not None else None
        if not content:
            continue
        for visual in getattr(page, "visual_elements", None) or []:
            vtype = str(getattr(visual, "type_", None) or getattr(visual, "type", "") or "").lower()
            if vtype not in ("figure", "image", "photo", "chart", "diagram"):
                continue
            crop = _crop_visual(content, visual)
            if not crop:
                logger.warning(
                    "Figure crop failed document_id=%s page=%s",
                    document_id,
                    page_index + 1,
                )
                continue
            image_path = f"figures/{ordinal}"
            figure_bytes[image_path] = crop
            figure_mime[image_path] = "image/png"
            chunks.append(
                DocumentChunk(
                    chunk_id=f"{document_id}:{ordinal:04d}",
                    document_id=document_id,
                    ordinal=ordinal,
                    kind="figure",
                    text=f"Figure on page {page_index + 1}",
                    page=page_index + 1,
                    image_path=image_path,
                )
            )
            ordinal += 1
            if ordinal >= max_chunks:
                break

    return chunks, figure_bytes, figure_mime


def _looks_like_table(text: str) -> bool:
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return False
    pipes = sum(1 for line in lines if line.count("|") >= 2)
    return pipes >= max(2, len(lines) // 2)


def _first_page(chunk: Any) -> int | None:
    page_span = getattr(chunk, "page_span", None)
    if page_span is not None:
        page_start = getattr(page_span, "page_start", None)
        if page_start:
            return int(page_start)
    return None


def _crop_visual(page_image: bytes, visual: Any) -> bytes | None:
    try:
        from PIL import Image
    except ImportError:
        return bytes(page_image)
    layout = getattr(visual, "layout", None)
    poly = getattr(layout, "bounding_poly", None) if layout is not None else None
    vertices = list(getattr(poly, "normalized_vertices", None) or []) if poly is not None else []
    if len(vertices) < 2:
        return None
    try:
        image = Image.open(io.BytesIO(page_image)).convert("RGB")
    except Exception:
        logger.warning("Pillow could not decode a page image for cropping", exc_info=True)
        return None
    xs = [float(getattr(v, "x", 0.0)) for v in vertices]
    ys = [float(getattr(v, "y", 0.0)) for v in vertices]
    left = max(0, int(min(xs) * image.width))
    top = max(0, int(min(ys) * image.height))
    right = min(image.width, int(max(xs) * image.width))
    bottom = min(image.height, int(max(ys) * image.height))
    if right - left < 8 or bottom - top < 8:
        return None
    cropped = image.crop((left, top, right, bottom))
    buf = io.BytesIO()
    cropped.save(buf, format="PNG")
    return buf.getvalue()


_RETRYABLE_HTTP = frozenset({408, 429, 499, 500, 502, 503, 504})
_RETRYABLE_NAMES = frozenset(
    {
        "Aborted",
        "DeadlineExceeded",
        "GatewayTimeout",
        "InternalServerError",
        "ResourceExhausted",
        "RetryError",
        "ServiceUnavailable",
        "TooManyRequests",
    }
)
_RETRYABLE_GRPC = frozenset(
    {"ABORTED", "DEADLINE_EXCEEDED", "INTERNAL", "RESOURCE_EXHAUSTED", "UNAVAILABLE"}
)


def _is_transient_docai(exc: BaseException) -> bool:
    code = getattr(exc, "code", None)
    if isinstance(code, int) and code in _RETRYABLE_HTTP:
        return True
    grpc = getattr(exc, "grpc_status_code", None)
    grpc_name = getattr(grpc, "name", None)
    if isinstance(grpc_name, str) and grpc_name in _RETRYABLE_GRPC:
        return True
    return type(exc).__name__ in _RETRYABLE_NAMES


def _reraise_docai(
    exc: BaseException,
    *,
    document_id: str,
    start_page: int | None = None,
) -> None:
    if _is_transient_docai(exc):
        logger.warning(
            "Document AI transient failure document_id=%s start_page=%s",
            document_id,
            start_page,
            extra={"exc": type(exc).__name__},
        )
        raise DocumentError("parse_unavailable") from exc
    logger.exception(
        "Document AI process failed document_id=%s start_page=%s",
        document_id,
        start_page,
    )
    raise DocumentError("parse_failed", permanent=type(exc).__name__ in {"InvalidArgument", "BadRequest"}) from None


def _source_blocks(document: Any, document_id: str, fallback: list[DocumentChunk]) -> list[DocumentChunk]:
    """Retain layout primitives instead of already-sized Document AI chunks."""
    result = []
    def walk(block, headings=(), inherited_page=1):
        page = _first_page(block) or inherited_page
        text_block = getattr(block, "text_block", None)
        text = str(getattr(text_block, "text", "") or "").strip()
        kind = str(getattr(text_block, "type_", "") or "")
        children = list(getattr(text_block, "blocks", None) or [])
        next_headings = (*headings, text) if kind.startswith("heading") and text else headings
        if text and (not children or kind.startswith("heading")):
            result.append(DocumentChunk(chunk_id=f"{document_id}:source-{len(result)}", document_id=document_id,
                ordinal=len(result), text=text, page=page, heading_path=list(headings[-8:])))
        for child in children:
            walk(child, next_headings, page)
        table = getattr(block, "table_block", None)
        table_lines = []
        for row in [*list(getattr(table, "header_rows", None) or []), *list(getattr(table, "body_rows", None) or [])]:
            cells = []
            for cell in getattr(row, "cells", []):
                before = len(result)
                for child in getattr(cell, "blocks", []):
                    walk(child, headings, page)
                cells.append(" ".join(item.text for item in result[before:]))
                del result[before:]
            table_lines.append(" | ".join(cells))
        if any(table_lines):
            result.append(DocumentChunk(chunk_id=f"{document_id}:source-{len(result)}", document_id=document_id,
                ordinal=len(result), kind="table", text="\n".join(table_lines), page=page, heading_path=list(headings[-8:])))
        listing = getattr(block, "list_block", None)
        for entry in getattr(listing, "list_entries", []):
            for child in getattr(entry, "blocks", []):
                walk(child, headings, page)
    layout = getattr(document, "document_layout", None)
    for block in getattr(layout, "blocks", []):
        walk(block)
    if not result:
        result = [item.model_copy(deep=True) for item in fallback if item.kind != "figure"]
    result.extend(item.model_copy(deep=True) for item in fallback if item.kind == "figure")
    return result
