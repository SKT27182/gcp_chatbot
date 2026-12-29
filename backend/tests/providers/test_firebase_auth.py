from __future__ import annotations

import pytest
import time

from app.auth import firebase


def test_verify_id_token_checks_revocation(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def _verify(token: str, *, check_revoked: bool) -> dict[str, object]:
        captured.update(token=token, check_revoked=check_revoked)
        return {
            "uid": "user-1",
            "auth_time": int(time.time()),
            "email": "user@example.com",
            "email_verified": True,
        }

    monkeypatch.setattr(firebase, "_app", object())
    monkeypatch.setattr(firebase.firebase_auth, "verify_id_token", _verify)
    user = firebase.verify_id_token("token")

    assert user.uid == "user-1"
    assert captured == {"token": "token", "check_revoked": True}


def test_verify_id_token_propagates_revocation_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _revoked(token: str, *, check_revoked: bool) -> dict[str, object]:
        _ = token, check_revoked
        raise ValueError("revoked")

    monkeypatch.setattr(firebase, "_app", object())
    monkeypatch.setattr(firebase.firebase_auth, "verify_id_token", _revoked)
    with pytest.raises(ValueError, match="revoked"):
        firebase.verify_id_token("token")
