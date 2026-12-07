"""Public I4-A author identity and deterministic classification operations."""

import hashlib
import json
from typing import cast

from aaarchive.classification.models import (
    ArticleCoverage,
    AuthorCapAlias,
    AuthorIdentity,
    ClassificationInput,
    ClassificationPost,
    ClassificationPostDetail,
    ClassificationRun,
    ClassificationRunSummary,
    MatchCandidateRecord,
)
from aaarchive.classification.repository import ClassificationRepository
from aaarchive.classification.rules import RULES_VERSION, build_classification_plan
from aaarchive.discovery.models import SearchPage
from aaarchive.errors import InputValidationError
from aaarchive.limits import (
    MAX_AUTHOR_IDENTITY_ALIASES,
    MAX_SNAPSHOT_ARTICLE_INPUTS,
    MAX_THREAD_PARSE_INPUTS,
)
from aaarchive.workspace import Workspace

_MAX_IDENTITY_ALIASES = MAX_AUTHOR_IDENTITY_ALIASES
_MAX_THREAD_PARSE_IDS = MAX_THREAD_PARSE_INPUTS
_MAX_ARTICLE_PARSE_IDS = MAX_SNAPSHOT_ARTICLE_INPUTS
_MAX_PAGE_SIZE = 200
_ACTORS = frozenset({"target_author", "other_author", "unknown"})
_LISTING = frozenset({"listed", "not_listed", "unknown"})
_WORK = frozenset({"target", "other_work", "unrelated", "unknown"})
_KINDS = frozenset(
    {"main", "title", "bonus", "correction", "setting", "notice", "chat", "reader", "unknown"}
)
_ACCEPTANCE = frozenset({"included", "excluded", "pending"})


class ClassificationService:
    """Validates operation bounds and connects pure rules to immutable SQLite snapshots."""

    def __init__(self, workspace: Workspace) -> None:
        self.repository = ClassificationRepository(workspace)

    def create_author_identity(
        self,
        *,
        label: str,
        trip_aliases: tuple[str, ...],
        configured_by: str,
        evidence: str,
        cap_aliases: tuple[AuthorCapAlias, ...] = (),
    ) -> AuthorIdentity:
        cleaned_label = label.strip()
        cleaned_evidence = evidence.strip()
        if not cleaned_label:
            raise InputValidationError("author identity label must not be empty")
        if not cleaned_evidence:
            raise InputValidationError("author identity evidence must not be empty")
        if configured_by not in {"user", "agent"}:
            raise InputValidationError("configured_by must be user or agent")
        if not trip_aliases and not cap_aliases:
            raise InputValidationError("author identity requires at least one trip or cap alias")
        if len(trip_aliases) + len(cap_aliases) > _MAX_IDENTITY_ALIASES:
            raise InputValidationError(
                f"author identity supports at most {_MAX_IDENTITY_ALIASES} total aliases"
            )
        if any(not isinstance(alias, str) or not alias for alias in trip_aliases):
            raise InputValidationError("trip aliases must be non-empty exact strings")
        if len(set(trip_aliases)) != len(trip_aliases):
            raise InputValidationError("trip aliases must be unique")
        cap_keys: set[tuple[str, str, str]] = set()
        for alias in cap_aliases:
            if not isinstance(alias, AuthorCapAlias):
                raise InputValidationError("cap aliases must use AuthorCapAlias values")
            if alias.provider != "shitaraba":
                raise InputValidationError("cap alias provider must be shitaraba")
            if not alias.board_key or alias.board_key.strip() != alias.board_key:
                raise InputValidationError("cap alias board scope must be an exact non-empty key")
            if (
                not alias.exact_name
                or alias.exact_name.strip() != alias.exact_name
                or not alias.exact_name.endswith("★")
            ):
                raise InputValidationError(
                    "cap alias must use an exact formal cap name ending in ★"
                )
            if not isinstance(alias.evidence, str) or not alias.evidence.strip():
                raise InputValidationError("cap alias evidence must not be empty")
            cap_key = (alias.provider, alias.board_key, alias.exact_name)
            if cap_key in cap_keys:
                raise InputValidationError(
                    "cap aliases must be unique by provider, board, and name"
                )
            cap_keys.add(cap_key)
        return self.repository.create_author_identity(
            label=cleaned_label,
            trip_aliases=trip_aliases,
            configured_by=configured_by,
            evidence=cleaned_evidence,
            cap_aliases=cap_aliases,
        )

    def list_author_identities(
        self, *, limit: int = 20, offset: int = 0
    ) -> SearchPage[AuthorIdentity]:
        _validate_page(limit, offset)
        return self.repository.list_author_identities(limit=limit, offset=offset)

    def create_run(
        self,
        *,
        author_identity_id: int,
        thread_parse_ids: tuple[int, ...],
        article_parse_ids: tuple[int, ...],
        selected_match_run_ids: tuple[int, ...],
        article_coverage: str = "unknown",
    ) -> ClassificationRun:
        _validate_id_set(thread_parse_ids, "thread parse", _MAX_THREAD_PARSE_IDS)
        _validate_id_set(article_parse_ids, "article parse", _MAX_ARTICLE_PARSE_IDS)
        _validate_id_set(selected_match_run_ids, "match run", _MAX_ARTICLE_PARSE_IDS)
        if len(article_parse_ids) != len(selected_match_run_ids):
            raise InputValidationError("each article parse requires exactly one selected match run")
        if article_coverage not in {"complete", "partial", "unknown"}:
            raise InputValidationError("article_coverage must be complete, partial, or unknown")
        value = self.repository.load_input(
            author_identity_id=author_identity_id,
            thread_parse_ids=thread_parse_ids,
            article_parse_ids=article_parse_ids,
            selected_match_run_ids=selected_match_run_ids,
            article_coverage=cast(ArticleCoverage, article_coverage),
        )
        input_fingerprint, decisions_fingerprint = _fingerprints(value)
        plan = build_classification_plan(value)
        return self.repository.save_run(
            value=value,
            plan=plan,
            input_fingerprint=input_fingerprint,
            active_decisions_fingerprint=decisions_fingerprint,
            rules_version=RULES_VERSION,
        )

    def get_run(self, run_id: int) -> ClassificationRun:
        run = self.repository.get_run(_positive_id(run_id, "classification run"))
        if run is None:
            raise InputValidationError("classification run was not found in this project")
        return run

    def list_runs(
        self, *, limit: int = 20, offset: int = 0
    ) -> SearchPage[ClassificationRunSummary]:
        _validate_page(limit, offset)
        return self.repository.list_runs(limit=limit, offset=offset)

    def list_posts(
        self,
        run_id: int,
        *,
        limit: int = 50,
        offset: int = 0,
        actor_status: str | None = None,
        listing_status: str | None = None,
        work_belonging: str | None = None,
        post_kind: str | None = None,
        acceptance: str | None = None,
    ) -> SearchPage[ClassificationPost]:
        _validate_page(limit, offset)
        _validate_filter(actor_status, _ACTORS, "actor_status")
        _validate_filter(listing_status, _LISTING, "listing_status")
        _validate_filter(work_belonging, _WORK, "work_belonging")
        _validate_filter(post_kind, _KINDS, "post_kind")
        _validate_filter(acceptance, _ACCEPTANCE, "acceptance")
        return self.repository.list_posts(
            _positive_id(run_id, "classification run"),
            limit=limit,
            offset=offset,
            actor_status=actor_status,
            listing_status=listing_status,
            work_belonging=work_belonging,
            post_kind=post_kind,
            acceptance=acceptance,
        )

    def get_post(
        self,
        run_id: int,
        classification_post_id: int,
        *,
        listing_limit: int = 20,
        listing_offset: int = 0,
        observation_limit: int = 20,
        observation_offset: int = 0,
    ) -> ClassificationPostDetail:
        _validate_page(listing_limit, listing_offset)
        _validate_page(observation_limit, observation_offset)
        detail = self.repository.get_post(
            _positive_id(run_id, "classification run"),
            _positive_id(classification_post_id, "classification post"),
            listing_limit=listing_limit,
            listing_offset=listing_offset,
            observation_limit=observation_limit,
            observation_offset=observation_offset,
        )
        if detail is None:
            raise InputValidationError("classification post was not found in this run")
        return detail


def _fingerprints(value: ClassificationInput) -> tuple[str, str]:
    candidates_by_run: dict[int, list[MatchCandidateRecord]] = {}
    for candidate in value.candidates:
        candidates_by_run.setdefault(candidate.match_run_id, []).append(candidate)
    decisions_by_candidate = {item.match_candidate_id: item for item in value.active_decisions}
    match_payload: list[dict[str, object]] = []
    all_decisions: list[tuple[int, int, str, str, int]] = []
    for run in value.match_runs:
        run_candidates = sorted(candidates_by_run.get(run.id, []), key=lambda item: item.id)
        candidate_payload: list[dict[str, object]] = []
        for candidate in run_candidates:
            decision = decisions_by_candidate.get(candidate.id)
            candidate_payload.append(
                {
                    "id": candidate.id,
                    "listed_post_id": candidate.listed_post_id,
                    "post_observation_id": candidate.post_observation_id,
                    "mechanical_status": candidate.mechanical_status,
                    "evidence": candidate.evidence,
                    "evidence_valid": candidate.evidence_valid,
                    "active_decision": None
                    if decision is None
                    else {
                        "decision_id": decision.decision_id,
                        "decision": decision.decision,
                        "actor": decision.actor,
                        "revision": decision.revision,
                    },
                }
            )
            if decision is not None:
                decision_tuple = (
                    decision.match_candidate_id,
                    decision.decision_id,
                    decision.decision,
                    decision.actor,
                    decision.revision,
                )
                all_decisions.append(decision_tuple)
        match_payload.append(
            {
                "id": run.id,
                "article_parse_id": run.article_parse_id,
                "candidate_parse_ids": run.candidate_parse_ids,
                "rules_revision": run.rules_revision,
                "input_fingerprint": run.input_fingerprint,
                "status": run.status,
                "candidates": candidate_payload,
            }
        )
    payload = {
        "rules_version": RULES_VERSION,
        "project_id": value.project_id,
        "author_identity_id": value.identity.id,
        "identity_fingerprint": value.identity.config_fingerprint,
        "article_coverage": value.article_coverage,
        "thread_parses": [
            (item.id, item.page_kind, item.status, item.input_fingerprint)
            for item in value.thread_parses
        ],
        "article_parses": [
            (item.id, item.page_kind, item.status, item.input_fingerprint)
            for item in value.article_parses
        ],
        "match_runs": match_payload,
    }
    return _sha256_json(payload), _sha256_json(sorted(all_decisions))


def _validate_id_set(values: tuple[int, ...], label: str, maximum: int) -> None:
    if not values or len(values) > maximum:
        raise InputValidationError(f"{label} IDs require 1-{maximum} unique values")
    if any(not isinstance(value, int) or value < 1 for value in values):
        raise InputValidationError(f"{label} IDs must be positive integers")
    if len(set(values)) != len(values):
        raise InputValidationError(f"{label} IDs must be unique")


def _validate_page(limit: int, offset: int) -> None:
    if not 1 <= limit <= _MAX_PAGE_SIZE or offset < 0:
        raise InputValidationError(
            f"page must use limit 1-{_MAX_PAGE_SIZE} and non-negative offset"
        )


def _validate_filter(value: str | None, allowed: frozenset[str], name: str) -> None:
    if value is not None and value not in allowed:
        raise InputValidationError(f"unsupported {name}: {value}")


def _positive_id(value: int, label: str) -> int:
    if not isinstance(value, int) or value < 1:
        raise InputValidationError(f"{label} ID must be a positive integer")
    return value


def _sha256_json(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
