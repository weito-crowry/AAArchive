"""Typed I4-B semantic task and result records."""

from dataclasses import dataclass
from typing import Literal

from aaarchive.classification.models import ActorStatus, ListingStatus, PostKind, WorkBelonging
from aaarchive.discovery.models import SearchPage

SemanticResultStatus = Literal["pending", "submitted"]
SemanticConfidence = Literal["high", "medium", "low"]
ContextRelation = Literal["before", "target", "after"]


@dataclass(frozen=True)
class SemanticContextPost:
    position: int
    relation: ContextRelation
    parse_id: int
    post_observation_id: int
    ordinal: int
    original_number: int | None
    body_state: str
    body_sha256: str
    body_utf8_bytes: int
    body_char_count: int
    metadata: dict[str, object]
    body: str
    body_offset: int = 0


@dataclass(frozen=True)
class SemanticTaskSource:
    classification_run_id: int
    classification_post_id: int
    agent_profile: str
    rubric_version: str
    task_contract_version: str
    context_window: int
    input: dict[str, object]
    context: tuple[SemanticContextPost, ...]


@dataclass(frozen=True)
class SemanticTaskDraft:
    classification_run_id: int
    classification_post_id: int
    task_fingerprint: str
    agent_profile: str
    rubric_version: str
    task_contract_version: str
    context_window: int
    input: dict[str, object]
    context: tuple[SemanticContextPost, ...]


@dataclass(frozen=True)
class SemanticTaskReceipt:
    id: int
    classification_run_id: int
    classification_post_id: int
    task_fingerprint: str
    agent_profile: str
    rubric_version: str
    has_result: bool
    result_id: int | None
    reused: bool


@dataclass(frozen=True)
class SemanticTaskSummary:
    id: int
    classification_run_id: int
    classification_post_id: int
    task_fingerprint: str
    agent_profile: str
    rubric_version: str
    context_window: int
    actor_status: ActorStatus
    listing_status: ListingStatus
    i4a_work_belonging: WorkBelonging
    result_status: SemanticResultStatus
    result_id: int | None
    result_work_belonging: WorkBelonging | None
    result_post_kind: PostKind | None
    created_at: str


@dataclass(frozen=True)
class SemanticTaskDetail:
    id: int
    classification_run_id: int
    classification_post_id: int
    task_fingerprint: str
    agent_profile: str
    rubric_version: str
    task_contract_version: str
    context_window: int
    input: dict[str, object]
    context: tuple[SemanticContextPost, ...]
    has_result: bool
    result_id: int | None
    created_at: str


@dataclass(frozen=True)
class SemanticTaskScope:
    id: int
    classification_run_id: int
    classification_post_id: int
    task_fingerprint: str
    agent_profile: str
    rubric_version: str
    evidence_references: frozenset[tuple[int, int, int]]
    result_id: int | None
    result_fingerprint: str | None


@dataclass(frozen=True)
class SemanticResultDraft:
    task_id: int
    task_fingerprint: str
    result_fingerprint: str
    work_belonging: WorkBelonging
    work_reason: str
    post_kind: PostKind
    kind_reason: str
    evidence_refs: tuple[dict[str, int], ...]
    confidence: SemanticConfidence | None
    hold_reason: str | None
    actor_label: str
    agent_profile: str
    provider: str | None
    model: str | None
    rubric_version: str


@dataclass(frozen=True)
class SemanticResultReceipt:
    id: int
    task_id: int
    task_fingerprint: str
    result_fingerprint: str
    reused: bool


@dataclass(frozen=True)
class SemanticResult:
    id: int
    task_id: int
    classification_run_id: int
    classification_post_id: int
    task_fingerprint: str
    result_fingerprint: str
    work_belonging: WorkBelonging
    work_reason: str
    post_kind: PostKind
    kind_reason: str
    evidence_refs: tuple[dict[str, int], ...]
    confidence: SemanticConfidence | None
    hold_reason: str | None
    actor_label: str
    agent_profile: str
    provider: str | None
    model: str | None
    rubric_version: str
    created_at: str


SemanticTaskPage = SearchPage[SemanticTaskSummary]
SemanticResultPage = SearchPage[SemanticResult]
