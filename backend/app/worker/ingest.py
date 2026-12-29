"""Private Cloud Run worker — Pub/Sub push handler for document jobs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.providers.blob.factory import create_blob_store
from app.providers.document_parser.factory import create_document_parser
from app.providers.document_store.factory import create_document_store
from app.providers.embeddings.factory import create_embedding_client
from app.providers.job_store.factory import create_job_store
from app.providers.queue.factory import create_document_queue_client
from app.providers.vector.factory import create_vector_router
from app.services.document_delete_processor import DocumentDeleteProcessor
from app.services.document_ingest_processor import DocumentIngestProcessor
from app.services.document_job_service import DocumentJobService
from app.services.document_reconciler import DocumentReconciler
from app.utils.logger import get_logger, setup_logging
from app.worker.main import PubSubPushEnvelope, decode_job_envelope


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings: Settings = app.state.settings
    setup_logging(settings)
    logger = get_logger(__name__)

    jobs = create_job_store(settings)
    documents = create_document_store(settings)
    blobs = create_blob_store(settings)
    parser = create_document_parser(settings)
    embeddings = create_embedding_client(settings)
    vectors = create_vector_router(settings)
    document_queue = create_document_queue_client(settings)
    document_jobs = DocumentJobService(queue=document_queue, jobs=jobs)
    app.state.ingest_processor = DocumentIngestProcessor(
        jobs=jobs,
        documents=documents,
        blobs=blobs,
        parser=parser,
        embeddings=embeddings,
        vectors=vectors,
        settings=settings,
    )
    app.state.delete_processor = DocumentDeleteProcessor(
        jobs=jobs,
        documents=documents,
        blobs=blobs,
        vectors=vectors,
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
    logger.info(
        "Ingest worker started env=%s documents_enabled=%s bucket=%s",
        settings.environment,
        settings.documents_enabled,
        settings.gcs_documents_bucket or "(none)",
    )
    yield
    for client in (jobs, documents, blobs, parser, embeddings, vectors, document_queue):
        closer = getattr(client, "close", None)
        if closer is None:
            continue
        result = closer()
        if hasattr(result, "__await__"):
            await result
    logger.info("Ingest worker shutting down")


def create_ingest_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title=f"{settings.app_name}-ingest", lifespan=lifespan)
    app.state.settings = settings

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "app": f"{settings.app_name}-ingest",
            "environment": settings.environment,
        }

    @app.post("/internal/pubsub/document")
    async def pubsub_document_push(request: Request) -> dict[str, str]:
        logger = get_logger(__name__)
        try:
            body = await request.json()
            push = PubSubPushEnvelope.model_validate(body)
            envelope = decode_job_envelope(push.message)
        except (ValidationError, ValueError, json.JSONDecodeError) as exc:
            logger.warning("Malformed Pub/Sub push: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="malformed_pubsub_message",
            ) from exc

        logger.info(
            "Document push job_id=%s type=%s user_id=%s document_id=%s delivery=%s",
            envelope.job_id,
            envelope.job_type,
            envelope.user_id,
            envelope.document_id,
            push.deliveryAttempt,
        )
        processor = (
            request.app.state.delete_processor
            if envelope.job_type == "delete_document"
            else request.app.state.ingest_processor
        )
        try:
            async with asyncio.timeout(settings.document_worker_timeout_seconds):
                result = await processor.process(envelope)
        except TimeoutError as exc:
            logger.exception("Document job timed out job_id=%s", envelope.job_id)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="document job timed out",
            ) from exc
        except Exception as exc:
            logger.exception("Ingest processing failed job_id=%s", envelope.job_id)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="document job failed",
            ) from exc

        if result == "skipped":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="document job lease held",
            )
        return {"status": result}

    @app.post("/internal/reconcile")
    async def reconcile_documents(request: Request) -> dict[str, int]:
        reconciler = request.app.state.document_reconciler
        return await reconciler.run_all()

    return app


app = create_ingest_app()
