from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class AuthSession:
    token_hash: str
    user_id: str
    auth_time: int
    created_at: float
    last_activity_at: float
    idle_expires_at: float
    absolute_expires_at: float
    revoked: bool = False

    def valid(self, now: float) -> bool:
        return not self.revoked and now < min(self.idle_expires_at, self.absolute_expires_at)


class AuthSessionStore(Protocol):
    async def create(self, record: AuthSession) -> None: ...
    async def get(self, user_id: str, token_hash: str) -> AuthSession | None: ...
    async def activity(self, user_id: str, token_hash: str, auth_time: int, now: float) -> AuthSession | None: ...
    async def revoke(self, user_id: str, token_hash: str) -> None: ...
    async def close(self) -> None: ...
