"""Pending correction completion within a revisioned curation batch."""

import sqlite3
from collections.abc import Mapping

from aaarchive.curation.limits import MAX_BODY_CHARS, MAX_RELATION_EVIDENCE
from aaarchive.curation.relation_support import (
    ensure_no_correction_overlap,
    item_body,
    item_row,
    require_span_coverage,
    verify_relation_evidence,
)
from aaarchive.curation.validation import (
    enum,
    json_dumps,
    json_object,
    optional_int,
    optional_string,
    positive_id,
    positive_ids,
    positive_or_zero,
    required_preserved_text,
    required_text,
    sha256_text,
)
from aaarchive.errors import InputValidationError


def update_pending_correction(
    connection: sqlite3.Connection,
    curation_run_id: int,
    revision: int,
    operation: Mapping[str, object],
) -> None:
    relation_id = positive_id(operation.get("relation_id"), "relation_id")
    relation = connection.execute(
        "SELECT * FROM curation_relations WHERE id=? AND curation_run_id=?",
        (relation_id, curation_run_id),
    ).fetchone()
    if relation is None:
        raise InputValidationError("relation was not found in this curation")
    if str(relation["status"]) != "pending":
        raise InputValidationError("only a pending correction relation can be completed")
    if str(relation["relation_type"]) != "correction":
        raise InputValidationError("relation_update only completes correction relations")

    target_id = optional_int(relation["target_item_id"])
    if target_id is None:
        raise InputValidationError("correction update requires a target item")
    source_id = int(relation["source_item_id"])
    target = item_row(connection, curation_run_id, target_id)
    source = item_row(connection, curation_run_id, source_id)
    target_body = item_body(connection, target)
    target_digest = required_text(operation.get("target_body_sha256"), "target_body_sha256", 64)
    if target_digest != sha256_text(target_body):
        raise InputValidationError("correction target digest is stale")
    start = positive_or_zero(operation.get("target_start_cp"), "target_start_cp")
    end = positive_id(operation.get("target_end_cp"), "target_end_cp")
    if end > len(target_body) or start >= end:
        raise InputValidationError("correction target span is outside the source body")
    require_span_coverage(connection, target_id, start, end)
    ensure_no_correction_overlap(
        connection,
        curation_run_id,
        target_id,
        start,
        end,
        except_relation_id=relation_id,
    )

    replacement_kind = enum(
        operation.get("replacement_kind"), {"source_body", "literal"}, "replacement_kind"
    )
    if replacement_kind == "literal":
        replacement_text: str | None = required_preserved_text(
            operation.get("replacement_text"), "replacement_text", MAX_BODY_CHARS
        )
        source_digest = optional_string(relation["source_body_sha256"])
    else:
        if operation.get("replacement_text") is not None:
            raise InputValidationError("source_body replacement must not include replacement_text")
        if source["post_observation_id"] is None:
            raise InputValidationError("source_body correction requires a source observation")
        replacement_text = None
        source_digest = sha256_text(item_body(connection, source))

    added_evidence = verify_relation_evidence(
        connection,
        curation_run_id,
        operation.get("evidence_observation_ids"),
        nonempty=True,
    )
    stored_evidence = json_object(str(relation["evidence_json"]), "relation evidence")
    stored_ids = positive_ids(
        stored_evidence.get("observation_ids", []), "stored evidence IDs", allow_empty=True
    )
    all_evidence = tuple(dict.fromkeys((*stored_ids, *added_evidence)))
    if len(all_evidence) > MAX_RELATION_EVIDENCE:
        raise InputValidationError(
            f"a correction relation accepts at most {MAX_RELATION_EVIDENCE} evidence observations"
        )
    reason = required_text(operation.get("reason"), "reason", 500)
    connection.execute(
        """UPDATE curation_relations SET reason=?, evidence_json=?, source_body_sha256=?,
                  target_body_sha256=?, target_start_cp=?, target_end_cp=?, replacement_kind=?,
                  replacement_text=?, updated_revision=?
           WHERE id=? AND curation_run_id=? AND status='pending'""",
        (
            reason,
            json_dumps({"observation_ids": all_evidence}),
            source_digest,
            target_digest,
            start,
            end,
            replacement_kind,
            replacement_text,
            revision,
            relation_id,
            curation_run_id,
        ),
    )
