"""Magic-byte MIME validation. Do not trust the client-declared type."""

from __future__ import annotations

from app.schema import DocumentError, IMAGE_MIME_TYPES, TEXT_MIME_TYPES


def sniff_mime(data: bytes, declared: str) -> str:
    if not data:
        raise DocumentError("empty_document")
    if data.startswith(b"%PDF"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    lowered = data.lstrip()[:64].lower()
    if lowered.startswith(b"<!doctype html") or lowered.startswith(b"<html"):
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DocumentError("invalid_utf8") from exc
        return "text/html"
    if declared in TEXT_MIME_TYPES:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DocumentError("invalid_utf8") from exc
        return declared
    if declared in IMAGE_MIME_TYPES and _looks_like_image(data):
        return declared
    if declared in ("application/pdf", "text/html"):
        raise DocumentError("unsupported_mime")
    if declared in IMAGE_MIME_TYPES:
        raise DocumentError("parse_failed", permanent=True)
    return declared


def _looks_like_image(data: bytes) -> bool:
    return (
        data.startswith(b"\x89PNG")
        or data.startswith(b"\xff\xd8\xff")
        or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")
        or data[4:8] == b"ftyp"
    )
