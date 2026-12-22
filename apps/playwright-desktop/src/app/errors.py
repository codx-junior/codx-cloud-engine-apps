from __future__ import annotations

from typing import Any


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


def not_found(what: str) -> AppError:
    return AppError("not_found", f"{what} was not found", status_code=404)


def conflict(code: str, message: str, *, details: dict[str, Any] | None = None) -> AppError:
    return AppError(code, message, status_code=409, details=details)

