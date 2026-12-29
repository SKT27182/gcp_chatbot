"""Optional OpenTelemetry setup.

Install the ``tracing`` extra and set ``OTEL_EXPORTER=gcp`` to export spans.
The default path is intentionally dependency-free and does nothing.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable

logger = logging.getLogger(__name__)


def configure_tracing(service_name: str) -> Callable[[], None]:
    """Configure the selected trace exporter and return its shutdown callback."""
    exporter = os.getenv("OTEL_EXPORTER", "").strip().lower()
    if not exporter:
        return lambda: None
    if exporter != "gcp":
        logger.warning("Unsupported OTEL_EXPORTER=%s; tracing disabled", exporter)
        return lambda: None

    try:
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.trace import set_tracer_provider
    except ImportError:
        logger.warning(
            "OTEL_EXPORTER=gcp but tracing dependencies are absent; "
            "install with `uv sync --extra tracing`"
        )
        return lambda: None

    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name})
    )
    provider.add_span_processor(BatchSpanProcessor(CloudTraceSpanExporter()))
    set_tracer_provider(provider)
    logger.info("OpenTelemetry tracing enabled exporter=gcp service=%s", service_name)
    return provider.shutdown
