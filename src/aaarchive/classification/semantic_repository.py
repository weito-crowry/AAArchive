"""SQLite persistence for immutable semantic tasks and agent results."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast

from aaarchive.classification.models import ActorStatus, ListingStatus, PostKind, WorkBelonging
from aaarchive.classification.semantic_models import (
    ContextRelation,
    SemanticConfidence,
    SemanticContextPost,
    SemanticResult,
    SemanticResultDraft,
    SemanticResultPage,
    SemanticResultReceipt,
    SemanticTaskDetail,
    SemanticTaskDraft,
    SemanticTaskPage,
    SemanticTaskReceipt,
    SemanticTaskScope,
    SemanticTaskSource,
    SemanticTaskSummary,
)
from aaarchive.database import connect_database, ensure_supported_schema
from aaarchive.discovery.models import SearchPage
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.workspace import Workspace, timestamp

_OBSERVATION_SELECT = """SELECT po.id AS observation_id, po.parse_id, po.ordinal,
        po.original_number, po.name_raw, po.trip, po.uid, po.datetime_raw, po.body,
        po.deleted, po.body_state, pr.input_fingerprint AS parse_fingerprint,
        pr.status AS parse_status, pr.record_count AS parse_record_count,
        b.provider, b.board_key, t.thread_key
    FROM post_observations AS po
    JOIN parse_records AS pr ON pr.id = po.parse_id
    LEFT JOIN posts AS ps ON ps.id = po.post_id
    LEFT JOIN threads AS t ON t.id = ps.thread_id
    LEFT JOIN boards AS b ON b.id = t.board_id"""


class SemanticRepository:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def prepare_tasks(
        self,
        *,
        classification_run_id: int,
        classification_post_ids: tuple[int, ...],
        context_window: int,
        agent_profile: str,
        rubric_version: str,
        task_contract_version: str,
        rubric: dict[str, object],
    ) -> tuple[SemanticTaskSource, ...]:
        with self._connection() as connection:
            run = connection.execute(
                """SELECT r.*, p.name AS project_title, a.label AS author_label
                   FROM classification_runs AS r
                   JOIN projects AS p ON p.id = r.project_id
                   JOIN author_identities AS a ON a.id = r.author_identity_id
                   WHERE r.project_id = ? AND r.id = ?""",
                (self.workspace.project.id, classification_run_id),
            ).fetchone()
            if run is None:
                raise InputValidationError("classification run was not found in this project")
            allowed_parse_ids = _json_int_tuple(
                str(run["original_thread_parse_ids_json"]), "original thread parse IDs"
            )
            sources: list[SemanticTaskSource] = []
            for post_id in classification_post_ids:
                post = connection.execute(
                    """SELECT p.*, r.input_fingerprint AS run_fingerprint,
                              r.rules_version AS run_rules_version,
                              r.status AS run_status, r.article_coverage,
                              r.project_id AS run_project_id,
                              a.id AS author_identity_id, a.label AS author_label,
                              po.id AS selected_observation_id, po.parse_id AS selected_parse_id,
                              po.ordinal AS selected_ordinal,
                              po.original_number AS selected_original_number,
                              po.name_raw AS selected_name, po.trip AS selected_trip,
                              po.uid AS selected_uid, po.datetime_raw AS selected_datetime_raw,
                              po.body AS selected_body, po.body_state AS selected_body_state,
                              po.deleted AS selected_deleted,
                              pr.input_fingerprint AS selected_parse_fingerprint,
                              pr.page_kind AS selected_page_kind,
                              pr.status AS selected_parse_status,
                              pr.record_count AS selected_parse_record_count,
                              b.provider, b.board_key, t.thread_key,
                              (SELECT COUNT(*) FROM classification_listed_candidates AS c
                               WHERE c.classification_post_id = p.id) AS listing_reference_count,
                              (SELECT COUNT(*) FROM classification_listed_candidates AS c
                               JOIN classification_listed_items AS li
                                 ON li.id = c.classification_listed_item_id
                               WHERE c.classification_post_id = p.id
                                 AND c.candidate_role = 'selected'
                                 AND li.resolution_status = 'linked') AS confirmed_listing_count
                       FROM post_classifications AS p
                       JOIN classification_runs AS r ON r.id = p.classification_run_id
                       JOIN author_identities AS a ON a.id = r.author_identity_id
                       LEFT JOIN post_observations AS po ON po.id = p.selected_observation_id
                       LEFT JOIN parse_records AS pr ON pr.id = po.parse_id
                       LEFT JOIN posts AS ps ON ps.id = po.post_id
                       LEFT JOIN threads AS t ON t.id = ps.thread_id
                       LEFT JOIN boards AS b ON b.id = t.board_id
                       WHERE p.classification_run_id = ? AND p.id = ? AND r.project_id = ?""",
                    (classification_run_id, post_id, self.workspace.project.id),
                ).fetchone()
                if post is None:
                    raise InputValidationError(
                        f"classification post {post_id} was not found in the selected run"
                    )
                if post["selected_observation_id"] is None or post["selected_parse_id"] is None:
                    raise InputValidationError(
                        f"classification post {post_id} has no representative observation"
                    )
                parse_id = int(post["selected_parse_id"])
                if parse_id not in allowed_parse_ids or post["selected_page_kind"] != "thread":
                    raise InputValidationError(
                        f"classification post {post_id} representative parse is outside the run"
                    )
                selected_role = connection.execute(
                    """SELECT 1 FROM classification_post_observations
                       WHERE classification_post_id = ? AND post_observation_id = ?
                         AND role = 'selected'""",
                    (post_id, int(post["selected_observation_id"])),
                ).fetchone()
                if selected_role is None:
                    raise InputValidationError(
                        f"classification post {post_id} representative observation is not selected"
                    )
                selected = connection.execute(
                    _OBSERVATION_SELECT + " WHERE po.id = ? AND po.parse_id = ?",
                    (int(post["selected_observation_id"]), parse_id),
                ).fetchone()
                if selected is None:
                    raise WorkspaceError("representative observation could not be read")
                ordinal = int(selected["ordinal"])
                before_rows = connection.execute(
                    _OBSERVATION_SELECT
                    + " WHERE po.parse_id = ? AND po.ordinal < ? ORDER BY po.ordinal DESC LIMIT ?",
                    (parse_id, ordinal, context_window),
                ).fetchall()
                after_rows = connection.execute(
                    _OBSERVATION_SELECT
                    + " WHERE po.parse_id = ? AND po.ordinal > ? ORDER BY po.ordinal LIMIT ?",
                    (parse_id, ordinal, context_window),
                ).fetchall()
                before = tuple(
                    self._context_post(row, position, "before")
                    for position, row in enumerate(reversed(before_rows))
                )
                target = self._context_post(selected, len(before), "target")
                after = tuple(
                    self._context_post(row, len(before) + 1 + index, "after")
                    for index, row in enumerate(after_rows)
                )
                context = before + (target,) + after
                before_boundary = context_window > 0 and ordinal <= context_window
                after_boundary = (
                    context_window > 0
                    and int(selected["parse_record_count"]) - ordinal < context_window
                )
                before_missing = context_window - len(before)
                after_missing = context_window - len(after)
                context_summary: dict[str, object] = {
                    "window_each_side": context_window,
                    "before_returned": len(before),
                    "before_missing_count": before_missing,
                    "before_boundary": before_boundary,
                    "before_gap": before_missing > 0 and not before_boundary,
                    "after_returned": len(after),
                    "after_missing_count": after_missing,
                    "after_boundary": after_boundary,
                    "after_gap": after_missing > 0 and not after_boundary,
                }
                context_manifest = [self._context_manifest(item) for item in context]
                input_value: dict[str, object] = {
                    "project_id": str(run["project_id"]),
                    "project_title": str(run["project_title"]),
                    "author_identity": {
                        "id": int(run["author_identity_id"]),
                        "label": str(run["author_label"]),
                    },
                    "classification_run": {
                        "id": classification_run_id,
                        "input_fingerprint": str(run["input_fingerprint"]),
                        "rules_version": str(run["rules_version"]),
                        "status": str(run["status"]),
                        "article_coverage": str(run["article_coverage"]),
                    },
                    "classification_post": {
                        "id": int(post["id"]),
                        "subject_key": str(post["subject_key"]),
                        "post_id": _optional_int(post["post_id"]),
                        "actor_status": str(post["actor_status"]),
                        "actor_origin": str(post["actor_origin"]),
                        "actor_reason": str(post["actor_reason"]),
                        "listing_status": str(post["listing_status"]),
                        "listing_origin": str(post["listing_origin"]),
                        "listing_reason": str(post["listing_reason"]),
                        "work_belonging": str(post["work_belonging"]),
                        "work_origin": str(post["work_origin"]),
                        "work_reason": str(post["work_reason"]),
                        "post_kind": str(post["post_kind"]),
                        "post_kind_origin": str(post["post_kind_origin"]),
                        "kind_reason": str(post["kind_reason"]),
                        "acceptance": str(post["acceptance"]),
                        "acceptance_origin": str(post["acceptance_origin"]),
                        "acceptance_reason": str(post["acceptance_reason"]),
                        "hold_reason": _optional_string(post["hold_reason"]),
                        "evidence": _json_object(str(post["evidence_json"]), "I4-A evidence"),
                        "listing_reference_count": int(post["listing_reference_count"]),
                        "confirmed_listing_count": int(post["confirmed_listing_count"]),
                        "selected_observation": self._context_manifest(target),
                    },
                    "context_window": context_summary,
                    "context_posts": context_manifest,
                    "agent_profile": agent_profile,
                    "rubric_version": rubric_version,
                    "task_contract_version": task_contract_version,
                    "rubric": rubric,
                }
                sources.append(
                    SemanticTaskSource(
                        classification_run_id,
                        int(post["id"]),
                        agent_profile,
                        rubric_version,
                        task_contract_version,
                        context_window,
                        input_value,
                        context,
                    )
                )
        return tuple(sources)

    def save_tasks(self, drafts: tuple[SemanticTaskDraft, ...]) -> tuple[SemanticTaskReceipt, ...]:
        receipts: list[SemanticTaskReceipt] = []
        with self._connection() as connection:
            with connection:
                for draft in drafts:
                    row = connection.execute(
                        "SELECT * FROM semantic_tasks WHERE task_fingerprint = ?",
                        (draft.task_fingerprint,),
                    ).fetchone()
                    reused = row is not None
                    if row is None:
                        cursor = connection.execute(
                            """INSERT INTO semantic_tasks (
                                classification_run_id, classification_post_id, task_fingerprint,
                                agent_profile, rubric_version, task_contract_version,
                                context_window, input_json, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                draft.classification_run_id,
                                draft.classification_post_id,
                                draft.task_fingerprint,
                                draft.agent_profile,
                                draft.rubric_version,
                                draft.task_contract_version,
                                draft.context_window,
                                _json_dumps(draft.input),
                                timestamp(),
                            ),
                        )
                        if cursor.lastrowid is None:
                            raise WorkspaceError("semantic task could not be created")
                        task_id = int(cursor.lastrowid)
                        connection.executemany(
                            """INSERT INTO semantic_task_context (
                                semantic_task_id, position, relation, parse_id,
                                post_observation_id, post_ordinal, original_number,
                                body_state, body_sha256, body_utf8_bytes, body_char_count,
                                metadata_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                (
                                    task_id,
                                    context.position,
                                    context.relation,
                                    context.parse_id,
                                    context.post_observation_id,
                                    context.ordinal,
                                    context.original_number,
                                    context.body_state,
                                    context.body_sha256,
                                    context.body_utf8_bytes,
                                    context.body_char_count,
                                    _json_dumps(context.metadata),
                                )
                                for context in draft.context
                            ),
                        )
                        row = connection.execute(
                            "SELECT * FROM semantic_tasks WHERE id = ?", (task_id,)
                        ).fetchone()
                    if row is None:
                        raise WorkspaceError("semantic task could not be read back")
                    if (
                        int(row["classification_run_id"]) != draft.classification_run_id
                        or int(row["classification_post_id"]) != draft.classification_post_id
                    ):
                        raise WorkspaceError(
                            "semantic task fingerprint mapped to a different input"
                        )
                    result = connection.execute(
                        "SELECT id FROM semantic_results WHERE semantic_task_id = ?",
                        (int(row["id"]),),
                    ).fetchone()
                    receipts.append(
                        SemanticTaskReceipt(
                            int(row["id"]),
                            int(row["classification_run_id"]),
                            int(row["classification_post_id"]),
                            str(row["task_fingerprint"]),
                            str(row["agent_profile"]),
                            str(row["rubric_version"]),
                            result is not None,
                            None if result is None else int(result["id"]),
                            reused,
                        )
                    )
        return tuple(receipts)

    def list_tasks(
        self,
        classification_run_id: int,
        *,
        limit: int,
        offset: int,
        actor_status: str | None,
        listing_status: str | None,
        work_belonging: str | None,
        post_kind: str | None,
        result_status: str | None,
    ) -> SemanticTaskPage:
        filters = (
            ("p.actor_status", actor_status),
            ("p.listing_status", listing_status),
            ("sr.work_belonging", work_belonging),
            ("sr.post_kind", post_kind),
        )
        where = ["r.project_id = ?", "t.classification_run_id = ?"]
        params: list[object] = [self.workspace.project.id, classification_run_id]
        for column, value in filters:
            if value is not None:
                where.append(f"{column} = ?")
                params.append(value)
        if result_status == "pending":
            where.append("sr.id IS NULL")
        elif result_status == "submitted":
            where.append("sr.id IS NOT NULL")
        predicate = " AND ".join(where)
        with self._connection() as connection:
            _require_project_run(connection, self.workspace.project.id, classification_run_id)
            total = int(
                connection.execute(
                    """SELECT COUNT(*) FROM semantic_tasks AS t
                       JOIN classification_runs AS r ON r.id = t.classification_run_id
                       JOIN post_classifications AS p ON p.id = t.classification_post_id
                       LEFT JOIN semantic_results AS sr ON sr.semantic_task_id = t.id
                       WHERE """
                    + predicate,
                    params,
                ).fetchone()[0]
            )
            rows = connection.execute(
                """SELECT t.id, t.classification_run_id, t.classification_post_id,
                          t.task_fingerprint, t.agent_profile, t.rubric_version,
                          t.context_window, t.created_at, p.actor_status, p.listing_status,
                          p.work_belonging AS i4a_work_belonging,
                          sr.id AS result_id, sr.work_belonging AS result_work_belonging,
                          sr.post_kind AS result_post_kind
                   FROM semantic_tasks AS t
                   JOIN classification_runs AS r ON r.id = t.classification_run_id
                   JOIN post_classifications AS p ON p.id = t.classification_post_id
                   LEFT JOIN semantic_results AS sr ON sr.semantic_task_id = t.id
                   WHERE """
                + predicate
                + " ORDER BY t.id LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        items = tuple(
            SemanticTaskSummary(
                int(row["id"]),
                int(row["classification_run_id"]),
                int(row["classification_post_id"]),
                str(row["task_fingerprint"]),
                str(row["agent_profile"]),
                str(row["rubric_version"]),
                int(row["context_window"]),
                cast(ActorStatus, str(row["actor_status"])),
                cast(ListingStatus, str(row["listing_status"])),
                cast(WorkBelonging, str(row["i4a_work_belonging"])),
                "pending" if row["result_id"] is None else "submitted",
                _optional_int(row["result_id"]),
                cast(WorkBelonging | None, _optional_string(row["result_work_belonging"])),
                cast(PostKind | None, _optional_string(row["result_post_kind"])),
                str(row["created_at"]),
            )
            for row in rows
        )
        return SearchPage(total, limit, offset, items)

    def get_tasks(
        self,
        classification_run_id: int,
        task_ids: tuple[int, ...],
        *,
        body_offset: int = 0,
        body_chars: int | None = None,
    ) -> tuple[SemanticTaskDetail, ...]:
        details: list[SemanticTaskDetail] = []
        with self._connection() as connection:
            for task_id in task_ids:
                task = connection.execute(
                    """SELECT t.*, sr.id AS result_id
                       FROM semantic_tasks AS t
                       JOIN classification_runs AS r ON r.id = t.classification_run_id
                       LEFT JOIN semantic_results AS sr ON sr.semantic_task_id = t.id
                       WHERE r.project_id = ? AND t.classification_run_id = ? AND t.id = ?""",
                    (self.workspace.project.id, classification_run_id, task_id),
                ).fetchone()
                if task is None:
                    raise InputValidationError(
                        f"semantic task {task_id} was not found in the selected classification run"
                    )
                context_rows = connection.execute(
                    """SELECT c.*, po.parse_id AS current_parse_id,
                              po.ordinal AS current_ordinal, po.body AS current_body
                       FROM semantic_task_context AS c
                       JOIN post_observations AS po ON po.id = c.post_observation_id
                       WHERE c.semantic_task_id = ? ORDER BY c.position""",
                    (task_id,),
                )
                contexts: list[SemanticContextPost] = []
                for row in context_rows:
                    body = str(row["current_body"])
                    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
                    if (
                        int(row["current_parse_id"]) != int(row["parse_id"])
                        or int(row["current_ordinal"]) != int(row["post_ordinal"])
                        or digest != str(row["body_sha256"])
                    ):
                        raise InputValidationError(
                            "semantic task source digest or reference changed; create a new task"
                        )
                    body_start = min(body_offset, len(body))
                    body_end = (
                        len(body) if body_chars is None else min(body_start + body_chars, len(body))
                    )
                    contexts.append(
                        SemanticContextPost(
                            int(row["position"]),
                            cast(ContextRelation, str(row["relation"])),
                            int(row["parse_id"]),
                            int(row["post_observation_id"]),
                            int(row["post_ordinal"]),
                            _optional_int(row["original_number"]),
                            str(row["body_state"]),
                            str(row["body_sha256"]),
                            int(row["body_utf8_bytes"]),
                            int(row["body_char_count"]),
                            _json_object(str(row["metadata_json"]), "semantic context metadata"),
                            body[body_start:body_end],
                            body_start,
                        )
                    )
                result_id = _optional_int(task["result_id"])
                details.append(
                    SemanticTaskDetail(
                        int(task["id"]),
                        int(task["classification_run_id"]),
                        int(task["classification_post_id"]),
                        str(task["task_fingerprint"]),
                        str(task["agent_profile"]),
                        str(task["rubric_version"]),
                        str(task["task_contract_version"]),
                        int(task["context_window"]),
                        _json_object(str(task["input_json"]), "semantic task input"),
                        tuple(contexts),
                        result_id is not None,
                        result_id,
                        str(task["created_at"]),
                    )
                )
        return tuple(details)

    def get_task_scopes(
        self, classification_run_id: int, task_ids: tuple[int, ...]
    ) -> tuple[SemanticTaskScope, ...]:
        scopes: list[SemanticTaskScope] = []
        with self._connection() as connection:
            for task_id in task_ids:
                row = connection.execute(
                    """SELECT t.*, sr.id AS result_id,
                              sr.result_fingerprint
                       FROM semantic_tasks AS t
                       JOIN classification_runs AS r ON r.id = t.classification_run_id
                       LEFT JOIN semantic_results AS sr ON sr.semantic_task_id = t.id
                       WHERE r.project_id = ? AND t.classification_run_id = ? AND t.id = ?""",
                    (self.workspace.project.id, classification_run_id, task_id),
                ).fetchone()
                if row is None:
                    raise InputValidationError(
                        f"semantic task {task_id} was not found in the selected classification run"
                    )
                refs = connection.execute(
                    """SELECT parse_id, post_ordinal, post_observation_id
                       FROM semantic_task_context WHERE semantic_task_id = ?""",
                    (task_id,),
                ).fetchall()
                scopes.append(
                    SemanticTaskScope(
                        int(row["id"]),
                        int(row["classification_run_id"]),
                        int(row["classification_post_id"]),
                        str(row["task_fingerprint"]),
                        str(row["agent_profile"]),
                        str(row["rubric_version"]),
                        frozenset(
                            (
                                int(ref["parse_id"]),
                                int(ref["post_ordinal"]),
                                int(ref["post_observation_id"]),
                            )
                            for ref in refs
                        ),
                        _optional_int(row["result_id"]),
                        _optional_string(row["result_fingerprint"]),
                    )
                )
        return tuple(scopes)

    def save_results(
        self,
        classification_run_id: int,
        drafts: tuple[SemanticResultDraft, ...],
    ) -> tuple[SemanticResultReceipt, ...]:
        receipts: list[SemanticResultReceipt] = []
        with self._connection() as connection:
            with connection:
                for draft in drafts:
                    task = connection.execute(
                        """SELECT t.* FROM semantic_tasks AS t
                           JOIN classification_runs AS r ON r.id = t.classification_run_id
                           WHERE r.project_id = ? AND t.classification_run_id = ? AND t.id = ?""",
                        (self.workspace.project.id, classification_run_id, draft.task_id),
                    ).fetchone()
                    if task is None or str(task["task_fingerprint"]) != draft.task_fingerprint:
                        raise InputValidationError(
                            "semantic result task fingerprint or classification run mismatch"
                        )
                    existing = connection.execute(
                        "SELECT * FROM semantic_results WHERE semantic_task_id = ?",
                        (draft.task_id,),
                    ).fetchone()
                    reused = existing is not None
                    if existing is not None:
                        if str(existing["result_fingerprint"]) != draft.result_fingerprint:
                            raise InputValidationError(
                                "semantic result is immutable; a different result already exists"
                            )
                        result_id = int(existing["id"])
                    else:
                        cursor = connection.execute(
                            """INSERT INTO semantic_results (
                                semantic_task_id, task_fingerprint, result_fingerprint,
                                work_belonging, work_reason, post_kind, kind_reason,
                                evidence_refs_json, confidence, hold_reason, actor_label,
                                agent_profile, provider, model, rubric_version, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                draft.task_id,
                                draft.task_fingerprint,
                                draft.result_fingerprint,
                                draft.work_belonging,
                                draft.work_reason,
                                draft.post_kind,
                                draft.kind_reason,
                                _json_dumps(draft.evidence_refs),
                                draft.confidence,
                                draft.hold_reason,
                                draft.actor_label,
                                draft.agent_profile,
                                draft.provider,
                                draft.model,
                                draft.rubric_version,
                                timestamp(),
                            ),
                        )
                        if cursor.lastrowid is None:
                            raise WorkspaceError("semantic result could not be created")
                        result_id = int(cursor.lastrowid)
                    receipts.append(
                        SemanticResultReceipt(
                            result_id,
                            draft.task_id,
                            draft.task_fingerprint,
                            draft.result_fingerprint,
                            reused,
                        )
                    )
        return tuple(receipts)

    def list_results(
        self,
        classification_run_id: int,
        *,
        task_id: int | None,
        result_id: int | None,
        limit: int,
        offset: int,
    ) -> SemanticResultPage:
        with self._connection() as connection:
            _require_project_run(connection, self.workspace.project.id, classification_run_id)
            if (
                task_id is not None
                and connection.execute(
                    "SELECT 1 FROM semantic_tasks WHERE classification_run_id = ? AND id = ?",
                    (classification_run_id, task_id),
                ).fetchone()
                is None
            ):
                raise InputValidationError("semantic task was not found in this classification run")
            if (
                result_id is not None
                and connection.execute(
                    """SELECT 1 FROM semantic_results AS sr
                   JOIN semantic_tasks AS t ON t.id = sr.semantic_task_id
                   WHERE t.classification_run_id = ? AND sr.id = ?""",
                    (classification_run_id, result_id),
                ).fetchone()
                is None
            ):
                raise InputValidationError(
                    "semantic result was not found in this classification run"
                )
            where = ["r.project_id = ?", "t.classification_run_id = ?"]
            params: list[object] = [self.workspace.project.id, classification_run_id]
            if task_id is not None:
                where.append("t.id = ?")
                params.append(task_id)
            if result_id is not None:
                where.append("sr.id = ?")
                params.append(result_id)
            predicate = " AND ".join(where)
            total = int(
                connection.execute(
                    """SELECT COUNT(*) FROM semantic_results AS sr
                       JOIN semantic_tasks AS t ON t.id = sr.semantic_task_id
                       JOIN classification_runs AS r ON r.id = t.classification_run_id
                       WHERE """
                    + predicate,
                    params,
                ).fetchone()[0]
            )
            rows = connection.execute(
                """SELECT sr.*, t.classification_run_id, t.classification_post_id
                   FROM semantic_results AS sr
                   JOIN semantic_tasks AS t ON t.id = sr.semantic_task_id
                   JOIN classification_runs AS r ON r.id = t.classification_run_id
                   WHERE """
                + predicate
                + " ORDER BY sr.id LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        items = tuple(self._result_from_row(row) for row in rows)
        return SearchPage(total, limit, offset, items)

    def _context_post(
        self, row: sqlite3.Row, position: int, relation: ContextRelation
    ) -> SemanticContextPost:
        body = str(row["body"])
        metadata: dict[str, object] = {
            "parse_id": int(row["parse_id"]),
            "parse_fingerprint": str(row["parse_fingerprint"]),
            "parse_status": str(row["parse_status"]),
            "ordinal": int(row["ordinal"]),
            "original_number": _optional_int(row["original_number"]),
            "name": _optional_string(row["name_raw"]),
            "trip": _optional_string(row["trip"]),
            "uid": _optional_string(row["uid"]),
            "datetime_raw": _optional_string(row["datetime_raw"]),
            "body_state": str(row["body_state"]),
            "deleted": bool(row["deleted"]),
            "provider": _optional_string(row["provider"]),
            "board_key": _optional_string(row["board_key"]),
            "thread_key": _optional_string(row["thread_key"]),
        }
        encoded = body.encode("utf-8")
        return SemanticContextPost(
            position,
            relation,
            int(row["parse_id"]),
            int(row["observation_id"]),
            int(row["ordinal"]),
            _optional_int(row["original_number"]),
            str(row["body_state"]),
            hashlib.sha256(encoded).hexdigest(),
            len(encoded),
            len(body),
            metadata,
            body,
        )

    @staticmethod
    def _context_manifest(context: SemanticContextPost) -> dict[str, object]:
        return {
            "position": context.position,
            "relation": context.relation,
            "parse_id": context.parse_id,
            "post_observation_id": context.post_observation_id,
            "ordinal": context.ordinal,
            "original_number": context.original_number,
            "body_state": context.body_state,
            "body_sha256": context.body_sha256,
            "body_utf8_bytes": context.body_utf8_bytes,
            "body_char_count": context.body_char_count,
            "metadata": context.metadata,
        }

    def _result_from_row(self, row: sqlite3.Row) -> SemanticResult:
        refs = _json_list(str(row["evidence_refs_json"]), "semantic evidence refs")
        return SemanticResult(
            int(row["id"]),
            int(row["semantic_task_id"]),
            int(row["classification_run_id"]),
            int(row["classification_post_id"]),
            str(row["task_fingerprint"]),
            str(row["result_fingerprint"]),
            cast(WorkBelonging, str(row["work_belonging"])),
            str(row["work_reason"]),
            cast(PostKind, str(row["post_kind"])),
            str(row["kind_reason"]),
            tuple(cast(dict[str, int], item) for item in refs),
            cast(SemanticConfidence | None, _optional_string(row["confidence"])),
            _optional_string(row["hold_reason"]),
            str(row["actor_label"]),
            str(row["agent_profile"]),
            _optional_string(row["provider"]),
            _optional_string(row["model"]),
            str(row["rubric_version"]),
            str(row["created_at"]),
        )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            yield connection


def _json_dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_object(value: str, label: str) -> dict[str, object]:
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError as error:
        raise WorkspaceError(f"stored {label} is invalid JSON") from error
    if not isinstance(decoded, dict):
        raise WorkspaceError(f"stored {label} is not an object")
    return cast(dict[str, object], decoded)


def _json_list(value: str, label: str) -> list[object]:
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError as error:
        raise WorkspaceError(f"stored {label} is invalid JSON") from error
    if not isinstance(decoded, list):
        raise WorkspaceError(f"stored {label} is not a list")
    return cast(list[object], decoded)


def _json_int_tuple(value: str, label: str) -> tuple[int, ...]:
    parsed = _json_list(value, label)
    if any(not isinstance(item, int) or isinstance(item, bool) or item < 1 for item in parsed):
        raise WorkspaceError(f"stored {label} contains an invalid ID")
    return tuple(cast(int, item) for item in parsed)


def _require_project_run(
    connection: sqlite3.Connection, project_id: str, classification_run_id: int
) -> None:
    if (
        connection.execute(
            "SELECT 1 FROM classification_runs WHERE project_id = ? AND id = ?",
            (project_id, classification_run_id),
        ).fetchone()
        is None
    ):
        raise InputValidationError("classification run was not found in this project")


def _optional_int(value: object) -> int | None:
    return None if value is None else cast(int, value)


def _optional_string(value: object) -> str | None:
    return None if value is None else str(value)
