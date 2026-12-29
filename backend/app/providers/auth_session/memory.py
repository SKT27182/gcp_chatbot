from dataclasses import replace
from app.providers.auth_session.base import AuthSession


class MemoryAuthSessionStore:
    def __init__(self) -> None:
        self.records: dict[tuple[str, str], AuthSession] = {}

    async def create(self, record: AuthSession) -> None:
        self.records[(record.user_id, record.token_hash)] = record

    async def get(self, user_id: str, token_hash: str) -> AuthSession | None:
        return self.records.get((user_id, token_hash))

    async def activity(self, user_id: str, token_hash: str, auth_time: int, now: float) -> AuthSession | None:
        record = await self.get(user_id, token_hash)
        if record is None or record.auth_time != auth_time or not record.valid(now):
            return None
        updated = replace(record, last_activity_at=max(now, record.last_activity_at),
                          idle_expires_at=min(max(now, record.last_activity_at) + 3600, record.absolute_expires_at))
        self.records[(user_id, token_hash)] = updated
        return updated

    async def revoke(self, user_id: str, token_hash: str) -> None:
        record = await self.get(user_id, token_hash)
        if record:
            self.records[(user_id, token_hash)] = replace(record, revoked=True)

    async def close(self) -> None:
        pass
