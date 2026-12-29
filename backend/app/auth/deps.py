"""FastAPI auth dependencies."""

from __future__ import annotations
import asyncio
import time
from dataclasses import replace

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.firebase import verify_id_token
from app.auth.models import AuthUser
from app.services.auth_session_service import SessionExpired
from app.auth.url_lifetime import session_deadline

_bearer = HTTPBearer(auto_error=False)


async def get_identity(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> AuthUser:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        user = await asyncio.to_thread(verify_id_token, credentials.credentials)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    return user


def session_error() -> HTTPException:
    return HTTPException(status_code=401, detail="session_expired", headers={"WWW-Authenticate": "Bearer"})


async def get_session_user(request: Request, user: AuthUser = Depends(get_identity)) -> AuthUser:
    token = request.headers.get("X-App-Session")
    if not token or len(token) > 128:
        raise HTTPException(status_code=401, detail="sign_in_required", headers={"WWW-Authenticate": "Bearer"})
    service = request.app.state.auth_session_service
    token_hash = service.digest(token)
    try:
        record = await service.validate(user, token_hash)
    except SessionExpired as exc:
        raise session_error() from exc
    deadline = min(record.idle_expires_at, record.absolute_expires_at)
    session_deadline.set(deadline)
    return replace(user, auth_session_hash=token_hash, session_expires_at=deadline)


async def get_current_user(user: AuthUser = Depends(get_session_user)) -> AuthUser:
    if user.email and not user.email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email address not verified. Please verify your email first.",
        )

    return user


def signed_url_lifetime(user: AuthUser) -> int | None:
    if user.session_expires_at is None:
        return None  # Explicit test dependency overrides do not mint production identities.
    seconds = int(user.session_expires_at - time.time())
    if seconds <= 0:
        raise session_error()
    return seconds
