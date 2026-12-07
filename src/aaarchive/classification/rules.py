"""Deterministic I4-A snapshot construction without semantic classification."""

import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, Literal

from aaarchive.classification.models import (
    ActiveMatchDecision,
    ActorStatus,
    ClassificationCandidateDraft,
    ClassificationInput,
    ClassificationListedItemDraft,
    ClassificationObservationDraft,
    ClassificationPlan,
    ClassificationPostDraft,
    ListingStatus,
    MatchCandidateRecord,
    OriginalObservation,
    RunArticleReference,
    WorkBelonging,
)

RULES_VERSION: Final = "i4a-author-classification-3"
ListingResolution = Literal["linked", "held"]


@dataclass(frozen=True)
class _PreparedPost:
    observations: tuple[OriginalObservation, ...]
    selected: OriginalObservation
    actor_status: ActorStatus
    actor_reason: str
    hold_reason: str | None
    conflicts: tuple[str, ...]


def build_classification_plan(value: ClassificationInput) -> ClassificationPlan:
    """明示parse/runとtrip設定から作者・掲載の決定的snapshotを組み立てる。"""
    observations_by_subject: dict[str, list[OriginalObservation]] = defaultdict(list)
    subject_by_observation: dict[int, str] = {}
    for observation in value.observations:
        observation_subject_key = _subject_key(observation.post_id, observation.id)
        observations_by_subject[observation_subject_key].append(observation)
        subject_by_observation[observation.id] = observation_subject_key

    parse_status = {item.id: item.status for item in value.thread_parses}
    article_parse_status = {item.id: item.status for item in value.article_parses}
    article_coverage_complete = value.article_coverage == "complete" and all(
        status == "succeeded" for status in article_parse_status.values()
    )
    identity_aliases = set(value.identity.trip_aliases)
    identity_cap_aliases = value.identity.cap_aliases
    prepared: dict[str, _PreparedPost] = {}
    observation_drafts: dict[str, tuple[ClassificationObservationDraft, ...]] = {}
    for group_key, observations in observations_by_subject.items():
        conflicts = _observation_conflicts(observations)
        selected = max(
            observations,
            key=lambda item: (
                int(parse_status.get(item.parse_id) == "succeeded"),
                int(item.body_state in {"present", "empty"}),
                int(bool(item.trip)),
                int(bool(item.uid)),
                item.parse_id,
                item.id,
            ),
        )
        if conflicts:
            actor_status: ActorStatus = "unknown"
            actor_reason = "conflicting_observations"
            hold_reason: str | None = "conflicting_observations"
            roles = tuple(
                ClassificationObservationDraft(
                    item.id,
                    "selected" if item.id == selected.id else "conflicting",
                    "observation_fields_conflict:" + ",".join(conflicts),
                )
                for item in sorted(observations, key=lambda entry: (entry.parse_id, entry.id))
            )
        else:
            trips = {item.trip for item in observations if item.trip not in (None, "")}
            if len(trips) > 1:
                actor_status = "unknown"
                actor_reason = "conflicting_observations"
                hold_reason = "conflicting_observations"
            elif trips:
                trip = next(iter(trips))
                if trip in identity_aliases:
                    actor_status = "target_author"
                    actor_reason = "exact_trip_alias_match"
                else:
                    actor_status = "other_author"
                    actor_reason = "exact_trip_not_in_identity"
                hold_reason = None
            else:
                exact_cap_match = any(
                    observation.provider == alias.provider
                    and observation.board_key == alias.board_key
                    and observation.name == alias.exact_name
                    for alias in identity_cap_aliases
                    for observation in observations
                )
                if exact_cap_match:
                    actor_status = "target_author"
                    actor_reason = "exact_scoped_cap_alias_match"
                else:
                    actor_status = "unknown"
                    actor_reason = "trip_missing_uid_not_used"
                hold_reason = None
            roles = tuple(
                ClassificationObservationDraft(
                    item.id,
                    "selected" if item.id == selected.id else "alternate",
                    "best_available_observation"
                    if item.id == selected.id
                    else "same_stable_post_observation",
                )
                for item in sorted(observations, key=lambda entry: (entry.parse_id, entry.id))
            )
        observation_drafts[group_key] = roles
        prepared[group_key] = _PreparedPost(
            tuple(observations), selected, actor_status, actor_reason, hold_reason, conflicts
        )

    candidates_by_listed: dict[int, list[MatchCandidateRecord]] = defaultdict(list)
    for candidate in value.candidates:
        candidates_by_listed[candidate.listed_post_id].append(candidate)

    linked_occurrences: dict[str, list[ClassificationListedItemDraft]] = defaultdict(list)
    uncertain_subjects: set[str] = set()
    listed_item_drafts: list[ClassificationListedItemDraft] = []
    held_count = 0

    run_by_article = {item.article_parse_id: item for item in value.match_runs}
    for listed in sorted(
        value.listed_posts, key=lambda item: (item.parse_id, item.ordinal, item.id)
    ):
        selected_run = run_by_article[listed.parse_id]
        candidates = sorted(candidates_by_listed.get(listed.id, []), key=lambda item: item.id)
        resolution, reason, chosen = _resolve_listing(
            candidates,
            subject_by_observation,
            prepared,
        )
        candidate_drafts: list[ClassificationCandidateDraft] = []
        for candidate in candidates:
            candidate_subject_key = (
                subject_by_observation.get(candidate.post_observation_id)
                if candidate.post_observation_id is not None
                else None
            )
            evidence_conflict = _candidate_evidence_conflict(candidate)
            candidate_drafts.append(
                ClassificationCandidateDraft(
                    candidate.id,
                    candidate_subject_key,
                    candidate.original_post_id,
                    candidate.post_observation_id,
                    candidate.mechanical_status,
                    "selected"
                    if resolution == "linked" and chosen is not None and candidate.id == chosen.id
                    else "alternative",
                    None
                    if candidate.active_decision is None
                    else candidate.active_decision.decision,
                    evidence_conflict,
                )
            )
            if resolution == "held" and candidate_subject_key is not None:
                uncertain_subjects.add(candidate_subject_key)

        subject_key: str | None = None
        original_post_id: int | None = None
        original_observation_id: int | None = None
        chosen_candidate_id: int | None = None
        if resolution == "linked" and chosen is not None and chosen.post_observation_id is not None:
            subject_key = subject_by_observation[chosen.post_observation_id]
            original_post_id = chosen.original_post_id
            original_observation_id = chosen.post_observation_id
            chosen_candidate_id = chosen.id

        listed_draft = ClassificationListedItemDraft(
            listed.parse_id,
            listed.id,
            listed.ordinal,
            selected_run.id,
            chosen_candidate_id,
            subject_key if resolution == "linked" else None,
            original_post_id if resolution == "linked" else None,
            original_observation_id if resolution == "linked" else None,
            resolution,
            reason,
            tuple(candidate.id for candidate in candidates),
            {
                "selected_match_run_id": selected_run.id,
                "candidate_count": len(candidates),
                "resolution": resolution,
                "reason_code": reason,
            },
            tuple(candidate_drafts),
        )
        listed_item_drafts.append(listed_draft)
        if resolution == "linked" and subject_key is not None:
            linked_occurrences[subject_key].append(listed_draft)
        else:
            held_count += 1

    post_drafts: list[ClassificationPostDraft] = []
    for post_subject_key in sorted(
        prepared,
        key=lambda key: (
            prepared[key].selected.post_id is None,
            prepared[key].selected.post_id or 0,
            prepared[key].selected.parse_id,
            prepared[key].selected.ordinal,
        ),
    ):
        state = prepared[post_subject_key]
        post_observations = state.observations
        selected = state.selected
        linked_count = len(linked_occurrences.get(post_subject_key, []))
        if linked_count:
            listing_status: ListingStatus = "listed"
            listing_reason = "unique_clean_match"
        elif post_subject_key in uncertain_subjects:
            listing_status = "unknown"
            listing_reason = "listing_candidate_unresolved"
        elif article_coverage_complete:
            listing_status = "not_listed"
            listing_reason = "complete_article_coverage_no_link"
        else:
            listing_status = "unknown"
            listing_reason = (
                "article_parse_incomplete"
                if value.article_coverage == "complete"
                else "article_coverage_incomplete"
            )

        actor_status = state.actor_status
        if actor_status == "target_author" and listing_status == "listed":
            work_belonging: WorkBelonging = "target"
            work_reason = (
                "target_author_exact_cap_and_listed"
                if state.actor_reason == "exact_scoped_cap_alias_match"
                else "target_author_exact_trip_and_listed"
            )
        else:
            work_belonging = "unknown"
            work_reason = "work_membership_not_classified_in_i4a"

        post_id = selected.post_id
        selected_reason = {
            "selected_observation_id": selected.id,
            "source_parse_id": selected.parse_id,
            "source_ordinal": selected.ordinal,
            "observation_ids": sorted(item.id for item in post_observations),
            "observation_conflicts": state.conflicts,
        }
        post_drafts.append(
            ClassificationPostDraft(
                post_subject_key,
                post_id,
                selected.id,
                actor_status,
                "deterministic",
                state.actor_reason,
                listing_status,
                "deterministic",
                listing_reason,
                work_belonging,
                "deterministic",
                work_reason,
                "unknown",
                "default",
                "semantic_post_kind_deferred_to_i4b",
                "pending",
                "default",
                "acceptance_decision_deferred_to_i5",
                state.hold_reason,
                selected_reason,
                observation_drafts[post_subject_key],
            )
        )

    actor_counts = {
        status: sum(post.actor_status == status for post in post_drafts)
        for status in ("target_author", "other_author", "unknown")
    }
    listing_status_counts = {
        status: sum(post.listing_status == status for post in post_drafts)
        for status in ("listed", "not_listed", "unknown")
    }
    unique_listed = len(linked_occurrences)
    linked_total = sum(len(items) for items in linked_occurrences.values())
    conflicting_observation_count = sum(
        post.hold_reason == "conflicting_observations" for post in post_drafts
    )
    summary: dict[str, object] = {
        "original_post_count": len(post_drafts),
        "original_observation_count": len(value.observations),
        "target_author_count": actor_counts["target_author"],
        "other_author_count": actor_counts["other_author"],
        "unknown_author_count": actor_counts["unknown"],
        "listed_original_post_count": unique_listed,
        "not_listed_original_post_count": listing_status_counts["not_listed"],
        "unknown_listing_post_count": listing_status_counts["unknown"],
        "target_author_not_listed_count": sum(
            post.actor_status == "target_author" and post.listing_status == "not_listed"
            for post in post_drafts
        ),
        "listing_occurrence_count": linked_total,
        "duplicate_listing_occurrence_count": linked_total - unique_listed,
        "held_listing_count": held_count,
        "article_parse_count": len(value.article_parses),
        "thread_parse_count": len(value.thread_parses),
        "article_coverage": value.article_coverage,
        "held_conflicting_observation_post_count": conflicting_observation_count,
    }
    partial = (
        value.article_coverage != "complete"
        or any(item.status == "partial" for item in (*value.thread_parses, *value.article_parses))
        or any(item.status != "succeeded" for item in value.match_runs)
        or held_count > 0
        or conflicting_observation_count > 0
    )
    return ClassificationPlan(
        "partial" if partial else "succeeded",
        summary,
        tuple(
            # One run per explicitly selected article parse, in caller order.
            next(
                RunArticleReference(
                    run.article_parse_id,
                    run.id,
                    run.input_fingerprint,
                    _decisions_fingerprint(value.active_decisions, value.candidates, run.id),
                )
                for run in value.match_runs
                if run.article_parse_id == article_parse_id
            )
            for article_parse_id in (item.id for item in value.article_parses)
        ),
        tuple(post_drafts),
        tuple(listed_item_drafts),
    )


def _resolve_listing(
    candidates: list[MatchCandidateRecord],
    subject_by_observation: dict[int, str],
    prepared: dict[str, _PreparedPost],
) -> tuple[ListingResolution, str, MatchCandidateRecord | None]:
    if not candidates:
        return "held", "no_match_candidates", None

    def clean(candidate: MatchCandidateRecord) -> bool:
        observation_id = candidate.post_observation_id
        if (
            candidate.mechanical_status != "matched"
            or observation_id is None
            or candidate.original_post_id is None
            or not candidate.evidence_valid
            or _candidate_evidence_conflict(candidate)
        ):
            return False
        subject_key = subject_by_observation.get(observation_id)
        return subject_key is not None and prepared[subject_key].hold_reason is None

    active_hold = [
        item
        for item in candidates
        if item.active_decision is not None and item.active_decision.decision == "hold"
    ]
    if active_hold:
        return "held", "active_decision_conflict", None

    matched = [item for item in candidates if item.mechanical_status == "matched"]
    remaining = [
        item
        for item in matched
        if item.active_decision is None or item.active_decision.decision != "reject"
    ]
    if len(remaining) > 1:
        return "held", "multiple_matched_candidates", None

    adopted = [
        item
        for item in candidates
        if item.active_decision is not None and item.active_decision.decision == "adopt"
    ]
    if adopted:
        if len(remaining) != 1 or any(item.id != remaining[0].id for item in adopted):
            return "held", "active_decision_conflict", None
        chosen = remaining[0]
        if chosen.original_post_id is None:
            return "held", "stable_post_id_missing", None
        if not clean(chosen):
            return "held", "active_decision_conflict", None
        return "linked", "active_adoption", chosen

    if not remaining:
        if matched:
            return "held", "active_decision_conflict", None
        if any(item.mechanical_status == "ambiguous" for item in candidates):
            return "held", "ambiguous_candidates", None
        if any(item.mechanical_status == "conflict" for item in candidates):
            return "held", "conflicting_candidates", None
        return "held", "unmatched", None

    chosen = remaining[0]
    if chosen.original_post_id is None:
        return "held", "stable_post_id_missing", None
    if not clean(chosen):
        if not chosen.evidence_valid:
            return "held", "evidence_reference_invalid", None
        if _candidate_evidence_conflict(chosen):
            return "held", "evidence_conflict", None
        if chosen.post_observation_id is not None:
            subject_key = subject_by_observation.get(chosen.post_observation_id)
            if subject_key is not None and prepared[subject_key].hold_reason is not None:
                return "held", "conflicting_observations", None
        return "held", "matched_candidate_unresolved", None
    if len(matched) == 1:
        return "linked", "unique_clean_matched_candidate", chosen
    if all(
        item.active_decision is not None and item.active_decision.decision == "reject"
        for item in matched
        if item.id != chosen.id
    ):
        return "linked", "unique_after_recorded_rejections", chosen
    if matched:
        return "held", "matched_candidate_unresolved", None
    if any(item.mechanical_status == "ambiguous" for item in candidates):
        return "held", "ambiguous_candidates", None
    if any(item.mechanical_status == "conflict" for item in candidates):
        return "held", "conflicting_candidates", None
    return "held", "unmatched", None


def _candidate_evidence_conflict(candidate: MatchCandidateRecord) -> bool:
    evidence = candidate.evidence
    conflicts = evidence.get("conflicts", [])
    if isinstance(conflicts, list) and conflicts:
        return True
    rows = evidence.get("observation_evidence", [])
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                item_conflicts = row.get("conflicts", [])
                if isinstance(item_conflicts, list) and item_conflicts:
                    return True
    return False


def _observation_conflicts(
    observations: Iterable[OriginalObservation],
) -> tuple[str, ...]:
    rows = tuple(observations)
    fields = (
        "thread_id",
        "provider",
        "board_key",
        "thread_key",
        "number",
        "trip",
        "name",
        "uid",
        "datetime_raw",
        "body_state",
        "body",
        "deleted",
    )
    conflicts: list[str] = []
    for field in fields:
        values = set()
        for row in rows:
            value = getattr(row, field)
            if value in (None, "", "unknown"):
                continue
            if field == "body" and isinstance(value, str):
                value = unicodedata.normalize(
                    "NFC", value.replace("\r\n", "\n").replace("\r", "\n")
                )
            values.add(value)
        if len(values) > 1:
            conflicts.append(field)
    return tuple(conflicts)


def _subject_key(post_id: int | None, observation_id: int) -> str:
    return f"post:{post_id}" if post_id is not None else f"observation:{observation_id}"


def _decisions_fingerprint(
    decisions: tuple[ActiveMatchDecision, ...],
    candidates: tuple[MatchCandidateRecord, ...],
    match_run_id: int,
) -> str:
    import hashlib
    import json

    candidate_ids = {item.id for item in candidates if item.match_run_id == match_run_id}
    payload = [
        (item.match_candidate_id, item.decision_id, item.decision, item.actor, item.revision)
        for item in decisions
        if item.match_candidate_id in candidate_ids
    ]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()
