"""Request-scoped correlation ids for logs and job envelopes."""

from __future__ import annotations

import contextvars
import uuid

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


def current_request_id() -> str:
    return request_id_var.get("-")


def bind_request_id(value: str | None = None) -> str:
    rid = (value or "").strip() or str(uuid.uuid4())
    request_id_var.set(rid)
    return rid
