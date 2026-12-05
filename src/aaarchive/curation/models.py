"""Typed I5-A inputs and read models."""

from dataclasses import dataclass
from typing import Literal

from aaarchive.discovery.models import SearchPage

OrderState = Literal["confirmed", "provisional", "unknown"]
OrderSource = Literal["saved_index", "agent", "provisional", "unknown"]
Section = Literal["main", "supplement", "none"]
Acceptance = Literal["included", "excluded", "pending"]
ActorStatus = Literal["target_author", "other_author", "unknown"]


@dataclass(frozen=True)
class ArticleOrder:
    parse_id: int
    order_state: OrderState
    order_source: OrderSource
    evidence: str
    aggregate_index_entry_id: int | None = None


@dataclass(frozen=True)
class CurationInput:
    classification_run_id: int
    semantic_result_ids: tuple[int, ...]
    article_order: tuple[ArticleOrder, ...]
    actor_label: str
    input_fingerprint: str
    input_json: dict[str, object]


@dataclass(frozen=True)
class CurationRun:
    id: int
    project_id: str
    classification_run_id: int
    input_fingerprint: str
    rules_version: str
    source_status: str
    article_coverage: str
    summary: dict[str, object]
    created_by: str
    current_revision: int
    created_at: str
    reused: bool = False


@dataclass(frozen=True)
class CurationEpisode:
    id: int
    curation_run_id: int
    episode_key: str
    title: str | None
    episode_order: int | None
    order_state: OrderState
    order_evidence: dict[str, object]
    source_article_parse_id: int | None
    merged_into_episode_id: int | None
    item_count: int
    pending_count: int


@dataclass(frozen=True)
class CurationItem:
    id: int
    curation_run_id: int
    seed_item_id: int | None
    episode_id: int | None
    section: Section
    role: str
    acceptance: Acceptance
    item_order: int
    reason: str
    classification_post_id: int | None
    original_post_id: int | None
    post_observation_id: int | None
    post_parse_id: int | None
    post_ordinal: int | None
    article_parse_id: int | None
    listed_post_id: int | None
    listed_ordinal: int | None
    match_run_id: int | None
    match_candidate_id: int | None
    resolution_status: str | None
    eligibility: str | None
    body_sha256: str | None
    actor_status_i4a: str | None
    actor_status_effective: str | None
    i4a_work_belonging: str | None
    semantic_work_belonging: str | None
    semantic_post_kind: str | None
    semantic_result_ids: tuple[int, ...]
    stale: bool
    reason_code: str | None
    match_evidence: dict[str, object]
    candidate_evidence: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class CurationRevisionReceipt:
    curation_run_id: int
    revision: int
    base_revision: int
    request_fingerprint: str
    operation_count: int
    summary: dict[str, object]
    reused: bool


@dataclass(frozen=True)
class CurationReview:
    id: int
    review_kind: Literal["relation", "author_override"]
    status: str
    current: bool
    stale: bool
    created_at: str
    reason: str
    evidence_observation_ids: tuple[int, ...]
    relation_type: str | None = None
    source_item_id: int | None = None
    target_item_id: int | None = None
    target_episode_id: int | None = None
    target_start_cp: int | None = None
    target_end_cp: int | None = None
    replacement_kind: str | None = None
    classification_post_id: int | None = None
    original_post_id: int | None = None
    post_observation_id: int | None = None
    actor_status_i4a: str | None = None
    actor_status_effective: str | None = None
    actor_label: str | None = None
    revision: int | None = None


CurationRunPage = SearchPage[CurationRun]
CurationEpisodePage = SearchPage[CurationEpisode]
CurationItemPage = SearchPage[CurationItem]
CurationReviewPage = SearchPage[CurationReview]
