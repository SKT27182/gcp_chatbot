"""Chat orchestration: load history → optional RAG → call LLM → persist turns."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from app.core.config import Settings
from app.providers.deadline import with_deadline
from app.providers.llm.base import LLMClient
from app.providers.llm.models import resolve_chat_model
from app.providers.store.base import ChatStore
from app.schema import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    Citation,
    DocumentError,
    SessionHistoryResponse,
    SessionListResponse,
    SessionSummary,
)
from app.services.rag_service import RagService, citations_used
from app.services.title_job_service import TitleJobService
from app.utils.logger import get_logger

logger = get_logger(__name__)


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


def _stream_error_event(exc: BaseException) -> dict[str, str]:
    """Client-safe SSE error. Internal exception text stays in logs only."""
    if isinstance(exc, DocumentError):
        return {"type": "error", "code": exc.code, "detail": exc.code}
    code = "empty_response" if "empty" in str(exc).lower() else "llm_failed"
    return {
        "type": "error",
        "code": code,
        "detail": "Failed to stream chat reply",
    }


class ChatService:
    def __init__(
        self,
        *,
        llm: LLMClient,
        store: ChatStore,
        settings: Settings,
        title_jobs: TitleJobService | None = None,
        rag: RagService | None = None,
    ) -> None:
        self._llm = llm
        self._store = store
        self._settings = settings
        self._title_jobs = title_jobs
        self._rag = rag

    async def _maybe_enqueue_title(
        self,
        *,
        session_id: str,
        user_id: str | None,
    ) -> None:
        if not user_id or self._title_jobs is None:
            return
        if not self._settings.jobs_enabled:
            return
        await self._title_jobs.enqueue_generate_title(
            user_id=user_id,
            session_id=session_id,
        )

    async def _retrieve(self, request: ChatRequest, *, user_id: str | None):
        if self._rag is None or not user_id or not self._settings.documents_enabled:
            return None
        if request.rag is not None and not request.rag.enabled:
            return None
        scope = request.rag.document_ids if request.rag is not None else None
        if scope is None:
            scope = (await self._load_scope(request.session_id, user_id=user_id) or []) if request.session_id else []
        return await self._rag.retrieve(
            user_id=user_id,
            query=request.message,
            rag=request.rag,
            document_ids=scope,
        )

    async def _hydrate(self, citations: list[Citation]) -> list[Citation]:
        if self._rag is None or not citations:
            return citations
        return await self._rag.hydrate_citations(citations)

    async def _persist_scope(
        self,
        session_id: str,
        document_ids: list[str],
        *,
        user_id: str | None,
    ) -> None:
        putter = getattr(self._store, "put_session_rag_scope", None)
        if putter is not None:
            await putter(session_id, document_ids, user_id=user_id)

    async def _load_scope(
        self,
        session_id: str,
        *,
        user_id: str | None,
    ) -> list[str] | None:
        getter = getattr(self._store, "get_session_rag_scope", None)
        if getter is None:
            return None
        return await getter(session_id, user_id=user_id)

    async def chat(self, request: ChatRequest, *, user_id: str | None = None) -> ChatResponse:
        model = resolve_chat_model(
            request.model,
            default_model=self._settings.litellm_model,
        )
        turn_id = request.turn_id or uuid.uuid4().hex
        session_id = request.session_id or turn_id
        history = await self._store.get_messages(
            session_id,
            limit=self._settings.chat_history_limit,
            user_id=user_id,
        )
        if request.rag is not None and request.rag.document_ids is not None:
            await self._persist_scope(
                session_id,
                request.rag.document_ids,
                user_id=user_id,
            )
        cached = next(
            (
                message
                for message in history
                if message.message_id == f"{turn_id}:assistant"
            ),
            None,
        )
        if cached is not None:
            citations = cached.citations or []
            return ChatResponse(
                session_id=session_id,
                reply=cached.content,
                citations=await self._hydrate(citations),
                documents_used=bool(citations),
            )

        user_message = ChatMessage(
            message_id=f"{turn_id}:user",
            role="user",
            content=request.message,
            created_at=datetime.now(UTC),
        )
        await self._store.append_messages(session_id, [user_message], user_id=user_id)
        prompt_messages = [*history, user_message]
        rag_result = await self._retrieve(request, user_id=user_id)

        logger.info(
            "Generating reply session_id=%s history_len=%s user_id=%s model=%s rag=%s",
            session_id,
            len(history),
            user_id,
            model,
            bool(rag_result and rag_result.documents_used),
        )
        reply_text = await with_deadline(
            self._llm.generate(
                prompt_messages,
                model=model,
                system_instruction=rag_result.system_instruction if rag_result and rag_result.documents_used else None,
                images=rag_result.images if rag_result and rag_result.images else None,
            ),
            seconds=self._settings.adapter_timeout_seconds,
            label="chat_generation",
        )

        citations = rag_result.citations if rag_result and rag_result.documents_used else []
        citations = citations_used(reply_text, citations)
        assistant_message = ChatMessage(
            message_id=f"{turn_id}:assistant",
            role="assistant",
            content=reply_text,
            created_at=datetime.now(UTC),
            citations=citations or None,
        )
        await self._store.append_messages(session_id, [assistant_message], user_id=user_id)
        await self._maybe_enqueue_title(session_id=session_id, user_id=user_id)

        return ChatResponse(
            session_id=session_id,
            reply=reply_text,
            citations=await self._hydrate(citations),
            documents_used=bool(rag_result and rag_result.documents_used),
        )

    async def chat_stream(
        self,
        request: ChatRequest,
        *,
        user_id: str | None = None,
    ) -> AsyncIterator[str]:
        """Yield SSE `data:` lines: session, token*, done | error."""
        model = resolve_chat_model(
            request.model,
            default_model=self._settings.litellm_model,
        )
        turn_id = request.turn_id or uuid.uuid4().hex
        session_id = request.session_id or turn_id
        yield _sse({"type": "session", "session_id": session_id})

        try:
            history = await self._store.get_messages(
                session_id,
                limit=self._settings.chat_history_limit,
                user_id=user_id,
            )
            if request.rag is not None and request.rag.document_ids is not None:
                await self._persist_scope(
                    session_id,
                    request.rag.document_ids,
                    user_id=user_id,
                )
            cached = next(
                (
                    message
                    for message in history
                    if message.message_id == f"{turn_id}:assistant"
                ),
                None,
            )
            if cached is not None:
                yield _sse({"type": "token", "content": cached.content})
                hydrated = await self._hydrate(cached.citations or [])
                yield _sse(
                    {
                        "type": "done",
                        "session_id": session_id,
                        "citations": [c.model_dump() for c in hydrated],
                        "documents_used": bool(hydrated),
                    }
                )
                return
            user_message = ChatMessage(
                message_id=f"{turn_id}:user",
                role="user",
                content=request.message,
                created_at=datetime.now(UTC),
            )
            await self._store.append_messages(session_id, [user_message], user_id=user_id)
            prompt_messages = [*history, user_message]
            rag_result = await self._retrieve(request, user_id=user_id)

            logger.info(
                "Streaming reply session_id=%s history_len=%s user_id=%s model=%s rag=%s",
                session_id,
                len(history),
                user_id,
                model,
                bool(rag_result and rag_result.documents_used),
            )

            chunks: list[str] = []
            stream = self._llm.generate_stream(
                prompt_messages,
                model=model,
                system_instruction=(
                    rag_result.system_instruction if rag_result and rag_result.documents_used else None
                ),
                images=rag_result.images if rag_result and rag_result.images else None,
            )
            while True:
                try:
                    token = await with_deadline(
                        anext(stream),
                        seconds=self._settings.adapter_timeout_seconds,
                        label="chat_stream_token",
                    )
                except StopAsyncIteration:
                    break
                chunks.append(token)
                yield _sse({"type": "token", "content": token})

            reply_text = "".join(chunks).strip()
            if not reply_text:
                raise RuntimeError("LLM returned an empty streamed response")

            citations = rag_result.citations if rag_result and rag_result.documents_used else []
            citations = citations_used(reply_text, citations)
            assistant_message = ChatMessage(
                message_id=f"{turn_id}:assistant",
                role="assistant",
                content=reply_text,
                created_at=datetime.now(UTC),
                citations=citations or None,
            )
            await self._store.append_messages(session_id, [assistant_message], user_id=user_id)
            await self._maybe_enqueue_title(session_id=session_id, user_id=user_id)
            hydrated = await self._hydrate(citations)
            yield _sse(
                {
                    "type": "done",
                    "session_id": session_id,
                    "citations": [c.model_dump() for c in hydrated],
                    "documents_used": bool(rag_result and rag_result.documents_used),
                }
            )
        except Exception as exc:
            logger.exception("Chat stream failed session_id=%s", session_id)
            yield _sse(_stream_error_event(exc))

    async def get_history(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
    ) -> SessionHistoryResponse:
        messages = await self._store.get_messages(
            session_id,
            limit=self._settings.chat_history_limit,
            user_id=user_id,
        )
        hydrated: list[ChatMessage] = []
        for message in messages:
            if message.citations:
                hydrated.append(
                    message.model_copy(update={"citations": await self._hydrate(message.citations)})
                )
            else:
                hydrated.append(message)
        scope = await self._load_scope(
            session_id,
            user_id=user_id,
        )
        return SessionHistoryResponse(
            session_id=session_id,
            messages=hydrated,
            rag_document_ids=scope or [],
        )

    async def put_rag_scope(
        self,
        session_id: str,
        document_ids: list[str],
        *,
        user_id: str | None = None,
    ) -> list[str]:
        return await self._store.put_session_rag_scope(
            session_id,
            document_ids,
            user_id=user_id,
        )

    async def list_sessions(
        self,
        *,
        limit: int = 50,
        user_id: str | None = None,
    ) -> SessionListResponse:
        sessions: list[SessionSummary] = await self._store.list_sessions(
            limit=limit,
            user_id=user_id,
        )
        return SessionListResponse(sessions=sessions)

    async def delete_session(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
    ) -> bool:
        deleted = await self._store.delete_session(session_id, user_id=user_id)
        if deleted:
            logger.info("Deleted chat session_id=%s user_id=%s", session_id, user_id)
        return deleted
