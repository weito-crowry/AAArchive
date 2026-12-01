"""永続化層と取得処理で共有する小さなデータ型。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    created_at: str


@dataclass(frozen=True)
class SourceSeed:
    id: int
    project_id: str
    url: str
    kind: str
    created_at: str


@dataclass(frozen=True)
class RawArtifact:
    sha256: str
    size_bytes: int
    relative_path: str
    created_at: str


@dataclass(frozen=True)
class FetchRecord:
    id: int
    project_id: str
    source_kind: str
    requested_url: str | None
    final_url: str | None
    import_name: str | None
    started_at: str
    finished_at: str
    http_status: int | None
    content_type: str | None
    charset_hint: str | None
    artifact_sha256: str | None
    artifact_size_bytes: int | None
    artifact_relative_path: str | None
    status: str
    error_kind: str | None
    error_message: str | None


@dataclass(frozen=True)
class AcquisitionResult:
    fetch_id: int | None
    status: str
    source_kind: str
    reused: bool
    requested_url: str | None
    final_url: str | None
    sha256: str | None
    size_bytes: int | None
    artifact_path: str | None
    http_status: int | None = None
    content_type: str | None = None
    charset_hint: str | None = None
    error_kind: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class BatchAcquisitionResult:
    status: str
    source_fetch_id: int
    matched_count: int
    unique_count: int
    duplicate_count: int
    truncated_count: int
    successful_count: int
    reused_count: int
    failed_count: int
    results: tuple[AcquisitionResult, ...]


@dataclass(frozen=True)
class WorkspaceStatus:
    project: Project
    source_count: int
    fetch_count: int
    successful_fetches: int
    failed_fetches: int
    artifact_count: int
