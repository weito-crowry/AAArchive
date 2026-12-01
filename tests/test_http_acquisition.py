import gzip
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from aaarchive.acquisition import AcquisitionService
from aaarchive.database import connect_database
from aaarchive.workspace import Workspace


class FakeClock:
    def __init__(self) -> None:
        self.elapsed = 0.0
        self.sleeps: list[float] = []
        self.start = datetime(2026, 12, 2, tzinfo=UTC)

    def monotonic(self) -> float:
        return self.elapsed

    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.elapsed)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.elapsed += seconds


def make_service(
    workspace: Workspace,
    handler: Callable[[httpx.Request], httpx.Response],
    clock: FakeClock,
    *,
    max_attempts: int = 3,
    max_bytes: int = 32 * 1024 * 1024,
    max_redirects: int = 10,
    sleep: Callable[[float], None] | None = None,
) -> AcquisitionService:
    transport = httpx.MockTransport(handler)
    return AcquisitionService(
        workspace,
        transport=transport,
        clock=clock.now,
        monotonic=clock.monotonic,
        sleep=clock.sleep if sleep is None else sleep,
        max_attempts=max_attempts,
        max_bytes=max_bytes,
        max_redirects=max_redirects,
    )


@pytest.mark.integration
def test_http_import_saves_decompressed_body_and_reuses_valid_cache(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    body = "<html>日本語\r\n  AA</html>".encode("utf-8")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            200,
            headers={
                "content-encoding": "gzip",
                "content-type": "text/html; charset=utf-8",
                "set-cookie": "session=secret",
            },
            content=gzip.compress(body),
            request=request,
        )

    clock = FakeClock()
    service = make_service(workspace, handler, clock)
    with service:
        first = service.acquire_url("https://example.test/page#top")
        reused = service.acquire_url("https://example.test/page")

    assert first.status == "succeeded"
    assert first.reused is False
    assert first.requested_url == "https://example.test/page"
    assert first.final_url == "https://example.test/page"
    assert first.sha256 is not None
    assert first.size_bytes == len(body)
    assert first.http_status == reused.http_status == 200
    assert first.content_type == reused.content_type == "text/html; charset=utf-8"
    assert first.charset_hint == reused.charset_hint == "utf-8"
    assert reused.fetch_id == first.fetch_id
    assert reused.reused is True
    assert calls == ["https://example.test/page"]
    assert (workspace.root / "raw" / f"{first.sha256}.bin").read_bytes() == body
    with connect_database(workspace.db_path) as connection:
        rows = connection.execute(
            "SELECT content_type, error_message FROM fetch_records"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["content_type"] == "text/html; charset=utf-8"
    assert rows[0]["error_message"] is None


@pytest.mark.integration
def test_refresh_records_changed_body_and_preserves_success_after_failure(
    tmp_path: Path,
) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    bodies = [b"first", b"changed"]
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 2:
            return httpx.Response(200, content=bodies[calls - 1], request=request)
        return httpx.Response(503, request=request)

    service = make_service(workspace, handler, FakeClock(), max_attempts=1)
    with service:
        first = service.acquire_url("https://example.test/page")
        changed = service.acquire_url("https://example.test/page", refresh=True)
        failed = service.acquire_url("https://example.test/page", refresh=True)

    assert first.status == changed.status == "succeeded"
    assert first.sha256 != changed.sha256
    assert first.artifact_path is not None
    assert changed.artifact_path is not None
    assert failed.status == "failed"
    assert failed.error_kind == "http_status"
    assert failed.http_status == 503
    assert workspace.status().successful_fetches == 2
    assert workspace.status().failed_fetches == 1
    assert (workspace.root / first.artifact_path).read_bytes() == b"first"
    assert (workspace.root / changed.artifact_path).read_bytes() == b"changed"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("status_code", "error_kind"),
    [(404, "http_status"), (206, "partial_content")],
)
def test_non_success_and_partial_responses_are_not_saved_or_retried(
    tmp_path: Path, status_code: int, error_kind: str
) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, content=b"not a full page", request=request)

    service = make_service(workspace, handler, FakeClock())
    with service:
        result = service.acquire_url("https://example.test/page")

    assert result.status == "failed"
    assert result.error_kind == error_kind
    assert result.http_status == status_code
    assert result.sha256 is None
    assert calls == 1
    assert list((workspace.root / "raw").glob("*.bin")) == []


@pytest.mark.integration
def test_retry_after_waits_and_same_host_redirect_is_rate_limited(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    clock = FakeClock()
    request_times: list[tuple[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request_times.append((request.url.host, clock.monotonic()))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/next"}, request=request)
        if len(request_times) == 2:
            return httpx.Response(429, headers={"retry-after": "2"}, request=request)
        return httpx.Response(200, content=b"ok", request=request)

    service = make_service(workspace, handler, clock, max_attempts=2)
    with service:
        result = service.acquire_url("https://example.test/start")

    assert result.status == "succeeded"
    assert result.final_url == "https://example.test/next"
    assert [time for _, time in request_times] == [0.0, 1.0, 3.0, 4.0]
    assert clock.sleeps == [1.0, 2.0, 1.0]


@pytest.mark.integration
def test_excessive_retry_after_stops_without_waiting_or_repeating(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"retry-after": "3600"}, request=request)

    service = make_service(workspace, handler, clock)
    with service:
        result = service.acquire_url("https://example.test/page")

    assert result.status == "failed"
    assert result.error_kind == "retry_after_too_long"
    assert result.http_status == 429
    assert calls == 1
    assert clock.sleeps == []


@pytest.mark.integration
def test_transient_network_error_retries_and_records_only_final_success(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, content=b"recovered", request=request)

    service = make_service(workspace, handler, clock)
    with service:
        result = service.acquire_url("https://example.test/page")

    assert result.status == "succeeded"
    assert calls == 2
    assert clock.sleeps == [1.0]
    assert workspace.status().successful_fetches == 1
    assert workspace.status().failed_fetches == 0


@pytest.mark.integration
def test_timeout_retries_and_records_a_failed_attempt_after_limit(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out", request=request)

    service = make_service(workspace, handler, clock, max_attempts=2)
    with service:
        result = service.acquire_url("https://example.test/page")

    assert result.status == "failed"
    assert result.error_kind == "http_timeout"
    assert calls == 2
    assert clock.sleeps == [1.0]
    assert workspace.status().successful_fetches == 0
    assert workspace.status().failed_fetches == 1


@pytest.mark.integration
def test_http_response_is_closed_before_retry_wait(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    clock = FakeClock()

    class TrackedStream(httpx.SyncByteStream):
        closed = False

        def __iter__(self) -> Iterator[bytes]:
            return iter(())

        def close(self) -> None:
            self.closed = True

    stream = TrackedStream()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, stream=stream, request=request)
        return httpx.Response(200, content=b"ok", request=request)

    def sleep_after_close(seconds: float) -> None:
        assert stream.closed
        clock.sleep(seconds)

    service = make_service(workspace, handler, clock, sleep=sleep_after_close)
    with service:
        result = service.acquire_url("https://example.test/page")

    assert result.status == "succeeded"
    assert calls == 2


@pytest.mark.integration
def test_redirect_limit_is_applied_before_requesting_next_target(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        next_path = "/second" if request.url.path == "/first" else "/third"
        return httpx.Response(
            302,
            headers={"location": next_path},
            request=request,
        )

    service = make_service(workspace, handler, FakeClock(), max_redirects=1)
    with service:
        result = service.acquire_url("https://example.test/first")

    assert result.status == "failed"
    assert result.error_kind == "redirect_limit_exceeded"
    assert calls == ["https://example.test/first", "https://example.test/second"]


@pytest.mark.integration
def test_interrupted_stream_and_size_limit_never_create_successful_artifacts(
    tmp_path: Path,
) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    clock = FakeClock()

    class InterruptedBody(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield b"part"
            raise httpx.ReadError("connection interrupted")

        def close(self) -> None:
            return None

    broken = make_service(
        workspace,
        lambda request: httpx.Response(200, stream=InterruptedBody(), request=request),
        clock,
        max_attempts=1,
    )
    with broken:
        interrupted = broken.acquire_url("https://example.test/broken")
    limited = make_service(
        workspace,
        lambda request: httpx.Response(200, content=b"12345", request=request),
        clock,
        max_bytes=4,
    )
    with limited:
        oversized = limited.acquire_url("https://example.test/large")

    assert interrupted.status == oversized.status == "failed"
    assert interrupted.error_kind == "http_transport_error"
    assert oversized.error_kind == "size_limit_exceeded"
    assert workspace.status().successful_fetches == 0
    assert workspace.status().failed_fetches == 2
    assert list((workspace.root / "raw").glob("*.bin")) == []
