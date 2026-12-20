"""Typed exception hierarchy for the VPS4You REST API v2 Python SDK."""

from __future__ import annotations

from typing import Any


class Vps4YouError(Exception):
    """Base exception for all VPS4You SDK errors."""

    def __init__(
        self,
        message: str,
        *,
        status: int = 0,
        code: str = "sdk_error",
        request_id: str | None = None,
        details: Any = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.request_id = request_id
        self.details = details
        self.retry_after = retry_after

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}(message={self.message!r}, "
            f"status={self.status!r}, code={self.code!r}, request_id={self.request_id!r})"
        )


class AuthenticationError(Vps4YouError):
    """Raised on HTTP 401 or 403 responses."""


class RateLimitError(Vps4YouError):
    """Raised on HTTP 429 responses."""


class NotFoundError(Vps4YouError):
    """Raised on HTTP 404 responses."""


class ValidationError(Vps4YouError):
    """Raised on HTTP 400 or 422 responses."""


class ConflictError(Vps4YouError):
    """Raised on HTTP 409 responses."""


class ServerError(Vps4YouError):
    """Raised on HTTP 5xx responses or unexpected API failures."""


def create_api_error(
    status: int,
    message: str,
    *,
    code: str = "api_error",
    request_id: str | None = None,
    details: Any = None,
    retry_after: int | None = None,
) -> Vps4YouError:
    kwargs = {
        "status": status,
        "code": code,
        "request_id": request_id,
        "details": details,
        "retry_after": retry_after,
    }
    if status in (401, 403):
        return AuthenticationError(message, **kwargs)
    if status == 404:
        return NotFoundError(message, **kwargs)
    if status == 409:
        return ConflictError(message, **kwargs)
    if status in (400, 422):
        return ValidationError(message, **kwargs)
    if status == 429:
        return RateLimitError(message, **kwargs)
    return ServerError(message, **kwargs)
