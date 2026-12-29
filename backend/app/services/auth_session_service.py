import hashlib
import secrets
import time
from collections.abc import Callable
from app.auth.models import AuthUser
from app.providers.auth_session.base import AuthSession, AuthSessionStore


class SessionExpired(Exception):
    pass


class AuthSessionService:
    def __init__(self, store: AuthSessionStore, clock: Callable[[], float] = time.time) -> None:
        self.store = store
        self.clock = clock

    @staticmethod
    def digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    async def create(self, user: AuthUser) -> tuple[str, AuthSession]:
        now = self.clock()
        if user.auth_time is None or not -5 <= now - user.auth_time <= 300:
            raise SessionExpired()
        token = secrets.token_urlsafe(32)
        record = AuthSession(self.digest(token), user.uid, user.auth_time, now, now,
                             min(now + 3600, user.auth_time + 86400), user.auth_time + 86400)
        await self.store.create(record)
        return token, record

    async def validate(self, user: AuthUser, token_hash: str) -> AuthSession:
        record = await self.store.get(user.uid, token_hash)
        if record is None or record.auth_time != user.auth_time or not record.valid(self.clock()):
            raise SessionExpired()
        return record

    async def activity(self, user: AuthUser) -> AuthSession:
        record = await self.store.activity(user.uid, user.auth_session_hash or "", user.auth_time or 0, self.clock())
        if record is None:
            raise SessionExpired()
        return record
