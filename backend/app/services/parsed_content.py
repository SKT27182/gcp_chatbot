"""Source-checksummed, private parsed-content artifacts independent of chunks."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from pydantic import BaseModel

from app.providers.blob.base import BlobStore
from app.schema import DocumentChunk, DocumentError, ParsedDocument

CACHE_VERSION = 1


class ParsedArtifact(BaseModel):
    version: int = CACHE_VERSION
    checksum: str
    document: ParsedDocument


def cache_prefix(user_id: str, document_id: str, checksum: str) -> str:
    return f"{user_id}/{document_id}/parsed/v{CACHE_VERSION}/{checksum}"


async def load_parsed(blobs: BlobStore, *, user_id: str, document_id: str, checksum: str) -> ParsedDocument | None:
    path = cache_prefix(user_id, document_id, checksum) + "/manifest.json"
    try:
        raw = await blobs.download(path)
    except FileNotFoundError:
        return None
    # A corrupt/mismatched cache must not silently invoke paid parsing again.
    try:
        artifact = ParsedArtifact.model_validate_json(raw)
    except ValueError:
        raise DocumentError("parse_cache_invalid", permanent=True) from None
    if artifact.version != CACHE_VERSION or artifact.checksum != checksum:
        raise DocumentError("parse_cache_invalid", permanent=True)
    document = artifact.document
    prefix = cache_prefix(user_id, document_id, checksum) + "/figures/"
    for block in document.blocks:
        if block.document_id != document_id:
            raise DocumentError("parse_cache_invalid", permanent=True)
        if block.kind == "figure" and block.image_path and not (
            block.image_path.startswith(prefix) or block.image_path == f"{user_id}/{document_id}/source"
        ):
            raise DocumentError("parse_cache_invalid", permanent=True)
    return document


async def save_parsed(blobs: BlobStore, parsed: ParsedDocument, *, user_id: str, document_id: str,
                      checksum: str, source: str, check_owner: Callable[[], Awaitable[None]]) -> ParsedDocument:
    prefix = cache_prefix(user_id, document_id, checksum)
    blocks: list[DocumentChunk] = []
    mime_types: dict[str, str] = {}
    for index, original in enumerate(parsed.blocks or parsed.chunks):
        block = original.model_copy(deep=True)
        if block.kind == "figure" and block.image_path and block.image_path != source:
            image = parsed.figure_bytes.get(block.image_path)
            if image is None:
                raise DocumentError("parse_cache_invalid", permanent=True)
            path = f"{prefix}/figures/{index}"
            await check_owner()
            await blobs.upload(path, image, content_type=parsed.figure_mime.get(block.image_path, "image/png"))
            await check_owner()
            mime_types[path] = parsed.figure_mime.get(block.image_path, "image/png")
            block.image_path = path
        if block.image_path == source:
            mime_types[source] = parsed.figure_mime.get(source, "image/png")
        blocks.append(block)
    cached = parsed.model_copy(update={"blocks": blocks, "chunks": [], "figure_bytes": {}, "figure_mime": mime_types})
    await check_owner()
    manifest = ParsedArtifact(checksum=checksum, document=cached).model_dump_json().encode()
    await blobs.upload(prefix + "/manifest.json", manifest, content_type="application/json")
    await check_owner()
    return cached
