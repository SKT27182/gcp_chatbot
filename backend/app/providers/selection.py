"""Adapter family selection shared by factories."""

from __future__ import annotations

from app.core.config import Settings


def use_memory_adapters(settings: Settings) -> bool:
    if settings.adapter_family == "memory":
        return True
    if settings.environment == "test":
        return True
    return False


def require_cloud_settings(settings: Settings, *, feature: str, **fields: str) -> None:
    if settings.cloud_provider != "gcp":
        raise ValueError(
            f"{feature} has no adapter for cloud_provider={settings.cloud_provider}"
        )
    missing = [name for name, value in fields.items() if not (value or "").strip()]
    if missing:
        raise ValueError(f"{feature} missing required settings: {', '.join(missing)}")
