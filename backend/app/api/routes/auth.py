from fastapi import APIRouter, Depends, Request, Response, HTTPException
from app.auth.deps import get_identity, get_session_user, session_error
from app.auth.models import AuthUser
from app.schema import AuthSessionResponse
from app.services.auth_session_service import SessionExpired

def no_store(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/auth", tags=["authentication"], dependencies=[Depends(no_store)])


def response(service, record, token=None) -> AuthSessionResponse:
    return AuthSessionResponse(token=token, server_time=service.clock(),
                               idle_expires_at=record.idle_expires_at,
                               absolute_expires_at=record.absolute_expires_at)


@router.post("/session", response_model=AuthSessionResponse)
async def create_session(request: Request, user: AuthUser = Depends(get_identity)):
    service = request.app.state.auth_session_service
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter and not limiter.allow(user.uid):
        raise HTTPException(status_code=429, detail="rate_limited")
    try:
        token, record = await service.create(user)
    except SessionExpired as exc:
        raise session_error() from exc
    return response(service, record, token)


@router.get("/session", response_model=AuthSessionResponse)
async def get_session(request: Request, user: AuthUser = Depends(get_session_user)):
    service = request.app.state.auth_session_service
    try:
        record = await service.validate(user, user.auth_session_hash)
    except SessionExpired as exc:
        raise session_error() from exc
    return response(service, record)


@router.post("/activity", response_model=AuthSessionResponse)
async def activity(request: Request, user: AuthUser = Depends(get_session_user)):
    service = request.app.state.auth_session_service
    try:
        record = await service.activity(user)
    except SessionExpired as exc:
        raise session_error() from exc
    return response(service, record)


@router.delete("/session", status_code=204)
async def revoke_session(request: Request, user: AuthUser = Depends(get_identity)):
    service = request.app.state.auth_session_service
    token = request.headers.get("X-App-Session")
    if token and len(token) <= 128:
        await service.store.revoke(user.uid, service.digest(token))
