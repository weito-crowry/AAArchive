"""Read-only current curation projection and bounded effective source text."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from aaarchive.curation.editor import _active_episode, _curation_row, _effective_actor_with_stale
from aaarchive.curation.limits import MAX_BODY_CHARS
from aaarchive.curation.ordering import CURATION_ITEM_ORDER_BY
from aaarchive.curation.relation_support import item_body as _item_body
from aaarchive.curation.relation_support import item_row as _item_row
from aaarchive.curation.validation import (
    optional_int as _optional_int,
)
from aaarchive.curation.validation import (
    optional_string as _optional_string,
)
from aaarchive.curation.validation import (
    sha256_text as _sha256_text,
)
from aaarchive.curation.validation import (
    unique_value as _unique_value,
)
from aaarchive.curation.validation import (
    validate_page as _validate_page,
)
from aaarchive.database import connect_database, ensure_supported_schema
from aaarchive.errors import InputValidationError
from aaarchive.workspace import Workspace


class CurationProjection:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def projection(
        self,
        curation_run_id: int,
        *,
        episode_id: int | None = None,
        offset: int = 0,
        limit: int = 50,
        body_item_id: int | None = None,
        body_offset: int = 0,
        body_chars: int = 4_000,
    ) -> dict[str, object]:
        _validate_page(limit, offset)
        if not isinstance(body_offset, int) or isinstance(body_offset, bool) or body_offset < 0:
            raise InputValidationError("body_offset must be a non-negative integer")
        if (
            not isinstance(body_chars, int)
            or isinstance(body_chars, bool)
            or not 0 <= body_chars <= MAX_BODY_CHARS
        ):
            raise InputValidationError(f"body_chars must be between 0 and {MAX_BODY_CHARS}")
        with self._connection() as connection:
            run = _curation_row(connection, self.workspace.project.id, curation_run_id)
            where = ["i.curation_run_id=?"]
            params: list[object] = [curation_run_id]
            if episode_id is not None:
                _active_episode(connection, curation_run_id, episode_id)
                where.append("i.episode_id=?")
                params.append(episode_id)
            if body_item_id is not None:
                where.append("i.id=?")
                params.append(body_item_id)
            predicate = " AND ".join(where)
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM curation_items i WHERE " + predicate, params
                ).fetchone()[0]
            )
            rows = connection.execute(
                """SELECT i.*, e.episode_order projected_episode_order,
                          e.order_state projected_order_state,
                          s.eligibility, s.reason_code, s.resolution_status,
                          s.body_sha256 seed_body_sha256, pc.actor_status actor_status_i4a,
                          pc.work_belonging i4a_work_belonging
                   FROM curation_items i LEFT JOIN curation_seed_items s ON s.id=i.seed_item_id
                   LEFT JOIN curation_episodes e
                     ON e.id=i.episode_id AND e.curation_run_id=i.curation_run_id
                        AND e.merged_into_episode_id IS NULL
                   LEFT JOIN post_classifications pc
                     ON pc.id=COALESCE(i.classification_post_id,s.classification_post_id)
                   WHERE """
                + predicate
                + " ORDER BY "
                + CURATION_ITEM_ORDER_BY
                + " LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            items = [self._project_item(connection, row) for row in rows]
            response: dict[str, object] = {
                "curation_run_id": curation_run_id,
                "revision": int(run["current_revision"]),
                "total": total,
                "limit": limit,
                "offset": offset,
                "next_offset": offset + len(items) if offset + len(items) < total else None,
                "ordering": (
                    "explicit episode order; unknown order last; unassigned last; "
                    "main, supplement, then none by item_order"
                ),
                "items": items,
            }
            if body_item_id is not None:
                if len(rows) != 1:
                    raise InputValidationError("body_item_id was not found in this curation")
                full_body = self._effective_body(connection, body_item_id, curation_run_id)
                chunk = full_body[body_offset : body_offset + body_chars]
                next_offset = body_offset + len(chunk)
                response["body_chunk"] = {
                    "item_id": body_item_id,
                    "offset": body_offset,
                    "returned_chars": len(chunk),
                    "total_chars": len(full_body),
                    "next_offset": next_offset if next_offset < len(full_body) else None,
                    "sha256": _sha256_text(full_body),
                    "text": chunk,
                }
            return response

    def _project_item(self, connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, object]:
        item_id = int(row["id"])
        class_post_id = _optional_int(row["classification_post_id"])
        actor = None
        stale = False
        if class_post_id is not None:
            actor, stale = _effective_actor_with_stale(
                connection, int(row["curation_run_id"]), class_post_id, row
            )
        body_sha = _optional_string(row["source_body_sha256"] or row["seed_body_sha256"])
        observation_id = _optional_int(row["post_observation_id"])
        if observation_id is not None and body_sha is not None:
            current = connection.execute(
                "SELECT body FROM post_observations WHERE id=?", (observation_id,)
            ).fetchone()
            stale = stale or current is None or _sha256_text(str(current["body"])) != body_sha
        seed_item_id = _optional_int(row["seed_item_id"])
        if seed_item_id is not None:
            results = connection.execute(
                """SELECT sr.id, sr.result_fingerprint, sr.work_belonging, sr.post_kind,
                          sr.hold_reason FROM curation_seed_semantic_results x
                   JOIN semantic_results sr ON sr.id=x.semantic_result_id
                   WHERE x.seed_item_id=? ORDER BY sr.id""",
                (seed_item_id,),
            ).fetchall()
        elif class_post_id is not None:
            results = connection.execute(
                """SELECT sr.id, sr.result_fingerprint, sr.work_belonging, sr.post_kind,
                          sr.hold_reason FROM curation_run_semantic_results x
                   JOIN semantic_results sr ON sr.id=x.semantic_result_id
                   JOIN semantic_tasks st ON st.id=sr.semantic_task_id
                   WHERE x.curation_run_id=? AND st.classification_post_id=? ORDER BY sr.id""",
                (int(row["curation_run_id"]), class_post_id),
            ).fetchall()
        else:
            results = []
        works = {str(item["work_belonging"]) for item in results}
        kinds = {str(item["post_kind"]) for item in results}
        spans = connection.execute(
            "SELECT start_cp, end_cp, body_sha256 FROM curation_item_spans "
            "WHERE curation_item_id=? ORDER BY ordinal",
            (item_id,),
        ).fetchall()
        relations = connection.execute(
            """SELECT id, relation_type, status, reason, target_item_id, target_episode_id,
                      target_start_cp, target_end_cp FROM curation_relations
               WHERE curation_run_id=? AND (source_item_id=? OR target_item_id=?) ORDER BY id""",
            (int(row["curation_run_id"]), item_id, item_id),
        ).fetchall()
        observation_id = _optional_int(row["post_observation_id"])
        body_reference = (
            None
            if observation_id is None
            else {
                "parse_id": _optional_int(row["post_parse_id"]),
                "ordinal": _optional_int(row["post_ordinal"]),
                "post_observation_id": observation_id,
                "body_sha256": body_sha,
                "chunk_tool": (
                    "curation_projection(body_item_id, body_offset, body_chars) or parsed_get"
                ),
            }
        )
        return {
            "id": item_id,
            "seed_item_id": _optional_int(row["seed_item_id"]),
            "episode_id": _optional_int(row["episode_id"]),
            "episode_order": _optional_int(row["projected_episode_order"]),
            "order_state": _optional_string(row["projected_order_state"]),
            "section": str(row["section"]),
            "role": str(row["role"]),
            "acceptance": str(row["acceptance"]),
            "item_order": int(row["item_order"]),
            "reason": str(row["reason"]),
            "classification_post_id": class_post_id,
            "actor_status_i4a": _optional_string(row["actor_status_i4a"]),
            "actor_status_effective": actor,
            "i4a_work_belonging": _optional_string(row["i4a_work_belonging"]),
            "semantic_work_belonging": _unique_value(works),
            "semantic_post_kind": _unique_value(kinds),
            "semantic_result_ids": [int(item["id"]) for item in results],
            "original_post_id": _optional_int(row["original_post_id"]),
            "post_observation_id": observation_id,
            "article_parse_id": _optional_int(row["article_parse_id"]),
            "listed_post_id": _optional_int(row["listed_post_id"]),
            "listed_ordinal": _optional_int(row["listed_ordinal"]),
            "resolution_status": _optional_string(row["resolution_status"]),
            "eligibility": _optional_string(row["eligibility"]),
            "reason_code": _optional_string(row["reason_code"]),
            "source_body_sha256": body_sha,
            "selected_spans": [
                {
                    "start_cp": int(span["start_cp"]),
                    "end_cp": int(span["end_cp"]),
                    "body_sha256": str(span["body_sha256"]),
                }
                for span in spans
            ],
            "body_reference": body_reference,
            "relations": [dict(item) for item in relations],
            "stale": stale,
        }

    def effective_segments(
        self, connection: sqlite3.Connection, item_id: int, run_id: int
    ) -> list[dict[str, object]]:
        """Return the existing effective projection with selected-span boundaries intact."""
        item = _item_row(connection, run_id, item_id)
        body = _item_body(connection, item)
        digest = _sha256_text(body)
        spans = connection.execute(
            "SELECT ordinal, start_cp, end_cp, body_sha256 FROM curation_item_spans "
            "WHERE curation_item_id=? ORDER BY ordinal",
            (item_id,),
        ).fetchall()
        if any(str(span["body_sha256"]) != digest for span in spans):
            raise InputValidationError("selected text spans are stale against the source body")
        sections = (
            [(1, 0, len(body))]
            if not spans
            else [
                (int(span["ordinal"]), int(span["start_cp"]), int(span["end_cp"])) for span in spans
            ]
        )
        relations = connection.execute(
            """SELECT * FROM curation_relations WHERE curation_run_id=? AND target_item_id=?
               AND relation_type='correction' AND status='applied'
               ORDER BY target_start_cp, id""",
            (run_id, item_id),
        ).fetchall()
        patches: list[tuple[int, int, str]] = []
        for relation in relations:
            if str(relation["target_body_sha256"]) != digest:
                raise InputValidationError("applied correction is stale against the target body")
            start, end = int(relation["target_start_cp"]), int(relation["target_end_cp"])
            if end > len(body) or start >= end:
                raise InputValidationError("applied correction span is invalid")
            if not any(left <= start and end <= right for _ordinal, left, right in sections):
                raise InputValidationError("applied correction is outside the selected text spans")
            if str(relation["replacement_kind"]) == "literal":
                replacement = str(relation["replacement_text"])
            else:
                source = _item_row(connection, run_id, int(relation["source_item_id"]))
                replacement = _item_body(connection, source)
            patches.append((start, end, replacement))
        segments: list[dict[str, object]] = []
        effective_offset = 0
        for ordinal, left, right in sections:
            selected = body[left:right]
            for start, end, replacement in reversed(patches):
                if left <= start and end <= right:
                    selected = selected[: start - left] + replacement + selected[end - left :]
            next_offset = effective_offset + len(selected)
            segments.append(
                {
                    "ordinal": ordinal,
                    "start_cp": left,
                    "end_cp": right,
                    "effective_start_cp": effective_offset,
                    "effective_end_cp": next_offset,
                    "source_sha256": digest,
                    "effective_text": selected,
                    "effective_sha256": _sha256_text(selected),
                }
            )
            effective_offset = next_offset
        return segments

    def _effective_body(self, connection: sqlite3.Connection, item_id: int, run_id: int) -> str:
        return "".join(
            str(segment["effective_text"])
            for segment in self.effective_segments(connection, item_id, run_id)
        )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            yield connection
