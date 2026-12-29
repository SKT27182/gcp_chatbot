"""Authenticated user extracted from a verified Firebase ID token."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AuthUser:
    uid: str
    email: str | None = None
    name: str | None = None
    email_verified: bool = True
    auth_time: int | None = None
    auth_session_hash: str | None = None
    session_expires_at: float | None = None
