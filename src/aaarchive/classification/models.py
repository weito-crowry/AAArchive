"""I4-A inputs, immutable snapshot drafts, and paged read models."""

from dataclasses import dataclass
from typing import Literal

from aaarchive.discovery.models import SearchPage

ConfiguredBy = Literal["user", "agent"]
ArticleCoverage = Literal["complete", "partial", "unknown"]
RunStatus = Literal["succeeded", "partial"]
ActorStatus = Literal["target_author", "other_author", "unknown"]
ListingStatus = Literal["listed", "not_listed", "unknown"]
WorkBelonging = Literal["target", "other_work", "unrelated", "unknown"]
PostKind = Literal[
    "main", "title", "bonus", "correction", "setting", "notice", "chat", "reader", "unknown"
]
Acceptance = Literal["included", "excluded", "pending"]
MechanicalStatus = Literal["matched", "ambiguous", "unmatched", "conflict"]
Decision = Literal["adopt", "reject", "hold"]
ClassificationOrigin = Literal["deterministic", "model", "human", "default"]


@dataclass(frozen=True)
class AuthorCapAlias:
    provider: str
    board_key: str
    exact_name: str
    evidence: str


@dataclass(frozen=True)
class AuthorIdentity:
    id: int
    project_id: str
    label: str
    configured_by: ConfiguredBy
    evidence: str
    trip_aliases: tuple[str, ...]
    config_fingerprint: str
    created_at: str
    reused: bool = False
    cap_aliases: tuple[AuthorCapAlias, ...] = ()


@dataclass(frozen=True)
class ParseFingerprint:
    id: int
    page_kind: str
    status: str
    input_fingerprint: str


@dataclass(frozen=True)
class SelectedMatchRun:
    id: int
    article_parse_id: int
    candidate_parse_ids: tuple[int, ...]
    rules_revision: str
    input_fingerprint: str
    status: str


@dataclass(frozen=True)
class ActiveMatchDecision:
    match_candidate_id: int
    decision_id: int
    decision: Decision
    actor: str
    revision: int


@dataclass(frozen=True)
class OriginalObservation:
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
    name: str | None
    uid: str | None
    datetime_raw: str | None
    body: str
    body_state: str
    deleted: bool


@dataclass(frozen=True)
class ListedPostRecord:
    id: int
    parse_id: int
    ordinal: int


@dataclass(frozen=True)
class MatchCandidateRecord:
    id: int
    match_run_id: int
    listed_post_id: int
    post_observation_id: int | None
    original_post_id: int | None
    original_parse_id: int | None
    mechanical_status: MechanicalStatus
    evidence: dict[str, object]
    evidence_valid: bool
    active_decision: ActiveMatchDecision | None


@dataclass(frozen=True)
class ClassificationInput:
    project_id: str
    identity: AuthorIdentity
    article_coverage: ArticleCoverage
    thread_parses: tuple[ParseFingerprint, ...]
    article_parses: tuple[ParseFingerprint, ...]
    match_runs: tuple[SelectedMatchRun, ...]
    observations: tuple[OriginalObservation, ...]
    listed_posts: tuple[ListedPostRecord, ...]
    candidates: tuple[MatchCandidateRecord, ...]
    active_decisions: tuple[ActiveMatchDecision, ...]


@dataclass(frozen=True)
class RunArticleReference:
    article_parse_id: int
    match_run_id: int
    match_run_fingerprint: str
    active_decisions_fingerprint: str


@dataclass(frozen=True)
class ClassificationObservationDraft:
    post_observation_id: int
    role: Literal["selected", "alternate", "conflicting"]
    selection_reason: str


@dataclass(frozen=True)
class ClassificationPostDraft:
    subject_key: str
    post_id: int | None
    selected_observation_id: int
    actor_status: ActorStatus
    actor_origin: ClassificationOrigin
    actor_reason: str
    listing_status: ListingStatus
    listing_origin: ClassificationOrigin
    listing_reason: str
    work_belonging: WorkBelonging
    work_origin: ClassificationOrigin
    work_reason: str
    post_kind: PostKind
    post_kind_origin: ClassificationOrigin
    kind_reason: str
    acceptance: Acceptance
    acceptance_origin: ClassificationOrigin
    acceptance_reason: str
    hold_reason: str | None
    evidence: dict[str, object]
    observations: tuple[ClassificationObservationDraft, ...]


@dataclass(frozen=True)
class ClassificationCandidateDraft:
    match_candidate_id: int
    subject_key: str | None
    original_post_id: int | None
    original_post_observation_id: int | None
    mechanical_status: MechanicalStatus
    candidate_role: Literal["selected", "alternative"]
    active_decision: Decision | None
    evidence_conflict: bool


@dataclass(frozen=True)
class ClassificationListedItemDraft:
    article_parse_id: int
    listed_post_id: int
    listed_ordinal: int
    match_run_id: int
    match_candidate_id: int | None
    subject_key: str | None
    original_post_id: int | None
    original_post_observation_id: int | None
    resolution_status: Literal["linked", "held"]
    reason_code: str
    candidate_ids: tuple[int, ...]
    evidence: dict[str, object]
    candidates: tuple[ClassificationCandidateDraft, ...]


@dataclass(frozen=True)
class ClassificationPlan:
    status: RunStatus
    summary: dict[str, object]
    articles: tuple[RunArticleReference, ...]
    posts: tuple[ClassificationPostDraft, ...]
    listed_items: tuple[ClassificationListedItemDraft, ...]


@dataclass(frozen=True)
class ClassificationRun:
    id: int
    project_id: str
    author_identity_id: int
    input_fingerprint: str
    rules_version: str
    article_coverage: ArticleCoverage
    original_thread_parse_ids: tuple[int, ...]
    article_parse_ids: tuple[int, ...]
    selected_match_run_ids: tuple[int, ...]
    active_decisions_fingerprint: str
    status: RunStatus
    summary: dict[str, object]
    article_matches: tuple[RunArticleReference, ...]
    created_at: str
    reused: bool = False


@dataclass(frozen=True)
class ClassificationRunSummary:
    id: int
    project_id: str
    author_identity_id: int
    input_fingerprint: str
    rules_version: str
    article_coverage: ArticleCoverage
    original_thread_parse_count: int
    article_parse_count: int
    selected_match_run_count: int
    status: RunStatus
    summary: dict[str, object]
    created_at: str


@dataclass(frozen=True)
class ClassificationPost:
    id: int
    classification_run_id: int
    subject_key: str
    post_id: int | None
    selected_observation_id: int
    source_parse_id: int
    source_ordinal: int
    provider: str | None
    board_key: str | None
    thread_key: str | None
    original_number: int | None
    actor_status: ActorStatus
    actor_origin: ClassificationOrigin
    actor_reason: str
    listing_status: ListingStatus
    listing_origin: ClassificationOrigin
    listing_reason: str
    work_belonging: WorkBelonging
    work_origin: ClassificationOrigin
    work_reason: str
    post_kind: PostKind
    post_kind_origin: ClassificationOrigin
    kind_reason: str
    acceptance: Acceptance
    acceptance_origin: ClassificationOrigin
    acceptance_reason: str
    hold_reason: str | None
    evidence: dict[str, object]
    listing_reference_count: int
    confirmed_listing_count: int

    @property
    def number(self) -> int | None:
        """原作のレス番号を短い名前でも参照できるようにする。"""
        return self.original_number


@dataclass(frozen=True)
class ClassificationObservationReference:
    post_observation_id: int
    parse_id: int
    ordinal: int
    role: str
    selection_reason: str


@dataclass(frozen=True)
class ClassificationListingCandidateReference:
    classification_listed_item_id: int
    article_parse_id: int
    listed_post_id: int
    listed_ordinal: int
    match_run_id: int
    match_candidate_id: int
    original_post_id: int | None
    original_post_observation_id: int | None
    mechanical_status: MechanicalStatus
    candidate_role: str
    active_decision: Decision | None
    evidence_conflict: bool
    resolution_status: str
    reason_code: str


@dataclass(frozen=True)
class ClassificationPostDetail:
    post: ClassificationPost
    observations: SearchPage[ClassificationObservationReference]
    listing_candidates: SearchPage[ClassificationListingCandidateReference]

    @property
    def listings(self) -> SearchPage[ClassificationListingCandidateReference]:
        """掲載側の候補逆参照を簡潔な名前で参照する。"""
        return self.listing_candidates
