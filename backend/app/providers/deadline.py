"""Async deadline helper for provider calls."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")


async def with_deadline(awaitable: Awaitable[T], *, seconds: float, label: str = "operation") -> T:
    """Wait for awaitable or raise TimeoutError with a stable label."""
    try:
        return await asyncio.wait_for(awaitable, timeout=seconds)
    except TimeoutError as exc:
        raise TimeoutError(f"{label} timed out after {seconds:.0f}s") from exc


async def call_with_deadline(
    fn: Callable[[], Awaitable[T]],
    *,
    seconds: float,
    label: str,
) -> T:
    return await with_deadline(fn(), seconds=seconds, label=label)
