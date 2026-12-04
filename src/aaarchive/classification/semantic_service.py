"""I4-B task preparation, strict result validation, and reuse rules."""

import hashlib
import json
import re
from collections.abc import Mapping
from typing import cast

from aaarchive.classification.models import PostKind, WorkBelonging
from aaarchive.classification.semantic_models import (
    SemanticConfidence,
    SemanticResultDraft,
    SemanticResultPage,
    SemanticResultReceipt,
    SemanticTaskDetail,
    SemanticTaskDraft,
    SemanticTaskPage,
    SemanticTaskReceipt,
    SemanticTaskScope,
    SemanticTaskSource,
)
from aaarchive.classification.semantic_repository import SemanticRepository
from aaarchive.classification.semantic_rubric import (
    DEFAULT_AGENT_PROFILE,
    RUBRIC_VERSION,
    SEMANTIC_RUBRIC,
    TASK_CONTRACT_VERSION,
)
from aaarchive.errors import InputValidationError
from aaarchive.workspace import Workspace

MAX_TASK_POST_IDS = 20
MAX_RESULT_SUBMISSIONS = 20
MAX_TASK_GET_IDS = 10
MAX_PAGE_SIZE = 50
MAX_CONTEXT_WINDOW = 5
MAX_TASK_INLINE_BODY_CHARS = 1_000
MAX_TEXT_CHARS = 1_000
_ACTORS = frozenset({"target_author", "other_author", "unknown"})
_LISTING = frozenset({"listed", "not_listed", "unknown"})
_WORK = frozenset({"target", "other_work", "unrelated", "unknown"})
_KINDS = frozenset(
    {"main", "title", "bonus", "correction", "setting", "notice", "chat", "reader", "unknown"}
)
_CONFIDENCE = frozenset({"high", "medium", "low"})
_FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")
_RESULT_REQUIRED_FIELDS = frozenset(
    {
        "task_id",
        "task_fingerprint",
        "work_belonging",
        "work_reason",
        "post_kind",
        "kind_reason",
        "evidence_refs",
        "actor_label",
        "agent_profile",
    }
)
_RESULT_OPTIONAL_FIELDS = frozenset({"confidence", "hold_reason", "provider", "model"})
_EVIDENCE_REF_FIELDS = frozenset({"parse_id", "ordinal", "post_observation_id"})


class SemanticClassificationService:
    """Core I4-B operations over an immutable I4-A run."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.repository = SemanticRepository(workspace)

    def create_tasks(
        self,
        *,
        classification_run_id: int,
        classification_post_ids: tuple[int, ...],
        context_window: int = 2,
        agent_profile: str = DEFAULT_AGENT_PROFILE,
    ) -> tuple[SemanticTaskReceipt, ...]:
        run_id = _positive_id(classification_run_id, "classification run")
        _validate_id_set(classification_post_ids, "classification post", MAX_TASK_POST_IDS)
        if (
            not isinstance(context_window, int)
            or isinstance(context_window, bool)
            or not 0 <= context_window <= MAX_CONTEXT_WINDOW
        ):
            raise InputValidationError("context_window must be between 0 and 5")
        profile = _required_text(agent_profile, "agent_profile", 120)
        sources = self.repository.prepare_tasks(
            classification_run_id=run_id,
            classification_post_ids=classification_post_ids,
            context_window=context_window,
            agent_profile=profile,
            rubric_version=RUBRIC_VERSION,
            task_contract_version=TASK_CONTRACT_VERSION,
            rubric=SEMANTIC_RUBRIC,
        )
        drafts = tuple(_draft_from_source(source) for source in sources)
        return self.repository.save_tasks(drafts)

    def list_tasks(
        self,
        classification_run_id: int,
        *,
        limit: int = 50,
        offset: int = 0,
        actor_status: str | None = None,
        listing_status: str | None = None,
        work_belonging: str | None = None,
        post_kind: str | None = None,
        result_status: str | None = None,
    ) -> SemanticTaskPage:
        run_id = _positive_id(classification_run_id, "classification run")
        _validate_page(limit, offset)
        _validate_filter(actor_status, _ACTORS, "actor_status")
        _validate_filter(listing_status, _LISTING, "listing_status")
        _validate_filter(work_belonging, _WORK, "work_belonging")
        _validate_filter(post_kind, _KINDS, "post_kind")
        _validate_filter(result_status, frozenset({"pending", "submitted"}), "result_status")
        return self.repository.list_tasks(
            run_id,
            limit=limit,
            offset=offset,
            actor_status=actor_status,
            listing_status=listing_status,
            work_belonging=work_belonging,
            post_kind=post_kind,
            result_status=result_status,
        )

    def get_tasks(
        self,
        classification_run_id: int,
        task_ids: tuple[int, ...],
        *,
        body_offset: int = 0,
        body_chars: int | None = None,
    ) -> tuple[SemanticTaskDetail, ...]:
        run_id = _positive_id(classification_run_id, "classification run")
        _validate_id_set(task_ids, "semantic task", MAX_TASK_GET_IDS)
        if not isinstance(body_offset, int) or isinstance(body_offset, bool) or body_offset < 0:
            raise InputValidationError("body_offset must be a non-negative integer")
        if body_chars is not None and (
            not isinstance(body_chars, int)
            or isinstance(body_chars, bool)
            or not 0 <= body_chars <= MAX_TASK_INLINE_BODY_CHARS
        ):
            raise InputValidationError(
                f"body_chars must be between 0 and {MAX_TASK_INLINE_BODY_CHARS}"
            )
        return self.repository.get_tasks(
            run_id,
            task_ids,
            body_offset=body_offset,
            body_chars=body_chars,
        )

    def submit_results(
        self,
        *,
        classification_run_id: int,
        results: tuple[Mapping[str, object], ...],
    ) -> tuple[SemanticResultReceipt, ...]:
        run_id = _positive_id(classification_run_id, "classification run")
        if not results or len(results) > MAX_RESULT_SUBMISSIONS:
            raise InputValidationError(
                f"semantic result batch requires 1-{MAX_RESULT_SUBMISSIONS} results"
            )
        task_ids = tuple(_submission_task_id(item) for item in results)
        if len(set(task_ids)) != len(task_ids):
            raise InputValidationError("semantic result task IDs must be unique")
        scopes = self.repository.get_task_scopes(run_id, task_ids)
        scope_by_id = {scope.id: scope for scope in scopes}
        drafts = tuple(
            _normalize_result(submission, scope_by_id[task_id])
            for submission, task_id in zip(results, task_ids, strict=True)
        )
        return self.repository.save_results(run_id, drafts)

    def list_results(
        self,
        classification_run_id: int,
        *,
        task_id: int | None = None,
        result_id: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> SemanticResultPage:
        run_id = _positive_id(classification_run_id, "classification run")
        if task_id is not None:
            task_id = _positive_id(task_id, "semantic task")
        if result_id is not None:
            result_id = _positive_id(result_id, "semantic result")
        _validate_page(limit, offset)
        return self.repository.list_results(
            run_id,
            task_id=task_id,
            result_id=result_id,
            limit=limit,
            offset=offset,
        )


def _draft_from_source(source: SemanticTaskSource) -> SemanticTaskDraft:
    fingerprint = _sha256_json(source.input)
    return SemanticTaskDraft(
        source.classification_run_id,
        source.classification_post_id,
        fingerprint,
        source.agent_profile,
        source.rubric_version,
        source.task_contract_version,
        source.context_window,
        source.input,
        source.context,
    )


def _normalize_result(
    submission: Mapping[str, object], scope: SemanticTaskScope
) -> SemanticResultDraft:
    if any(not isinstance(field, str) for field in submission):
        raise InputValidationError("semantic result field names must be strings")
    fields = set(submission)
    unknown = fields - _RESULT_REQUIRED_FIELDS - _RESULT_OPTIONAL_FIELDS
    if unknown:
        raise InputValidationError(f"unsupported result field: {sorted(unknown)[0]}")
    missing = _RESULT_REQUIRED_FIELDS - fields
    if missing:
        raise InputValidationError(f"missing result field: {sorted(missing)[0]}")
    task_id = _positive_id(submission["task_id"], "semantic task")
    task_fingerprint = submission["task_fingerprint"]
    if (
        not isinstance(task_fingerprint, str)
        or not _FINGERPRINT.fullmatch(task_fingerprint)
        or task_fingerprint != scope.task_fingerprint
    ):
        raise InputValidationError("semantic result task fingerprint does not match")
    work_value = submission["work_belonging"]
    if not isinstance(work_value, str) or work_value not in _WORK:
        raise InputValidationError(f"unsupported work_belonging: {work_value}")
    kind_value = submission["post_kind"]
    if not isinstance(kind_value, str) or kind_value not in _KINDS:
        raise InputValidationError(f"unsupported post_kind: {kind_value}")
    work_reason = _required_text(submission["work_reason"], "work_reason", MAX_TEXT_CHARS)
    kind_reason = _required_text(submission["kind_reason"], "kind_reason", MAX_TEXT_CHARS)
    actor_label = _required_text(submission["actor_label"], "actor_label", 120)
    agent_profile = _required_text(submission["agent_profile"], "agent_profile", 120)
    if agent_profile != scope.agent_profile:
        raise InputValidationError("agent_profile does not match the task")
    evidence_refs = _normalize_evidence_refs(submission["evidence_refs"], scope)
    confidence_value = submission.get("confidence")
    if confidence_value is not None and (
        not isinstance(confidence_value, str) or confidence_value not in _CONFIDENCE
    ):
        raise InputValidationError("unsupported confidence; use high, medium, low, or omit it")
    confidence = cast(SemanticConfidence | None, confidence_value)
    hold_reason = _optional_text(submission.get("hold_reason"), "hold_reason", MAX_TEXT_CHARS)
    provider = _optional_text(submission.get("provider"), "provider", 120)
    model = _optional_text(submission.get("model"), "model", 120)
    payload: dict[str, object] = {
        "task_fingerprint": task_fingerprint,
        "rubric_version": scope.rubric_version,
        "work_belonging": work_value,
        "work_reason": work_reason,
        "post_kind": kind_value,
        "kind_reason": kind_reason,
        "evidence_refs": evidence_refs,
        "confidence": confidence,
        "hold_reason": hold_reason,
        "actor_label": actor_label,
        "agent_profile": agent_profile,
        "provider": provider,
        "model": model,
    }
    return SemanticResultDraft(
        task_id,
        task_fingerprint,
        _sha256_json(payload),
        cast(WorkBelonging, work_value),
        work_reason,
        cast(PostKind, kind_value),
        kind_reason,
        tuple(evidence_refs),
        confidence,
        hold_reason,
        actor_label,
        agent_profile,
        provider,
        model,
        scope.rubric_version,
    )


def _normalize_evidence_refs(value: object, scope: SemanticTaskScope) -> list[dict[str, int]]:
    if not isinstance(value, list) or not value or len(value) > 20:
        raise InputValidationError("evidence_refs requires 1-20 task context references")
    normalized: list[dict[str, int]] = []
    seen: set[tuple[int, int, int]] = set()
    for item in value:
        if not isinstance(item, Mapping):
            raise InputValidationError("evidence reference must be an object")
        if set(item) != _EVIDENCE_REF_FIELDS:
            raise InputValidationError(
                "evidence reference requires only parse_id, ordinal, and post_observation_id"
            )
        reference = (
            _positive_id(item["parse_id"], "evidence parse"),
            _positive_id(item["ordinal"], "evidence ordinal"),
            _positive_id(item["post_observation_id"], "evidence observation"),
        )
        if reference not in scope.evidence_references:
            raise InputValidationError("evidence reference is outside the semantic task context")
        if reference in seen:
            raise InputValidationError("evidence references must be unique")
        seen.add(reference)
        normalized.append(
            {
                "parse_id": reference[0],
                "ordinal": reference[1],
                "post_observation_id": reference[2],
            }
        )
    return normalized


def _submission_task_id(submission: Mapping[str, object]) -> int:
    if "task_id" not in submission:
        raise InputValidationError("missing result field: task_id")
    return _positive_id(submission["task_id"], "semantic task")


def _required_text(value: object, name: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise InputValidationError(f"{name} must be text")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > maximum:
        raise InputValidationError(f"{name} must contain 1-{maximum} characters")
    return cleaned


def _optional_text(value: object, name: str, maximum: int) -> str | None:
    if value is None:
        return None
    return _required_text(value, name, maximum)


def _validate_id_set(values: tuple[int, ...], label: str, maximum: int) -> None:
    if not values or len(values) > maximum:
        raise InputValidationError(f"{label} IDs require 1-{maximum} unique values")
    if any(not isinstance(value, int) or isinstance(value, bool) or value < 1 for value in values):
        raise InputValidationError(f"{label} IDs must be positive integers")
    if len(set(values)) != len(values):
        raise InputValidationError(f"{label} IDs must be unique")


def _validate_page(limit: int, offset: int) -> None:
    if (
        not isinstance(limit, int)
        or isinstance(limit, bool)
        or not 1 <= limit <= MAX_PAGE_SIZE
        or not isinstance(offset, int)
        or isinstance(offset, bool)
        or offset < 0
    ):
        raise InputValidationError(f"page must use limit 1-{MAX_PAGE_SIZE} and non-negative offset")


def _validate_filter(value: str | None, allowed: frozenset[str], name: str) -> None:
    if value is not None and (not isinstance(value, str) or value not in allowed):
        raise InputValidationError(f"unsupported {name}: {value}")


def _positive_id(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise InputValidationError(f"{label} ID must be a positive integer")
    return value


def _sha256_json(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
