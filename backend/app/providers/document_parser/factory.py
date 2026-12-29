"""Factory for document parsers."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.document_parser.layout_parser import LayoutParserAdapter
from app.providers.document_parser.local_image import LocalImageParser
from app.providers.document_parser.local_text import LocalTextParser
from app.providers.document_parser.router import ParserRouter
from app.providers.selection import require_cloud_settings, use_memory_adapters
from app.utils.logger import get_logger

logger = get_logger(__name__)


def create_document_parser(settings: Settings) -> ParserRouter:
    if not use_memory_adapters(settings) and settings.documents_enabled:
        require_cloud_settings(
            settings,
            feature="DocumentParser",
            document_ai_processor=settings.document_ai_processor,
        )
    layout = LayoutParserAdapter(settings, max_chunks=100000)
    logger.info(
        "Document parser ready processor=%s",
        settings.document_ai_processor or "(unset)",
    )
    return ParserRouter(
        layout=layout,
        text=LocalTextParser(),
        image=LocalImageParser(),
    )
