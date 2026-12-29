"""Bound streams by request timeout and the renewable app-session deadline."""
import asyncio
import time
from contextlib import suppress
from app.services.auth_session_service import SessionExpired
from app.auth.url_lifetime import session_deadline
from app.auth.firebase import verify_id_token
from app.utils.logger import get_logger


async def guard_stream(request, user, stream):
    end = time.monotonic() + request.app.state.settings.sse_max_seconds
    check_at = time.monotonic()
    expires = user.session_expires_at
    pending = None
    try:
        while True:
            if await request.is_disconnected():
                return
            now = time.monotonic()
            if now >= end:
                yield 'data: {"type":"error","code":"stream_timeout","detail":"stream_timeout"}\n\n'
                return
            if user.auth_session_hash and (now >= check_at or (expires is not None and time.time() >= expires)):
                try:
                    record = await request.app.state.auth_session_service.validate(user, user.auth_session_hash)
                    if not getattr(request.app.state.settings, "auth_disabled", True):
                        # Revocation/disabled-user changes must also stop a long
                        # stream, even when its app-session record still exists.
                        bearer = request.headers.get("authorization", "").partition(" ")[2]
                        try:
                            identity = await asyncio.wait_for(asyncio.to_thread(verify_id_token, bearer),
                                timeout=min(10.0, max(0.01, min(record.idle_expires_at, record.absolute_expires_at) - time.time())))
                        except Exception as exc:
                            raise SessionExpired() from exc
                        if identity.uid != user.uid or identity.auth_time != user.auth_time:
                            raise SessionExpired()
                except SessionExpired:
                    yield 'data: {"type":"error","code":"session_expired","detail":"session_expired"}\n\n'
                    return
                except Exception:
                    get_logger(__name__).exception("Stream session validation unavailable")
                    yield 'data: {"type":"error","code":"session_unavailable","detail":"session_unavailable"}\n\n'
                    return
                expires = min(record.idle_expires_at, record.absolute_expires_at)
                if time.time() >= expires:
                    yield 'data: {"type":"error","code":"session_expired","detail":"session_expired"}\n\n'
                    return
                session_deadline.set(expires)
                check_at = time.monotonic() + 60
            if pending is None:
                pending = asyncio.create_task(anext(stream))
            timeout = min(1.0, end - time.monotonic())
            if expires is not None:
                timeout = min(timeout, max(0.0, expires - time.time()))
            done, _ = await asyncio.wait({pending}, timeout=max(0.0, timeout))
            if pending not in done:
                continue
            # Work may finish exactly as the cached deadline elapses. Re-read
            # renewed deadlines before releasing another chunk to the client.
            if user.auth_session_hash and (time.monotonic() >= check_at or
                                          (expires is not None and time.time() >= expires)):
                continue
            try:
                chunk = pending.result()
            except StopAsyncIteration:
                return
            pending = None
            yield chunk
    finally:
        if pending is not None:
            pending.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await pending
        await stream.aclose()
