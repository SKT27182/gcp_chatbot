"""LLM client protocol — cloud-agnostic interface."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from app.schema import ChatMessage, ImagePart


@runtime_checkable
class LLMClient(Protocol):
    """Generate assistant replies from conversation history."""

    async def generate(
        self,
        messages: list[ChatMessage],
        *,
        system_instruction: str | None = None,
        model: str | None = None,
        images: list[ImagePart] | None = None,
    ) -> str:
        """Return assistant text for the given message history."""
        ...

    def generate_stream(
        self,
        messages: list[ChatMessage],
        *,
        system_instruction: str | None = None,
        model: str | None = None,
        images: list[ImagePart] | None = None,
    ) -> AsyncIterator[str]:
        """Yield assistant text deltas for the given message history."""
        ...

    async def close(self) -> None: ...
