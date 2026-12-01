"""サイト非依存の解析入力、観測、結果の型。"""

from dataclasses import dataclass
from typing import Literal

PageKind = Literal["board_index", "thread", "aggregator_index", "aggregator_article", "unknown"]
ParseStatus = Literal["succeeded", "partial", "failed", "unsupported"]
DiagnosticSeverity = Literal["info", "warning", "error"]
PostBodyState = Literal["present", "empty", "missing", "deleted", "unknown"]


@dataclass(frozen=True)
class AdapterContext:
    requested_url: str | None
    final_url: str | None
    text: str
    encoding: str
    encoding_source: str


@dataclass(frozen=True)
class Diagnostic:
    code: str
    severity: DiagnosticSeverity
    message: str
    reference: str | None = None


@dataclass(frozen=True)
class ThreadIdentity:
    provider: str
    board_key: str
    thread_key: str
    canonical_url: str


@dataclass(frozen=True)
class PostReference:
    kind: Literal["quote", "link"]
    text: str
    url: str | None
    target_board_key: str | None = None
    target_thread_key: str | None = None
    target_number: int | None = None


@dataclass(frozen=True)
class PostObservation:
    ordinal: int
    original_number: int | None
    number_raw: str | None
    header_raw: str
    name: str | None
    trip: str | None
    email: str | None
    datetime_raw: str | None
    datetime_iso: str | None
    uid: str | None
    body: str | None
    locator: str | None = None
    deleted: bool = False
    references: tuple[PostReference, ...] = ()
    body_missing: bool = False
    body_state: PostBodyState | None = None


@dataclass(frozen=True)
class BoardIndexEntry:
    ordinal: int
    url: str
    title: str | None
    display_text: str
    thread_identity: ThreadIdentity


@dataclass(frozen=True)
class AggregateIndexEntry:
    ordinal: int
    article_url: str
    title: str | None
    display_text: str
    episode_hint: str | None = None
    published_at_raw: str | None = None


@dataclass(frozen=True)
class ArticleObservation:
    site_key: str
    article_key: str
    canonical_url: str
    title: str | None
    published_at_raw: str | None
    original_thread_url: str | None


@dataclass(frozen=True)
class SourceLinkCandidate:
    owner_kind: str
    owner_ordinal: int
    ordinal: int
    url: str
    purpose: str
    display_text: str
    target_number: int | None = None


@dataclass(frozen=True)
class ParsePage:
    page_kind: PageKind
    status: ParseStatus
    title: str | None = None
    thread_identity: ThreadIdentity | None = None
    posts: tuple[PostObservation, ...] = ()
    board_entries: tuple[BoardIndexEntry, ...] = ()
    article: ArticleObservation | None = None
    index_entries: tuple[AggregateIndexEntry, ...] = ()
    source_links: tuple[SourceLinkCandidate, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True)
class AdapterInfo:
    adapter_id: str
    revision: str
    page_kinds: tuple[PageKind, ...]


@dataclass(frozen=True)
class ParseRecord:
    id: int
    fetch_id: int
    artifact_sha256: str
    requested_url: str | None
    final_url: str | None
    adapter_id: str
    adapter_revision: str
    page_kind: PageKind
    title: str | None
    encoding: str
    encoding_source: str
    input_fingerprint: str
    status: ParseStatus
    record_count: int
    created_at: str


@dataclass(frozen=True)
class ParseRunResult:
    record: ParseRecord
    page: ParsePage | None
    reused: bool
