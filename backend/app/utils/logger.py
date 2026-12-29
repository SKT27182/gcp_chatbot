"""Centralized logging setup. Log level comes from Settings / .env (LOG_LEVEL)."""

from __future__ import annotations

import logging
import sys
from typing import TYPE_CHECKING

from app.utils.request_context import current_request_id

if TYPE_CHECKING:
    from app.core.config import Settings

_CONFIGURED = False


class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = current_request_id()
        return True


def setup_logging(settings: Settings | None = None) -> None:
    """Configure root logger once with a consistent format and level."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    if settings is None:
        from app.core.config import get_settings

        settings = get_settings()

    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_RequestIdFilter())
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | rid=%(request_id)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.addFilter(_RequestIdFilter())
    root.setLevel(level)

    logging.getLogger("uvicorn.access").setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("google").setLevel(logging.WARNING)

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a named logger. Call setup_logging() at app startup first."""
    return logging.getLogger(name)
