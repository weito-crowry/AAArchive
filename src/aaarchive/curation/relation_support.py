"""Shared source and evidence checks for correction relations and curation edits."""

import sqlite3
from typing import cast

from aaarchive.curation.limits import MAX_RELATION_EVIDENCE
from aaarchive.curation.validation import (
    json_ints,
    optional_int,
    optional_string,
    positive_id,
    sha256_text,
)
from aaarchive.errors import InputValidationError


def item_row(connection: sqlite3.Connection, curation_run_id: int, item_id: int) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM curation_items WHERE id=? AND curation_run_id=?",
        (item_id, curation_run_id),
    ).fetchone()
    if row is None:
        raise InputValidationError("curation item was not found in this curation")
    return cast(sqlite3.Row, row)


def item_body(connection: sqlite3.Connection, item: sqlite3.Row) -> str:
    observation_id = optional_int(item["post_observation_id"])
    post_id = optional_int(item["original_post_id"])
    if observation_id is None or post_id is None:
        raise InputValidationError("curation item has no stable original observation")
    row = connection.execute(
        "SELECT body, body_state FROM post_observations WHERE id=? AND post_id=?",
        (observation_id, post_id),
    ).fetchone()
    if row is None or str(row["body_state"]) not in {"present", "empty"}:
        raise InputValidationError("curation item source body is missing or unavailable")
    body = str(row["body"])
    expected = optional_string(item["source_body_sha256"])
    if expected is not None and expected != sha256_text(body):
        raise InputValidationError("curation item source body changed since it was referenced")
    return body


def require_span_coverage(
    connection: sqlite3.Connection, item_id: int | None, start: int, end: int
) -> None:
    if item_id is None:
        raise InputValidationError("correction target item is missing")
    rows = connection.execute(
        "SELECT start_cp, end_cp FROM curation_item_spans "
        "WHERE curation_item_id=? ORDER BY ordinal",
        (item_id,),
    ).fetchall()
    if rows and not any(
        int(row["start_cp"]) <= start and end <= int(row["end_cp"]) for row in rows
    ):
        raise InputValidationError("correction target span is outside the selected text spans")


def ensure_no_correction_overlap(
    connection: sqlite3.Connection,
    curation_run_id: int,
    target_item_id: int,
    start: int,
    end: int,
    *,
    except_relation_id: int | None = None,
) -> None:
    rows = connection.execute(
        """SELECT id, target_start_cp, target_end_cp FROM curation_relations
           WHERE curation_run_id=? AND target_item_id=? AND relation_type='correction'
             AND status='applied'""",
        (curation_run_id, target_item_id),
    ).fetchall()
    for row in rows:
        if int(row["id"]) == except_relation_id:
            continue
        if int(row["target_start_cp"]) < end and int(row["target_end_cp"]) > start:
            raise InputValidationError("applied corrections overlap or conflict on the target span")


def verify_relation_evidence(
    connection: sqlite3.Connection,
    curation_run_id: int,
    value: object,
    *,
    nonempty: bool = False,
) -> tuple[int, ...]:
    if value is None:
        ids: tuple[int, ...] = ()
    else:
        if not isinstance(value, (list, tuple)) or len(value) > MAX_RELATION_EVIDENCE:
            raise InputValidationError(
                f"evidence_observation_ids must be an array of at most {MAX_RELATION_EVIDENCE} IDs"
            )
        ids = tuple(dict.fromkeys(positive_id(item, "evidence_observation_ids") for item in value))
    if nonempty and not ids:
        raise InputValidationError("evidence_observation_ids must not be empty")
    run = connection.execute(
        """SELECT original_thread_parse_ids_json FROM classification_runs cr
           JOIN curation_runs c ON c.classification_run_id=cr.id WHERE c.id=?""",
        (curation_run_id,),
    ).fetchone()
    if run is None:
        raise InputValidationError("curation classification run was not found")
    parse_ids = set(json_ints(str(run["original_thread_parse_ids_json"])))
    for start in range(0, len(ids), 500):
        batch = ids[start : start + 500]
        placeholders = ",".join("?" for _ in batch)
        rows = connection.execute(
            "SELECT id, parse_id FROM post_observations WHERE id IN (" + placeholders + ")",
            batch,
        ).fetchall()
        if any(int(row["parse_id"]) not in parse_ids for row in rows) or len(rows) != len(batch):
            raise InputValidationError(
                "evidence observation must belong to this run's original thread parses"
            )
    return ids
