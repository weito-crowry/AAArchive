"""ローカル原本取込と取得記録のアプリケーションサービス。"""

import hashlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType

import httpx

from aaarchive.errors import ArtifactIntegrityError
from aaarchive.http_acquisition import HTTPConfig, HTTPFetcher, HTTPFetchError
from aaarchive.links import LinkFilter, LinkService, apply_link_filters
from aaarchive.models import AcquisitionResult, BatchAcquisitionResult, FetchRecord, RawArtifact
from aaarchive.raw_store import RawStore
from aaarchive.urls import normalize_http_url
from aaarchive.workspace import Workspace, timestamp

DEFAULT_MAX_BYTES = 32 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024
Clock = Callable[[], datetime]


class AcquisitionService:
    def __init__(
        self,
        workspace: Workspace,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        clock: Clock | None = None,
        transport: httpx.BaseTransport | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        timeout_seconds: float = 20.0,
        max_attempts: int = 3,
        request_interval_seconds: float = 1.0,
        max_redirects: int = 10,
        max_retry_after_seconds: float = 30.0,
    ) -> None:
        self.workspace = workspace
        self.raw_store = RawStore(workspace.root)
        self.clock = clock or (lambda: datetime.now(UTC))
        self.transport = transport
        self.http_config = HTTPConfig(
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            request_interval_seconds=request_interval_seconds,
            max_bytes=max_bytes,
            max_redirects=max_redirects,
            max_retry_after_seconds=max_retry_after_seconds,
        )
        self.max_bytes = self.http_config.max_bytes
        self.http_fetcher = HTTPFetcher(
            self.http_config,
            clock=self.clock,
            monotonic=monotonic,
            sleep=sleep,
        )
        self._http_client: httpx.Client | None = None

    def __enter__(self) -> AcquisitionService:
        if self._http_client is None:
            self._http_client = self._create_http_client()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._http_client is not None:
            self._http_client.close()
            self._http_client = None

    def _create_http_client(self) -> httpx.Client:
        return httpx.Client(
            transport=self.transport,
            timeout=self.http_config.timeout_seconds,
            follow_redirects=False,
        )

    @contextmanager
    def _client_scope(self) -> Iterator[httpx.Client]:
        if self._http_client is not None:
            yield self._http_client
        else:
            with self._create_http_client() as client:
                yield client

    def import_file(
        self,
        path: Path,
        *,
        source_url: str | None = None,
        refresh: bool = False,
    ) -> AcquisitionResult:
        """ローカルファイルを上限付きで取り込み、同内容を共有する。"""
        source = Path(path).expanduser()
        started_at = timestamp(self.clock())
        import_name = source.name or None
        if source_url is not None:
            source_url = normalize_http_url(source_url)
        try:
            content = self._read_limited(source)
        except FileNotFoundError:
            return self._record_failure(
                "local_file",
                source_url,
                source_url,
                import_name,
                started_at,
                "file_not_found",
                "Local file was not found.",
            )
        except _SizeLimitError:
            return self._record_failure(
                "local_file",
                source_url,
                source_url,
                import_name,
                started_at,
                "size_limit_exceeded",
                "Local file exceeds the configured size limit.",
            )
        except OSError:
            return self._record_failure(
                "local_file",
                source_url,
                source_url,
                import_name,
                started_at,
                "file_read_error",
                "Local file could not be read.",
            )

        digest = hashlib.sha256(content).hexdigest()
        if not refresh and source_url is not None:
            previous = self.workspace.latest_success("local_file", source_url)
            if previous is not None and previous.artifact_sha256 == digest:
                try:
                    artifact = self.workspace.get_artifact(digest)
                    if artifact is None:
                        raise ArtifactIntegrityError(f"raw artifact metadata is missing: {digest}")
                    self._validate_registered_artifact(artifact)
                except ArtifactIntegrityError:
                    return self._record_failure(
                        "local_file",
                        source_url,
                        source_url,
                        import_name,
                        started_at,
                        "artifact_integrity_error",
                        "An existing raw artifact is missing or does not match its checksum.",
                    )
                return _result_from_artifact(
                    previous.id, "local_file", source_url, source_url, artifact, True
                )

        try:
            artifact = self._store_content(content)
        except ArtifactIntegrityError:
            return self._record_failure(
                "local_file",
                source_url,
                source_url,
                import_name,
                started_at,
                "artifact_integrity_error",
                "An existing raw artifact is missing or does not match its checksum.",
            )
        record = self.workspace.record_fetch(
            source_kind="local_file",
            requested_url=source_url,
            final_url=source_url,
            import_name=import_name,
            started_at=started_at,
            finished_at=timestamp(self.clock()),
            status="succeeded",
            artifact=artifact,
        )
        return _result_from_record(record, False)

    def acquire_url(self, url: str, *, refresh: bool = False) -> AcquisitionResult:
        """HTTP(S) URLを取得し、正常本文だけを原本として保存する。"""
        requested_url = normalize_http_url(url)
        started_at = timestamp(self.clock())
        if not refresh:
            previous = self.workspace.latest_success("http", requested_url)
            if previous is not None and previous.artifact_sha256 is not None:
                artifact = self.workspace.get_artifact(previous.artifact_sha256)
                if artifact is not None:
                    try:
                        self._validate_registered_artifact(artifact)
                    except ArtifactIntegrityError:
                        pass
                    else:
                        return _result_from_artifact(
                            previous.id,
                            "http",
                            requested_url,
                            previous.final_url,
                            artifact,
                            True,
                        )
        try:
            with self._client_scope() as client:
                response = self.http_fetcher.fetch(client, requested_url)
        except HTTPFetchError as error:
            return self._record_failure(
                "http",
                requested_url,
                error.final_url,
                None,
                started_at,
                error.error_kind,
                error.message,
                http_status=error.status_code,
                content_type=error.content_type,
                charset_hint=error.charset_hint,
            )
        try:
            artifact = self._store_content(response.content)
        except ArtifactIntegrityError:
            return self._record_failure(
                "http",
                requested_url,
                response.final_url,
                None,
                started_at,
                "artifact_integrity_error",
                "An existing raw artifact is missing or does not match its checksum.",
                http_status=response.status_code,
                content_type=response.content_type,
                charset_hint=response.charset_hint,
            )
        record = self.workspace.record_fetch(
            source_kind="http",
            requested_url=requested_url,
            final_url=response.final_url,
            import_name=None,
            started_at=started_at,
            finished_at=timestamp(self.clock()),
            status="succeeded",
            artifact=artifact,
            http_status=response.status_code,
            content_type=response.content_type,
            charset_hint=response.charset_hint,
        )
        return _result_from_record(record, False)

    def acquire_links_from(
        self,
        fetch_id: int,
        *,
        filters: LinkFilter | None = None,
        refresh: bool = False,
    ) -> BatchAcquisitionResult:
        """既存HTMLのリンクを順次取得し、失敗後も残りの候補を処理する。"""
        selected_filters = filters or LinkFilter()
        extraction = LinkService(self.workspace).extract(fetch_id)
        selection = apply_link_filters(
            extraction.links,
            selected_filters,
            base_url=extraction.page_url or extraction.base_url,
            deduplicate=True,
        )
        if not selection.links:
            return BatchAcquisitionResult(
                "no_targets",
                fetch_id,
                selection.matching_count,
                selection.unique_count,
                selection.duplicate_count,
                selection.truncated_count,
                0,
                0,
                0,
                (),
            )
        if self._http_client is None:
            with self:
                return self.acquire_links_from(fetch_id, filters=filters, refresh=refresh)
        results = tuple(
            self.acquire_url(link.url, refresh=refresh)
            for link in selection.links
            if link.url is not None
        )
        successful_count = sum(
            result.status == "succeeded" and not result.reused for result in results
        )
        reused_count = sum(result.status == "succeeded" and result.reused for result in results)
        failed_count = sum(result.status != "succeeded" for result in results)
        if not results:
            status = "no_targets"
        elif failed_count == 0:
            status = "succeeded"
        elif successful_count + reused_count > 0:
            status = "partial"
        else:
            status = "failed"
        return BatchAcquisitionResult(
            status,
            fetch_id,
            selection.matching_count,
            selection.unique_count,
            selection.duplicate_count,
            selection.truncated_count,
            successful_count,
            reused_count,
            failed_count,
            results,
        )

    def _read_limited(self, path: Path) -> bytes:
        chunks: list[bytes] = []
        total = 0
        with path.open("rb") as source:
            while True:
                chunk = source.read(min(_READ_CHUNK_BYTES, self.max_bytes + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_bytes:
                    raise _SizeLimitError
                chunks.append(chunk)
        return b"".join(chunks)

    def _store_content(self, content: bytes) -> RawArtifact:
        digest = hashlib.sha256(content).hexdigest()
        existing = self.workspace.get_artifact(digest)
        if existing is not None:
            self._validate_registered_artifact(existing)
            if existing.size_bytes != len(content):
                raise ArtifactIntegrityError(f"raw artifact size mismatch: {digest}")
            return existing
        return self.raw_store.store(content, now=self.clock())

    def _validate_registered_artifact(self, artifact: RawArtifact) -> None:
        if artifact.relative_path != f"raw/{artifact.sha256}.bin":
            raise ArtifactIntegrityError("raw artifact reference is not workspace-relative")
        content = self.raw_store.read(artifact.sha256)
        if len(content) != artifact.size_bytes:
            raise ArtifactIntegrityError(f"raw artifact size mismatch: {artifact.sha256}")

    def _record_failure(
        self,
        source_kind: str,
        requested_url: str | None,
        final_url: str | None,
        import_name: str | None,
        started_at: str,
        error_kind: str,
        error_message: str,
        *,
        http_status: int | None = None,
        content_type: str | None = None,
        charset_hint: str | None = None,
    ) -> AcquisitionResult:
        record = self.workspace.record_fetch(
            source_kind=source_kind,
            requested_url=requested_url,
            final_url=final_url,
            import_name=import_name,
            started_at=started_at,
            finished_at=timestamp(self.clock()),
            status="failed",
            http_status=http_status,
            content_type=content_type,
            charset_hint=charset_hint,
            error_kind=error_kind,
            error_message=error_message,
        )
        return _result_from_record(record, False)


class _SizeLimitError(Exception):
    pass


def _result_from_record(record: FetchRecord, reused: bool) -> AcquisitionResult:
    return AcquisitionResult(
        record.id,
        record.status,
        record.source_kind,
        reused,
        record.requested_url,
        record.final_url,
        record.artifact_sha256,
        record.artifact_size_bytes,
        record.artifact_relative_path,
        record.http_status,
        record.content_type,
        record.charset_hint,
        record.error_kind,
        record.error_message,
    )


def _result_from_artifact(
    fetch_id: int,
    source_kind: str,
    requested_url: str | None,
    final_url: str | None,
    artifact: RawArtifact,
    reused: bool,
) -> AcquisitionResult:
    return AcquisitionResult(
        fetch_id,
        "succeeded",
        source_kind,
        reused,
        requested_url,
        final_url,
        artifact.sha256,
        artifact.size_bytes,
        artifact.relative_path,
    )
