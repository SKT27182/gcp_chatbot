from dataclasses import asdict
from datetime import UTC, datetime
from google.cloud import firestore
from app.core.config import Settings
from app.providers.auth_session.base import AuthSession


class FirestoreAuthSessionStore:
    def __init__(self, settings: Settings) -> None:
        if not settings.gcp_project_id:
            raise ValueError("GCP project is required for durable authentication sessions")
        self.client = firestore.AsyncClient(project=settings.gcp_project_id, database=settings.firestore_database or "(default)")

    def _ref(self, user_id: str, token_hash: str):
        return self.client.collection("users").document(user_id).collection("auth_sessions").document(token_hash)

    @staticmethod
    def _record(data: dict) -> AuthSession:
        return AuthSession(**{key: data[key] for key in AuthSession.__dataclass_fields__})

    async def create(self, record: AuthSession) -> None:
        data = asdict(record)
        data["purge_after"] = datetime.fromtimestamp(record.absolute_expires_at + 86400, UTC)
        await self._ref(record.user_id, record.token_hash).create(data)

    async def get(self, user_id: str, token_hash: str) -> AuthSession | None:
        snap = await self._ref(user_id, token_hash).get()
        return self._record(snap.to_dict()) if snap.exists else None

    async def activity(self, user_id: str, token_hash: str, auth_time: int, now: float) -> AuthSession | None:
        ref = self._ref(user_id, token_hash)

        @firestore.async_transactional
        async def update(transaction):
            snap = await ref.get(transaction=transaction)
            if not snap.exists:
                return None
            record = self._record(snap.to_dict())
            if record.auth_time != auth_time or not record.valid(now):
                return None
            activity_at = max(now, record.last_activity_at)
            data = asdict(record)
            data.update(last_activity_at=activity_at, idle_expires_at=min(activity_at + 3600, record.absolute_expires_at))
            transaction.update(ref, data)
            return self._record(data)

        return await update(self.client.transaction())

    async def revoke(self, user_id: str, token_hash: str) -> None:
        ref = self._ref(user_id, token_hash)

        @firestore.async_transactional
        async def update(transaction):
            snap = await ref.get(transaction=transaction)
            if snap.exists:
                transaction.update(ref, {"revoked": True})

        await update(self.client.transaction())

    async def close(self) -> None:
        result = self.client.close()
        if hasattr(result, "__await__"):
            await result
