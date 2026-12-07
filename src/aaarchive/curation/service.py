"""Validated I5-A snapshot, episode, and revision operations."""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any, cast

from aaarchive.curation.editor import CurationEditor
from aaarchive.curation.limits import MAX_EDIT_OPERATIONS
from aaarchive.curation.models import (
    ArticleOrder,
    CurationEpisodePage,
    CurationInput,
    CurationItemPage,
    CurationReviewPage,
    CurationRevisionReceipt,
    CurationRun,
    CurationRunPage,
)
from aaarchive.curation.repository import CURATION_RULES_VERSION, CurationRepository
from aaarchive.errors import CurationOperationError, InputValidationError
from aaarchive.limits import MAX_SNAPSHOT_ARTICLE_INPUTS
from aaarchive.workspace import Workspace

MAX_ARTICLE_ORDER = MAX_SNAPSHOT_ARTICLE_INPUTS
MAX_SEMANTIC_RESULT_IDS = 10_000
MAX_PAGE_SIZE = 100
_ORDER_STATES = frozenset({"confirmed", "provisional", "unknown"})
_ORDER_SOURCES = frozenset({"saved_index", "agent", "provisional", "unknown"})
_OPERATION_FIELDS: dict[str, frozenset[str]] = {
    "items_update": frozenset({"type", "item_ids", "acceptance", "role", "section", "reason"}),
    "article_candidates_update": frozenset(
        {"type", "article_parse_id", "acceptance", "role", "section", "reason"}
    ),
    "items_move": frozenset(
        {
            "type",
            "item_ids",
            "episode_id",
            "section",
            "role",
            "acceptance",
            "reason",
            "reference_reason",
        }
    ),
    "items_reorder": frozenset({"type", "episode_id", "section", "item_ids"}),
    "episode_create": frozenset(
        {"type", "title", "episode_order", "order_state", "order_source", "evidence"}
    ),
    "episode_update": frozenset(
        {"type", "episode_id", "title", "episode_order", "order_state", "order_source", "evidence"}
    ),
    "episodes_reorder": frozenset(
        {"type", "episode_ids", "order_state", "order_source", "evidence"}
    ),
    "episode_split": frozenset(
        {
            "type",
            "source_episode_id",
            "item_ids",
            "article_parse_ids",
            "new_title",
            "episode_order",
            "order_state",
            "order_source",
            "evidence",
        }
    ),
    "episode_merge": frozenset({"type", "source_episode_id", "target_episode_id", "reason"}),
    "item_add_unlisted": frozenset(
        {"type", "classification_post_id", "episode_id", "body_sha256", "section", "role"}
    ),
    "item_spans_set": frozenset({"type", "item_id", "body_sha256", "spans"}),
    "relation_add": frozenset(
        {
            "type",
            "source_item_id",
            "target_item_id",
            "target_episode_id",
            "relation_type",
            "status",
            "reason",
            "evidence_observation_ids",
            "target_body_sha256",
            "target_start_cp",
            "target_end_cp",
            "replacement_kind",
            "replacement_text",
        }
    ),
    "relation_status": frozenset({"type", "relation_id", "status"}),
    "relation_update": frozenset(
        {
            "type",
            "relation_id",
            "target_body_sha256",
            "target_start_cp",
            "target_end_cp",
            "replacement_kind",
            "replacement_text",
            "reason",
            "evidence_observation_ids",
        }
    ),
    "author_override": frozenset(
        {
            "type",
            "classification_post_id",
            "actor_status",
            "body_sha256",
            "evidence_observation_ids",
            "reason",
            "actor_label",
        }
    ),
}


class CurationService:
    """Core I5-A operations over immutable I4-A/B and parse evidence."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.repository = CurationRepository(workspace)

    def create(
        self,
        *,
        classification_run_id: int,
        semantic_result_ids: tuple[int, ...],
        article_order: Sequence[Mapping[str, object]],
        actor_label: str = "external-agent",
    ) -> CurationRun:
        run_id = _positive_id(classification_run_id, "classification run")
        results = _validate_ids(semantic_result_ids, "semantic_result_ids", MAX_SEMANTIC_RESULT_IDS)
        order = _article_order(article_order)
        actor = _required_text(actor_label, "actor_label", 120)
        normalized = {
            "article_order": [asdict(item) for item in order],
            "semantic_result_ids": list(results),
            "actor_label": actor,
            "rules_version": CURATION_RULES_VERSION,
        }
        return self.repository.create(
            CurationInput(run_id, results, order, actor, _fingerprint(normalized), normalized)
        )

    def get(self, curation_run_id: int) -> CurationRun:
        run_id = _positive_id(curation_run_id, "curation run")
        result = self.repository.get_run(run_id)
        if result is None:
            raise InputValidationError("curation run was not found in this project")
        return result

    def list(self, *, limit: int = 50, offset: int = 0) -> CurationRunPage:
        _validate_page(limit, offset)
        return self.repository.list_runs(limit=limit, offset=offset)

    def episodes(
        self, curation_run_id: int, *, limit: int = 50, offset: int = 0
    ) -> CurationEpisodePage:
        _validate_page(limit, offset)
        return self.repository.list_episodes(
            _positive_id(curation_run_id, "curation run"), limit=limit, offset=offset
        )

    def episode(
        self, curation_run_id: int, episode_id: int, *, limit: int = 50, offset: int = 0
    ) -> dict[str, object]:
        _validate_page(limit, offset)
        run_id = _positive_id(curation_run_id, "curation run")
        episode = self.repository.get_episode(run_id, _positive_id(episode_id, "episode"))
        if episode is None:
            raise InputValidationError("episode was not found in this curation")
        items = self.repository.list_items(
            run_id, limit=limit, offset=offset, episode_id=episode.id
        )
        return {"episode": asdict(episode), "items": _page_dict(items)}

    def candidates(
        self,
        curation_run_id: int,
        *,
        limit: int = 100,
        offset: int = 0,
        acceptance: str | None = None,
        eligibility: str | None = None,
        actor_status: str | None = None,
        listing_status: str | None = None,
        work_belonging: str | None = None,
        post_kind: str | None = None,
    ) -> CurationItemPage:
        _validate_page(limit, offset)
        if acceptance is not None and acceptance not in {"included", "excluded", "pending"}:
            raise InputValidationError("acceptance must be included, excluded, or pending")
        if eligibility is not None and eligibility not in {"candidate", "held", "unknown"}:
            raise InputValidationError("eligibility must be candidate, held, or unknown")
        allowed = {
            "actor_status": (actor_status, {"target_author", "other_author", "unknown"}),
            "listing_status": (listing_status, {"listed", "not_listed", "unknown"}),
            "work_belonging": (work_belonging, {"target", "other_work", "unrelated", "unknown"}),
            "post_kind": (
                post_kind,
                {
                    "main",
                    "title",
                    "bonus",
                    "correction",
                    "setting",
                    "notice",
                    "chat",
                    "reader",
                    "unknown",
                },
            ),
        }
        for name, (value, values) in allowed.items():
            if value is not None and value not in values:
                raise InputValidationError(f"{name} has an unsupported value")
        return self.repository.list_items(
            _positive_id(curation_run_id, "curation run"),
            limit=limit,
            offset=offset,
            acceptance=acceptance,
            eligibility=eligibility,
            unassigned_only=True,
            actor_status=actor_status,
            listing_status=listing_status,
            work_belonging=work_belonging,
            post_kind=post_kind,
        )

    def progress(self, curation_run_id: int) -> dict[str, object]:
        run = self.get(curation_run_id)
        page = CurationEditor(self.workspace).progress(run.id)
        return {"curation_run": asdict(run), **page}

    def reviews(
        self,
        curation_run_id: int,
        *,
        limit: int = 100,
        offset: int = 0,
        review_kind: str | None = None,
        status: str | None = None,
        relation_type: str | None = None,
        classification_post_id: int | None = None,
    ) -> CurationReviewPage:
        _validate_page(limit, offset)
        if review_kind is not None and review_kind not in {"relation", "author_override"}:
            raise InputValidationError("review_kind must be relation or author_override")
        if status is not None and status not in {
            "pending",
            "applied",
            "rejected",
            "active",
            "superseded",
            "stale",
        }:
            raise InputValidationError("review status is unsupported")
        if relation_type is not None and relation_type not in {
            "correction",
            "supplement",
            "duplicate",
            "intro_reference",
        }:
            raise InputValidationError("relation_type is unsupported")
        class_post_id = (
            None
            if classification_post_id is None
            else _positive_id(classification_post_id, "classification_post_id")
        )
        return self.repository.list_reviews(
            _positive_id(curation_run_id, "curation run"),
            limit=limit,
            offset=offset,
            review_kind=review_kind,
            status=status,
            relation_type=relation_type,
            classification_post_id=class_post_id,
        )

    def apply(
        self,
        *,
        curation_run_id: int,
        expected_revision: int,
        actor_label: str,
        operations: Sequence[Mapping[str, object]],
    ) -> CurationRevisionReceipt:
        run_id = _positive_id(curation_run_id, "curation run")
        base_revision = _nonnegative_id(expected_revision, "expected_revision")
        actor = _required_text(actor_label, "actor_label", 120)
        if not operations or len(operations) > MAX_EDIT_OPERATIONS:
            raise InputValidationError(f"operations requires 1-{MAX_EDIT_OPERATIONS} entries")
        normalized: list[dict[str, object]] = []
        for index, operation in enumerate(operations):
            if not isinstance(operation, Mapping) or not isinstance(operation.get("type"), str):
                operation_type = "unknown"
                raise CurationOperationError(
                    index, operation_type, "operation must be an object with a string type"
                )
            kind = str(operation["type"])
            allowed = _OPERATION_FIELDS.get(kind)
            if allowed is None:
                raise CurationOperationError(index, "unsupported", "unsupported operation type")
            if set(operation) - allowed:
                raise CurationOperationError(index, kind, "operation contains an unknown field")
            normalized.append(dict(operation))
        self.get(run_id)
        request = {
            "curation_run_id": run_id,
            "expected_revision": base_revision,
            "actor_label": actor,
            "operations": normalized,
        }
        return CurationEditor(self.workspace).apply(
            curation_run_id=run_id,
            expected_revision=base_revision,
            request_fingerprint=_fingerprint(request),
            actor_label=actor,
            operations=tuple(normalized),
        )

    def projection(
        self,
        curation_run_id: int,
        *,
        episode_id: int | None = None,
        offset: int = 0,
        limit: int = 50,
        body_item_id: int | None = None,
        body_offset: int = 0,
        body_chars: int = 0,
    ) -> dict[str, object]:
        run_id = _positive_id(curation_run_id, "curation run")
        self.get(run_id)
        selected_episode = None if episode_id is None else _positive_id(episode_id, "episode")
        selected_body_item = (
            None if body_item_id is None else _positive_id(body_item_id, "body item")
        )
        return CurationEditor(self.workspace).projection(
            run_id,
            episode_id=selected_episode,
            offset=offset,
            limit=limit,
            body_item_id=selected_body_item,
            body_offset=body_offset,
            body_chars=body_chars,
        )


def _article_order(values: Sequence[Mapping[str, object]]) -> tuple[ArticleOrder, ...]:
    if not values or len(values) > MAX_ARTICLE_ORDER:
        raise InputValidationError(f"article_order requires 1-{MAX_ARTICLE_ORDER} entries")
    result: list[ArticleOrder] = []
    seen: set[int] = set()
    allowed = {"parse_id", "order_state", "order_source", "evidence", "aggregate_index_entry_id"}
    for value in values:
        if set(value) - allowed:
            raise InputValidationError("article_order contains an unknown field")
        parse_id = _positive_id(value.get("parse_id"), "article parse")
        if parse_id in seen:
            raise InputValidationError("article_order parse IDs must be unique")
        seen.add(parse_id)
        state = value.get("order_state")
        source = value.get("order_source")
        if not isinstance(state, str) or not isinstance(source, str):
            raise InputValidationError("article order state or source is invalid")
        if state not in _ORDER_STATES or source not in _ORDER_SOURCES:
            raise InputValidationError("article order state or source is invalid")
        evidence = _required_text(value.get("evidence"), "article order evidence", 150)
        index_id_raw = value.get("aggregate_index_entry_id")
        index_id = (
            None if index_id_raw is None else _positive_id(index_id_raw, "aggregate index entry")
        )
        if source == "saved_index" and index_id is None:
            raise InputValidationError("saved_index order requires aggregate_index_entry_id")
        result.append(
            ArticleOrder(parse_id, cast(Any, state), cast(Any, source), evidence, index_id)
        )
    return tuple(result)


def _positive_id(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise InputValidationError(f"{label} must be a positive integer")
    return value


def _nonnegative_id(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise InputValidationError(f"{label} must be a non-negative integer")
    return value


def _validate_ids(values: tuple[int, ...], name: str, maximum: int) -> tuple[int, ...]:
    if len(values) > maximum:
        raise InputValidationError(f"{name} accepts at most {maximum} IDs")
    if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in values):
        raise InputValidationError(f"{name} must contain positive integer IDs")
    if len(set(values)) != len(values):
        raise InputValidationError(f"{name} must not contain duplicate IDs")
    return tuple(sorted(values))


def _required_text(value: object, name: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise InputValidationError(f"{name} must be non-empty and at most {maximum} characters")
    return value.strip()


def _validate_page(limit: int, offset: int) -> None:
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_PAGE_SIZE:
        raise InputValidationError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise InputValidationError("offset must be a non-negative integer")


def _fingerprint(value: object) -> str:
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _page_dict(page: CurationItemPage) -> dict[str, object]:
    return asdict(page)
