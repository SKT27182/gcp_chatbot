"""FastAPI application entrypoint."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request as StarletteRequest
from starlette.responses import Response
from starlette.responses import JSONResponse

from app.api.routes import auth, chat, documents, health
from app.providers.auth_session.firestore import FirestoreAuthSessionStore
from app.services.auth_session_service import AuthSessionService, SessionExpired
from app.auth.firebase import init_firebase_admin
from app.core.config import Settings, get_settings
from app.providers.blob.factory import create_blob_store
from app.providers.document_store.factory import create_document_store
from app.providers.embeddings.factory import create_embedding_client
from app.providers.job_store.factory import create_job_store
from app.providers.llm.factory import create_llm_client
from app.providers.queue.factory import create_document_queue_client, create_queue_client
from app.providers.rate_limit import TokenBucket
from app.providers.reranker.factory import create_reranker
from app.providers.store.factory import create_chat_store
from app.providers.vector.factory import create_vector_router
from app.services.chat_service import ChatService
from app.services.document_job_service import DocumentJobService
from app.services.document_reconciler import DocumentReconciler
from app.services.document_service import DocumentService
from app.services.rag_service import RagService
from app.services.title_job_service import TitleJobService
from app.utils.logger import get_logger, setup_logging
from app.utils.request_context import bind_request_id
from app.utils.tracing import configure_tracing


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings: Settings = app.state.settings
    setup_logging(settings)
    logger = get_logger(__name__)
    # Optional: no-op unless OTEL_EXPORTER is configured.
    shutdown_tracing = configure_tracing(settings.app_name)

    if not settings.auth_disabled:
        init_firebase_admin(settings)
        app.state.auth_session_service = AuthSessionService(FirestoreAuthSessionStore(settings))

    llm = create_llm_client(settings)
    store = create_chat_store(settings)
    queue = create_queue_client(settings)
    jobs = create_job_store(settings)
    title_jobs = TitleJobService(queue=queue, jobs=jobs)

    documents = create_document_store(settings)
    blobs = create_blob_store(settings)
    embeddings = create_embedding_client(settings)
    vectors = create_vector_router(settings)
    document_queue = create_document_queue_client(settings)
    document_jobs = DocumentJobService(queue=document_queue, jobs=jobs)
    rag = RagService(
        embeddings=embeddings,
        vectors=vectors,
        documents=documents,
        blobs=blobs,
        settings=settings,
        reranker=create_reranker(settings),
    )
    app.state.rate_limiter = TokenBucket(
        rate=settings.rate_limit_per_second,
        burst=settings.rate_limit_burst,
    )
    app.state.chat_service = ChatService(
        llm=llm,
        store=store,
        settings=settings,
        title_jobs=title_jobs,
        rag=rag,
    )
    app.state.queue_client = queue
    app.state.job_store = jobs
    app.state.title_job_service = title_jobs
    app.state.document_service = DocumentService(
        documents=documents,
        blobs=blobs,
        jobs=jobs,
        vectors=vectors,
        document_jobs=document_jobs,
        settings=settings,
    )
    app.state.document_reconciler = DocumentReconciler(
        documents=documents,
        jobs=jobs,
        queue=document_queue,
        document_jobs=document_jobs,
        settings=settings,
        blobs=blobs,
        vectors=vectors,
    )
    app.state.rag_service = rag

    logger.info(
        "App started name=%s env=%s model=%s auth_disabled=%s jobs_enabled=%s documents_enabled=%s cors=%s",
        settings.app_name,
        settings.environment,
        settings.litellm_model,
        settings.auth_disabled,
        settings.jobs_enabled,
        settings.documents_enabled,
        settings.cors_origin_list,
    )
    yield
    if not settings.auth_disabled:
        await app.state.auth_session_service.store.close()
    for client in (llm, store, queue, jobs, documents, blobs, embeddings, vectors, document_queue):
        closer = getattr(client, "close", None)
        if closer is None:
            continue
        result = closer()
        if hasattr(result, "__await__"):
            await result
    shutdown_tracing()
    logger.info("App shutting down")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    app.state.settings = settings

    @app.exception_handler(SessionExpired)
    async def expired_session(_request, _exc):
        return JSONResponse({"detail": "session_expired"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    class _RequestIdMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: StarletteRequest, call_next) -> Response:
            rid = bind_request_id(request.headers.get("x-request-id"))
            response = await call_next(request)
            response.headers["X-Request-Id"] = rid
            return response

    app.add_middleware(_RequestIdMiddleware)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(chat.router)
    app.include_router(documents.router)
    return app


app = create_app()
