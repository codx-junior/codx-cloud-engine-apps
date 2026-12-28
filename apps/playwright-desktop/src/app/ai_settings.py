from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import SecretStr

from .config import Settings
from .errors import AppError

logger = logging.getLogger(__name__)

AI_SETTINGS_FILE = "ai-settings.json"
MAX_BASE_URL_CHARS = 4_096
MAX_MODEL_CHARS = 256
MAX_API_KEY_CHARS = 4_096


def ai_settings_file(settings: Settings) -> Path:
    return settings.data_dir / AI_SETTINGS_FILE


def validate_ai_base_url(value: str) -> str:
    raw = str(value or "").strip().rstrip("/")
    if not raw:
        raise AppError(
            "invalid_ai_settings",
            "The AI API base URL is required.",
            status_code=422,
        )
    if len(raw) > MAX_BASE_URL_CHARS:
        raise AppError(
            "invalid_ai_settings",
            f"The AI API base URL is limited to {MAX_BASE_URL_CHARS} characters.",
            status_code=422,
        )
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise AppError(
            "invalid_ai_settings",
            f"The AI API base URL is invalid: {exc}",
            status_code=422,
        ) from None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise AppError(
            "invalid_ai_settings",
            "The AI API base URL must be an absolute http(s) URL.",
            status_code=422,
        )
    if parsed.username or parsed.password:
        raise AppError(
            "invalid_ai_settings",
            "The AI API base URL must not contain credentials.",
            status_code=422,
        )
    return raw


def validate_ai_model(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise AppError(
            "invalid_ai_settings",
            "The AI model id is required.",
            status_code=422,
        )
    if len(raw) > MAX_MODEL_CHARS:
        raise AppError(
            "invalid_ai_settings",
            f"The AI model id is limited to {MAX_MODEL_CHARS} characters.",
            status_code=422,
        )
    return raw


def validate_ai_api_key(value: str | None) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if len(raw) > MAX_API_KEY_CHARS:
        raise AppError(
            "invalid_ai_settings",
            f"The AI API key is limited to {MAX_API_KEY_CHARS} characters.",
            status_code=422,
        )
    if any(ord(char) < 32 for char in raw):
        raise AppError(
            "invalid_ai_settings",
            "The AI API key must not contain control characters.",
            status_code=422,
        )
    return raw


def _read_saved(settings: Settings) -> dict[str, Any] | None:
    path = ai_settings_file(settings)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("The saved AI settings file is unreadable; using the environment defaults.")
        return None
    if not isinstance(data, dict):
        return None
    return data


def apply_saved_ai_settings(settings: Settings) -> bool:
    """Load a runtime AI override over the deployment environment."""

    data = _read_saved(settings)
    if data is None:
        return False
    try:
        base_url = validate_ai_base_url(str(data.get("base_url") or ""))
        model = validate_ai_model(str(data.get("model") or ""))
        api_key = validate_ai_api_key(
            str(data.get("api_key")) if data.get("api_key") is not None else None
        )
    except AppError:
        logger.warning("The saved AI settings file is invalid; using the environment defaults.")
        return False
    settings.ai_base_url = base_url
    settings.ai_model = model
    if api_key:
        settings.ai_api_key = SecretStr(api_key)
    return True


def save_ai_settings(
    settings: Settings,
    *,
    base_url: str,
    model: str,
    api_key: str | None = None,
) -> dict[str, Any]:
    validated_base = validate_ai_base_url(base_url)
    validated_model = validate_ai_model(model)
    validated_key = validate_ai_api_key(api_key)
    effective_key = validated_key or settings.ai_api_key.get_secret_value()
    if not effective_key:
        raise AppError(
            "invalid_ai_settings",
            "An AI API key is required.",
            status_code=422,
        )
    payload = {
        "base_url": validated_base,
        "model": validated_model,
        "api_key": effective_key,
    }
    path = ai_settings_file(settings)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        with contextlib.suppress(OSError):
            temporary.chmod(0o600)
        temporary.replace(path)
        with contextlib.suppress(OSError):
            path.chmod(0o600)
    except OSError as exc:
        raise AppError(
            "ai_settings_save_failed",
            f"The AI settings could not be saved: {exc}",
            status_code=500,
        ) from None
    settings.ai_base_url = validated_base
    settings.ai_model = validated_model
    settings.ai_api_key = SecretStr(effective_key)
    return ai_settings_status(settings)


def ai_settings_status(settings: Settings) -> dict[str, Any]:
    data = _read_saved(settings)
    saved = data is not None
    return {
        "base_url": settings.ai_base_url,
        "model": settings.ai_model,
        "api_key_configured": bool(settings.ai_api_key.get_secret_value()),
        "source": "saved" if saved else "environment",
    }

