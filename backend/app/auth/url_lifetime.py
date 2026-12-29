from contextvars import ContextVar
import time
from app.services.auth_session_service import SessionExpired

session_deadline: ContextVar[float | None] = ContextVar("session_deadline", default=None)


def cap_url_lifetime(seconds: int) -> int:
    deadline = session_deadline.get()
    if deadline is None:
        return seconds
    remaining = int(deadline - time.time())
    if remaining <= 0:
        raise SessionExpired()
    return min(seconds, remaining)
