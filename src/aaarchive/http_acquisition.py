"""HTTP取得、retry、redirect、同一host間隔の制御。"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import Message
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import httpx

from aaarchive.errors import InputValidationError
from aaarchive.urls import normalize_http_url

Clock = Callable[[], datetime]
Monotonic = Callable[[], float]
Sleep = Callable[[float], None]
URLValidator = Callable[[str], None]
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_RETRY_STATUSES = frozenset({408, 429})


@dataclass(frozen=True)
class HTTPConfig:
    timeout_seconds: float = 20.0
    max_attempts: int = 3
    request_interval_seconds: float = 1.0
    max_bytes: int = 32 * 1024 * 1024
    max_redirects: int = 10
    max_retry_after_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise InputValidationError("timeout must be positive")
        if self.max_attempts < 1:
            raise InputValidationError("attempt count must be at least one")
        if self.request_interval_seconds < 0:
            raise InputValidationError("request interval must not be negative")
        if self.max_bytes < 1:
            raise InputValidationError("maximum acquisition size must be positive")
        if self.max_redirects < 0:
            raise InputValidationError("redirect limit must not be negative")
        if self.max_retry_after_seconds < 0:
            raise InputValidationError("maximum Retry-After must not be negative")


@dataclass(frozen=True)
class HTTPBody:
    content: bytes
    status_code: int
    final_url: str
    content_type: str | None
    charset_hint: str | None


class HTTPFetchError(Exception):
    def __init__(
        self,
        error_kind: str,
        message: str,
        *,
        final_url: str,
        status_code: int | None = None,
        content_type: str | None = None,
        charset_hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_kind = error_kind
        self.message = message
        self.final_url = final_url
        self.status_code = status_code
        self.content_type = content_type
        self.charset_hint = charset_hint


class HTTPFetcher:
    def __init__(
        self,
        config: HTTPConfig,
        *,
        clock: Clock | None = None,
        monotonic: Monotonic | None = None,
        sleep: Sleep | None = None,
        url_validator: URLValidator | None = None,
    ) -> None:
        self.config = config
        self.clock = clock or (lambda: datetime.now(UTC))
        self.monotonic = monotonic or time.monotonic
        self.sleep = sleep or time.sleep
        self.url_validator = url_validator
        self._host_last_request: dict[tuple[str, int], float] = {}

    def fetch(self, client: httpx.Client, url: str) -> HTTPBody:
        requested_url = normalize_http_url(url)
        self._validate_url(requested_url)
        for attempt in range(1, self.config.max_attempts + 1):
            current_url = requested_url
            seen_urls = {current_url}
            redirect_count = 0
            while True:
                retry_delay: float | None = None
                response_metadata: tuple[str, int, str | None, str | None] | None = None
                self._wait_for_host(current_url)
                try:
                    with client.stream("GET", current_url, follow_redirects=False) as response:
                        final_url = normalize_http_url(str(response.url))
                        status = response.status_code
                        content_type = response.headers.get("content-type")
                        charset_hint = _charset_from_content_type(content_type)
                        response_metadata = (
                            final_url,
                            status,
                            content_type,
                            charset_hint,
                        )
                        if status in _REDIRECT_STATUSES:
                            location = response.headers.get("location")
                            if location is None:
                                raise self._failure(
                                    "redirect_without_location",
                                    "HTTP redirect has no Location header.",
                                    final_url,
                                    status,
                                    content_type,
                                    charset_hint,
                                )
                            if redirect_count >= self.config.max_redirects:
                                raise self._failure(
                                    "redirect_limit_exceeded",
                                    "HTTP redirect limit was exceeded.",
                                    final_url,
                                    status,
                                    content_type,
                                    charset_hint,
                                )
                            try:
                                next_url = normalize_http_url(urljoin(final_url, location))
                            except InputValidationError as error:
                                raise self._failure(
                                    "invalid_redirect_url",
                                    "HTTP redirect target is not a valid HTTP URL.",
                                    final_url,
                                    status,
                                    content_type,
                                    charset_hint,
                                ) from error
                            self._validate_url(next_url)
                            if next_url in seen_urls:
                                raise self._failure(
                                    "redirect_loop",
                                    "HTTP redirect loop was detected.",
                                    final_url,
                                    status,
                                    content_type,
                                    charset_hint,
                                )
                            seen_urls.add(next_url)
                            redirect_count += 1
                            current_url = next_url
                            continue
                        if status == 206:
                            raise self._failure(
                                "partial_content",
                                "Partial HTTP content is not a complete source artifact.",
                                final_url,
                                status,
                                content_type,
                                charset_hint,
                            )
                        if 200 <= status < 300:
                            content = self._read_body(
                                response,
                                final_url,
                                status,
                                content_type,
                                charset_hint,
                            )
                            return HTTPBody(
                                content,
                                status,
                                final_url,
                                content_type,
                                charset_hint,
                            )
                        if status in _RETRY_STATUSES or 500 <= status < 600:
                            if attempt >= self.config.max_attempts:
                                raise self._failure(
                                    "http_status",
                                    f"HTTP request failed with status {status}.",
                                    final_url,
                                    status,
                                    content_type,
                                    charset_hint,
                                )
                            retry_after = _retry_after_seconds(
                                response.headers.get("retry-after"), self.clock()
                            )
                            if (
                                retry_after is not None
                                and retry_after > self.config.max_retry_after_seconds
                            ):
                                raise self._failure(
                                    "retry_after_too_long",
                                    "Retry-After exceeds the configured wait limit.",
                                    final_url,
                                    status,
                                    content_type,
                                    charset_hint,
                                )
                            retry_delay = (
                                retry_after
                                if retry_after is not None
                                else _backoff_seconds(attempt)
                            )
                        else:
                            raise self._failure(
                                "http_status",
                                f"HTTP request failed with status {status}.",
                                final_url,
                                status,
                                content_type,
                                charset_hint,
                            )
                except HTTPFetchError:
                    raise
                except httpx.TimeoutException as error:
                    if attempt >= self.config.max_attempts:
                        metadata = response_metadata
                        raise self._failure(
                            "http_timeout",
                            "HTTP request timed out.",
                            current_url if metadata is None else metadata[0],
                            None if metadata is None else metadata[1],
                            None if metadata is None else metadata[2],
                            None if metadata is None else metadata[3],
                        ) from error
                    retry_delay = _backoff_seconds(attempt)
                except httpx.RequestError as error:
                    if attempt >= self.config.max_attempts:
                        metadata = response_metadata
                        raise self._failure(
                            "http_transport_error",
                            "HTTP request did not complete.",
                            current_url if metadata is None else metadata[0],
                            None if metadata is None else metadata[1],
                            None if metadata is None else metadata[2],
                            None if metadata is None else metadata[3],
                        ) from error
                    retry_delay = _backoff_seconds(attempt)
                if retry_delay is not None:
                    self.sleep(retry_delay)
                    break
            continue
        raise self._failure("http_transport_error", "HTTP request did not complete.", requested_url)

    def _validate_url(self, url: str) -> None:
        if self.url_validator is None:
            return
        try:
            self.url_validator(url)
        except InputValidationError as error:
            raise self._failure(
                "unsafe_destination",
                "HTTP destination is not a public address.",
                url,
            ) from error

    def _read_body(
        self,
        response: httpx.Response,
        final_url: str,
        status: int,
        content_type: str | None,
        charset_hint: str | None,
    ) -> bytes:
        chunks: list[bytes] = []
        total = 0
        try:
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > self.config.max_bytes:
                    raise self._failure(
                        "size_limit_exceeded",
                        "HTTP response exceeds the configured size limit.",
                        final_url,
                        status,
                        content_type,
                        charset_hint,
                    )
                chunks.append(chunk)
        except httpx.DecodingError as error:
            raise self._failure(
                "content_decode_error",
                "HTTP response content encoding could not be decoded.",
                final_url,
                status,
                content_type,
                charset_hint,
            ) from error
        return b"".join(chunks)

    def _wait_for_host(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.hostname is None:
            raise InputValidationError("URL must include a host")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        host_key = (parts.hostname.lower(), port)
        now = self.monotonic()
        previous = self._host_last_request.get(host_key)
        ready_at = now
        if previous is not None:
            ready_at = max(ready_at, previous + self.config.request_interval_seconds)
        delay = ready_at - now
        if delay > 0:
            self.sleep(delay)
        self._host_last_request[host_key] = self.monotonic()

    @staticmethod
    def _failure(
        error_kind: str,
        message: str,
        final_url: str,
        status_code: int | None = None,
        content_type: str | None = None,
        charset_hint: str | None = None,
    ) -> HTTPFetchError:
        return HTTPFetchError(
            error_kind,
            message,
            final_url=final_url,
            status_code=status_code,
            content_type=content_type,
            charset_hint=charset_hint,
        )


def _retry_after_seconds(value: str | None, now: datetime) -> float | None:
    if value is None:
        return None
    try:
        seconds = int(value.strip())
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
        except TypeError, ValueError, OverflowError:
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        if now.tzinfo is None or now.utcoffset() is None:
            return None
        return max(0.0, (retry_at - now).total_seconds())
    return max(0.0, float(seconds))


def _backoff_seconds(attempt: int) -> float:
    return float(min(2 ** (attempt - 1), 8))


def _charset_from_content_type(content_type: str | None) -> str | None:
    if content_type is None:
        return None
    message = Message()
    message["content-type"] = content_type
    value = message.get_param("charset", header="content-type")
    return value.strip().strip("\"'") if isinstance(value, str) else None
