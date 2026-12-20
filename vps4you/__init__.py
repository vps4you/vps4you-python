"""Official zero-dependency Python SDK for the VPS4You REST API v2."""

from .client import Vps4YouClient
from .errors import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    RateLimitError,
    ServerError,
    ValidationError,
    Vps4YouError,
)
from .http import (
    DEFAULT_BASE_URL,
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MAX_RETRY_AFTER,
    DEFAULT_TIMEOUT,
    SDK_VERSION,
    HttpResponse,
    encode_segment,
    parse_retry_after,
    validate_base_url,
    validate_idempotency_key,
)

__version__ = SDK_VERSION

__all__ = [
    "Vps4YouClient",
    "Vps4YouError",
    "AuthenticationError",
    "RateLimitError",
    "NotFoundError",
    "ValidationError",
    "ConflictError",
    "ServerError",
    "HttpResponse",
    "DEFAULT_BASE_URL",
    "DEFAULT_TIMEOUT",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_MAX_RETRY_AFTER",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "SDK_VERSION",
    "__version__",
    "encode_segment",
    "parse_retry_after",
    "validate_base_url",
    "validate_idempotency_key",
]
