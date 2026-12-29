from dataclasses import replace
from types import SimpleNamespace
import asyncio
import pytest
from fastapi.testclient import TestClient
from app.auth.models import AuthUser
from app.auth.stream import guard_stream
from app.auth.deps import get_identity
from app.auth.url_lifetime import cap_url_lifetime, session_deadline
from app.core.config import Settings
from app.main import create_app
from app.providers.auth_session.memory import MemoryAuthSessionStore
from app.services.auth_session_service import AuthSessionService, SessionExpired


def stack():
    clock = [100_000.0]
    service = AuthSessionService(MemoryAuthSessionStore(), lambda: clock[0])
    user = AuthUser(uid="u", auth_time=100_000)
    return clock, service, user


@pytest.mark.asyncio
async def test_idle_boundary_refresh_and_process_restart():
    clock, service, user = stack()
    token, record = await service.create(user)
    # Reusing the durable store in another service emulates a new API instance.
    restarted = AuthSessionService(service.store, service.clock)
    clock[0] += 3599
    assert (await restarted.validate(user, record.token_hash)).auth_time == user.auth_time
    clock[0] += 1
    with pytest.raises(SessionExpired):
        await restarted.validate(user, record.token_hash)
    with pytest.raises(SessionExpired):
        await restarted.activity(replace(user, auth_session_hash=record.token_hash))
    with pytest.raises(SessionExpired):
        await restarted.create(user)  # An hourly-refreshed token cannot restart the login.
    assert len(token) >= 43


@pytest.mark.asyncio
async def test_activity_caps_at_daily_limit_and_devices_are_independent():
    clock, service, user = stack()
    _, first = await service.create(user)
    _, second = await service.create(user)
    bound = replace(user, auth_session_hash=first.token_hash)
    for _ in range(48):
        clock[0] += 1799
        await asyncio.gather(service.activity(bound), service.activity(bound))
    updated = await service.validate(bound, first.token_hash)
    assert updated.idle_expires_at == updated.absolute_expires_at == 186400
    with pytest.raises(SessionExpired):
        await service.validate(user, second.token_hash)
    clock[0] = 186400
    with pytest.raises(SessionExpired):
        await service.activity(bound)


@pytest.mark.asyncio
async def test_revocation_identity_binding_and_get_does_not_extend():
    clock, service, user = stack()
    _, record = await service.create(user)
    clock[0] += 100
    assert (await service.validate(user, record.token_hash)).idle_expires_at == 103600
    for bad in [replace(user, uid="other"), replace(user, auth_time=100001)]:
        with pytest.raises(SessionExpired):
            await service.validate(bad, record.token_hash)
    await service.store.revoke(user.uid, record.token_hash)
    await service.store.revoke(user.uid, record.token_hash)
    with pytest.raises(SessionExpired):
        await service.validate(user, record.token_hash)


@pytest.mark.parametrize("auth_time", [None, 99000, 100010])
@pytest.mark.asyncio
async def test_session_creation_requires_recent_authentication(auth_time):
    _, service, user = stack()
    with pytest.raises(SessionExpired):
        await service.create(replace(user, auth_time=auth_time))


def test_api_session_routes_allow_unverified_users_but_chat_requires_verification():
    clock, service, user = stack()
    app = create_app(Settings(environment="test", auth_disabled=True))
    app.state.auth_session_service = service
    app.dependency_overrides[get_identity] = lambda: replace(user, email="u@example.com", email_verified=False)
    # No lifespan needed: these routes use only the injected session service.
    client = TestClient(app)
    assert client.get("/auth/session").status_code == 401
    created = client.post("/auth/session")
    assert created.status_code == 200
    assert created.headers["cache-control"] == "no-store"
    headers = {"X-App-Session": created.json()["token"]}
    assert client.post("/chat", headers=headers, json={"message": "hi"}).status_code == 403
    clock[0] += 30
    assert client.get("/auth/session", headers=headers).json()["idle_expires_at"] == 103600
    assert client.post("/auth/activity", headers=headers).json()["idle_expires_at"] == 103630
    assert client.delete("/auth/session", headers=headers).status_code == 204
    assert client.delete("/auth/session", headers=headers).status_code == 204
    assert client.get("/auth/session", headers=headers).json()["detail"] == "session_expired"


@pytest.mark.asyncio
async def test_stream_expiry_closes_upstream_without_tokens():
    clock, service, user = stack()
    _, record = await service.create(user)
    user = replace(user, auth_session_hash=record.token_hash, session_expires_at=record.idle_expires_at)
    clock[0] += 3600
    closed = []
    class Stream:
        def __aiter__(self): return self
        async def __anext__(self): raise AssertionError("Expired session must not start the LLM")
        async def aclose(self): closed.append(True)
    async def connected(): return False
    request = SimpleNamespace(is_disconnected=connected, app=SimpleNamespace(state=SimpleNamespace(
        auth_session_service=service, settings=SimpleNamespace(sse_max_seconds=240))))
    events = [event async for event in guard_stream(request, user, Stream())]
    assert len(events) == 1 and "session_expired" in events[0]
    assert closed == [True]


def test_signed_url_deadline_is_enforced(monkeypatch):
    monkeypatch.setattr("app.auth.url_lifetime.time.time", lambda: 100)
    reset = session_deadline.set(110)
    try:
        assert cap_url_lifetime(300) == 10
        monkeypatch.setattr("app.auth.url_lifetime.time.time", lambda: 110)
        with pytest.raises(SessionExpired): cap_url_lifetime(300)
    finally:
        session_deadline.reset(reset)


@pytest.mark.asyncio
async def test_stream_rereads_renewed_deadline_and_closes_after_revocation(monkeypatch):
    clock, service, user = stack()
    _, record = await service.create(user)
    user = replace(user, auth_session_hash=record.token_hash, session_expires_at=record.idle_expires_at)
    monkeypatch.setattr("app.auth.stream.time.time", lambda: clock[0])
    closed = []
    async def upstream():
        try:
            yield "first"
            clock[0] += 3590
            await service.activity(user)
            clock[0] += 11  # Past the original idle deadline, still renewed.
            yield "renewed"
            await service.store.revoke(user.uid, record.token_hash)
            clock[0] += 3600
            yield "must-not-escape"
        finally:
            closed.append(True)
    async def connected(): return False
    request = SimpleNamespace(is_disconnected=connected, app=SimpleNamespace(state=SimpleNamespace(
        auth_session_service=service, settings=SimpleNamespace(sse_max_seconds=240))))
    events = [event async for event in guard_stream(request, user, upstream())]
    assert events[:2] == ["first", "renewed"]
    assert "session_expired" in events[2] and "must-not-escape" not in events
    assert closed == [True]
