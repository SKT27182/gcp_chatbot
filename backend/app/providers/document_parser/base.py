"""Document parser protocol."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol, runtime_checkable

from app.schema import ParsedDocument

ParseProgress = Callable[[int, int], Awaitable[None]]


@runtime_checkable
class DocumentParser(Protocol):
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
    ) -> ParsedDocument: ...

    async def close(self) -> None: ...
