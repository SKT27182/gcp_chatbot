"""Curated Gemini chat models — ADC only; multimodal RAG needs Gemini."""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_CHAT_MODEL = "vertex_ai/gemini-3.5-flash-lite"


@dataclass(frozen=True)
class VertexModel:
    """One selectable Vertex Gemini model."""

    id: str
    family: str
    label: str
    location: str
    multimodal: bool = True


VERTEX_MODELS: tuple[VertexModel, ...] = (
    VertexModel("vertex_ai/gemini-3.7-flash", "Gemini", "Gemini 3.7 Flash", "global"),
    VertexModel("vertex_ai/gemini-3.6-flash", "Gemini", "Gemini 3.6 Flash", "global"),
    VertexModel("vertex_ai/gemini-3.5-flash", "Gemini", "Gemini 3.5 Flash", "global"),
    VertexModel(DEFAULT_CHAT_MODEL, "Gemini", "Gemini 3.5 Flash-Lite", "global"),
    VertexModel("vertex_ai/gemini-2.5-flash", "Gemini", "Gemini 2.5 Flash", "global"),
    VertexModel("vertex_ai/gemini-2.5-pro", "Gemini", "Gemini 2.5 Pro", "global"),
)

_BY_ID: dict[str, VertexModel] = {model.id: model for model in VERTEX_MODELS}


class UnknownChatModelError(ValueError):
    """Raised when a chat request asks for a model outside the Gemini allowlist."""

    def __init__(self, model: str) -> None:
        super().__init__(f"Unknown or disallowed model: {model}")
        self.model = model


def get_vertex_model(model_id: str) -> VertexModel | None:
    return _BY_ID.get(model_id)


def list_vertex_models() -> list[VertexModel]:
    return list(VERTEX_MODELS)


def default_chat_model(configured: str) -> str:
    """Fallback for omitted request model: env default if allowlisted, else Flash-Lite."""
    if configured in _BY_ID:
        return configured
    return DEFAULT_CHAT_MODEL


def resolve_chat_model(requested: str | None, *, default_model: str) -> str:
    """Return an allowlisted Gemini model id, or raise UnknownChatModelError."""
    if requested is None or not requested.strip():
        return default_chat_model(default_model)
    cleaned = requested.strip()
    if cleaned not in _BY_ID:
        raise UnknownChatModelError(cleaned)
    return cleaned
