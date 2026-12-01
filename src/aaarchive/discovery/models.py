"""探索・照合サービスの型付き結果。"""

from dataclasses import dataclass
from typing import Generic, TypeVar

from aaarchive.parsing.models import PostBodyState

T = TypeVar("T")


@dataclass(frozen=True)
class SearchPage(Generic[T]):
    total: int
    limit: int
    offset: int
    items: tuple[T, ...]


@dataclass(frozen=True)
class ThreadSearchHit:
    thread_id: int
    provider: str
    board_key: str
    thread_key: str
    title: str | None
    canonical_url: str
    post_count: int
    observation_refs: tuple[str, ...]


@dataclass(frozen=True)
class PostSearchHit:
    scope: str
    observation_id: int
    parse_id: int
    reference: str
    title: str | None
    provider: str | None
    board_key: str | None
    thread_key: str | None
    original_number: int | None
    number_raw: str | None
    name: str | None
    trip: str | None
    uid: str | None
    datetime_raw: str | None
    body_state: PostBodyState
    body_sample: str


@dataclass(frozen=True)
class CandidateEvidenceRecord:
    id: int
    source_parse_id: int | None
    listed_post_id: int | None
    post_observation_id: int | None
    reference_url: str | None
    reason: str
    created_by: str
    created_at: str


@dataclass(frozen=True)
class DiscoveryCandidate:
    id: int
    project_id: str
    url: str
    provider: str | None
    board_key: str | None
    thread_key: str | None
    status: str
    evidence_count: int
    recent_evidence: tuple[CandidateEvidenceRecord, ...]
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class MatchRun:
    id: int
    project_id: str
    article_parse_id: int
    candidate_parse_ids: tuple[int, ...]
    rules_revision: str
    input_fingerprint: str
    status: str
    summary: dict[str, object]
    created_at: str
    reused: bool = False


@dataclass(frozen=True)
class MatchDecision:
    id: int
    match_candidate_id: int
    decision: str
    actor: str
    reason: str
    revision: int
    created_at: str


@dataclass(frozen=True)
class MatchCandidate:
    id: int
    match_run_id: int
    listed_post_id: int
    post_observation_id: int | None
    mechanical_status: str
    evidence: dict[str, object]
    decisions: tuple[MatchDecision, ...]
    created_at: str


@dataclass(frozen=True)
class MatchResult:
    run: MatchRun
    candidates: SearchPage[MatchCandidate]


@dataclass(frozen=True)
class DiscoveryStatus:
    source_count: int
    parsed_article_count: int
    parsed_thread_count: int
    candidate_count: int
    candidate_status_counts: dict[str, int]
    match_run_count: int
    latest_match_run_id: int | None
    latest_match_summary: dict[str, object] | None
    undecided_latest_candidate_count: int


@dataclass(frozen=True)
class ListedPostInput:
    id: int
    ordinal: int
    number: int | None
    trip: str | None
    uid: str | None
    datetime_raw: str | None
    body: str
    body_state: PostBodyState


@dataclass(frozen=True)
class OriginalPostInput:
    id: int
    parse_id: int
    post_id: int | None
    thread_id: int | None
    provider: str | None
    board_key: str | None
    thread_key: str | None
    ordinal: int
    number: int | None
    trip: str | None
    uid: str | None
    datetime_raw: str | None
    body: str
    body_state: PostBodyState


@dataclass(frozen=True)
class MatchCandidateInput:
    listed_post_id: int
    post_observation_id: int | None
    mechanical_status: str
    evidence: dict[str, object]


@dataclass(frozen=True)
class ParseFingerprint:
    id: int
    page_kind: str
    status: str
    input_fingerprint: str


@dataclass(frozen=True)
class MatchContext:
    article: ParseFingerprint
    listed_posts: tuple[ListedPostInput, ...]
    thread_parses: tuple[ParseFingerprint, ...]
    original_posts: tuple[OriginalPostInput, ...]
