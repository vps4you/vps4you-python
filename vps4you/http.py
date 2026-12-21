"""Stdlib-only HTTPS transport for VPS4You REST API v2."""

from __future__ import annotations

import datetime
import email.utils
import http.client
import json
import math
import random
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .errors import Vps4YouError, create_api_error

DEFAULT_BASE_URL = "https://vps4you.hu/api/v2"
DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_RETRIES = 2
HARD_MAX_RETRIES = 10
DEFAULT_MAX_RETRY_AFTER = 60.0
DEFAULT_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
SDK_VERSION = "2.2.0"

_RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})
_IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
_IDEMPOTENCY_KEY_RE = re.compile(r"^[\x21-\x7E]{8,128}\Z")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1F\x7F]")
_ASCII_DIGITS_RE = re.compile(r"^\d+\Z")
_TOKEN_PATTERN_RE = re.compile(r"v4y_live_[0-9a-fA-F]{48}")
_LOCALHOST_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_SENSITIVE_CROSS_ORIGIN_HEADERS = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "idempotency-key",
})
_MAX_REDIRECTS = 5


def _redact_string(value: str, api_key: str | None = None) -> str:
    out = value
    if api_key:
        out = out.replace(api_key, "[REDACTED]")
    return _TOKEN_PATTERN_RE.sub("[REDACTED]", out)


def _redact_value(value: Any, api_key: str | None = None, depth: int = 0) -> Any:
    if depth > 16:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return _redact_string(value, api_key)
    if isinstance(value, list):
        return [_redact_value(item, api_key, depth + 1) for item in value]
    if isinstance(value, dict):
        return {k: _redact_value(v, api_key, depth + 1) for k, v in value.items()}
    return value


def _is_no_retry_route(method: str, path: str) -> bool:
    clean_path = path.split("?", 1)[0].split("#", 1)[0]
    norm = ("/" + clean_path.lstrip("/")).rstrip("/") or "/"
    if method == "POST" and norm in ("/tokens", "/webhooks"):
        return True
    if method == "POST" and re.fullmatch(r"/(?:organizations|orgs)/[^/]+/invitations", norm):
        return True
    if method == "PATCH" and re.fullmatch(r"/webhooks/[^/]+", norm):
        return True
    return False


def _has_traversal_or_forbidden_chars(raw: str) -> bool:
    if _CONTROL_CHAR_RE.search(raw) or "\\" in raw:
        return True
    return any(seg in (".", "..") for seg in raw.split("/"))


def encode_segment(value: Any, label: str = "path segment") -> str:
    if value is None:
        raise Vps4YouError(f"Invalid {label}.", code="invalid_parameter")
    raw = str(value)
    if not raw or _has_traversal_or_forbidden_chars(raw):
        raise Vps4YouError(f"Invalid {label}.", code="invalid_parameter")
    check = raw
    for _ in range(3):
        decoded = urllib.parse.unquote(check)
        if decoded == check:
            break
        if _has_traversal_or_forbidden_chars(decoded):
            raise Vps4YouError(f"Invalid {label}.", code="invalid_parameter")
        check = decoded
    return urllib.parse.quote(raw, safe="")


def validate_idempotency_key(key: str) -> str:
    if not isinstance(key, str) or not _IDEMPOTENCY_KEY_RE.match(key):
        raise Vps4YouError(
            "Idempotency-Key must be 8 to 128 printable ASCII characters without whitespace.",
            code="invalid_idempotency_key",
        )
    return key


def validate_base_url(raw_url: str, *, allow_insecure_http: bool = False) -> str:
    if not isinstance(raw_url, str) or _CONTROL_CHAR_RE.search(raw_url) or re.search(r"\s", raw_url):
        raise Vps4YouError("Invalid base_url.", code="invalid_config")
    parsed = urllib.parse.urlsplit(raw_url)
    if not parsed.scheme or not parsed.hostname:
        raise Vps4YouError("Invalid base_url.", code="invalid_config")
    if parsed.username or parsed.password:
        raise Vps4YouError("base_url must not contain embedded credentials.", code="invalid_config")
    host = parsed.hostname.lower()
    if parsed.scheme == "http":
        if not allow_insecure_http and host not in _LOCALHOST_HOSTS:
            raise Vps4YouError(
                "HTTPS is required for base_url. Pass allow_insecure_http=True only for local testing.",
                code="insecure_transport",
            )
    elif parsed.scheme != "https":
        raise Vps4YouError("base_url must use https:// (or http:// for localhost).", code="invalid_config")
    path = parsed.path.rstrip("/")
    netloc = parsed.netloc
    return f"{parsed.scheme}://{netloc}{path}"


def parse_retry_after(value: str | None, max_seconds: float = DEFAULT_MAX_RETRY_AFTER) -> float | None:
    if not value:
        return None
    stripped = value.strip()
    if _ASCII_DIGITS_RE.match(stripped):
        return min(max(0.0, float(int(stripped))), max_seconds)
    try:
        dt = email.utils.parsedate_to_datetime(stripped)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            delta = dt.timestamp() - time.time()
            return min(max(0.0, delta), max_seconds)
    except (TypeError, ValueError, OverflowError):
        return None
    return None


def _parse_retry_after_seconds(value: str | None) -> int | None:
    if not value:
        return None
    stripped = value.strip()
    if _ASCII_DIGITS_RE.match(stripped):
        return int(stripped)
    try:
        dt = email.utils.parsedate_to_datetime(stripped)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            delta = dt.timestamp() - time.time()
            return max(0, math.ceil(delta))
    except (TypeError, ValueError, OverflowError):
        return None
    return None


@dataclass
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes

    def header(self, name: str) -> str | None:
        lower = name.lower()
        for k, v in self.headers.items():
            if k.lower() == lower:
                return v
        return None


TransportFunc = Callable[[str, str, dict[str, str], bytes | None, float], HttpResponse]


def _origin(url: str) -> tuple[str, str, int | None]:
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower()
    port = p.port
    if port is None:
        port = 443 if p.scheme == "https" else 80
    return (p.scheme.lower(), host, port)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = _MAX_REDIRECTS

    def __init__(self, initial_url: str, *, allow_insecure_http: bool = False) -> None:
        super().__init__()
        self._initial_origin = _origin(initial_url)
        self._allow_insecure_http = allow_insecure_http
        self._redirect_count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._redirect_count += 1
        if self._redirect_count > _MAX_REDIRECTS:
            raise Vps4YouError("Too many HTTP redirects.", code="too_many_redirects")
        if not isinstance(newurl, str) or _CONTROL_CHAR_RE.search(newurl):
            raise Vps4YouError("Invalid redirect location header.", code="unsafe_redirect")
        next_parsed = urllib.parse.urlsplit(newurl)
        if next_parsed.scheme not in ("https", "http"):
            raise Vps4YouError("Unsupported redirect protocol.", code="unsafe_redirect")
        if urllib.parse.urlsplit(req.full_url).scheme == "https" and next_parsed.scheme == "http":
            raise Vps4YouError("Refusing insecure HTTPS-to-HTTP redirect.", code="unsafe_redirect")
        if next_parsed.scheme == "http" and not self._allow_insecure_http and (next_parsed.hostname or "").lower() not in _LOCALHOST_HOSTS:
            raise Vps4YouError("Refusing insecure redirect to non-localhost HTTP host.", code="unsafe_redirect")
        if next_parsed.username or next_parsed.password:
            raise Vps4YouError("Refusing redirect URL containing embedded credentials.", code="unsafe_redirect")
        is_cross_origin = _origin(newurl) != self._initial_origin
        if is_cross_origin and req.get_method() not in ("GET", "HEAD"):
            raise Vps4YouError("Refusing cross-origin redirect for non-GET/HEAD request.", code="unsafe_redirect")
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        if is_cross_origin:
            if new_req.get_method() not in ("GET", "HEAD"):
                raise Vps4YouError("Refusing cross-origin redirect for non-GET/HEAD request.", code="unsafe_redirect")
            # Never forward Authorization or sensitive headers across origins
            for hdr_name in list(new_req.headers.keys()):
                if hdr_name.lower() in _SENSITIVE_CROSS_ORIGIN_HEADERS:
                    del new_req.headers[hdr_name]
            for hdr_name in list(new_req.unredirected_hdrs.keys()):
                if hdr_name.lower() in _SENSITIVE_CROSS_ORIGIN_HEADERS:
                    del new_req.unredirected_hdrs[hdr_name]
        return new_req


def _read_bounded(stream: Any, max_bytes: int, status: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise Vps4YouError(
                f"Response body exceeded maximum allowed size of {max_bytes} bytes.",
                status=status,
                code="response_too_large",
            )
        chunks.append(chunk)
    return b"".join(chunks)


class HttpClient:
    """Low-level HTTP client with strict security defaults and bounded retries."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_retry_after: float = DEFAULT_MAX_RETRY_AFTER,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        user_agent: str | None = None,
        allow_insecure_http: bool = False,
        ssl_context: ssl.SSLContext | None = None,
        transport: TransportFunc | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise Vps4YouError("api_key is required.", code="invalid_config")
        cleaned_key = api_key.strip()
        if re.search(r"[\x00-\x1F\x7F\s]", cleaned_key):
            raise Vps4YouError("api_key contains invalid characters.", code="invalid_config")
        self._api_key = cleaned_key
        self._allow_insecure_http = allow_insecure_http
        self.base_url = validate_base_url(base_url, allow_insecure_http=allow_insecure_http)
        timeout_val = float(timeout)
        if not math.isfinite(timeout_val) or timeout_val <= 0:
            raise Vps4YouError("timeout must be a positive finite number.", code="invalid_config")
        self.timeout = timeout_val
        self.max_retries = (
            min(max(0, int(max_retries)), HARD_MAX_RETRIES)
            if not (isinstance(max_retries, float) and math.isnan(max_retries))
            else DEFAULT_MAX_RETRIES
        )
        mra_val = float(max_retry_after)
        self.max_retry_after = (
            min(max(0.0, mra_val), DEFAULT_MAX_RETRY_AFTER)
            if math.isfinite(mra_val)
            else DEFAULT_MAX_RETRY_AFTER
        )
        max_bytes_val = int(max_response_bytes)
        if max_bytes_val < 1:
            raise Vps4YouError("max_response_bytes must be a positive integer.", code="invalid_config")
        self.max_response_bytes = max_bytes_val
        if user_agent is not None and (not isinstance(user_agent, str) or _CONTROL_CHAR_RE.search(user_agent)):
            raise Vps4YouError("user_agent must not contain control characters.", code="invalid_config")
        self.user_agent = user_agent.strip() if user_agent and user_agent.strip() else f"vps4you-python/{SDK_VERSION}"
        self._ssl_context = ssl_context or ssl.create_default_context()
        self._transport = transport
        self._sleep = sleep_fn

    def __repr__(self) -> str:
        return f"HttpClient(base_url={self.base_url!r}, api_key='[REDACTED]')"

    def _build_url(
        self,
        path: str,
        query: Mapping[str, Any] | None = None,
        dry_run: bool = False,
    ) -> str:
        clean_path = path if path.startswith("/") else f"/{path}"
        params: dict[str, str] = {}
        if query:
            for k, v in query.items():
                if v is not None:
                    params[k] = "true" if v is True else ("false" if v is False else str(v))
        if dry_run:
            params["dry_run"] = "true"
        qs = urllib.parse.urlencode(params)
        return f"{self.base_url}{clean_path}" + (f"?{qs}" if qs else "")

    def _default_transport(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> HttpResponse:
        req = urllib.request.Request(url=url, data=body, headers=headers, method=method)
        handlers: list[Any] = [
            _SafeRedirectHandler(url, allow_insecure_http=self._allow_insecure_http),
            urllib.request.HTTPSHandler(context=self._ssl_context),
        ]
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = _read_bounded(resp, self.max_response_bytes, resp.status)
                return HttpResponse(status=resp.status, headers=dict(resp.headers.items()), body=raw)
        except urllib.error.HTTPError as exc:
            try:
                raw = _read_bounded(exc, self.max_response_bytes, exc.code)
                return HttpResponse(status=exc.code, headers=dict(exc.headers.items()), body=raw)
            finally:
                exc.close()
        except urllib.error.URLError as exc:
            raise Vps4YouError(
                f"Network error: {_redact_string(str(exc.reason), self._api_key)}",
                code="network_error",
            ) from exc
        except (TimeoutError, OSError, http.client.HTTPException) as exc:
            raise Vps4YouError(
                f"Network error: {_redact_string(str(exc), self._api_key)}",
                code="network_error",
            ) from exc

    def _can_retry(self, method: str, path: str, idempotency_key: str | None) -> bool:
        if _is_no_retry_route(method, path):
            return False
        return method in _IDEMPOTENT_METHODS or bool(idempotency_key)

    def _backoff(self, attempt: int) -> float:
        base = min(0.5 * (2**attempt), self.max_retry_after)
        return min(base + random.uniform(0.0, 0.15), self.max_retry_after)

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        body: Any = None,
        idempotency_key: str | None = None,
        dry_run: bool = False,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        auth: bool = True,
    ) -> Any:
        upper_method = method.upper()
        req_headers: dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": self.user_agent,
        }
        header_idem_key: str | None = None
        if headers:
            for k, v in headers.items():
                sk = str(k)
                sv = str(v)
                if _CONTROL_CHAR_RE.search(sk) or _CONTROL_CHAR_RE.search(sv):
                    raise Vps4YouError("Invalid HTTP header characters.", code="invalid_header")
                lk = sk.lower()
                if lk == "authorization":
                    continue
                if lk == "idempotency-key":
                    header_idem_key = validate_idempotency_key(sv)
                    continue
                req_headers[sk] = sv
        if auth:
            req_headers["Authorization"] = f"Bearer {self._api_key}"

        validated_key: str | None = header_idem_key
        if idempotency_key is not None:
            validated_key = validate_idempotency_key(idempotency_key)
        if validated_key is not None:
            req_headers["Idempotency-Key"] = validated_key

        payload: bytes | None = None
        if body is not None:
            req_headers["Content-Type"] = "application/json"
            payload = json.dumps(body).encode("utf-8")

        url = self._build_url(path, query=query, dry_run=dry_run)
        allowed_retries = self.max_retries if self._can_retry(upper_method, path, validated_key) else 0
        req_timeout = self.timeout if timeout is None else float(timeout)
        if not math.isfinite(req_timeout) or req_timeout <= 0:
            raise Vps4YouError("timeout must be a positive finite number.", code="invalid_config")
        transport = self._transport or self._default_transport

        for attempt in range(allowed_retries + 1):
            resp = transport(upper_method, url, req_headers, payload, req_timeout)
            if resp.status in _RETRYABLE_STATUSES and attempt < allowed_retries:
                ra = parse_retry_after(resp.header("retry-after"), self.max_retry_after)
                self._sleep(ra if ra is not None else self._backoff(attempt))
                continue

            req_id = resp.header("x-request-id")
            if resp.status == 204:
                return None

            content_type = (resp.header("content-type") or "").lower()
            raw_text = resp.body.decode("utf-8", errors="replace")

            if 300 <= resp.status < 400:
                raise Vps4YouError(
                    f"Unhandled HTTP redirect response ({resp.status}).",
                    status=resp.status,
                    code="unsafe_redirect",
                    request_id=req_id,
                )

            if resp.status >= 400:
                code = "api_error"
                message = f"API request failed with status {resp.status}."
                details: Any = None
                body_req_id = req_id
                if raw_text:
                    try:
                        parsed = json.loads(raw_text)
                        err = parsed.get("error") if isinstance(parsed, dict) else None
                        if isinstance(err, dict):
                            if isinstance(err.get("code"), str):
                                code = err["code"]
                            if isinstance(err.get("message"), str):
                                message = _redact_string(err["message"], self._api_key)
                            if "details" in err:
                                details = _redact_value(err["details"], self._api_key)
                        if isinstance(parsed, dict) and isinstance(parsed.get("request_id"), str):
                            body_req_id = parsed["request_id"]
                    except json.JSONDecodeError:
                        pass
                ra_int = _parse_retry_after_seconds(resp.header("retry-after"))
                raise create_api_error(
                    resp.status,
                    message,
                    code=code,
                    request_id=body_req_id,
                    details=details,
                    retry_after=ra_int,
                )

            if "application/json" in content_type:
                if not raw_text.strip():
                    return None
                try:
                    return json.loads(raw_text)
                except json.JSONDecodeError as exc:
                    raise Vps4YouError(
                        "Failed to decode API JSON response.",
                        status=resp.status,
                        code="decode_error",
                        request_id=req_id,
                    ) from exc
            return raw_text

        raise Vps4YouError("Request failed after exhausting retries.", code="retries_exhausted")
