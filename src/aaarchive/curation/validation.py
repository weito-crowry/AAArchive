"""Shared validation and serialization helpers for curation operations."""

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from typing import cast

from aaarchive.curation.limits import MAX_EDIT_IDS, MAX_PAGE_ITEMS
from aaarchive.curation.models import CurationRevisionReceipt
from aaarchive.errors import InputValidationError, WorkspaceError


def positive_ids(value: object, label: str, *, allow_empty: bool = False) -> tuple[int, ...]:
    if not isinstance(value, (list, tuple)) or len(value) > MAX_EDIT_IDS:
        raise InputValidationError(f"{label} must be an array of at most {MAX_EDIT_IDS} IDs")
    if not value and not allow_empty:
        raise InputValidationError(f"{label} must not be empty")
    result = tuple(positive_id(item, label) for item in value)
    if len(set(result)) != len(result):
        raise InputValidationError(f"{label} must not contain duplicate IDs")
    return result


def optional_ids(value: object, label: str) -> tuple[int, ...]:
    return () if value is None else positive_ids(value, label, allow_empty=True)


def require_exact_ids(rows: Sequence[sqlite3.Row], ids: Sequence[int], label: str) -> None:
    if {int(row["id"]) for row in rows} != set(ids):
        raise InputValidationError(f"every {label} ID must belong to this curation")


def require_included_post_references(
    connection: sqlite3.Connection,
    run_id: int,
    proposed: Sequence[tuple[int, int | None, int | None, str, str]],
) -> None:
    proposed_by_id = {item[0]: item for item in proposed}
    post_ids = {
        item[1]
        for item in proposed
        if item[1] is not None and item[3] == "included" and item[2] is not None
    }
    if not post_ids:
        return
    current: dict[int, tuple[int | None, int | None, str, str]] = {
        item_id: (post_id, episode_id, acceptance, role)
        for item_id, post_id, episode_id, acceptance, role in proposed
    }
    ordered_post_ids = tuple(sorted(post_ids))
    for start in range(0, len(ordered_post_ids), 400):
        batch = ordered_post_ids[start : start + 400]
        placeholders = ",".join("?" for _ in batch)
        rows = connection.execute(
            "SELECT id, original_post_id, episode_id, acceptance, role FROM curation_items "
            "WHERE curation_run_id=? AND acceptance='included' AND original_post_id IN ("
            + placeholders
            + ")",
            (run_id, *batch),
        ).fetchall()
        for row in rows:
            item_id = int(row["id"])
            if item_id not in proposed_by_id:
                current[item_id] = (
                    optional_int(row["original_post_id"]),
                    optional_int(row["episode_id"]),
                    str(row["acceptance"]),
                    str(row["role"]),
                )
    references = {
        (int(row["source_item_id"]), int(row["target_item_id"]))
        for row in connection.execute(
            "SELECT source_item_id, target_item_id FROM curation_relations "
            "WHERE curation_run_id=? AND relation_type='intro_reference' "
            "AND status='applied' AND target_item_id IS NOT NULL",
            (run_id,),
        )
    }
    included = [
        (item_id, state)
        for item_id, state in current.items()
        if state[0] in post_ids and state[1] is not None and state[2] == "included"
    ]
    for index, (left_id, left) in enumerate(included):
        for right_id, right in included[index + 1 :]:
            if left[0] != right[0] or left[1] == right[1]:
                continue
            valid_reference = ((left_id, right_id) in references and left[3] == "reference") or (
                (right_id, left_id) in references and right[3] == "reference"
            )
            if not valid_reference:
                raise InputValidationError(
                    "cross-episode reuse of a stable post requires an explicit reference"
                )


def positive_id(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise InputValidationError(f"{label} must be a positive integer")
    return value


def positive_or_zero(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise InputValidationError(f"{label} must be a non-negative integer")
    return value


def optional_positive_id(value: object, label: str) -> int | None:
    return None if value is None else positive_id(value, label)


def enum(value: object, allowed: set[str], label: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise InputValidationError(f"{label} has an unsupported value")
    return value


def required_text(value: object, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise InputValidationError(f"{label} must be non-empty and at most {maximum} characters")
    return value.strip()


def required_preserved_text(value: object, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise InputValidationError(f"{label} must be non-empty and at most {maximum} characters")
    return value


def optional_text(value: object, label: str, maximum: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > maximum:
        raise InputValidationError(f"{label} must be at most {maximum} characters")
    cleaned = value.strip()
    return cleaned or None


def validate_page(limit: int, offset: int) -> None:
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_PAGE_ITEMS:
        raise InputValidationError(f"limit must be between 1 and {MAX_PAGE_ITEMS}")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise InputValidationError("offset must be a non-negative integer")


def json_dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def json_object(value: str, label: str) -> dict[str, object]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise WorkspaceError(f"stored {label} is invalid JSON") from error
    if not isinstance(parsed, dict):
        raise WorkspaceError(f"stored {label} is not an object")
    return cast(dict[str, object], parsed)


def json_ints(value: str) -> tuple[int, ...]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise WorkspaceError("stored parse IDs are invalid JSON") from error
    if not isinstance(parsed, list) or any(not isinstance(item, int) for item in parsed):
        raise WorkspaceError("stored parse IDs are invalid")
    return tuple(int(item) for item in parsed)


def revision_receipt(row: sqlite3.Row, *, reused: bool) -> CurationRevisionReceipt:
    return CurationRevisionReceipt(
        int(row["curation_run_id"]),
        int(row["revision"]),
        int(row["base_revision"]),
        str(row["request_fingerprint"]),
        len(json.loads(str(row["operations_json"]))),
        json_object(str(row["summary_json"]), "revision summary"),
        reused,
    )


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def optional_int(value: object) -> int | None:
    return None if value is None else cast(int, value)


def optional_string(value: object) -> str | None:
    return str(value) if value is not None else None


def unique_value(values: set[str]) -> str | None:
    if not values:
        return None
    return next(iter(values)) if len(values) == 1 else "conflict"
